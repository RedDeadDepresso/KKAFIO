"""The To Download Mods list (kkafio/dialogs/library/model.py): cards queued for Download Missing Mods
wait in their own sidebar view, out of every other one, in one list at a time."""

from pathlib import Path

import conftest  # noqa: F401  (sandbox env must be set before kkafio is imported)
from kkafio.dialogs.library import (
    VIEW_ALL, VIEW_TO_ARCHIVE, VIEW_TO_DELETE, VIEW_TO_DOWNLOAD, CharaItem, LibraryModel, sidebar_entries,
)
from kkafio.dialogs.library.shortcuts import ACTION_DOWNLOAD, ACTIONS, DEFAULTS, ShortcutSettings


def _item(name):
    return CharaItem(Path(f"{name}.png"), Path("."), name, None, 1, 1.0)


def _shown(model, mode):
    model.set_view(mode)
    return sorted(i.name for i in model.visible())


def test_a_download_card_only_shows_in_its_own_view():
    a, b = _item("a"), _item("b")
    model = LibraryModel([a, b])
    model.mark_to_download([a])
    assert a.held and _shown(model, VIEW_ALL) == ["b"] and _shown(model, VIEW_TO_DOWNLOAD) == ["a"]
    assert model.to_download_count() == 1 and model.counts() == (1, 1)


def test_one_list_at_a_time_and_restore():
    a = _item("a")
    model = LibraryModel([a])
    model.mark_to_download([a])
    model.mark_to_delete([a])
    assert a.to_delete and not a.to_download
    model.mark_to_download([a])
    assert a.to_download and not a.to_delete
    model.mark_to_archive([a])
    assert a.to_archive and not a.to_download
    model.mark_to_download([a])
    model.restore([a])
    assert not a.held and _shown(model, VIEW_TO_ARCHIVE) == [] and _shown(model, VIEW_TO_DELETE) == []


def test_sidebar_and_shortcut():
    names = [e[0] for e in sidebar_entries([])]
    assert names.index(VIEW_TO_DOWNLOAD) == names.index(VIEW_TO_DELETE) - 1
    assert ACTION_DOWNLOAD in ACTIONS and DEFAULTS[ACTION_DOWNLOAD] == "F8"
    assert len(set(DEFAULTS.values())) == len(DEFAULTS)
    assert ShortcutSettings().action_for("F8") == ACTION_DOWNLOAD
