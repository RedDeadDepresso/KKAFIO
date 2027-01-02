"""
generate_config.py — Regenerate src/kkafio/core/config.py's interface.json-driven
sections from interface.json.

src/kkafio/core/config.py adapts the GUI's raw MXU JSON config into the flat dict
every task module expects. Most of that file is generic scaffolding
(the Config class, path validation, etc.) that has nothing to do with
interface.json — but five pieces exist purely to mirror it, and have to be
hand-kept in sync every time a task/option is added, renamed, or removed:

  - `_TASK_KEY`          — every task name interface.json declares
  - `_TASK_DEFAULTS`     — the all-disabled default config for each task,
                           one entry per option the task declares
  - `_build_task_config` — per-task `elif` branch that pulls each option's
                           GUI value into KKAFIO's own config keys
  - `_DEFAULT_TASK_PATHS`— the (task, InputPath/OutputPath) -> default
                           folder table used to auto-create default folders
  - the `self.<snake_case_task_name> = self.config_data["TaskName"]`
    accessor properties at the end of `validate_tasks()`

This script derives all five straight from interface.json instead. Each
option's value is stored under a config key that, for most options, is simply
the option's own ID. The ones that differ (e.g. `GroupCharaPrompt` -> `Prompt`)
are listed in CONFIG_KEYS below; a checkbox case whose config key differs from
the case name is listed in CHECKBOX_CASE_KEYS. interface.json itself carries no
config-key information. The accessor property names are derived by converting
each task's PascalCase name to snake_case.

Option type `ordered_checkbox` ({"type": "ordered_checkbox", "order": [...],
"checked": [...]} in the saved MXU JSON) is always kept as a raw list under one
config key: the checked case names, sorted by the user's `order`. The key is the
option's CONFIG_KEYS entry if any, else the option's own ID. Its default
is `default_case` (a list of case names), in `cases` order.

Everything else in src/kkafio/core/config.py (docstring, imports, GameType enum,
_extract_opt, _extract_special_task_params, the Config class itself, and
list_instances()) is genuine hand-written logic with no interface.json
equivalent, so it's kept as a fixed template and never touched by this
script.

Usage:
  python tools/generate_config.py                # write src/kkafio/core/config.py
  python tools/generate_config.py --dry-run       # print the file, don't write it
  python tools/generate_config.py --check         # exit 1 if src/kkafio/core/config.py is stale
  python tools/generate_config.py --diff          # show a unified diff against the current file
"""

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _camel_to_snake(name: str) -> str:
    """PascalCase -> snake_case, keeping acronym runs intact
    (e.g. "FilterConvertKKS" -> "filter_convert_kks")."""
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    return s2.lower()


# Checkbox options whose selection should be kept as the raw list of
# selected case names (stored under the option's config key) instead of being
# expanded into one boolean config key per case. OnFailedDownloads keeps the
# raw list: ["OpenReport", "CopyToClipboard"]. (`ordered_checkbox` options need no entry
# here: they are always kept as a list.)
CHECKBOX_AS_LIST = {"OnFailedDownloads", "OnFailedModDownloads", "FavoriteSources"}

# option ID -> config key, ONLY for options whose config key differs from the
# option's own ID (the default). Several options can share one key when they
# belong to different tasks (e.g. every *Prompt option stores "Prompt").
CONFIG_KEYS: dict[str, str] = {
    "BackupOutputPath": "OutputPath",
    "BackupFilename": "Filename",
    "DownloadOutputDir": "OutputDir",
    "DownloadLinks": "Links",
    "CompressInputPaths": "InputPaths",
    "InstallInputPaths": "InputPaths",
    "UninstallInputPaths": "InputPaths",
    "MissingModsInputPaths": "InputPaths",
    "CompressMaxSize": "MaxSize",
    "CompressMode": "Mode",
    "ArchivePassword": "Password",
    "KeepStrategy": "Keep",
    "RenameCharaPrompt": "Prompt",
    "GroupCharaPrompt": "Prompt",
    "GroupCharaIncludeSubfolders": "IncludeSubfolders",
    "GroupScenesIncludeSubfolders": "IncludeSubfolders",
    "GroupScenesSubgroupByYear": "SubgroupByYear",
    "GroupCoordinatesIncludeSubfolders": "IncludeSubfolders",
    "ArchiveFormat": "Format",
    "ExportOutputPath": "OutputPath",
    "FavoritesOutputPath": "OutputPath",
    "FavoriteSources": "Sources",
    "ArchiveOutputPath": "OutputPath",
    "OnFailedModDownloads": "OnFailedDownloads",
    "OrganizeLibraryArchiveOutputPath": "ArchiveOutputPath",
    "OrganizeLibraryArchiveFormat": "ArchiveFormat",
}

