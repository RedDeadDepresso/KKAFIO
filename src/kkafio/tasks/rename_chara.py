"""
rename_chara.py — Translate KK character card names to English using an LLM.

By default updates card metadata (Parameter.lastname/firstname/nickname).
Optionally also renames the PNG file on disk.

LLM response format — values are dicts:
  {
    "key": {"lastname": "Tohsaka", "firstname": "Rin", "nickname": "Rin"},
    "unknown key":        {"lastname": "", "firstname": "", "nickname": ""}
  }

Caches (both in the scanned folder):
  kkafio_rename_cache.json    the LLM's translations (key -> names), merged on every run
  kkafio_chara_info_cache.json each card's identity fields, so unchanged cards aren't
                              re-parsed on the next run (the "Use Cache" option; shared
                              with Group Characters, see kkafio.cards.chara.chara_info_cache)
"""

from __future__ import annotations

import json
import re
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from kkloader import KoikatuCharaData

from kkafio.tasks.base_task import BaseTask, DEFAULT_LLM_WEBSITE_URL, resolve_chara_dirs
from kkafio.cards.cache_io import file_fp
from kkafio.cards.chara.chara_key import chara_info, key_of
from kkafio.cards.chara.chara_info_cache import CharaInfoCache
from kkafio.cards.chara import index_language, prompt_language, key_norm
from kkafio.cards.classifier import CHARA_CARD_TYPES, get_card_type
from kkafio.core.i18n import t
from kkafio.core.logger import logger

CACHE_FILENAME = "kkafio_rename_cache.json"

PROMPT_TEMPLATE = prompt_language.RENAME_DEFAULT_PROMPT

_EMPTY_NAME: dict[str, str] = {"lastname": "", "firstname": "", "nickname": ""}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _safe(s: str) -> str:
    """Make a name safe to use as a Windows file name stem.

    Removes illegal characters and control characters, then strips trailing
    dots *and* spaces together (Windows silently drops both, so stripping
    them in one pass avoids e.g. "Name ." -> "Name " surviving), and
    prefixes reserved device names (CON, NUL, COM1, ...) with an underscore.
    """
    s = "".join(ch for ch in s if ch not in '\\/:*?"<>|' and ord(ch) >= 32)
    s = s.strip().rstrip(". ").lstrip()
    if s.split(".")[0].upper() in _WIN_RESERVED:
        s = f"_{s}"
    return s


def _fold(name: str) -> str:
    """Key for comparing file names the way a case-insensitive filesystem does."""
    return name.casefold()


def _rename_collides(png: Path, candidate: str, used: dict[str, int]) -> bool:
    """True if renaming `png` to `<candidate>.png` in its own folder would
    collide with another file.

    `used` maps the case-folded stem of every file in that folder (kept
    up to date as this run renames files) to how many files hold it.
    """
    target = png.parent / f"{candidate}.png"
    if target.exists():
        # On a case-insensitive filesystem "Alice.png" exists when we are
        # "alice.png" — that's this same file (a case-only rename), not a
        # collision. Anything else that exists is a real one and must never
        # be overwritten (a POSIX rename silently replaces the target).
        try:
            return not os.path.samefile(target, png)
        except OSError:
            return True
    key = _fold(candidate)
    # Stems held by other files here (sidecars, or cards renamed earlier this
    # run), compared case-insensitively. This card's own stem doesn't count
    # against it.
    return key != _fold(png.stem) and key in used


_COLLISION_SUFFIX = re.compile(r"_\d+$")


def _known_stems(cache: dict) -> set[str]:
    """Case-folded file stems of every named character in the cache."""
    stems = {_fold(_stem_for(v)) for v in cache.values() if _name_known(v)}
    stems.discard("")
    return stems


def _already_renamed(stem: str, known_stems: set[str]) -> bool:
    """True if a file stem is a known translated name, compared
    case-insensitively, optionally followed by the `_<n>` suffix added when a
    rename collides with an existing file (Alice_Smith, Alice_Smith_1, ...)."""
    folded = _fold(stem)
    return folded in known_stems or _COLLISION_SUFFIX.sub("", folded) in known_stems


