"""
compress_card_textures.py — Recompress the textures embedded inside
Koikatsu chara/coordinate cards using KoiCardTexTool
(https://github.com/EeEeX4/koikatsu-card-texture-tool) 2.0.1, shrinking card file
size dramatically (often -50% to -80%) with minimal quality loss.

InputPaths is a list: each row is a folder (every card in it, subfolders
included, is compressed with KoiCardTexTool's `batch` command) or a single PNG
file (compressed with its `compress` command into "<name>[zip].png" next to it).

KoiCardTexTool writes its compressed copies to a sibling folder named after the
input folder plus "[zip]" (C:/KKAFIO/Downloads -> C:/KKAFIO/Downloads[zip]),
keeping the input's subfolder layout, each file named "<original name>[zip].png".
Once it finishes, everything is moved back into the input folder (same relative
layout), the "[zip]" folder is removed, and — if enabled — the originals that
now have a compressed "[zip]" copy next to them are sent to the bin.

Cards already named "<name>[zip].png" (left by an earlier run) are renamed to
"<name>[zip].png.bak" while the tool runs, so it doesn't compress them again, and
renamed back afterwards, whether or not the run succeeded.

KoiCardTexTool itself isn't bundled with KKAFIO — if it isn't found where
configured, this task downloads and extracts the release build automatically
before running it.
"""

import hashlib
import io
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

from send2trash import send2trash

from kkafio.tasks.base_task import BaseTask, DEFAULT_DOWNLOADS_PATH, validate_input_path
from kkafio.core.errors import InputError, TaskFailedError, ToolNotFoundError
from kkafio.core.logger import logger
from kkafio.system.subprocess_utils import popen_text

# The newest 2.x release is looked up when the tool has to be downloaded. A new major
# version is never picked up, as its command line may differ.
KOICARDTEXTOOL_RELEASES_API = (
    "https://api.github.com/repos/EeEeX4/koikatsu-card-texture-tool/releases?per_page=30"
)
# The self-contained package (not "-lite", which needs .NET installed, nor the Maker plugin).
KOICARDTEXTOOL_ASSET = re.compile(r"KoiCardTexTool-(2)\.(\d+)\.(\d+)-win-x64\.zip")

# Used if the lookup fails.
KOICARDTEXTOOL_URL = (
    "https://github.com/EeEeX4/koikatsu-card-texture-tool/"
    "releases/download/v2.0.1/KoiCardTexTool-2.0.1-win-x64.zip"
)
# 2.x's entry point for both the GUI and the command line. 1.x's "KoiCardTexTool.exe" is not used.
KOICARDTEXTOOL_EXE = "KoiCardTexTool.Desktop.exe"

# Values of KoiCardTexTool's `mode` argument. "auto" is the tool's own default.
COMPRESS_MODES = ("auto", "png", "jpg", "maintex")
DEFAULT_MODE = "auto"

# KoiCardTexTool's own default for `max_size` (longest edge in px; 0 = don't scale). `max_size`
# and `mode` are positional arguments of `batch`, in that order, and are always passed.
DEFAULT_MAX_SIZE = 1024

# Appended to the input folder's path to name the output folder, and passed to
# the tool as `suffix=` so every compressed card is named "<name>[zip].png".
ZIP_SUFFIX = "[zip]"

# Marker KoiCardTexTool drops in its output folder; it must NOT be moved into
# the input folder, because folders carrying it are never used as tool input.
OUT_MARKER = ".koicardtex-outdir"

# Extra extension put on an existing "<name>[zip].png" while the tool runs.
BAK_SUFFIX = ".bak"

# SHA-256 of the release zip above, pinned so a compromised/replaced GitHub
# release asset (or a MITM without TLS pinning) is caught instead of silently
# executed. Recomputed with `sha256sum` against the v2.0.1 asset;
# update this whenever KOICARDTEXTOOL_URL is bumped to a new release.
KOICARDTEXTOOL_SHA256 = (
    "e45af5c70a32e16d67383c573dd8b5017232b54846123dd6058c2980097348cf"
)