# For checkbox options that are expanded into one boolean per case: the config
# key of each case, ONLY where it differs from the case name (the default).
CHECKBOX_CASE_KEYS: dict[str, dict[str, str]] = {
    "BackupFolders": {"Mods": "mods"},
    "GroupCharaResolveMethods": {"Llm": "UseLlm", "IndexHints": "UseIndexHints"},
    "RenameCharaResolveMethods": {"Llm": "UseLlm", "IndexHints": "UseIndexHints"},
}


# ---------------------------------------------------------------------------
# Option -> config-key / default resolution
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Small helper to render Python literals with double-quoted strings,
# matching this codebase's style (repr() defaults to single quotes).
# ---------------------------------------------------------------------------

def _pyrepr(value) -> str:
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, list):
        return "[" + ", ".join(_pyrepr(v) for v in value) + "]"
    return repr(value)


def _config_key(option_id: str) -> str:
    """The config key an option's value is stored under."""
    return CONFIG_KEYS.get(option_id, option_id)


def _checkbox_case_key(option_id: str, case_name: str) -> str:
    """The config key a checkbox case's boolean is stored under."""
    return CHECKBOX_CASE_KEYS.get(option_id, {}).get(case_name, case_name)


def validate_key_tables(options: dict) -> list[str]:
    """Warn about CONFIG_KEYS / CHECKBOX_CASE_KEYS entries that no longer match
    anything in interface.json (renamed or removed option or case)."""
    problems: list[str] = []
    for option_id in CONFIG_KEYS:
        if option_id not in options:
            problems.append(f"CONFIG_KEYS names unknown option '{option_id}'")
    for option_id, cases in CHECKBOX_CASE_KEYS.items():
        option = options.get(option_id)
        if option is None:
            problems.append(f"CHECKBOX_CASE_KEYS names unknown option '{option_id}'")
            continue
        known = {c["name"] for c in option.get("cases", [])}
        for case_name in cases:
            if case_name not in known:
                problems.append(
                    f"CHECKBOX_CASE_KEYS['{option_id}'] names unknown case '{case_name}'"
                )
    return problems


def _default_for(option: dict):
    """Best-effort default value for an option, in the shape _extract_opt()
    would return it (so it can be dropped straight into _TASK_DEFAULTS)."""
    t = option["type"]
    if t == "input":
        inputs = option.get("inputs", [])
        if not inputs:
            return ""
        first = inputs[0]
        default = first.get("default", "")
        if first.get("pipeline_type") == "int":
            try:
                return int(str(default).strip() or 0)
            except ValueError:
                return 0
        return default
    if t == "switch":
        return option.get("default_case") == "Yes"
    if t in ("select", "checkbox"):
        return option.get("default_case")
    if t == "ordered_checkbox":
        # Default order is the declared `cases` order; default_case only
        # says which of them start out checked.
        checked = set(option.get("default_case") or [])
        return [c["name"] for c in option.get("cases", []) if c["name"] in checked]
    # folder / textarea / file_list / folder_list / path_list
    return option.get("default", "")


class ResolvedOption:
    """What one option contributes to a single task's config."""

    __slots__ = ("kind", "targets", "set_lines", "default_entries")

    def __init__(self, kind, targets, set_lines, default_entries):
        self.kind = kind                      # "scalar" | "checkbox_bools"
        self.targets = targets                # config keys this touches
        self.set_lines = set_lines             # lines for _build_task_config
        self.default_entries = default_entries # [(config_key, default_value)]


