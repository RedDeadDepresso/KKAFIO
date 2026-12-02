"""
model — What the library window shows and is told, with no GUI in it.

`CharaItem` (one card), `LibraryModel` (which cards show: view, search, sort), `DialogText` (the
window's sentences), `LibraryTab` (one tab: its items and the suggest / assign callbacks that do
the real work) and the plain file helpers behind renaming a card. The tabs (characters.py,
coordinates.py, scenes.py) build `LibraryTab`s from this module; window.py draws them.

The dialog doesn't know what a "series" is: a card's `series` is just the folder it sits in under
`CharaItem.root`, and every sentence that names things comes from a `DialogText`.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from kkafio.core.i18n import t


SORT_CREATED = "created"
SORT_UPDATED = "updated"
SORT_NAME = "name"
SORT_FILENAME = "filename"
SORT_SIZE = "size"

VIEW_ALL = "all"
VIEW_UNTAGGED = "untagged"
VIEW_SERIES = "series"
MODS_ALL = "all"              # the mods filter: every card
MODS_COMPLETE = "complete"    # ... only cards whose mods are all installed
MODS_MISSING = "missing"      # ... only cards with at least one mod missing
VIEW_TO_DELETE = "to_delete"          # the cards marked for the Recycle Bin (sent there when the window closes)
VIEW_TO_ARCHIVE = "to_archive"      # the "To Archive" cards (archived by Archive Cards when the window closes)
VIEW_TO_EXTRACT = "to_extract"      # the "To Extract" scenes (their characters are extracted when the window closes)
VIEW_TO_DOWNLOAD = "to_download"    # the "To Download Mods" cards (their missing mods are downloaded when the window closes)


@dataclass
class CharaItem:
    """One character card in the library."""

    path: Path
    root: Path                 # the chara folder it was found under; series folders go inside it
    name: str                  # shown under the cover
    series: str | None         # its series folder (first folder under `root`); None = untagged
    size: int                  # bytes
    mtime: float               # updated
    ctime: float = 0.0         # created (0: unknown)
    alias: str = ""            # extra text the search also looks at (e.g. the character's own name)
    mods_missing: bool | None = None   # some mod it uses isn't installed (None: not checked yet / unreadable)
    to_delete: bool = False      # in the library's To Delete list: hidden everywhere else, the file is only
                               # sent to the Recycle Bin when the window closes
    to_archive: bool = False     # in the library's To Archive list: hidden everywhere else, handed to
                               # Archive Cards when the window closes (never in both lists at the same time)
    to_extract: bool = False     # in the Scene tab's To Extract list: hidden everywhere else, handed to
                               # Extract Characters from Scenes when the window closes (in one list only)
    to_download: bool = False    # in the library's To Download Mods list: hidden everywhere else, handed to
                               # Download Missing Mods when the window closes (in one list only)

    @property
    def held(self) -> bool:
        """In To Delete, To Archive, To Extract or To Download Mods: out of every normal view."""
        return self.to_delete or self.to_archive or self.to_extract or self.to_download


class LibraryModel:
    """Which cards the library shows: the sidebar view, the search text and the sort order."""

    def __init__(self, items: Iterable[CharaItem]):
        self.items = list(items)
        self.mode = VIEW_ALL
        self.series_filter = ""            # the series shown when mode == VIEW_SERIES
        self.search = ""
        self.mods_filter = MODS_ALL
        self.sort_key = SORT_UPDATED
        self.descending = True

    # -- what to show -------------------------------------------------------

    def set_view(self, mode: str, series: str = "") -> None:
        self.mode = mode
        self.series_filter = series if mode == VIEW_SERIES else ""

    def visible(self) -> list[CharaItem]:
        needle = self.search.strip().casefold()
        want = self.series_filter.casefold()
        out = []
        for item in self.items:
            if self.mode == VIEW_TO_DELETE:                        # To Delete, To Archive and To Extract only
                if not item.to_delete:                           # show in their own views
                    continue
            elif self.mode == VIEW_TO_ARCHIVE:
                if not item.to_archive:
                    continue
            elif self.mode == VIEW_TO_EXTRACT:
                if not item.to_extract:
                    continue
            elif self.mode == VIEW_TO_DOWNLOAD:
                if not item.to_download:
                    continue
            elif item.held:
                continue
            if self.mode == VIEW_UNTAGGED and item.series is not None:
                continue
            if self.mode == VIEW_SERIES and (item.series or "").casefold() != want:
                continue
            if self.mods_filter != MODS_ALL and item.mods_missing != (self.mods_filter == MODS_MISSING):
                continue                       # (an unchecked card is in neither group)
            if needle and needle not in f"{item.name}\n{item.alias}\n{item.path.name}\n{item.series or ''}".casefold():
                continue
            out.append(item)
        keys = {SORT_CREATED: lambda i: i.ctime or i.mtime,
                SORT_UPDATED: lambda i: i.mtime,
                SORT_NAME: lambda i: (i.name.casefold(), i.path.name.casefold()),
                SORT_FILENAME: lambda i: (i.path.name.casefold(), i.name.casefold()),
                SORT_SIZE: lambda i: i.size}
        out.sort(key=keys.get(self.sort_key, keys[SORT_UPDATED]), reverse=self.descending)
        return out

    # -- the sidebar --------------------------------------------------------

    def counts(self) -> tuple[int, int]:
        """(all cards, untagged cards); the cards in To Delete, To Archive or To Extract are in neither."""
        live = [i for i in self.items if not i.held]
        return len(live), sum(1 for i in live if i.series is None)

    def to_delete_count(self) -> int:
        return sum(1 for i in self.items if i.to_delete)

    def to_archive_count(self) -> int:
        return sum(1 for i in self.items if i.to_archive)

    def to_extract_count(self) -> int:
        return sum(1 for i in self.items if i.to_extract)

    def to_download_count(self) -> int:
        return sum(1 for i in self.items if i.to_download)

    def series_list(self, text: str = "") -> list[tuple[str, int]]:
        """(series, number of cards) for every series that has a card, by name; `text` filters
        by a case-insensitive substring. A series written in different cases is one entry."""
        names: dict[str, str] = {}
        counts: dict[str, int] = {}
        for item in self.items:
            if item.series and not item.held:
                k = item.series.casefold()
                names.setdefault(k, item.series)
                counts[k] = counts.get(k, 0) + 1
        needle = text.strip().casefold()
        return [(names[k], counts[k]) for k in sorted(names) if needle in k]

    def series_count(self, series: str) -> int:
        k = series.casefold()
        return sum(1 for i in self.items if not i.held and (i.series or "").casefold() == k)

    # -- changes ------------------------------------------------------------

    def assigned(self, item: CharaItem, new_path: Path, series: str) -> None:
        """`item` was moved to `new_path`, into the folder `series`."""
        item.path = Path(new_path)
        item.series = series

    def mark_to_delete(self, items: Iterable[CharaItem]) -> None:
        """Move the cards into To Delete. Nothing happens to the files here."""
        for item in items:
            item.to_delete = True
            item.to_archive = False
            item.to_extract = False
            item.to_download = False

    def mark_to_archive(self, items: Iterable[CharaItem]) -> None:
        """Move the cards into To Archive. Nothing happens to the files here."""
        for item in items:
            item.to_archive = True
            item.to_delete = False
            item.to_extract = False
            item.to_download = False

    def mark_to_extract(self, items: Iterable[CharaItem]) -> None:
        """Move the scenes into To Extract. Nothing happens to the files here."""
        for item in items:
            item.to_extract = True
            item.to_delete = False
            item.to_archive = False
            item.to_download = False

    def mark_to_download(self, items: Iterable[CharaItem]) -> None:
        """Move the cards into To Download Mods. Nothing happens to the files here."""
        for item in items:
            item.to_download = True
            item.to_delete = False
            item.to_archive = False
            item.to_extract = False

    def restore(self, items: Iterable[CharaItem]) -> None:
        """Take the cards out of To Delete, To Archive, To Extract or To Download Mods; each goes back
        to the folder it is still in."""
        for item in items:
            item.to_delete = False
            item.to_archive = False
            item.to_extract = False
            item.to_download = False
    def series_renamed(self, old: str, new: str, new_paths: Mapping[Path, Path]) -> None:
        """The folder `old` was renamed to `new`: its cards (also the ones in To Delete or
        To Archive) follow. `new_paths` maps each card's old path to its new one."""
        k = old.casefold()
        for item in self.items:
            if (item.series or "").casefold() == k:
                item.series = new
                item.path = Path(new_paths.get(item.path, item.path))
        if self.mode == VIEW_SERIES and self.series_filter.casefold() == k:
            self.series_filter = new

    def renamed(self, item: CharaItem, new_path: Path) -> None:
        """`item`'s file was renamed to `new_path` (same folder); its shown name follows."""
        item.path = Path(new_path)
        item.name = item.path.stem


