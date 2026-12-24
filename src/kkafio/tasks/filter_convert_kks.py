"""
FilterConvertKKS
================
Scans folders — and/or single PNG files — for PNG character cards and Studio
scenes (first extracting any archives in a folder, recursively — including
archives nested inside other archives — like InstallContents does), optionally
converts Koikatsu Sunshine (KKS) cards and scenes to Koikatsu (KK) format,
then optionally sorts each type into its own folder or sends it to the
Recycle Bin.

Convert    — produce a KK-compatible copy of each KKS card / scene. The copy
            is written alongside its source file; whether it then gets
            moved, deleted, or left in place is decided by KKAction below,
            exactly like any other KK file.
              • Cards  — binary header patch.
              • Scenes — full transcode of the scene data (see the
                "KKS scene transcoder" section below): version rewrite,
                KKS-only fields removed, Text objects dropped, embedded
                chara cards down-converted, background path and Timeline
                owner names fixed. Ported from KoikatsuSceneConverter
                (https://github.com/maguro-alternative/KoikatsuSceneConverter).

KKAction   — what to do with every KK/KKSP card / KK scene found (including
            any KKS card or scene just converted to KK by the option above):
              • Keep   — do nothing, leave it where it is
              • Move   — move it into _KK_card_/
              • Delete — send it to the Recycle Bin

KKSAction  — the same three choices, applied to the original KKS cards and
            scenes (never to their converted copies, which KKAction covers).

Auto       — each of the three options also has an Auto case (the default),
            which depends on the Game Type:

                        Koikatsu / Koikatsu Party        Koikatsu Sunshine
              Convert   convert KKS cards that have no   off
                        KK copy, and every KKS scene
              KKAction  keep                             delete KK/KKSP cards
                                                         that have a KKS copy
              KKSAction delete                           keep

            "Copy" means the same character saved by the other game (see
            kkafio.cards.chara.copies), looked for among every card of the run
            plus the ones already sorted into _KK_card_ / _KKS_card_. So that
            Auto never removes the only version of something, KKAction keeps a
            card whose KKS copy is itself being deleted, and KKSAction keeps a
            card or scene that failed to convert.

InputPaths — the list of what to process. Each row is either a folder (scanned
            recursively, archives extracted), one PNG file (processed as it
            is), or one archive (.zip / .rar / .7z — extracted next to itself
            into a folder named after it, which is then scanned like a listed
            folder, nested archives included). Cards sorted by Move end up in
            a _KK_card_ / _KKS_card_ folder under the folder that was listed,
            under the folder a single file is in, or under an archive's
            extraction folder.
"""

import os
from pathlib import Path

from send2trash import send2trash

from kkafio.cards.chara.copies import CopyIndex, copy_signature
from kkafio.cards.classifier import CardType, get_card_type, is_mod_archive
from kkafio.cards.scenes.kks_scene import convert_kks_scene
from kkafio.cards.scenes.scene_version import (
    _ver,
    AlreadyKKSceneError,
    read_scene_version,
    SceneNotKKSError,
)
from kkafio.core.config import Config, GameType
from kkafio.core.errors import InputError
from kkafio.core.file_manager import FileManager
from kkafio.core.logger import logger
from kkafio.tasks.base_task import DEFAULT_DOWNLOADS_PATH, validate_input_path


ACTION_KEEP   = "Keep"

ACTION_MOVE   = "Move"

ACTION_DELETE = "Delete"

# The extra case of Convert, KKAction and KKSAction: decide by Game Type.
AUTO = "Auto"


# Output folders this task creates. Excluded from the next run's scan so
# re-running it (e.g. as a repeating pipeline step) doesn't re-process
# cards it already sorted on a previous run.
_OUTPUT_FOLDER_NAMES = {"_KKS_card_", "_KK_card_"}

# What a row of InputPaths may be besides a folder: a single file with one of
# these extensions, or an archive with one of the ARCHIVE_EXTENSIONS. Keep in
# sync with the "file_extensions" of the InputPaths option in interface.json
# (it limits what the GUI's file picker offers).
SINGLE_FILE_EXTENSIONS = (".png",)
ARCHIVE_EXTENSIONS = (".zip", ".rar", ".7z")


