"""Filter & Convert KKS: the InputPaths rows - folders and single PNG files."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import kkafio.tasks.filter_convert_kks as fck
from kkafio.core.errors import InputError
from kkafio.tasks.filter_convert_kks import FilterConvertKKS

from card_factory import png_bytes

KK_CARD = png_bytes() + b"\x12\xe3\x80\x90KoiKatuChara"
KKS_CARD = png_bytes() + b"\x15\xe3\x80\x90KoiKatuCharaSun" + b"Parameter\xa7version\xa50.0.6\xa3sex"


class _NoArchives:
    def find_archives(self, folder):
        return []

    def extract_archive(self, *args, **kwargs):
        return None


def _task(rows, **cfg):
    section = {"InputPaths": rows, "Convert": False, "KKAction": "Keep", "KKSAction": "Keep",
               "ExtractArchive": False, **cfg}
    return FilterConvertKKS(SimpleNamespace(filter_convert_kks=section), _NoArchives())


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def library(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b" / "sub").mkdir(parents=True)
    (tmp_path / "a" / "kks1.png").write_bytes(KKS_CARD)
    (tmp_path / "a" / "kks2.png").write_bytes(KKS_CARD)
    (tmp_path / "a" / "kk1.png").write_bytes(KK_CARD)
    (tmp_path / "b" / "sub" / "kks3.png").write_bytes(KKS_CARD)
    (tmp_path / "b" / "kk2.png").write_bytes(KK_CARD)
    (tmp_path / "b" / "notes.txt").write_text("not a card")
    return tmp_path


def test_a_single_file_is_converted_and_sorted_next_to_itself(library):
    one = library / "a" / "kks1.png"
    _task([str(one)], Convert=True, KKAction="Move", KKSAction="Move").run()
    files = _files(library)
    assert "a/_KKS_card_/kks1.png" in files
    assert "a/_KK_card_/KKS2KK_kks1.png" in files
    converted = (library / "a" / "_KK_card_" / "KKS2KK_kks1.png").read_bytes()
    assert b"KoiKatuCharaSun" not in converted


def test_only_the_listed_file_is_touched(library):
    before = _files(library)
    _task([str(library / "a" / "kks1.png")], KKSAction="Move").run()
    # kks2.png and kk1.png sit in the same folder but were not listed
    assert {"a/kks2.png", "a/kk1.png"} <= _files(library)
    assert _files(library) == (before - {"a/kks1.png"}) | {"a/_KKS_card_/kks1.png"}


def test_folders_and_files_in_one_list(library):
    task = _task([str(library / "b"), str(library / "a" / "kks1.png")],
                 Convert=True, KKAction="Move", KKSAction="Move")
    task.run()
    files = _files(library)
    assert {"b/_KKS_card_/kks3.png", "b/_KK_card_/kk2.png", "b/_KK_card_/KKS2KK_kks3.png"} <= files
    assert "a/_KKS_card_/kks1.png" in files and "a/kks2.png" in files
    assert task._totals["folders"] == 1 and task._totals["files"] == 1


def test_a_single_file_can_be_sent_to_the_recycle_bin(library, monkeypatch):
    trashed = []
    monkeypatch.setattr(fck, "send2trash", lambda p: (trashed.append(p), Path(p).unlink()))
    _task([str(library / "a" / "kks2.png")], KKSAction="Delete").run()
    assert len(trashed) == 1 and not (library / "a" / "kks2.png").exists()
    assert (library / "a" / "kks1.png").exists()


def test_every_row_is_checked_before_anything_is_touched(library, monkeypatch):
    monkeypatch.setattr(fck, "send2trash", lambda p: pytest.fail("nothing may be deleted"))
    rows = [str(library / "a" / "kks1.png"), str(library / "missing.png")]
    with pytest.raises(InputError):
        _task(rows, KKSAction="Delete").run()
    assert (library / "a" / "kks1.png").exists()


@pytest.mark.parametrize("rows", [[], ["", "  "]])
def test_an_empty_list_is_an_error(rows):
    with pytest.raises(InputError):
        _task(rows).run()


def test_other_file_types_are_skipped(library):
    notes = str(library / "b" / "notes.txt")
    with pytest.raises(InputError):                  # nothing usable left
        _task([notes], KKSAction="Move").run()
    _task([notes, str(library / "a" / "kks1.png")], KKSAction="Move").run()
    assert "a/_KKS_card_/kks1.png" in _files(library)


def test_a_file_inside_a_listed_folder_is_left_to_the_folder_scan(library):
    task = _task([str(library / "a"), str(library / "a" / "kks1.png"), str(library / "a")],
                 KKSAction="Move")
    task.run()
    files = _files(library)
    assert "a/_KKS_card_/kks1.png" in files
    assert not any("_KKS_card_/_KKS_card_" in f for f in files)
    assert task._totals["folders"] == 1 and task._totals["files"] == 0


def test_a_file_picked_from_an_output_folder_is_not_nested_deeper(library):
    done = library / "a" / "_KK_card_"
    done.mkdir()
    (done / "old.png").write_bytes(KK_CARD)
    _task([str(done / "old.png")], KKAction="Move").run()
    assert "a/_KK_card_/old.png" in _files(library)
    assert not any("_KK_card_/_KK_card_" in f for f in _files(library))


def test_only_files_and_nothing_to_do_changes_nothing(library):
    before = _files(library)
    _task([str(library / "a" / "kks1.png")]).run()           # Convert off, everything Keep
    assert _files(library) == before


def test_a_lone_string_row_is_accepted():
    assert _task("D:/cards").input_paths == ["D:/cards"]
