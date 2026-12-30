"""Use Custom Prompt: which prompt Group / Rename Characters send, and how it follows the output language."""

from kkafio.cards.chara import output_language, prompt_language as pl


def test_every_output_language_has_a_builtin_prompt():
    assert set(pl.languages()) == set(output_language.available_languages())


def test_custom_uses_the_prompt_option():
    assert pl.resolve(True, "my prompt", pl.GROUP, "T", "ja_jp") == "my prompt"


def test_off_uses_the_builtin_prompt_of_the_output_language():
    for kind in (pl.GROUP, pl.RENAME):
        for code in pl.languages():
            prompt = pl.resolve(False, "my prompt", kind, "T", code)
            assert prompt == pl.builtin(kind, code) and prompt.endswith("JSON to fill in:\n")
    assert pl.resolve(False, "x", pl.GROUP, "T", None) == pl.GROUP_DEFAULT_PROMPT


def test_output_language_defaults_to_english():
    assert not {"detect", "no"} & set(output_language.choices())
    assert output_language.resolve("", "T") == "en_us"
    assert output_language.resolve("detect", "T") == "en_us"
    assert output_language.resolve("ru_ru", "T") == "ru_ru"
    assert output_language.resolve("no", "T") == "en_us"
