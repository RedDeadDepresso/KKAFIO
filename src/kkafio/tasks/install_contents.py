import os
from pathlib import Path

from kkafio.cards.classifier import is_mod_archive
from kkafio.tasks.base_task import DEFAULT_DOWNLOADS_PATH, validate_input_path
from kkafio.tasks.content_resolver import ContentTypeResolver
from kkafio.core.config import Config, GameType
from kkafio.core.errors import InputError
from kkafio.core.file_manager import FileManager
from kkafio.core.logger import logger

# What a row of InputPaths may be besides a folder: a single file with one of
# these extensions, or an archive with one of the ARCHIVE_EXTENSIONS. A listed
# .zip is an archive of contents unless it holds a manifest.xml, in which case
# it is a mod and is installed as one (same rule as for files found in a folder).
SINGLE_FILE_EXTENSIONS = (".png", ".zipmod")
ARCHIVE_EXTENSIONS     = (".zip", ".rar", ".7z")


class InstallContents(ContentTypeResolver):
    def __init__(self, config: Config, file_manager: FileManager):
        self.config          = config
        self.file_manager    = file_manager
        self.game_path       = self.config.game_path
        self.extract_archive = self.config.install_contents.get("ExtractArchive", True)
        self.game_type       = self.config.config_data.get("Core", {}).get("GameType", GameType.KOIKATSU.value)
        self.is_sunshine     = self.game_type == GameType.KOIKATSU_SUNSHINE.value

        cfg = self.config.install_contents
        # One row per thing to install from: a folder, a single file or an archive.
        paths = cfg.get("InputPaths", [])
        if isinstance(paths, (str, Path)):
            paths = [paths]
        self.input_paths: list[str] = [str(p).strip() for p in paths if p and str(p).strip()]

        self.do_chara    : bool = cfg.get("Chara",    True)
        self.do_mods     : bool = cfg.get("Mods",     True)
        self.do_coords   : bool = cfg.get("Coords",   True)
        self.do_scenes   : bool = cfg.get("Scenes",   True)
        self.do_overlays : bool = cfg.get("Overlays", True)

    def _file_action(self, label: str, image_path: Path, dest_folder) -> None:
        self.file_manager.copy_and_paste(label, image_path, dest_folder)

    def _unsupported_chara_reason(self, unsupported_game: str) -> str:
        return f"not supported by {unsupported_game}"

    # ------------------------------------------------------------------
    # Input rows
    # ------------------------------------------------------------------

    def _resolve_inputs(self) -> tuple[list[Path], list[Path], list[Path]]:
        """Split InputPaths into (folders, single files, archives), in the
        order listed.

        Everything is checked before anything is installed, so a typo in the
        last row is found before the first rows were already copied. A row is
        a folder, a file with one of SINGLE_FILE_EXTENSIONS, or an archive with
        one of ARCHIVE_EXTENSIONS (anything else is skipped with a warning). A
        file or archive that lies inside a listed folder is left to that
        folder's scan, and a path listed twice is used once.
        """
        if not self.input_paths:
            raise InputError("No input paths set. Add a folder, a file or an archive in MXU.", tag="INSTALL")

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
                if suffix == ".zip" and is_mod_archive(path):
                    files.append(path)
                elif suffix in SINGLE_FILE_EXTENSIONS:
                    files.append(path)
                elif suffix in ARCHIVE_EXTENSIONS:
                    archives.append(path)
                else:
                    logger.warning("INSTALL", f"Skipping {path}: files must be "
                                              f"{'/'.join(SINGLE_FILE_EXTENSIONS + ARCHIVE_EXTENSIONS)}")
                continue

            # Not a file: it has to be a folder (the default downloads folder is
            # created if it doesn't exist yet; any other missing path is an error).
            validate_input_path("INSTALL", path, default_path=DEFAULT_DOWNLOADS_PATH)
            if not path.is_dir():
                raise InputError(f"Not a folder, a file or an archive: {path}", tag="INSTALL")
            folders.append(path)

        covered = [f for f in files if self._covered_by_folder(f, folders)]
        for f in covered:
            logger.info("INSTALL", f"{f.name}: inside a listed folder, handled by its scan")
        files = [f for f in files if f not in covered]

        # An archive inside a listed folder is extracted by that folder's run
        # (when Extract Archives is on), exactly like any other archive in it.
        covered_archives = [a for a in archives
                            if self.extract_archive and self._covered_by_folder(a, folders)]
        for a in covered_archives:
            logger.info("INSTALL", f"{a.name}: inside a listed folder, handled by its scan")
        archives = [a for a in archives if a not in covered_archives]

        if not folders and not files and not archives:
            raise InputError("None of the input paths can be processed.", tag="INSTALL")
        return folders, files, archives

    @staticmethod
    def _covered_by_folder(file: Path, folders: list[Path]) -> bool:
        """True if scanning one of `folders` would reach `file`."""
        for folder in folders:
            try:
                file.relative_to(folder)
            except ValueError:
                continue
            return True
        return False

    # ------------------------------------------------------------------
    # Main
    # ------------------------------------------------------------------

    def run(self, skip_extract: bool = False):
        """Install from every row of InputPaths: each folder (plus the archives
        in it, recursively), then each listed archive (extracted, then handled
        like a folder), then the single files.

        `skip_extract` is set by the CLI when Filter & Convert KKS has already
        extracted everything listed here, so archives aren't extracted twice.
        """
        folders, files, archives = self._resolve_inputs()

        for folder in folders:
            self._run_folder(folder, skip_extract)
        for archive in archives:
            self._run_archive(archive, skip_extract)
        if files:
            self._run_files(files)

    def _run_archive(self, archive: Path, skip_extract: bool) -> None:
        """Extract a listed archive next to itself and install from the
        extracted folder like from a listed folder (nested archives included)."""
        if not self.extract_archive:
            logger.info("SKIP", f"Archive extraction skipped: {archive.name}")
            return

        folder = archive.with_name(archive.stem)
        if not skip_extract:
            extracted = self.file_manager.extract_archive(archive, self.config.install_contents)
            if extracted is None and not folder.is_dir():
                return  # could not be extracted (logged)
        elif not folder.is_dir():
            logger.info("SKIP", f"{archive.name}: not extracted, nothing to install")
            return
        # An archive that was extracted on an earlier run (or by the filter step)
        # is installed from its existing folder.
        self._run_folder(folder, skip_extract)

    def _run_files(self, files: list[Path]) -> None:
        logger.line()
        logger.info("FILES", f"{len(files)} file(s)")
        self._install_files(files)

    def _install_files(self, file_list: list[Path]) -> None:
        for path in file_list:
            match path.suffix.lower():
                case ".zipmod" | ".zip":
                    # A plain .zip only reaches file_list (as opposed to
                    # archive_list) when it has been confirmed to contain a
                    # manifest.xml, so it's safe to treat it exactly like a
                    # .zipmod here.
                    if self.do_mods:
                        self.file_manager.copy_and_paste("MODS", path, self.game_path["mods"])
                case ".png":
                    self.resolve_png(path)
                case _:
                    logger.error("UNKNOWN", f"Cannot classify {path.name}")

    def _run_folder(self, folder_path: Path, skip_extract: bool = False) -> None:
        logger.line()
        logger.info("FOLDER", folder_path.name)

        file_list, archive_list = self.file_manager.find_supported_files(folder_path)
        self._install_files(file_list)
        logger.line()

        should_extract = self.extract_archive and not skip_extract
        if should_extract:
            for archive in archive_list:
                extract_path = self.file_manager.extract_archive(archive, self.config.install_contents)
                if extract_path is None:
                    continue
                self._run_folder(extract_path, skip_extract)
        elif archive_list:
            names = ", ".join(a.name for a in archive_list)
            logger.info("SKIP", f"Archive extraction skipped: {names}")
