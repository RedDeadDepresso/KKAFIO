"""Reading a zipmod's GUID straight from a Telegram message, without downloading the file.

A port of the manifest reader of kk-mod-scraper (scrapers/modpack.go ``readManifest`` and the
Telegram ranger in scrapers/telegram_chats.go). A zip keeps its table of contents at the end of
the file, so the GUID is found with a few small ``upload.getFile`` requests:

  1. the tail of the file (the zip's end-of-central-directory record + central directory),
  2. the local header and the compressed bytes of ``manifest.xml`` (a few KB, never the archive).

``upload.getFile`` only accepts offsets and limits that are multiples of 4 KiB, a limit that
divides 1 MiB, and a range inside one 1 MiB window; reading aligned 128 KiB blocks satisfies all
three. Blocks are kept for the life of one probe, so the overlapping reads cost one request per
block.
"""

import re
import struct
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Awaitable, Callable
from typing import NamedTuple

from kkafio.core.logger import logger


BLOCK = 128 * 1024          # aligned block size of every upload.getFile request
TAIL = 128 * 1024           # the zip's EOCD record is within the last 64 KiB + 22 bytes
MAX_MANIFEST_SIZE = 8 * 1024 * 1024


class ManifestInfo(NamedTuple):
    guid: str
    version: str


class ManifestError(Exception):
    """The manifest of a remote zip could not be read.

    `definitive` is True when the file itself is not a usable zipmod (no manifest.xml in the
    root, no GUID, encrypted, unreadable XML, ...): retrying or downloading it won't help.
    False means "couldn't tell" (ZIP64, an unsupported compression method, ...): the caller
    may still download the file and look inside it with the regular zip reader.
    """

    def __init__(self, message: str, definitive: bool = True):
        super().__init__(message)
        self.definitive = definitive


# ---------------------------------------------------------------------------
# Block-aligned random access to a Telegram document
# ---------------------------------------------------------------------------

# fetch(block_index) -> bytes of that block (fewer than BLOCK for the file's last block)
BlockFetcher = Callable[[int], Awaitable[bytes]]


class TelegramRanger:
    """Random access (tail / byte ranges) over a remote file made of BLOCK-sized blocks."""

    def __init__(self, size: int, fetch: BlockFetcher):
        self.size = size
        self._fetch = fetch
        self._cache: dict[int, bytes] = {}
        self.requests = 0       # how many blocks were really fetched (for the log)

    async def _block(self, index: int) -> bytes:
        data = self._cache.get(index)
        if data is not None:
            return data
        data = await self._fetch(index)
        self.requests += 1
        want = min(BLOCK, self.size - index * BLOCK)
        if len(data) < want:
            raise OSError(f"Telegram returned {len(data)} bytes for a {want}-byte block")
        self._cache[index] = data
        return data

    async def range(self, start: int, end: int) -> bytes:
        """Bytes start..end inclusive (end is clamped to the end of the file)."""
        if start < 0 or start > end:
            raise ValueError(f"invalid range {start}-{end}")
        if start >= self.size:
            raise ValueError(f"range {start}-{end} is past the end of the {self.size}-byte file")
        end = min(end, self.size - 1)
        out = bytearray()
        for b in range(start // BLOCK, end // BLOCK + 1):
            data = await self._block(b)
            base = b * BLOCK
            lo = max(start - base, 0)
            hi = min(end - base + 1, len(data))
            out += data[lo:hi]
        return bytes(out)

    async def suffix(self, length: int) -> tuple[bytes, int, int]:
        """(last bytes of the file — at most TAIL —, total size, offset they start at)."""
        length = min(length, TAIL, self.size)
        start = self.size - length
        return await self.range(start, self.size - 1), self.size, start


# ---------------------------------------------------------------------------
# manifest.xml
# ---------------------------------------------------------------------------

def _decode_xml(raw: bytes) -> str:
    """UTF-16 (some mod makers save manifest.xml that way) or UTF-8, BOM stripped."""
    if raw[:2] == b"\xff\xfe":
        return raw[2:].decode("utf-16-le", errors="replace")
    if raw[:2] == b"\xfe\xff":
        return raw[2:].decode("utf-16-be", errors="replace")
    if raw[:2] == b"<\x00":
        return raw.decode("utf-16-le", errors="replace")
    if raw[:2] == b"\x00<":
        return raw.decode("utf-16-be", errors="replace")
    return raw.removeprefix(b"\xef\xbb\xbf").decode("utf-8", errors="replace")


_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>")


def parse_manifest(raw: bytes) -> ManifestInfo:
    """Text of the first <guid> and <version> elements anywhere in the document (tag names
    compared case-insensitively, namespaces ignored). The document must be well-formed XML."""
    text = _XML_DECL.sub("", _decode_xml(raw), count=1)     # the text is already decoded
    root = ET.fromstring(text)
    guid = version = None
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1].lower() if isinstance(el.tag, str) else ""
        if guid is None and tag == "guid":
            guid = (el.text or "").strip()
        elif version is None and tag == "version":
            version = (el.text or "").strip()
        if guid is not None and version is not None:
            break
    return ManifestInfo(guid or "", version or "")


