"""Compress Card Textures: command line and original-deletion paths."""

from pathlib import Path
from unittest import mock

import card_factory as cf
from kkafio.tasks import compress_card_textures as cct


class _FakeProc:
    stdout = mock.Mock(readline=lambda: "")
    returncode = 0

    def wait(self):
        return 0


def _task(tmp_path: Path, delete_original=False, mode="auto", max_size=1024):
    cfg = mock.Mock()
    cfg.compress_card_textures = {
        "InputPaths": [str(tmp_path / "Downloads")],
        "KoiCardTexToolPath": str(tmp_path / "tool"),
        "Mode": mode,
        "MaxSize": max_size,
        "DeleteOriginalCards": delete_original,
    }
    (tmp_path / "Downloads").mkdir()
    (tmp_path / "tool").mkdir()
    (tmp_path / "tool" / cct.KOICARDTEXTOOL_EXE).write_bytes(b"")
    return cct.CompressCardTextures(cfg, None)


def _task_fresh(tmp_path: Path, max_size):
    cfg = mock.Mock()
    cfg.compress_card_textures = {"InputPaths": [str(tmp_path)], "KoiCardTexToolPath": str(tmp_path),
                                   "Mode": "auto", "MaxSize": max_size, "DeleteOriginalCards": False}
    (tmp_path / cct.KOICARDTEXTOOL_EXE).write_bytes(b"")
    return cct.CompressCardTextures(cfg, None)


def test_command_uses_zip_output_folder_and_suffix(tmp_path):
    task = _task(tmp_path)
    with mock.patch.object(cct, "popen_text", return_value=_FakeProc()) as popen:
        task.run()
    cmd = popen.call_args.args[0]
    assert cmd == [str(tmp_path / "tool" / cct.KOICARDTEXTOOL_EXE), "batch",
                   str(tmp_path / "Downloads"), f"{tmp_path / 'Downloads'}[zip]", "1024", "auto", "suffix=[zip]"]


def test_mode_and_max_size_are_passed_positionally(tmp_path):
    task = _task(tmp_path, mode="maintex", max_size="2048")
    with mock.patch.object(cct, "popen_text", return_value=_FakeProc()) as popen:
        task.run()
    cmd = popen.call_args.args[0]
    assert cmd == [str(tmp_path / "tool" / cct.KOICARDTEXTOOL_EXE), "batch",
                   str(tmp_path / "Downloads"), f"{tmp_path / 'Downloads'}[zip]",
                   "2048", "maintex", "suffix=[zip]"]


def test_max_size_zero_means_no_scaling(tmp_path):
    task = _task(tmp_path, max_size=0)
    with mock.patch.object(cct, "popen_text", return_value=_FakeProc()) as popen:
        task.run()
    assert popen.call_args.args[0][4] == "0"


def test_bad_max_size_is_rejected_before_anything_runs(tmp_path):
    import pytest
    from kkafio.core.errors import InputError
    for bad in (-1, "abc"):
        task = _task_fresh(tmp_path, bad)
        with mock.patch.object(cct, "popen_text") as popen, pytest.raises(InputError):
            task.run()
        popen.assert_not_called()


def test_unknown_mode_is_rejected_before_anything_runs(tmp_path):
    import pytest
    from kkafio.core.errors import InputError
    task = _task(tmp_path, mode="webp")
    with mock.patch.object(cct, "popen_text") as popen, pytest.raises(InputError):
        task.run()
    popen.assert_not_called()


def test_merge_moves_files_back_and_removes_output_folder(tmp_path):
    task = _task(tmp_path)
    inp, out = tmp_path / "Downloads", tmp_path / "Downloads[zip]"
    cf.write(out / "A[zip].png", b"a")
    cf.write(out / "sub" / "deep" / "B[zip].png", b"b")
    cf.write(out / cct.OUT_MARKER, b"")
    cf.write(inp / "A[zip].png", b"old")             # stale copy gets overwritten

    assert task._merge_output_into_input(inp, out) is True

    assert not out.exists()
    assert (inp / "A[zip].png").read_bytes() == b"a"
    assert (inp / "sub" / "deep" / "B[zip].png").read_bytes() == b"b"
    assert not (inp / cct.OUT_MARKER).exists()       # marker must never reach the input


def test_merge_keeps_output_folder_if_a_move_fails(tmp_path):
    task = _task(tmp_path)
    inp, out = tmp_path / "Downloads", tmp_path / "Downloads[zip]"
    cf.write(out / "A[zip].png", b"a")
    with mock.patch.object(cct.shutil, "move", side_effect=OSError("locked")):
        assert task._merge_output_into_input(inp, out) is False
    assert (out / "A[zip].png").exists()


