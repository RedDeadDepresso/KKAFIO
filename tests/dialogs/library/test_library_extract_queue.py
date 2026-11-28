"""The Scene tab's To Extract list (kkafio/dialogs/library/model.py): scenes queued for Extract Characters
from Scenes wait in their own sidebar view, out of every other one, in one list at a time."""

from pathlib import Path

import conftest  # noqa: F401  (sandbox env must be set before kkafio is imported)
from kkafio.dialogs.library import (
    VIEW_ALL, VIEW_TO_ARCHIVE, VIEW_TO_DELETE, VIEW_TO_EXTRACT, VIEW_SERIES, CharaItem, LibraryModel, sidebar_entries,
    sidebar_step,
)
from kkafio.dialogs.library.shortcuts import ACTION_EXTRACT, ACTIONS, DEFAULTS, ShortcutSettings


def _item(name, series=None):
    return CharaItem(Path(f"{name}.png"), Path("."), name, series, 1, 1.0)


def _shown(model, mode, series=""):
    model.set_view(mode, series)
    return sorted(i.name for i in model.visible())


def test_an_extract_card_only_shows_in_the_extract_queue():
    a, b, c = _item("a", "S"), _item("b", "S"), _item("c")
    model = LibraryModel([a, b, c])
    model.mark_to_extract([a, c])
    assert a.held and c.held and not b.held
    assert _shown(model, VIEW_ALL) == ["b"]
    assert _shown(model, VIEW_TO_EXTRACT) == ["a", "c"]
    assert _shown(model, VIEW_SERIES, "S") == ["b"]
    assert model.to_extract_count() == 2 and model.counts() == (1, 0)


def test_a_card_is_in_one_list_at_a_time_and_restore_empties_them_all():
    a = _item("a")
    model = LibraryModel([a])
    model.mark_to_extract([a])
    model.mark_to_delete([a])
    assert a.to_delete and not a.to_extract and not a.to_archive
    model.mark_to_extract([a])
    assert a.to_extract and not a.to_delete
    model.mark_to_archive([a])
    assert a.to_archive and not a.to_extract
    model.mark_to_extract([a])
    model.restore([a])
    assert not a.held and _shown(model, VIEW_TO_DELETE) == [] and _shown(model, VIEW_TO_ARCHIVE) == []


def test_the_scene_sidebar_has_to_extract_under_to_delete():
    names = [e[0] for e in sidebar_entries(["Fate"], with_extract=True)]
    assert names.index(VIEW_TO_EXTRACT) == names.index(VIEW_TO_DELETE) + 1
    assert VIEW_TO_EXTRACT not in [e[0] for e in sidebar_entries(["Fate"])]          # the other tabs have none
    entries = sidebar_entries(["Fate"], with_extract=True)
    assert sidebar_step(entries, (VIEW_TO_DELETE, ""), 1) == (VIEW_TO_EXTRACT, "")
    assert sidebar_step(entries, (VIEW_TO_EXTRACT, ""), 1) == (VIEW_SERIES, "Fate")
    # a folder that was filtered out stands where the last fixed entry is (as without To Extract): Down goes to
    # the first listed folder, Up to the entry above that fixed one
    assert sidebar_step(entries, (VIEW_SERIES, "Gone"), 1) == (VIEW_SERIES, "Fate")
    assert sidebar_step(entries, (VIEW_SERIES, "Gone"), -1) == (VIEW_TO_DELETE, "")


def test_the_extract_shortcut_has_its_own_key():
    assert ACTION_EXTRACT in ACTIONS and DEFAULTS[ACTION_EXTRACT] == "F9"
    assert len(set(DEFAULTS.values())) == len(DEFAULTS)                              # no key is shared
    assert ShortcutSettings().action_for("F9") == ACTION_EXTRACT
