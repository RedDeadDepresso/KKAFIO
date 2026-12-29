"""key_norm: cleaning noisy name fields, spelling variants, franchise prior, key collapsing."""
import json

from kkafio.cards.chara import key_norm as kn
from kkafio.tasks import group_chara


def k(last="", first="", nick="", hair="light brown"):
    return f"{last} | {first} | {nick} | Pure Heart | {hair} hair"


def test_clean_strips_tags():
    assert kn.clean_field("Ltsuki_夕月Re.") == "夕月"
    assert kn.clean_field("アグネスタキオン KKUTS") == "アグネスタキオン"
    assert kn.clean_field("swimsuit) ( 星野") == "星野"
    assert kn.clean_field("Marnie V2.5") == "Marnie"


def test_signature_order_and_noise_insensitive():
    assert kn.signature(k("Pendragon", "Artoria")) == kn.signature(k("Artoria", "Pendragon"))
    assert kn.signature(k("", "アグネスタキオン KKUTS")) == kn.signature(k("アグネスタキオン"))


def test_collapse_multiword_ignores_hair_mono_does_not():
    a, b = k("Haruno", "Chika", hair="brown"), k("Haruno", "Chika", hair="grey")
    r1, r2 = k("", "Rosa", hair="brown"), k("", "Rosa", hair="platinum")
    _, members = kn.collapse_keys([a, b, r1, r2])
    assert len(members) == 3 and set(members[a]) == {a, b}


def test_expand_response():
    a, b = k("Haruno", "Chika", hair="brown"), k("Haruno", "Chika", hair="grey")
    _, members = kn.collapse_keys([a, b])
    out = kn.expand_response({a: "X"}, members)
    assert out[a] == out[b] == "X"


def test_variants_swap_and_spelling():
    v = kn.name_variants(k("Kyrielight", "Mashu"))
    assert any("Mash" in x.split(" | ")[0] + x.split(" | ")[1] and "Mashu" not in x for x in v)


def test_variants_split_mixed_script():
    assert any(x.startswith(" | 时崎狂三") for x in kn.name_variants(k("Tokisaki", "Kurumi 时崎狂三")))


def test_franchise_prior():
    assert "arknights" in kn.franchise_prior("明日方舟 | 克洛丝 |  | x | y")
    assert "umamusume" in kn.franchise_prior(" | ダイイチルビー KKUTS |  | x | y")


def test_group_chara_collapse_roundtrip():
    a, b = k("Haruno", "Chika", hair="brown"), k("Haruno", "Chika", hair="grey")
    js, members = group_chara.collapse_for_llm(json.dumps({a: "", b: ""}))
    assert list(json.loads(js)) == [a]
    resp = group_chara.expand_llm_response(json.dumps({a: "Series"}), members)
    assert json.loads(resp) == {a: "Series", b: "Series"}
    assert group_chara.expand_llm_response("not json", members) == "not json"


def test_vowel_length_variants():
    assert "hyuuga" in kn._vowel_forms("Hyuga")
    assert "ukyou" in kn._vowel_forms("Ukyo")
    assert "yuuhi" in kn._vowel_forms("Yūhi")
    assert kn._vowel_forms("Rin") == []


def test_name_alias_and_variants_reach_long_vowel_form():
    v = kn.name_variants(k("Tendo", "Nabiki"))
    low = [x.casefold() for x in v]
    assert any(x.startswith("tendou | nabiki") or x.startswith("nabiki | tendou") for x in low)
    assert any("Illyasviel von Einzbern" in x for x in kn.name_variants(k("Einzbern", "Illyasviel")))


def test_collapse_with_nick_keeps_distinct_nicknames_apart():
    a = k("Haruno", "Chika", "Chikarin", hair="brown")
    b = k("Haruno", "Chika", "Danchou", hair="grey")
    c = k("Haruno", "Chika", "ちかりん", hair="grey")
    _, plain = kn.collapse_keys([a, b, c])
    _, with_nick = kn.collapse_keys([a, b, c], include_nick=True)
    assert len(plain) == 1
    assert len(with_nick) == 2 and set(with_nick[a]) == {a, c}      # junk nickname ignored


def test_rename_collapse_roundtrip_and_birthdays():
    from kkafio.tasks import rename_chara
    a = k("Ltsuki_夕月", "", "Ltsuki_夕月", hair="brown")
    b = k("Ltsuki_夕月Re.", "", "Ltsuki_夕月Re.", hair="brown")   # a one-word name merges only on equal hair
    births = {a: {(1, 2)}, b: {(3, 4)}}
    js, members = rename_chara.collapse_for_llm(json.dumps({a: {"lastname": ""}, b: {"lastname": ""}}), births)
    assert list(json.loads(js)) == [a] and births[a] == {(1, 2), (3, 4)}
    out = json.loads(kn.expand_json("```json\n" + json.dumps({a: {"lastname": "Yuzuki"}}) + "\n```", members))
    assert out[a] == out[b] == {"lastname": "Yuzuki"}


def test_clean_strips_glued_tags():
    for raw, want in [("Nikkeアリス", "アリス"), ("ALC綾波", "綾波"), ("清姫S2", "清姫"), ("初音ミクMMJ", "初音ミク"),
                      ("P5RJustine", "Justine"), ("ソフィーDXver.", "ソフィー"), ("Veronica", "Veronica")]:
        assert kn.clean_field(raw) == want, raw
