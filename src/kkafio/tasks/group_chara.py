"""
group_chara.py — Group character cards into folders by series, with an LLM.

Grouping by hand (typing each character's series in a library dialog) is not part of this task;
it lives in the Organize Library task (see organize_library.py and dialogs/library/).

With "Resolve Locally" on, a card whose name matches exactly one
character in the indexes, or one of several with the card's own birthMonth / birthDay or hair colour, is
assigned that character's series without asking the LLM; see resolve_locally().

Workflow (all handled inside run()):
1. export() scans the folder for KK chara PNGs and builds a JSON dict
   {key: ""} where key encodes lastname + firstname + nickname + personality + hair colour. With the
   default (game) chara folders, both female/ and male/ are scanned.
2. run() shows a native Copy/Paste dialog (src/kkafio/dialogs/llm.py) with the
   prompt + JSON. The user copies it into their LLM, pastes the reply back
   into the dialog, and clicks Paste.
3. process(folder_path, json_str) takes that JSON response (key → series
   folder name), finds all matching chara PNGs, and moves each one into
   <chara_folder>/<series>/<filename>, inside the same folder (female/ or
   male/) the card was found in.
"""


import json
import shutil
from pathlib import Path
from typing import Optional, Sequence

from kkloader import KoikatuCharaData

from kkafio.tasks.base_task import BaseTask, DEFAULT_LLM_WEBSITE_URL, DEFAULT_LLM_BATCH_SIZE, resolve_folder_rows, DEFAULT_CHARA_ROWS
from kkafio.cards.cache_io import file_fp
from kkafio.cards.chara.chara_key import chara_info, key_of
from kkafio.cards.chara.chara_info_cache import CharaInfoCache
from kkafio.indices.agv import Candidate
from kkafio.cards.chara import output_language, prompt_language, key_norm
from kkafio.cards.classifier import CHARA_CARD_TYPES, get_card_type
from kkafio.core.folder_names import safe_folder_name
from kkafio.core.i18n import t
from kkafio.core.logger import logger

# ---------------------------------------------------------------------------
# Prompt template
# ---------------------------------------------------------------------------

TAG = "GRPCHARA"
PROMPT_TEMPLATE = prompt_language.GROUP_DEFAULT_PROMPT

