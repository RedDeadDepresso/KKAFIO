"""
game_dirs.py — the game's own folders, as constant strings.

A list option such as DeleteDuplicateContent.ContentDirs holds, per row, either a
real folder path or a *game folder token* like ``$game:charaFemale``. A token is
resolved against the current game path only when a task runs, so a saved
setting keeps working after the user moves or switches the game installation.

The token's name is the key the game's folder has in ``Config.game_path``
(``charaFemale``, ``charaMale``, ``coordinate``, ``scene``, ``mods``, ``Overlays``).
The GUI (MXU) offers the same six tokens in its "game folders" menu — keep the two
in sync.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

GAME_DIR_PREFIX = "$game:"

# One row standing for every library folder the user set up in MXU.
ALL_LIBRARY_FOLDERS_TOKEN = "$library:all"

# CLI name -> game_path key. The CLI names are what ``--game-dir`` accepts.
GAME_DIRS: dict[str, str] = {
    "chara-female": "charaFemale",
    "chara-male":   "charaMale",
    "coordinate":   "coordinate",
    "scene":        "scene",
    "mods":         "mods",
    "overlays":     "Overlays",
}

# Human-readable names for logs.
GAME_DIR_LABELS: dict[str, str] = {
    "charaFemale": "Chara (female)",
    "charaMale":   "Chara (male)",
    "coordinate":  "Coordinate",
    "scene":       "Scene",
    "mods":        "Mods",
    "Overlays":    "Overlays",
}


def game_dir_token(key: str) -> str:
    return f"{GAME_DIR_PREFIX}{key}"


# Every game folder, in the order the GUI lists them.
ALL_GAME_DIR_TOKENS: list[str] = [game_dir_token(k) for k in GAME_DIRS.values()]


# The folders holding cards (chara female / male, Studio scenes, coordinates): what card-scanning
# tasks such as DownloadMissingMods use by default.
CARD_GAME_DIR_TOKENS: list[str] = [game_dir_token(k) for k in ("charaFemale", "charaMale", "scene", "coordinate")]


def game_dir_key(entry: str) -> str | None:
    """The game_path key a token names, or None if `entry` is a plain path."""
    entry = entry.strip()
    if entry.startswith(GAME_DIR_PREFIX):
        return entry[len(GAME_DIR_PREFIX):]
    return None


def game_dir_from_cli(name: str) -> str:
    """``--game-dir`` value (``chara-female``) -> token. Raises ValueError if unknown."""
    key = GAME_DIRS.get(name.strip().lower())
    if key is None:
        raise ValueError(f"unknown game folder '{name}' (choose from: {', '.join(GAME_DIRS)})")
    return game_dir_token(key)


def resolve_content_dir(entry: str, game_path: Mapping[str, object]) -> tuple[Path | None, str]:
    """Resolve one list row to ``(folder, label)``.

    `folder` is None for a token whose game folder isn't available (e.g. the
    Studio scene folder when Studio isn't installed), or for an unknown token.
    `label` names the row for log messages.
    """
    key = game_dir_key(entry)
    if key is None:
        return Path(entry.strip()), entry.strip()
    label = GAME_DIR_LABELS.get(key, key)
    folder = game_path.get(key)
    return (Path(str(folder)) if folder else None), label


def expand_library_folders(rows: list[str], folders: list[str]) -> list[str]:
    """Replace ``$library:all`` by the library folders that exist, without repeating a row."""
    out: dict[str, str] = {}
    for row in rows:
        if row.strip() == ALL_LIBRARY_FOLDERS_TOKEN:
            expanded = [f for f in folders if Path(f).is_dir()]
        else:
            expanded = [row]
        for entry in expanded:
            out.setdefault(os.path.normcase(entry.strip()), entry)
    return list(out.values())
