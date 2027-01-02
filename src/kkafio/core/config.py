"""
Config adapter: reads the MXU JSON config and exposes a flat dict that
looks like the old KKAFIO config so all existing task modules continue
to work unchanged.

MXU JSON structure:
  {
    "instances": [
      {
        "id": "...",
        "name": "My Config",
        "globalOptionValues": {"GamePath": {"type": "folder", "path": "..."}},
        "tasks": [
          {
            "taskName": "InstallContent",
            "enabled": true,
            "optionValues": {
              "InputPaths":     {"type": "path_list", "paths": ["D:/cards"]},
              "ExtractArchive": {"type": "switch",   "value": true},
              ...
            }
          },
          ...
        ]
      }
    ]
  }

NOTE: _TASK_KEY, _TASK_DEFAULTS, _build_task_config() and
_DEFAULT_TASK_PATHS below are generated from interface.json by
tools/generate_config.py — re-run that script instead of hand-editing them
after changing a task or option. Everything else in this file is
hand-written and untouched by the generator.
"""

import sys
import json
from pathlib import Path
from typing import Any
from kkafio.core.errors import ConfigError
from kkafio.core.i18n import set_language
from kkafio.core.theme import configure_from_mxu as configure_theme
from kkafio.core.logger import logger
from enum import Enum


class GameType(Enum):
    KOIKATSU = "Koikatsu"
    KOIKATSU_PARTY = "KoikatsuParty"
    KOIKATSU_SUNSHINE = "KoikatsuSunshine"


# ---------------------------------------------------------------------------
# Option-value extractors
# ---------------------------------------------------------------------------

def _extract_opt(opt_values: dict, key: str):
    """Return the raw Python value for an optionValue key, or None."""
    v = opt_values.get(key)
    if v is None:
        return None
    t = v.get("type")
    if t == "folder":
        return v.get("path", "")
    if t in ("file_list", "folder_list", "path_list"):
        return v.get("paths", [])
    if t == "textarea":
        return v.get("text", "")
    if t == "switch":
        return v.get("value", False)
    if t == "checkbox":
        return v.get("caseNames", [])
    if t == "ordered_checkbox":
        # Checked case names, sorted by the saved `order`; names missing
        # from `order` keep their saved relative position at the end.
        order = v.get("order", [])
        checked = v.get("checked", [])
        rank = {name: i for i, name in enumerate(order)}
        return sorted(checked, key=lambda n: rank.get(n, len(order)))
    if t == "select":
        return v.get("caseName", "")
    if t == "input":
        vals = v.get("values", {})
        return next(iter(vals.values()), "") if vals else ""
    return None


# ---------------------------------------------------------------------------
# Special-task param extractor
# ---------------------------------------------------------------------------

def _extract_special_task_params(opt_values: dict) -> dict:
    """Flatten a special task's optionValues into a custom_action_param dict."""
    # (kind, param_name, default-if-the-switch-value-is-missing). The default
    # here MUST match the fallback special_tasks.py itself uses when the
    # whole param key is missing from `param` (e.g. an older saved pipeline
    # that predates this option existing) — otherwise "GUI sent the option
    # but with no explicit value" and "GUI never sent the option at all"
    # silently resolve to opposite behaviors for what is, from the user's
    # perspective, the exact same "I never touched this setting" state.
    # kill_self in particular defaults to True in special_tasks.py, since a
    # Kill Self task's entire purpose is to stop the running pipeline —
    # if it's in the pipeline at all, that's almost certainly the intent.
    KEY_MAP: dict[str, Any] = {
        "__MXU_SLEEP_OPTION__":         ("input",  None, None),
        "__MXU_WAITUNTIL_OPTION__":     ("input",  None, None),
        "__MXU_NOTIFY_OPTION__":        ("input",  None, None),
        "__MXU_WEBHOOK_OPTION__":       ("input",  None, None),
        "__MXU_LAUNCH_OPTION__":        ("input",  None, None),
        "__MXU_LAUNCH_WAIT_OPTION__":   ("switch", "wait_for_exit",   False),
        "__MXU_LAUNCH_SKIP_OPTION__":   ("switch", "skip_if_running", False),
        "__MXU_LAUNCH_CMD_OPTION__":    ("switch", "use_cmd",         False),
        "__MXU_KILLPROC_SELF_OPTION__": ("switch", "kill_self",       True),
        "__MXU_KILLPROC_NAME_OPTION__": ("input",  None, None),
        "__MXU_POWER_OPTION__":         ("select", "power_action",    ""),
    }

    params: dict = {}
    for opt_key, v in opt_values.items():
        if not isinstance(v, dict):
            continue
        mapping = KEY_MAP.get(opt_key)
        if mapping is None:
            # Generic fallback for unknown option keys
            t = v.get("type")
            if t == "input":
                params.update(v.get("values", {}))
            continue
        kind, param_name, default = mapping
        if kind == "input":
            params.update(v.get("values", {}))
        elif kind == "switch":
            params[param_name] = v.get("value", default)
        elif kind == "select":
            params[param_name] = v.get("caseName", default)

    return params