COVER_MAX = (252, 352)         # the cover of a card is this big; never decoded larger
COVER_RATIO = COVER_MAX[1] / COVER_MAX[0]


_INVALID_NAME_CHARS = frozenset('<>:"/\\|?*') | frozenset(chr(i) for i in range(32))
_RESERVED_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                             *(f"LPT{i}" for i in range(1, 10))})


# ---------------------------------------------------------------------------
# Walking the sidebar with the keyboard
# ---------------------------------------------------------------------------

# The fixed entries at the top of the sidebar, in the order they are drawn; the folders follow.
# The Scene tab has one more, To Extract, just below To Delete (SIDEBAR_FIXED_EXTRACT).
SIDEBAR_FIXED = (VIEW_ALL, VIEW_UNTAGGED, VIEW_TO_ARCHIVE, VIEW_TO_DOWNLOAD, VIEW_TO_DELETE)
SIDEBAR_FIXED_EXTRACT = SIDEBAR_FIXED + (VIEW_TO_EXTRACT,)


def sidebar_entries(series_names: Iterable[str], with_extract: bool = False) -> list[tuple[str, str]]:
    """Every sidebar entry top to bottom as (view, series): All, Unknown series, To Archive, To
    Download Mods, To Delete (and To Extract, in the Scene tab), then the folders as they are listed (so a folder
    filter narrows the walk too)."""
    fixed = SIDEBAR_FIXED_EXTRACT if with_extract else SIDEBAR_FIXED
    return [(view, "") for view in fixed] + [(VIEW_SERIES, name) for name in series_names]


