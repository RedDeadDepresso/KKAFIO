"""The LLM dialog asked in batches."""

import json
from unittest import mock

from kkafio.dialogs import llm


def _ask(replies, size, count=5):
    shown = []

    def dialog(title, text):
        shown.append(list(json.loads(text.split("GO\n")[1])))
        return replies.pop(0)

    applied = []
    with mock.patch.object(llm, "llm_dialog", dialog):
        answered = llm.ask_in_batches("T", "title", "GO", json.dumps({str(i): "" for i in range(count)}),
                                      size, lambda data: applied.append((len(shown), data)))
    return (applied if answered else None), shown


def test_batches_cover_everything_and_zero_means_one_dialog():
    out, shown = _ask(['{"0": "a"}', '```json\n{"2": "b"}\n```', '{"4": "c"}'], 2)
    assert shown == [["0", "1"], ["2", "3"], ["4"]] and out == [(1, {"0": "a"}), (2, {"2": "b"}), (3, {"4": "c"})]   # applied between dialogs
    assert _ask(["{}"], 0)[1] == [["0", "1", "2", "3", "4"]]


def test_a_bad_reply_repeats_the_batch():
    out, shown = _ask(['{"0": "a"', '{"0": "a"}'], 0, count=1)
    assert shown == [["0"], ["0"]] and out == [(2, {"0": "a"})]


def test_cancel_keeps_what_was_answered():
    assert _ask(['{"0": "a"}', ""], 2)[0] == [(1, {"0": "a"})]
    assert _ask([""], 2)[0] is None