# ---------------------------------------------------------------------------
# Task-name -> config key mapping
# ---------------------------------------------------------------------------

_TASK_KEY = {
    "CreateBackup": "CreateBackup",
    "DownloadContent": "DownloadContent",
    "ExportFavoriteAuthors": "ExportFavoriteAuthors",
    "FilterConvertKKS": "FilterConvertKKS",
    "DeleteDuplicateContent": "DeleteDuplicateContent",
    "DownloadMissingMods": "DownloadMissingMods",
    "CompressCardTextures": "CompressCardTextures",
    "InstallContent": "InstallContent",
    "UninstallContent": "UninstallContent",
    "GroupScenes": "GroupScenes",
    "GroupChara": "GroupChara",
    "GroupCoordinates": "GroupCoordinates",
    "OrganizeLibrary": "OrganizeLibrary",
    "UngroupCards": "UngroupCards",
    "RenameChara": "RenameChara",
    "ArchiveCards": "ArchiveCards",
    "DeleteCards": "DeleteCards",
    "ReviewSimilarCards": "ReviewSimilarCards",
    "ExportMods": "ExportMods",
    "ExtractCharaFromScenes": "ExtractCharaFromScenes",
    "DeleteUnusedMods": "DeleteUnusedMods",
}

_TASK_DEFAULTS = {
    "CreateBackup": {"Enable": False, "OutputPath": "C:/KKAFIO/Backups", "Filename": "koikatsu_backup", "mods": False, "UserData": False, "BepInEx": False},
    "DownloadContent": {"Enable": False, "OutputDir": "C:/KKAFIO/Downloads", "Links": "", "SkipDownloaded": True, "OnFailedDownloads": ["OpenReport", "CopyToClipboard"]},
    "ExportFavoriteAuthors": {"Enable": False, "OutputPath": "C:/KKAFIO/Favorite Authors", "Sources": ["Pixiv", "Pawchive"], "IncludePrivateFollows": True},
    "FilterConvertKKS": {"Enable": False, "InputPaths": ["C:/KKAFIO/Downloads"], "Convert": "Auto", "KKAction": "Auto", "KKSAction": "Auto", "ExtractArchive": True, "Password": "Request"},
    "DeleteDuplicateContent": {"Enable": False, "ContentDirs": ["$game:charaFemale", "$game:charaMale", "$game:scene", "$game:coordinate", "$game:mods", "$game:Overlays", "$library:all"], "Keep": "Oldest", "UseCache": True},
    "DownloadMissingMods": {"Enable": False, "InputPaths": ["$game:charaFemale", "$game:charaMale", "$game:scene", "$game:coordinate", "$library:all"], "SideloaderModpack": "OnlyUsed", "ModSources": ["Drive", "Mega", "Telegram", "Gofile", "Catbox", "MediaFire", "Pixeldrain"], "UseTelegramChatLinks": True, "TelegramChatLinks": "# private - need to join it\n# invite link: https://t.me/+td__jctzxic0NGVi\nhttps://t.me/c/2549022984\n\n# public - no need to join them\nhttps://t.me/KK_archive_modlibrary\nhttps://t.me/KKDOC\nhttps://t.me/koikatu_card_download\nhttps://t.me/kknowcc", "OnFailedDownloads": ["OpenReport", "CopyToClipboard"], "WebsiteUrls": "https://web.telegram.org/k/#-2549022984\nhttps://kknow.cc/threads/illusion-koikatu-mod-search-thread.1854/post-31659", "UseCache": True, "InstalledModsDir": "", "DownloadedModsDir": ""},
    "CompressCardTextures": {"Enable": False, "InputPaths": ["C:/KKAFIO/Downloads"], "KoiCardTexToolPath": "C:/KoiCardTexTool", "Mode": "auto", "MaxSize": 1024, "DeleteOriginalCards": True},
    "InstallContent": {"Enable": False, "InputPaths": ["C:/KKAFIO/Downloads"], "Scenes": True, "Chara": True, "Coords": True, "Mods": True, "Overlays": True, "FileConflicts": "Rename", "ExtractArchive": True, "Password": "Request"},
    "UninstallContent": {"Enable": False, "InputPaths": ["C:/KKAFIO/Downloads"], "Scenes": True, "Chara": True, "Coords": True, "Mods": True, "Overlays": True, "CheckSharedMods": True, "UseCache": True},
    "GroupScenes": {"Enable": False, "IncludeSubfolders": False, "SubgroupByYear": True, "UseCache": True, "SceneDirs": ["$game:scene", "$library:all"]},
    "GroupChara": {"Enable": False, "IncludeSubfolders": False, "ResolveLocally": True, "UseLlm": True, "UseIndexHints": True, "OutputLanguage": "en_us", "LlmBatchSize": 100, "OpenLlmWebsite": True, "LlmWebsiteUrl": "https://claude.ai/", "UseCustomPrompt": False, "Prompt": "You will receive a JSON object whose keys identify Koikatsu character card files.\nEach key has the format:  lastname | firstname | nickname | personality | hair_color\n\nYour task: for every key, write the English name of the anime/game series the character is from.\n\nA value is either an empty string \"\" or an object {\"series\": \"\", \"hints\": [...]}. \"hints\" lists up to 5 candidate characters from a character database, written \"Last, First (Series)\", most popular first. They are only name matches and can be wrong: use the one that fits the personality and hair colour, and ignore the list if none does.\n\nRules:\n- Use the official title of the series.\n- If a character appears in multiple series, use the one they are most associated with.\n- A hint may end in a hair colour such as \"[brown hair]\": the character's usual colour. Compare it with the card's hair_color; cards are often recoloured, so a difference alone does not rule a hint out.\n- Some characters may be VTubers (virtual YouTubers). Use \"VTubers\" as the series for them.\n- If you use a hint whose series is not in English, translate it into English.\n- Use the personality and hair colour as additional hints to identify the character.\n- If you do not recognise a character and can search the web, look it up online first.\n- If you are still not sure or the character is an original creation, leave the value as an empty string \"\".\n- If \"hints\" is empty, the name was not found in the database; that does not make the character original, so use your own knowledge.\n- A hint written \"? (Series)\" is not a character match: it only says the card's name carries a tag of that series (for example KKUTS = Umamusume). Use that series unless the character is clearly from another one.\n- Names may carry creator, pack or costume tags (Ltsuki_, fin, KKUTS, V2.5, DLC, swimsuit ...): ignore them. Chinese-only names are often fan spellings of characters from games such as Genshin Impact, Honkai, Arknights, Azur Lane, Blue Archive or Fate/Grand Order.\n- Return ONLY a JSON object that maps every key to the series name as a plain string (do not repeat \"hints\") — no explanation, no markdown code fences, no extra text before or after.\n\nJSON to fill in:\n", "UseCache": True, "CharaDirs": ["$game:charaFemale", "$game:charaMale", "$library:all"]},
    "GroupCoordinates": {"Enable": False, "IncludeSubfolders": False, "UseCache": True, "CharaDir": "", "CoordDir": ""},
    "OrganizeLibrary": {"Enable": False, "ArchiveOutputPath": "C:/KKAFIO/Archived Cards", "ArchiveFormat": "7z", "ArchiveCombined": True, "ArchiveIncludeModpack": False, "ArchiveIncludeCoordinates": True, "ArchiveOpenFolder": True, "CheckSharedMods": True, "IncludeCoordinates": True, "ExtractFemale": True, "ExtractMale": False, "UseCache": True, "SceneDir": "", "CharaDir": "", "CoordDir": "", "InstalledModsDir": "", "DownloadedModsDir": ""},
    "UngroupCards": {"Enable": False, "InputPath": "", "Chara": True, "Scenes": True, "Coords": True, "DeleteEmptyFolders": True},
    "RenameChara": {"Enable": False, "SkipAlreadyRenamed": True, "RenameFiles": True, "UpdateMetadata": False, "ResolveLocally": True, "UseLlm": True, "UseIndexHints": True, "OutputLanguage": "en_us", "LlmBatchSize": 100, "OpenLlmWebsite": True, "LlmWebsiteUrl": "https://claude.ai/", "UseCustomPrompt": False, "Prompt": "You will receive a JSON object whose keys identify Koikatsu character card files.\nEach key has the format:  lastname | firstname | nickname | personality | hair_color\n\nYour task: for every key fill in \"lastname\", \"firstname\", and \"nickname\" with the\ncharacter's English name.\n\nRules:\n- Use the name the character is commonly known by, not a literal reading of the card.\n- If you do not recognise the character or are not confident, search the web for\n  it if you can. If you still do not know, fall back to your best transliteration\n  of the name written on the card.\n- Always fill in all three fields; never leave them empty.\n- firstname = given name, lastname = family name, regardless of the order the\n  name is written in the source material.\n- \"nickname\" can be a common short form or the same as firstname.\n- Use the personality and hair colour as additional hints to identify the character.\n- An entry may have a \"hints\" list: up to 5 candidate characters from a character\n  database, written \"Last, First (Series)\", most popular first. They are only name\n  matches and can be wrong: use the one that fits the personality and hair colour (take\n  its name from it), and ignore the list if none does. Do not repeat \"hints\" in\n  your answer.\n- A hint may end in a hair colour such as \"[brown hair]\": the character's usual colour. Compare it with the card's hair_color; cards are often recoloured, so a difference alone does not rule a hint out.\n- Some characters may be VTubers (virtual YouTubers); their hints are written with the series\n  \"VTubers\". Use the name from the hint.\n- If you use a hint whose name is not in English, translate it into English.\n- If \"hints\" is empty, the name was not found in the database; use your own knowledge.\n- A hint written \"? (Series)\" only names the series the card belongs to, not a character: do not take a name from it.\n- Names may carry creator, pack or costume tags (Ltsuki_, fin, KKUTS, V2.5, DLC, swimsuit ...): ignore them.\n- Return ONLY the completed JSON object — no explanation, no markdown fences,\n  no extra text before or after.\n\nJSON to fill in:\n", "UseCache": True, "CharaDirs": ["$game:charaFemale", "$game:charaMale", "$library:all"]},
    "ArchiveCards": {"Enable": False, "OutputPath": "C:/KKAFIO/Archived Cards", "InputPaths": ["C:/KKAFIO/Downloads"], "CombinedArchive": True, "Format": "7z", "IncludeModpack": False, "IncludeCoordinates": True, "AutoResolve": True, "UseCache": True, "CoordDir": "", "ModsDir": ""},
    "DeleteCards": {"Enable": False, "InputPaths": ["C:/KKAFIO/Downloads"], "CheckSharedMods": True, "IncludeCoordinates": True, "AutoResolve": True, "UseCache": True, "SceneDir": "", "CharaDir": "", "CoordDir": "", "ModsDir": ""},
    "ReviewSimilarCards": {"Enable": False, "CharaMode": "Similar character", "CheckSharedMods": True, "IncludeCoordinates": True, "AutoResolve": True, "UseCache": True, "SceneDir": "", "CharaDir": "", "CoordDir": "", "ModsDir": ""},
    "ExportMods": {"Enable": False, "OutputPath": "C:/KKAFIO/Exported Mods", "Guids": "", "RenameToGuid": True, "UseCache": True, "ModsDir": ""},
    "ExtractCharaFromScenes": {"Enable": False, "ScenePaths": [], "Female": True, "Male": False, "CharaDir": ""},
    "DeleteUnusedMods": {"Enable": False, "ExceptionList": "BetterPenetration\\\nClo\\\ncom.joan6694.dynamic_bone_collider", "UseCache": True, "SceneDir": "", "CharaDir": "", "CoordDir": "", "ModsDir": ""},
}


