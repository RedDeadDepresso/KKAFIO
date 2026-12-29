"""Anime, games, vtubers character index: runtime lookup on a tiny hand-made index, and the download /
commit-check cache (the index itself is built and published by agv-scraper)."""

import json

import pytest

from agv_index import make_index
from index_cache import age, read_meta
from kkafio.indices import agv
from kkafio.indices.text import norm


@pytest.fixture
def index_file(tmp_path):
    p = tmp_path / "agv.json"
    p.write_text(json.dumps(make_index(), ensure_ascii=False), encoding="utf-8")
    agv.set_index_path(p)
    yield p
    agv.set_index_path(None)


def test_default_path_is_config_dir():
    from kkafio.core.paths import CONFIG_DIR
    agv.set_index_path(None)
    assert agv._path() == CONFIG_DIR / "indices" / "agv.json"


def test_lookup_full_name_both_orders_and_kanji(index_file):
    for last, first in (("Tohsaka", "Rin"), ("Rin", "Tohsaka"), ("遠坂", "凛")):
        got = agv.lookup(f"{last} | {first} |  | Pure Heart | black hair")
        assert got and got[0].series == ("Fate/stay night",), (last, first)
        assert (got[0].lastname, got[0].firstname) == ("Tohsaka", "Rin")


def test_single_name_returns_candidates_most_popular_first(index_file):
    got = agv.lookup("Rin |  |  | Pure Heart | black hair")
    assert [c.series for c in got] == [("Fate/stay night",), ("Sword Art Online",)]


def test_unknown_is_empty(index_file):
    assert agv.lookup("Zzz | Qqq |  | Pure Heart | red hair") == ()


def test_japanese_names_and_series(index_file):
    got = agv.lookup("Tohsaka | Rin |  | x | y", "ja_jp")
    assert got[0].name == "遠坂, 凛" and got[0].series == ("フェイト/ステイナイト",)
    assert agv.supports("ja_jp") and not agv.supports("ko_kr")


def test_canonical_series(index_file):
    assert agv.canonical_series("fate stay night") == "Fate/stay night"
    assert agv.canonical_series("Fate/stay night: Unlimited Blade Works") == "Fate/stay night"
    assert agv.canonical_series("Sword Art Online II") == "Sword Art Online"
    assert agv.canonical_series("Some Eroge Not In Any Index") == "Some Eroge Not In Any Index"
    assert agv.canonical_series("") == ""


def test_canonical_series_never_switches_language(index_file):
    # the index has no English title for this series: an English answer stays English
    assert agv.canonical_series("Cowboy Bebop", "en_us") == "Cowboy Bebop"
    assert agv.canonical_series("cowboy bebop") == "cowboy bebop"            # default language is English
    assert agv.canonical_series("Cowboy Bebop", "ja_jp") == "カウボーイビバップ"   # a title exists in ja_jp
    assert agv.canonical_series("カウボーイビバップ", "en_us") == "カウボーイビバップ"
    # a title in the requested language is still the canonical one
    assert agv.canonical_series("fate stay night", "en_us") == "Fate/stay night"


def test_missing_index_degrades(tmp_path):
    agv.set_index_path(tmp_path / "nope.json")
    try:
        assert not agv.available()
        assert agv.lookup("A | B |  | x | y") == ()
        assert agv.canonical_series("Anything") == "Anything"
    finally:
        agv.set_index_path(None)


# ---------------------------------------------------------------------------
# download / commit check
# ---------------------------------------------------------------------------