def test_run_merges_then_deletes_originals_in_order(tmp_path):
    task = _task(tmp_path, delete_original=True)
    inp, out = tmp_path / "Downloads", tmp_path / "Downloads[zip]"
    small = cf.chara_card(["a"])
    cf.write(inp / "sub" / "Card.png", small + b"x" * 500)
    cf.write(out / "sub" / "Card[zip].png", small)
    cf.write(out / cct.OUT_MARKER, b"")

    trashed = []
    with mock.patch.object(cct, "popen_text", return_value=_FakeProc()), \
         mock.patch.object(cct, "send2trash", lambda p: trashed.append(Path(p))):
        task.run()

    assert not out.exists()
    assert (inp / "sub" / "Card[zip].png").exists()
    assert trashed == [inp / "sub" / "Card.png"]


def test_delete_originals_off_keeps_originals(tmp_path):
    task = _task(tmp_path, delete_original=False)
    inp, out = tmp_path / "Downloads", tmp_path / "Downloads[zip]"
    small = cf.chara_card(["a"])
    cf.write(inp / "Card.png", small + b"x" * 500)
    cf.write(out / "Card[zip].png", small)
    trashed = []
    with mock.patch.object(cct, "popen_text", return_value=_FakeProc()), \
         mock.patch.object(cct, "send2trash", lambda p: trashed.append(Path(p))):
        task.run()
    assert trashed == []
    assert (inp / "Card.png").exists() and (inp / "Card[zip].png").exists()


def test_existing_zip_cards_are_set_aside_while_the_tool_runs_and_restored_after(tmp_path):
    task = _task(tmp_path)
    inp = tmp_path / "Downloads"
    cf.write(inp / "Old[zip].png", b"old")
    cf.write(inp / "sub" / "Deep[zip].png", b"deep")
    cf.write(inp / "Plain.png", b"plain")
    seen = {}

    def tool(cmd, **kw):
        seen["during"] = sorted(p.relative_to(inp).as_posix() for p in inp.rglob("*") if p.is_file())
        return _FakeProc()

    with mock.patch.object(cct, "popen_text", side_effect=tool):
        task.run()

    assert seen["during"] == ["Old[zip].png.bak", "Plain.png", "sub/Deep[zip].png.bak"]
    assert (inp / "Old[zip].png").read_bytes() == b"old"
    assert (inp / "sub" / "Deep[zip].png").read_bytes() == b"deep"
    assert not list(inp.rglob("*.bak"))


def test_zip_cards_are_restored_even_when_the_tool_fails(tmp_path):
    task = _task(tmp_path)
    inp = tmp_path / "Downloads"
    cf.write(inp / "Old[zip].png", b"old")

    class Failing(_FakeProc):
        returncode = 2

    with mock.patch.object(cct, "popen_text", return_value=Failing()):
        try:
            task.run()
            raise AssertionError("expected the task to fail")
        except cct.TaskFailedError:
            pass
    assert (inp / "Old[zip].png").read_bytes() == b"old" and not list(inp.rglob("*.bak"))


def test_a_fresh_compressed_copy_replaces_the_set_aside_one(tmp_path):
    task = _task(tmp_path)
    inp, out = tmp_path / "Downloads", tmp_path / "Downloads[zip]"
    cf.write(inp / "A[zip].png", b"stale")
    cf.write(out / "A[zip].png", b"fresh")
    with mock.patch.object(cct, "popen_text", return_value=_FakeProc()):
        task.run()
    assert (inp / "A[zip].png").read_bytes() == b"fresh" and not list(inp.rglob("*.bak"))


def test_original_is_deleted_even_if_the_compressed_card_is_not_smaller(tmp_path):
    task = _task(tmp_path, delete_original=True)
    inp = tmp_path / "Downloads"
    card = cf.chara_card(["a"])
    cf.write(inp / "Card.png", card)
    cf.write(inp / "Card[zip].png", card + b"x" * 500)               # bigger than the original
    trashed = []
    with mock.patch.object(cct, "send2trash", lambda p: trashed.append(Path(p))):
        task._delete_originals(inp)
    assert trashed == [inp / "Card.png"]


def test_original_is_kept_when_the_compressed_card_is_invalid(tmp_path):
    task = _task(tmp_path, delete_original=True)
    inp = tmp_path / "Downloads"
    cf.write(inp / "Card.png", cf.chara_card(["a"]))
    cf.write(inp / "Card[zip].png", b"truncated")
    trashed = []
    with mock.patch.object(cct, "send2trash", lambda p: trashed.append(Path(p))):
        task._delete_originals(inp)
    assert trashed == []


def test_an_old_1x_install_does_not_count_as_the_tool(tmp_path):
    (tmp_path / "KoiCardTexTool.exe").write_bytes(b"")
    task = _task_rows(tmp_path, [])
    assert task._find_exe(tmp_path) == tmp_path / "tool" / cct.KOICARDTEXTOOL_EXE
    (tmp_path / "tool" / cct.KOICARDTEXTOOL_EXE).unlink()
    assert task._find_exe(tmp_path) is None


def _releases(*versions):
    return [{"assets": [{"name": f"KoiCardTexTool-{v}-win-x64{s}.zip", "digest": "sha256:AB",
                         "browser_download_url": f"url-{v}{s}"} for s in ("", "-lite")]}
            for v in versions]


