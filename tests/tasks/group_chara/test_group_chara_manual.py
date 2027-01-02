"""Group Characters' manual library (opened from Organize Library): the library's data (scan, series folder
names, suggestions, moving) and the library model. Group Characters itself always runs the LLM
workflow. The window itself is in test_library_gui.py."""

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from kkafio.indices import agv_series
from kkafio.indices.text import norm
from kkafio.cards.chara.chara_info_cache import CACHE_FILE, CharaInfoCache
from kkafio.core.config import _build_task_config
from kkafio.dialogs.library import characters as gal
from kkafio.dialogs.library.common import existing_folders
from kkafio.dialogs.library import (
    SORT_CREATED, SORT_FILENAME, SORT_NAME, SORT_SIZE, SORT_UPDATED, VIEW_ALL, VIEW_SERIES, VIEW_TO_DELETE, VIEW_UNTAGGED, CharaItem, LibraryModel, ellipsize)
from kkafio.cards.chara.chara_key import CharaInfo
from kkafio.tasks import group_chara

from agv_index import make_series_index
from chara_fakes import fake_cards, write_cards, write_file


def _info(card):
    return CharaInfo(card.display_name(), "", card.display_name(), 0, None, (None, None))


def _key(info):
    """A key in the real key_of() layout: last | first | nick | personality | hair."""
    return f"{info.last} | {info.first} | {info.nick} | calm | black hair"


@contextmanager
def manual_fakes():
    with fake_cards(), mock.patch.object(group_chara, "chara_info", _info), \
            mock.patch.object(group_chara, "key_of", _key):
        yield


@pytest.fixture
def agv_file(tmp_path):
    p = tmp_path / "agv_series.json"
    p.write_text(json.dumps(make_series_index(), ensure_ascii=False), encoding="utf-8")
    agv_series.set_index_path(p)
    yield
    agv_series.set_index_path(None)


def _item(name, series=None, size=1, mtime=0.0, folder=Path("/chara")):
    return CharaItem(path=folder / f"{name}.png", root=folder, name=name, series=series, size=size, mtime=mtime)


# ---------------------------------------------------------------------------
# the library model
# ---------------------------------------------------------------------------

def test_model_views_counts_and_series_list():
    m = LibraryModel([_item("Rin", "Fate"), _item("Saber", "fate"), _item("Asuka"), _item("Kirito", "SAO")])
    assert m.counts() == (4, 1)
    assert m.series_list() == [("Fate", 2), ("SAO", 1)]               # Fate / fate are one series
    assert m.series_list("sa") == [("SAO", 1)]
    m.set_view(VIEW_UNTAGGED)
    assert [i.name for i in m.visible()] == ["Asuka"]
    m.set_view(VIEW_SERIES, "FATE")
    assert {i.name for i in m.visible()} == {"Rin", "Saber"}
    assert m.series_count("fate") == 2 and m.series_count("nope") == 0


def test_trashed_cards_only_show_in_the_trash_view_and_come_back_on_restore():
    rin, saber, asuka = _item("Rin", "Fate"), _item("Saber", "Fate"), _item("Asuka")
    m = LibraryModel([rin, saber, asuka])
    m.mark_to_delete([rin, asuka])
    assert m.to_delete_count() == 2 and m.counts() == (1, 0)            # not counted in All / untagged
    assert m.series_list() == [("Fate", 1)] and m.series_count("Fate") == 1
    for mode, series in ((VIEW_ALL, ""), (VIEW_UNTAGGED, ""), (VIEW_SERIES, "Fate")):
        m.set_view(mode, series)
        assert not {i.name for i in m.visible()} & {"Rin", "Asuka"}
    m.set_view(VIEW_TO_DELETE)
    assert {i.name for i in m.visible()} == {"Rin", "Asuka"}
    m.restore([rin])
    assert m.to_delete_count() == 1 and rin.series == "Fate"          # back in the series it never left
    m.set_view(VIEW_ALL)
    assert {i.name for i in m.visible()} == {"Rin", "Saber"}


