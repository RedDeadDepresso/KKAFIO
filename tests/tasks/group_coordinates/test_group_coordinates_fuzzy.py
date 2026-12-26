"""Group Coordinates outfit matching: same or similar clothes, any accessories."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

import card_factory as cf
from kkafio.cards.chara import outfits
from kkafio.tasks import group_coordinates as gc


# --- outfit signatures / accessory difference -------------------------------------------------------

def _outfit(top_id=1, accessories=((5, 1), (6, 1)), version="0.0.1"):
    """An outfit whose accessory parts are (id, type) pairs; type 120 (with id 0) is an empty slot."""
    return {
        "clothes": {"version": version, "parts": [{"id": top_id, "colorInfo": []}], "subPartsId": [0, 0, 0]},
        "accessory": {"version": "0.0.0",
                      "parts": [{"type": 120 if t == 120 else 120 + t, "id": i, "parentKey": "a_n_none"}
                                for i, t in accessories]},
    }


_INFOS = [{"Property": "ChaFileClothes.ClothesTop", "Slot": 1, "LocalSlot": 1001, "ModID": "mod.top"},
          {"Property": "accessory0.ChaFileAccessory.PartsInfo.id", "Slot": 5, "LocalSlot": 1005, "ModID": "mod.acc"}]


def test_signature_is_clothes_only():
    base = outfits.outfit_signature(_outfit(top_id=1), [])
    assert outfits.outfit_signature(_outfit(top_id=1, accessories=((9, 2),)), []) == base
    assert outfits.outfit_signature(_outfit(top_id=2), []) != base


def test_clothes_tokens_are_per_slot():
    def outfit(*ids):
        o = _outfit()
        o["clothes"]["parts"] = [{"id": i, "colorInfo": []} for i in ids]
        return o
    sig = lambda *ids: outfits.outfit_signature(outfit(*ids), [])          # noqa: E731
    assert len(sig(1, 2, 3)) == 4                                           # three slots + the rest
    assert outfits.clothes_difference(sig(1, 2, 3), sig(1, 2, 3)) == 0
    assert outfits.clothes_difference(sig(1, 2, 3), sig(1, 9, 3)) == 1
    assert outfits.clothes_difference(sig(1, 2, 3), sig(3, 2, 1)) == 2      # same items, other slots
    assert outfits.clothes_difference(sig(1, 2, 3), sig(7, 8, 9)) == 3


def test_signature_resolves_modded_ids_like_the_digest_does():
    assert (outfits.outfit_signature(_outfit(top_id=1), _INFOS)
            == outfits.outfit_signature(_outfit(top_id=1001), _INFOS))


# --- the matcher --------------------------------------------------------------------------------------

def _sig(clothes):
    """A signature; `clothes` is a string of slot letters, e.g. "ABC" is three clothes slots."""
    return tuple(f"{i}:{c}" for i, c in enumerate(clothes))


def test_matcher_allows_one_different_clothes_part():
    m = gc.fuzzy_matcher({Path("Alice.png"): [_sig("ABCD")]})
    assert m(_sig("ABCX")) == [("Alice", 1)]
    assert m(_sig("ABXY")) == []


def test_candidate_lookup_does_not_miss_matches():
    """Brute-force cross-check of the candidate lookup (shared common tokens)."""
    import random
    rng = random.Random(1)

    def random_sig():
        return _sig("".join(rng.choice("AAAB" if i == 0 else "ABC") for i in range(5)))

    chara = {Path(f"c{n:02d}.png"): [random_sig() for _ in range(3)] for n in range(25)}
    m = gc.fuzzy_matcher(chara)
    for _ in range(200):
        q = random_sig()
        expected = sorted(p.stem for p, sigs in chara.items()
                          if any(outfits.clothes_difference(q, s) <= 1 for s in sigs))
        assert sorted(n for n, _ in m(q)) == expected, q


def test_matcher_prefers_fewest_clothes_differences_then_filename():
    chara = {Path("Zed.png"): [_sig("AB")],
             Path("Bob.png"): [_sig("AC")],
             Path("Amy.png"): [_sig("AD")]}
    m = gc.fuzzy_matcher(chara)
    assert m(_sig("AB")) == [("Zed", 0), ("Amy", 1), ("Bob", 1)]


def test_matcher_uses_a_characters_closest_outfit():
    chara = {Path("Amy.png"): [_sig("AB"), _sig("AC")]}
    assert gc.fuzzy_matcher(chara)(_sig("AC")) == [("Amy", 0)]


# --- the task ------------------------------------------------------------------------------------------

def _task(chara_dir, coord_dir, sub=True, use_cache=True):
    cfg = {"UseCache": use_cache, "IncludeSubfolders": sub,
           "CharaDir": str(chara_dir), "CoordDir": str(coord_dir)}
    config = SimpleNamespace(group_coordinates=cfg, game_path={
        "charaFemale": chara_dir, "charaMale": chara_dir, "coordinate": coord_dir})
    return gc.GroupCoordinates(config, None)


def _run(tmp_path, chara_sigs, coord_sigs, sub=True):
    chara_dir, coord_dir = tmp_path / "chara", tmp_path / "coord"
    chara_dir.mkdir(exist_ok=True)
    coord_dir.mkdir(exist_ok=True)
    for n in coord_sigs:
        (coord_dir / n).parent.mkdir(parents=True, exist_ok=True)
        (coord_dir / n).write_bytes(b"png")
    with mock.patch.object(gc, "collect_chara_signatures",
                           return_value={chara_dir / n: s for n, s in chara_sigs.items()}), \
         mock.patch.object(gc, "build_coord_sig_cache",
                           return_value={str(coord_dir / n): s for n, s in coord_sigs.items()}), \
         mock.patch.object(gc, "default_coordinate_digests", return_value=frozenset()):
        _task(chara_dir, coord_dir, sub).run()
    return coord_dir


def test_one_clothes_part_may_differ(tmp_path):
    out = _run(tmp_path, {"Alice.png": [_sig("ABCD")]},
               {"exact.png": _sig("ABCD"), "one_part.png": _sig("ABCX"), "two_parts.png": _sig("ABXY"),
                "notcoord.png": None})
    for n in ("exact.png", "one_part.png"):
        assert (out / "Alice" / n).exists()
    for n in ("two_parts.png", "notcoord.png"):
        assert (out / n).exists()


def test_best_match_wins_over_filename_order(tmp_path):
    out = _run(tmp_path, {"Amy.png": [_sig("ABD")], "Zed.png": [_sig("ABC")]},
               {"c.png": _sig("ABC")})
    assert (out / "Zed" / "c.png").exists()


def test_coord_already_in_a_matching_folder_stays(tmp_path):
    out = _run(tmp_path, {"Amy.png": [_sig("ABC")], "Zed.png": [_sig("ABD")]},
               {"Zed/c.png": _sig("ABC")})
    assert (out / "Zed" / "c.png").exists()                    # Amy matches better, but it's already filed


def test_sig_cache_follows_moves(tmp_path):
    coord_dir = tmp_path / "coord"
    coord_dir.mkdir()
    old, new = str(coord_dir / "a.png"), str(coord_dir / "Alice" / "a.png")
    cache = coord_dir / gc.SIG_CACHE_FILE
    cache.write_text(json.dumps({"version": gc.SIG_CACHE_VERSION, "coord_dir": str(coord_dir),
                                 "files": {old: [1, 2]}, "sigs": {old: ["C"]}}))
    _run(tmp_path, {"Alice.png": [_sig("C")]}, {"a.png": _sig("C")}, )
    data = json.loads(cache.read_text())
    assert new in data["sigs"] and old not in data["sigs"] and new in data["files"]


# --- end to end with real coordinate files -------------------------------------------------------------

def _write_coord(path: Path, outfit: dict) -> None:
    from kkloader.KoikatuCharaData import CoordinateEntry
    entry = CoordinateEntry()
    entry.image = cf.png_bytes()
    entry.coordinate_name = b"coord"
    entry.data = {**outfit, "enableMakeup": False, "makeup": {}}
    path.parent.mkdir(parents=True, exist_ok=True)
    entry.save(str(path))


class _Block:
    def __init__(self, data):
        self.data = data


def _fake_chara(outfit_list, infos=()):
    return {"Coordinate": _Block(outfit_list), "KKEx": _Block({})}


def test_real_coordinate_files_end_to_end(tmp_path):
    coord_dir = tmp_path / "coord"
    base = _outfit(accessories=((5, 1), (6, 1), (7, 1)))
    _write_coord(coord_dir / "same.png", base)
    _write_coord(coord_dir / "one_swapped.png", _outfit(accessories=((5, 1), (6, 1), (9, 1))))
    _write_coord(coord_dir / "one_added.png", _outfit(accessories=((5, 1), (6, 1), (7, 1), (8, 1))))
    _write_coord(coord_dir / "reslotted.png", _outfit(accessories=((7, 1), (0, 120), (6, 1), (5, 1))))
    _write_coord(coord_dir / "two_off.png", _outfit(accessories=((5, 1), (9, 1), (10, 1))))
    _write_coord(coord_dir / "other_clothes.png", _outfit(top_id=2, accessories=((5, 1), (6, 1), (7, 1))))
    _write_coord(coord_dir / "other_clothes_and_acc.png", _outfit(top_id=2, accessories=((5, 1), (6, 1), (9, 1))))
    (coord_dir / "stray.png").write_bytes(cf.png_bytes())

    sigs = outfits.build_coord_sig_cache(coord_dir, use_cache=True)
    assert sigs[str(coord_dir / "stray.png")] is None
    assert sigs[str(coord_dir / "same.png")] == outfits.outfit_signature(base, [])

    chara_dir = tmp_path / "chara"
    chara_dir.mkdir()
    chara_sigs = {chara_dir / "Alice.png": outfits.chara_outfit_signatures(_fake_chara([base]))}
    with mock.patch.object(gc, "collect_chara_signatures", return_value=chara_sigs):
        _task(chara_dir, coord_dir).run()

    # one different clothes part (the top) still matches, whatever the accessories
    moved = sorted(p.name for p in (coord_dir / "Alice").iterdir())
    assert moved == ["one_added.png", "one_swapped.png", "other_clothes.png", "other_clothes_and_acc.png",
                     "reslotted.png", "same.png", "two_off.png"]
    assert (coord_dir / "stray.png").exists()

    # the signature cache followed the moves, so a second run re-parses nothing
    with mock.patch.object(outfits, "_coord_file_signature", side_effect=AssertionError("re-parsed")):
        again = outfits.build_coord_sig_cache(coord_dir, use_cache=True)
    assert str(coord_dir / "Alice" / "same.png") in again


# --- digests ignore serialisation noise (regression: a card whose coordinates never matched) ----------------

def _add_null_extended_data(obj):
    """What some cards carry: "ExtendedSaveData": null at every level of the outfit data."""
    if isinstance(obj, dict):
        obj["ExtendedSaveData"] = None
        for v in list(obj.values()):
            _add_null_extended_data(v)
    elif isinstance(obj, list):
        for v in obj:
            _add_null_extended_data(v)
    return obj


def _padded(outfit, slots=92):
    out = json.loads(json.dumps(outfit))
    out["accessory"]["parts"] += [{"type": 120, "id": 0, "parentKey": ""}] * (slots - len(out["accessory"]["parts"]))
    return out


def test_digest_ignores_null_extended_save_data_and_empty_slot_padding():
    base = _outfit(accessories=((5, 1), (0, 120), (6, 1)))
    digest = outfits.outfit_digest(base, [])
    assert outfits.outfit_digest(_add_null_extended_data(json.loads(json.dumps(base))), []) == digest
    assert outfits.outfit_digest(_padded(base), []) == digest
    assert outfits.outfit_digest(_add_null_extended_data(_padded(base)), []) == digest


def test_digest_still_sees_real_differences():
    base = _outfit(accessories=((5, 1), (6, 1)))
    with_extra = _padded(_outfit(accessories=((5, 1), (6, 1))))
    with_extra["accessory"]["parts"][50] = {"type": 121, "id": 9, "parentKey": ""}      # a real accessory far out
    kept = json.loads(json.dumps(base))
    kept["accessory"]["parts"].insert(0, {"type": 120, "id": 0, "parentKey": ""})       # empty slot *before* others
    real_ext = json.loads(json.dumps(base))
    real_ext["clothes"]["ExtendedSaveData"] = {"plugin": 1}                             # non-null data counts
    d = outfits.outfit_digest(base, [])
    assert len({d, outfits.outfit_digest(with_extra, []), outfits.outfit_digest(kept, []),
                outfits.outfit_digest(real_ext, [])}) == 4


def test_noise_does_not_change_signatures_either():
    base = _outfit(accessories=((5, 1), (6, 1)))
    assert outfits.outfit_signature(_add_null_extended_data(_padded(base)), []) == outfits.outfit_signature(base, [])


def test_colours_in_a_slot_with_nothing_worn_are_ignored():
    base = _outfit()
    base["clothes"]["parts"].append({"id": 0, "colorInfo": [{"baseColor": [1, 1, 1, 1]}], "hideOpt": [False]})
    leftover = json.loads(json.dumps(base))
    leftover["clothes"]["parts"][1]["colorInfo"] = [{"baseColor": [0.9, 0.5, 0.5, 1]}]
    worn = json.loads(json.dumps(base))
    worn["clothes"]["parts"][1]["id"] = 7                                    # same colour data, but now worn
    assert outfits.outfit_digest(base, []) == outfits.outfit_digest(leftover, [])
    assert outfits.outfit_signature(base, []) == outfits.outfit_signature(leftover, [])
    assert outfits.outfit_digest(base, []) != outfits.outfit_digest(worn, [])
    recoloured = json.loads(json.dumps(base))
    recoloured["clothes"]["parts"][0]["colorInfo"] = [{"baseColor": [0.1, 0.2, 0.3, 1]}]   # a worn item
    assert outfits.outfit_digest(base, []) != outfits.outfit_digest(recoloured, [])


def test_digest_ignores_leftovers_in_empty_accessory_slots():
    def outfit(*parts):
        return {"clothes": {"parts": []}, "accessory": {"parts": list(parts)}}

    worn = {"type": 122, "id": 5}
    empty = {"type": 120, "id": 0}
    leftover = {"type": 120, "id": 0, "color": [[0.1, 0.2, 0.3, 1.0]]}
    digest = outfits.outfit_digest(outfit(empty, worn), [])
    assert outfits.outfit_digest(outfit(leftover, worn), []) == digest
    assert outfits.outfit_digest(outfit(worn), []) != digest      # slot position still counts
