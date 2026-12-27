"""
review_similar_cards.py — Find similar scenes, character cards and outfit
(coordinate) cards, let the user pick which to remove in a dialog with a tab for
each, then send the picked cards to the Recycle Bin through Delete Cards.

Scenes and outfits are always matched on their settings (cards/similar_assets.py).
Character cards are grouped one of four ways (the "CharaMode" option):

  Similar character (default) identical character definitions, and face/body
                    similarity
  Similar cover     the cover images are perceptually similar (pHash, the same
                    kind of comparison the old fuzzy matching of Filter
                    Duplicate Content used)
  Same name         the card's last name and first name are both the same
  Similar filename  the file names are equal once a trailing number is removed
                    ("file_1", "file_2", "data-05", "Rin (2)" -> "file", "data",
                    "Rin"). Only files in the same folder are grouped.

All folders are scanned recursively. This task never deletes
anything itself: the dialog returns the chosen cards and DeleteCards, with this
task's own copy of its options, does the deleting (shared-mod check, matching
coordinates, ...).
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from kkafio.cards import similar_assets
from kkafio.cards.cache_io import file_fp
from kkafio.cards.classifier import CHARA_CARD_TYPES, get_card_type
from kkafio.cards.chara.similarity import fuzzy_group, phash_of_file
from kkafio.core.errors import ConfigError, InputError
from kkafio.core.i18n import t
from kkafio.core.logger import logger
from kkafio.dialogs.common import format_size
from kkafio.dialogs.similar_cards import ReviewGroup, ReviewTab, SimilaritySlider
from kkafio.tasks.base_task import BaseTask, resolve_chara_dirs
from kkafio.tasks.delete_duplicate_content import (
    KEEP_FIRST_LEX, KEEP_LAST_LEX, KEEP_NEWEST, KEEP_OLDEST,
    PNG_CACHE_FILE, _load_duplic_cache, _save_duplic_cache, _select_keep, _tiebreak,
)

TAG = "SIMILAR"

# ---------------------------------------------------------------------------
# Modes — must match the CharaMode case names in interface.json
# ---------------------------------------------------------------------------

MODE_CHARACTER = "Similar character"
MODE_COVER    = "Similar cover"
MODE_NAME     = "Same name"
MODE_FILENAME = "Similar filename"
# The dialog's "Similarity" slider, in percent.
SIMILARITY_MIN, SIMILARITY_DEFAULT, SIMILARITY_MAX = 70, 75, 95

MODES = (MODE_CHARACTER, MODE_COVER, MODE_NAME, MODE_FILENAME)

# ---------------------------------------------------------------------------
# Keep strategies for the dialog's Auto-select: the ones Delete Duplicate
# Content has, plus the two file-size ones (removed there, wanted here).
# ---------------------------------------------------------------------------

KEEP_NONE     = "None"                # select every card in the group
KEEP_BIGGEST  = "Biggest file size"
KEEP_SMALLEST = "Smallest file size"

def keep_choices() -> tuple[tuple[str, str], ...]:
    """(dropdown label, strategy key) pairs. A function, not a constant: the labels
    are translated, and the language is only known once the config has been read."""
    return (
        (t("dialog.review.keep_newest"),   KEEP_NEWEST),
        (t("dialog.review.keep_oldest"),   KEEP_OLDEST),
        (t("dialog.review.keep_biggest"),  KEEP_BIGGEST),
        (t("dialog.review.keep_smallest"), KEEP_SMALLEST),
        (t("dialog.review.keep_last"),     KEEP_LAST_LEX),
        (t("dialog.review.keep_first"),    KEEP_FIRST_LEX),
        (t("dialog.review.keep_none"),     KEEP_NONE),
    )


def select_keep(paths: list[Path], keep: str) -> Path | None:
    """The card to keep out of `paths` under strategy `keep`, or None to keep none."""
    if keep == KEEP_NONE:
        return None
    if keep in (KEEP_BIGGEST, KEEP_SMALLEST):
        sizes = {p: p.stat().st_size for p in paths}
        best = (max if keep == KEEP_BIGGEST else min)(sizes.values())
        return _tiebreak([p for p in paths if sizes[p] == best])
    return _select_keep(paths, keep)


# ---------------------------------------------------------------------------
# Filename grouping
# ---------------------------------------------------------------------------

# A trailing number — 1 to 3 digits, optionally in () or [] — with any
# separators in front of it, possibly repeated ("file_1_2"). The digit run must
# be a whole number of at most 3 digits, so long digit strings such as the
# timestamps in the game's own names (KoiKatuChara_20200101123456789.png) or
# years are left alone instead of every such card collapsing into one group.
_TRAILING_NUMBER = re.compile(
    r"(?:[\s._\-]*(?:\(\d{1,3}\)|\[\d{1,3}\]|(?<!\d)\d{1,3}(?!\d)))+$"
)


def strip_number_suffix(stem: str) -> str:
    """`stem` without its trailing number and the separators before it
    ("data-05" -> "data"). A name that is nothing but a number is returned as is."""
    base = _TRAILING_NUMBER.sub("", stem).rstrip(" _-.")
    return base if base else stem


def _norm(text: str) -> str:
    """Case-, width- and whitespace-insensitive form for comparing names."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------