class CompressCardTextures(BaseTask):
    def __init__(self, config, file_manager):
        super().__init__(config, file_manager)
        cfg = self.config.compress_card_textures
        # One row per thing to compress: a folder or a single PNG file.
        paths = cfg.get("InputPaths", [])
        if isinstance(paths, (str, Path)):
            paths = [paths]
        self.input_paths     : list[str] = [str(p).strip() for p in paths if p and str(p).strip()]
        self.tool_path_str   : str  = cfg.get("KoiCardTexToolPath", "C:/KoiCardTexTool")
        self.mode            : str  = cfg.get("Mode", DEFAULT_MODE)
        self.max_size_raw    : int | str | None = cfg.get("MaxSize", DEFAULT_MAX_SIZE)
        self.delete_original : bool = cfg.get("DeleteOriginalCards", False)

    def _max_size(self) -> int:
        """The configured longest-edge limit as a non-negative int (0 = don't scale)."""
        raw = self.max_size_raw
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return DEFAULT_MAX_SIZE
        try:
            value = int(str(raw).strip())
        except ValueError:
            raise InputError(f"Max size must be a whole number of pixels, got {raw!r}.", tag="KOITEX")
        if value < 0:
            raise InputError(f"Max size can't be negative, got {value}.", tag="KOITEX")
        return value

    def _find_exe(self, tool_dir: Path) -> Path | None:
        """Look for the exe directly inside tool_dir, then recursively (the
        release zip may nest everything in a subfolder)."""
        direct = tool_dir / KOICARDTEXTOOL_EXE
        if direct.exists():
            return direct
        if tool_dir.exists():
            for candidate in tool_dir.rglob(KOICARDTEXTOOL_EXE):
                return candidate
        return None

    @staticmethod
    def _latest_release() -> tuple[str, str]:
        """(download URL, SHA-256) of the newest 2.x package, or the pinned 2.0.1 one if it
        can't be looked up. A release asset without a published digest is not used."""
        try:
            import httpx
            with httpx.Client(follow_redirects=True, timeout=30) as client:
                resp = client.get(KOICARDTEXTOOL_RELEASES_API)
                resp.raise_for_status()
                found = []
                for release in resp.json():
                    if release.get("draft") or release.get("prerelease"):
                        continue
                    for asset in release.get("assets", []):
                        match = KOICARDTEXTOOL_ASSET.fullmatch(asset.get("name", ""))
                        digest = asset.get("digest") or ""
                        if match and digest.startswith("sha256:"):
                            version = tuple(int(n) for n in match.groups())
                            found.append((version, asset["browser_download_url"],
                                          digest.removeprefix("sha256:").lower()))
            if found:
                _, url, sha256 = max(found)
                return url, sha256
            logger.warning("KOITEX", "No usable 2.x release found; downloading 2.0.1")
        except Exception as e:
            logger.warning("KOITEX", f"Could not look up the latest release ({e}); downloading 2.0.1")
        return KOICARDTEXTOOL_URL, KOICARDTEXTOOL_SHA256

    def _ensure_tool(self, tool_dir: Path) -> Path | None:
        """Make sure KoiCardTexTool.Desktop.exe exists in tool_dir, downloading and
        extracting the release zip there if it's missing. Returns the exe
        path, or None on failure."""
        existing = self._find_exe(tool_dir)
        if existing is not None:
            return existing

        logger.info("KOITEX", f"KoiCardTexTool not found in {tool_dir} — downloading...")
        tool_dir.mkdir(parents=True, exist_ok=True)

        url, sha256 = self._latest_release()
        logger.info("KOITEX", f"Downloading {url}")
        try:
            import httpx
            with httpx.Client(follow_redirects=True, timeout=120) as client:
                resp = client.get(url)
                resp.raise_for_status()
                zip_bytes = resp.content
        except Exception as e:
            logger.error("KOITEX", f"Could not download KoiCardTexTool: {e}")
            return None

        digest = hashlib.sha256(zip_bytes).hexdigest()
        if digest != sha256:
            logger.error("KOITEX",
                "KoiCardTexTool download failed checksum verification "
                f"(expected {sha256}, got {digest}). Refusing to "
                "extract or run it — the release asset may have changed or the "
                "download may have been tampered with.")
            return None

        try:
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                zf.extractall(tool_dir)
        except Exception as e:
            logger.error("KOITEX", f"Could not extract KoiCardTexTool: {e}")
            return None

        found = self._find_exe(tool_dir)
        if found is not None:
            logger.success("KOITEX", f"KoiCardTexTool ready: {found}")
            return found

        logger.error("KOITEX",
            f"{KOICARDTEXTOOL_EXE} not found after extracting the release zip.")
        return None

    @staticmethod
    def _is_valid_card(path: Path) -> bool:
        """True only if `path` is a complete PNG (signature + IEND chunk) that
        carries a recognisable KK payload after IEND: a chara card, scene, or
        coordinate card. A truncated or corrupt output from a failed tool run
        fails at least one of these checks."""
        from kkafio.cards.mods.parsing import _find_iend_end
        from kkafio.cards.classifier import CardType, get_card_type, is_coordinate

        try:
            data = path.read_bytes()
        except OSError:
            return False
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            return False
        png_end = _find_iend_end(data)
        if png_end < 0 or png_end >= len(data):
            return False  # no IEND (truncated) or no card payload after it
        payload = data[png_end:]
        return get_card_type(payload) != CardType.UNKNOWN or is_coordinate(payload)

    @staticmethod
    def _backup_zip_cards(input_path: Path) -> list[Path]:
        """Rename every existing "<name>[zip].png" under `input_path` to "<name>[zip].png.bak"
        so KoiCardTexTool leaves it alone. Returns the .bak paths that were made."""
        backed_up: list[Path] = []
        for png in sorted(input_path.rglob("*.png")):
            if not png.is_file() or not png.stem.endswith(ZIP_SUFFIX):
                continue
            bak = png.with_name(png.name + BAK_SUFFIX)
            try:
                png.replace(bak)      # a .bak left behind by an interrupted run is overwritten
                backed_up.append(bak)
            except OSError as e:
                logger.warning("KOITEX", f"Could not rename {png.name} to {bak.name}: {e}")
        if backed_up:
            logger.info("KOITEX", f"Set aside {len(backed_up)} existing {ZIP_SUFFIX} card(s) "
                                  f"as {BAK_SUFFIX} while the tool runs")
        return backed_up

    @staticmethod
    def _restore_zip_cards(backed_up: list[Path]) -> None:
        """Undo _backup_zip_cards(). If a card with the original name now exists (the tool just
        produced a fresh one), that fresh copy wins and the old .bak is dropped, as the merge
        into the input folder always overwrote an older copy."""
        restored = replaced = 0
        for bak in backed_up:
            if not bak.exists():
                continue
            png = bak.with_name(bak.name[:-len(BAK_SUFFIX)])
            try:
                if png.exists():
                    bak.unlink()
                    replaced += 1
                else:
                    bak.replace(png)
                    restored += 1
            except OSError as e:
                logger.error("KOITEX", f"Could not restore {png.name} from {bak.name}: {e}")
        if backed_up:
            logger.info("KOITEX", f"Restored {restored} {ZIP_SUFFIX} card(s)"
                                  + (f"; {replaced} replaced by a fresh compressed copy" if replaced else ""))

    def _merge_output_into_input(self, input_path: Path, output_path: Path) -> bool:
        """Move every file from the "[zip]" output folder into the input folder
        (same relative layout; an existing file is overwritten), then delete
        the output folder. Returns True if the output folder is gone.

        If any file can't be moved the output folder is left in place so
        nothing is lost.
        """
        logger.line()
        if not output_path.exists():
            logger.info("KOITEX", f"Output folder {output_path} not found — nothing to move")
            return False

        logger.info("KOITEX", f"Moving compressed cards into {input_path} ...")
        moved = 0
        failed = 0
        for src in sorted(output_path.rglob("*")):
            if not src.is_file() or src.name == OUT_MARKER:
                continue
            dst = input_path / src.relative_to(output_path)
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    dst.unlink()
                shutil.move(str(src), str(dst))
                moved += 1
            except Exception as e:
                failed += 1
                logger.error("KOITEX", f"Could not move {src.name}: {e}")
        logger.info("KOITEX", f"Moved {moved} file(s)" + (f", {failed} failed" if failed else ""))

        if failed:
            logger.warning("KOITEX",
                f"Keeping {output_path} because some files could not be moved")
            return False
        try:
            shutil.rmtree(output_path)
            logger.removed("KOITEX", output_path.name)
            return True
        except Exception as e:
            logger.error("KOITEX", f"Could not delete {output_path}: {e}")
            return False

    def _delete_originals(self, input_path: Path) -> None:
        logger.line()
        logger.info("KOITEX", f"Deleting original cards that have a compressed {ZIP_SUFFIX} version...")
        deleted = 0
        checked = 0
        skipped_invalid = 0
        for compressed in input_path.rglob("*.png"):
            if not compressed.stem.endswith(ZIP_SUFFIX):
                continue
            checked += 1
            original_path = compressed.with_name(compressed.stem[:-len(ZIP_SUFFIX)] + ".png")
            if not original_path.exists():
                continue

            # Guard against deleting the original for a compressed output
            # that never finished writing or is corrupt — KoiCardTexTool
            # didn't produce a usable replacement, so the original is kept.
            if not self._is_valid_card(compressed):
                logger.warning("KOITEX",
                    f"  Skipping delete — compressed file looks invalid: {compressed.name}")
                skipped_invalid += 1
                continue

            try:
                send2trash(str(original_path))
                logger.removed("KOITEX", original_path.name)
                deleted += 1
            except Exception as e:
                logger.error("KOITEX", f"Could not delete {original_path.name}: {e}")
        logger.info("KOITEX",
            f"Compressed cards found: {checked}  Originals deleted: {deleted}"
            + (f"  skipped (invalid): {skipped_invalid}" if skipped_invalid else ""))
        logger.line()

    def _resolve_inputs(self) -> tuple[list[Path], list[Path]]:
        """Split InputPaths into (folders, single PNG files), in the order listed.

        Everything is checked before anything is touched. A row is a folder or a
        .png file (anything else is skipped with a warning). A path listed twice
        is used once; a folder inside another listed folder, and a file inside a
        listed folder, are left to that folder's scan. A file that is itself a
        "<name>[zip].png" is already compressed and is skipped.
        """
        if not self.input_paths:
            raise InputError("No input paths set. Add a folder or a PNG file in MXU.", tag="KOITEX")

        folders: list[Path] = []
        files: list[Path] = []
        seen: set[str] = set()
        for entry in self.input_paths:
            path = Path(entry)
            key = os.path.normcase(os.path.abspath(path))
            if key in seen:
                continue
            seen.add(key)

            if path.is_file():
                if path.suffix.lower() != ".png":
                    logger.warning("KOITEX", f"Skipping {path}: single files must be .png")
                elif path.stem.endswith(ZIP_SUFFIX):
                    logger.info("KOITEX", f"Skipping {path.name}: already a {ZIP_SUFFIX} card")
                else:
                    files.append(path)
                continue

            # Not a file: it has to be a folder (the default downloads folder is
            # created if it doesn't exist yet; any other missing path is an error).
            validate_input_path("KOITEX", path, default_path=DEFAULT_DOWNLOADS_PATH)
            if not path.is_dir():
                raise InputError(f"Not a folder or a PNG file: {path}", tag="KOITEX")
            folders.append(path)

        def inside(child: Path, parent: Path) -> bool:
            try:
                child.relative_to(parent)
            except ValueError:
                return False
            return child != parent

        nested = [f for f in folders if any(inside(f, other) for other in folders)]
        for f in nested:
            logger.info("KOITEX", f"{f}: inside a listed folder, handled by its scan")
        folders = [f for f in folders if f not in nested]

        covered = [f for f in files if any(inside(f, folder) for folder in folders)]
        for f in covered:
            logger.info("KOITEX", f"{f.name}: inside a listed folder, handled by its scan")
        files = [f for f in files if f not in covered]

        if not folders and not files:
            raise InputError("None of the input paths can be processed.", tag="KOITEX")
        return folders, files

    def _run_folder(self, exe_path: Path, input_path: Path, max_size: int) -> None:
        """Compress every card under `input_path` with `batch`, merge the "[zip]"
        folder back into it, and (optionally) bin the originals."""
        # Compressed copies go to "<input folder>[zip]" (a sibling folder).
        output_path = Path(f"{input_path}{ZIP_SUFFIX}")

        logger.line()
        logger.info("KOITEX", f"Input folder    : {input_path}")
        logger.info("KOITEX", f"Output folder   : {output_path}")
        logger.line()

        # Existing "<name>[zip].png" cards are set aside so the tool skips them; they come
        # back afterwards even if the run fails.
        backed_up = self._backup_zip_cards(input_path)
        try:
            # positional: <in_dir> <out_dir> [max_size] [mode]
            cmd = [str(exe_path), "batch", str(input_path), str(output_path),
                   str(max_size), self.mode, f"suffix={ZIP_SUFFIX}"]

            returncode = self._run_tool(cmd)

            # Exit code 1 means at least one card failed as it may not be possible to compress it
            if returncode not in [0, 1]:
                logger.error("KOITEX", f"KoiCardTexTool exited with code {returncode}")
                if self.delete_original:
                    logger.warning("KOITEX",
                        "Skipping original-card deletion — KoiCardTexTool did not exit "
                        "successfully, so its output cannot be trusted.")
                raise TaskFailedError(
                    f"CompressCardTextures: KoiCardTexTool exited with code {returncode}")

            logger.success("KOITEX", "Compression complete")

            # Bring the compressed cards back next to the originals and drop the
            # temporary "[zip]" folder, then (optionally) bin the originals.
            self._merge_output_into_input(input_path, output_path)
        finally:
            self._restore_zip_cards(backed_up)

        if self.delete_original:
            self._delete_originals(input_path)

    def _run_tool(self, cmd: list[str]) -> int:
        """Run KoiCardTexTool, relaying its output to the log; returns its exit code."""
        # The tool writes UTF-8 whatever the system codepage is.
        try:
            process = popen_text(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
            )
        except Exception as e:
            logger.error("KOITEX", f"Could not run KoiCardTexTool: {e}")
            raise

        while True:
            line = process.stdout.readline()
            if not line:
                break
            if line.strip():
                logger.info("KoiCardTexTool", line.strip())

        process.wait()
        return process.returncode

    def _run_files(self, exe_path: Path, files: list[Path], max_size: int) -> None:
        """Compress each single PNG with `compress <in> <out> [max_size] [mode]`, writing
        "<name>[zip].png" next to it, then (optionally) bin the original."""
        logger.line()
        logger.info("KOITEX", f"Single files    : {len(files)}")
        compressed = failed = 0
        for src in files:
            out = src.with_name(src.stem + ZIP_SUFFIX + ".png")
            logger.info("KOITEX", f"Compressing {src.name} -> {out.name}")
            existed = out.exists()
            cmd = [str(exe_path), "compress", str(src), str(out), str(max_size), self.mode]
            returncode = self._run_tool(cmd)

            if returncode != 0 or not out.exists():
                failed += 1
                logger.warning("KOITEX", f"Could not compress {src.name} (exit code {returncode})")
                # Don't leave a half-written output behind (an older copy is left alone).
                if not existed and out.exists():
                    try:
                        out.unlink()
                    except OSError:
                        pass
                continue

            compressed += 1
            if self.delete_original:
                self._delete_original_file(src, out)
        logger.info("KOITEX", f"Single files compressed: {compressed}"
                              + (f"  failed: {failed}" if failed else ""))
        logger.line()

    def _delete_original_file(self, original: Path, compressed: Path) -> None:
        if not self._is_valid_card(compressed):
            logger.warning("KOITEX",
                f"  Skipping delete — compressed file looks invalid: {compressed.name}")
            return
        try:
            send2trash(str(original))
            logger.removed("KOITEX", original.name)
        except Exception as e:
            logger.error("KOITEX", f"Could not delete {original.name}: {e}")

    def run(self) -> None:
        folders, files = self._resolve_inputs()

        # Falls back to the first listed folder (or the first file's folder) if
        # KoiCardTexToolPath was ever explicitly cleared out (its normal default
        # is C:/KoiCardTexTool).
        tool_dir = Path(self.tool_path_str) if self.tool_path_str else (folders[0] if folders else files[0].parent)

        if self.mode not in COMPRESS_MODES:
            raise InputError(f"Unknown compression mode {self.mode!r} "
                             f"(expected one of: {', '.join(COMPRESS_MODES)}).", tag="KOITEX")

        max_size = self._max_size()

        exe_path = self._ensure_tool(tool_dir)
        if exe_path is None:
            raise ToolNotFoundError("CompressCardTextures: KoiCardTexTool is not available", tag="KOITEX")

        logger.line()
        logger.info("KOITEX", f"KoiCardTexTool  : {exe_path}")
        logger.info("KOITEX", f"Mode            : {self.mode}")
        logger.info("KOITEX", f"Max size        : {max_size if max_size else 'no scaling'}")
        logger.info("KOITEX", f"Delete originals: {self.delete_original}")

        for folder in folders:
            self._run_folder(exe_path, folder, max_size)
        if files:
            self._run_files(exe_path, files, max_size)
