"""
download_missing_mods.py — Find and download mods that characters reference
but are not present in the installed / downloaded mods directories.

Strategy
--------
1. Build / load the mods cache of the installed mods directory and of the downloaded
   mods directory (both default to the game's mods directory when left
   blank; if they resolve to the same folder it is only scanned once).
2. Build / load the chara GUID cache (all GUIDs referenced by chara cards).
3. missing_local = referenced_guids - installed_mods_guids - downloaded_mods_guids
4. Sideloader Modpack mode:
     Skip     — ignore modpack GUIDs entirely (only download local-only mods)
     OnlyUsed — download missing GUIDs that are in the modpack index or at
                one of the Mod Sources
     All      — also download every GUID in the modpack index not installed
5. For each GUID to download:
     a) In modpack index → BetterRepack (httpx, no auth)
     b) Not in index → look the GUID up in mod.json ({guid: [one entry per version, newest
        first]}; kk-mod-scraper; cached in
        CONFIG_DIR/indices and checked for updates at most once an hour). It lists links
        on Google Drive, Mega, Telegram, Gofile, Catbox, MediaFire and Pixeldrain; the ones of the sources checked in "Mod
        Sources" are tried newest version first and, within a version, in the order of that option
        until one downloads the mod. The version is only logged.
        Telegram is the only one that needs an account.
     c) Telegram is checked and "Use Telegram Chat Links" is on → right after the
        index's last Telegram link (the Telegram slot of the order), search each
        configured Telegram Chat Links entry (channel, group, or forum topic) via
        Telegram's server-side document search, and download the first result
        whose filename ends in .zipmod or .zip. Also used for mods the index has
        no link for. Never used without Telegram in "Mod Sources".
     d) Otherwise → log as unresolved
6. Everything is downloaded into the DOWNLOADED mods directory (which also
   receives the report file).
"""

import copy
import asyncio
import os
from datetime import datetime
from pathlib import Path

from kkafio.cards.mods.shared_mods import game_card_dirs
from kkafio.cards.mods.zipmods import build_mods_cache
from kkafio.cards.mods.parsing import scan_chara_guids, scan_coord_guids, scan_scene_guids
from kkafio.cards.mods.png_guids import collect_chara_guids, collect_coord_guids, collect_scene_guids
from kkafio.core import progress
from kkafio.core.errors import InputError
from kkafio.core.game_dirs import expand_library_folders, game_dir_key, resolve_content_dir
from kkafio.core.i18n import t
from kkafio.core.logger import logger
from kkafio.dialogs.progress_dialog import download_progress
from kkafio.indices.mod import load_mod_index, normalize_sources, ordered_links, version_label
from kkafio.indices.modpack import load_modpack_index, url_to_rel_path
from kkafio.services.mod_sources.betterrepack import (
    MAX_CONNECTIONS,
    download_betterrepack,
    make_http_client,
)
from kkafio.services.mod_sources.filehosts import download_via_host
from kkafio.services.mod_sources.telegram.links import (
    parse_chat_links,
    mod_sources_label,
    MOD_SOURCE_LABELS,
    DEFAULT_TELEGRAM_CHAT_LINKS,
)
from kkafio.services.mod_sources.telegram.mods import (
    download_via_teleget,
    search_chat_links_and_download,
)
from kkafio.services.mod_sources.telegram.session import telegram_session as _telegram_session
from kkafio.tasks.base_task import BaseTask, handle_failed_downloads, parse_website_urls

# Where to look manually for mods that couldn't be downloaded (OnFailedDownloads=OpenWebsites).
DEFAULT_WEBSITE_URLS = "https://web.telegram.org/k/#-2549022984\nhttps://kknow.cc/threads/illusion-koikatu-mod-search-thread.1854/post-31659"


# The "attempt" standing for the Telegram Chat Links search among the links of the mod index.
CHAT_SEARCH = "chat_links"