class FilterConvertKKS:
    def __init__(self, config: Config, file_manager: FileManager):
        self.config          = config
        self.file_manager    = file_manager
        core = getattr(self.config, "config_data", {}).get("Core", {})
        self.is_sunshine      = core.get("GameType") == GameType.KOIKATSU_SUNSHINE.value
        self._resolve_options()
        self.extract_archive  = self.config.filter_convert_kks.get("ExtractArchive", True)
        # One row per thing to process: a folder or a single PNG file.
        paths = self.config.filter_convert_kks.get("InputPaths", [])
        if isinstance(paths, (str, Path)):
            paths = [paths]
        self.input_paths: list[str] = [str(p).strip() for p in paths if p and str(p).strip()]
        self._reset_totals()

    def _resolve_options(self) -> None:
        """Read Convert / KKAction / KKSAction and settle what Auto means for this
        game type. Only "delete KK cards that have a KKS copy" can't be settled
        up front: kk_action stays AUTO for it."""
        cfg = self.config.filter_convert_kks
        convert = cfg.get("Convert", AUTO)
        if isinstance(convert, bool):  # saved while Convert was still a switch
            convert = "Yes" if convert else "No"
        self.convert_missing_only = convert == AUTO
        self.convert = convert == "Yes" or (convert == AUTO and not self.is_sunshine)

        self.kk_action = cfg.get("KKAction", AUTO)
        if self.kk_action == AUTO and not self.is_sunshine:
            self.kk_action = ACTION_KEEP

        kks_action = cfg.get("KKSAction", AUTO)
        self.kks_auto = kks_action == AUTO
        if self.kks_auto:
            kks_action = ACTION_KEEP if self.is_sunshine else ACTION_DELETE
        self.kks_action = kks_action

    @property
    def _needs_copy_matching(self) -> bool:
        return (self.convert and self.convert_missing_only) or self.kk_action == AUTO

    # ------------------------------------------------------------------
    # Card-type helpers
    # ------------------------------------------------------------------

    def get_list(self, folder_path: Path) -> list[Path]:
        out: list[Path] = []
        for f in folder_path.rglob("*.png"):
            if _OUTPUT_FOLDER_NAMES & {p.name for p in f.relative_to(folder_path).parents}:
                continue
            out.append(f)
        return out

    def check_png(self, card_path: Path) -> CardType:
        return get_card_type(card_path.read_bytes())

    @staticmethod
    def _scene_layout(data: bytes) -> str | None:
        """"KKS" / "KK" for a Studio scene, None if the header can't be read.
        get_card_type() can tell that a file is a scene but not which game
        saved it, so this reads the scene version string that follows the
        picture (KKS = 1.1.0.0 or newer)."""
        try:
            version = read_scene_version(data)
        except (SceneNotKKSError, EOFError, ValueError):
            return None
        return "KKS" if _ver(version) >= _ver("1.1.0.0") else "KK"

    # ------------------------------------------------------------------
    # Binary conversion helper
    # ------------------------------------------------------------------

    def _patch_kks_to_kk(self, card_path: Path) -> Path | None:
        """Patch a KKS card binary so it loads as a KK card, saving the
        result alongside the source card. Returns the new file's path, or
        None if it couldn't be written."""
        data = card_path.read_bytes()
        for old, new in [
            (b"\x15\xe3\x80\x90KoiKatuCharaSun", b"\x12\xe3\x80\x90KoiKatuChara"),
            (b"Parameter\xa7version\xa50.0.6",     b"Parameter\xa7version\xa50.0.5"),
            (b"version\xa50.0.6\xa3sex",            b"version\xa50.0.5\xa3sex"),
        ]:
            data = data.replace(old, new)
        out = card_path.parent / f"KKS2KK_{card_path.name}"
        try:
            out.write_bytes(data)
            return out
        except OSError as e:
            logger.error("SCRIPT", f"Could not write converted copy of {card_path.name}: {e}")
            return None

    def _convert_scene(self, scene_path: Path) -> Path | None:
        """Transcode a KKS scene to the KK layout, saving the result
        alongside the source scene. Returns the new file's path, or None
        if it couldn't be converted or written."""
        try:
            converted, stats = convert_kks_scene(scene_path.read_bytes())
        except AlreadyKKSceneError:
            return None
        except Exception as e:
            logger.error("SCRIPT", f"Could not convert scene {scene_path.name}: {e}")
            return None
        out = scene_path.parent / f"KKS2KK_{scene_path.name}"
        try:
            out.write_bytes(converted)
        except OSError as e:
            logger.error("SCRIPT", f"Could not write converted copy of {scene_path.name}: {e}")
            return None
        if stats["texts_dropped"]:
            logger.warning("SCRIPT",
                f"{scene_path.name}: {stats['texts_dropped']} Text object(s) removed (KK has none)")
        return out

    # ------------------------------------------------------------------
    # Sorting helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _safe_move(src: Path, dest_folder: Path) -> Path | None:
        """Move src into dest_folder, handling name clashes and I/O errors
        instead of letting shutil.move raise/clobber. Returns the final
        path, or None if the move failed."""
        import shutil
        dest = dest_folder / src.name
        if dest.exists() and not dest.samefile(src):
            stem, suffix = src.stem, src.suffix
            n = 1
            while dest.exists():
                dest = dest_folder / f"{stem}_{n}{suffix}"
                n += 1
        try:
            shutil.move(str(src), str(dest))
            return dest
        except OSError as e:
            logger.error("SCRIPT", f"Could not move {src.name}: {e}")
            return None

    # Category labels, in the order the final summary lists them.
    _CATEGORIES = ("KKS card", "KK/KKSP card", "KK/KKSP card with a KKS copy",
                   "KKS scene", "converted KK scene")

    def _reset_totals(self) -> None:
        """Clear the counters accumulated across the recursion."""
        # In a run that matches copies, batches wait here until every card has
        # been seen; None means "process each batch as soon as it is found".
        self._pending: list[tuple[list[Path], Path]] | None = None
        self._kk_copies = CopyIndex()
        self._kks_copies = CopyIndex()
        self._totals: dict = {
            "folders": 0, "files": 0,
            "converted_cards": 0, "failed_cards": 0,
            "converted_scenes": 0, "failed_scenes": 0,
            "has_kk_copy": 0,
            # label -> {"found": n, "ok": n, "action": str, "dest": str}
            "categories": {},
        }

    @staticmethod
    def _action_message(label: str, action: str, dest_name: str,
                        found: int, ok: int) -> tuple[str, str]:
        """(log level, text) describing what an action did to `found` files
        of one category, `ok` of which succeeded."""
        failed = f"  ({found - ok} failed)" if ok < found else ""
        if action == ACTION_KEEP:
            return "success", f"[{found}] {label}(s) found (kept in place)"
        if action == ACTION_MOVE:
            return "success", f"[{ok}] {label}(s) -> [{dest_name}]{failed}"
        if action == ACTION_DELETE:
            return "success", f"[{ok}] {label}(s) sent to the Recycle Bin{failed}"
        return "warning", f"Unknown action '{action}' for {label}(s) — leaving them in place"

    def _apply_action(self, cards: list[Path], action: str, base_path: Path,
                       dest_folder_name: str, label: str) -> None:
        """Apply Keep/Move/Delete to a list of files, logging one summary
        line for the whole batch and adding it to the run's totals.
        `base_path` is always the top-level folder this run scanned — not
        each file's own parent folder — so every KK/KKSP (or KKS) card ends
        up in exactly one shared `base_path/_KK_card_` (or `_KKS_card_`),
        including cards found inside an extracted archive's subfolder.
        Anchoring on a card's own parent instead would scatter cards into a
        different destination folder per source subfolder."""
        if not cards:
            logger.success("SCRIPT", f"No {label}(s) found")
            return

        ok = 0
        if action == ACTION_KEEP:
            ok = len(cards)
        elif action == ACTION_MOVE:
            dest_folder = base_path / dest_folder_name
            dest_folder.mkdir(exist_ok=True)
            ok = sum(1 for c in cards if self._safe_move(c, dest_folder) is not None)
        elif action == ACTION_DELETE:
            for c in cards:
                try:
                    send2trash(str(c))
                    ok += 1
                except Exception as e:
                    logger.error("SCRIPT", f"Could not delete {c.name}: {e}")

        level, text = self._action_message(label, action, dest_folder_name, len(cards), ok)
        getattr(logger, level)("SCRIPT", text)

        entry = self._totals["categories"].setdefault(
            label, {"found": 0, "ok": 0, "action": action, "dest": dest_folder_name})
        entry["found"] += len(cards)
        entry["ok"] += ok

    def _log_totals(self) -> None:
        """Log the totals accumulated across every folder of the run."""
        t = self._totals
        logger.line()
        if t["folders"] or not t["files"]:
            logger.info("TOTAL", f"{t['folders']} folder(s) processed")
        if t["files"]:
            logger.info("TOTAL", f"{t['files']} file(s) processed")
        if self.convert:
            if t["has_kk_copy"]:
                logger.info("TOTAL", f"{t['has_kk_copy']} KKS card(s) already had a KK copy "
                                     "(not converted)")
            if t["converted_cards"] or t["failed_cards"]:
                logger.success("TOTAL", f"[{t['converted_cards']}] KKS card(s) converted to KK"
                               + (f"  ({t['failed_cards']} failed)" if t["failed_cards"] else ""))
            if t["converted_scenes"] or t["failed_scenes"]:
                logger.success("TOTAL", f"[{t['converted_scenes']}] KKS scene(s) converted to KK"
                               + (f"  ({t['failed_scenes']} failed)" if t["failed_scenes"] else ""))
        any_found = False
        for label in self._CATEGORIES:
            entry = t["categories"].get(label)
            if not entry:
                continue
            any_found = True
            level, text = self._action_message(
                label, entry["action"], entry["dest"], entry["found"], entry["ok"])
            getattr(logger, level)("TOTAL", text)
        if not any_found:
            logger.success("TOTAL", "No KK/KKSP/KKS cards or KKS scenes found")

    # ------------------------------------------------------------------
    # Main
    # ------------------------------------------------------------------

    @property
    def _nothing_to_filter(self) -> bool:
        return (not self.convert
                and self.kk_action == ACTION_KEEP
                and self.kks_action == ACTION_KEEP)

    def _resolve_inputs(self) -> tuple[list[Path], list[Path], list[Path]]:
        """Split InputPaths into (folders, single files, archives), in the
        order listed.

        Everything is checked before anything is touched — this task can delete
        and move files, so a typo in the last row must not be found only after
        the first rows were already processed. A row is a folder, a file with
        one of SINGLE_FILE_EXTENSIONS, or an archive with one of
        ARCHIVE_EXTENSIONS (anything else is skipped with a warning). A file or
        archive that lies inside a listed folder is left to that folder's scan,
        and a path listed twice is used once.
        """
        if not self.input_paths:
            raise InputError("No input paths set. Add a folder, a PNG file or an archive in MXU.", tag="FILTER")

        folders: list[Path] = []
        files: list[Path] = []
        archives: list[Path] = []
        seen: set[str] = set()
        for entry in self.input_paths:
            path = Path(entry)
            key = os.path.normcase(os.path.abspath(path))
            if key in seen:
                continue
            seen.add(key)

            if path.is_file():
                suffix = path.suffix.lower()
                if suffix in SINGLE_FILE_EXTENSIONS:
                    files.append(path)
                elif suffix in ARCHIVE_EXTENSIONS:
                    archives.append(path)
                else:
                    logger.warning("FILTER", f"Skipping {path}: single files must be "
                                             f"{'/'.join(SINGLE_FILE_EXTENSIONS + ARCHIVE_EXTENSIONS)}")
                continue

            # Not a file: it has to be a folder (the default downloads folder is
            # created if it doesn't exist yet; any other missing path is an error).
            validate_input_path("FILTER", path, default_path=DEFAULT_DOWNLOADS_PATH)
            if not path.is_dir():
                raise InputError(f"Not a folder, a PNG file or an archive: {path}", tag="FILTER")
            folders.append(path)

        covered = [f for f in files if self._covered_by_folder(f, folders)]
        for f in covered:
            logger.info("FILTER", f"{f.name}: inside a listed folder, handled by its scan")
        files = [f for f in files if f not in covered]

        # An archive inside a listed folder is extracted by that folder's run
        # (when Extract Archives is on), exactly like any other archive in it.
        covered_archives = [a for a in archives
                            if self.extract_archive and self._covered_by_folder(a, folders)]
        for a in covered_archives:
            logger.info("FILTER", f"{a.name}: inside a listed folder, handled by its scan")
        archives = [a for a in archives if a not in covered_archives]

        if archives and not self.extract_archive:
            for a in archives:
                logger.warning("FILTER", f"Skipping {a}: Extract Archives is off")
            archives = []
        # Same rule as the archives found inside folders: a .zip that is really
        # a mod (it has a manifest.xml) is not a card archive.
        mod_zips = [a for a in archives if a.suffix.lower() == ".zip" and is_mod_archive(a)]
        for a in mod_zips:
            logger.warning("FILTER", f"Skipping {a}: it is a mod, not an archive of cards")
        archives = [a for a in archives if a not in mod_zips]

        if not folders and not files and not archives:
            raise InputError("None of the input paths can be processed.", tag="FILTER")
        return folders, files, archives

    @staticmethod
    def _covered_by_folder(file: Path, folders: list[Path]) -> bool:
        """True if scanning one of `folders` (see get_list) would reach `file`."""
        for folder in folders:
            try:
                relative = file.relative_to(folder)
            except ValueError:
                continue
            if not _OUTPUT_FOLDER_NAMES & {p.name for p in relative.parents}:
                return True
        return False

    def run(self) -> None:
        """Process every row of InputPaths: each folder (plus the archives in
        it, recursively), then each listed archive (extracted, then handled like
        a folder), then the single files. The totals logged at the end cover the
        whole list."""
        folders, files, archives = self._resolve_inputs()
        self._reset_totals()

        nothing_to_filter = self._nothing_to_filter
        if nothing_to_filter:
            # Nothing to convert, move or delete, so the run is extraction only
            # and PNGs aren't scanned/classified. Single files have nothing to extract.
            if not (self.extract_archive and (folders or archives)):
                logger.warning("SCRIPT", "Convert is off, KK/KKS cards are set to Keep and "
                                         + ("Extract Archive is off" if folders or archives
                                            else "only single files are listed")
                                         + " — nothing to do")
                return
            logger.success("SCRIPT", "Convert is off and KK/KKS cards are set to Keep — "
                                     "only extracting archives")
        else:
            logger.info("SCRIPT", "KK: Koikatsu / KKSP: Koikatsu Special / KKS: Koikatsu Sunshine "
                                  "(scenes are handled by version: KKS scene = 1.1.0.0+)")

        if self.convert_missing_only or self.kk_action == AUTO or self.kks_auto:
            game = "Koikatsu Sunshine" if self.is_sunshine else "Koikatsu"
            logger.info("SCRIPT", f"Auto ({game}): Convert {'on' if self.convert else 'off'}, "
                        f"KK cards: {'delete those with a KKS copy' if self.kk_action == AUTO else self.kk_action}, "
                        f"KKS cards: {self.kks_action}")
        if self._needs_copy_matching:
            self._pending = []

        for folder in folders:
            self._run_folder(folder, base_path=folder, top_level=True)
        for archive in archives:
            self._run_archive(archive)
        if files and not nothing_to_filter:
            self._run_files(files)

        if self._pending is not None:
            self._process_pending()

        # Once the whole list is done, log the totals across all of it.
        if not nothing_to_filter:
            self._log_totals()

    def _run_archive(self, archive: Path) -> None:
        """Extract a listed archive next to itself and process the extracted
        folder like a listed folder (its own nested archives included). Cards
        sorted by Move go into `_KK_card_` / `_KKS_card_` inside that folder."""
        logger.line()
        logger.info("SCRIPT", f"Archive: {archive.name}")
        extract_path = self.file_manager.extract_archive(
            archive, task_config=self.config.filter_convert_kks)
        if extract_path is None:
            return  # already extracted before, or it couldn't be (logged)
        self._run_folder(extract_path, base_path=extract_path, top_level=True)

    def _run_files(self, files: list[Path]) -> None:
        """Process the single files, one batch per containing folder, so a
        Move/Delete summary is logged per folder rather than per file."""
        by_parent: dict[Path, list[Path]] = {}
        for f in files:
            by_parent.setdefault(f.parent, []).append(f)

        for parent, group in by_parent.items():
            logger.line()
            logger.info("FILES", f"{len(group)} file(s) in {parent}")
            self._totals["files"] += len(group)
            # Sorted cards go into _KK_card_ / _KKS_card_ next to the files —
            # unless they were picked from inside one of those folders already.
            base_path = parent.parent if parent.name in _OUTPUT_FOLDER_NAMES else parent
            self._process_pngs(group, base_path)

    def _run_folder(self, folder_path: Path, base_path: Path, top_level: bool) -> None:
        """Process `folder_path`, then extract its archives and recurse into
        each extracted folder (same shape as InstallContents.run).

        `base_path` is the listed folder this whole run started from. It's
        passed down to every recursive call, so cards from every extracted
        folder are sorted into one shared `_KK_card_` / `_KKS_card_` under it.
        `top_level` is True for the listed folder itself, False for the
        folders extracted from its archives.
        """
        nothing_to_filter = self._nothing_to_filter

        # 1. Filter / convert this folder's cards and scenes (skipped when the
        # run is extraction only).
        if not nothing_to_filter:
            logger.line()
            logger.info("FOLDER", folder_path.name)
            self._totals["folders"] += 1
            self._process_folder(folder_path, base_path, top_level)

        # 2. Extract this folder's archives and run on each extracted folder,
        # which in turn extracts any archives nested inside it. Archives whose
        # folder already exists are skipped (extract_archive returns None).
        if self.extract_archive:
            archives = self.file_manager.find_archives(folder_path)
            if top_level and archives:
                logger.info("SCRIPT", f"Extracting {len(archives)} archive(s)")
            for archive in archives:
                extract_path = self.file_manager.extract_archive(
                    archive, task_config=self.config.filter_convert_kks)
                if extract_path is None:
                    continue
                self._run_folder(extract_path, base_path=base_path, top_level=False)

    def _process_folder(self, path: Path, base_path: Path, top_level: bool) -> None:
        png_list = self.get_list(path)
        if not png_list:
            if top_level:
                logger.success("SCRIPT", "No PNG files found")
            return
        self._process_pngs(png_list, base_path)

    def _process_pending(self) -> None:
        """Index every card of the run by signature, then process the batches.
        A KK card and its KKS copy may sit in different folders or rows, so
        nothing can be decided until all of them have been listed."""
        batches, self._pending = self._pending, None
        # The same file can be listed twice (a row inside another row).
        seen: set[str] = set()
        unique: list[tuple[list[Path], Path]] = []
        for png_list, base_path in batches:
            kept = []
            for png in png_list:
                key = os.path.normcase(os.path.abspath(png))
                if key not in seen:
                    seen.add(key)
                    kept.append(png)
            if kept:
                unique.append((kept, base_path))

        logger.line()
        logger.info("SCRIPT", "Matching KK and KKS copies of each character")
        # Cards an earlier run already sorted count as copies, but are not touched.
        for base_path in dict.fromkeys(base for _, base in batches):
            for name in sorted(_OUTPUT_FOLDER_NAMES):
                for png in (base_path / name).rglob("*.png"):
                    self._index_card(png, include_kks=True)
        # A KKS card that is about to be deleted doesn't justify deleting its KK copy.
        for png_list, _ in unique:
            for png in png_list:
                self._index_card(png, include_kks=self.kks_action != ACTION_DELETE)

        for png_list, base_path in unique:
            logger.line()
            logger.info("FOLDER", f"{len(png_list)} PNG file(s) under {base_path.name}")
            self._process_pngs(png_list, base_path)

    def _index_card(self, png: Path, include_kks: bool) -> None:
        try:
            data = png.read_bytes()
        except OSError:
            return  # reported when the batch is processed
        card_type = get_card_type(data)
        if card_type in (CardType.KK, CardType.KKSP):
            # Only Convert looks KK copies up.
            if self.convert:
                self._kk_copies.add(copy_signature(data, png.name))
        elif card_type == CardType.KKS:
            # Only KKAction looks KKS copies up.
            if include_kks and self.kk_action == AUTO:
                self._kks_copies.add(copy_signature(data, png.name))

    def _process_pngs(self, png_list: list[Path], base_path: Path) -> None:
        """Classify, convert and sort `png_list`; `base_path` is where the
        _KK_card_ / _KKS_card_ folders are created."""
        if self._pending is not None:
            self._pending.append((png_list, base_path))
            return

        kks_cards: list[Path] = []   # KKS character cards
        kk_cards:  list[Path] = []   # KK / KKSP character cards
        kks_scenes: list[Path] = []  # KKS Studio scenes

        for png in png_list:
            try:
                data = png.read_bytes()
            except OSError as e:
                logger.error("SCRIPT", f"Could not read {png.name}: {e}")
                continue

            card_type = get_card_type(data)
            if card_type == CardType.SCENE:
                # Only KKS scenes need work; KK scenes are left where they are.
                if self._scene_layout(data) == "KKS":
                    logger.info("KKS SCENE", png.name)
                    kks_scenes.append(png)
            elif card_type == CardType.KKS:
                logger.info(card_type.value, png.name)
                kks_cards.append(png)
            elif card_type in (CardType.KK, CardType.KKSP):
                logger.info(card_type.value, png.name)
                kk_cards.append(png)

        # 2. Convert KKS -> KK, if enabled. Each converted copy is written
        # next to its source and joins kk_cards, so KKAction below applies
        # to it exactly like any other KK card.
        failed_cards: list[Path] = []
        if self.convert and kks_cards:
            converted = skipped = 0
            for card in kks_cards:
                signature = None
                if self.convert_missing_only:
                    signature = copy_signature(card.read_bytes(), card.name)
                    if self._kk_copies.has_copy(signature):
                        logger.info("SCRIPT", f"{card.name}: already has a KK copy, not converted")
                        skipped += 1
                        continue
                new_card = self._patch_kks_to_kk(card)
                if new_card is not None:
                    if new_card not in kk_cards:  # a previous run's copy is already listed
                        kk_cards.append(new_card)
                    converted += 1
                    self._kk_copies.add(signature)  # a second identical KKS card needs none
                else:
                    failed_cards.append(card)
            self._totals["converted_cards"] += converted
            self._totals["failed_cards"] += len(failed_cards)
            self._totals["has_kk_copy"] += skipped
            logger.success("SCRIPT", f"[{converted}] KKS card(s) converted to KK")
            if failed_cards:
                logger.warning("SCRIPT",
                    f"[{len(failed_cards)}] KKS card(s) could not be converted")

        # 2b. Same for KKS scenes: the converted copy is a KK scene, so it
        # joins kk_scenes and is handled by KKAction; the original KKS scene
        # is handled by KKSAction.
        kk_scenes: list[Path] = []
        failed_scenes: list[Path] = []
        if self.convert and kks_scenes:
            converted = 0
            for scene in kks_scenes:
                new_scene = self._convert_scene(scene)
                if new_scene is not None:
                    kk_scenes.append(new_scene)
                    converted += 1
                else:
                    failed_scenes.append(scene)
            self._totals["converted_scenes"] += converted
            self._totals["failed_scenes"] += len(kks_scenes) - converted
            logger.success("SCRIPT", f"[{converted}] KKS scene(s) converted to KK")
            if converted < len(kks_scenes):
                logger.warning("SCRIPT",
                    f"[{len(kks_scenes) - converted}] KKS scene(s) could not be converted")

        # 3. Run KKSAction / KKAction, unless left at Keep. Auto never deletes
        # a KKS original whose conversion failed: it is the only version.
        if self.kks_auto and self.kks_action == ACTION_DELETE:
            for path in failed_cards + failed_scenes:
                logger.warning("SCRIPT", f"{path.name}: kept, because it was not converted")
            kks_cards = [c for c in kks_cards if c not in failed_cards]
            kks_scenes = [s for s in kks_scenes if s not in failed_scenes]
        self._apply_action(kks_cards, self.kks_action, base_path, "_KKS_card_", "KKS card")
        self._apply_kk_action(kk_cards, base_path)
        if kks_scenes:
            self._apply_action(kks_scenes, self.kks_action, base_path, "_KKS_card_", "KKS scene")
        if kk_scenes:
            # Auto's deletion is about character cards only.
            action = ACTION_KEEP if self.kk_action == AUTO else self.kk_action
            self._apply_action(kk_scenes, action, base_path, "_KK_card_", "converted KK scene")

    def _apply_kk_action(self, kk_cards: list[Path], base_path: Path) -> None:
        if self.kk_action != AUTO:
            self._apply_action(kk_cards, self.kk_action, base_path, "_KK_card_", "KK/KKSP card")
            return
        duplicates, others = [], []
        for card in kk_cards:
            signature = copy_signature(card.read_bytes(), card.name)
            (duplicates if self._kks_copies.has_copy(signature) else others).append(card)
        if duplicates:
            self._apply_action(duplicates, ACTION_DELETE, base_path, "_KK_card_",
                               "KK/KKSP card with a KKS copy")
        if others or not duplicates:
            self._apply_action(others, ACTION_KEEP, base_path, "_KK_card_", "KK/KKSP card")
