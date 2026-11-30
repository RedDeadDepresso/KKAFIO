# coding:utf-8
"""
task_specs.py — The declaration of every KKAFIO task (see `kkafio.registry`).

To add a task: write the class in ``tasks/``, add its `TaskSpec` here, add it to
interface.json, and run ``tools/generate_config.py``. The subcommand, its
options, its dispatch from ``run`` and its config overrides all follow from the
spec — there is no CLI code to write.

Order matters in two places: `TASK_SPECS` is the order subcommands appear in
``--help``, and within a spec the options are in ``--help`` order.

Keep this module light: it is imported on every invocation, so it must never
import a task class (specs name them by ``"module:Class"`` string instead).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

from kkafio.core.game_dirs import ALL_GAME_DIR_TOKENS, GAME_DIRS, game_dir_from_cli
from kkafio.registry import Custom, GameFolders, TaskSpec, Toggle, Value


# ---------------------------------------------------------------------------
# Small helpers used by several specs
# ---------------------------------------------------------------------------

def _read_if_file(value: str) -> str:
    """``--links`` accepts either the URLs themselves or a text file holding them."""
    path = Path(value)
    return path.read_text(encoding="utf-8") if path.is_file() else value


def _content_type_toggles(*flags: str) -> tuple[Toggle, ...]:
    """The ``--chara/--no-chara`` ... pairs shared by install/uninstall-contents."""
    return tuple(Toggle(flag, key=flag.capitalize()) for flag in flags)


def _coalesce_context_menu(command: str, args: argparse.Namespace, overrides: dict[str, Any],
                           *, default_output_dir: bool = False, key: str = "ContentPaths") -> bool:
    """Explorer runs the context-menu entry once per selected file; merge those
    simultaneous invocations into a single combined run.

    Returns ``False`` for every invocation but the one that owns the batch
    (those must not run anything); for the owner, replaces ``ContentPaths`` with
    the whole batch. With ``default_output_dir``, an unset output folder becomes
    the common parent of the selection (the cards are being combined into one
    archive, so each card's own folder is the wrong default).
    """
    paths = overrides.get(key)
    if not (getattr(args, "context_menu", False) and paths and len(paths) == 1):
        return True
    from kkafio.system.context_menu_batch import coordinate_batch
    batch = coordinate_batch(command, Path(paths[0]))
    if batch is None:
        return False                      # a sibling invocation is handling this whole batch
    overrides[key] = [str(p) for p in batch]
    if default_output_dir and "OutputPath" not in overrides:
        overrides["OutputPath"] = os.path.commonpath([str(Path(p).parent) for p in batch])
    return True


def _pause_if_context_menu(args: argparse.Namespace) -> None:
    """Keep the console window open after a context-menu run so the log can be read."""
    if getattr(args, "context_menu", False):
        input("\nPress Enter to close...")


def _hint_language_choices() -> list[str]:
    from kkafio.cards.chara.hint_language import choices
    return choices()


def _prompt_language_choices() -> list[str]:
    from kkafio.cards.chara.prompt_language import choices
    return choices()


_PROMPT_LANGUAGE_HELP = (
    "Language of the LLM's answer: 'custom' = send the Prompt option's text, or one of \
the languages (default: en_us) to send the built-in prompt for it, which asks for series titles / names in that \
language (the Prompt option is then ignored). With --hints-language detect, the hints use this \
language too"
)


_CONTEXT_MENU_HELP = (
    "Internal flag set by the context menu (via kkafio_setup.bat): coalesces multiple "
    "simultaneous Explorer-selection invocations (one per selected file) "
    "into a single combined run instead of processing each file separately"
)


# ---------------------------------------------------------------------------
# Tasks that need a bit more than a flat list of options
# ---------------------------------------------------------------------------

def _download_missing_mods_prepare(args: argparse.Namespace, overrides: dict[str, Any]) -> None:
    # --mods-dir is the legacy single-directory flag: it sets both directories
    # unless the specific flag is also given.
    installed_dir = args.installed_mods_dir or args.mods_dir or None
    downloaded_dir = args.downloaded_mods_dir or args.mods_dir or None
    if installed_dir is not None:
        overrides["InstalledModsDir"] = installed_dir
    if downloaded_dir is not None:
        overrides["DownloadedModsDir"] = downloaded_dir
    if args.no_chara or args.no_scene or args.no_coord:
        overrides["ContentTypes"] = [
            name for name, skipped in (("Chara", args.no_chara),
                                       ("Scene", args.no_scene),
                                       ("Coord", args.no_coord))
            if not skipped
        ]


def _organize_library_prepare(args: argparse.Namespace, overrides: dict[str, Any]) -> None:
    # Same as Download Missing Mods: --mods-dir is the legacy single-directory flag and sets
    # both directories unless the specific flag is also given.
    installed_dir = args.installed_mods_dir or args.mods_dir or None
    downloaded_dir = args.downloaded_mods_dir or args.mods_dir or None
    if installed_dir is not None:
        overrides["InstalledModsDir"] = installed_dir
    if downloaded_dir is not None:
        overrides["DownloadedModsDir"] = downloaded_dir


def _filter_duplicates_prepare(args: argparse.Namespace, overrides: dict[str, Any]) -> None:
    # --input is a shorthand: scan this one folder, unless --content-dir / --game-dir
    # also name folders (those win).
    if args.input:
        overrides.setdefault("ContentDirs", [args.input])


def _export_mods_guids(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--guids", metavar="TEXT", default=None,
                       help="GUIDs to export — one per line or comma-separated. Accepts a Download "
                            "Missing Mods report pasted directly (bullets like '!', '\u2717', '+', '~' and "
                            "trailing '(...)' notes are stripped automatically). "
                            "(default: ExportMods.Guids from config)")
    group.add_argument("--guids-file", metavar="FILE", default=None,
                       help="Read GUIDs from a text file instead of passing them inline "
                            "(e.g. a saved kkafio_missing_mods_report.txt)")


def _export_mods_guids_override(args: argparse.Namespace) -> dict[str, Any]:
    guids = args.guids
    if args.guids_file:
        guids = Path(args.guids_file).read_text(encoding="utf-8")
    return {} if guids is None else {"Guids": guids}


def _delete_unused_mods_exceptions(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--exceptions", metavar="TEXT", default=None,
                       help="Exception list, one entry per line: 'Folder\\\\' (ends in a slash) protects a "
                            "folder inside mods, a name ending in .zip/.zipmod protects that file, anything "
                            "else is a GUID. (default: DeleteUnusedMods.ExceptionList from config)")
    group.add_argument("--exceptions-file", metavar="FILE", default=None,
                       help="Read the exception list from a text file instead")


def _delete_unused_mods_exceptions_override(args: argparse.Namespace) -> dict[str, Any]:
    text = args.exceptions
    if args.exceptions_file:
        text = Path(args.exceptions_file).read_text(encoding="utf-8")
    return {} if text is None else {"ExceptionList": text}


def _create_backup_folders(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("folder selection (each pair overrides its config flag)")
    for flag in ("mods", "userdata", "bepinex"):
        group.add_argument(f"--{flag}", dest=flag, action="store_true", default=False)
        group.add_argument(f"--no-{flag}", dest=f"no_{flag}", action="store_true", default=False)


def _create_backup_folders_override(args: argparse.Namespace) -> dict[str, Any]:
    # Enabling wins over disabling if both are given; neither leaves config alone.
    out: dict[str, Any] = {}
    for flag, key in (("mods", "mods"), ("userdata", "UserData"), ("bepinex", "BepInEx")):
        if getattr(args, flag):
            out[key] = True
        elif getattr(args, f"no_{flag}"):
            out[key] = False
    return out


_DUPLICATE_ACTIONS = {"move-rename": "Move & Rename", "move": "Move", "delete": "Delete"}

_SIMILARITY_MODES = {"cover": "Similar cover", "name": "Same name", "filename": "Similar filename"}


# ---------------------------------------------------------------------------
# The specs, in --help order
# ---------------------------------------------------------------------------

TASK_SPECS: tuple[TaskSpec, ...] = (

    TaskSpec(
        name="InstallContents", command="install-contents",
        help="Copy cards / mods / overlays into the game",
        target="kkafio.tasks.install_contents:InstallContents",
        options=(
            # Blank --input means "use the configured paths" here (unlike most tasks).
            Value("--input", "-i", key="InputPaths", action="append", ignore_blank=True,
                  metavar="PATH", default=None,
                  help="Folder to scan, a single file (.png / .zipmod), or a .zip/.rar/.7z archive to extract and scan; "
                       "repeat for several (default: InputPaths from config)"),
            Toggle("extract-archive", key="ExtractArchive"),
            *_content_type_toggles("chara", "mods", "coords", "scenes", "overlays"),
        ),
    ),

    TaskSpec(
        name="UninstallContents", command="uninstall-contents",
        help="Remove cards / mods from the game",
        target="kkafio.tasks.uninstall_contents:UninstallContents",
        options=(
            Value("--input", "-i", key="InputPaths", action="append", ignore_blank=True,
                  metavar="PATH", default=None,
                  help="Folder to scan, or a single file (.png / .zipmod); "
                       "repeat for several (default: InputPaths from config)"),
            *_content_type_toggles("chara", "mods", "coords", "scenes", "overlays"),
            Toggle("check-shared-mods", key="CheckSharedMods",
                   help="Before removing a zipmod, verify no remaining character/scene/coordinate "
                        "still uses it (default: on)",
                   off_help="Skip the shared-mod check — faster, but may remove mods other cards still need"),
            Toggle("use-cache", key="UseCache",
                   help="Reuse the mod and card GUID caches for the shared-mod check (overrides config)",
                   off_help="Disable cache and do a full scan (overrides config)"),
        ),
    ),

    TaskSpec(
        name="ExportFavoriteAuthors", command="export-favorite-authors",
        help="Export the authors you follow on pixiv and favorite on pawchive as a JSON file for kk-authors",
        target="kkafio.tasks.export_favorite_authors:ExportFavoriteAuthors",
        options=(
            Value("--output", "-o", key="OutputPath", metavar="DIR", default=None,
                  help="Folder to save kkafio_favorite_authors.json in "
                       "(default: ExportFavoriteAuthors.OutputPath from config)"),
            Value("--sources", key="Sources", default=None, nargs="+", choices=["Pixiv", "Pawchive"],
                  metavar="SOURCE",
                  help="Which sites to read: Pixiv (followed users), Pawchive (favorite creators). "
                       "Default: the setting in the config (both)"),
            Toggle("private-follows", key="IncludePrivateFollows",
                   help="Also export the users you follow privately on pixiv (default: on)",
                   off_help="Only export your public pixiv follows"),
        ),
    ),

    TaskSpec(
        name="FilterConvertKKS", command="filter-convert-kks",
        help="Convert KKS cards and scenes to KK and/or sort each type into its own folder",
        target="kkafio.tasks.filter_convert_kks:FilterConvertKKS",
        options=(
            Value("--input", "-i", key="InputPaths", action="append", ignore_blank=True,
                  metavar="PATH", default=None,
                  help="Folder to scan, a single PNG file, or a .zip/.rar/.7z archive to extract and scan; "
                       "repeat for several (default: InputPaths from config)"),
            Toggle("convert", key="Convert",
                   help="Produce a KK-compatible copy of each KKS card and scene, saved next to its original "
                        "(then sorted/kept by --kk-action, not --kks-action)"),
            Value("--kk-action", key="KKAction", choices=["Keep", "Move", "Delete"], default=None,
                  help="What to do with KK/KKSP cards found (including converted KKS card/scene copies). Default: Keep"),
            Value("--kks-action", key="KKSAction", choices=["Keep", "Move", "Delete"], default=None,
                  help="What to do with the original KKS cards and scenes found. Default: Keep"),
            Toggle("extract-archive", key="ExtractArchive"),
        ),
    ),

    TaskSpec(
        name="DownloadContents", command="download-contents",
        help="Download character cards from db.bepis.moe or koikatsucards.com",
        target="kkafio.tasks.download_contents:DownloadContents",
        options=(
            Value("--links", key="Links", transform=_read_if_file, ignore_blank=True,
                  default=None, metavar="URLS_OR_FILE",
                  help="Newline-separated URLs, or path to a .txt file containing them "
                       "(default: DownloadContents.Links from config)"),
            Value("--output-dir", key="OutputDir", default=None, metavar="DIR",
                  help="Directory to save downloaded cards (default: DownloadContents.OutputDir from config)"),
            Toggle("skip-downloaded", key="SkipDownloaded",
                   help="Skip already-downloaded URLs (overrides config)",
                   off_help="Re-download even if previously downloaded (overrides config)"),
            Value("--on-failed-downloads", key="OnFailedDownloads", default=None, nargs="*",
                  choices=["OpenReport", "CopyToClipboard"], metavar="ACTION",
                  help="What to do with the report (kkafio_download_contents_report.txt) when a download "
                       "failed; give any of: OpenReport=open it, CopyToClipboard=copy the failed links, one per line. "
                       "Pass the flag with no actions to do neither. Default: the setting in the config "
                       "(both)"),
        ),
    ),

    TaskSpec(
        name="DownloadMissingMods", command="download-missing-mods",
        help="Find mods referenced by chara cards but missing locally, then download them",
        target="kkafio.tasks.download_missing_mods:DownloadMissingMods",
        # InstalledModsDir / DownloadedModsDir / ContentTypes are combined from several flags in the hook.
        prepare=_download_missing_mods_prepare,
        options=(
            Value("--installed-mods-dir", default=None, metavar="DIR",
                  help="Mods directory whose installed mods count as present (default: game mods dir from config)"),
            Value("--downloaded-mods-dir", default=None, metavar="DIR",
                  help="Mods directory that missing mods are downloaded into; mods already in it "
                       "also count as present (default: game mods dir from config)"),
            Value("--mods-dir", default=None, metavar="DIR",
                  help="Legacy shorthand: use DIR as both --installed-mods-dir and --downloaded-mods-dir"),
            Value("--chara-dir", key="CharaDir", ignore_blank=True, default=None, metavar="DIR",
                  help="Override the chara directory to scan (default: game chara dirs from config)"),
            Value("--scene-dir", key="SceneDir", ignore_blank=True, default=None, metavar="DIR",
                  help="Override the Studio scene directory to scan (default: game scene dir from config, if Studio is installed)"),
            Value("--coord-dir", key="CoordDir", ignore_blank=True, default=None, metavar="DIR",
                  help="Override the coordinate directory to scan (default: game coordinate dir from config)"),
            GameFolders(("CharaDir", "SceneDir", "CoordDir", "InstalledModsDir", "DownloadedModsDir")),
            Value("--no-chara", action="store_true", default=False,
                  help="Skip scanning character cards for referenced mod GUIDs"),
            Value("--no-scene", action="store_true", default=False,
                  help="Skip scanning Studio scenes for referenced mod GUIDs"),
            Value("--no-coord", action="store_true", default=False,
                  help="Skip scanning coordinate cards for referenced mod GUIDs"),
            Toggle("use-cache", key="UseCache",
                   help="Use mods and chara cache to skip scanning (default: on)"),
            Value("--on-failed-downloads", key="OnFailedDownloads", default=None, nargs="*",
                  choices=["OpenReport", "CopyToClipboard", "OpenWebsites", "OrganizeLibrary"], metavar="ACTION",
                  help="What to do with the report when mods are still missing or a download failed; "
                       "give any of: OpenReport=open it, CopyToClipboard=copy the failed mod GUIDs, one per line, "
                       "OpenWebsites=open the --website-urls in the browser, "
                       "OrganizeLibrary=open Organize Library on the same folders and cache setting. "
                       "Pass the flag with no actions to do neither. Default: the setting in the config "
                       "(both)"),
            Value("--modpack-mode", key="SideloaderModpack", ignore_blank=True, default=None,
                  choices=["Skip", "OnlyUsed", "All"],
                  help="How to handle Sideloader Modpack mods: "
                       "Skip=ignore modpack entirely, "
                       "OnlyUsed=download missing mods used by chara (default), "
                       "All=download all missing modpack mods"),
            Value("--mod-sources", key="ModSources", default=None, nargs="*",
                  choices=["Drive", "Mega", "Telegram", "Gofile", "Catbox", "MediaFire", "Pixeldrain", "Dropbox"], metavar="SOURCE",
                  help="Where to look for mods not covered by BetterRepack, in the order to try "
                       "them; give any of: Drive=Google Drive, Mega=Mega, Gofile=Gofile, Catbox=Catbox, MediaFire=MediaFire, Pixeldrain=Pixeldrain, Dropbox=Dropbox, Telegram=the Telegram "
                       "message (needs a Telegram account; also enables --use-telegram-chat-links). "
                       "The links come from the kk-mod-scraper index. The first source that "
                       "downloads a mod wins. Pass the flag with no sources to only use "
                       "BetterRepack. Default: the setting in the config "
                       "(Drive Mega Telegram Gofile Catbox MediaFire Pixeldrain Dropbox)"),
            Toggle("use-telegram-chat-links", key="UseTelegramChatLinks",
                   help="Also search the chats in --telegram-chat-links for a mod right after its "
                        "Telegram link; only used when Telegram is one of the --mod-sources "
                        "(default: on)",
                   off_help="Do not search the Telegram Chat Links"),
            Value("--telegram-chat-links", key="TelegramChatLinks", default=None, metavar="LINKS",
                  help="Newline-separated Telegram chat/channel/group links to search "
                       "(one per line; add a topic ID like .../299 to search only that "
                       "forum topic; a trailing '# comment' is ignored). Only used when "
                       "--mod-sources includes Telegram and --use-telegram-chat-links is on. "
                       "Default: the example chats shipped in the config."),
            Value("--website-urls", key="WebsiteUrls", default=None, metavar="URLS",
                  help="Newline-separated websites to open in the browser when mods are still missing "
                       "(one per line; blank lines and '# comment' lines are ignored). Only used when "
                       "--on-failed-downloads includes OpenWebsites. Default: the setting in the config "
                       "(web.telegram.org and kknow.cc)."),
        ),
    ),

    TaskSpec(
        name="ExportMods", command="export-mods",
        help="Find zipmods by GUID and copy them into an output folder",
        target="kkafio.tasks.export_mods:ExportMods",
        options=(
            Value("--output", "-o", key="OutputPath", metavar="DIR", default=None,
                  help="Output directory to copy exported zipmods into (default: ExportMods.OutputPath from config)"),
            Custom(_export_mods_guids, _export_mods_guids_override),
            Toggle("rename-to-guid", key="RenameToGuid",
                   help="Rename each exported zipmod to [guid].zipmod (default: on)",
                   off_help="Keep each exported zipmod's original filename"),
            Toggle("use-cache", key="UseCache",
                   help="Use the mods cache to skip re-scanning unchanged zipmods (default: on)"),
            Value("--mods-dir", key="ModsDir", default=None, metavar="DIR",
                  help="Override the mods directory to search (default: game mods dir from config)"),
            GameFolders(("ModsDir",)),
        ),
    ),

    TaskSpec(
        name="DeleteUnusedMods", command="delete-unused-mods",
        help="Send zipmods not used by any chara, scene or coordinate card to the recycle bin",
        target="kkafio.tasks.delete_unused_mods:DeleteUnusedMods",
        options=(
            Custom(_delete_unused_mods_exceptions, _delete_unused_mods_exceptions_override),
            Toggle("use-cache", key="UseCache",
                   help="Use the mods/card caches to skip re-scanning unchanged files (default: on)",
                   off_help="Disable cache and do a full scan"),
            Value("--mods-dir", key="ModsDir", default=None, metavar="DIR",
                  help="Override the mods directory (default: game mods dir from config)"),
            Value("--chara-dir", key="CharaDir", default=None, metavar="DIR",
                  help="Custom chara directory, always scanned recursively (default: game's chara folders)"),
            Value("--scene-dir", key="SceneDir", default=None, metavar="DIR",
                  help="Custom scene directory (default: game's Studio scene folder)"),
            Value("--coord-dir", key="CoordDir", default=None, metavar="DIR",
                  help="Custom coordinate directory (default: game's coordinate folder)"),
            GameFolders(("ModsDir", "CharaDir", "SceneDir", "CoordDir")),
        ),
    ),

    TaskSpec(
        name="CompressCardTextures", command="compress-card-textures",
        help="Recompress the textures inside chara/coordinate cards with KoiCardTexTool",
        target="kkafio.tasks.compress_card_textures:CompressCardTextures",
        options=(
            Value("--input", "-i", key="InputPaths", action="append", ignore_blank=True,
                  metavar="PATH", default=None,
                  help="Folder to scan or a single PNG file to compress; repeat for several "
                       "(default: CompressCardTextures.InputPaths from config)"),
            Value("--tool-path", key="KoiCardTexToolPath", metavar="DIR", default=None,
                  help="Folder containing (or where to install) KoiCardTexTool.exe "
                       "(default: the first input folder)"),
            Value("--mode", key="Mode", choices=["auto", "png", "jpg", "maintex"], default=None,
                  help="How textures are recompressed: auto=JPEG for fully opaque textures, lossless PNG for the "
                       "rest (default), png=lossless PNG only, jpg=JPEG for everything (smallest, but lossy and "
                       "drops transparency), maintex=auto for MainTex only, other textures untouched "
                       "(default: CompressCardTextures.Mode from config)"),
            Value("--max-size", key="MaxSize", type=int, metavar="PX", default=None,
                  help="Longest edge, in pixels, that textures are scaled down to; 0 = don't scale "
                       "(default: CompressCardTextures.MaxSize from config, 1024)"),
            Toggle("delete-original", key="DeleteOriginalCards",
                   help="Send the original card to the Recycle Bin once a compressed "
                        "[zip] version exists alongside it (default: off)",
                   off_help="Keep both the original and the compressed [zip] version"),
        ),
    ),

    TaskSpec(
        name="DeleteCards", command="delete-cards",
        help="Send character cards, coordinate cards, or Studio scenes and their associated mods/coords to the recycle bin",
        target="kkafio.tasks.delete_cards:DeleteCards",
        prepare=lambda args, ov: _coalesce_context_menu("delete-cards", args, ov),
        after_run=_pause_if_context_menu,
        options=(
            Value("content", key="ContentPaths", ignore_blank=True, nargs="*", metavar="CONTENT",
                  help="Character/coordinate/scene PNG files, or folders to scan for them "
                       "(default: DeleteCards.ContentPaths from config)"),
            Toggle("check-shared-mods", key="CheckSharedMods",
                   help="Before deleting a zipmod, verify no other installed character/scene/coordinate "
                        "still uses it (default: on)",
                   off_help="Skip the shared-mod check — faster, but may delete mods other characters still need"),
            Toggle("auto-resolve", key="AutoResolve",
                   help="Auto-resolve mods and coord dirs (overrides config)",
                   off_help="Use explicit --mods-dir / --coord-dir instead"),
            Toggle("use-cache", key="UseCache",
                   help="Cache mod/coord directory scans (overrides config)",
                   off_help="Disable cache and do a full scan (overrides config)"),
            Toggle("include-coordinates", key="IncludeCoordinates",
                   help="When deleting a character card, also delete its matching coordinate "
                        "cards and their mods (default: on)",
                   off_help="Only delete the character card itself, leave its coordinates alone"),
            Value("--mods-dir", key="ModsDir", default=None, metavar="DIR",
                  help="Mods directory (only used when --no-auto-resolve)"),
            Value("--chara-dir", key="CharaDir", default=None, metavar="DIR",
                  help="Custom chara directory for the shared-mod check (default: game's chara folders)"),
            Value("--scene-dir", key="SceneDir", default=None, metavar="DIR",
                  help="Custom scene directory for the shared-mod check (default: game's Studio scene folder)"),
            Value("--coord-dir", key="CoordDir", default=None, metavar="DIR",
                  help="Coordinate directory (used for coordinate matching when --no-auto-resolve, "
                       "and for the shared-mod check; default: game's coordinate folder)"),
            GameFolders(("CharaDir", "SceneDir", "CoordDir")),
            Value("--context-menu", action="store_true", default=False, help=_CONTEXT_MENU_HELP + "."),
        ),
    ),

    TaskSpec(
        name="ReviewSimilarChara", command="review-similar-chara",
        help="Find characters that look like duplicates, pick which to remove in a dialog, "
             "then send them to the recycle bin with Delete Cards",
        description=(
            "Scans the game's chara folders (or --chara-dir) recursively for character cards that "
            "were probably saved more than once, and groups them by --mode: 'cover' = similar cover "
            "image (perceptual hash), 'name' = same first and last name, 'filename' = same file name "
            "once trailing numbers like _1, -05 or (2) are removed (only files in the same folder "
            "are grouped). The groups are shown in a dialog where you choose what to remove; the "
            "cards you pick are then deleted by Delete Cards, using the options below. Nothing is "
            "deleted unless you click 'Trash selected'."
        ),
        target="kkafio.tasks.review_similar_chara:ReviewSimilarChara",
        options=(
            Value("--mode", key="Mode", transform=_SIMILARITY_MODES.__getitem__,
                  choices=["cover", "name", "filename"], default=None,
                  help="How to group characters: similar cover image, same first & last name, or "
                       "similar filename (overrides config)"),
            Toggle("check-shared-mods", key="CheckSharedMods",
                   help="Before deleting a zipmod, verify no other installed character/scene/coordinate "
                        "still uses it (default: on)",
                   off_help="Skip the shared-mod check — faster, but may delete mods other characters still need"),
            Toggle("auto-resolve", key="AutoResolve",
                   help="Auto-resolve mods and coord dirs (overrides config)",
                   off_help="Use explicit --mods-dir / --coord-dir instead"),
            Toggle("use-cache", key="UseCache",
                   help="Cache cover hashes, character names and mod/coord directory scans (overrides config)",
                   off_help="Disable cache and do a full scan (overrides config)"),
            Toggle("include-coordinates", key="IncludeCoordinates",
                   help="When deleting a character card, also delete its matching coordinate "
                        "cards and their mods (default: on)",
                   off_help="Only delete the character card itself, leave its coordinates alone"),
            Value("--mods-dir", key="ModsDir", default=None, metavar="DIR",
                  help="Mods directory (only used when --no-auto-resolve)"),
            Value("--chara-dir", key="CharaDir", default=None, metavar="DIR",
                  help="Custom chara directory to scan (default: game's chara folders). "
                       "The shared-mod check also covers the game's chara folders"),
            Value("--scene-dir", key="SceneDir", default=None, metavar="DIR",
                  help="Custom scene directory for the shared-mod check (default: game's Studio scene folder)"),
            Value("--coord-dir", key="CoordDir", default=None, metavar="DIR",
                  help="Coordinate directory (used for coordinate matching when --no-auto-resolve, "
                       "and for the shared-mod check; default: game's coordinate folder)"),
            GameFolders(("CharaDir", "SceneDir", "CoordDir")),
        ),
    ),

    TaskSpec(
        name="ArchiveCards", command="archive-cards",
        help="Bundle character cards, coordinate cards, or Studio scenes with their zipmods and matching coordinates",
        target="kkafio.tasks.archive_cards:ArchiveCards",
        prepare=lambda args, ov: _coalesce_context_menu("archive-cards", args, ov, default_output_dir=True),
        after_run=_pause_if_context_menu,
        options=(
            Value("content", key="ContentPaths", ignore_blank=True, nargs="*", metavar="CONTENT",
                  help="Character/coordinate/scene PNG files, or folders to scan for them "
                       "(default: ArchiveCards.ContentPaths from config)"),
            Value("--format", key="Format", choices=["7z", "zip", "copy"], default=None,
                  help="Archive format, or 'copy' to copy the files flat into "
                       "a destination folder instead of archiving them "
                       "(default: ArchiveCards.Format from config)"),
            Toggle("auto-resolve", key="AutoResolve",
                   help="Auto-resolve mods and coord dirs (overrides config)",
                   off_help="Disable auto-resolution (overrides config)"),
            Toggle("use-cache", key="UseCache",
                   help="Cache mod/coord directory scans (overrides config)",
                   off_help="Disable cache and do a full scan (overrides config)"),
            Toggle("include-modpack", key="IncludeModpack",
                   help="Include zipmods from Sideloader Modpack folders (overrides config)",
                   off_help="Exclude Sideloader Modpack zipmods (overrides config)"),
            Toggle("combined", key="CombinedArchive",
                   help="Put all cards in one archive (overrides config)",
                   off_help="One archive per card (overrides config)"),
            Toggle("include-coordinates", key="IncludeCoordinates",
                   help="When archiving a character card, also bundle its matching coordinate "
                        "cards and their mods (default: on)",
                   off_help="Only bundle the character card itself, leave its coordinates out"),
            Value("--mods-dir", key="ModsDir", default=None, metavar="DIR",
                  help="Mods directory override (only used when --no-auto-resolve)"),
            Value("--coord-dir", key="CoordDir", default=None, metavar="DIR",
                  help="Coordinate directory override"),
            Value("--output-dir", key="OutputPath", default=None, metavar="DIR",
                  help="Output directory (default: same folder as chara card/scene)"),
            Value("--context-menu", action="store_true", default=False,
                  help=_CONTEXT_MENU_HELP + ", and defaults --output-dir to the common parent "
                                            "folder of the selection."),
        ),
    ),

    TaskSpec(
        name="GroupCoordinates", command="group-coordinates",
        help="Move coordinate cards into per-character subfolders named after the matching chara card",
        target="kkafio.tasks.group_coordinates:GroupCoordinates",
        options=(
            Toggle("use-cache", key="UseCache",
                   help="Reuse cached chara/coordinate outfit digests for unchanged files (default: on)",
                   off_help="Disable cache and re-read every card"),
            Value("--include-subfolders", key="IncludeSubfolders", action="store_true", default=None,
                  help="Also process coordinate cards inside subfolders of the coordinate directory "
                       "(chara cards are always scanned recursively)"),
            Toggle("group-by-hair", key="GroupByHair",
                   help="After matching outfits, group the coordinates still left in the coordinate folder by "
                        "hair, using every coordinate including those in subfolders: a coordinate with the "
                        "same hair as the coordinates of one folder moves there; ungrouped coordinates sharing "
                        "hair with each other go into a new UNKNOWN_<n> folder (default: on)",
                   off_help="Leave the coordinates the matching passes did not place where they are"),
            Toggle("ignore-accessories", key="IgnoreAccessories",
                   help="Leave accessories out of the outfit comparison: a coordinate with the same clothes "
                        "as one of a character's outfits matches whatever accessories it has (default: on)",
                   off_help="Require the accessories to be identical too"),
            Value("--clothes-tolerance", key="ClothesTolerance", type=int, metavar="N", default=None,
                  help="Also match a coordinate that has up to N clothes parts (top, bottom, gloves, ...) "
                       "different in item or colours from one of a character's outfits "
                       "(default: 1). Combines with --ignore-accessories"),
            Value("--chara-dir", key="CharaDir", ignore_blank=True, metavar="DIR", default=None,
                  help="Custom chara directory (default: the game's female and male chara folders)"),
            Value("--coord-dir", "--input", "-i", key="CoordDir", ignore_blank=True, metavar="DIR",
                  default=None,
                  help="Custom coordinate directory (default: the game's coordinate folder; "
                       "--input is an alias)"),
            GameFolders(("CharaDir", "CoordDir")),
        ),
    ),

    TaskSpec(
        name="OrganizeLibrary", command="organize-library",
        help="Open one library window to sort scenes, characters and coordinates into folders by hand, "
             "as tabs (Scene, Character, Outfit)",
        description=(
            "Opens a single library dialog with three tabs on the left of the search input: Scene, "
            "Character and Outfit. Each tab is the by-hand counterpart of the matching Group task — "
            "scenes are sorted into author folders, characters into series folders and coordinates "
            "(outfits) into character folders — and a confirmed card is moved at once. The folders "
            "default to the game's (the Scene tab is left out when the game has no Studio and no "
            "--scene-dir is given). The same caches as the Group tasks are used and kept up to date. "
            "Right-click a card (or press F11) to mark it to archive (To Archive in the sidebar, above "
            "To Delete); when the window closes the To Archive cards are archived with Archive Cards "
            "(--archive-* options). In the Scene tab, right-click a scene (or press F9) to mark it to "
            "extract (To Extract in the sidebar, under To Delete); when the window closes the characters "
            "of those scenes are saved as character cards with Extract Characters from Scenes "
            "(--extract-female / --extract-male)."
        ),
        target="kkafio.tasks.organize_library:OrganizeLibrary",
        # InstalledModsDir / DownloadedModsDir are combined from several flags in the hook.
        prepare=_organize_library_prepare,
        options=(
            Toggle("check-shared-mods", key="CheckSharedMods",
                   help="When the library closes, cards in To Delete are deleted with Delete Cards; "
                        "before it deletes a zipmod from the downloaded mods directory it verifies no other "
                        "installed character/scene/coordinate still uses it (default: on)",
                   off_help="Skip the shared-mod check — faster, but may delete mods other characters still need"),
            Toggle("include-coordinates", key="IncludeCoordinates",
                   help="When deleting a To Delete character card, also delete its matching coordinate "
                        "cards and their mods (default: on)",
                   off_help="Only delete the character card itself, leave its coordinates alone"),
            Value("--archive-output-dir", key="ArchiveOutputPath", ignore_blank=True, metavar="DIR",
                  default=None,
                  help="Where the To Archive cards are archived when the library closes "
                       "(default: OrganizeLibrary.ArchiveOutputPath from config)"),
            Value("--archive-format", key="ArchiveFormat", choices=["7z", "zip", "copy"], default=None,
                  help="Archive format for the To Archive cards, or 'copy' to copy the files flat into the "
                       "output directory instead of archiving them (default: OrganizeLibrary.ArchiveFormat "
                       "from config)"),
            Toggle("archive-combined", key="ArchiveCombined",
                   help="Put all To Archive cards in one archive (default: on)",
                   off_help="One archive per To Archive card"),
            Toggle("archive-include-modpack", key="ArchiveIncludeModpack",
                   help="Include zipmods from Sideloader Modpack folders in the archives",
                   off_help="Exclude Sideloader Modpack zipmods from the archives (default)"),
            Toggle("archive-include-coordinates", key="ArchiveIncludeCoordinates",
                   help="When archiving a character card, also bundle its matching coordinate cards "
                        "and their mods (default: on)",
                   off_help="Only archive the character card itself, leave its coordinates out"),
            Toggle("extract-female", key="ExtractFemale",
                   help="When the library closes, extract the female characters of the To Extract scenes "
                        "(default: on)",
                   off_help="Do not extract female characters from the To Extract scenes"),
            Toggle("extract-male", key="ExtractMale",
                   help="When the library closes, extract the male characters of the To Extract scenes",
                   off_help="Do not extract male characters from the To Extract scenes (default)"),
            Toggle("archive-open-folder", key="ArchiveOpenFolder",
                   help="After archiving, open the archive output directory in the file manager (default: on)",
                   off_help="Don't open the archive output directory afterwards"),
            Value("--chara-dir", key="CharaDir", ignore_blank=True, metavar="DIR", default=None,
                  help="Custom chara directory (default: the game's female and male chara folders; "
                       "pointing it at the game's chara folder also uses female/ and male/)"),
            Value("--scene-dir", key="SceneDir", ignore_blank=True, metavar="DIR", default=None,
                  help="Custom scene directory (default: the game's Studio scene folder)"),
            Value("--coord-dir", key="CoordDir", ignore_blank=True, metavar="DIR", default=None,
                  help="Custom coordinate directory (default: the game's coordinate folder)"),
            Value("--installed-mods-dir", default=None, metavar="DIR",
                  help="Mods directory used by the mod dependencies sidebar to tell which of a card's "
                       "mods are installed (default: the game's mods folder)"),
            Value("--downloaded-mods-dir", default=None, metavar="DIR",
                  help="Second mods directory (e.g. where Download Missing Mods puts its downloads); "
                       "mods installed in it also count as installed in the sidebar "
                       "(default: the game's mods folder)"),
            Value("--mods-dir", default=None, metavar="DIR",
                  help="Legacy shorthand: use DIR as both --installed-mods-dir and --downloaded-mods-dir"),
            GameFolders(("CharaDir", "SceneDir", "CoordDir", "InstalledModsDir", "DownloadedModsDir")),
            Toggle("use-cache", key="UseCache",
                   help="Reuse the cached scene hashes, character keys and coordinate digests for "
                        "unchanged cards (default: on)",
                   off_help="Disable cache and read every card"),
        ),
    ),

    TaskSpec(
        name="UngroupCards", command="ungroup-cards",
        help="Move cards (chara, scenes, coordinates) from subfolders back to the top-level folder",
        target="kkafio.tasks.ungroup_cards:UngroupCards",
        options=(
            Value("--input", "-i", key="InputPath", coerce=Path, metavar="DIR", default=None,
                  help="Folder to ungroup (default: UngroupCards.InputPath from config)"),
            *_content_type_toggles("chara", "scenes", "coords"),
            Toggle("delete-empty", key="DeleteEmptyFolders",
                   help="Remove empty subfolders after moving (overrides config)",
                   off_help="Keep empty subfolders (overrides config)"),
        ),
    ),

    TaskSpec(
        name="RenameChara", command="rename-chara",
        help="Translate character card names to English using an LLM "
             "(shows a native Copy/Paste dialog when it runs)",
        target="kkafio.tasks.rename_chara:RenameChara",
        options=(
            Value("--chara-dir", "--input", "-i", key="CharaDir", ignore_blank=True, metavar="DIR",
                  default=None,
                  help="Custom chara directory (default: the game's female and male chara folders; "
                       "--input is an alias)"),
            GameFolders(("CharaDir",)),
            Toggle("skip-already-renamed", key="SkipAlreadyRenamed"),
            Toggle("update-metadata", key="UpdateMetadata",
                   help="Write translated names into card metadata (default: on)"),
            Toggle("rename-files", key="RenameFiles",
                   help="Also rename the PNG file to match the translated name"),
            Toggle("use-cache", key="UseCache",
                   help="Reuse each card's cached identification key so unchanged cards aren't re-parsed "
                        "(default: on)",
                   off_help="Disable cache and read every card"),
            Value("--prompt-language", key="PromptLanguage", metavar="LANG", default=None,
                  choices=_prompt_language_choices(), help=_PROMPT_LANGUAGE_HELP),
            Value("--hints-language", key="HintsLanguage", metavar="LANG", default=None,
                  choices=_hint_language_choices(),
                  help="Language of the hints from the gacha-game / anime, games, vtubers character indexes "
                       "(they add up to 5 candidate characters, 'hints', to every card sent to the LLM and "
                       "normalise series names): 'no' = don't use the indexes, 'detect' = use the prompt "
                       "language, or read it from the prompt text when that is 'custom' (default), or one of the languages in assets/i18n"),
            Toggle("resolve-locally", key="ResolveLocally",
                   help="Hint the LLM with only the matching character when the indexes name exactly one "
                        "for a card, or one of several with the card's birth month and day (needs "
                        "--hints-language other than 'no'; default: on)",
                   off_help="Hint the LLM with every match"),
            Toggle("open-llm-website", key="OpenLlmWebsite",
                   help="Open the LLM website in your browser before the dialog appears (default: on)",
                   off_help="Don't open the LLM website"),
            Value("--llm-website-url", key="LlmWebsiteUrl", ignore_blank=True, metavar="URL",
                  default=None,
                  help="LLM website to open (default: https://claude.ai/)"),
        ),
    ),

    TaskSpec(
        name="GroupScenes", command="group-scenes",
        help="Move Studio scenes into per-author folders using the pepper-scene-index",
        target="kkafio.tasks.group_scenes:GroupScenes",
        options=(
            Value("--scene-dir", "--input", "-i", key="SceneDir", ignore_blank=True, metavar="DIR",
                  default=None,
                  help="Custom scene directory (default: the game's Studio scene folder; "
                       "--input is an alias)"),
            GameFolders(("SceneDir",)),
            Toggle("use-cache", key="UseCache",
                   help="Reuse the shared PNG hash cache to skip re-hashing unchanged scenes (default: on)",
                   off_help="Disable cache and hash every scene"),
            Value("--include-subfolders", key="IncludeSubfolders", action="store_true", default=None,
                  help="Also regroup scenes that are already in subfolders (overrides config)"),
            Toggle("subgroup-by-year", key="SubgroupByYear",
                   help="Move scenes into <author>/<year>/ (or <author>/Unsorted Years/ when the year "
                        "is unknown) instead of just <author>/ (default: on)",
                   off_help="Move scenes straight into the author folder"),
        ),
    ),
    TaskSpec(
        name="GroupChara", command="group-chara",
        help="Move character cards into series subfolders using an LLM "
             "(shows a native Copy/Paste dialog when it runs)",
        target="kkafio.tasks.group_chara:GroupChara",
        options=(
            Value("--chara-dir", "--input", "-i", key="CharaDir", ignore_blank=True, metavar="DIR",
                  default=None,
                  help="Custom chara directory (default: the game's female and male chara folders; "
                       "pointing it at the game's chara folder also uses female/ and male/; "
                       "--input is an alias)"),
            GameFolders(("CharaDir",)),
            Value("--include-subfolders", key="IncludeSubfolders", action="store_true", default=None,
                  help="Include character cards from subfolders when scanning (overrides config)"),
            Toggle("use-cache", key="UseCache",
                   help="Reuse each card's cached identification key so unchanged cards aren't re-parsed "
                        "(default: on)",
                   off_help="Disable cache and read every card"),
            Value("--prompt-language", key="PromptLanguage", metavar="LANG", default=None,
                  choices=_prompt_language_choices(), help=_PROMPT_LANGUAGE_HELP),
            Value("--hints-language", key="HintsLanguage", metavar="LANG", default=None,
                  choices=_hint_language_choices(),
                  help="Language of the hints from the gacha-game / anime, games, vtubers character indexes "
                       "(they add up to 5 candidate characters, 'hints', to every card sent to the LLM and "
                       "normalise series names): 'no' = don't use the indexes, 'detect' = use the prompt "
                       "language, or read it from the prompt text when that is 'custom' (default), or one of the languages in assets/i18n"),
            Toggle("resolve-locally", key="ResolveLocally",
                   help="Assign the series without the LLM when the hints name exactly one character, or "
                        "one of several with the card's birth month and day (needs --hints-language other "
                        "than 'no'; default: on)",
                   off_help="Send every card to the LLM"),
            Toggle("open-llm-website", key="OpenLlmWebsite",
                   help="Open the LLM website in your browser before the dialog appears (default: on)",
                   off_help="Don't open the LLM website"),
            Value("--llm-website-url", key="LlmWebsiteUrl", ignore_blank=True, metavar="URL",
                  default=None,
                  help="LLM website to open (default: https://claude.ai/)"),
        ),
    ),

    TaskSpec(
        name="FilterDuplicateContents", command="filter-duplicate-contents",
        help="Find and handle duplicate PNG cards and zipmod files",
        description=(
            "Scans each content directory (the game's chara, scene, coordinate, mods and overlays "
            "folders, or any folder) recursively for duplicate PNG cards and zipmod files. "
            "Every directory is scanned on its own: a card that exists in two of them is not "
            "treated as a duplicate. "
            "Duplicates are identified by content (not filename). "
            "By default they are moved to a _duplicates_/ subfolder and renamed. "
            "With --action delete they are sent to the recycle bin instead."
        ),
        target="kkafio.tasks.filter_duplicate_contents:FilterDuplicateContents",
        prepare=_filter_duplicates_prepare,
        options=(
            # Shorthand used by the context menu: scan DIR.
            Value("--input", "-i", metavar="DIR", default=None,
                  help="Scan this one folder (shorthand for a single --content-dir)"),
            # --content-dir and --game-dir share one list, in the order given.
            Value("--content-dir", dest="content_dirs", key="ContentDirs", ignore_blank=True,
                  action="append", default=None, metavar="DIR",
                  help="Folder to scan; repeat for several. Each folder is scanned on its own, so a "
                       "card in two of them is not a duplicate. A '$game:<name>' value (e.g. "
                       "'$game:charaFemale') names a game folder. (default: ContentDirs from config)"),
            Value("--game-dir", dest="content_dirs", key="ContentDirs", ignore_blank=True,
                  action="append", default=None, metavar="NAME", type=game_dir_from_cli,
                  help="Scan one of the game's own folders, whatever the game path is: "
                       + ", ".join(GAME_DIRS) + ". Repeat for several; can be mixed with --content-dir"),
            GameFolders((), lists={"ContentDirs": ALL_GAME_DIR_TOKENS}),
            Value("--keep", key="Keep", metavar="STRATEGY", default=None,
                  choices=['None', 'Newest', 'Oldest', 'Last alphabetically', 'First alphabetically'],
                  help="Which copy to keep as the original (overrides config)"),
            Value("--action", key="DuplicateAction", transform=_DUPLICATE_ACTIONS.__getitem__,
                  choices=["move-rename", "move", "delete"], default=None,
                  help="What to do with duplicates (overrides config). 'move-rename' (default) "
                       "moves duplicates to _duplicates_/ and renames them after the kept copy "
                       "(or the first duplicate found, if --keep is 'None'), "
                       "with a number suffix. 'move' moves them to _duplicates_/ keeping their "
                       "original filenames. 'delete' sends them straight to the recycle bin."),
            Toggle("use-cache", key="UseCache",
                   help="Cache file hashes to speed up repeat scans (overrides config)",
                   off_help="Disable cache and re-hash every file (overrides config)"),
        ),
    ),

    TaskSpec(
        name="ExtractCharaFromScenes", command="extract-chara-from-scenes",
        help="Save the characters in Studio scenes as character cards",
        target="kkafio.tasks.extract_chara_from_scenes:ExtractCharaFromScenes",
        prepare=lambda args, ov: _coalesce_context_menu(
            "extract-chara-from-scenes", args, ov, key="ScenePaths"),
        after_run=_pause_if_context_menu,
        options=(
            Value("scenes", key="ScenePaths", ignore_blank=True, nargs="*", metavar="SCENE",
                  help="Studio scene PNG paths (default: ExtractCharaFromScenes.ScenePaths from config)"),
            Toggle("female", key="Female",
                   help="Extract female characters (default: on)",
                   off_help="Do not extract female characters"),
            Toggle("male", key="Male",
                   help="Extract male characters",
                   off_help="Do not extract male characters (default)"),
            Value("--chara-dir", key="CharaDir", ignore_blank=True, default=None, metavar="DIR",
                  help="Folder to save the cards into (default: the game's female/male chara folders)"),
            GameFolders(("CharaDir",)),
            Value("--context-menu", action="store_true", default=False, help=_CONTEXT_MENU_HELP + "."),
        ),
    ),
    TaskSpec(
        name="CreateBackup", command="create-backup",
        help="Create a 7-Zip backup of game folders",
        target="kkafio.tasks.create_backup:CreateBackup",
        options=(
            Value("--output", "-o", key="OutputPath", coerce=Path, metavar="DIR", default=None),
            Value("--filename", "-f", key="Filename", metavar="NAME", default=None),
            Custom(_create_backup_folders, _create_backup_folders_override),
        ),
    ),
)

TASKS_BY_NAME: dict[str, TaskSpec] = {spec.name: spec for spec in TASK_SPECS}
