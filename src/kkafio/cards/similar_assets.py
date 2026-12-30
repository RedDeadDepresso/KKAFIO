"""
similar_assets.py — "Similar assets" matching for
character cards, Studio scenes and coordinate (outfit) cards.

Two halves:

  Reading   read_character / read_outfit / read_scene take a card file's bytes and return the
            few fields matching needs, as plain JSON values. `scan()` walks folders and keeps
            those fields in a JSON cache per folder, so unchanged files are read only once.

  Matching  match_characters / match_scenes / match_outfits work on those fields only.

The rules (all percentages are rounded down):

  Character  "same character" = the whole body/face/hair definition is identical. "similar" =
             average of the share of identical face values (52 sliders + double tooth) and body
             values (44 sliders + bust softness/weight/areola size), same sex only. Similar
             cards chain: A~B and B~C puts all three in one group.
  Scene      0.65 x cover difference-hash similarity + 0.25 x rarity-weighted overlap of the
             embedded characters' mods + 0.05 x same character count. An identical pose always
             links, at 97% or more. (The map a scene uses is not compared.)
  Outfit     Jaccard overlap of the (clothing slot, item) pairs, rescaled, needing at least
             two shared items unless the two are identical.

Scene and outfit groups are not chained: the card with the most matches takes its direct
matches, then the next one does the same.
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import re
import signal
import struct
from collections import Counter, defaultdict
from collections.abc import Sequence
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from pathlib import Path

import msgpack

from kkafio.cards.cache_io import file_fp
from kkafio.cards.chara.similarity import png_preview_of_bytes
from kkafio.cards.classifier import CHARA_CARD_TYPES, CardType, get_card_type, is_coordinate
from kkafio.cards.mods import parsing
from kkafio.core.logger import logger
from kkafio.tasks.delete_duplicate_content import _load_duplic_cache, _save_duplic_cache

TAG = "SIMILAR"
CACHE_FILE = "kkafio_similar_assets_cache.json"      # one per scanned folder
CACHE_VERSION = 1                               # bump when what is stored changes

CHARACTER, SCENE, OUTFIT = "character", "scene", "outfit"
DEFAULT_THRESHOLD = 0.75                        # similarity needed to be grouped

# Accessories attached to one of these points are counted as hair pieces.
_HAIR_PARENTS = frozenset({"a_n_hair_pony", "a_n_hair_twin_L", "a_n_hair_twin_R",
                           "a_n_hair_pin", "a_n_hair_pin_R", "a_n_headside"})
_NO_ACCESSORY = 120


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _f32(values) -> list[int]:
    """Floats as their 32-bit patterns: exact to compare, compact and safe in JSON."""
    return list(struct.unpack(f"<{len(values)}i", struct.pack(f"<{len(values)}f", *values)))


def read_character(raw: bytes) -> dict:
    from kkloader import KoikatuCharaData
    card = KoikatuCharaData.load(raw)
    return _character_fields(card["Custom"], card["Parameter"])


def _character_fields(custom, parameter) -> dict:
    face, body, hair = (custom[k] for k in ("face", "body", "hair"))
    face_values = _f32(face["shapeValueFace"])
    body_values = _f32(body["shapeValueBody"])
    bust = _f32([body.get(k, 0.0) for k in ("bustSoftness", "bustWeight", "areolaSize")])
    tooth = int(bool(face.get("doubleTooth")))
    sex = parameter["sex"]
    identity = [
        sex, face_values, body_values, bust, tooth,
        [face.get(k) for k in ("headId", "noseId", "skinId", "moleId")],
        [body.get(k) for k in ("skinId", "typeBone")],
        [p.get("id") for p in face.get("pupil", [])],
        [hair.get("kind"), hair.get("glossId"), [p.get("id") for p in hair.get("parts", [])]],
    ]
    return {"sex": sex,
            "face": face_values + [tooth],
            "body": body_values + bust,
            "sig": hashlib.md5(repr(identity).encode()).hexdigest()}


def read_outfit(raw: bytes) -> dict:
    return _outfit_fields(raw, contains_png=True)


def _outfit_fields(raw: bytes, contains_png: bool) -> dict:
    from kkloader.KoikatuCharaData import CoordinateEntry
    data = CoordinateEntry.load(raw, contains_png=contains_png).data
    clothes = data["clothes"]
    ids = [part["id"] for part in clothes["parts"]]
    top = ids[0] if ids else 0
    garments = [[slot, item] for slot, item in enumerate(ids)
                if item and not (slot == 0 and top in (1, 2))]
    if top in (1, 2):               # a sailor / jacket top is compared by its pieces
        base, keep_empty = (200, (1, 1, 0)) if top == 1 else (210, (1, 0, 0))
        for i, item in enumerate(list(clothes.get("subPartsId", []))[:3]):
            if item or keep_empty[i]:
                garments.append([base + i, item])
    worn = [p for p in data["accessory"]["parts"] if p.get("type", _NO_ACCESSORY) != _NO_ACCESSORY]
    hair = sum(p.get("parentKey") in _HAIR_PARENTS for p in worn)
    return {"garments": garments, "accessories": len(worn) - hair, "hair": hair}


def cover_hash(png: bytes) -> int:
    """64-bit difference hash: the cover averaged down to 9 x 8 grey cells, one bit per
    horizontal neighbour pair (is the left one brighter?)."""
    import numpy as np
    from PIL import Image

    with Image.open(io.BytesIO(png)) as im:
        rgb = np.asarray(im.convert("RGB"), np.float64)
    grey = rgb @ [0.299, 0.587, 0.114]
    h, w = grey.shape
    cells = np.array([[grey[round(y * h / 8):round((y + 1) * h / 8),
                            round(x * w / 9):round((x + 1) * w / 9)].mean()
                       for x in range(9)] for y in range(8)])
    bits = (cells[:, :-1] > cells[:, 1:]).ravel()
    return int("".join("1" if b else "0" for b in bits), 2)


def pose_signature(data: bytes) -> str | None:
    """Hash of every posed skeleton in a scene file, or None if there is none.

    A skeleton is stored as 20+ entries keyed 0, 1, 2 ... (40 or 44 bytes each) ending in a
    rotation and a scale of 1. Rotations are rounded to whole degrees."""
    import xxhash

    size, pos, end_of_last, poses = len(data), 0, 0, []
    while True:
        pos = data.find(b"\0\0\0\0", pos)
        if pos < 0 or pos > size - 12:
            break
        hit = None
        for stride in (40, 44):
            if (pos + 2 * stride + 4 > size
                    or struct.unpack_from("<i", data, pos + stride)[0] != 1
                    or struct.unpack_from("<i", data, pos + 2 * stride)[0] != 2):
                continue
            count = 0
            while (pos + (count + 1) * stride <= size
                   and struct.unpack_from("<i", data, pos + count * stride)[0] == count):
                count += 1
            if count < 20:
                continue
            rotations: list[float] = []
            for i in range(count):
                values = struct.unpack_from("<6f", data, pos + (i + 1) * stride - 24)
                if not all(abs(v - 1) < 0.001 for v in values[3:]):
                    break
                rotations += values[:3]
            else:
                hit = (pos + count * stride, rotations)
                break
        if hit is None:
            pos += 1
            continue
        end, rotations = hit
        if pos >= end_of_last:
            end_of_last = end
            if sum(map(abs, rotations)) > 5:
                poses.append([round(v) for v in rotations])
        pos = end
    if not poses:
        return None
    digest = xxhash.xxh3_128()
    for pose in sorted(poses, key=lambda p: (len(p), p)):
        digest.update(struct.pack(f"<{len(pose)}i", *pose) + b"\xff")
    return digest.hexdigest()


def _embedded_mods(data: bytes) -> list[str]:
    import msgpack
    found: set[str] = set()
    for match in re.finditer(rb"\xa5ModID", data):
        unpacker = msgpack.Unpacker(raw=False, strict_map_key=False)
        unpacker.feed(data[match.end():match.end() + 600])
        try:
            value = unpacker.unpack()
        except Exception:
            continue
        if isinstance(value, str) and value:
            found.add(value)
    return sorted(found)


def read_scene(raw: bytes) -> dict:
    preview = png_preview_of_bytes(raw)
    if preview is None:
        raise ValueError("not a PNG")
    studio = raw.find("【KStudio】".encode())
    head = raw if studio < 0 else raw[:studio]       # the characters come before this marker
    return {"phash": cover_hash(preview),
            "pose": pose_signature(raw),
            "chars": len(re.findall("【KoiKatuChara[^】]*】".encode(), head)),
            "mods": _embedded_mods(head)}


def _read_if_kind(raw: bytes, kind: str) -> dict | None:
    card_type = get_card_type(raw)
    if kind == SCENE:
        return read_scene(raw) if card_type == CardType.SCENE else None
    if kind == CHARACTER:
        return read_character(raw) if card_type in CHARA_CARD_TYPES else None
    if card_type == CardType.UNKNOWN and is_coordinate(raw):
        return read_outfit(raw)
    return None


# ---------------------------------------------------------------------------
# Fast reading: seek to what matching needs, as the GUID parsers do
# ---------------------------------------------------------------------------

def _fast_character(s) -> dict | None:
    """Reads the block index, Custom and Parameter. None if `s` isn't a chara card."""
    from kkloader import KoikatuCharaData

    parsing._ri(s)                                              # product_no
    marker = parsing._read_str(s, parsing._MARKER_MAX_LEN)
    if marker not in parsing.KNOWN_CHARA_MARKERS or "KoiKatuChara" not in marker:
        return None
    parsing._read_str(s)                                        # version
    s.seek(max(parsing._ri(s), 0), io.SEEK_CUR)                 # face image
    index = msgpack.unpackb(s.read(parsing._ri(s)), raw=False)["lstInfo"]
    parsing._rq(s)                                              # total data size
    base = s.tell()

    modules = KoikatuCharaData().modules
    blocks = {}
    for info in index:
        name = info["name"]
        if name in ("Custom", "Parameter"):
            s.seek(base + info["pos"])
            blocks[name] = modules[name](data=s.read(info["size"]), version=info["version"])
    return _character_fields(blocks["Custom"], blocks["Parameter"])