class _Resp:
    def __init__(self, payload, status=200):
        self._payload, self.status_code, self.headers = payload, status, {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _Client:
    """Stands in for httpx.Client: an index URL serving `payload` under ETag `etag`
    (None = offline); answers 304 to a matching If-None-Match; counts downloads."""

    def __init__(self, etag='"aaa"', payload=None):
        self.etag, self.payload, self.downloads = etag, payload if payload is not None else make_index(), 0

    def get(self, url, headers=None):
        assert url == agv.INDEX_URL
        if self.etag is None:
            raise OSError("offline")
        if headers and headers.get("If-None-Match") == self.etag:
            return _Resp(None, 304)
        self.downloads += 1
        r = _Resp(self.payload)
        r.headers = {"etag": self.etag}
        return r


@pytest.fixture
def cache(tmp_path):
    p = tmp_path / "indices" / "agv.json"
    agv.set_index_path(p)
    yield p
    agv.set_index_path(None)


def test_urls():
    assert agv.INDEX_URL == "https://reddeaddepresso.github.io/agv-scraper/indices/agv.json"


def test_refresh_downloads_then_only_when_etag_changes(cache):
    c = _Client('"aaa"')
    assert agv.refresh("T", client=c) and agv.available()
    assert cache.exists() and read_meta(cache)["etag"] == '"aaa"'
    age(cache, 2)
    assert agv.refresh("T", client=c) and c.downloads == 1          # same ETag: 304, cached
    c.etag = '"bbb"'
    age(cache, 2)
    assert agv.refresh("T", client=c) and c.downloads == 2          # new ETag: downloaded
    assert read_meta(cache)["etag"] == '"bbb"'


def test_refresh_does_not_ask_again_within_an_hour(cache):
    c = _Client('"aaa"')
    agv.refresh("T", client=c)
    c.etag = '"bbb"'
    age(cache, 0.5)
    assert agv.refresh("T", client=c) and c.downloads == 1          # checked 30 minutes ago: no request
    assert read_meta(cache)["etag"] == '"aaa"'
    age(cache, 1)
    assert agv.refresh("T", client=c) and c.downloads == 2          # an hour: asks again


def test_refresh_304_restarts_the_hour(cache):
    c = _Client('"aaa"')
    agv.refresh("T", client=c)
    age(cache, 3)
    agv.refresh("T", client=c)                                      # 304
    c.etag = '"bbb"'
    assert agv.refresh("T", client=c) and c.downloads == 1


def test_refresh_redownloads_when_cache_file_is_gone(cache):
    c = _Client('"aaa"')
    agv.refresh("T", client=c)
    cache.unlink()
    agv.set_index_path(cache)
    assert agv.refresh("T", client=c) and c.downloads == 2


def test_refresh_offline_uses_cache_or_degrades(cache):
    assert not agv.refresh("T", client=_Client(None))               # nothing cached yet
    agv.refresh("T", client=_Client('"aaa"'))
    age(cache, 2)
    c = _Client(None)
    assert agv.refresh("T", client=c) and c.downloads == 0          # cached copy serves
    assert agv.lookup("Tohsaka | Rin |  | x | y")


def test_refresh_rejects_bad_download_and_keeps_cache(cache):
    agv.refresh("T", client=_Client('"aaa"'))
    age(cache, 2)
    assert agv.refresh("T", client=_Client('"bbb"', {"version": 99}))
    assert read_meta(cache)["etag"] == '"aaa"'                      # will retry next time
    assert agv.lookup("Tohsaka | Rin |  | x | y")


# ---- suggest_series: autocompletion of series titles ---------------------------------------------

def test_suggest_series_prefix_then_contained_then_popularity(index_file):
    assert agv.suggest_series("fate") == ["Fate/stay night"]
    assert agv.suggest_series("FATE/") == ["Fate/stay night"]            # case and punctuation don't matter
    assert agv.suggest_series("night") == ["Fate/stay night"]            # contained, not a prefix
    assert agv.suggest_series("sword art online ii") == ["Sword Art Online"]


def test_suggest_series_prefix_beats_better_known_series(tmp_path):
    idx = make_index(chars=[[["A", ""], [0], 1], [["B", ""], [1], 99999]])
    idx["series"] = [["Online Heroes", ""], ["Heroes Online", ""]]
    idx["aliases"] = {norm("Online Heroes"): 0, norm("Heroes Online"): 1}
    p = tmp_path / "i.json"
    p.write_text(json.dumps(idx), encoding="utf-8")
    agv.set_index_path(p)
    try:
        assert agv.suggest_series("online") == ["Online Heroes", "Heroes Online"]   # prefix first
        assert agv.suggest_series("heroes") == ["Heroes Online", "Online Heroes"]
    finally:
        agv.set_index_path(None)


def test_suggest_series_language_limit_and_nothing(index_file):
    assert agv.suggest_series("bebop", "ja_jp") == ["カウボーイビバップ"]
    assert agv.suggest_series("fate", "ja_jp") == ["フェイト/ステイナイト"]
    assert agv.suggest_series("o", limit=1) and len(agv.suggest_series("o", limit=1)) == 1
    assert agv.suggest_series("") == [] and agv.suggest_series("  ") == []
    assert agv.suggest_series("zzzz") == []


def test_suggest_series_without_an_index_is_empty(tmp_path):
    agv.set_index_path(tmp_path / "missing.json")
    try:
        assert agv.suggest_series("fate") == []
    finally:
        agv.set_index_path(None)


def test_all_indices_default_to_the_indices_folder():
    from kkafio.core.paths import CONFIG_DIR
    from kkafio.indices import agv_series, cache, gacha, mod, password, scene
    assert cache.default_dir() == CONFIG_DIR / "indices"
    assert (agv.INDEX_FILE, agv_series.INDEX_FILE, gacha.INDEX_FILE, mod.INDEX_FILENAME,
            password.INDEX_FILENAME, scene.INDEX_FILENAME) == (
        "agv.json", "agv_series.json", "gacha.json", "mod.json", "password.json", "scene.json")


def test_chara_lookup_falls_back_to_cleaned_variants(index_file):
    from kkafio.indices import chara, gacha
    gacha.set_index_path(None)
    got = chara.lookup("Ltsuki_Tohsaka | Rin V2.5 |  | x | y hair", fallback=True)
    assert got and got[0].series == ("Fate/stay night",)
    got = chara.lookup("Rin | Tohsaka (swimsuit) |  | x | y hair", fallback=True)
    assert got and got[0].lastname == "Tohsaka"


def test_chara_lookup_long_vowels_and_typos(tmp_path):
    from agv_index import make_index
    from kkafio.indices import chara, gacha
    from kkafio.indices.text import norm
    idx = make_index([[["Hyuuga, Hinata", ""], [0], 100], [["Aensland, Morrigan", ""], [0], 100]])
    idx["names"] = {norm("Hyuuga, Hinata"): [0], norm("HyuugaHinata"): [0], norm("HinataHyuuga"): [0],
                    norm("AenslandMorrigan"): [1], norm("MorriganAensland"): [1]}
    p = tmp_path / "agv.json"
    p.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
    agv.set_index_path(p)
    gacha.set_index_path(tmp_path / "none.json")
    try:
        assert chara.lookup("Hyuga | Hinata |  | x | y hair", fallback=True)[0].lastname == "Hyuuga"
        assert chara.lookup("Aesland | Morrigan |  | x | y hair", fallback=True)[0].lastname == "Aensland"
        assert chara.lookup("Zzzzzz | Qqqqqq |  | x | y hair", fallback=True) == ()
        # Resolve Locally must not act on a fuzzy / respelled match
        assert chara.lookup("Hyuga | Hinata |  | x | y hair") == ()
    finally:
        agv.set_index_path(None)
        gacha.set_index_path(None)


def test_adaptive_hints_cap():
    from kkafio.indices.chara import Candidate, adaptive_hints

    def c(name, series, score=1):
        return Candidate(name, "", name, (series,), score)

    one = [c("A", "Fate"), c("B", "Fate"), c("C", "Fate: Extra")]
    assert len(adaptive_hints(one)) == 2
    two = [c("A", "Fate"), c("B", "Fate"), c("C", "Arknights"), c("D", "Arknights")]
    assert len(adaptive_hints(two)) == 3
    many = [c(f"N{i}", f"S{i % 4}") for i in range(10)]
    got = adaptive_hints(many)
    assert len(got) == 5 and {x.series[0] for x in got} == {"S0", "S1", "S2", "S3"}   # diverse first
    assert [x.name for x in adaptive_hints(many, ["s2"])] == ["N2", "N6"]            # franchise named in the key


def test_hints_drop_ambiguous_single_name_and_use_franchise(tmp_path):
    from agv_index import make_index
    from kkafio.indices import chara, gacha
    from kkafio.indices.text import norm
    chars = [[[f"Kana{i}", ""], [i], 100] for i in range(3)]
    idx = make_index(chars)
    idx["names"] = {norm("Kana"): [0, 1, 2]}
    p = tmp_path / "agv.json"
    p.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
    agv.set_index_path(p)
    gacha.set_index_path(tmp_path / "none.json")
    try:
        assert chara.hints("Fujisaki | Kana |  | x | y hair", "en_us") == []
        assert chara.hints(" | ブラストワンピース KKUTS |  | x | y hair") == ["? (Umamusume: Pretty Derby)"]
    finally:
        agv.set_index_path(None)
        gacha.set_index_path(None)


def test_hints_keep_single_name_match_with_matching_surname(tmp_path):
    from agv_index import make_index
    from kkafio.indices import chara, gacha
    from kkafio.indices.text import norm
    chars = [[["Yuki, Asuna", ""], [0], 100]] + [[[f"Asuna{i}", ""], [i % 3], 50] for i in range(1, 4)]
    idx = make_index(chars)
    idx["names"] = {norm("Asuna"): [0, 1, 2, 3]}
    p = tmp_path / "agv.json"
    p.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
    agv.set_index_path(p)
    gacha.set_index_path(tmp_path / "none.json")
    try:
        assert chara.hints("Yuuki | Asuna |  | x | y hair", "en_us") == ["Yuki, Asuna (Fate/stay night)"]
        assert chara.hints("Sato | Asuna |  | x | y hair", "en_us") == []
    finally:
        agv.set_index_path(None)
        gacha.set_index_path(None)


def test_same_name_in_two_scripts_is_not_a_namesake():
    from kkafio.indices.chara import _same_name_two_scripts as f
    assert f(["Hoshino", "星野"]) and f(["Iori", "伊织"])
    assert not f(["Haruno", "Chika"]) and not f(["渕上", "コトネ"])