def test_model_search_looks_at_name_filename_and_series_and_sorts():
    a = _item("Rin", "Fate", size=30, mtime=1)
    b = _item("Asuka", None, size=10, mtime=3)
    c = _item("Zed", "Other", size=20, mtime=2)
    c.path = c.path.with_name("rin_copy.png")
    m = LibraryModel([a, b, c])
    assert [i.name for i in m.visible()] == ["Asuka", "Zed", "Rin"]   # default: updated date, newest first
    m.sort_key, m.descending = SORT_NAME, False
    assert [i.name for i in m.visible()] == ["Asuka", "Rin", "Zed"]
    m.sort_key, m.descending = SORT_SIZE, True
    assert [i.name for i in m.visible()] == ["Rin", "Zed", "Asuka"]
    m.search = "RIN"                                                    # name of a, filename of c
    assert {i.name for i in m.visible()} == {"Rin", "Zed"}
    m.search = "other"                                                  # series of c
    assert [i.name for i in m.visible()] == ["Zed"]
    m.search = ""
    m.sort_key, m.descending = SORT_FILENAME, False
    assert [i.path.name for i in m.visible()] == ["Asuka.png", "Rin.png", "rin_copy.png"]
    a.ctime, b.ctime, c.ctime = 30, 10, 20
    m.sort_key, m.descending = SORT_CREATED, True
    assert [i.name for i in m.visible()] == ["Rin", "Zed", "Asuka"]
    c.ctime = 0                                                         # unknown creation time: falls back to updated
    assert [i.name for i in m.visible()] == ["Rin", "Asuka", "Zed"]
    m.sort_key = SORT_UPDATED


def test_model_assigned_updates_the_item(tmp_path):
    item = _item("Rin")
    m = LibraryModel([item])
    m.assigned(item, tmp_path / "Fate" / "Rin.png", "Fate")
    assert item.series == "Fate" and item.path == tmp_path / "Fate" / "Rin.png"
    assert m.counts() == (1, 0)


def test_ellipsize():
    width = lambda s: len(s)
    assert ellipsize(width, "abc", 5) == "abc"
    assert ellipsize(width, "abcdefgh", 5) == "abcd…"
    assert ellipsize(width, "abc", 0) == "…"


# ---------------------------------------------------------------------------
# series folder names
# ---------------------------------------------------------------------------

def test_resolve_series_folder_is_safe_and_reuses_existing_spelling():
    known = {"fate": "Fate", "genshin impact": "Genshin Impact"}
    assert gal.resolve_series_folder("  fate ", known) == "Fate"
    assert gal.resolve_series_folder("New Series", known) == "New Series"
    assert gal.resolve_series_folder("a/b:c", known) == "abc"
    for bad in ("", "   ", "..", ".", "CON", "nul.txt", "???"):
        assert gal.resolve_series_folder(bad, known) == "", bad


def test_a_typed_series_is_not_snapped_to_the_index_title(agv_file, tmp_path):
    """Only a picked suggestion (already the index's title) is canonical; what is typed stays as
    typed, and an existing folder wins even when the index spells the series differently."""
    known = {}
    assert gal.resolve_series_folder("sword art online", known) == "sword art online"
    assert gal.resolve_series_folder("SWORD-ART ONLINE", known) == "SWORD-ART ONLINE"
    assert gal.resolve_series_folder("Sword Art Online", known) == "Sword Art Online"    # a picked suggestion
    # "/" is not allowed in a folder name, exactly as for the LLM's answers
    assert gal.resolve_series_folder("Fate/stay night", known) == "Fatestay night"
    known = {"sword-art online": "Sword-Art Online"}                                      # a folder you already have
    assert gal.resolve_series_folder("sword-art online", known) == "Sword-Art Online"


def test_assign_with_an_output_language_keeps_the_typed_name(agv_file, tmp_path):
    write_cards(tmp_path, a="Rin")
    with manual_fakes():
        cache = CharaInfoCache([tmp_path], True, "LIBRARY")
        items = gal.scan_manual_items([tmp_path], False, cache)
        _suggest, assign = gal.manual_callbacks(existing_folders(tmp_path), cache, "en_us")
        _path, folder = assign(items[0], "sword art online")
        assert folder == "sword art online"                                               # not "Sword Art Online"


