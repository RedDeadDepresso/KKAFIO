"""Prompt Language: which prompt Group / Rename Characters send, and how it follows the character index language."""

from kkafio.cards.chara import index_language, prompt_language as pl


def test_choices_are_detect_custom_and_every_language():
    assert pl.choices()[:2] == [pl.DETECT, pl.CUSTOM]
    assert set(pl.languages()) == set(index_language.available_languages())


def test_custom_and_unknown_use_the_prompt_option():
    assert pl.resolve("custom", "my prompt", pl.GROUP, "T", "ja_jp") == "my prompt"
    assert pl.resolve("nope", "my prompt", pl.RENAME, "T") == "my prompt"


def test_a_language_uses_its_builtin_prompt_and_ignores_the_option():
    for kind in (pl.GROUP, pl.RENAME):
        for code in pl.languages():
            prompt = pl.resolve(code, "my prompt", kind, "T", "ru_ru")
            assert prompt == pl.builtin(kind, code) and "my prompt" not in prompt
            assert prompt.endswith("JSON to fill in:\n")
    assert "Japanese" in pl.builtin(pl.GROUP, "ja_jp") and "hangul" in pl.builtin(pl.RENAME, "ko_kr")


def test_detect_is_the_default_and_follows_the_index_language():
    for setting in ("detect", ""):
        assert pl.resolve(setting, "x", pl.RENAME, "T", "ja_jp") == pl.builtin(pl.RENAME, "ja_jp")
    assert pl.resolve("detect", "x", pl.GROUP, "T", None) == pl.GROUP_DEFAULT_PROMPT


def test_index_language_defaults_to_english():
    assert "detect" not in index_language.choices()
    assert index_language.resolve("", "T") == "en_us"
    assert index_language.resolve("detect", "T") == "en_us"
    assert index_language.resolve("ru_ru", "T") == "ru_ru"
    assert index_language.resolve("no", "T") is None