def resolve_option(option_id: str, option: dict) -> ResolvedOption:
    t = option["type"]

    if t == "checkbox" and option_id not in CHECKBOX_AS_LIST:
        # Expand into one boolean config key per case.
        case_names = [c["name"] for c in option.get("cases", [])]
        case_targets = {name: _checkbox_case_key(option_id, name) for name in case_names}

        default_selected = set(option.get("default_case") or [])
        lines = [f'selected = _extract_opt(opt_values, "{option_id}")',
                  "if selected is not None:"]
        defaults = []
        for name in case_names:
            key = case_targets[name]
            lines.append(f'    cfg["{key}"] = {_pyrepr(name)} in selected')
            defaults.append((key, name in default_selected))
        return ResolvedOption("checkbox_bools", list(case_targets.values()), lines, defaults)

    if t == "ordered_checkbox":
        # Always a single list (checked names, in the user's order) — the
        # order is the whole point, so it's never expanded into booleans.
        config_key = _config_key(option_id)
        lines = [f'_set("{config_key}", "{option_id}")']
        return ResolvedOption("scalar", [config_key], lines,
                              [(config_key, _default_for(option))])

    # Every other type (including the "keep the raw list"
    # checkboxes) is a single scalar/list value under one config key.
    config_key = _config_key(option_id)
    default = _default_for(option)
    cast = ""
    if option["type"] == "input":
        inputs = option.get("inputs", [])
        if inputs and inputs[0].get("pipeline_type") == "int":
            cast = ", int"
    lines = [f'_set("{config_key}", "{option_id}"{cast})']
    return ResolvedOption("scalar", [config_key], lines, [(config_key, default)])


# ---------------------------------------------------------------------------
# Per-task generation
# ---------------------------------------------------------------------------

def build_task_key(tasks: list[dict]) -> str:
    lines = ["_TASK_KEY = {"]
    for t in tasks:
        name = t["name"]
        lines.append(f'    "{name}": "{name}",')
    lines.append("}")
    return "\n".join(lines)


def build_task_defaults(tasks: list[dict], options: dict, warnings: list[str]) -> tuple[str, dict[str, dict]]:
    """Returns (source text, {task_name: {config_key: default}}) — the
    latter is reused to derive _DEFAULT_TASK_PATHS."""
    lines = ["_TASK_DEFAULTS = {"]
    per_task_defaults: dict[str, dict] = {}

    for t in tasks:
        name = t["name"]
        defaults = {"Enable": False}
        for opt_id in t.get("option", []):
            option = options.get(opt_id)
            if option is None:
                warnings.append(
                    f"task '{name}' references undefined option '{opt_id}' — skipped"
                )
                continue
            resolved = resolve_option(opt_id, option)
            for key, value in resolved.default_entries:
                defaults[key] = value
        per_task_defaults[name] = defaults

        entries = ", ".join(f"{_pyrepr(k)}: {_pyrepr(v)}" for k, v in defaults.items())
        lines.append(f'    "{name}": {{{entries}}},')

    lines.append("}")
    return "\n".join(lines), per_task_defaults


def build_task_config_fn(tasks: list[dict], options: dict, warnings: list[str]) -> str:
    lines = [
        "def _build_task_config(task_name: str, enabled: bool, opt_values: dict) -> dict:",
        "    cfg = dict(_TASK_DEFAULTS.get(task_name, {}))",
        '    cfg["Enable"] = enabled',
        "",
        "    def _set(config_key, option_key, cast=None):",
        "        v = _extract_opt(opt_values, option_key)",
        "        if v is not None:",
        "            if cast is not None:",
        "                try:",
        "                    v = cast(str(v).strip() or 0)",
        "                except (TypeError, ValueError):",
        "                    pass  # keep the raw value; the task reports it as an input error",
        "            cfg[config_key] = v",
        "",
    ]

    for i, t in enumerate(tasks):
        name = t["name"]
        keyword = "if" if i == 0 else "elif"
        lines.append(f'    {keyword} task_name == "{name}":')
        body_lines: list[str] = []
        for opt_id in t.get("option", []):
            option = options.get(opt_id)
            if option is None:
                continue  # already warned about in build_task_defaults
            resolved = resolve_option(opt_id, option)
            body_lines.extend(resolved.set_lines)
        if not body_lines:
            body_lines = ["pass"]
        for bl in body_lines:
            lines.append(f"        {bl}")
        lines.append("")

    lines.append("    return cfg")
    return "\n".join(lines)