# ---------------------------------------------------------------------------
# suggestions and moving
# ---------------------------------------------------------------------------

def test_suggest_existing_folders_first_then_the_index(agv_file):
    known = {"fate grand order": "Fate Grand Order", "sao": "SAO"}
    suggest, _assign = gal.manual_callbacks(known, CharaInfoCache([], False), "en_us")
    assert suggest("") == ["Fate Grand Order", "SAO"]                   # nothing typed: the existing folders
    assert suggest("fate") == ["Fate Grand Order", "Fatestay night"]    # folder, then the index (as a folder name)
    assert suggest("sword") == ["Sword Art Online"]
    assert suggest("zzz") == []
    known["fatestay night"] = "Fatestay night"                          # once the folder exists it isn't listed twice
    assert suggest("fate") == ["Fate Grand Order", "Fatestay night"]


def test_suggest_without_a_language_only_lists_folders(agv_file):
    suggest, _ = gal.manual_callbacks({"fate": "Fate"}, CharaInfoCache([], False), None)
    assert suggest("sword") == [] and suggest("fa") == ["Fate"]


def test_suggest_is_capped():
    known = {f"s{i:02}": f"S{i:02}" for i in range(30)}
    suggest, _ = gal.manual_callbacks(known, CharaInfoCache([], False), None, max_suggestions=5)
    assert len(suggest("")) == 5


def test_assign_moves_into_a_new_series_folder_and_keeps_the_cache(tmp_path):
    cards = write_cards(tmp_path, a="Rin", b="Saber")
    with manual_fakes():
        cache = CharaInfoCache([tmp_path], True, "LIBRARY")
        items = gal.scan_manual_items([tmp_path], False, cache)
        known = existing_folders(tmp_path)
        _suggest, assign = gal.manual_callbacks(known, cache, None)
        rin = next(i for i in items if i.alias == "Rin")

        new_path, folder = assign(rin, "Fate")
        assert (new_path, folder) == (tmp_path / "Fate" / "a.png", "Fate")
        assert new_path.exists() and not cards["a"].exists()
        assert known == {"fate": "Fate"}                                  # a later "fate" reuses it

        saber = next(i for i in items if i.alias == "Saber")
        assert assign(saber, "FATE")[0] == tmp_path / "Fate" / "b.png"

        cache.save()
        files = json.loads((tmp_path / CACHE_FILE).read_text())["files"]
        assert files[str(new_path)]["info"]["last"] == "Rin"             # the entry followed the card
        assert str(cards["a"]) not in files


def test_assign_collision_same_folder_and_unusable_names(tmp_path):
    write_cards(tmp_path, a="Rin")
    write_file(tmp_path / "Fate" / "a.png", b"CHARA|Someone")                  # name already taken there
    with manual_fakes():
        cache = CharaInfoCache([tmp_path], True, "LIBRARY")
        items = gal.scan_manual_items([tmp_path], True, cache)
        rin = next(i for i in items if i.alias == "Rin")
        assert rin.series is None
        _s, assign = gal.manual_callbacks(existing_folders(tmp_path), cache, None)

        assert assign(rin, "..") is None and assign(rin, "   ") is None
        assert rin.path.exists()                                          # nothing moved

        new_path, _ = assign(rin, "fate")                                 # existing folder, other case
        assert new_path == tmp_path / "Fate" / "a_1.png"
        rin.path = new_path
        assert assign(rin, "Fate") == (new_path, "Fate")                  # already there: untouched


def test_assign_blank_moves_the_card_up_out_of_its_folder(tmp_path):
    write_cards(tmp_path, a="Rin")
    with manual_fakes():
        cache = CharaInfoCache([tmp_path], True, "LIBRARY")
        rin = next(i for i in gal.scan_manual_items([tmp_path], True, cache) if i.alias == "Rin")
        _s, assign = gal.manual_callbacks(existing_folders(tmp_path), cache, None)

        assert assign(rin, "") is None                                    # at the top already: nothing to do
        in_folder, _ = assign(rin, "Fate")
        rin.path = in_folder
        up, name = assign(rin, "   ")                                     # blank: back up to the chara folder
        assert up == tmp_path / "a.png" and name == tmp_path.name
        assert up.exists() and not in_folder.exists()