CACHE_FILE = "kkafio_similar_cards_cache.json"   # per scanned folder


@dataclass
class _Card:
    path: Path
    phash: str | None = None
    first: str = ""
    last: str = ""


def _iter_pngs(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(dirnames)
        for name in sorted(filenames):
            if name.lower().endswith(".png"):
                yield Path(dirpath, name)


def _read_names(path: Path, raw: bytes | None = None) -> tuple[str, str]:
    from kkloader import KoikatuCharaData
    parameter = KoikatuCharaData.load(raw if raw is not None else str(path))["Parameter"]
    return str(parameter["firstname"] or ""), str(parameter["lastname"] or "")


class _Scanner:
    """Finds the chara cards under some folders and reads what `mode` needs from each.

    What it learns about a file (is it a chara card, its cover hash, its name) is
    cached in CACHE_FILE in the scanned folder, keyed by the file's mtime + size, so
    a repeat scan only looks at new or changed files. Whether a PNG is a chara card
    is first looked up in Delete Duplicate Content's PNG cache, which already knows.
    """

    def __init__(self, mode: str, use_cache: bool):
        self.mode = mode
        self.use_cache = use_cache

    def scan(self, roots: list[Path]) -> list[_Card]:
        cards: list[_Card] = []
        seen: set[str] = set()
        for root in roots:
            if not root.is_dir():
                logger.warning(TAG, f"Folder not found, skipping: {root}")
                continue
            for card in self._scan_root(root):
                key = os.path.normcase(os.path.realpath(card.path))
                if key not in seen:
                    seen.add(key)
                    cards.append(card)
        return cards

    def _scan_root(self, root: Path) -> list[_Card]:
        files = list(_iter_pngs(root))
        logger.info(TAG, f"Scanning {root}  ({len(files)} PNG file(s))")
        cache = _load_duplic_cache(root, CACHE_FILE) if self.use_cache else {}
        png_cache = _load_duplic_cache(root, PNG_CACHE_FILE) if self.use_cache else {}
        new_cache: dict[str, dict] = {}
        cards: list[_Card] = []

        def probe(path: Path) -> tuple[Path, dict | None]:
            sp, fp = str(path), file_fp(path)
            entry = cache.get(sp)
            entry = dict(entry) if entry and entry.get("fp") == fp else {"fp": fp}
            raw: bytes | None = None          # the file's bytes, read at most once for all of the below
            if "chara" not in entry:
                known = png_cache.get(sp)
                if known and known.get("fp") == fp and "category" in known:
                    entry["chara"] = known["category"] == "chara"
                else:
                    raw = path.read_bytes()
                    entry["chara"] = get_card_type(raw) in CHARA_CARD_TYPES
            if entry["chara"]:
                if self.mode == MODE_COVER and not entry.get("phash"):
                    # With the bytes in hand the preview is cut from them; otherwise only the
                    # preview part of the file is read (it's a few KB of a possibly huge card).
                    ph = phash_of_file(path, raw)
                    if ph:                      # never cache a failed hash
                        entry["phash"] = ph
                elif self.mode == MODE_NAME and "first" not in entry:
                    entry["first"], entry["last"] = _read_names(path, raw)
            return path, entry

        done = 0
        workers = min(8, (os.cpu_count() or 4) * 2)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for future, path in [(pool.submit(probe, p), p) for p in files]:
                done += 1
                if done % 100 == 0:
                    logger.info(TAG, f"Processed {done}/{len(files)}...")
                try:
                    _, entry = future.result()
                except Exception as e:
                    logger.warning(TAG, f"Could not read {path.name}: {e}")
                    continue
                new_cache[str(path)] = entry
                if entry["chara"]:
                    cards.append(_Card(path, entry.get("phash"),
                                       entry.get("first", ""), entry.get("last", "")))

        if self.use_cache:
            _save_duplic_cache(root, CACHE_FILE, new_cache)
        logger.info(TAG, f"  {len(cards)} character card(s)")
        return cards


# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------

def _path_key(p: Path) -> str:
    return str(p).casefold()


def _finish(label: str, description: str, members: list[Path]) -> ReviewGroup:
    return ReviewGroup(label, description, tuple(sorted(members, key=_path_key)))


def group_by_cover(cards: list[_Card]) -> list[ReviewGroup]:
    usable = sorted((c for c in cards if c.phash), key=lambda c: _path_key(c.path))
    skipped = len(cards) - len(usable)
    if skipped:
        logger.warning(TAG, f"{skipped} card(s) had no usable cover image and were not compared")
    clusters = fuzzy_group([c.path for c in usable], [c.phash for c in usable])
    return [_finish(t("dialog.review.group_cover"), t("dialog.review.desc_cover"), cluster)
            for cluster in clusters if len(cluster) > 1]


def group_by_name(cards: list[_Card]) -> list[ReviewGroup]:
    by_name: dict[tuple[str, str], list[_Card]] = defaultdict(list)
    for card in cards:
        key = (_norm(card.last), _norm(card.first))
        if key != ("", ""):                      # unnamed cards would all "match"
            by_name[key].append(card)
    groups = []
    for members in by_name.values():
        if len(members) > 1:
            first = min(members, key=lambda c: _path_key(c.path))
            name = f"{first.last} {first.first}".strip()
            groups.append(_finish(name, t("dialog.review.desc_name"),
                                  [c.path for c in members]))
    return groups


def group_by_filename(cards: list[_Card]) -> list[ReviewGroup]:
    by_name: dict[tuple[str, str], list[Path]] = defaultdict(list)
    for card in cards:
        by_name[(os.path.normcase(str(card.path.parent)),
                 _norm(strip_number_suffix(card.path.stem)))].append(card.path)
    groups = []
    for members in by_name.values():
        if len(members) > 1:
            first = min(members, key=_path_key)
            groups.append(_finish(strip_number_suffix(first.stem),
                                  t("dialog.review.desc_filename", folder=first.parent),
                                  members))
    return groups


GROUPERS = {MODE_COVER: group_by_cover, MODE_NAME: group_by_name, MODE_FILENAME: group_by_filename}


def build_groups(mode: str, cards: list[_Card]) -> list[ReviewGroup]:
    """The groups of similar cards, ordered by their first file."""
    return sorted(GROUPERS[mode](cards), key=lambda g: _path_key(g.paths[0]))


# ---------------------------------------------------------------------------
# Matches -> dialog groups
# ---------------------------------------------------------------------------

def _counts(accessories: int, hair: int) -> list[str]:
    return [t("dialog.review.match_accessory_one", count=accessories) if accessories == 1
            else t("dialog.review.match_accessory_many", count=accessories),
            t("dialog.review.match_hair_one", count=hair) if hair == 1
            else t("dialog.review.match_hair_many", count=hair)]


def _outfit_note(note: tuple) -> str:
    comparison, accessories, hair = note
    parts = _counts(accessories, hair)
    if comparison:
        same, shared, total = comparison
        parts.insert(0, t("dialog.review.match_same_clothes") if same
                     else t("dialog.review.match_garments", shared=shared, total=total))
    return " · ".join(parts)


def _paths(match: similar_assets.Match) -> tuple[Path, ...]:
    return tuple(card.path for card in match.cards)


def character_groups(cards: list[similar_assets.Card], threshold: float
                     ) -> tuple[list[ReviewGroup], str]:
    """(groups, the tab's summary line) matched on the character definition."""
    identical, similar = similar_assets.match_characters(cards, threshold)
    groups = [ReviewGroup(
        "", t("dialog.review.match_desc_identical"), _paths(m), tab=similar_assets.CHARACTER,
        header=t("dialog.review.match_identical", count=len(m.cards)), style="identical")
        for m in identical]
    for m in similar:
        notes = tuple("" if n is None else t("dialog.review.match_face_body", face=n[0], body=n[1])
                      for n in m.notes)
        groups.append(ReviewGroup(
            "", t("dialog.review.match_desc_similar"), _paths(m), tab=similar_assets.CHARACTER,
            header=t("dialog.review.match_similar", count=len(m.cards), percent=m.percent),
            style="similar", notes=notes,
            auto=False))        # chained matches can hold quite different characters
    summary = t("dialog.review.match_summary_character", characters=f"{len(identical):,}",
                files=f"{sum(len(m.cards) for m in identical):,}", similar=f"{len(similar):,}")
    return groups, summary


def scene_groups(cards: list[similar_assets.Card], threshold: float
                 ) -> tuple[list[ReviewGroup], str]:
    matches = similar_assets.match_scenes(cards, threshold)
    groups = [ReviewGroup(
        "", "", _paths(m), tab=similar_assets.SCENE, style="similar",
        header=t("dialog.review.match_scene", count=len(m.cards), percent=m.percent,
                 size=format_size(similar_assets.reclaimable(m))))
        for m in matches]
    summary = t("dialog.review.match_summary_scene", clusters=f"{len(matches):,}",
                scenes=f"{sum(len(m.cards) for m in matches):,}",
                size=format_size(sum(map(similar_assets.reclaimable, matches))))
    return groups, summary


def outfit_groups(cards: list[similar_assets.Card], threshold: float
                 ) -> tuple[list[ReviewGroup], str]:
    matches = similar_assets.match_outfits(cards, threshold)
    groups = [ReviewGroup(
        "", t("dialog.review.match_desc_outfit"), _paths(m), tab=similar_assets.OUTFIT, style="similar",
        header=t("dialog.review.match_similar", count=len(m.cards), percent=m.percent),
        notes=tuple(map(_outfit_note, m.notes)))
        for m in matches]
    summary = t("dialog.review.match_summary_outfit", groups=f"{len(matches):,}",
                files=f"{sum(len(m.cards) for m in matches):,}")
    return groups, summary


# ---------------------------------------------------------------------------
# Task
# ---------------------------------------------------------------------------

# The Delete Cards options this task carries (its own copy of them).
_DELETE_CARDS_KEYS = ("CheckSharedMods", "IncludeCoordinates", "UseCache", "AutoResolve",
                      "ModsDir", "CharaDir", "SceneDir", "CoordDir")


class ReviewSimilarCards(BaseTask):
    def __init__(self, config, file_manager):
        super().__init__(config, file_manager)
        self.cfg = self.config.review_similar_cards
        self.mode      : str  = self.cfg.get("CharaMode", MODE_CHARACTER)
        self.use_cache : bool = self.cfg.get("UseCache", True)
        self.chara_dir_str : str = self.cfg.get("CharaDir", "")
        self.scene_dir_str : str = self.cfg.get("SceneDir", "")
        self.coord_dir_str : str = self.cfg.get("CoordDir", "")
        self._scan_folders : list[Path] = []
        if self.mode not in MODES:
            raise ConfigError(f"Unknown match mode '{self.mode}' (expected one of: {', '.join(MODES)})",
                              tag=TAG)

    def _delete_cards_settings(self, selected: list[Path]) -> dict:
        settings = {k: self.cfg[k] for k in _DELETE_CARDS_KEYS if k in self.cfg}
        settings["Enable"] = True
        settings["InputPaths"] = [str(p) for p in selected]
        # The shared-mod check must see every card that could still use a mod: the folders
        # reviewed here AND the game's own chara folders. Passing only CharaDir would make a
        # review of one subfolder (e.g. from the context menu) blind to cards elsewhere.
        game = self.config.game_path
        dirs: list[str] = []
        seen: set[str] = set()
        for d in [*self._scan_folders, game.get("charaFemale"), game.get("charaMale")]:
            if d and (key := os.path.normcase(os.path.realpath(str(d)))) not in seen:
                seen.add(key)
                dirs.append(str(d))
        settings["CharaDirs"] = dirs
        return settings

    @staticmethod
    def _extra_details(path: Path) -> list[tuple[str, str]]:
        """Character name, for the dialog's Details window (other cards have none)."""
        first, last = _read_names(path)
        return [(t("dialog.review.detail_character"),
                 f"{last} {first}".strip() or t("dialog.review.no_name"))]

    def _other_folder(self, custom: str, key: str) -> Path | None:
        """The scene or coordinate folder: the custom one, else the game's."""
        if custom and custom.strip():
            folder = Path(custom)
            if not folder.is_dir():
                raise InputError(f"Custom directory does not exist: {folder}", tag=TAG)
            return folder
        default = self.config.game_path.get(key)
        return Path(default) if default else None

    def _scan(self, chara_folders: list[Path]) -> Callable[[int], tuple[list[ReviewGroup], list[ReviewTab]]]:
        """Read the cards once. Returns percent -> (groups, tabs), which only matches them."""
        scene_dir = self._other_folder(self.scene_dir_str, "scene")
        coord_dir = self._other_folder(self.coord_dir_str, "coordinate")

        other_mode = None       # the other character modes don't depend on the similarity
        if self.mode == MODE_CHARACTER:
            charas = similar_assets.scan(chara_folders, similar_assets.CHARACTER, self.use_cache)
        else:
            other_mode = [replace(g, tab=similar_assets.CHARACTER) for g in build_groups(
                self.mode, _Scanner(self.mode, self.use_cache).scan(chara_folders))]
        scenes = similar_assets.scan(
            [scene_dir] if scene_dir else [], similar_assets.SCENE, self.use_cache)
        outfits = similar_assets.scan(
            [coord_dir] if coord_dir else [], similar_assets.OUTFIT, self.use_cache)

        def find(percent: int) -> tuple[list[ReviewGroup], list[ReviewTab]]:
            threshold = percent / 100
            if other_mode is None:
                chara, chara_summary = character_groups(charas, threshold)
            else:
                chara = other_mode
                chara_summary = t("dialog.review.summary", total=len(chara),
                                  files=sum(len(g.paths) for g in chara))
            scene, scene_summary = scene_groups(scenes, threshold)
            outfit, outfit_summary = outfit_groups(outfits, threshold)
            tabs = [ReviewTab(similar_assets.SCENE, t("dialog.review.tab_scene"), scene_summary),
                    ReviewTab(similar_assets.CHARACTER, t("dialog.review.tab_character"), chara_summary),
                    ReviewTab(similar_assets.OUTFIT, t("dialog.review.tab_outfit"), outfit_summary)]
            return scene + chara + outfit, tabs

        return find

    def run(self) -> None:
        folders = resolve_chara_dirs(self.config.game_path, self.chara_dir_str, TAG)
        self._scan_folders = folders
        self.log_start(TAG, ", ".join(str(f) for f in folders))
        logger.info(TAG, f"Match by  : {self.mode}")
        logger.info(TAG, f"Use cache : {self.use_cache}")

        find = self._scan(folders)
        groups, tabs = find(SIMILARITY_DEFAULT)
        # Nothing at the default may still match further down the slider.
        if not groups and not find(SIMILARITY_MIN)[0]:
            groups = None
        logger.line()
        if groups is None:
            logger.success(TAG, "No similar cards found")
            return
        counts = ", ".join(f"{sum(g.tab == tab.key for g in groups)} {tab.key}" for tab in tabs)
        logger.info(TAG, f"Groups of similar cards: {counts} - opening the review dialog...")

        from kkafio.dialogs.similar_cards import review_dialog
        selected = review_dialog(t("dialog.review.title"), groups, keep_choices(), select_keep,
                                 self._extra_details, tabs, similar_assets.CHARACTER,
                                 SimilaritySlider(find, SIMILARITY_DEFAULT,
                                                  SIMILARITY_MIN, SIMILARITY_MAX))
        if not selected:
            logger.info(TAG, "Nothing selected - nothing was deleted")
            return

        logger.info(TAG, f"{len(selected)} card(s) selected - handing them to Delete Cards")
        from kkafio.tasks.delete_cards import DeleteCards
        DeleteCards(self.config, self.file_manager,
                    settings=self._delete_cards_settings(selected)).run()