def _metadata_current(kc, last: str, first: str, nickname: str) -> bool:
    """True if the card already carries exactly these names, so rewriting its
    metadata would change nothing."""
    try:
        p = kc["Parameter"]
        return (str(p["lastname"]).strip()  == last
                and str(p["firstname"]).strip() == first
                and str(p["nickname"]).strip()  == nickname)
    except Exception:
        return False


def _name_known(d: dict) -> bool:
    return any(d.get(k, "").strip() for k in ("lastname", "firstname", "nickname"))


def _stem_for(d: dict) -> str:
    last  = d.get("lastname", "").strip()
    first = d.get("firstname", "").strip()
    if last and first:
        return f"{last}_{first}"
    return last or first or ""


# ---------------------------------------------------------------------------
# Character-index hints (gacha index, then the anime, games, vtubers index)
# ---------------------------------------------------------------------------

def add_index_hints(json_str: str, lang: str) -> str:
    """Add a "hints" list to every entry of export()'s JSON for the LLM.

    "hints" lists up to 5 candidate characters from the character indexes (gacha first, then the
    anime, games, vtubers index) as "Last, First (Series)", most popular first, in the index language `lang`
    (English where an index has none). Every card is sent, and a card the indexes don't know
    gets an empty list."""
    from kkafio.indices import chara
    if not json_str or not chara.available():
        return json_str
    out: dict[str, dict] = {}
    hinted = 0
    for key, value in json.loads(json_str).items():
        h = chara.hints(key, lang)
        hinted += bool(h)
        out[key] = {**value, "hints": h}
    logger.info("RENAME", f"Character index: {hinted} of {len(out)} character(s) have hints")
    return json.dumps(out, indent=4, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Resolve Locally — name the easy characters without the LLM
# ---------------------------------------------------------------------------

def resolve_locally(birthdays: dict, lang: str) -> dict[str, dict[str, str]]:
    """{key: {"lastname", "firstname", "nickname"}} for the keys whose every card is the same
    single character in the indexes (see chara.narrow). Names are in `lang` where the index
    has them; the nickname is the first name."""
    from kkafio.indices import chara
    out: dict[str, dict[str, str]] = {}
    for key, births in birthdays.items():
        found = chara.narrow(key, births, lang)
        if len(found) != 1:
            continue                      # unknown, or cards of one key are different characters
        last, first = found[0].lastname, found[0].firstname
        if last or first:
            out[key] = {"lastname": last, "firstname": first, "nickname": first or last}
    return out


# ---------------------------------------------------------------------------
# Collapse keys that are the same character (outfit / creator / version variants)
# ---------------------------------------------------------------------------

def collapse_for_llm(json_str: str, birthdays: dict | None = None) -> tuple[str, dict[str, list[str]]]:
    """Keep one key per character in the JSON sent to the LLM; its answer is copied to the
    other keys afterwards (key_norm.expand_json). The nickname counts for the match, since every
    key gets its own translated nickname. `birthdays` (from export) is updated in place so a kept
    key also carries the birthdays of the keys merged into it (Resolve Locally weighs them all).
    Returns (json, {representative key: every key it stands for})."""
    out, members = key_norm.collapse_json(json_str, include_nick=True)
    before = len(json.loads(json_str))
    if birthdays is not None:
        for rep, keys in members.items():
            for k in keys[1:]:
                birthdays.setdefault(rep, set()).update(birthdays.get(k, ()))
    if before != len(members):
        logger.info("RENAME", f"Merged {before - len(members)} variant key(s) of the same character "
                              f"({before} -> {len(members)} sent to the LLM)")
    return out, members


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

def _load_cache(folder: Path) -> dict:
    try:
        return json.loads((folder / CACHE_FILENAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning("RENAME", f"Could not load cache: {e}")
        return {}


def _save_cache(folder: Path, cache: dict) -> None:
    try:
        # Atomic + compact — same reasoning as the other on-disk caches in
        # this codebase (see kkafio.cards.cache_io.atomic_write_json): a plain
        # write_text() can leave a truncated, unreadable cache behind if
        # interrupted, and indent=2 is pure size overhead for a file only
        # ever read back by json.loads(). Kept sorted by key still, since
        # that (unlike indentation) actually helps a human skim or diff it.
        from kkafio.cards.cache_io import atomic_write_json
        atomic_write_json(folder / CACHE_FILENAME, dict(sorted(cache.items())))
    except Exception as e:
        logger.warning("RENAME", f"Could not save cache: {e}")


def _merge_cache(cache: dict, response: dict) -> dict:
    merged = dict(cache)
    for key, nd in response.items():
        if not isinstance(nd, dict):
            continue
        sanitised = {k: _safe(nd.get(k, "")) for k in ("lastname", "firstname", "nickname")}
        if _name_known(sanitised) or key not in merged:
            merged[key] = sanitised
    return merged


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _as_folder_list(folders) -> list[Path]:
    if isinstance(folders, (str, Path)):
        return [Path(folders)]
    return [Path(f) for f in folders]


def export(folders, skip_already_renamed: bool = True, use_cache: bool = True,
           birthdays: dict | None = None) -> str:
    """Scan one or more chara folders and return the JSON of characters still
    to translate (names already in any folder's cache are left out).

    birthdays: if given (an empty dict), filled with {key: {(birthMonth, birthDay), ...}} for the
    characters returned."""
    folder_list = _as_folder_list(folders)
    cache: dict = {}
    for folder in folder_list:
        cache.update(_load_cache(folder))
    known_stems = _known_stems(cache)
    png_files   = [png for folder in folder_list for png in folder.rglob("*.png")]
    logger.info("RENAME", f"Scanning {len(png_files)} PNG file(s) in "
                          + ", ".join(str(f) for f in folder_list))

    info_cache = CharaInfoCache(folder_list, use_cache, "RENAME")

    def _proc(png: Path):
        try:
            if skip_already_renamed and _already_renamed(png.stem, known_stems):
                return png, "__skip__", None
            fp = file_fp(png)
            hit, info = info_cache.lookup(png, fp)
            if hit:
                if info is None:
                    return png, None, None                    # cached as "not a chara card"
                return png, key_of(info), info.birth
            raw = png.read_bytes()
            if get_card_type(raw) not in CHARA_CARD_TYPES:
                info_cache.put(png, fp, None)
                return png, None, None
            kc   = KoikatuCharaData.load(raw)
            info = chara_info(kc)
            info_cache.put(png, fp, info)
            return png, key_of(info), info.birth
        except Exception as e:
            return png, f"__error__{e}", None

    workers = min(32, (os.cpu_count() or 4) * 2)
    to_translate: dict = {}
    skipped = 0

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for future in as_completed({ex.submit(_proc, p): p for p in png_files}):
            png, result, birth = future.result()
            if result == "__skip__":
                skipped += 1
            elif result is None:
                pass
            elif result.startswith("__error__"):
                logger.warning("RENAME", f"Could not process {png.name}: {result[9:]}")
            else:
                cached = cache.get(result)
                if not (cached and _name_known(cached)):
                    to_translate[result] = dict(_EMPTY_NAME)
                    if birthdays is not None:
                        birthdays.setdefault(result, set()).add(birth or (None, None))

    if skipped:
        logger.info("RENAME", f"Skipped {skipped} already-renamed file(s)")
    if use_cache:
        logger.info("RENAME", f"Key cache: {info_cache.summary()}")
        info_cache.save()

    if not to_translate:
        logger.success("RENAME", "All characters already known — nothing to send to LLM.")
        return ""

    logger.success("RENAME",
        f"{len(to_translate)} character(s) to translate "
        f"({len(cache)} already in cache).")
    # Return only the JSON — the caller (Rust or CLI) splices the prompt in front
    return json.dumps(to_translate, indent=4, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Process
# ---------------------------------------------------------------------------

def process(folders, json_str: str,
            skip_already_renamed: bool = True,
            update_metadata: bool = True,
            rename_files: bool = False,
            use_cache: bool = True) -> None:
    """Apply the LLM's JSON response to every card in the given folder(s).

    use_cache: take each card's identity from kkafio_chara_info_cache.json when the file is
    unchanged, and keep that cache in step with what is done to the cards (a renamed
    card's entry follows it; a card whose metadata was rewritten gets its new key)."""
    folder_list = _as_folder_list(folders)

    clean = json_str.strip()
    if clean.startswith("```"):
        clean = "\n".join(clean.splitlines()[1:])
    if clean.endswith("```"):
        clean = "\n".join(clean.splitlines()[:-1])

    try:
        response: dict = json.loads(clean) if clean else {}
    except json.JSONDecodeError as e:
        logger.warning("RENAME", f"Could not parse response JSON: {e}")
        return

    for folder_path in folder_list:
        _process_folder(folder_path, response, skip_already_renamed,
                        update_metadata, rename_files, use_cache)


def _process_folder(folder_path: Path, response: dict,
                    skip_already_renamed: bool,
                    update_metadata: bool,
                    rename_files: bool,
                    use_cache: bool = True) -> None:
    cache = _merge_cache(_load_cache(folder_path), response)
    _save_cache(folder_path, cache)
    logger.info("RENAME", f"Cache updated: {len(cache)} entries")

    known_stems = _known_stems(cache)
    png_files   = list(folder_path.rglob("*.png"))
    logger.info("RENAME", f"Processing {len(png_files)} PNG file(s)")

    updated = renamed = skipped = 0
    # Track used stems per directory so rename collision checks are folder-local.
    # Stems are stored case-folded ("Alice" and "alice" are the same name on
    # Windows and macOS, and would be on any case-insensitive share the cards
    # are later copied to), with a count so a card that shares its stem with a
    # sidecar file (Alice.png / Alice.txt) only frees the stem when nothing
    # else is still using it.
    used_stems_by_dir: dict[Path, dict[str, int]] = {}

    def _dir_stems(d: Path) -> dict[str, int]:
        if d not in used_stems_by_dir:
            counts: dict[str, int] = {}
            for p in d.iterdir():
                if p.is_file():
                    key = _fold(p.stem)
                    counts[key] = counts.get(key, 0) + 1
            used_stems_by_dir[d] = counts
        return used_stems_by_dir[d]

    info_cache = CharaInfoCache([folder_path], use_cache, "RENAME")
    try:
        for png in png_files:
            if skip_already_renamed and _already_renamed(png.stem, known_stems):
                skipped += 1
                continue

            kc = None
            orig_type = None
            try:
                fp = file_fp(png)
                hit, info = info_cache.lookup(png, fp)
                if not hit:
                    raw = png.read_bytes()
                    orig_type = get_card_type(raw)
                    if orig_type not in CHARA_CARD_TYPES:
                        info_cache.put(png, fp, None)
                        skipped += 1
                        continue
                    kc   = KoikatuCharaData.load(raw)
                    info = chara_info(kc)
                    info_cache.put(png, fp, info)
                elif info is None:
                    skipped += 1          # cached as "not a chara card"
                    continue
                key = key_of(info)
            except Exception as e:
                logger.warning("RENAME", f"Could not read {png.name}: {e}")
                skipped += 1
                continue

            nd = cache.get(key)
            if not nd or not _name_known(nd):
                skipped += 1
                continue

            last     = nd.get("lastname", "").strip()
            first    = nd.get("firstname", "").strip()
            nickname = nd.get("nickname", "").strip()

            # With Skip Already Renamed on, a card whose metadata already holds
            # these names isn't rewritten. This is what skips already-updated
            # cards when only the metadata is being updated (file names don't
            # change then, so the file-name check can't tell).
            meta_current = False
            if update_metadata and skip_already_renamed:
                if kc is None:
                    try:
                        raw = png.read_bytes()
                        orig_type = get_card_type(raw)
                        kc = KoikatuCharaData.load(raw)
                    except Exception as e:
                        logger.warning("RENAME", f"Could not read {png.name}: {e}")
                        skipped += 1
                        continue
                meta_current = _metadata_current(kc, last, first, nickname)
                if meta_current and not rename_files:
                    skipped += 1
                    continue

            if update_metadata and not meta_current:
                if kc is None:
                    # The key came from the cache, so the card hasn't been loaded: it has to be
                    # now, to rewrite its metadata.
                    try:
                        raw = png.read_bytes()
                        orig_type = get_card_type(raw)
                        kc = KoikatuCharaData.load(raw)
                    except Exception as e:
                        logger.warning("RENAME", f"Could not read {png.name}: {e}")
                        skipped += 1
                        continue
                # Save to a temp file next to the card and only replace the
                # original once the write has fully succeeded and the result
                # looks like a real, parseable chara card. kc.save() writes
                # in a single pass; saving in place means a crash, a disk-full
                # error, or a bad write partway through leaves the card
                # corrupted with the original gone for good. Going through a
                # temp file + os.replace means the original is only ever
                # touched by the atomic rename at the very end.
                tmp_path = png.with_name(png.name + ".kkafio_rename.tmp")
                try:
                    kc["Parameter"]["lastname"]  = last
                    kc["Parameter"]["firstname"] = first
                    kc["Parameter"]["nickname"]  = nickname
                    kc.save(str(tmp_path))

                    # Sanity-check the written file before trusting it enough to
                    # overwrite the original.
                    # The type must come back exactly as it went in — in
                    # particular a KKS card must still carry its KKS marker
                    # (never silently turn into a KK card the game can't tell
                    # apart from a real one).
                    new_raw = tmp_path.read_bytes()
                    if get_card_type(new_raw) != orig_type:
                        raise ValueError(
                            f"saved file is not the same card type as the original "
                            f"({orig_type.value} -> {get_card_type(new_raw).value})")

                    os.replace(tmp_path, png)
                    # The card's names and its fingerprint just changed.
                    try:
                        info_cache.updated(png, chara_info(kc))
                    except Exception:
                        info_cache.forget(png)
                    logger.info("RENAME",
                        f"Metadata: {png.name} → {last} {first} ({nickname})")
                    updated += 1
                except Exception as e:
                    logger.warning("RENAME", f"Could not update metadata for {png.name}: {e}")
                    skipped += 1
                    continue
                finally:
                    if tmp_path.exists():
                        try:
                            tmp_path.unlink()
                        except OSError:
                            pass

            if rename_files:
                stem = _stem_for(nd)
                if stem:
                    subfolder = png.parent
                    used      = _dir_stems(subfolder)

                    candidate = stem
                    counter   = 1
                    while _rename_collides(png, candidate, used):
                        candidate = f"{stem}_{counter}"
                        counter  += 1
                    new_path = subfolder / f"{candidate}.png"
                    # Compare names exactly (not Path equality, which is
                    # case-insensitive on Windows) so a case-only difference
                    # such as alice.png -> Alice.png is still applied.
                    if new_path.name != png.name:
                        try:
                            png.rename(new_path)
                            info_cache.moved(png, new_path)
                            old_key = _fold(png.stem)
                            used[old_key] = used.get(old_key, 1) - 1
                            if used[old_key] <= 0:
                                used.pop(old_key, None)
                            new_key = _fold(candidate)
                            used[new_key] = used.get(new_key, 0) + 1
                            logger.success("RENAME", f"Renamed: {png.name} → {new_path.name}")
                            renamed += 1
                        except Exception as e:
                            logger.warning("RENAME", f"Could not rename {png.name}: {e}")

    finally:
        # Saved even if the run is stopped part-way, so what was renamed/learned so far isn't lost.
        if use_cache:
            logger.info("RENAME", f"Key cache: {info_cache.summary()}")
            info_cache.save()

    logger.line()
    parts = []
    if update_metadata: parts.append(f"metadata updated: {updated}")
    if rename_files:    parts.append(f"renamed: {renamed}")
    parts.append(f"skipped/unassigned: {skipped}")
    logger.success("RENAME", "Done — " + ", ".join(parts))


# ---------------------------------------------------------------------------
# Task class
# ---------------------------------------------------------------------------

class RenameChara(BaseTask):
    def __init__(self, config, file_manager):
        super().__init__(config, file_manager)
        cfg = self.config.rename_chara
        self.chara_dir_str        : str  = cfg.get("CharaDir", "")
        self.skip_already_renamed : bool = cfg.get("SkipAlreadyRenamed", True)
        self.update_metadata      : bool = cfg.get("UpdateMetadata", False)
        self.rename_files         : bool = cfg.get("RenameFiles", True)
        self.prompt               : str  = cfg.get("Prompt", "") or PROMPT_TEMPLATE
        self.prompt_language      : str  = cfg.get("PromptLanguage", prompt_language.DEFAULT_PROMPT_LANGUAGE)
        self.use_cache            : bool = cfg.get("UseCache", True)
        self.chara_index_language        : str  = cfg.get("CharaIndexLanguage", index_language.DEFAULT_LANGUAGE)
        self.resolve_locally       : bool = cfg.get("ResolveLocally", True)
        self.use_llm               : bool = cfg.get("UseLlm", True)
        self.open_llm_website : bool = cfg.get("OpenLlmWebsite", True)
        self.llm_website_url  : str  = cfg.get("LlmWebsiteUrl", "") or DEFAULT_LLM_WEBSITE_URL

    def run(self) -> None:
        folders = resolve_chara_dirs(self.config.game_path, self.chara_dir_str, "RENAME")

        self.log_start("RENAME", ", ".join(str(f) for f in folders))
        logger.info("RENAME", f"Use cache: {self.use_cache}")

        index_lang = index_language.resolve(self.chara_index_language, "RENAME")
        prompt = prompt_language.resolve(
            self.prompt_language, self.prompt, prompt_language.RENAME, "RENAME", index_lang)
        resolve = self.resolve_locally
        if resolve and not index_lang:
            logger.info("RENAME", "Resolve Locally needs the character indexes (Character Index Language is "
                                  "'no').")
            resolve = False
        logger.info("RENAME", f"Resolve locally: {resolve}, LLM: {self.use_llm}")
        if not resolve and not self.use_llm:
            logger.warning("RENAME", "Neither Resolve Locally nor LLM can be used — nothing to do.")
            return

        birthdays: dict | None = {} if resolve else None
        json_str = export(folders, skip_already_renamed=self.skip_already_renamed,
                          use_cache=self.use_cache, birthdays=birthdays)
        if not json_str:
            return

        json_str, members = collapse_for_llm(json_str, birthdays)

        local: dict[str, dict[str, str]] = {}
        if index_lang:
            from kkafio.indices import chara
            chara.refresh("RENAME")
            if not chara.supports(index_lang):
                logger.info("RENAME", f"The character indexes have no {index_lang} text — using English.")
            if resolve and chara.available():
                local = resolve_locally(birthdays, index_lang)
                logger.info("RENAME", f"Resolved locally: {len(local)} of {len(birthdays)} character(s)")
                json_str = json.dumps({k: v for k, v in json.loads(json_str).items() if k not in local},
                                      indent=4, ensure_ascii=False)

        response = ""
        if self.use_llm and json.loads(json_str):
            if index_lang:
                json_str = add_index_hints(json_str, index_lang)
            prompt_text = prompt.rstrip("\n") + "\n" + json_str

            from kkafio.dialogs.llm import llm_dialog, open_llm_website
            if self.open_llm_website:
                open_llm_website("RENAME", self.llm_website_url)
            response = llm_dialog(t("dialog.llm.rename_title"), prompt_text)
            if not response or not response.strip():
                logger.warning("RENAME", "Dialog cancelled or empty response — nothing to do.")
                return
        elif not local:
            logger.warning("RENAME", "No character was resolved locally — nothing to do.")
            return

        if local:
            clean = response.strip()
            if clean.startswith("```"):
                clean = "\n".join(clean.splitlines()[1:])
            if clean.endswith("```"):
                clean = "\n".join(clean.splitlines()[:-1])
            try:
                answers = json.loads(clean) if clean else {}
            except json.JSONDecodeError as e:
                logger.warning("RENAME", f"Could not parse response JSON: {e}")
                answers = {}
            response = json.dumps({**answers, **local}, ensure_ascii=False)
        response = key_norm.expand_json(response, members)

        process(folders, response,
                skip_already_renamed=self.skip_already_renamed,
                update_metadata=self.update_metadata,
                rename_files=self.rename_files,
                use_cache=self.use_cache)