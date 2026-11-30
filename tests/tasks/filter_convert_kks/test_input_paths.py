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


# ---------------------------------------------------------------------------
# Archive rows (.zip / .rar / .7z)
# ---------------------------------------------------------------------------

class _FakeArchives:
    """Stands in for FileManager: 'extracting' an archive creates a folder named
    after it (like the real one) holding the cards in `contents`."""

    def __init__(self, contents):
        self.contents = contents
        self.extracted = []

    def find_archives(self, folder):
        return []

    def extract_archive(self, archive, task_config=None):
        archive = Path(archive)
        out = archive.with_name(archive.stem)
        if out.exists():
            return None
        out.mkdir()
        for name, data in self.contents.items():
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            (out / name).write_bytes(data)
        self.extracted.append(archive.name)
        return out


def _archive_task(rows, fm, **cfg):
    section = {"InputPaths": rows, "Convert": False, "KKAction": "Keep", "KKSAction": "Keep",
               "ExtractArchive": True, **cfg}
    return FilterConvertKKS(SimpleNamespace(filter_convert_kks=section), fm)


@pytest.mark.parametrize("ext", [".zip", ".rar", ".7z", ".7Z"])
def test_a_listed_archive_is_extracted_and_its_cards_sorted(tmp_path, ext):
    archive = tmp_path / f"pack{ext}"
    archive.write_bytes(b"not really an archive")
    fm = _FakeArchives({"kks.png": KKS_CARD, "sub/kk.png": KK_CARD})
    task = _archive_task([str(archive)], fm, Convert=True, KKAction="Move", KKSAction="Move")
    task.run()
    files = _files(tmp_path)
    assert fm.extracted == [archive.name]
    assert "pack/_KKS_card_/kks.png" in files
    assert {"pack/_KK_card_/KKS2KK_kks.png", "pack/_KK_card_/kk.png"} <= files
    assert archive.exists()                       # the archive itself is left alone


def test_an_archive_works_next_to_folders_and_files(library):
    archive = library / "pack.zip"
    archive.write_bytes(b"x")
    fm = _FakeArchives({"inner.png": KKS_CARD})
    _archive_task([str(library / "b"), str(archive), str(library / "a" / "kks1.png")], fm,
                  KKSAction="Move").run()
    files = _files(library)
    assert {"b/_KKS_card_/kks3.png", "pack/_KKS_card_/inner.png", "a/_KKS_card_/kks1.png"} <= files


def test_an_archive_with_extract_archives_off_is_skipped(library):
    archive = library / "pack.7z"
    archive.write_bytes(b"x")
    fm = _FakeArchives({"inner.png": KKS_CARD})
    with pytest.raises(InputError):               # nothing usable left
        _archive_task([str(archive)], fm, ExtractArchive=False, KKSAction="Move").run()
    assert fm.extracted == []


def test_extraction_only_run_with_just_an_archive(tmp_path):
    archive = tmp_path / "pack.rar"
    archive.write_bytes(b"x")
    fm = _FakeArchives({"kks.png": KKS_CARD})
    _archive_task([str(archive)], fm).run()       # Convert off, everything Keep
    assert fm.extracted == ["pack.rar"]
    assert _files(tmp_path) == {"pack.rar", "pack/kks.png"}


def test_an_archive_inside_a_listed_folder_is_left_to_the_folder_scan(library):
    archive = library / "a" / "pack.zip"
    archive.write_bytes(b"x")
    fm = _FakeArchives({})
    task = _archive_task([str(library / "a"), str(archive)], fm, KKSAction="Move")
    task.run()
    assert fm.extracted == []                     # the folder scan (find_archives) owns it
    assert task._totals["folders"] == 1


def test_an_already_extracted_archive_is_not_extracted_again(tmp_path):
    archive = tmp_path / "pack.zip"
    archive.write_bytes(b"x")
    (tmp_path / "pack").mkdir()
    fm = _FakeArchives({"kks.png": KKS_CARD})
    _archive_task([str(archive)], fm, KKSAction="Move").run()
    assert fm.extracted == [] and "pack/kks.png" not in _files(tmp_path)