class DownloadMissingMods(BaseTask):
    def __init__(self, config, file_manager):
        super().__init__(config, file_manager)
        cfg = self.config.download_missing_mods
        self.installed_mods_dir_str  : str  = cfg.get("InstalledModsDir",        "")
        self.downloaded_mods_dir_str : str  = cfg.get("DownloadedModsDir",       "")
        # One row per thing to scan for referenced mods: a folder (every chara card, Studio scene and
        # coordinate card in it, subfolders included), a single PNG card, or a game folder token
        # ("$game:charaFemale") resolved against the current game path here, so the setting survives
        # a change of game path. Empty = the game's own chara, scene and coordinate folders.
        paths = cfg.get("InputPaths", [])
        if isinstance(paths, (str, Path)):
            paths = [paths]
        self.input_paths         : list[str] = self._resolve_game_folder_rows(
            expand_library_folders([str(p).strip() for p in paths if p and str(p).strip()],
                                   getattr(self.config, "library_folders", [])),
            self.config.game_path)
        self.use_cache           : bool = cfg.get("UseCache",             True)
        self.on_failed_downloads : list[str] = cfg.get("OnFailedDownloads", ["OpenReport", "CopyToClipboard"])
        self.modpack_mode        : str  = cfg.get("SideloaderModpack",    "OnlyUsed")
        # Where to look for mods outside the modpack, in the order to try them: any of Drive, Mega, Telegram, Gofile, Catbox, MediaFire, Pixeldrain.
        self.mod_sources         : list[str] = cfg.get("ModSources", ["Drive", "Mega", "Telegram", "Gofile", "Catbox", "MediaFire", "Pixeldrain"])
        self.use_telegram_chat_links : bool = cfg.get("UseTelegramChatLinks", True)   # only with Telegram in mod_sources
        self.telegram_chat_links_raw : str = cfg.get("TelegramChatLinks", DEFAULT_TELEGRAM_CHAT_LINKS)
        self.website_urls_raw    : str  = cfg.get("WebsiteUrls", DEFAULT_WEBSITE_URLS)

    @staticmethod
    def _resolve_game_folder_rows(rows: list[str], game_path) -> list[str]:
        """Replace each game folder token by the real folder it names. A token whose folder is not
        available (e.g. the Studio scene folder without Studio) or does not exist is skipped."""
        out: list[str] = []
        for row in rows:
            if game_dir_key(row) is None:
                out.append(row)
                continue
            folder, label = resolve_content_dir(row, game_path)
            if folder is None or not folder.exists():
                logger.info("DLMOD", f"{label}: game folder not available - skipping")
                continue
            out.append(str(folder))
        return out

    @staticmethod
    def _write_readme(
        installed_mods_dir: Path,
        downloaded_mods_dir: Path,
        chara_guids: set[str],
        scene_guids: set[str],
        coord_guids: set[str],
        local_guids: set[str],
        modpack_index: dict[str, list[str]],
        to_download: set[str],
        from_betterrepack: dict[str, list[str]],
        downloaded_br: dict[str, str],
        from_other: list[str],
        downloaded_other: dict[str, str],
        unresolved: list[str],
        failed_guids: set[str],
        ok: int,
        fail: int,
        modpack_mode: str,
        mod_sources: str,
        generated: str,
    ) -> Path | None:
        """Write a report to downloaded_mods_dir summarising the download run.

        Returns the report's path, or None if it couldn't be written."""
        referenced_guids = chara_guids | scene_guids | coord_guids
        missing_all = referenced_guids - local_guids

        modpack_covered = referenced_guids & set(modpack_index.keys())
        if modpack_mode == "Skip":
            covered_count = len(local_guids & referenced_guids)
        else:
            covered_count = len((local_guids | modpack_covered) & referenced_guids)

        lines: list[str] = [
            "KKAFIO — Download Missing Mods Report",
            f"Generated        : {generated}",
            f"Installed mods dir  : {installed_mods_dir}",
            f"Downloaded mods dir : {downloaded_mods_dir}",
            f"Sideloader mode  : {modpack_mode}",
            f"Mod sources     : {mod_sources}",
            "",
            "=" * 60,
            "",
            f"Character card mod references : {len(chara_guids)}",
            f"Scene mod references          : {len(scene_guids)}",
            f"Coordinate mod references     : {len(coord_guids)}",
            f"Already installed / covered   : {covered_count}",
            f"Missing total                 : {len(missing_all)}",
            f"Queued for download           : {len(to_download)}",
            f"  — from BetterRepack         : {len(from_betterrepack)}",
            f"  — from other sources        : {len(from_other)}",
            "",
            f"Downloaded successfully : {ok}",
            f"Failed                  : {fail + len(unresolved)}",
            "",
        ]

        # Mods with no source found (not in the modpack index, no other
        # source) and mods whose download failed are reported together.
        all_failed = set(unresolved) | set(failed_guids)
        if all_failed:
            lines += [
                "=" * 60,
                f"Failed mods ({len(all_failed)}):",
                "These mods could not be downloaded (no source found, or the download failed).",
                "Check your internet connection and try again, or search for them manually",
                "on kk.now.cc, koikatsucards.com, telegram, discord or game modding communities.",
                "",
            ]
            for guid in sorted(all_failed):
                lines.append(f"  ✗ {guid}")
            lines.append("")

        # Only list mods that were actually downloaded (not skipped/already present)
        if downloaded_br:
            lines.append("Downloaded from BetterRepack:")
            for guid, rel in sorted(downloaded_br.items()):
                lines.append(f"  + {guid}")
                lines.append(f"    {rel}")
            lines.append("")

        if downloaded_other:
            lines.append("Downloaded from other sources:")
            for guid, source in sorted(downloaded_other.items()):
                lines.append(f"  + {guid} ({source})")
            lines.append("")

        if modpack_mode == "Skip":
            modpack_missing = referenced_guids & set(modpack_index.keys()) - local_guids
            if modpack_missing:
                lines += [
                    "=" * 60,
                    f"Sideloader Modpack mods skipped ({len(modpack_missing)}) — mode is 'Skip':",
                    "These mods are part of the Sideloader Modpack and were not downloaded.",
                    "Install the Sideloader Modpack from: https://dl.betterrepack.com/",
                    "",
                ]
                for guid in sorted(modpack_missing):
                    lines.append(f"  ~ {guid} ({url_to_rel_path(modpack_index[guid][0])})")
                lines.append("")

        readme_path = downloaded_mods_dir / "kkafio_missing_mods_report.txt"
        try:
            readme_path.write_text("\n".join(lines), encoding="utf-8")
            logger.info("DLMOD", f"Report saved: {readme_path}")
            return readme_path
        except Exception as e:
            logger.warning("DLMOD", f"Could not write report: {e}")
            return None

    def _first_input_folder(self) -> str:
        """The first folder among the input paths ("" if there is none), for Organize Library."""
        folders = [p for p in self.input_paths if Path(p).is_dir()]
        if len(folders) > 1 or any(Path(p).is_file() for p in self.input_paths):
            logger.info("DLMOD", "Organize Library works on one folder: using the first listed folder"
                                 if folders else "Organize Library works on folders: using the game's own folders")
        return folders[0] if folders else ""

    def _resolve_inputs(self) -> tuple[list[Path], list[Path], list[Path], list[Path]]:
        """Split the input paths into (chara folders, scene folders, coord folders, single PNG files).

        With no input paths the game's own chara, scene and coordinate folders are used, each only
        for its own card type (the scene folder only if Studio is installed). A listed folder is
        scanned for all three card types. Everything is checked before anything is scanned. A file
        inside a listed folder is left to that folder's scan, and a path listed twice is used once.
        """
        if not self.input_paths:
            chara, scene, coord = game_card_dirs(self.config.game_path)
            chara, scene, coord = ([d for d in dirs if d.exists()] for dirs in (chara, scene, coord))
            if not chara:
                raise InputError("No input paths set and the game's chara folders could not be found.",
                                 tag="DLMOD")
            return chara, scene, coord, []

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
                if path.suffix.lower() == ".png":
                    files.append(path)
                else:
                    logger.warning("DLMOD", f"Skipping {path}: only .png cards and folders are accepted")
            elif path.is_dir():
                folders.append(path)
            else:
                raise InputError(f"Input path does not exist: {path}", tag="DLMOD")

        def inside(file: Path) -> bool:
            for folder in folders:
                try:
                    file.relative_to(folder)
                except ValueError:
                    continue
                return True
            return False

        covered = [f for f in files if inside(f)]
        for f in covered:
            logger.info("DLMOD", f"{f.name}: inside a listed folder, handled by its scan")
        files = [f for f in files if f not in covered]
        if not folders and not files:
            raise InputError("None of the input paths can be scanned.", tag="DLMOD")
        return folders, list(folders), list(folders), files

    @staticmethod
    def _scan_single_files(files: list[Path]) -> tuple[set[str], set[str], set[str]]:
        """(chara, scene, coord) GUIDs referenced by single PNG files. Each file is a chara card,
        a coordinate card or a Studio scene, whichever it turns out to be; a PNG that is none of
        them is skipped with a note."""
        chara: set[str] = set()
        scene: set[str] = set()
        coord: set[str] = set()
        for png in files:
            for scan, bucket in ((scan_chara_guids, chara), (scan_coord_guids, coord), (scan_scene_guids, scene)):
                try:
                    found = scan(png)
                except Exception as e:
                    logger.debug("DLMOD", f"Could not parse {png}: {type(e).__name__}: {e}")
                    found = None
                if found is not None:
                    bucket.update(g for g in found if g)
                    break
            else:
                logger.info("DLMOD", f"{png.name}: not a character, coordinate or scene card - skipped")
        return chara, scene, coord

    def _open_organize_library(self, installed_mods_dir: Path, downloaded_mods_dir: Path) -> None:
        """The "Open Organize Library" case of "If Mods Fail To Download": run Organize Library with this
        run's folders (cards and both mods folders) and cache setting, so the cards that still miss
        mods can be looked at, archived or deleted. Best effort — a problem is only logged."""
        try:
            from kkafio.tasks.organize_library import OrganizeLibrary
            library_cfg = dict(self.config.organize_library)
            # The library works on one folder per card type, so it gets the first folder of the
            # input paths for all three (blank = the game's own folders when none is listed).
            library_dir = self._first_input_folder()
            library_cfg.update({
                "CharaDir"         : library_dir,
                "SceneDir"         : library_dir,
                "CoordDir"         : library_dir,
                "InstalledModsDir" : str(installed_mods_dir),
                "DownloadedModsDir": str(downloaded_mods_dir),
                "UseCache"         : self.use_cache,
            })
            config = copy.copy(self.config)         # leaves the real Organize Library settings alone
            config.organize_library = library_cfg
            logger.info("DLMOD", "Opening Organize Library")
            OrganizeLibrary(config, self.file_manager).run()
        except Exception as e:
            logger.warning("DLMOD", f"Could not open Organize Library: {e}")

    def run(self) -> None:
        game_path = self.config.game_path

        # ── Resolve directories ───────────────────────────────────────────
        # Installed and downloaded mods dirs each fall back to the game's mods dir
        # when left blank.
        default_mods_dir = game_path["mods"] if "mods" in game_path else None

        def _resolve_mods_dir(value: str, label: str) -> Path | None:
            if value.strip():
                return Path(value.strip())
            if default_mods_dir is not None:
                return Path(default_mods_dir)
            logger.error("DLMOD",
                f"{label} mods directory not set and not resolvable from game path.")
            return None

        installed_mods_dir  = _resolve_mods_dir(self.installed_mods_dir_str,  "Installed")
        downloaded_mods_dir = _resolve_mods_dir(self.downloaded_mods_dir_str, "Downloaded")
        if installed_mods_dir is None or downloaded_mods_dir is None:
            return

        if not installed_mods_dir.exists():
            logger.error("DLMOD", f"Installed mods directory does not exist: {installed_mods_dir}")
            return

        # The downloaded dir only receives downloads, so create it if needed.
        if not downloaded_mods_dir.exists():
            try:
                downloaded_mods_dir.mkdir(parents=True, exist_ok=True)
                logger.info("DLMOD", f"Created downloaded mods directory: {downloaded_mods_dir}")
            except OSError as e:
                logger.error("DLMOD",
                    f"Downloaded mods directory does not exist and could not be created: "
                    f"{downloaded_mods_dir} ({e})")
                return

        try:
            same_mods_dir = installed_mods_dir.resolve() == downloaded_mods_dir.resolve()
        except OSError:
            same_mods_dir = installed_mods_dir == downloaded_mods_dir

        chara_dirs, scene_dirs, coord_dirs, files = self._resolve_inputs()

        self.log_start("DLMOD")
        if same_mods_dir:
            logger.info("DLMOD", f"Mods dir  : {downloaded_mods_dir} (installed and downloaded)")
        else:
            logger.info("DLMOD", f"Installed mods dir : {installed_mods_dir}")
            logger.info("DLMOD", f"Downloaded mods dir: {downloaded_mods_dir}")
        for d in dict.fromkeys((*chara_dirs, *scene_dirs, *coord_dirs)):
            logger.info("DLMOD", f"Input dir : {d}")
        if files:
            logger.info("DLMOD", f"Input files: {len(files)} PNG file(s)")
        logger.info("DLMOD", f"Modpack   : {self.modpack_mode}")

        # ── Step 1: mods caches (installed + downloaded) ──────────────────────────
        # guid_str_map deliberately EXCLUDES the Sideloader Modpack subtree
        # (include_modpack=False) and only covers the DOWNLOADED dir — it is the
        # set new downloads get written into ("Local GUIDs: N" describes the
        # user's own non-modpack mods there).
        guid_str_map = build_mods_cache(downloaded_mods_dir, include_modpack=False, use_cache=self.use_cache)
        logger.info("DLMOD", f"Downloaded dir GUIDs : {len(guid_str_map)}")

        # But "is this GUID already installed at all" (used below to decide
        # what's actually missing) needs the FULL picture — including mods
        # inside a Sideloader Modpack folder, which is where BetterRepack's
        # own installer puts everything — from BOTH directories:
        #   missing = referenced - installed GUIDs - downloaded GUIDs
        # Otherwise "OnlyUsed" would re-download every modpack GUID the user
        # already has, and "All" would try to re-download the whole modpack.
        # The cache file is shared between include_modpack scopes, so this
        # doesn't re-hash anything the call above already covered.
        downloaded_guid_map = build_mods_cache(downloaded_mods_dir, include_modpack=True, use_cache=self.use_cache)
        downloaded_guids: set[str] = set(downloaded_guid_map.keys())

        if same_mods_dir:
            installed_guids: set[str] = set(downloaded_guids)
        else:
            installed_guid_map = build_mods_cache(installed_mods_dir, include_modpack=True, use_cache=self.use_cache)
            installed_guids = set(installed_guid_map.keys())
            logger.info("DLMOD", f"Installed dir GUIDs : {len(installed_guids)}")

        all_local_guids: set[str] = installed_guids | downloaded_guids

        # ── Step 2: modpack index ─────────────────────────────────────────
        modpack_index = load_modpack_index() or {}
        if modpack_index:
            logger.info("DLMOD", f"Modpack index loaded: {len(modpack_index)} GUIDs")
        else:
            logger.warning("DLMOD",
                "Modpack index unavailable (download failed and no cached copy) — "
                "BetterRepack downloads unavailable.")

        # ── Step 3: chara + scene + coord GUIDs ─────────────────────────────
        # A listed folder is scanned for all three card types (each scan skips the cards of the other
        # types); the game's own folders only for their own type. Single files are read one by one.
        chara_guids = collect_chara_guids(chara_dirs, self.use_cache)
        scene_guids = collect_scene_guids(scene_dirs, self.use_cache) if scene_dirs else set()
        coord_guids = collect_coord_guids(coord_dirs, self.use_cache) if coord_dirs else set()
        if files:
            f_chara, f_scene, f_coord = self._scan_single_files(files)
            chara_guids |= f_chara
            scene_guids |= f_scene
            coord_guids |= f_coord
        logger.info("DLMOD", f"Chara references: {len(chara_guids)} unique GUIDs")
        logger.info("DLMOD", f"Scene references: {len(scene_guids)} unique GUIDs")
        logger.info("DLMOD", f"Coord references: {len(coord_guids)} unique GUIDs")

        referenced_guids = chara_guids | scene_guids | coord_guids

        # ── Step 4: decide what to download ──────────────────────────────
        # all_local_guids = installed dir GUIDs | downloaded dir GUIDs (both including
        # any Sideloader Modpack subtree) — see Step 1 — so a mod already
        # present in either directory isn't treated as missing.
        missing_local: set[str] = referenced_guids - all_local_guids

        match self.modpack_mode:
            case "Skip":
                to_download = {g for g in missing_local if g not in modpack_index}
            case "OnlyUsed":
                to_download = missing_local
            case "All":
                to_download = missing_local | (set(modpack_index.keys()) - all_local_guids)
            case _:
                to_download = missing_local

        logger.info("DLMOD",
            f"Missing local: {len(missing_local)} | "
            f"To download ({self.modpack_mode}): {len(to_download)}")

        if not to_download:
            logger.success("DLMOD", "Nothing to download.")
            return

        # ── Step 5: partition ─────────────────────────────────────────────
        source_keys       = normalize_sources(self.mod_sources)   # ("drive", "telegram", ...) in order
        use_telegram      = "telegram" in source_keys
        use_chat_links    = use_telegram and self.use_telegram_chat_links
        use_other_sources = bool(source_keys)
        sources_label     = mod_sources_label(source_keys, use_chat_links)
        if not use_other_sources:
            logger.info("DLMOD",
                "No Mod Source is selected — "
                "only BetterRepack mods will be downloaded.")
        else:
            logger.info("DLMOD", f"Mod sources: {sources_label}")
            if self.use_telegram_chat_links and not use_telegram:
                logger.info("DLMOD",
                    "Telegram is not one of the Mod Sources — "
                    "Telegram Chat Links will not be used.")

        from_betterrepack: dict[str, list[str]] = {}
        from_other       : list[str]      = []
        unresolved       : list[str]      = []

        for guid in sorted(to_download):
            if guid in modpack_index:
                from_betterrepack[guid] = modpack_index[guid]
            elif use_other_sources:
                from_other.append(guid)
            else:
                unresolved.append(guid)

        logger.info("DLMOD",
            f"  BetterRepack: {len(from_betterrepack)} | "
            f"Other sources: {len(from_other)} | "
            f"Unresolved: {len(unresolved)}")

        if unresolved:
            logger.warning("DLMOD",
                f"{len(unresolved)} GUID(s) failed (no source found):")
            for guid in unresolved:
                logger.warning("DLMOD", f"  {guid}")

        # ── Step 6: download ──────────────────────────────────────────────
        ok = fail = 0
        failed_guids:  set[str]  = set()
        downloaded_br:  dict[str, str] = {}    # guid -> path (below the mods dir) of the file saved
        downloaded_other: dict[str, str] = {}   # guid -> the source it came from (Google Drive, Mega, Gofile, ...)

        async def _run_all() -> None:
            nonlocal ok, fail, failed_guids, downloaded_br, downloaded_other
            async with make_http_client() as br_client:

                # BetterRepack — parallel (bounded by br_slots below)
                br_failed     = {}   # guid -> rel_path for failed BR downloads
                downloaded_br = {}     # actually downloaded (not skipped)

                if from_betterrepack:
                    logger.info("DLMOD",
                        f"Downloading {len(from_betterrepack)} mod(s) from BetterRepack...")
                    # Modpack mods download in parallel, MAX_CONNECTIONS at a time. The
                    # semaphore (rather than letting every task queue on the HTTP
                    # client's connection pool) keeps mods waiting for a free slot from
                    # running into the client's pool timeout on big batches.
                    br_slots = asyncio.Semaphore(MAX_CONNECTIONS)

                    async def _br_one(guid: str, urls: list[str]):
                        try:
                            async with br_slots:
                                res = await download_betterrepack(
                                    br_client, guid, urls, downloaded_mods_dir, guid_str_map,
                                    getattr(modpack_index, "versions", None))
                        except Exception as exc:
                            res = exc
                        # Tell the progress window as each mod finishes. A failure that is
                        # about to be retried via the other sources is not final yet.
                        if res is True:
                            progress.count("ok")
                            progress.item_done()
                        elif res == "skipped":
                            progress.count("skipped")
                            progress.item_done()
                        elif not use_other_sources:
                            progress.count("failed")
                            progress.item_done()
                        return res

                    results = await asyncio.gather(*[
                        _br_one(guid, urls)
                        for guid, urls in from_betterrepack.items()
                    ], return_exceptions=True)
                    for guid, result in zip(from_betterrepack, results, strict=True):
                        if result is True:
                            ok += 1
                            # The URL that worked may not be the first one.
                            downloaded_br[guid] = Path(guid_str_map[guid]).relative_to(
                                downloaded_mods_dir).as_posix()
                        elif result == "skipped":
                            pass  # already existed — don't count or report
                        else:
                            fail += 1
                            if isinstance(result, Exception):
                                logger.error("DLMOD", f"Exception [{guid}]: {result}")
                            # Queue for the other sources if any is selected
                            if use_other_sources:
                                # They save into the same modpack subfolder.
                                br_failed[guid] = url_to_rel_path(from_betterrepack[guid][0])
                                logger.info("DLMOD",
                                    f"  [{guid}] will be retried via the other sources")
                            else:
                                failed_guids.add(guid)

                # Merge BetterRepack failures into the queue of the other sources
                other_queue: list[tuple[str, str | None]] = [
                    (guid, None) for guid in from_other
                ] + [
                    (guid, rel) for guid, rel in br_failed.items()
                ]

                # Sequential. Links are tried in the order of the Mod Sources option.
                if other_queue:
                    # The index lists, per mod, its links on Google Drive, Mega, Telegram, Gofile, Catbox, MediaFire and Pixeldrain.
                    mod_index = await load_mod_index(br_client)

                    chat_links: list[tuple[str | int, int | None]] = []
                    if use_chat_links:
                        chat_links = parse_chat_links(self.telegram_chat_links_raw)
                        if not chat_links:
                            logger.warning("DLMOD",
                                "Use Telegram Chat Links is on but no valid "
                                "chat links are configured — nothing to search.")

                    logger.info("DLMOD",
                        f"Processing {len(other_queue)} mod(s) via {sources_label}...")

                    async with _telegram_session(use_telegram) as telegram:
                        tg_data = tg_client = teleget_downloader = None
                        if telegram is not None:
                            tg_data, tg_client, teleget_downloader = telegram

                        try:
                            for guid, rel_path in other_queue:
                                found_source = False
                                success: bool | str = False
                                via = ""
                                progress.set_current(guid)

                                # What to try, in order: the links of the index of every selected
                                # source, newest version first and, within a version, in the order of
                                # Mod Sources. The Telegram Chat Links search comes right after the
                                # last Telegram link, and is also what is left (at the end) for a mod
                                # the index has no Telegram link for. Telegram (links and chats) is
                                # skipped when it couldn't be connected.
                                entry = mod_index.get(guid)
                                usable = tuple(s for s in source_keys if s != "telegram" or telegram is not None)
                                attempts: list[tuple[str, str, str]] = ordered_links(entry, usable)   # (source, link, version)
                                if chat_links and telegram is not None:
                                    last_telegram = max((i for i, (s, _, _) in enumerate(attempts) if s == "telegram"),
                                                        default=len(attempts) - 1)
                                    attempts.insert(last_telegram + 1, (CHAT_SEARCH, "", ""))

                                if not any(source != CHAT_SEARCH for source, _, _ in attempts):
                                    logger.warning("DLMOD",
                                        f"  {guid} — no link in the mod index "
                                        f"for the selected sources")

                                for n, (source, link, version) in enumerate(attempts, 1):
                                    if source == CHAT_SEARCH:
                                        logger.info("DLMOD",
                                            f"  Trying Telegram Chat Links for {guid}...")
                                        chat_found, success = await search_chat_links_and_download(
                                            guid, chat_links, downloaded_mods_dir, tg_data,
                                            guid_str_map, tg_client,
                                            downloader=teleget_downloader,
                                            rel_path=rel_path,
                                        )
                                        found_source = found_source or chat_found
                                        via = "Telegram Chat Links"
                                    else:
                                        found_source = True
                                        logger.info("DLMOD", f"  Link ({source}, {version_label(version)}): {link}")
                                        # Pass rel_path so the file is saved to the
                                        # same subfolder as the modpack index
                                        if source == "telegram":
                                            success = await download_via_teleget(
                                                guid, link, downloaded_mods_dir, tg_data,
                                                guid_str_map, tg_client,
                                                downloader=teleget_downloader,
                                                rel_path=rel_path,
                                            )
                                        else:
                                            success = await download_via_host(
                                                source, link, guid, downloaded_mods_dir,
                                                br_client, rel_path=rel_path,
                                            )
                                        via = MOD_SOURCE_LABELS.get(source, source)
                                    if success in (True, "skipped"):
                                        break
                                    if n < len(attempts):
                                        logger.warning("DLMOD",
                                            f"  {via} failed — trying the next one")

                                if success == "skipped":
                                    # already existed — don't count it as a download or report it
                                    progress.count("skipped")
                                elif success is True:
                                    progress.count("ok")
                                    failed_guids.discard(guid)
                                    downloaded_other[guid] = via
                                    if guid in br_failed:
                                        fail -= 1
                                    ok += 1
                                elif found_source:
                                    progress.count("failed")
                                    # A source was identified somewhere but the
                                    # download itself failed
                                    failed_guids.add(guid)
                                    if guid not in br_failed:
                                        fail += 1
                                else:
                                    # No source found anywhere that was tried.
                                    # A br_failed guid was already counted
                                    # into `fail` back in the BetterRepack
                                    # loop (deferred there pending this
                                    # retry) — since it's ending up
                                    # here as unresolved rather than a
                                    # confirmed failure, undo that count so
                                    # the final "failed: N, unresolved: M"
                                    # summary doesn't count the same guid
                                    # in both buckets.
                                    if guid in br_failed:
                                        fail -= 1
                                        failed_guids.discard(guid)
                                    unresolved.append(guid)
                                    progress.count("failed")
                                progress.item_done()
                        finally:
                            progress.set_current(None)

        async def _run_with_progress() -> None:
            # The progress window is shown for the whole run; Cancel in it cancels this coroutine.
            async with download_progress(t("dialog.progress.mods_title"), "mods", len(to_download)):
                # Mods with no source at all are failures from the start.
                for _ in unresolved:
                    progress.count("failed")
                    progress.item_done()
                await _run_all()

        try:
            asyncio.run(_run_with_progress())
        except asyncio.CancelledError:
            logger.warning("DLMOD", "Cancelled from the progress window — stopping.")

        logger.line()

        # Write the report to the downloaded mods dir summarising what was downloaded
        report_path = self._write_readme(
            installed_mods_dir    = installed_mods_dir,
            downloaded_mods_dir   = downloaded_mods_dir,
            chara_guids       = chara_guids,
            scene_guids       = scene_guids,
            coord_guids       = coord_guids,
            # Union of both directories (incl. any Sideloader Modpack
            # subtree), same as missing_local above.
            local_guids       = all_local_guids,
            modpack_index     = modpack_index,
            to_download       = to_download,
            from_betterrepack = from_betterrepack,
            downloaded_br     = downloaded_br,
            from_other        = from_other,
            downloaded_other  = downloaded_other,
            unresolved        = unresolved,
            failed_guids      = failed_guids,
            ok                = ok,
            fail              = fail,
            modpack_mode      = self.modpack_mode,
            mod_sources       = sources_label,
            generated         = datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

        logger.success("DLMOD",
            f"Done — downloaded: {ok}, failed: {fail + len(unresolved)}")

        # Act on the report when anything is still missing or a download failed
        # (mods skipped on purpose via the Sideloader Modpack mode don't count).
        if unresolved or failed_guids or fail:
            handle_failed_downloads("DLMOD", report_path, self.on_failed_downloads,
                                    sorted(set(unresolved) | failed_guids),
                                    parse_website_urls(self.website_urls_raw))
            if "OrganizeLibrary" in self.on_failed_downloads:
                self._open_organize_library(installed_mods_dir, downloaded_mods_dir)