def _fast_outfit(s) -> dict | None:
    """Reads up to the end of the outfit data, leaving KKEx on disk. None if `s` isn't a
    Koikatu coordinate card."""
    if struct.unpack("<i", s.read(4))[0] != 100:
        return None
    marker = parsing._read_str(s, parsing._MARKER_MAX_LEN)
    if marker not in parsing.KNOWN_COORD_MARKERS or "KoiKatuClothes" not in marker:
        return None
    parsing._read_str(s)                                        # version
    parsing._read_str(s)                                        # coordinate name
    size = parsing._ri(s)
    end = s.seek(size, io.SEEK_CUR)
    s.seek(0)
    return _outfit_fields(s.read(end), contains_png=False)


def _read_fast(path: Path, kind: str) -> dict | None:
    """The fields of a chara or coordinate card without loading the whole file, or None
    when the full read has to decide (scenes, other files, anything unexpected)."""
    reader = {CHARACTER: _fast_character, OUTFIT: _fast_outfit}.get(kind)
    if reader is None:
        return None
    try:
        with parsing._open_payload(path) as s:
            return reader(s) if s is not None else None
    except Exception as e:
        logger.debug(TAG, f"Fast read failed for {path.name}: {type(e).__name__}: {e}")
        return None


def _read_card(path: Path, kind: str) -> dict | None:
    """Read one card file. Module-level so that worker processes can run it."""
    data = _read_fast(path, kind)
    return data if data is not None else _read_if_kind(path.read_bytes(), kind)


