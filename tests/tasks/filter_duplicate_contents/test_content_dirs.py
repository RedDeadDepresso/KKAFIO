"""Filter Duplicate Contents: the ContentDirs rows - game folder tokens and per-folder scanning."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from kkafio.core.errors import InputError
from kkafio.core.game_dirs import ALL_GAME_DIR_TOKENS, game_dir_key, resolve_content_dir
from kkafio.tasks.filter_duplicate_contents import FilterDuplicateContents


def _task(tmp_path, dirs, game=None):
    cfg = SimpleNamespace(
        game_path=game or {},
        filter_duplicate_contents={"ContentDirs": dirs, "Keep": "Oldest", "DuplicateAction": "Move",
                                   "UseCache": False},
    )
    return FilterDuplicateContents(cfg, None)


def _mod(folder: Path, name: str, data: bytes = b"same mod") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(data)
    return p


def test_tokens_resolve_against_the_current_game_path(tmp_path):
    a, b = tmp_path / "gameA" / "mods", tmp_path / "gameB" / "mods"
    assert game_dir_key("$game:mods") == "mods" and game_dir_key(str(a)) is None
    assert resolve_content_dir("$game:mods", {"mods": a})[0] == a
    # the same saved row follows a changed game path
    assert resolve_content_dir("$game:mods", {"mods": b})[0] == b
    assert resolve_content_dir("$game:scene", {"mods": a})[0] is None      # Studio not installed
    assert resolve_content_dir("D:/cards", {})[0] == Path("D:/cards")


def test_a_default_config_covers_every_game_folder():
    assert len(ALL_GAME_DIR_TOKENS) == 6 and len(set(ALL_GAME_DIR_TOKENS)) == 6


def test_a_file_shared_by_two_folders_is_not_a_duplicate(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    a, b = _mod(one, "a.zipmod"), _mod(two, "b.zipmod")
    _task(tmp_path, [str(one), str(two)]).run()
    assert a.exists() and b.exists()
    assert not (one / "_duplicates_").exists() and not (two / "_duplicates_").exists()


def test_duplicates_inside_one_folder_stay_in_that_folder(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    _mod(one, "a.zipmod"); _mod(one, "a2.zipmod"); _mod(two, "b.zipmod")
    _task(tmp_path, [str(one), str(two)]).run()
    assert len(list((one / "_duplicates_" / "mods").glob("*.zipmod"))) == 1
    assert (two / "b.zipmod").exists() and not (two / "_duplicates_").exists()


def test_game_folder_rows_and_missing_folders(tmp_path):
    mods = tmp_path / "game" / "mods"
    _mod(mods, "a.zipmod"); _mod(mods, "a2.zipmod")
    # the missing Studio folder is skipped, not an error
    _task(tmp_path, ["$game:scene", "$game:mods"], {"mods": mods}).run()
    assert (mods / "_duplicates_" / "mods").is_dir()
    with pytest.raises(InputError):
        _task(tmp_path, [str(tmp_path / "nope")]).run()
    with pytest.raises(InputError):
        _task(tmp_path, []).run()


def test_a_folder_listed_twice_is_scanned_once(tmp_path):
    one = tmp_path / "one"
    _mod(one, "a.zipmod"); _mod(one, "a2.zipmod")
    t = _task(tmp_path, [str(one), str(one / ".." / "one")])
    assert len(t._resolve_targets()) == 1
