"""
organize_library.py — One library window for the three kinds of card: scenes, characters, outfits.

It is where scenes, characters and outfits are sorted by hand (Group Scenes, Group Characters and
Group Coordinates only run automatically / with the LLM), side by side in a single dialog. Tabs on
the left of the search input (Scene, Character, Outfit) switch between the three libraries — each
with its own sidebar, sorting, selection and series/author/character input — and a card is moved
into its folder the moment you confirm it
(see dialogs/library/: the window, and what each tab scans, suggests and moves). Every tab keeps its own search text, sort and scroll position.

The folders default to the game's (Studio scene folder, female + male chara folders, coordinate
folder); the Scene folder is left out of the window when the game has no Studio and no folder was
given. The caches the Group tasks use are used here too (the PNG hash cache for scenes, the
character info cache, the coordinate caches) and brought along with every card that is moved.

A collapsible sidebar on the right of the window lists the mods (GUIDs) the card under the cursor
uses, marking each installed or missing in the installed and downloaded mods folders (the game's, or the
Installed / Downloaded Mods Directory — a mod in either counts as installed):
a missing one has a search icon that looks its GUID up on Google (see dialogs/library/mods_panel.py).

Cards marked in a library's To Archive list (right-click > Mark to archive, F11) are left alone until the
window closes; then they are handed to Archive Cards, which bundles them with their zipmods (and,
for characters, their matching coordinates) into the Archive Output Directory, in the Archive
Format and with the Archive Options (combined archive, Sideloader Modpack, coordinates). The
originals stay where they are; Restore in the list takes a card out of it again.

The Scene tab has a third list, To Extract (right-click > Mark to extract characters, F9; a sidebar entry
under To Delete): when the window closes its scenes are handed to Extract Characters from Scenes, which saves
their Female and/or Male characters (the Extract Characters from Scenes options) as character cards into
the Chara Directory, or into the game's female / male chara folders when that is blank.

Cards marked in a library's To Download Mods list (right-click > Mark to download missing mods, F8) are
left alone until the window closes; then they are handed to Download Missing Mods, which downloads the
mods they reference that are installed in neither mods folder into the downloaded mods directory (with
the Download Missing Mods options: Sideloader Modpack, Mod Sources, Telegram chat links, report). Works in
the Scene, Character and Outfit tabs.

Cards marked in a library's To Delete list are not sent to the Recycle Bin directly: when the window closes
they are handed to Delete Cards, which also deletes the character's matching coordinates (Include
Coordinates) and the mods nothing else uses (Check Shared Mods), looking for mods in the downloaded
mods directory.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path

from kkafio.cards.chara import output_language
from kkafio.core.errors import InputError
from kkafio.core.i18n import t
from kkafio.core.logger import logger
from kkafio.dialogs.library.characters import chara_library_tab
from kkafio.dialogs.library.coordinates import coordinate_library_tab
from kkafio.dialogs.library.mods_panel import CardMods, ModsLookup, mods_dir_for
from kkafio.dialogs.library.scenes import scene_library_tab
from kkafio.tasks.base_task import BaseTask, open_in_default_app, resolve_chara_dirs

TAG = "LIBRARY"


class OrganizeLibrary(BaseTask):
    def __init__(self, config, file_manager):
        super().__init__(config, file_manager)
        cfg = self.config.organize_library
        self.chara_dir_str : str  = cfg.get("CharaDir", "")
        self.scene_dir_str : str  = cfg.get("SceneDir", "")
        self.coord_dir_str : str  = cfg.get("CoordDir", "")
        self.installed_mods_dir_str  : str = cfg.get("InstalledModsDir", "")
        self.downloaded_mods_dir_str : str = cfg.get("DownloadedModsDir", "")
        self.use_cache     : bool = cfg.get("UseCache", True)
        self.check_shared_mods  : bool = cfg.get("CheckSharedMods", True)
        self.include_coordinates: bool = cfg.get("IncludeCoordinates", True)
        self.archive_output_dir_str : str  = cfg.get("ArchiveOutputPath", "")
        self.archive_format         : str  = cfg.get("ArchiveFormat", "7z")
        self.archive_combined       : bool = cfg.get("ArchiveCombined", True)
        self.archive_include_modpack: bool = cfg.get("ArchiveIncludeModpack", False)
        self.archive_include_coords : bool = cfg.get("ArchiveIncludeCoordinates", True)
        self.archive_open_folder    : bool = cfg.get("ArchiveOpenFolder", True)
        self.extract_female         : bool = cfg.get("ExtractFemale", True)
        self.extract_male           : bool = cfg.get("ExtractMale", False)
        self._installed_mods_dir   : Path | None = None     # set by _card_mods(): where Archive Cards looks for mods
        self._downloaded_mods_dir  : Path | None = None     # set by _card_mods(): where Delete Cards looks for mods

    # ------------------------------------------------------------------
    # Folders
    # ------------------------------------------------------------------

    def _scene_dir(self) -> Path | None:
        """The scene folder, or None when there is none to show (no folder given and the game
        has no Studio). A folder that was given but doesn't exist is an error."""
        if self.scene_dir_str.strip():
            folder = Path(self.scene_dir_str)
            if not folder.exists():
                raise InputError(f"Scene directory does not exist: {folder}", tag=TAG)
            return folder
        folder = self.config.game_path.get("scene")
        if folder is None:
            logger.warning(TAG, "No scene folder: the game has no Studio and no Scene Directory is set — "
                                "the Scene tab is left out.")
            return None
        return Path(folder)

    def _coord_dir(self) -> Path:
        if self.coord_dir_str.strip():
            folder = Path(self.coord_dir_str)
        else:
            folder = self.config.game_path.get("coordinate")
            if folder is None:
                raise InputError("Coordinate folder not set and not resolvable from game path.", tag=TAG)
            folder = Path(folder)
        if not folder.exists():
            raise InputError(f"Coordinate directory does not exist: {folder}", tag=TAG)
        return folder

    def _mods_dirs(self) -> tuple[Path | None, Path | None]:
        """(installed, downloaded) mods folders the sidebar checks mods against; a mod installed in either
        counts as installed. Each is the one given, else the game's. A given installed folder that
        doesn't exist is an error; a given downloaded folder that doesn't exist is left out (Download
        Missing Mods creates it, so it may simply not be there yet). With none at all the sidebar
        still lists a card's mods, it just can't say which are installed."""
        game_mods = self.config.game_path.get("mods")
        installed_dir = mods_dir_for(self.installed_mods_dir_str, game_mods)
        downloaded_dir = mods_dir_for(self.downloaded_mods_dir_str, game_mods)

        if installed_dir is not None and not installed_dir.exists():
            if self.installed_mods_dir_str.strip():
                raise InputError(f"Installed mods directory does not exist: {installed_dir}", tag=TAG)
            logger.warning(TAG, f"Mods folder not found: {installed_dir}")
            installed_dir = None
        if downloaded_dir is not None and not downloaded_dir.exists():
            if self.downloaded_mods_dir_str.strip():
                logger.warning(TAG, f"Downloaded mods directory does not exist (yet): {downloaded_dir} — ignored.")
            else:
                logger.warning(TAG, f"Mods folder not found: {downloaded_dir}")
            downloaded_dir = None
        if installed_dir is None and downloaded_dir is None:
            logger.warning(TAG, "No mods folder: no Installed/Downloaded Mods Directory is set and none could be "
                                "resolved from the game path — the mod dependencies sidebar can't tell "
                                "which mods are installed.")
        return installed_dir, downloaded_dir

    def _card_mods(self) -> CardMods:
        installed_dir, downloaded_dir = self._mods_dirs()
        self._installed_mods_dir = installed_dir
        self._downloaded_mods_dir = downloaded_dir
        return CardMods(ModsLookup(installed_dir, use_cache=self.use_cache, extra_dirs=(downloaded_dir,)))

    # ------------------------------------------------------------------
    # Deleting the To Delete cards
    # ------------------------------------------------------------------

    def _delete_cards_settings(self, paths: list[Path], chara_dirs: list[Path], scene_dir: Path | None,
                               coord_dir: Path, downloaded_mods_dir: Path | None) -> dict:
        """The Delete Cards options for the cards left in the library's To Delete list. The mods folder is
        the downloaded mods directory (explicit, so AutoResolve is off): that is where the downloaded
        mods live, and the only folder whose zipmods are deleted. The shared-mod check sees every
        folder the library shows plus the game's own, so a mod another card still uses is kept."""
        game = self.config.game_path
        dirs: list[str] = []
        seen: set[str] = set()
        for d in [*chara_dirs, game.get("charaFemale"), game.get("charaMale")]:
            if d and (key := os.path.normcase(os.path.realpath(str(d)))) not in seen:
                seen.add(key)
                dirs.append(str(d))
        return {
            "Enable": True,
            "InputPaths": [str(p) for p in paths],
            "CheckSharedMods": self.check_shared_mods,
            "IncludeCoordinates": self.include_coordinates,
            "UseCache": self.use_cache,
            "AutoResolve": False,
            "ModsDir": str(downloaded_mods_dir) if downloaded_mods_dir is not None else "",
            "CharaDirs": dirs,
            "SceneDir": str(scene_dir) if scene_dir is not None else "",
            "CoordDir": str(coord_dir),
        }

    def _delete_marked(self, paths: list[Path], chara_dirs: list[Path], scene_dir: Path | None,
                        coord_dir: Path, downloaded_mods_dir: Path | None) -> None:
        from kkafio.tasks.delete_cards import DeleteCards
        logger.line()
        logger.info(TAG, f"{len(paths)} card(s) in To Delete - handing them to Delete Cards")
        DeleteCards(self.config, self.file_manager,
                    settings=self._delete_cards_settings(paths, chara_dirs, scene_dir, coord_dir,
                                                         downloaded_mods_dir)).run()

    # ------------------------------------------------------------------
    # Archiving the To Archive cards
    # ------------------------------------------------------------------

    def _archive_output_dir(self) -> Path | None:
        """The Archive Output Directory, or None when none is set (Archive Cards then puts each
        archive next to its card). The shipped Windows default is rooted under the home folder on
        other platforms, like the other tasks' default folders; the folder is created by Archive
        Cards when something is archived."""
        text = self.archive_output_dir_str.strip()
        if not text:
            return None
        if text == "C:/KKAFIO/Archived Cards":
            from kkafio.core.config import Config
            return Config._platform_default(text)
        return Path(text)

    def _archive_cards_settings(self, paths: list[Path], coord_dir: Path,
                                installed_mods_dir: Path | None, downloaded_mods_dir: Path | None) -> dict:
        """The Archive Cards options for the cards left in the library's To Archive list. Mods and
        coordinates come from the folders the library shows (explicit, so AutoResolve is off): the
        installed mods folder, else the downloaded one."""
        mods_dir = installed_mods_dir or downloaded_mods_dir
        output_dir = self._archive_output_dir()
        return {
            "Enable": True,
            "InputPaths": [str(p) for p in paths],
            "OutputPath": str(output_dir) if output_dir is not None else "",
            "Format": self.archive_format,
            "CombinedArchive": self.archive_combined,
            "IncludeModpack": self.archive_include_modpack,
            "IncludeCoordinates": self.archive_include_coords,
            "UseCache": self.use_cache,
            "AutoResolve": False,
            "ModsDir": str(mods_dir) if mods_dir is not None else "",
            "CoordDir": str(coord_dir),
        }

    def _archive_marked(self, paths: list[Path], coord_dir: Path, installed_mods_dir: Path | None,
                        downloaded_mods_dir: Path | None) -> None:
        from kkafio.tasks.archive_cards import ArchiveCards
        logger.line()
        logger.info(TAG, f"{len(paths)} card(s) in To Archive - handing them to Archive Cards")
        ArchiveCards(self.config, self.file_manager,
                     settings=self._archive_cards_settings(paths, coord_dir, installed_mods_dir,
                                                           downloaded_mods_dir)).run()
        self._open_archive_folder()

    def _open_archive_folder(self) -> None:
        """Show the Archive Output Directory in the file manager (the Open Archive Folder option)."""
        if not self.archive_open_folder:
            return
        folder = self._archive_output_dir()
        if folder is None:
            logger.info(TAG, "No Archive Output Directory is set - nothing to open")
        elif not folder.is_dir():
            logger.info(TAG, f"Archive folder does not exist (nothing was archived?): {folder}")
        else:
            logger.info(TAG, f"Opening the archive folder: {folder}")
            open_in_default_app(TAG, folder)

    # ------------------------------------------------------------------
    # Downloading the missing mods of the To Download Mods cards
    # ------------------------------------------------------------------

    def _download_mods_config(self, paths: list[Path]):
        """A copy of the config whose Download Missing Mods section scans just the cards left in the
        library's To Download Mods list (single PNG files as Input Paths), looks for mods in the
        library's installed / downloaded mods folders and downloads into its downloaded one (blank = the
        game's, like the sidebar), with the library's Use Cache. Everything else (Sideloader Modpack, Mod
        Sources, Telegram chat links, ...) is the user's Download Missing Mods setting. The real settings are
        left alone."""
        section = dict(self.config.download_missing_mods)
        section.update({
            "InputPaths"       : [str(p) for p in paths],
            "InstalledModsDir" : self.installed_mods_dir_str,
            "DownloadedModsDir": self.downloaded_mods_dir_str,
            "UseCache"         : self.use_cache,
        })
        # "Open Organize Library" would open the library again from inside the library's own close.
        failed = section.get("OnFailedDownloads", [])
        section["OnFailedDownloads"] = [a for a in failed if a != "OrganizeLibrary"]
        config = copy.copy(self.config)
        config.download_missing_mods = section
        return config

    def _download_marked(self, paths: list[Path]) -> None:
        from kkafio.tasks.download_missing_mods import DownloadMissingMods
        logger.line()
        logger.info(TAG, f"{len(paths)} card(s) in To Download Mods - handing them to Download Missing Mods")
        try:
            DownloadMissingMods(self._download_mods_config(paths), self.file_manager).run()
        except Exception as e:                       # the other marked lists still run, and the library is done
            logger.warning(TAG, f"Download Missing Mods failed: {type(e).__name__}: {e}")

    # ------------------------------------------------------------------
    # Extracting the characters of the To Extract scenes
    # ------------------------------------------------------------------

    def _extract_settings(self, paths: list[Path]) -> dict:
        """The Extract Characters from Scenes options for the scenes left in the Scene tab's To Extract
        list. CharaDir is the library's own Chara Directory: blank = the game's female / male folders."""
        return {
            "Enable": True,
            "ScenePaths": [str(p) for p in paths],
            "Female": self.extract_female,
            "Male": self.extract_male,
            "CharaDir": self.chara_dir_str,
        }

    def _extract_marked(self, paths: list[Path]) -> None:
        from kkafio.tasks.extract_chara_from_scenes import ExtractCharaFromScenes
        logger.line()
        if not (self.extract_female or self.extract_male):
            logger.warning(TAG, f"{len(paths)} scene(s) in To Extract, but neither Female nor Male is selected "
                                "in the Extract Characters from Scenes options - nothing extracted")
            return
        logger.info(TAG, f"{len(paths)} scene(s) in To Extract - handing them to Extract Characters from Scenes")
        ExtractCharaFromScenes(self.config, self.file_manager, settings=self._extract_settings(paths)).run()

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------

    def run(self) -> None:
        chara_dirs = resolve_chara_dirs(self.config.game_path, self.chara_dir_str, TAG)
        scene_dir = self._scene_dir()
        coord_dir = self._coord_dir()
        card_mods = self._card_mods()

        self.log_start(TAG, f"characters: {', '.join(str(d) for d in chara_dirs)}")
        logger.info(TAG, f"Scenes     : {scene_dir if scene_dir else '(none)'}")
        logger.info(TAG, f"Coordinates: {coord_dir}")
        mods_dirs = [d for d in card_mods.lookup.mods_dirs if d.is_dir()]
        logger.info(TAG, f"Mods       : {', '.join(str(d) for d in mods_dirs) if mods_dirs else '(none)'}")
        logger.info(TAG, f"Use cache  : {self.use_cache}")
        logger.line()

        # The Character tab suggests series from the character index. The language of the titles is
        # the library's Settings (English until the user picks another); this only turns the index on
        # (Group Characters reads the language from the prompt, which this task has none of).
        output_lang = output_language.DEFAULT_LANGUAGE

        tabs = []
        try:
            if scene_dir is not None:
                tabs.append(scene_library_tab(scene_dir, self.use_cache, t("dialog.library.tab_scene")))
                logger.line()
            tabs.append(chara_library_tab(chara_dirs, output_lang, self.use_cache, t("dialog.library.tab_chara")))
            logger.line()
            tabs.append(coordinate_library_tab(chara_dirs, coord_dir, self.use_cache, t("dialog.library.tab_outfit")))
        except BaseException:
            for tab in tabs:                                # the caches of the tabs that were read
                if tab.finish is not None:
                    tab.finish()
            raise

        if not any(tab.items for tab in tabs):
            logger.warning(TAG, "No readable cards found")
            for tab in tabs:
                if tab.finish is not None:
                    tab.finish()
            return

        from kkafio.dialogs.library import library_dialog

        # Opens on the first tab that has cards; library_dialog() runs every tab's finish() (cache
        # saving) when the window is gone, also if it failed.
        initial = next(i for i, tab in enumerate(tabs) if tab.items)
        logger.info(TAG, "Opening the library: " + ", ".join(f"{tab.label} {len(tab.items)}" for tab in tabs))
        # The sidebar's lookup keeps the downloaded folder only when it exists; that is the one whose
        # mods Delete Cards may delete.
        downloaded_mods_dir = self._downloaded_mods_dir
        installed_mods_dir = self._installed_mods_dir
        moved = library_dialog(
            t("dialog.library.title"), tabs, initial, card_mods,
            on_delete=lambda paths: self._delete_marked(paths, chara_dirs, scene_dir, coord_dir, downloaded_mods_dir),
            on_archive=lambda paths: self._archive_marked(paths, coord_dir, installed_mods_dir, downloaded_mods_dir),
            on_extract=self._extract_marked,
            on_download=self._download_marked)
        logger.line()
        logger.success(TAG, "Done — moved: " + ", ".join(f"{tab.label} {n}" for tab, n in zip(tabs, moved)))