# Starting processes costs time, so a handful of new scenes is read with threads.
_MIN_FILES_FOR_PROCESSES = 24
_MAX_PROCESSES = 8              # each one holds a whole scene file in memory


def _ignore_stop_signals() -> None:
    """A Stop request is handled by the main process, which then shuts the workers down."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)


def _reader_pool(kind: str, count: int) -> Executor:
    """Processes for scenes, whose pose hashing is pure Python and holds the GIL; threads
    for everything else."""
    cpus = os.cpu_count() or 4
    if kind == SCENE and cpus > 1 and count >= _MIN_FILES_FOR_PROCESSES:
        return ProcessPoolExecutor(max_workers=min(_MAX_PROCESSES, cpus),
                                   initializer=_ignore_stop_signals)
    return ThreadPoolExecutor(max_workers=min(8, cpus * 2))


# ---------------------------------------------------------------------------
# Scanning (with the JSON cache)
# ---------------------------------------------------------------------------

@dataclass
class Card:
    path: Path
    size: int
    data: dict


def scan(roots: Sequence[Path], kind: str, use_cache: bool) -> list[Card]:
    """Every card of `kind` under `roots`, sorted by path."""
    cards: dict[str, Card] = {}
    for root in roots:
        if not root.is_dir():
            logger.warning(TAG, f"Folder not found, skipping: {root}")
            continue
        for card in _scan_root(root, kind, use_cache):
            cards.setdefault(os.path.normcase(os.path.realpath(card.path)), card)
    return sorted(cards.values(), key=lambda c: str(c.path).casefold())


def _scan_root(root: Path, kind: str, use_cache: bool) -> list[Card]:
    files = sorted(Path(d, f) for d, _, names in os.walk(root)
                   for f in names if f.lower().endswith(".png"))
    logger.info(TAG, f"Scanning {root} for {kind} cards  ({len(files)} PNG file(s))")
    # The cache keeps a section per kind, so folders shared between kinds don't overwrite.
    cache = _load_duplic_cache(root, CACHE_FILE) if use_cache else {}

    cards: list[Card] = []
    new_cache: dict[str, dict] = {}
    entries: dict[Path, dict] = {}
    misses: list[Path] = []
    for path in files:
        fp = file_fp(path)
        entry = cache.get(str(path))
        if not entry or entry.get("fp") != fp or entry.get("v") != CACHE_VERSION:
            entry = {"fp": fp, "v": CACHE_VERSION}
        entries[path] = entry
        if kind not in entry:
            misses.append(path)

    with _reader_pool(kind, len(misses)) as pool:
        futures = {path: pool.submit(_read_card, path, kind) for path in misses}
        try:
            for done, path in enumerate(files, 1):
                if done % 100 == 0:
                    logger.info(TAG, f"Processed {done}/{len(files)}...")
                entry = entries[path]
                try:
                    if path in futures:
                        try:
                            data = futures[path].result()
                        except BrokenProcessPool:       # a worker died: read it here instead
                            data = _read_card(path, kind)
                        entry = {**entry, kind: data}
                    new_cache[str(path)] = entry
                    if entry[kind] is not None:
                        cards.append(Card(path, path.stat().st_size, entry[kind]))
                except Exception as e:                  # not cached, so it is retried next time
                    logger.warning(TAG, f"Could not read {path.name}: {e}")
        except BaseException:                           # Stop / Ctrl+C: drop what's still queued
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    if use_cache:
        _save_duplic_cache(root, CACHE_FILE, new_cache)
    logger.info(TAG, f"  {len(cards)} {kind} card(s)")
    return cards


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

@dataclass
class Match:
    """One group. `cards[0]` is the one the others are compared with."""
    cards: list[Card]
    percent: int = 100
    identical: bool = False          # characters only: the same character saved again
    notes: tuple = ()                # per card, what is shown about how it matches


def _percent(value: float) -> int:
    return int(value * 100 + 1e-9)


def _anchor_groups(adjacent: dict[int, set[int]]) -> list[list[int]]:
    used: set[int] = set()
    groups = []
    for anchor in sorted(adjacent, key=lambda a: (-len(adjacent[a]), a)):
        if anchor in used:
            continue
        group = [anchor] + sorted(b for b in adjacent[anchor] if b not in used)
        if len(group) > 1:
            used.update(group)
            groups.append(group)
    return groups


# -- characters ---------------------------------------------------------------

def match_characters(cards: Sequence[Card], threshold: float = DEFAULT_THRESHOLD
                     ) -> tuple[list[Match], list[Match]]:
    """(identical groups, similar groups). A similar group always holds at least two different
    characters. Each note is (face %, body %) against the group's first (largest) card."""
    by_sig: dict[str, list[Card]] = defaultdict(list)
    for card in cards:
        by_sig[card.data["sig"]].append(card)
    identical = [Match(sorted(members, key=lambda c: -c.size), identical=True,
                       notes=(None,) * len(members))
                 for members in by_sig.values() if len(members) > 1]

    if len(cards) < 2:
        return identical, []
    import numpy as np

    face = np.array([c.data["face"] for c in cards])
    body = np.array([c.data["body"] for c in cards])
    sex = np.array([c.data["sex"] for c in cards])
    sig = np.array([c.data["sig"] for c in cards])

    parent = list(range(len(cards)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    totals: list[tuple[int, float, int]] = []        # (a card of the group, score sum, pairs)
    for i in range(len(cards) - 1):
        score = ((face[i + 1:] == face[i]).mean(1) + (body[i + 1:] == body[i]).mean(1)) / 2
        linked = (score >= threshold - 1e-9) & (sex[i + 1:] == sex[i])
        for j in np.nonzero(linked | (sig[i + 1:] == sig[i]))[0]:
            parent[find(i)] = find(i + 1 + int(j))
        if linked.any():
            totals.append((i, float(score[linked].sum()), int(linked.sum())))

    members: dict[int, list[int]] = defaultdict(list)
    for i in range(len(cards)):
        members[find(i)].append(i)
    sums: dict[int, list[float]] = defaultdict(lambda: [0.0, 0])
    for i, total, pairs in totals:
        entry = sums[find(i)]
        entry[0] += total
        entry[1] += pairs

    similar = []
    for root, group in members.items():
        if len(group) < 2 or len({sig[i] for i in group}) < 2:
            continue
        group.sort(key=lambda i: -cards[i].size)
        first = group[0]
        notes = (None,) + tuple((_percent(float((face[i] == face[first]).mean())),
                                 _percent(float((body[i] == body[first]).mean())))
                                for i in group[1:])
        total, pairs = sums[root]
        similar.append(Match([cards[i] for i in group], _percent(total / pairs), notes=notes))
    identical.sort(key=lambda m: -len(m.cards))
    similar.sort(key=lambda m: -len(m.cards))
    return identical, similar


# -- scenes -------------------------------------------------------------------

def match_scenes(cards: Sequence[Card], threshold: float = DEFAULT_THRESHOLD) -> list[Match]:
    """Groups of similar scenes, the most reclaimable space first."""
    if len(cards) < 2:
        return []
    import numpy as np

    mods = [set(c.data["mods"]) for c in cards]
    used_by = Counter(m for scene in mods for m in scene)
    rarity = {m: math.log(len(cards) / n) for m, n in used_by.items()}
    weight = np.array([sum(rarity[m] for m in scene) for scene in mods], dtype=float)
    hashes = np.array([c.data["phash"] for c in cards], dtype=np.uint64)
    chars = np.array([c.data["chars"] for c in cards])
    poses = np.array([c.data["pose"] or f"-{i}" for i, c in enumerate(cards)])

    def overlap(i: int, j: int) -> float:
        union = sum(rarity[m] for m in mods[i] | mods[j])
        return sum(rarity[m] for m in mods[i] & mods[j]) / union if union else 0.0

    adjacent: dict[int, set[int]] = defaultdict(set)
    score: dict[tuple[int, int], float] = {}
    for i in range(len(cards) - 1):
        differing = np.unpackbits((hashes[i + 1:] ^ hashes[i]).view(np.uint8).reshape(-1, 8),
                                  axis=1).sum(1)
        base = 0.65 * (1 - differing / 64) + 0.05 * (chars[i + 1:] == chars[i])
        ceiling = (np.minimum(weight[i], weight[i + 1:])
                   / np.maximum(np.maximum(weight[i], weight[i + 1:]), 1e-9))
        same_pose = poses[i + 1:] == poses[i]
        for k in np.nonzero((base + 0.25 * ceiling >= threshold - 1e-9) | same_pose)[0]:
            j = i + 1 + int(k)
            value = float(base[k]) + 0.25 * overlap(i, j)
            if same_pose[k]:
                value = max(value, 0.97)
            elif value < threshold - 1e-9:
                continue
            adjacent[i].add(j)
            adjacent[j].add(i)
            score[i, j] = value

    groups = []
    for group in _anchor_groups(adjacent):
        anchor, rest = group[0], group[1:]
        percent = sum(score[min(anchor, b), max(anchor, b)] for b in rest) / len(rest)
        members = sorted((cards[i] for i in group), key=lambda c: -c.size)
        groups.append(Match(members, _percent(percent), notes=(None,) * len(members)))
    return sorted(groups, key=lambda m: -reclaimable(m))


def reclaimable(match: Match) -> int:
    """Bytes freed if only the largest card of the group were kept."""
    return sum(c.size for c in match.cards) - max(c.size for c in match.cards)


# -- outfits ------------------------------------------------------------------

def outfit_score(shared: int, total: int) -> float:
    """Jaccard overlap rescaled to the percentage that is shown and thresholded."""
    raw = shared / total
    return raw * 1.6 if raw < 0.5 else 0.8 + (raw - 0.5) * 0.4


def match_outfits(cards: Sequence[Card], threshold: float = DEFAULT_THRESHOLD) -> list[Match]:
    """Groups of similar outfits, best match first. A note is None for the first card's counts,
    else (identical clothes, shared, total, accessories, hair pieces)."""
    garments = [frozenset(map(tuple, c.data["garments"])) for c in cards]
    holders: dict[tuple, list[int]] = defaultdict(list)
    for i, items in enumerate(garments):
        for item in items:
            holders[item].append(i)

    adjacent: dict[int, set[int]] = defaultdict(set)
    for i, items in enumerate(garments):
        for j in {j for item in items for j in holders[item] if j > i}:
            shared = len(items & garments[j])
            if shared < 2 and items != garments[j]:
                continue
            if outfit_score(shared, len(items | garments[j])) >= threshold - 1e-9:
                adjacent[i].add(j)
                adjacent[j].add(i)

    groups = []
    for group in _anchor_groups(adjacent):
        first = garments[group[0]]
        scores, notes = [], []
        for position, i in enumerate(group):
            data, shared, total = cards[i].data, len(first & garments[i]), len(first | garments[i])
            comparison = None
            if position:
                scores.append(outfit_score(shared, total))
                comparison = (first == garments[i], shared, total)
            notes.append((comparison, data["accessories"], data["hair"]))
        percent = sum(scores) / len(scores)
        groups.append(Match([cards[i] for i in group], _percent(percent), notes=tuple(notes)))
    return sorted(groups, key=lambda m: -m.percent)