def build_default_task_paths(per_task_defaults: dict[str, dict]) -> str:
    lines = ["    _DEFAULT_TASK_PATHS = {"]
    for task_name, defaults in per_task_defaults.items():
        for key in ("InputPath", "OutputPath"):
            value = defaults.get(key)
            if isinstance(value, str) and value:
                lines.append(f'        ("{task_name}", "{key}"): {_pyrepr(value)},')
    lines.append("    }")
    return "\n".join(lines)


def build_accessor_properties(tasks: list[dict]) -> str:
    names = [(t["name"], _camel_to_snake(t["name"])) for t in tasks]
    width = max(len(n) for _, n in names)
    lines = []
    for task_name, attr in names:
        pad = " " * (width - len(attr))
        lines.append(f'        self.{attr}{pad} = self.config_data["{task_name}"]')
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Fixed template — everything that has no interface.json equivalent
# ---------------------------------------------------------------------------

HEADER = '''"""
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

'''

FOOTER = '''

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
{DEFAULT_TASK_PATHS}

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

{ACCESSOR_PROPERTIES}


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
'''


def generate(interface: dict) -> tuple[str, list[str]]:
    warnings: list[str] = validate_key_tables(interface.get("option", {}))
    tasks = interface.get("task", [])
    options = interface.get("option", {})

    task_key_src = build_task_key(tasks)
    task_defaults_src, per_task_defaults = build_task_defaults(tasks, options, warnings)
    build_fn_src = build_task_config_fn(tasks, options, warnings)
    default_paths_src = build_default_task_paths(per_task_defaults)
    accessor_props_src = build_accessor_properties(tasks)

    body = (
        HEADER
        + task_key_src + "\n\n"
        + task_defaults_src + "\n\n\n"
        + build_fn_src + "\n"
        + FOOTER.replace("{DEFAULT_TASK_PATHS}", default_paths_src)
                .replace("{ACCESSOR_PROPERTIES}", accessor_props_src)
    )
    return body, warnings


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--interface", default=None, metavar="PATH",
                     help="Path to interface.json (default: <repo root>/interface.json)")
    ap.add_argument("--output", default=None, metavar="PATH",
                     help="Path to write (default: <repo root>/src/kkafio/core/config.py)")
    ap.add_argument("--dry-run", action="store_true", help="Print the generated file, don't write it")
    ap.add_argument("--check", action="store_true", help="Exit 1 if the output file is stale; changes nothing")
    ap.add_argument("--diff", action="store_true", help="Print a unified diff against the current output file")
    args = ap.parse_args()

    interface_path = Path(args.interface).resolve() if args.interface else REPO_ROOT / "interface.json"
    output_path = Path(args.output).resolve() if args.output else REPO_ROOT / "src" / "kkafio" / "core" / "config.py"

    if not interface_path.exists():
        print(f"ERROR: interface.json not found: {interface_path}", file=sys.stderr)
        sys.exit(1)

    interface = json.loads(interface_path.read_text(encoding="utf-8"))
    generated, warnings = generate(interface)

    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)

    current = output_path.read_text(encoding="utf-8") if output_path.exists() else None
    stale = current != generated

    if args.diff:
        current_lines = (current or "").splitlines(keepends=True)
        generated_lines = generated.splitlines(keepends=True)
        sys.stdout.writelines(difflib.unified_diff(
            current_lines, generated_lines,
            fromfile=str(output_path), tofile="<generated>",
        ))
        if not stale:
            print("(no differences)")
        return

    if args.check:
        if stale:
            print(f"{output_path} is stale — run tools/generate_config.py to regenerate it.")
            sys.exit(1)
        print(f"{output_path} is up to date with {interface_path}.")
        return

    if args.dry_run:
        print(generated)
        return

    output_path.write_text(generated, encoding="utf-8")
    print(f"Wrote {output_path}" + (" (unchanged)" if not stale else ""))
    if warnings:
        print(f"{len(warnings)} warning(s) above need a manual look — "
              f"see above.")


if __name__ == "__main__":
    main()