def sidebar_step(entries: list[tuple[str, str]], current: tuple[str, str], delta: int) -> tuple[str, str]:
    """The entry `delta` rows from `current` (stops at the first and last entry, no wrap-around).
    A folder that is not listed (filtered out) counts as standing just below the last fixed entry
    (To Delete, or To Extract in the Scene tab), so Down goes to the first listed folder and Up
    to that fixed entry."""
    view, series = current
    pos = sum(1 for v, _s in entries if v != VIEW_SERIES) - 1
    for i, (v, s) in enumerate(entries):
        if v == view and (v != VIEW_SERIES or s.casefold() == series.casefold()):
            pos = i
            break
    return entries[min(max(pos + delta, 0), len(entries) - 1)]


def clean_file_stem(text: str, suffix: str = "") -> str:
    """The file name (without its extension) that `text` stands for, or "" if it can't be one.
    Typing the extension too is fine (`suffix` is cut off once); characters no file system
    accepts, Windows' reserved names and names of only dots/spaces are refused."""
    stem = text.strip()
    if suffix and stem.casefold().endswith(suffix.casefold()):
        stem = stem[:-len(suffix)]
    stem = stem.rstrip(". ").lstrip()               # Windows drops a trailing dot or space
    if not stem or any(c in _INVALID_NAME_CHARS for c in stem) or stem.split(".")[0].upper() in _RESERVED_NAMES:
        return ""
    return stem


def rename_card(path: Path, stem: str) -> Path:
    """Rename `path` to `stem` + its extension, in the same folder; returns the new path.
    Raises FileExistsError if another file already has that name (nothing is overwritten) and
    OSError if the rename fails. Changing only the case of the name is allowed."""
    dest = path.with_name(stem + path.suffix)
    if dest == path:
        return path
    if dest.exists() and not os.path.samefile(dest, path):
        raise FileExistsError(str(dest))
    path.rename(dest)
    return dest


class FolderNameTaken(Exception):
    """A folder with that name (in any case) already exists."""


def rename_series_folders(roots: Iterable[Path], old: str, new: str) -> list[tuple[Path, Path]]:
    """Rename the folder called `old` (in any case) directly inside each of `roots` to `new`;
    returns the (old, new) path of each one renamed. Raises FolderNameTaken, with nothing
    renamed, if a folder called `new` (in any case, even the old one's own name) exists in one
    of the roots, and OSError, with the renames already done undone, if the file system refuses.
    The caller has checked that `new` is a usable name."""
    plan: list[tuple[Path, Path]] = []
    for root in dict.fromkeys(Path(r) for r in roots):
        try:
            entries = [e for e in root.iterdir() if e.is_dir()]
        except OSError:
            continue
        if any(e.name.casefold() == new.casefold() for e in entries):
            raise FolderNameTaken(new)
        plan.extend((e, e.with_name(new)) for e in entries if e.name.casefold() == old.casefold())
    done: list[tuple[Path, Path]] = []
    try:
        for src, dest in plan:
            src.rename(dest)
            done.append((src, dest))
    except OSError:
        for src, dest in reversed(done):
            try:
                dest.rename(src)
            except OSError:
                pass
        raise
    return done


