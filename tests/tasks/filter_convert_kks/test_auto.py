"""The Auto case of Convert, KKAction and KKSAction, including KK/KKS copy matching."""

from types import SimpleNamespace

import pytest

import kkafio.tasks.filter_convert_kks as fck
from kkafio.cards.chara.copies import CopyIndex, CopySignature

KK = b"KoiKatuChara "
KKS = b"KoiKatuCharaSun "


@pytest.fixture(autouse=True)
def fake_signatures(monkeypatch):
    """A card's last word is who it is; recycled files are simply removed."""
    monkeypatch.setattr(fck, "copy_signature", lambda data, name="": CopySignature(
        (data.split()[-1],), frozenset({"outfit"})))
    monkeypatch.setattr(fck, "send2trash", lambda p: __import__("os").remove(p))


def _run(folder, game="Koikatsu", **options):
    section = {"InputPaths": [str(folder)], "Convert": "No", "KKAction": "Keep",
               "KKSAction": "Keep", "ExtractArchive": False, **options}
    config = SimpleNamespace(filter_convert_kks=section, config_data={"Core": {"GameType": game}})
    fck.FilterConvertKKS(config, None).run()


def _make(folder, **cards):
    for name, data in cards.items():
        path = folder / f"{name}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.png"))


AUTO = {"Convert": "Auto", "KKAction": "Auto", "KKSAction": "Auto"}


@pytest.mark.parametrize("game", ["Koikatsu", "KoikatsuParty"])
def test_koikatsu_converts_only_cards_without_a_copy(tmp_path, game):
    _make(tmp_path, **{"a/kk": KK + b"anna", "b/anna": KKS + b"anna", "b/bea": KKS + b"bea"})
    _run(tmp_path, game, **AUTO)
    assert _files(tmp_path) == ["a/kk.png", "b/KKS2KK_bea.png"]


def test_sunshine_deletes_only_kk_cards_that_have_a_copy(tmp_path):
    _make(tmp_path, **{"a/anna": KK + b"anna", "a/cleo": KK + b"cleo",
                       "b/anna": KKS + b"anna", "b/bea": KKS + b"bea"})
    _run(tmp_path, "KoikatsuSunshine", **AUTO)
    assert _files(tmp_path) == ["a/cleo.png", "b/anna.png", "b/bea.png"]


def test_copy_in_a_sorted_folder_counts(tmp_path):
    _make(tmp_path, **{"_KK_card_/anna": KK + b"anna", "anna": KKS + b"anna"})
    _run(tmp_path, Convert="Auto")
    assert _files(tmp_path) == ["_KK_card_/anna.png", "anna.png"]


def test_auto_keeps_kk_card_whose_kks_copy_is_being_deleted(tmp_path):
    _make(tmp_path, kk=KK + b"anna", kks=KKS + b"anna")
    _run(tmp_path, "KoikatsuSunshine", KKAction="Auto", KKSAction="Delete")
    assert _files(tmp_path) == ["kk.png"]


def test_auto_keeps_kks_card_that_failed_to_convert(tmp_path, monkeypatch):
    monkeypatch.setattr(fck.FilterConvertKKS, "_patch_kks_to_kk", lambda self, p: None)
    _make(tmp_path, anna=KKS + b"anna")
    _run(tmp_path, **AUTO)
    assert _files(tmp_path) == ["anna.png"]


def test_most_outfits_must_be_shared():
    index = CopyIndex()
    index.add(CopySignature(("anna",), frozenset({"a", "b"})))
    assert index.has_copy(CopySignature(("anna",), frozenset({"a"})))
    assert not index.has_copy(CopySignature(("anna",), frozenset({"a", "c"})))


def _signature(outfits, face=(0.5,), name="anna"):
    return CopySignature((name,), frozenset(outfits), face)


@pytest.mark.parametrize("other, expected", [
    (_signature("abcdexy"), True),                  # 5 of 7 outfits shared
    (_signature("abcdxyz"), False),                 # 4 of 7
    (_signature("abcdefg", face=(0.52,)), True),    # slider nudged
    (_signature("abcdefg", face=(0.54,)), False),   # slider changed
    (_signature("abcdefg", name="bea"), False),
])
def test_copy_tolerances(other, expected):
    assert _signature("abcdefg").matches(other) is expected