def _build_task_config(task_name: str, enabled: bool, opt_values: dict) -> dict:
    cfg = dict(_TASK_DEFAULTS.get(task_name, {}))
    cfg["Enable"] = enabled

    def _set(config_key, option_key, cast=None):
        v = _extract_opt(opt_values, option_key)
        if v is not None:
            if cast is not None:
                try:
                    v = cast(str(v).strip() or 0)
                except (TypeError, ValueError):
                    pass  # keep the raw value; the task reports it as an input error
            cfg[config_key] = v

    if task_name == "CreateBackup":
        _set("OutputPath", "BackupOutputPath")
        _set("Filename", "BackupFilename")
        selected = _extract_opt(opt_values, "BackupFolders")
        if selected is not None:
            cfg["mods"] = "Mods" in selected
            cfg["UserData"] = "UserData" in selected
            cfg["BepInEx"] = "BepInEx" in selected

    elif task_name == "DownloadContent":
        _set("OutputDir", "DownloadOutputDir")
        _set("Links", "DownloadLinks")
        _set("SkipDownloaded", "SkipDownloaded")
        _set("OnFailedDownloads", "OnFailedDownloads")

    elif task_name == "ExportFavoriteAuthors":
        _set("OutputPath", "FavoritesOutputPath")
        _set("Sources", "FavoriteSources")
        _set("IncludePrivateFollows", "IncludePrivateFollows")

    elif task_name == "FilterConvertKKS":
        _set("InputPaths", "InputPaths")
        _set("Convert", "Convert")
        _set("KKAction", "KKAction")
        _set("KKSAction", "KKSAction")
        _set("ExtractArchive", "ExtractArchive")
        _set("Password", "ArchivePassword")

    elif task_name == "DeleteDuplicateContent":
        _set("ContentDirs", "ContentDirs")
        _set("Keep", "KeepStrategy")
        _set("UseCache", "UseCache")

    elif task_name == "DownloadMissingMods":
        _set("InputPaths", "MissingModsInputPaths")
        _set("SideloaderModpack", "SideloaderModpack")
        _set("ModSources", "ModSources")
        _set("UseTelegramChatLinks", "UseTelegramChatLinks")
        _set("TelegramChatLinks", "TelegramChatLinks")
        _set("OnFailedDownloads", "OnFailedModDownloads")
        _set("WebsiteUrls", "WebsiteUrls")
        _set("UseCache", "UseCache")
        _set("InstalledModsDir", "InstalledModsDir")
        _set("DownloadedModsDir", "DownloadedModsDir")

    elif task_name == "CompressCardTextures":
        _set("InputPaths", "CompressInputPaths")
        _set("KoiCardTexToolPath", "KoiCardTexToolPath")
        _set("Mode", "CompressMode")
        _set("MaxSize", "CompressMaxSize", int)
        _set("DeleteOriginalCards", "DeleteOriginalCards")

    elif task_name == "InstallContent":
        _set("InputPaths", "InstallInputPaths")
        selected = _extract_opt(opt_values, "InstallContentTypes")
        if selected is not None:
            cfg["Scenes"] = "Scenes" in selected
            cfg["Chara"] = "Chara" in selected
            cfg["Coords"] = "Coords" in selected
            cfg["Mods"] = "Mods" in selected
            cfg["Overlays"] = "Overlays" in selected
        _set("FileConflicts", "FileConflicts")
        _set("ExtractArchive", "ExtractArchive")
        _set("Password", "ArchivePassword")

    elif task_name == "UninstallContent":
        _set("InputPaths", "UninstallInputPaths")
        selected = _extract_opt(opt_values, "InstallContentTypes")
        if selected is not None:
            cfg["Scenes"] = "Scenes" in selected
            cfg["Chara"] = "Chara" in selected
            cfg["Coords"] = "Coords" in selected
            cfg["Mods"] = "Mods" in selected
            cfg["Overlays"] = "Overlays" in selected
        _set("CheckSharedMods", "CheckSharedMods")
        _set("UseCache", "UseCache")

    elif task_name == "GroupScenes":
        _set("IncludeSubfolders", "GroupScenesIncludeSubfolders")
        _set("SubgroupByYear", "GroupScenesSubgroupByYear")
        _set("UseCache", "UseCache")
        _set("SceneDirs", "SceneDirs")

    elif task_name == "GroupChara":
        _set("IncludeSubfolders", "GroupCharaIncludeSubfolders")
        selected = _extract_opt(opt_values, "GroupCharaResolveMethods")
        if selected is not None:
            cfg["ResolveLocally"] = "ResolveLocally" in selected
            cfg["UseLlm"] = "Llm" in selected
            cfg["UseIndexHints"] = "IndexHints" in selected
        _set("OutputLanguage", "OutputLanguage")
        _set("LlmBatchSize", "LlmBatchSize", int)
        _set("OpenLlmWebsite", "OpenLlmWebsite")
        _set("LlmWebsiteUrl", "LlmWebsiteUrl")
        _set("UseCustomPrompt", "UseCustomPrompt")
        _set("Prompt", "GroupCharaPrompt")
        _set("UseCache", "UseCache")
        _set("CharaDirs", "CharaDirs")

    elif task_name == "GroupCoordinates":
        _set("IncludeSubfolders", "GroupCoordinatesIncludeSubfolders")
        _set("UseCache", "UseCache")
        _set("CharaDir", "CharaDir")
        _set("CoordDir", "CoordDir")

    elif task_name == "OrganizeLibrary":
        _set("ArchiveOutputPath", "OrganizeLibraryArchiveOutputPath")
        _set("ArchiveFormat", "OrganizeLibraryArchiveFormat")
        selected = _extract_opt(opt_values, "OrganizeLibraryArchiveOptions")
        if selected is not None:
            cfg["ArchiveCombined"] = "ArchiveCombined" in selected
            cfg["ArchiveIncludeModpack"] = "ArchiveIncludeModpack" in selected
            cfg["ArchiveIncludeCoordinates"] = "ArchiveIncludeCoordinates" in selected
            cfg["ArchiveOpenFolder"] = "ArchiveOpenFolder" in selected
        selected = _extract_opt(opt_values, "OrganizeLibraryDeleteOptions")
        if selected is not None:
            cfg["CheckSharedMods"] = "CheckSharedMods" in selected
            cfg["IncludeCoordinates"] = "IncludeCoordinates" in selected
        selected = _extract_opt(opt_values, "OrganizeLibraryExtractOptions")
        if selected is not None:
            cfg["ExtractFemale"] = "ExtractFemale" in selected
            cfg["ExtractMale"] = "ExtractMale" in selected
        _set("UseCache", "UseCache")
        _set("SceneDir", "SceneDir")
        _set("CharaDir", "CharaDir")
        _set("CoordDir", "CoordDir")
        _set("InstalledModsDir", "InstalledModsDir")
        _set("DownloadedModsDir", "DownloadedModsDir")

    elif task_name == "UngroupCards":
        _set("InputPath", "InputPath")
        selected = _extract_opt(opt_values, "UngroupCardTypes")
        if selected is not None:
            cfg["Chara"] = "Chara" in selected
            cfg["Scenes"] = "Scenes" in selected
            cfg["Coords"] = "Coords" in selected
        _set("DeleteEmptyFolders", "DeleteEmptyFolders")

    elif task_name == "RenameChara":
        _set("SkipAlreadyRenamed", "SkipAlreadyRenamed")
        _set("RenameFiles", "RenameFiles")
        _set("UpdateMetadata", "UpdateMetadata")
        selected = _extract_opt(opt_values, "RenameCharaResolveMethods")
        if selected is not None:
            cfg["ResolveLocally"] = "ResolveLocally" in selected
            cfg["UseLlm"] = "Llm" in selected
            cfg["UseIndexHints"] = "IndexHints" in selected
        _set("OutputLanguage", "OutputLanguage")
        _set("LlmBatchSize", "LlmBatchSize", int)
        _set("OpenLlmWebsite", "OpenLlmWebsite")
        _set("LlmWebsiteUrl", "LlmWebsiteUrl")
        _set("UseCustomPrompt", "UseCustomPrompt")
        _set("Prompt", "RenameCharaPrompt")
        _set("UseCache", "UseCache")
        _set("CharaDirs", "CharaDirs")

    elif task_name == "ArchiveCards":
        _set("OutputPath", "ArchiveOutputPath")
        _set("InputPaths", "CompressInputPaths")
        _set("CombinedArchive", "CombinedArchive")
        _set("Format", "ArchiveFormat")
        _set("IncludeModpack", "IncludeModpack")
        _set("IncludeCoordinates", "IncludeCoordinates")
        _set("AutoResolve", "AutoResolve")
        _set("UseCache", "UseCache")
        _set("CoordDir", "CoordDir")
        _set("ModsDir", "ModsDir")

    elif task_name == "DeleteCards":
        _set("InputPaths", "CompressInputPaths")
        _set("CheckSharedMods", "CheckSharedMods")
        _set("IncludeCoordinates", "IncludeCoordinates")
        _set("AutoResolve", "AutoResolve")
        _set("UseCache", "UseCache")
        _set("SceneDir", "SceneDir")
        _set("CharaDir", "CharaDir")
        _set("CoordDir", "CoordDir")
        _set("ModsDir", "ModsDir")

    elif task_name == "ReviewSimilarCards":
        _set("CharaMode", "CharaMode")
        selected = _extract_opt(opt_values, "ReviewSimilarCardsDeleteOptions")
        if selected is not None:
            cfg["CheckSharedMods"] = "CheckSharedMods" in selected
            cfg["IncludeCoordinates"] = "IncludeCoordinates" in selected
        _set("AutoResolve", "AutoResolve")
        _set("UseCache", "UseCache")
        _set("SceneDir", "SceneDir")
        _set("CharaDir", "CharaDir")
        _set("CoordDir", "CoordDir")
        _set("ModsDir", "ModsDir")

    elif task_name == "ExportMods":
        _set("OutputPath", "ExportOutputPath")
        _set("Guids", "Guids")
        _set("RenameToGuid", "RenameToGuid")
        _set("UseCache", "UseCache")
        _set("ModsDir", "ModsDir")

    elif task_name == "ExtractCharaFromScenes":
        _set("ScenePaths", "ScenePaths")
        selected = _extract_opt(opt_values, "ExtractSex")
        if selected is not None:
            cfg["Female"] = "Female" in selected
            cfg["Male"] = "Male" in selected
        _set("CharaDir", "CharaDir")

    elif task_name == "DeleteUnusedMods":
        _set("ExceptionList", "ExceptionList")
        _set("UseCache", "UseCache")
        _set("SceneDir", "SceneDir")
        _set("CharaDir", "CharaDir")
        _set("CoordDir", "CoordDir")
        _set("ModsDir", "ModsDir")

    return cfg


