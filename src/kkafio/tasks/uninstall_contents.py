import os
from pathlib import Path

from kkafio.cards.classifier import is_mod_archive
from kkafio.cards.mods.zipmods import build_mods_cache
from kkafio.cards.mods.shared_mods import find_guids_in_use, keep_unshared
from kkafio.tasks.base_task import DEFAULT_DOWNLOADS_PATH, validate_input_path
from kkafio.tasks.content_resolver import ContentTypeResolver
from kkafio.core.config import Config, GameType
from kkafio.core.errors import InputError
from kkafio.core.file_manager import FileManager
from kkafio.core.logger import logger


# What a row of InputPaths may be besides a folder: a single PNG card or a mod
# (.zipmod, or a .zip that holds a manifest.xml). There are no archives to
# extract here: an archive can't be uninstalled from, so it isn't accepted.
SINGLE_FILE_EXTENSIONS = (".png", ".zipmod", ".zip")


class UninstallContents(ContentTypeResolver):
    def __init__(self, config: Config, file_manager: FileManager):
        self.config       = config
        self.file_manager = file_manager
        self.game_path    = self.config.game_path
        # One row per thing to uninstall: a folder or a single file.
        paths = self.config.uninstall_contents.get("InputPaths", [])
        if isinstance(paths, (str, Path)):
            paths = [paths]
        self.input_paths: list[str] = [str(p).strip() for p in paths if p and str(p).strip()]
        self.game_type    = self.config.config_data.get("Core", {}).get("GameType", GameType.KOIKATSU.value)
        self.is_sunshine  = self.game_type == GameType.KOIKATSU_SUNSHINE.value

        cfg = self.config.uninstall_contents
        self.do_chara    : bool = cfg.get("Chara",    True)
        self.do_mods     : bool = cfg.get("Mods",     True)
        self.do_coords   : bool = cfg.get("Coords",   True)
        self.do_scenes   : bool = cfg.get("Scenes",   True)
        self.do_overlays : bool = cfg.get("Overlays", True)
        self.check_shared_mods: bool = cfg.get("CheckSharedMods", True)
        self.use_cache        : bool = cfg.get("UseCache", True)

    def _file_action(self, label: str, image_path: Path, dest_folder) -> None:
        self.file_manager.find_and_remove(label, image_path, dest_folder)

    def _unsupported_chara_reason(self, unsupported_game: str) -> str:
        return f"not in {unsupported_game} install"

    def _zipmod_guids(self, mods: list[Path], input_dirs: list[Path]) -> dict[Path, str]:
        """{zipmod: GUID} for the zipmods about to be uninstalled, read from the mods caches of the
        input folders and of the game's mods folder (the installed copy is what gets deleted, so its
        GUID wins). A zipmod with no readable GUID is left out."""
        by_path: dict[str, str] = {}
        for d in (*input_dirs, Path(self.game_path["mods"])):
            if d.exists():
                by_path.update({p: g for g, p in build_mods_cache(
                    d, include_modpack=True, use_cache=self.use_cache).items()})
        game_mods = Path(self.game_path["mods"])
        out: dict[Path, str] = {}
        for path in mods:
            guid = by_path.get(str(game_mods / path.name)) or by_path.get(str(path))
            if guid:
                out[path] = guid
        return out

    def _uninstall_mods(self, mods: list[Path], input_dirs: list[Path]) -> None:
        """Remove the installed copies of `mods`, keeping any that a remaining character, scene or
        coordinate card still uses (if Check for Shared Mods is on)."""
        protected: set[Path] = set()
        if self.check_shared_mods:
            guid_by_path = self._zipmod_guids(mods, input_dirs)
            # Cards were uninstalled before this runs, so what is left in the game folders is
            # exactly what must keep working.
            in_use = find_guids_in_use("UNINST", self.game_path, self.use_cache)
            protected = set(guid_by_path) - set(keep_unshared(guid_by_path, in_use, "UNINST"))
        for path in mods:
            if path not in protected:
                self.file_manager.find_and_remove("MODS", path, self.game_path["mods"])

    def _resolve_inputs(self) -> tuple[list[Path], list[Path]]:
        """Split InputPaths into (folders, single files), in the order listed.

        Everything is checked before anything is deleted, so a typo in the last
        row is found before the first rows were already uninstalled. A row is a
        folder or a file with one of SINGLE_FILE_EXTENSIONS (a .zip only if it is
        a mod; anything else is skipped with a warning). A file inside a listed
        folder is left to that folder's scan, and a path listed twice is used once.
        """
        if not self.input_paths:
            raise InputError("No input paths set. Add a folder or a file in MXU.", tag="UNINST")

        folders: list[Path] = []
        files: list[Path] = []
        seen: set[str] = set()
        for entry in self.input_paths:
            path = Path(entry)
            key = os.path.normcase(os.path.abspath(path))
            if key in seen:
                continue
            seen.add(key)

            if path.is_file():
                suffix = path.suffix.lower()
                if suffix == ".zip" and not is_mod_archive(path):
                    logger.warning("UNINST", f"Skipping {path}: it is an archive, not a mod")
                elif suffix in SINGLE_FILE_EXTENSIONS:
                    files.append(path)
                else:
                    logger.warning("UNINST", f"Skipping {path}: files must be "
                                             f"{'/'.join(SINGLE_FILE_EXTENSIONS)}")
                continue

            validate_input_path("UNINST", path, default_path=DEFAULT_DOWNLOADS_PATH)
            if not path.is_dir():
                raise InputError(f"Not a folder or a file: {path}", tag="UNINST")
            folders.append(path)

        covered = [f for f in files if any(self._inside(f, d) for d in folders)]
        for f in covered:
            logger.info("UNINST", f"{f.name}: inside a listed folder, handled by its scan")
        files = [f for f in files if f not in covered]

        if not folders and not files:
            raise InputError("None of the input paths can be processed.", tag="UNINST")
        return folders, files

    @staticmethod
    def _inside(file: Path, folder: Path) -> bool:
        try:
            file.relative_to(folder)
        except ValueError:
            return False
        return True

    def run(self):
        folders, files = self._resolve_inputs()

        file_list: list[Path] = []
        for folder in folders:
            logger.line()
            logger.info("FOLDER", folder.name)
            found, _ = self.file_manager.find_supported_files(folder)
            file_list.extend(found)
        if files:
            logger.line()
            logger.info("FILES", f"{len(files)} file(s)")
            file_list.extend(files)

        mods: list[Path] = []
        for path in file_list:
            match path.suffix.lower():
                case ".zipmod" | ".zip":
                    # A plain .zip only reaches file_list (as opposed to
                    # being extracted as an archive) when it has already been
                    # confirmed to contain a manifest.xml, so it's safe to
                    # treat it exactly like a .zipmod here.
                    if self.do_mods:
                        mods.append(path)
                case ".png":
                    self.resolve_png(path)
                case _:
                    pass

        # Zipmods last: the shared-mod check looks at the cards still installed, so the cards
        # being uninstalled must already be gone and must not count as users.
        if mods:
            input_dirs = list(dict.fromkeys(folders + [f.parent for f in files if f in mods]))
            self._uninstall_mods(mods, input_dirs)
        logger.line()
