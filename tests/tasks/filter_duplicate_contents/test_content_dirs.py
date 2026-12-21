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
        filter_duplicate_contents={"ContentDirs": dirs, "Keep": "Oldest",
                                   "UseCache": False},
    )
    return FilterDuplicateContents(cfg, None)


def _mod(folder: Path, name: str, data: bytes = b"same mod") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(data)
    return p


@pytest.fixture(autouse=True)
def binned(monkeypatch):
    """Stand in for the Recycle Bin: remember what was sent there."""
    sent = []

    def fake(path):
        sent.append(path)
        path.unlink()
        return True

    monkeypatch.setattr("kkafio.tasks.filter_duplicate_contents._send_to_bin", fake)
    return sent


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


def test_only_duplicates_inside_one_folder_are_binned(tmp_path, binned):
    one, two = tmp_path / "one", tmp_path / "two"
    _mod(one, "a.zipmod"); _mod(one, "a2.zipmod"); _mod(two, "b.zipmod")
    _task(tmp_path, [str(one), str(two)]).run()
    assert len(binned) == 1 and binned[0].parent == one
    assert (two / "b.zipmod").exists()


def test_game_folder_rows_and_missing_folders(tmp_path, binned):
    mods = tmp_path / "game" / "mods"
    _mod(mods, "a.zipmod"); _mod(mods, "a2.zipmod")
    # the missing Studio folder is skipped, not an error
    _task(tmp_path, ["$game:scene", "$game:mods"], {"mods": mods}).run()
    assert len(binned) == 1
    with pytest.raises(InputError):
        _task(tmp_path, [str(tmp_path / "nope")]).run()
    with pytest.raises(InputError):
        _task(tmp_path, []).run()


def test_a_folder_listed_twice_is_scanned_once(tmp_path):
    one = tmp_path / "one"
    _mod(one, "a.zipmod"); _mod(one, "a2.zipmod")
    t = _task(tmp_path, [str(one), str(one / ".." / "one")])
    assert len(t._resolve_targets()) == 1