def test_assign_reports_a_failed_move(tmp_path):
    write_cards(tmp_path, a="Rin")
    with manual_fakes():
        cache = CharaInfoCache([tmp_path], False)
        rin = gal.scan_manual_items([tmp_path], False, cache)[0]
        _s, assign = gal.manual_callbacks({}, cache, None)
        with mock.patch.object(group_chara.shutil, "move", side_effect=OSError("locked")):
            assert assign(rin, "Fate") is None
        assert rin.path.exists()


# ---------------------------------------------------------------------------
# scanning
# ---------------------------------------------------------------------------

def test_scan_series_from_folders_and_skipped_ones(tmp_path):
    write_cards(tmp_path, top="Rin")
    write_file(tmp_path / "Fate" / "x.png", b"CHARA|Saber")
    write_file(tmp_path / "Fate" / "deeper" / "y.png", b"CHARA|Archer")
    write_file(tmp_path / "_duplicates_" / "z.png", b"CHARA|Dup")
    write_file(tmp_path / ".hidden" / "w.png", b"CHARA|Hidden")
    write_file(tmp_path / "pic.png", b"just a picture")
    with manual_fakes():
        cache = CharaInfoCache([tmp_path], False)
        top_only = gal.scan_manual_items([tmp_path], False, cache)
        assert [(i.name, i.series) for i in top_only] == [("top", None)]      # the file name is the label

        everything = gal.scan_manual_items([tmp_path], True, cache)
        assert sorted((i.name, i.series) for i in everything) == [
            ("top", None), ("x", "Fate"), ("y", "Fate")]                  # _duplicates_, dot folders, non-cards out
        assert sorted(i.alias for i in everything) == ["Archer", "Rin", "Saber"]
        assert all(i.root == tmp_path and i.size > 0 and i.mtime > 0 for i in everything)
    assert existing_folders(tmp_path) == {"fate": "Fate"}


def test_scan_shows_the_filename_and_keeps_the_character_name_searchable(tmp_path):
    write_file(tmp_path / "a.png", b"CHARA|x")
    with mock.patch.object(group_chara, "get_card_type", lambda raw: "KK"), \
         mock.patch.object(group_chara, "KoikatuCharaData", mock.MagicMock()), \
         mock.patch.object(group_chara, "chara_info", return_value=CharaInfo("", "", "Nick", 0, None, (None, None))), \
         mock.patch.object(group_chara, "key_of", side_effect=[" |  | Nick | calm | black hair"]), \
         mock.patch.object(group_chara, "CHARA_CARD_TYPES", ("KK",)):
        (item,) = gal.scan_manual_items([tmp_path], False, CharaInfoCache([], False))
    assert item.name == "a" and item.alias == "Nick"
    m = LibraryModel([item]); m.search = "nick"
    assert [i.name for i in m.visible()] == ["a"]                       # found by the character's name


# ---------------------------------------------------------------------------
# the task: always the LLM workflow, no Mode option
# ---------------------------------------------------------------------------

def test_there_is_no_mode_option_any_more():
    cfg = _build_task_config("GroupChara", True, {})
    assert cfg["UseLlm"] is True and "UseManual" not in cfg
    # a stale Mode value from an old GUI config is ignored
    cfg = _build_task_config("GroupChara", True, {"GroupCharaMode": {"type": "checkbox", "caseNames": ["Manual"]}})
    assert cfg["UseLlm"] is True and "UseManual" not in cfg


def _task(tmp_path, **cfg):
    config = SimpleNamespace(group_chara=cfg, game_path={})
    return group_chara.GroupChara(config, None)


def test_run_always_runs_the_llm_workflow(tmp_path):
    calls = []
    # old configs may still carry the removed keys: they change nothing
    for cfg in ({}, {"UseLlm": False, "UseManual": True}):
        with mock.patch.object(group_chara, "resolve_folder_rows", return_value=[tmp_path]), \
             mock.patch.object(group_chara.output_language, "resolve", return_value="en_us"), \
             mock.patch.object(group_chara.GroupChara, "_run_llm",
                               lambda self, f, h, p=None: calls.append("llm") or True):
            _task(tmp_path, **cfg).run()
    assert calls == ["llm", "llm"]