def test_latest_release_picks_the_newest_2x_standard_package():
    import httpx
    response = mock.Mock(json=lambda: _releases("3.0.0", "2.2.0", "2.10.1", "1.2.0"))
    with mock.patch.object(httpx.Client, "get", return_value=response):
        assert cct.CompressCardTextures._latest_release() == ("url-2.10.1", "ab")


def test_latest_release_falls_back_to_the_pinned_one():
    import httpx
    with mock.patch.object(httpx.Client, "get", side_effect=httpx.ConnectError("offline")):
        assert cct.CompressCardTextures._latest_release() == (
            cct.KOICARDTEXTOOL_URL, cct.KOICARDTEXTOOL_SHA256)


# --- single-file rows (`compress <in> <out> [max_size] [mode]`) and the list ----------------------

def _task_rows(tmp_path: Path, rows, delete_original=False, mode="auto", max_size=1024):
    cfg = mock.Mock()
    cfg.compress_card_textures = {
        "InputPaths": [str(r) for r in rows], "KoiCardTexToolPath": str(tmp_path / "tool"),
        "Mode": mode, "MaxSize": max_size, "DeleteOriginalCards": delete_original,
    }
    (tmp_path / "tool").mkdir(exist_ok=True)
    (tmp_path / "tool" / cct.KOICARDTEXTOOL_EXE).write_bytes(b"")
    return cct.CompressCardTextures(cfg, None)


def test_single_file_uses_the_compress_command(tmp_path):
    card = tmp_path / "in.png"
    cf.write(card, b"x")
    task = _task_rows(tmp_path, [card], mode="png", max_size=2048)
    with mock.patch.object(cct, "popen_text", return_value=_FakeProc()) as popen:
        task.run()
    assert popen.call_count == 1
    assert popen.call_args.args[0] == [str(tmp_path / "tool" / cct.KOICARDTEXTOOL_EXE), "compress",
                                       str(card), str(tmp_path / "in[zip].png"), "2048", "png"]


def test_folders_and_files_are_each_processed_in_order(tmp_path):
    folder, other = tmp_path / "Downloads", tmp_path / "other"
    folder.mkdir(), other.mkdir()
    one = other / "one.png"
    cf.write(one, b"x")
    task = _task_rows(tmp_path, [folder, one])
    with mock.patch.object(cct, "popen_text", return_value=_FakeProc()) as popen:
        task.run()
    assert [c.args[0][1] for c in popen.call_args_list] == ["batch", "compress"]


def test_file_inside_a_listed_folder_is_left_to_the_folder_scan(tmp_path):
    folder = tmp_path / "Downloads"
    inner = folder / "sub" / "one.png"
    cf.write(inner, b"x")
    task = _task_rows(tmp_path, [folder, inner, folder / "sub"])
    folders, files = task._resolve_inputs()
    assert folders == [folder] and files == []


def test_duplicates_zip_cards_and_other_files_are_skipped(tmp_path):
    card, zipped, text = tmp_path / "a.png", tmp_path / "b[zip].png", tmp_path / "c.txt"
    for f in (card, zipped, text):
        cf.write(f, b"x")
    task = _task_rows(tmp_path, [card, card, zipped, text])
    assert task._resolve_inputs() == ([], [card])


def test_nothing_usable_or_missing_path_is_an_input_error(tmp_path):
    import pytest
    from kkafio.core.errors import InputError
    text = tmp_path / "c.txt"
    cf.write(text, b"x")
    for rows in ([], [text], [tmp_path / "missing"]):
        with pytest.raises(InputError):
            _task_rows(tmp_path, rows)._resolve_inputs()


def test_single_file_original_is_binned_only_after_a_valid_compressed_copy(tmp_path):
    card = tmp_path / "Card.png"
    small = cf.chara_card(["a"])
    cf.write(card, small + b"x" * 500)

    class Writes(_FakeProc):
        pass

    def tool(cmd, **kw):
        Path(cmd[3]).write_bytes(small)
        return Writes()

    trashed = []
    task = _task_rows(tmp_path, [card], delete_original=True)
    with mock.patch.object(cct, "popen_text", side_effect=tool), \
         mock.patch.object(cct, "send2trash", lambda p: trashed.append(Path(p))):
        task.run()
    assert trashed == [card] and (tmp_path / "Card[zip].png").read_bytes() == small


def test_single_file_original_is_kept_when_the_tool_fails(tmp_path):
    card = tmp_path / "Card.png"
    cf.write(card, cf.chara_card(["a"]))

    class Failing(_FakeProc):
        returncode = 1

    def tool(cmd, **kw):
        Path(cmd[3]).write_bytes(b"truncated")
        return Failing()

    trashed = []
    task = _task_rows(tmp_path, [card], delete_original=True)
    with mock.patch.object(cct, "popen_text", side_effect=tool), \
         mock.patch.object(cct, "send2trash", lambda p: trashed.append(Path(p))):
        task.run()
    assert trashed == [] and not (tmp_path / "Card[zip].png").exists()