@dataclass(frozen=True)
class DialogText:
    """The words of one use of the library. Plain translated strings; the ones with `{...}` in them
    are str.format templates:
      status / status_filtered   {total} {untagged}  /  {shown} {total} {untagged}
      moved                      {name} {series}
      move_failed                {name}
      multi_prompt               {count}
      multi_moved                {count} {series}
      multi_moved_partial        {count} {series} {failed}
    """

    search_placeholder: str
    all: str                    # sidebar: every card
    untagged: str               # sidebar: the cards that aren't in a folder yet
    series_header: str          # sidebar: heading of the folder list
    filter_series: str          # sidebar: placeholder of the folder filter
    unknown_series: str         # under a cover that isn't in a folder yet
    no_cards: str
    status: str
    status_filtered: str
    moved: str
    move_failed: str
    multi_title: str
    multi_prompt: str
    multi_moved: str
    multi_moved_partial: str


def chara_dialog_text() -> DialogText:
    """The window's default words, also the Character tab's: characters sorted into series folders."""
    return DialogText(
        search_placeholder=t("dialog.manual.search_placeholder"),
        all=t("dialog.manual.all"),
        untagged=t("dialog.manual.untagged"),
        series_header=t("dialog.manual.series_header"),
        filter_series=t("dialog.manual.filter_series"),
        unknown_series=t("dialog.manual.unknown_series"),
        no_cards=t("dialog.manual.no_cards"),
        status=t("dialog.manual.status"),
        status_filtered=t("dialog.manual.status_filtered"),
        moved=t("dialog.manual.moved"),
        move_failed=t("dialog.manual.move_failed"),
        multi_title=t("dialog.manual.multi_title"),
        multi_prompt=t("dialog.manual.multi_prompt"),
        multi_moved=t("dialog.manual.multi_moved"),
        multi_moved_partial=t("dialog.manual.multi_moved_partial"),
    )


# assign(item, text) -> (new path, series folder it ended up in), or None if it couldn't be moved
AssignFn = Callable[[CharaItem, str], "tuple[Path, str] | None"]


@dataclass
class LibraryTab:
    """One library of a `library_dialog()`.

    label        the tab's text
    items        the cards it shows
    suggest      text typed so far -> series names to offer (best first)
    assign       (item, text typed) -> (new path, series folder) after moving the card there, or
                 None if it couldn't be done. The dialog only shows; this does the moving.
    text         the sentences of this library (default: Group Characters')
    cover_ratio  cover height / width (default: a character card's portrait; scenes are landscape)
    finish       called once when the window is gone, also if it failed: whatever the task has to
                 tidy up after the moves (it saves its caches here). Optional.
    key          what the window remembers the tab's sort and size under ("scene", "chara",
                 "outfit"): stable, unlike the translated label
    guids        card file -> the GUIDs of the mods it uses (what the mod dependencies sidebar
                 lists); None: the tab has no such sidebar content
    folder_renamed  (old name, new name, {old path: new path}) after a folder was renamed on disk:
                 the tab brings its suggestions and caches along. Optional.
    guid_index   the GUIDs of every card of the tab at once ({str(path): GUIDs}), read through the
                 incremental on-disk per-file GUID cache (what the mods filter needs for all
                 cards); None: the filter falls back to `guids`, one card at a time
    can_extract  the cards are Studio scenes whose characters can be extracted: the tab gets a To
                 Extract list (sidebar entry, right-click entry and shortcut)
    """

    label: str
    items: Sequence[CharaItem]
    suggest: Callable[[str], list[str]]
    assign: AssignFn
    text: DialogText | None = None
    cover_ratio: float = COVER_RATIO
    finish: Callable[[], None] | None = None
    key: str = ""
    guids: Callable[[Path], Sequence[str]] | None = None
    guid_index: Callable[[], Mapping[str, Sequence[str]]] | None = None
    folder_renamed: Callable[[str, str, Mapping[Path, Path]], None] | None = None
    can_extract: bool = False
