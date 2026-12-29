"""Hair colours from the character indexes: hint text and order, and deciding between namesakes."""

import json

import pytest

from kkafio.cards.chara.hair_color import INDEX_COLOR_MATCHES, hair_color_name, hair_conflicts
from kkafio.indices import agv, chara, gacha
from kkafio.indices.agv import Candidate

KEY = "Rin |  |  | x | {} hair"


@pytest.fixture
def index(tmp_path):
    path = tmp_path / "agv.json"
    path.write_text(json.dumps({
        "version": 1, "langs": ["en_us"], "series": [["Fate"], ["Vocaloid"]], "aliases": {},
        "chars": [[["Tohsaka, Rin"], [0], 900], [["Kagamine, Rin"], [1], 800]],
        "names": {"rin": [0, 1]}, "hair": {"0": "brown", "1": "blonde"},
    }), encoding="utf-8")
    agv.set_index_path(path)
    gacha.set_index_path(tmp_path / "no-gacha.json")
    yield
    agv.set_index_path(None)
    gacha.set_index_path(None)


def test_hint_shows_the_colour_and_the_fitting_candidate_comes_first(index):
    assert chara.hints(KEY.format("light brown"), "en_us")[0] == "Tohsaka, Rin (Fate) [brown hair]"
    assert chara.hints(KEY.format("platinum"), "en_us")[0] == "Kagamine, Rin (Vocaloid) [blonde hair]"


def test_narrow_uses_the_hair_colour(index):
    (found,) = chara.narrow(KEY.format("platinum"), {(None, None)}, "en_us")
    assert found.name == "Kagamine, Rin"
    assert chara.narrow(KEY.format("dark blonde"), {(None, None)}, "en_us") == []   # fits both
    assert chara.narrow(KEY.format("green"), {(None, None)}, "en_us") == []         # fits neither
    assert chara.narrow(KEY.format("unknown"), {(None, None)}, "en_us") == []


def _cand(name, hair="", month=None, day=None):
    return Candidate(name, "", name, ("S",), 1, month, day, hair=hair)


def test_decide_is_careful():
    birth = (None, None)
    assert chara.decide((_cand("A", "red"), _cand("B")), birth, "red") is None      # B could be it
    assert chara.decide((_cand("A"), _cand("B", "blue")), birth, "red") is None     # no evidence for A
    red, blue = _cand("A", "red", 1, 2), _cand("B", "blue", 3, 4)
    assert chara.decide((red, blue), (3, 4), "red") is blue                         # birthday wins
    twins = (_cand("A", "red", 1, 2), _cand("B", "blue", 1, 2), _cand("C", "red"))
    assert chara.decide(twins, (1, 2), "red") is twins[0]                           # among the birthday matches


def test_every_colour_the_card_can_have_fits_some_index_colour():
    names = {hair_color_name((r, g, b)) for r in range(0, 256, 15)
             for g in range(0, 256, 15) for b in range(0, 256, 15)}
    covered = set().union(*INDEX_COLOR_MATCHES.values())
    assert names <= covered, names - covered
    assert not hair_conflicts("red", "") and not hair_conflicts("unknown", "blue")


def test_gacha_index_hair(tmp_path):
    path = tmp_path / "gacha.json"
    path.write_text(json.dumps({"version": 1, "series": [{"title": {"en_us": "Genshin Impact"}}],
                                "chars": [{"name": {"en_us": "Ganyu"}, "series": [0], "hair": "blue"}]}),
                    encoding="utf-8")
    gacha.set_index_path(path)
    try:
        assert gacha.lookup("Ganyu |  |  | x | y")[0].hint == "Ganyu (Genshin Impact) [blue hair]"
    finally:
        gacha.set_index_path(None)