def add_index_hints(json_str: str, lang: str,
                    narrowed: dict[str, list[Candidate]] | None = None) -> str:
    """Turn export()'s {key: ""} into {key: {"series": "", "hints": [...]}} for the LLM.

    "hints" lists up to 5 candidate characters from the character indexes (gacha first, then the
    anime, games, vtubers index) as "Last, First (Series)", most popular first, in the index language `lang`
    (English where an index has none). Every card is sent, and a card the indexes don't know
    gets an empty list. `narrowed` (from resolve_locally) maps a key to the only candidates
    to list for it, instead of everything the indexes have under that name."""
    from kkafio.indices import chara
    if not json_str or not chara.available():
        return json_str
    out: dict[str, dict] = {}
    hinted = 0
    for key, value in json.loads(json_str).items():
        h = [c.hint for c in narrowed[key]] if narrowed and key in narrowed else chara.hints(key, lang)
        hinted += bool(h)
        out[key] = {"series": value, "hints": h}
    logger.info(TAG, f"Character index: {hinted} of {len(out)} character(s) have hints")
    return json.dumps(out, indent=4, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Resolve Locally — decide the easy cards without the LLM
# ---------------------------------------------------------------------------

Birth = tuple[Optional[int], Optional[int]]          # (birthMonth, birthDay) of a card


def resolve_locally(cards: dict[str, set[Birth]], lang: str,
                    ) -> tuple[dict[tuple[str, Birth], str], dict[str, list[Candidate]]]:
    """Decide which cards need no LLM.

    `cards` maps every key to the birthdays of the cards that have it (a key is not unique
    to one card). For each (key, birthday) the indexes' candidates are weighed:

    - exactly one candidate -> it is the character;
    - several -> the character is the one candidate whose birthMonth and birthDay are the
      card's; if that doesn't settle it, the one whose hair colour alone fits the card's (see
      chara.decide).

    A character's series is its first one, in `lang`. If the index has no title for it in
    `lang`, the card is not resolved; the LLM is given that character as the only hint instead.

    Returns (resolved: {(key, birthday): series}, narrowed: {key: [the only candidates to hint]}).
    `narrowed` only holds keys whose every undecided card was narrowed this way; the other
    keys keep their full hint list.
    """
    from kkafio.indices import chara
    resolved: dict[tuple[str, Birth], str] = {}
    narrowed: dict[str, list[Candidate]] = {}
    for key, births in cards.items():
        cands = chara.lookup(key, lang, limit=chara.RESOLVE_CANDIDATES)
        if not cands:
            continue
        undecided_full = False
        picked: list[Candidate] = []
        for birth in births:
            c = chara.decide(cands, birth, chara.card_hair(key))
            if c is None or not c.series:
                undecided_full = True
            elif c.series_native:
                resolved[(key, birth)] = c.series[0]
            elif c not in picked:
                picked.append(c)
        if picked and not undecided_full:
            narrowed[key] = picked
    return resolved, narrowed


def keys_left_for_llm(json_str: str, cards: dict[str, set[Birth]],
                      resolved: dict[tuple[str, Birth], str]) -> str:
    """export()'s JSON without the keys whose every card was resolved locally."""
    keep = {k for k, births in cards.items() if any((k, b) not in resolved for b in births)}
    return json.dumps({k: v for k, v in json.loads(json_str).items() if k in keep},
                      indent=4, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Collapse keys that are the same character (outfit / creator / version variants)
# ---------------------------------------------------------------------------

def collapse_for_llm(json_str: str) -> tuple[str, dict[str, list[str]]]:
    """Keep one key per character (see key_norm.collapse_keys) in the JSON sent to the LLM.
    Returns (json, {representative key: every key it stands for})."""
    out, members = key_norm.collapse_json(json_str)
    before = len(json.loads(json_str))
    if before != len(members):
        logger.info(TAG, f"Merged {before - len(members)} variant key(s) of the same character "
                         f"({before} -> {len(members)} sent to the LLM)")
    return out, members


def expand_llm_response(response: str, members: dict[str, list[str]]) -> str:
    """Fan the LLM's answer for a representative key out to all the keys it stands for."""
    return key_norm.expand_json(response, members)


# ---------------------------------------------------------------------------
# Colour helper
# ---------------------------------------------------------------------------

def _as_folder_list(folders: Path | Sequence[Path]) -> list[Path]:
    if isinstance(folders, (str, Path)):
        return [Path(folders)]
    return [Path(f) for f in folders]


def _list_pngs(folders: Sequence[Path], include_subfolders: bool) -> list[Path]:
    pngs: list[Path] = []
    for folder in folders:
        pngs.extend(folder.rglob("*.png") if include_subfolders else folder.glob("*.png"))
    return pngs


def read_card(png: Path, info_cache: CharaInfoCache) -> tuple[Path, str | None, Birth | None]:
    """Read, classify and build the key and birthday for one PNG, or take them from the
    cache. Returns (png, key, birthday): key None = not a chara card, "__error__<why>" = it
    couldn't be read. Runs in a thread pool worker."""
    try:
        fp = file_fp(png)
        hit, info = info_cache.lookup(png, fp)
        if hit:
            if info is None:
                return png, None, None                    # cached as "not a chara card"
            return png, key_of(info), info.birth
        raw = png.read_bytes()
        if get_card_type(raw) not in CHARA_CARD_TYPES:
            info_cache.put(png, fp, None)
            return png, None, None  # not a chara card — skip silently
        kc   = KoikatuCharaData.load(raw)
        info = chara_info(kc)
        info_cache.put(png, fp, info)
        return png, key_of(info), info.birth
    except Exception as e:
        return png, f"__error__{e}", None


# ---------------------------------------------------------------------------
# Export — build prompt + JSON, return as string for the clipboard
# ---------------------------------------------------------------------------

def export(folders: Path | Sequence[Path], include_subfolders: bool = False,
           use_cache: bool = True, birthdays: dict[str, set[Birth]] | None = None) -> str:
    """Scan the given chara folder(s) for chara PNGs and return the character-key JSON.

    Args:
        include_subfolders: When False (default) only scans the top-level folder,
                            skipping already-sorted cards in subfolders.
                            When True scans recursively.
        use_cache: Reuse each card's identity from kkafio_chara_info_cache.json when the file
                   hasn't changed (mtime + size), instead of re-parsing it.
        birthdays: If given (an empty dict), it is filled with {key: {(birthMonth, birthDay),
                   ...}} for the cards found. Each card's birthday is always cached with its other identity fields.

    Returns only the JSON block (no prompt) — the caller splices its own
    prompt text in front, same pattern as rename_chara.export().
    """
    folder_list = _as_folder_list(folders)
    characters: dict[str, str] = {}

    png_files = _list_pngs(folder_list, include_subfolders)

    logger.info(TAG, f"Scanning {len(png_files)} PNG file(s) in "
                         + ", ".join(str(f) for f in folder_list)
                         + (" (top-level only)" if not include_subfolders else " (recursive)"))

    info_cache = CharaInfoCache(folder_list, use_cache, TAG)

    import os
    from concurrent.futures import ThreadPoolExecutor, as_completed
    workers = min(32, (os.cpu_count() or 4) * 2)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(read_card, png, info_cache): png for png in png_files}
        for future in as_completed(futures):
            png, result, birth = future.result()
            if result is None:
                pass                    # not a chara card — skip
            elif result.startswith("__error__"):
                logger.warning(TAG, f"Could not process {png.name}: {result[9:]}")
            else:
                characters.setdefault(result, "")
                if birthdays is not None:
                    birthdays.setdefault(result, set()).add(birth or (None, None))

    if use_cache:
        logger.info(TAG, f"Key cache: {info_cache.summary()}")
        info_cache.save()

    if not characters:
        logger.warning(TAG, "No readable character cards found")
        return ""

    json_str = json.dumps(characters, indent=4, ensure_ascii=False)

    logger.success(TAG,
        f"Found {len(characters)} unique character(s). Copy the text and paste it into your LLM.")
    return json_str


# ---------------------------------------------------------------------------
# Process — read the LLM JSON response and move files
# ---------------------------------------------------------------------------


def move_card(png: Path, dest_dir: Path, series_folder: str, info_cache: CharaInfoCache,
              tag: str = TAG) -> Path | None:
    """Move `png` into the existing folder `dest_dir` (a file name already taken there gets
    _1, _2, ... added), keeping the chara info cache in step. Returns where it went, or None (after
    a warning, under `tag`) if it couldn't be moved."""
    dest = dest_dir / png.name
    if dest.exists():
        stem, suffix = png.stem, png.suffix
        counter = 1
        while dest.exists():
            dest = dest_dir / f"{stem}_{counter}{suffix}"
            counter += 1
    try:
        shutil.move(str(png), str(dest))
        info_cache.moved(png, dest)
        logger.success(tag, f"Moved {png.name} -> {series_folder}/")
        return dest
    except Exception as e:
        logger.warning(tag, f"Could not move {png.name}: {e}")
        return None


def process(folders: Path | Sequence[Path], json_str: str, include_subfolders: bool = False,
            use_cache: bool = True,
            series_language: str | None = None,
            local: dict[tuple[str, Birth], str] | None = None) -> None:
    """Move chara PNGs into series subfolders based on the LLM JSON response.

    Each card is moved into <its own folder>/<series>/ — so with the game's
    female/ and male/ folders, a card never leaves the one it's in.

    include_subfolders must match what export() was given: when True, cards
    already sitting in subfolders are regrouped too; when False only
    top-level cards are touched.

    use_cache: take each card's identity from kkafio_chara_info_cache.json when the file is
    unchanged, and keep that cache in step with the moves (a moved card's entry follows
    it to its new folder) so the next run doesn't have to read the cards again.

    series_language: snap every series name to its canonical gacha-game or anime, games, vtubers index title in
    this language (unknown names are left as they are). None: leave the names alone.

    local: {(key, (birthMonth, birthDay)): series} from resolve_locally(). A card with such an
    entry goes to that series whatever the response says; the others follow the response.
    """
    folder_list = _as_folder_list(folders)

    # Parse the LLM response — strip markdown fences if the user forgot
    clean = json_str.strip()
    if clean.startswith("```"):
        clean = "\n".join(clean.splitlines()[1:])
    if clean.endswith("```"):
        clean = "\n".join(clean.splitlines()[:-1])

    try:
        raw = json.loads(clean) if clean else {}
    except json.JSONDecodeError as e:
        logger.warning(TAG, f"Could not parse response JSON: {e}")
        return
    # A value is the series name; an LLM that echoed {"series": ..., "hints": ...} is fine too.
    mapping: dict[str, str] = {k: v.get("series", "") if isinstance(v, dict) else v
                               for k, v in raw.items()}
    if series_language:
        from kkafio.indices import chara
        mapping = {k: chara.canonical_series(v, series_language) if isinstance(v, str) else v
                   for k, v in mapping.items()}

    # Build reverse map: key -> destination folder name (skip empty values)
    dest_map = {
        key: safe_folder_name(series)
        for key, series in mapping.items()
        if series and series.strip()
    }

    local_dest = {kb: safe_folder_name(series) for kb, series in (local or {}).items()}
    local_dest = {kb: folder for kb, folder in local_dest.items() if folder}

    if not dest_map and not local_dest:
        logger.warning(TAG, "No series assignments found in response — nothing to do")
        return

    logger.info(TAG,
        f"Processing {len(dest_map)} assignment(s)"
        + (f" and {len(local_dest)} resolved locally" if local_dest else "") + " in "
        + ", ".join(str(f) for f in folder_list))

    # Pair every card with the root folder it was found under, so it's
    # regrouped inside that same root.
    png_files = [(root, png)
                 for root in folder_list
                 for png in (root.rglob("*.png") if include_subfolders else root.glob("*.png"))]
    moved = 0
    skipped = 0
    info_cache = CharaInfoCache(folder_list, use_cache, TAG)

    try:
        for folder_path, png in png_files:
            # Pre-filter: skip non-chara-card files before passing to kkloader
            try:
                fp = file_fp(png)
                hit, info = info_cache.lookup(png, fp)
                if not hit:
                    raw = png.read_bytes()
                    if get_card_type(raw) not in CHARA_CARD_TYPES:
                        info_cache.put(png, fp, None)
                        skipped += 1
                        continue
                    kc   = KoikatuCharaData.load(raw)
                    info = chara_info(kc)
                    info_cache.put(png, fp, info)
                elif info is None:
                    skipped += 1          # cached as "not a chara card"
                    continue
                key, birth = key_of(info), info.birth
            except Exception as e:
                logger.warning(TAG, f"Could not read {png.name}: {e}")
                skipped += 1
                continue

            series_folder = (local_dest.get((key, birth or (None, None)))
                             if local_dest else None) or dest_map.get(key)
            if not series_folder:
                skipped += 1
                continue

            dest_dir = folder_path / series_folder
            if png.parent == dest_dir:
                skipped += 1          # already in the right series folder
                continue
            dest_dir.mkdir(parents=True, exist_ok=True)
            if move_card(png, dest_dir, series_folder, info_cache) is not None:
                moved += 1
            else:
                skipped += 1
    finally:
        # Saved even if the run is stopped part-way, so what was moved/learned so far isn't lost.
        if use_cache:
            logger.info(TAG, f"Key cache: {info_cache.summary()}")
            info_cache.save()

    logger.line()
    logger.success(TAG, f"Done — moved: {moved}, skipped/unassigned: {skipped}")


# ---------------------------------------------------------------------------
# Task class
# ---------------------------------------------------------------------------

class GroupChara(BaseTask):
    def __init__(self, config, file_manager):
        super().__init__(config, file_manager)
        cfg = self.config.group_chara
        self.chara_dirs : list[str] = cfg.get("CharaDirs", DEFAULT_CHARA_ROWS)
        self.include_subfolders : bool = cfg.get("IncludeSubfolders", False)
        self.prompt              : str  = cfg.get("Prompt", "") or PROMPT_TEMPLATE
        self.use_custom_prompt   : bool = cfg.get("UseCustomPrompt", False)
        self.use_cache           : bool = cfg.get("UseCache", True)
        self.output_language      : str  = cfg.get("OutputLanguage", output_language.DEFAULT_LANGUAGE)
        self.resolve_locally     : bool = cfg.get("ResolveLocally", True)
        self.use_llm             : bool = cfg.get("UseLlm", True)
        self.use_index_hints     : bool = cfg.get("UseIndexHints", True)
        self.llm_batch_size      : int  = int(cfg.get("LlmBatchSize", DEFAULT_LLM_BATCH_SIZE))
        self.open_llm_website : bool = cfg.get("OpenLlmWebsite", True)
        self.llm_website_url  : str  = cfg.get("LlmWebsiteUrl", "") or DEFAULT_LLM_WEBSITE_URL

    def run(self) -> None:
        folders = resolve_folder_rows(self.config, self.chara_dirs, TAG, chara=True)

        self.log_start(TAG, ", ".join(str(f) for f in folders))
        logger.info(TAG, f"Use cache: {self.use_cache}")

        output_lang = output_language.resolve(self.output_language, TAG)
        prompt = prompt_language.resolve(
            self.use_custom_prompt, self.prompt, prompt_language.GROUP, TAG, output_lang)
        self._run_llm(folders, output_lang, prompt)

    def _run_llm(self, folders: list[Path], output_lang: str, prompt: str | None = None) -> bool:
        """Resolve locally and/or ask the LLM. False if there was nothing to do or the dialog
        was cancelled."""
        prompt = self.prompt if prompt is None else prompt
        resolve = self.resolve_locally
        hints = self.use_llm and self.use_index_hints
        logger.info(TAG, f"Resolve locally: {resolve}, LLM: {self.use_llm}, index hints: {hints}")
        if not resolve and not self.use_llm:
            logger.warning(TAG, "Neither Resolve Locally nor LLM can be used — nothing to do.")
            return False

        birthdays: dict[str, set[Birth]] | None = {} if resolve else None
        json_str = export(folders, include_subfolders=self.include_subfolders,
                          use_cache=self.use_cache, birthdays=birthdays)
        if not json_str:
            return False

        local: dict[tuple[str, Birth], str] = {}
        narrowed: dict[str, list[Candidate]] = {}
        if resolve or hints:
            from kkafio.indices import chara
            chara.refresh(TAG)
            if not chara.supports(output_lang):
                logger.info(TAG, f"The character indexes have no {output_lang} text — using English.")
            if resolve and chara.available():
                local, narrowed = resolve_locally(birthdays, output_lang)
                cards_n = sum(len(b) for b in birthdays.values())
                logger.info(TAG, f"Resolved locally: {len(local)} of {cards_n} character/birthday "
                                     f"combination(s); {len(narrowed)} key(s) hinted with only the "
                                     f"matching character")
                json_str = keys_left_for_llm(json_str, birthdays, local)
            if hints and json.loads(json_str):
                json_str = add_index_hints(json_str, output_lang, narrowed)

        if not json.loads(json_str):
            logger.success(TAG, "Every character was resolved locally — the LLM is not needed.")
            process(folders, "{}", include_subfolders=self.include_subfolders,
                    use_cache=self.use_cache, series_language=output_lang, local=local)
            return True

        if not self.use_llm:
            logger.info(TAG, "LLM is off — cards not resolved locally are left where they are.")
            process(folders, "{}", include_subfolders=self.include_subfolders,
                    use_cache=self.use_cache, series_language=output_lang, local=local)
            return True

        json_str, members = collapse_for_llm(json_str)

        def apply(answers: dict) -> None:
            # `local` goes along every time: with Include Subfolders, a card already moved by
            # it is scanned again and must not follow the LLM's answer for the same key.
            response = expand_llm_response(json.dumps(answers, ensure_ascii=False), members)
            process(folders, response, include_subfolders=self.include_subfolders,
                    use_cache=self.use_cache, series_language=output_lang if hints else None,
                    local=local)

        if local:                                   # these don't wait for the LLM
            process(folders, "{}", include_subfolders=self.include_subfolders,
                    use_cache=self.use_cache, local=local)

        from kkafio.dialogs.llm import ask_in_batches, open_llm_website
        if self.open_llm_website:
            open_llm_website(TAG, self.llm_website_url)
        answered = ask_in_batches(TAG, t("dialog.llm.group_title"), prompt, json_str,
                                  self.llm_batch_size, apply)
        return answered or bool(local)