def test_library_tab_opens_with_the_cards_and_saves_the_cache(tmp_path):
    write_cards(tmp_path, a="Rin")
    with manual_fakes(), mock.patch.object(group_chara.output_language, "resolve", return_value=None):
        tab = gal.chara_library_tab([tmp_path], None, True)
        try:
            names = [i.name for i in tab.items]
            moved = tab.assign(tab.items[0], "Fate")
        finally:
            tab.finish()
    assert names == ["a"] and moved[1] == "Fate"
    assert (tmp_path / "Fate" / "a.png").exists()
    files = json.loads((tmp_path / CACHE_FILE).read_text())["files"]
    assert str(tmp_path / "Fate" / "a.png") in files                                  # cache saved after the moves


def test_library_tab_with_no_cards_is_empty(tmp_path):
    with manual_fakes():
        tab = gal.chara_library_tab([tmp_path], None, True)
        tab.finish()
    assert tab.items == []


def test_round_corners_and_polygon_points():
    from PIL import Image
    from kkafio.dialogs.library import round_corners, rounded_rect_points
    out = round_corners(Image.new("RGB", (60, 80), (200, 10, 10)), 12)
    assert out.mode == "RGBA" and out.size == (60, 80)
    assert out.getpixel((0, 0))[3] == 0 and out.getpixel((59, 79))[3] == 0     # corners cut away
    assert out.getpixel((30, 40)) == (200, 10, 10, 255) and out.getpixel((30, 0))[3] == 255
    pts = rounded_rect_points(0, 0, 10, 20, 3)
    assert len(pts) == 24 and min(pts[0::2]) == 0 and max(pts[0::2]) == 10 and max(pts[1::2]) == 20


def test_library_always_includes_subfolders(tmp_path):
    write_cards(tmp_path, top="Rin")
    write_file(tmp_path / "Fate" / "x.png", b"CHARA|Saber")
    with manual_fakes():
        tab = gal.chara_library_tab([tmp_path], None, True)      # the Include Subfolders option is not involved
        tab.finish()
    assert sorted((i.name, i.series) for i in tab.items) == [("top", None), ("x", "Fate")]


def test_maximize_uses_zoomed_state_then_the_x11_attribute():
    import tkinter as tk
    from kkafio.dialogs.common import maximize

    class Win:
        def __init__(self, zoomed_ok):
            self.calls, self.zoomed_ok = [], zoomed_ok

        def wm_state(self, s):
            self.calls.append(("state", s))
            if not self.zoomed_ok:
                raise tk.TclError("bad argument")

        def wm_attributes(self, *a):
            self.calls.append(("attr",) + a)

    win = Win(True)
    maximize(win)
    assert win.calls == [("state", "zoomed")]
    win = Win(False)
    maximize(win)
    assert win.calls == [("state", "zoomed"), ("attr", "-zoomed", True)]

    class Neither(Win):
        def wm_attributes(self, *a):
            raise tk.TclError("nope")
    maximize(Neither(False))                                                           # no error


def test_suggest_existing_leaves_out_the_index(agv_file):
    known = {"fate grand order": "Fate Grand Order", "sao": "SAO"}
    suggest, _assign = gal.manual_callbacks(known, CharaInfoCache([], False), "en_us")
    assert suggest.existing("fate") == ["Fate Grand Order"]        # no "Fatestay night" from the index
    assert suggest.existing("sword") == []


def test_the_series_language_can_be_changed_after_the_callbacks_are_made(agv_file):
    suggest, assign = gal.manual_callbacks({}, CharaInfoCache([], False), "en_us")
    assert suggest("fate") == ["Fatestay night"]
    suggest.set_language("ja_jp")
    assert suggest("fate") == [gal.safe_folder_name("フェイト/ステイナイト")]       # the same series, in Japanese
    no_index, _ = gal.manual_callbacks({}, CharaInfoCache([], False), None)
    no_index.set_language("ja_jp")                                              # a tab without an index stays without
    assert no_index("fate") == []
