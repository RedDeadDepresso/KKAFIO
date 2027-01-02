"""Group Scenes' manual library (opened from Organize Library): the authors file and the library's data (folder
names, suggestions, moving). Group Scenes itself always groups automatically. The library itself is shared
with Group Characters."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import card_factory as cf
from index_cache import age
from kkafio.core.config import _build_task_config
from kkafio.dialogs.library import scenes as gal
from kkafio.dialogs.library.common import dialog_text
from kkafio.indices import author as sa
from kkafio.indices.author import Author
from kkafio.tasks import group_scenes as gs
from kkafio.tasks.delete_duplicate_content import PNG_CACHE_FILE

AUTHORS = [Author("Alice", ("Al", "wonder")), Author("Bob"), Author("Alucid", ("lucy",)), Author("Carl950")]


# --- the authors file ----------------------------------------------------------------------------------

class _Response:
    def __init__(self, payload, status=200, etag='"e1"'):
        self._payload, self.status_code, self.headers = payload, status, {"etag": etag}

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _Client:
    def __init__(self, *responses):
        self.responses, self.urls = list(responses), []

    def get(self, url, headers=None, **kwargs):
        self.urls.append(url)
        return self.responses.pop(0)


def test_authors_are_downloaded_and_cached(tmp_path):
    raw = [{"name": " X ", "aliases": [" y ", "", 5]}, {"name": ""}, {"aliases": ["z"]}, "junk",
           {"name": "W", "aliases": "oops"}, {"name": "V"}]
    client = _Client(_Response(raw))
    assert sa.load_authors(client, tmp_path) == [Author("X", ("y",)), Author("W"), Author("V")]
    assert client.urls == [sa.AUTHOR_INDEX_URL]
    assert sa.AUTHOR_INDEX_URL == "https://reddeaddepresso.github.io/kk-author-scraper/indices/author.json"
    assert json.loads((tmp_path / "author.json").read_text(encoding="utf-8")) == raw       # raw copy kept

    again = _Client()                                         # checked less than an hour ago: no request
    assert sa.load_authors(again, tmp_path) == [Author("X", ("y",)), Author("W"), Author("V")] and again.urls == []


def test_a_failed_or_malformed_download_falls_back_to_the_cache_or_nothing(tmp_path):
    assert sa.load_authors(_Client(_Response({"authors": []})), tmp_path / "none") == []     # old shape: not a list
    assert sa.load_authors(_Client(_Response([{"name": "A"}])), tmp_path) == [Author("A")]
    age(tmp_path / "author.json", 2)
    assert sa.load_authors(_Client(_Response({"authors": []})), tmp_path) == [Author("A")]   # cached copy kept
    age(tmp_path / "author.json", 2)
    unchanged = _Client(_Response(None, status=304))
    assert sa.load_authors(unchanged, tmp_path) == [Author("A")]


def test_suggest_authors_ranks_names_then_aliases_then_contains():
    assert sa.suggest_authors("", AUTHORS) == []
    assert sa.suggest_authors("al", AUTHORS) == ["Alice", "Alucid"]          # names starting with it
    assert sa.suggest_authors("w", AUTHORS) == ["Alice"]                     # via the alias "wonder"
    assert sa.suggest_authors("LUC", AUTHORS) == ["Alucid"]                  # contains in name beats alias-contains order
    assert sa.suggest_authors("ob", AUTHORS) == ["Bob"]
    assert sa.suggest_authors("zzz", AUTHORS) == []
    assert sa.suggest_authors("a", AUTHORS, limit=2) == ["Alice", "Alucid"]


def test_canonical_name_resolves_aliases_in_any_case():
    assert sa.canonical_name(" WONDER ", AUTHORS) == "Alice"
    assert sa.canonical_name("bob", AUTHORS) == "Bob"
    assert sa.canonical_name("  Nobody ", AUTHORS) == "Nobody"


# --- callbacks -----------------------------------------------------------------------------------------

def _item(folder: Path, rel: str):
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"png")
    parts = Path(rel).parts
    return SimpleNamespace(path=path, root=folder, name=path.stem, series=parts[0] if len(parts) > 1 else None)


def test_suggest_authors_first_then_matching_folders_and_empty_text_lists_folders():
    known = {"alicia": "Alicia", "zed": "Zed"}
    suggest, _ = gal.manual_callbacks(known, AUTHORS, {})
    assert suggest("wonder") == ["Alice"]
    assert suggest("ali") == ["Alice", "Alicia"]                              # the folder follows the known authors
    assert suggest("") == ["Alicia", "Zed"]                                   # nothing typed: the existing folders
    assert suggest("al")[:3] == ["Alice", "Alucid", "Alicia"]


def test_assign_resolves_aliases_spelling_and_records_moves(tmp_path):
    known, moves = {"bob": "bob"}, {}
    _s, assign = gal.manual_callbacks(known, AUTHORS, moves)
    a = _item(tmp_path, "a.png")
    assert assign(a, " wonder ") == (tmp_path / "Alice" / "a.png", "Alice")  # alias -> the author's name
    assert moves == {str(tmp_path / "a.png"): str(tmp_path / "Alice" / "a.png")}
    assert known["alice"] == "Alice"
    assert assign(_item(tmp_path, "b.png"), "BOB")[1] == "bob"               # an existing folder's spelling wins
    assert assign(_item(tmp_path, "c.png"), "Some/One?")[1] == "SomeOne"      # unknown authors are allowed, made safe


def test_assign_collision_already_there_and_unusable(tmp_path):
    moves = {}
    _s, assign = gal.manual_callbacks({}, AUTHORS, moves)
    (tmp_path / "Alice").mkdir()
    (tmp_path / "Alice" / "a.png").write_bytes(b"old")
    dest, _ = assign(_item(tmp_path, "a.png"), "Alice")
    assert dest == tmp_path / "Alice" / "a_1.png"
    inside = _item(tmp_path, "Alice/z.png")
    before = dict(moves)
    assert assign(inside, "al") == (inside.path, "Alice") and moves == before    # "al" is an alias of Alice: already there
    assert assign(_item(tmp_path, "d.png"), "...") is None
    with mock.patch.object(gal.shutil, "move", side_effect=OSError("locked")):
        assert assign(_item(tmp_path, "e.png"), "Bob") is None


# --- the task: always automatic, no Mode option -------------------------------------------------------

def test_there_is_no_mode_option_any_more():
    cfg = _build_task_config("GroupScenes", True, {})
    assert "UseAutomatic" not in cfg and "UseManual" not in cfg
    # a stale Mode value from an old GUI config is ignored
    cfg = _build_task_config("GroupScenes", True, {"GroupScenesMode": {"type": "checkbox", "caseNames": ["Manual"]}})
    assert "UseAutomatic" not in cfg and "UseManual" not in cfg


def test_interface_json_has_no_mode_option():
    interface = json.loads((Path(__file__).resolve().parents[3] / "interface.json").read_text(encoding="utf-8"))
    assert "GroupScenesMode" not in interface["option"]
    assert "GroupScenesMode" not in next(t for t in interface["task"] if t["name"] == "GroupScenes")["option"]


def _task(folder: Path, **kw):
    cfg = mock.Mock()
    cfg.game_path = {}
    cfg.group_scenes = {"SceneDirs": [str(folder)], "UseCache": True, "IncludeSubfolders": False,
                        "SubgroupByYear": False, **kw}
    return gs.GroupScenes(cfg, None)


def test_run_always_groups_automatically(tmp_path):
    calls = []
    # old configs may still carry the removed keys: they change nothing
    for kw in ({}, {"UseAutomatic": False, "UseManual": True}):
        with mock.patch.object(gs.GroupScenes, "_run_automatic", lambda self, f: calls.append("auto")):
            _task(tmp_path, **kw).run()
    assert calls == ["auto", "auto"]


def test_library_tab_lists_scenes_only_moves_them_and_keeps_the_hash_cache(tmp_path):
    a, b = cf.scene_card([["a"]]), cf.scene_card([["b"]])
    cf.write(tmp_path / "s1.png", a)
    cf.write(tmp_path / "Bob" / "s2.png", b)
    cf.write(tmp_path / "_skipped_" / "s3.png", cf.scene_card([["c"]]))
    cf.write(tmp_path / "chara.png", cf.chara_card(["x"]))                    # not a scene

    with mock.patch.object(gal, "get_authors", return_value=AUTHORS), \
         mock.patch.object(gs, "load_scene_index", side_effect=AssertionError("Manual needs no index")):
        tab = gal.scene_library_tab(tmp_path, True)
        try:
            items = sorted((i.name, i.series) for i in tab.items)
            suggested = tab.suggest("al")
            moved = tab.assign(next(i for i in tab.items if i.name == "s1"), "wonder")
        finally:
            tab.finish()

    assert items == [("s1", None), ("s2", "Bob")]
    assert tab.cover_ratio == gal.SCENE_COVER_RATIO and tab.text.untagged == "Not in a folder"
    assert suggested[:2] == ["Alice", "Alucid"]
    assert moved == (tmp_path / "Alice" / "s1.png", "Alice")
    cache = json.loads((tmp_path / PNG_CACHE_FILE).read_text())["files"]
    assert str(tmp_path / "Alice" / "s1.png") in cache and str(tmp_path / "s1.png") not in cache


def test_library_tab_with_no_scenes_is_empty(tmp_path):
    cf.write(tmp_path / "chara.png", cf.chara_card(["x"]))
    tab = gal.scene_library_tab(tmp_path, True)
    tab.finish()
    assert tab.items == []


def test_the_scene_wording_is_complete():
    text = dialog_text("dialog.manual_scene")
    assert text.status.format(total=3, untagged=1) == "3 scenes · 1 not in a folder"
    assert all(getattr(text, f) for f in text.__dataclass_fields__)


def test_suggest_existing_leaves_out_the_known_authors():
    known = {"alicia": "Alicia", "zed": "Zed"}
    suggest, _ = gal.manual_callbacks(known, AUTHORS, {})
    assert suggest.existing("ali") == ["Alicia"]                   # no "Alice" from the authors
    assert suggest.existing("") == ["Alicia", "Zed"]


def test_the_authors_are_loaded_once_per_run_and_an_empty_result_is_retried():
    sa.reset_shared()
    try:
        with mock.patch.object(sa, "load_authors", return_value=[]) as load:
            assert sa.get_authors() == [] and sa.get_authors() == [] and load.call_count == 2
        with mock.patch.object(sa, "load_authors", return_value=[Author("A")]) as load:
            assert sa.get_authors() == [Author("A")] and sa.get_authors() == [Author("A")] and load.call_count == 1
    finally:
        sa.reset_shared()
