"""Remote manifest reading (the Telegram chat search checks a candidate's GUID before downloading)."""

import asyncio
import io
import os
import zipfile

import pytest

from kkafio.services.mod_sources.telegram.remote_manifest import (
    BLOCK,
    ManifestError,
    TelegramRanger,
    parse_manifest,
    read_manifest,
)

GUID = "com.example.testmod"


def _manifest(guid=GUID, version="1.2.3", extra="") -> bytes:
    return (f'<?xml version="1.0" encoding="utf-8"?><manifest><guid>{guid}</guid>'
            f"<version>{version}</version>{extra}</manifest>").encode()


def _zip(files: dict[str, bytes], method=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _ranger(blob: bytes) -> tuple[TelegramRanger, list[int]]:
    fetched: list[int] = []

    async def fetch(block: int) -> bytes:
        fetched.append(block)
        return blob[block * BLOCK:(block + 1) * BLOCK]

    return TelegramRanger(len(blob), fetch), fetched


def _read(blob: bytes):
    r, fetched = _ranger(blob)
    return asyncio.run(read_manifest(r)), fetched


@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED])
def test_small_zipmod(method):
    info, _ = _read(_zip({"manifest.xml": _manifest(), "abdata/x.unity3d": b"x" * 500}, method))
    assert (info.guid, info.version) == (GUID, "1.2.3")


def test_big_zipmod_reads_only_a_few_blocks():
    payload = os.urandom(6 * 1024 * 1024)            # incompressible: ~6 MiB archive
    blob = _zip({"abdata/big.unity3d": payload, "manifest.xml": _manifest()})
    info, fetched = _read(blob)
    assert info.guid == GUID
    assert len(set(fetched)) < 6                     # nowhere near the ~48 blocks of the file


def test_manifest_first_and_big_central_directory():
    files = {"manifest.xml": _manifest()}
    files.update({f"abdata/{'d' * 80}/{i}.png": b"." for i in range(2500)})   # central dir > 128 KiB
    info, _ = _read(_zip(files))
    assert info.guid == GUID


def test_utf16_manifest():
    raw = _manifest().decode().replace("utf-8", "utf-16").encode("utf-16")
    info, _ = _read(_zip({"manifest.xml": raw}))
    assert info.guid == GUID


def test_not_a_mod_is_definitive():
    with pytest.raises(ManifestError) as e:
        _read(_zip({"readme.txt": b"hi"}))
    assert e.value.definitive


def test_garbage_is_definitive():
    with pytest.raises(ManifestError) as e:
        _read(b"this is not a zip" * 100)
    assert e.value.definitive


def test_no_guid_is_definitive():
    with pytest.raises(ManifestError) as e:
        _read(_zip({"manifest.xml": b"<manifest><name>x</name></manifest>"}))
    assert e.value.definitive


def test_unsupported_compression_is_not_definitive():
    import bz2
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_BZIP2) as z:
        z.writestr("manifest.xml", _manifest())
    with pytest.raises(ManifestError) as e:
        _read(buf.getvalue())
    assert not e.value.definitive


def test_parse_manifest_is_case_and_namespace_tolerant():
    info = parse_manifest(b"\xef\xbb\xbf<Manifest xmlns='n'><GUID> a.b </GUID><Version>2</Version></Manifest>")
    assert (info.guid, info.version) == ("a.b", "2")


# ---------------------------------------------------------------------------
# search_chat_links_and_download: only a manifest-verified candidate is downloaded
# ---------------------------------------------------------------------------

class _Attr:
    def __init__(self, name): self.file_name = name


class _Doc:
    def __init__(self, doc_id, name, size): self.id, self.size, self.attributes = doc_id, size, [_Attr(name)]


class _Msg:
    def __init__(self, mid, name, data: bytes):
        self.id, self.data, self.document = mid, data, _Doc(mid, name, len(data))


class _Client:
    def __init__(self): self.downloaded: list[str] = []

    async def download_media(self, message, file, progress_callback=None):
        self.downloaded.append(message.document.attributes[0].file_name)
        open(file, "wb").write(message.data)


def test_chat_search_downloads_only_the_manifest_match(tmp_path, monkeypatch):
    from kkafio.services.mod_sources.telegram import mods

    mods._manifest_memo.clear()
    wrong = _Msg(1, "wrong.zipmod", _zip({"manifest.xml": _manifest("other.mod")}))
    notmod = _Msg(2, "stuff.zip", _zip({"readme.txt": b"hi"}))
    right = _Msg(3, "right.zip", _zip({"manifest.xml": _manifest()}))   # a plain .zip mod
    client = _Client()

    async def fake_search(*a, **k):
        return object(), [wrong, notmod, right]

    async def fake_probe(client, peer, message, retry):
        return await read_manifest(_ranger(message.data)[0])

    monkeypatch.setattr(mods, "_search_chat_for_zipmod", fake_search)
    monkeypatch.setattr(mods, "probe_message_manifest", fake_probe)

    guid_map: dict[str, str] = {}
    found, result = asyncio.run(mods.search_chat_links_and_download(
        GUID, [("@chat", None)], tmp_path, {}, guid_map, client))

    assert (found, result) == (True, True)
    assert client.downloaded == ["right.zip"]            # the other two were never downloaded
    assert guid_map[GUID] == str(tmp_path / "right.zip")


def test_unreadable_manifest_is_never_downloaded(tmp_path, monkeypatch):
    from kkafio.services.mod_sources.telegram import mods

    mods._manifest_memo.clear()
    msg = _Msg(9, "odd.zipmod", _zip({"manifest.xml": _manifest()}))
    client = _Client()

    async def fake_search(*a, **k):
        return object(), [msg]

    async def fake_probe(client, peer, message, retry):
        raise ManifestError("ZIP64 is not supported", definitive=False)

    monkeypatch.setattr(mods, "_search_chat_for_zipmod", fake_search)
    monkeypatch.setattr(mods, "probe_message_manifest", fake_probe)

    found, result = asyncio.run(mods.search_chat_links_and_download(
        GUID, [("@chat", None)], tmp_path, {}, {}, client))
    assert (found, result) == (True, False)
    assert client.downloaded == []