async def read_manifest(r: TelegramRanger) -> ManifestInfo:
    """GUID and version of a remote zipmod via ranged reads (tail, then manifest.xml).

    Raises ManifestError for files that can't be read; any other exception is a network
    problem (the caller decides whether to retry or fall back to downloading).
    """
    tail, size, tail_start = await r.suffix(256 * 1024)

    eocd_at = tail.rfind(b"PK\x05\x06")
    if eocd_at < 0 or eocd_at + 22 > len(tail):
        raise ManifestError("ZIP end-of-central-directory not found")
    central_size, central_offset = struct.unpack_from("<II", tail, eocd_at + 12)
    if central_size == 0xFFFFFFFF or central_offset == 0xFFFFFFFF:
        raise ManifestError("ZIP64 is not supported", definitive=False)

    if central_offset >= tail_start and central_offset + central_size <= size:
        begin = central_offset - tail_start
        central = tail[begin:begin + central_size]
    else:
        central = await r.range(central_offset, central_offset + central_size - 1)

    found = False
    flags = method = compressed_size = local_offset = 0
    pos = 0
    while pos + 46 <= len(central) and central[pos:pos + 4] == b"PK\x01\x02":
        f, m = struct.unpack_from("<HH", central, pos + 8)
        cs, = struct.unpack_from("<I", central, pos + 20)
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", central, pos + 28)
        lo, = struct.unpack_from("<I", central, pos + 42)
        if pos + 46 + name_len > len(central):
            break
        name = central[pos + 46:pos + 46 + name_len].decode("utf-8", errors="replace").replace("\\", "/")
        if name.lower() == "manifest.xml":
            found = True
            flags, method, compressed_size, local_offset = f, m, cs, lo
            break
        pos += 46 + name_len + extra_len + comment_len
    if not found:
        raise ManifestError("no manifest.xml in the zip root")
    if flags & 1:
        raise ManifestError("encrypted zipmod")

    prefix = b""
    if local_offset < 64 * 1024:
        prefix = await r.range(0, min(size - 1, 64 * 1024 - 1))
        if local_offset > len(prefix):
            raise ManifestError("invalid zip local file header")
        local_header = prefix[local_offset:]
    else:
        local_header = await r.range(local_offset, min(size - 1, local_offset + 4095))
    if len(local_header) < 30 or local_header[:4] != b"PK\x03\x04":
        raise ManifestError("invalid zip local file header")
    name_len, extra_len = struct.unpack_from("<HH", local_header, 26)
    data_offset = local_offset + 30 + name_len + extra_len

    if prefix and data_offset + compressed_size <= len(prefix):
        compressed = prefix[data_offset:data_offset + compressed_size]
    elif compressed_size == 0:
        compressed = b""
    else:
        compressed = await r.range(data_offset, data_offset + compressed_size - 1)

    if method == 0:
        raw = compressed
    elif method == 8:
        try:
            raw = zlib.decompressobj(-15).decompress(compressed, MAX_MANIFEST_SIZE)
        except zlib.error as e:
            raise ManifestError(f"unreadable zip or manifest ({e})") from e
    else:
        raise ManifestError(f"manifest.xml uses unsupported compression method {method}",
                            definitive=False)

    try:
        info = parse_manifest(raw)
    except (ET.ParseError, ValueError) as e:
        raise ManifestError(f"unreadable zip or manifest ({e})") from e
    if not info.guid:
        raise ManifestError("manifest.xml has no GUID")
    return info


# ---------------------------------------------------------------------------
# Telethon glue
# ---------------------------------------------------------------------------

def _is_file_reference_error(e: Exception) -> bool:
    return type(e).__name__.startswith("FileReference")


async def probe_message_manifest(client, peer, message, retry) -> ManifestInfo:
    """Read the GUID/version of the zip attached to a Telethon `message` of `peer`.

    `retry` is the module's flood-wait helper (``_retry_flood_wait``). The document's file
    reference expires after a while, so it is refreshed once from the message when Telegram
    says so.
    """
    from telethon.tl.functions.upload import GetFileRequest
    from telethon.tl.types import InputDocumentFileLocation

    doc = message.document

    async def fetch(block: int) -> bytes:
        nonlocal doc
        for attempt in (0, 1):
            location = InputDocumentFileLocation(
                id=doc.id, access_hash=doc.access_hash,
                file_reference=doc.file_reference, thumb_size="")
            try:
                res = await retry(
                    client, GetFileRequest(location=location, offset=block * BLOCK, limit=BLOCK),
                    context=f"reading the manifest of message {message.id}")
            except Exception as e:
                if attempt == 0 and _is_file_reference_error(e):
                    fresh = await retry(client.get_messages, peer, ids=message.id,
                                        context=f"refreshing message {message.id}")
                    if fresh is None or getattr(fresh, "document", None) is None:
                        raise ManifestError("the message no longer has a file (deleted or edited)") from e
                    doc = fresh.document
                    continue
                raise
            data = getattr(res, "bytes", None)
            if data is None:
                raise OSError("Telegram redirected the download to a CDN, which is not supported")
            return data
        raise OSError("could not refresh the file reference")   # unreachable

    ranger = TelegramRanger(doc.size, fetch)
    info = await read_manifest(ranger)
    logger.debug("DLMOD",
        f"    Read manifest of message {message.id} in {ranger.requests} request(s): "
        f"{info.guid} v{info.version or '?'}")
    return info
