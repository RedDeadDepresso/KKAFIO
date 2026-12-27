"""Similar-asset matching (cards/similar_assets.py) on the extracted fields, and the dialog state
rules that keep it safe."""

from pathlib import Path

import conftest  # noqa: F401  (sandbox env must be set before kkafio is imported)

from kkafio.cards import similar_assets as K
from kkafio.dialogs.similar_cards import ReviewGroup, ReviewState


def _card(name, size=1, **data):
    return K.Card(Path(name), size, data)


def _chara(name, size, face_changes=0, sig=None):
    face = [1] * face_changes + [0] * (53 - face_changes)
    return _card(name, size, sex=1, face=face, body=[0] * 47, sig=sig or name)


def test_identical_and_similar_characters_are_reported_separately():
    cards = [_chara("a", 3, sig="x"), _chara("b", 2, sig="x"), _chara("c", 1, face_changes=20)]
    identical, similar = K.match_characters(cards)
    assert [[c.path.name for c in m.cards] for m in identical] == [["a", "b"]]
    (group,) = similar
    assert group.notes == (None, (100, 100), (62, 100))          # rounded down, against the largest
    assert group.percent == 87                                   # mean of every linking pair


def test_outfit_score_is_rescaled_and_needs_two_shared_items():
    assert int(K.outfit_score(6, 7) * 100) == 94
    one = _card("one", garments=[[0, 5]], accessories=0, hair=0)
    two = _card("two", garments=[[0, 5], [1, 6]], accessories=0, hair=0)
    assert K.match_outfits([one, two], 0.5) == []


def test_scenes_with_the_same_pose_always_link():
    a = _card("a", 10, phash=0, pose="p", chars=1, mods=[])
    b = _card("b", 4, phash=2**64 - 1, pose="p", chars=2, mods=[])
    (group,) = K.match_scenes([a, b])
    assert group.percent == 97 and K.reclaimable(group) == 4


def test_auto_select_stays_on_its_tab_and_skips_only_similar_groups():
    same = ReviewGroup("", "", (Path("a"), Path("b")), tab="character")
    similar = ReviewGroup("", "", (Path("a"), Path("c")), tab="character", auto=False)
    scene = ReviewGroup("", "", (Path("s"), Path("t")), tab="scene")
    state = ReviewState([same, similar, scene], lambda paths, keep: paths[-1])
    state.apply_keep("x", "character")
    assert state.selected == [[True, False], [True, False], [False, False]]   # "a" shows in both
    assert state.selected_paths() == [Path("a")] and state.selected_count() == 1
    state.undo_auto()
    assert state.selected_count() == 0