# ---------------------------------------------------------------------------
# Public Config class
# ---------------------------------------------------------------------------

class Config:
    def __init__(self, config_file: str, instance_index: int = 0):
        logger.info("SCRIPT", "Initializing config module")
        self.config_file    = config_file
        self.instance_index = instance_index
        self.ok             = False
        self.initialized    = False
        self.config_data    = None
        self.task_order: list[dict] = []
        self.read()

    def read(self):
        try:
            with open(self.config_file, "r", encoding="utf-8") as f:
                mxu = json.load(f)
        except FileNotFoundError:
            raise ConfigError(f"Config file '{self.config_file}' not found.", tag="SCRIPT") from None
        except json.JSONDecodeError:
            raise ConfigError(f"Invalid JSON format in '{self.config_file}'.", tag="SCRIPT") from None

        # The GUI's language also drives the native dialogs (see core/i18n.py);
        # "system" there means "follow the OS".
        set_language(mxu.get("settings", {}).get("language", "system").lower())
        # Likewise its theme (system/dark/light) and accent colour.
        configure_theme(mxu)

        instances = mxu.get("instances", [])
        if not instances:
            raise ConfigError("Config has no instances.", tag="SCRIPT")

        if self.instance_index >= len(instances):
            raise ConfigError(
                f"Instance index {self.instance_index} out of range "
                f"(config has {len(instances)} instance(s)).", tag="SCRIPT")

        inst = instances[self.instance_index]
        logger.info("SCRIPT", f"Using instance [{self.instance_index}] '{inst.get('name', '?')}'")
        # Library folders, which "$library:all" rows stand for. An instance that borrows
        # its GamePath (see _translate) borrows that instance's folders too.
        def has_game_path(i: dict) -> bool:
            return bool(i.get("globalOptionValues", {}).get("GamePath", {}).get("path"))

        source = inst if has_game_path(inst) else next(filter(has_game_path, instances), inst)
        self.library_folders: list[str] = (
            source.get("globalOptionValues", {}).get("LibraryFolders", {}).get("paths", []))

        self.config_data, self.task_order = self._translate(inst, mxu)
        self.validate()

        if self.ok and not self.initialized:
            logger.info("SCRIPT", "Starting KKAFIO!")
            self.initialized = True
        elif not self.ok and not self.initialized:
            raise ConfigError("Invalid config. Please check your config file.", tag="SCRIPT")

    @staticmethod
    def _translate(inst: dict, mxu: dict) -> tuple[dict, list[dict]]:
        tasks_list = inst.get("tasks", [])

        # GamePath and GameType: read from this instance's globalOptionValues,
        # then fall back to other instances, then task optionValues.
        game_path = ""
        game_type = GameType.KOIKATSU.value  # default

        global_opt_vals = inst.get("globalOptionValues", {})

        # GameType
        gt_val = global_opt_vals.get("GameType")
        if gt_val and isinstance(gt_val, dict) and gt_val.get("type") == "select":
            game_type = gt_val.get("caseName", GameType.KOIKATSU.value)

        # GamePath — this instance
        gp_val = global_opt_vals.get("GamePath")
        if gp_val and isinstance(gp_val, dict) and gp_val.get("type") == "folder":
            game_path = gp_val.get("path", "")

        # GamePath — other instances fallback. The GameType travels with
        # the path: a path borrowed from another instance belongs to that
        # instance's game, so adopt its GameType too (instead of keeping
        # this instance's own/default type, which may describe a
        # different game install).
        if not game_path:
            for other in mxu.get("instances", []):
                if other is inst:
                    continue
                other_globals = other.get("globalOptionValues", {})
                other_gp = other_globals.get("GamePath")
                if other_gp and isinstance(other_gp, dict) and other_gp.get("type") == "folder":
                    game_path = other_gp.get("path", "")
                    if game_path:
                        other_gt = other_globals.get("GameType")
                        if other_gt and isinstance(other_gt, dict) and other_gt.get("type") == "select":
                            game_type = other_gt.get("caseName", GameType.KOIKATSU.value)
                        else:
                            game_type = GameType.KOIKATSU.value
                        break

        # GamePath — legacy task optionValues fallback
        if not game_path:
            for t in tasks_list:
                v = _extract_opt(t.get("optionValues", {}), "GamePath")
                if v:
                    game_path = v
                    break

        data: dict = {"Core": {"GamePath": game_path, "GameType": game_type}}

        # Start with all-disabled defaults
        for key, defaults in _TASK_DEFAULTS.items():
            data[key] = dict(defaults)

        from kkafio.system.special_tasks import is_special_task
        task_order: list[dict] = []
        seen_kkafio: set = set()

        for t in tasks_list:
            task_name = t.get("taskName", "")
            enabled   = bool(t.get("enabled", False))
            opt_vals  = t.get("optionValues", {})

            if is_special_task(task_name):
                if enabled:
                    params = _extract_special_task_params(opt_vals)
                    task_order.append({"name": task_name, "params": params})

            elif task_name in _TASK_KEY:
                data[task_name] = _build_task_config(task_name, enabled, opt_vals)
                seen_kkafio.add(task_name)
                if enabled:
                    task_order.append({"name": task_name, "params": {}})

        # Ensure all KKAFIO task keys are present with defaults
        for key in _TASK_KEY:
            if key not in seen_kkafio:
                data[key] = dict(_TASK_DEFAULTS[key])

        return data, task_order

    def validate(self):
        logger.info("SCRIPT", "Validating config")
        self.ok = True
        self.validate_gamepath()
        self.validate_tasks()

    def validate_gamepath(self):
        game_path_str = self.config_data.get("Core", {}).get("GamePath", "")

        if not game_path_str:
            raise ConfigError("GamePath is not set.", tag="SCRIPT")

        base = Path(game_path_str)

        # Required paths — must exist for KKAFIO to function
        required_paths = {
            "base":        base,
            "UserData":    base / "UserData",
            "BepInEx":     base / "BepInEx",
            "mods":        base / "mods",
            "charaMale":   base / "UserData" / "chara" / "male",
            "charaFemale": base / "UserData" / "chara" / "female",
            "coordinate":  base / "UserData" / "coordinate",
            "Overlays":    base / "UserData" / "Overlays",
        }

        # Optional paths — present only when Studio is installed
        optional_paths = {
            "scene": base / "UserData" / "Studio" / "scene",
        }

        self.game_path = dict(required_paths)

        for path in required_paths.values():
            if not path.exists():
                if path == required_paths["Overlays"]:
                    required_paths["Overlays"].mkdir(parents=True, exist_ok=True)
                else:
                    raise ConfigError(f"Game path not valid: {path}", tag="SCRIPT")

        for key, path in optional_paths.items():
            if path.exists():
                self.game_path[key] = path
            else:
                logger.info("SCRIPT", f"Optional path not found (skipping): {path}")

    # Per-task (InputPath/OutputPath) defaults shipped in interface.json —
    # generated by tools/generate_config.py from each option's own
    # "default". If a task's folder is unset by the user (still exactly
    # this default) and doesn't exist yet, it's created automatically
    # instead of failing validation; a folder the user chose themselves is
    # still treated as an error if missing, since that's more likely a typo
    # worth surfacing than something we should silently paper over.
    _DEFAULT_TASK_PATHS = {
        ("CreateBackup", "OutputPath"): "C:/KKAFIO/Backups",
        ("ExportFavoriteAuthors", "OutputPath"): "C:/KKAFIO/Favorite Authors",
        ("ArchiveCards", "OutputPath"): "C:/KKAFIO/Archived Cards",
        ("ExportMods", "OutputPath"): "C:/KKAFIO/Exported Mods",
    }

    @staticmethod
    def _platform_default(default: str) -> Path:
        """Translate a shipped "C:/KKAFIO/..." default (interface.json's
        defaults are Windows paths, since that's where Koikatsu itself
        normally runs) into something sensible to actually create on a
        non-Windows platform.

        Blindly `Path("C:/KKAFIO/Downloads").mkdir()`-ing on Linux/macOS
        doesn't fail — `Path` there has no concept of a drive, so "C:" is
        just parsed as an ordinary folder name — but it silently creates a
        nonsensical "./C:/KKAFIO/Downloads" folder under whatever the
        current working directory happens to be, which is exactly the kind
        of confusing side effect auto-creating a default folder is
        supposed to avoid.
        """
        default_path = Path(default)
        if sys.platform == "win32":
            return default_path
        # Everything after "C:/KKAFIO" (e.g. "Downloads", "Archived
        # Cards"), rooted under this platform's home directory instead.
        tail = Path(*default_path.parts[2:])
        return Path.home() / "KKAFIO" / tail

    def validate_tasks(self):
        for task in _TASK_KEY:
            task_config = self.config_data.get(task, {})
            if not task_config.get("Enable", False):
                continue
            for key in ("InputPath", "OutputPath"):
                if key in task_config and task_config[key]:
                    path_obj = Path(task_config[key])
                    task_config[key] = path_obj
                    if not path_obj.exists():
                        default = self._DEFAULT_TASK_PATHS.get((task, key))
                        if default is not None and path_obj == Path(default):
                            create_path = self._platform_default(default)
                            task_config[key] = create_path
                            logger.info("SCRIPT",
                                f"{key} does not exist yet, creating default folder for {task}: {create_path}")
                            create_path.mkdir(parents=True, exist_ok=True)
                            continue
                        raise ConfigError(f"Path invalid for task {task}: {path_obj}", tag="SCRIPT")

        self.create_backup             = self.config_data["CreateBackup"]
        self.download_content          = self.config_data["DownloadContent"]
        self.export_favorite_authors   = self.config_data["ExportFavoriteAuthors"]
        self.filter_convert_kks        = self.config_data["FilterConvertKKS"]
        self.delete_duplicate_content  = self.config_data["DeleteDuplicateContent"]
        self.download_missing_mods     = self.config_data["DownloadMissingMods"]
        self.compress_card_textures    = self.config_data["CompressCardTextures"]
        self.install_content           = self.config_data["InstallContent"]
        self.uninstall_content         = self.config_data["UninstallContent"]
        self.group_scenes              = self.config_data["GroupScenes"]
        self.group_chara               = self.config_data["GroupChara"]
        self.group_coordinates         = self.config_data["GroupCoordinates"]
        self.organize_library          = self.config_data["OrganizeLibrary"]
        self.ungroup_cards             = self.config_data["UngroupCards"]
        self.rename_chara              = self.config_data["RenameChara"]
        self.archive_cards             = self.config_data["ArchiveCards"]
        self.delete_cards              = self.config_data["DeleteCards"]
        self.review_similar_cards      = self.config_data["ReviewSimilarCards"]
        self.export_mods               = self.config_data["ExportMods"]
        self.extract_chara_from_scenes = self.config_data["ExtractCharaFromScenes"]
        self.delete_unused_mods        = self.config_data["DeleteUnusedMods"]


# ---------------------------------------------------------------------------
# Utility: list all instances
# ---------------------------------------------------------------------------

def list_instances(config_file: str) -> list[tuple[int, str]]:
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            mxu = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    return [(i, inst.get("name", f"Instance {i}"))
            for i, inst in enumerate(mxu.get("instances", []))]


def find_context_menu_instance(config_file: str) -> int | None:
    """Index of the instance marked "use in Explorer context menu" in MXU
    (its `useInContextMenu` flag), or None if no instance is marked.

    MXU only ever lets one tab hold the flag; if a hand-edited config has
    several, the first one wins.
    """
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            mxu = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    for i, inst in enumerate(mxu.get("instances", [])):
        if isinstance(inst, dict) and inst.get("useInContextMenu") is True:
            return i
    return None
