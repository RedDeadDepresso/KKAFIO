"""
delete_cards.py — Send character cards, coordinate cards (or Studio scenes)
                   and their associated files to the bin.
"""



from pathlib import Path

from send2trash import send2trash

from kkafio.tasks.base_task import BaseTask
from kkafio.cards.mods.zipmods import is_modpack_protected, local_mods_map, resolve_paths
from kkafio.cards.chara.outfits import build_coord_cache, find_matching_coords
from kkafio.cards.mods.parsing import (
    parse_chara_guids, parse_coord_guids, parse_scene_guids, payload_of,
)
from kkafio.cards.mods.shared_mods import find_guids_in_use, keep_unshared, path_key
from kkafio.cards.classifier import CardType, get_card_type, is_coordinate
from kkafio.core.logger import logger
from kkafio.indices.modpack import load_modpack_index


class DeleteCards(BaseTask):
    def __init__(self, config, file_manager, settings: dict | None = None):
        """`settings` replaces the DeleteCards config section — used by tasks
        that hand DeleteCards a list of cards together with their own copy of
        its options (Review Similar Characters)."""
        super().__init__(config, file_manager)
        cfg = settings if settings is not None else self.config.delete_cards
        self.content_paths      : list[str] = cfg.get("ContentPaths", [])
        self.check_shared_mods  : bool      = cfg.get("CheckSharedMods", True)
        self.auto_resolve       : bool      = cfg.get("AutoResolve", True)
        self.use_cache          : bool      = cfg.get("UseCache", True)
        self.include_coordinates: bool      = cfg.get("IncludeCoordinates", True)
        self.mods_dir_str       : str       = cfg.get("ModsDir", "")
        self.chara_dir_str      : str       = cfg.get("CharaDir", "")
        # Only set by tasks that call DeleteCards themselves (Review Similar Characters): an
        # explicit list of chara folders for the shared-mod check, replacing CharaDir.
        self.chara_dirs_override: list[str] | None = cfg.get("CharaDirs")
        self.scene_dir_str      : str       = cfg.get("SceneDir", "")
        self.coord_dir_str      : str       = cfg.get("CoordDir", "")
        # {mods_dir: {guid: path}} — built once per distinct mods_dir and
        # reused for every card, instead of re-scanning/re-validating the
        # whole mods folder from scratch on every single card. Entries are
        # removed in-memory as their zipmods get deleted during the run, so
        # later cards in the same run still see an accurate picture without
        # ever touching disk again.
        self._local_mods_maps: dict[Path, dict[str, Path]] = {}
        # {coord_dir: {path_str: outfit digest}} — same idea as
        # _local_mods_maps, for the coordinate-matching cache.
        self._local_coord_maps: dict[Path, dict[str, str]] = {}

    def _get_local_mods_map(self, mods_dir: Path) -> dict[str, Path]:
        mods_dir = mods_dir.resolve()
        cached = self._local_mods_maps.get(mods_dir)
        if cached is not None:
            return cached

        guid_map = local_mods_map(mods_dir, include_modpack=False, use_cache=self.use_cache)
        self._local_mods_maps[mods_dir] = guid_map
        return guid_map

    def _get_coord_map(self, coord_dir: Path) -> dict[str, str]:
        coord_dir = coord_dir.resolve()
        cached = self._local_coord_maps.get(coord_dir)
        if cached is not None:
            return cached

        coord_map = build_coord_cache(coord_dir, use_cache=self.use_cache)
        self._local_coord_maps[coord_dir] = coord_map
        return coord_map

    def _plan_card(self, content_path: Path, game_base: Path,
                   mods_ov: Path | None, coord_ov: Path | None) -> dict:
        """Phase 1: work out which card/coordinate files go with
        `content_path` and which mod GUIDs they reference. Does NOT look at
        mods yet — that has to wait until every card in the batch has been
        planned, so the shared-mod check knows the complete set of files that
        are about to be deleted (including bundled coordinates)."""
        logger.info("DELETE", f"Processing: {content_path.name}")

        raw       = content_path.read_bytes()
        card_type = get_card_type(raw)
        is_scene  = card_type == CardType.SCENE
        is_chara  = card_type in (CardType.KK, CardType.KKSP, CardType.KKS) and not is_scene
        is_coord  = card_type == CardType.UNKNOWN and is_coordinate(raw)
        payload   = payload_of(raw)          # parsed below without reading the file again

        mods_dir, coord_dir = resolve_paths(
            content_path, game_base, self.auto_resolve, mods_ov, coord_ov)

        files: list[Path] = [content_path]
        coord_guids: set[str] = set()

        if is_scene:
            own_guids = parse_scene_guids(content_path, payload=payload)
            logger.info("DELETE", "  Scene — skipping coordinate matching")
        elif is_coord:
            own_guids = parse_coord_guids(content_path, payload=payload)
            logger.info("DELETE", "  Coordinate card — bundling its own mods only")
        elif is_chara:
            try:
                own_guids = parse_chara_guids(content_path, payload=payload)
            except Exception as e:
                # A corrupt/truncated/unusual card must not abort the whole
                # batch. Its mods are simply left alone (the safe direction).
                own_guids = []
                logger.warning("DELETE",
                    f"  Could not read mod GUIDs from {content_path.name}: {e} "
                    "— card will be deleted but its mods will be left in place")

            if not self.include_coordinates:
                logger.info("DELETE", "  IncludeCoordinates disabled — skipping coordinate matching")
            elif coord_dir and coord_dir.exists():
                from kkloader import KoikatuCharaData
                try:
                    kc = KoikatuCharaData.load(raw)
                    coord_map = self._get_coord_map(coord_dir)
                    coord_paths = find_matching_coords(kc, coord_map)
                    logger.info("DELETE", f"  Matching coordinates: {len(coord_paths)}")
                    for cp in coord_paths:
                        logger.info("DELETE", f"    {cp.name}")
                    files.extend(coord_paths)
                except Exception as e:
                    logger.error("DELETE", f"  Could not match coords: {e}")
            else:
                logger.info("DELETE", "  Coordinate directory not available — skipping")

            for f in files[1:]:
                coord_guids.update(parse_coord_guids(f))
        else:
            own_guids = []
            logger.warning("DELETE", "  Unrecognized card type — deleting file as-is, no mods scanned")

        return {
            "content_path": content_path,
            "files":        files,
            "all_guids":    set(own_guids) | coord_guids,
            "mods_dir":     mods_dir,
        }

    def _resolve_mods(self, plan: dict,
                      guids_in_use_elsewhere: set[str] | None) -> list[Path]:
        """Phase 2: find the zipmods that can be deleted along with a planned
        card, skipping modpack mods and mods still used by any card that is
        NOT part of this deletion batch."""
        mods_dir  = plan["mods_dir"]
        all_guids = plan["all_guids"]

        if not (mods_dir and mods_dir.exists() and all_guids):
            if not mods_dir:
                logger.info("DELETE", "  Mods directory not available — skipping mod lookup")
            return []

        logger.info("DELETE",
            f"  Scanning mods ({len(all_guids)} GUIDs needed): {mods_dir}")

        local_map = self._get_local_mods_map(mods_dir)
        # include_modpack is intentionally non-configurable here — never touch modpack mods
        modpack_index = load_modpack_index() or {}

        guid_map: dict[str, Path] = {}
        for guid in all_guids:
            p = local_map.get(guid)
            if is_modpack_protected(guid, p, mods_dir, modpack_index):
                continue  # modpack-provided — never touched by DeleteCards
            if p is not None and p.exists():
                guid_map[guid] = p

        kept_shared = 0
        if guids_in_use_elsewhere is not None:
            free = set(keep_unshared({p: g for g, p in guid_map.items()}, guids_in_use_elsewhere, "DELETE"))
            kept_shared = len(guid_map) - len(free)
            guid_map = {g: p for g, p in guid_map.items() if p in free}

        logger.info("DELETE",
            f"  Zipmods found: {len(guid_map)}  "
            f"missing: {len(all_guids - set(guid_map.keys()) - (guids_in_use_elsewhere or set()) - set(modpack_index))}"
            + (f"  kept (shared): {kept_shared}" if kept_shared else ""))

        # Reflect the deletions in the in-memory map so later cards in
        # this same run don't need to re-scan the mods folder to see
        # that these are now gone.
        for guid in guid_map:
            local_map.pop(guid, None)

        return list(guid_map.values())

    def _expand_inputs(self) -> list[Path]:
        """Turn the input rows (PNG files and/or folders) into a flat, de-duplicated
        list of PNG cards. A folder contributes every .png in it, subfolders
        included. Rows that are neither a PNG file nor a folder are reported."""
        cards: list[Path] = []
        seen: set[str] = set()

        def add(path: Path) -> None:
            key = path_key(path)
            if key not in seen:
                seen.add(key)
                cards.append(path)

        for entry in self.content_paths:
            if not entry or not str(entry).strip():
                continue
            path = Path(str(entry).strip())
            if path.is_dir():
                found = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() == ".png")
                logger.info("DELETE", f"Folder {path}: {len(found)} PNG file(s)")
                for p in found:
                    add(p)
            elif path.is_file():
                if path.suffix.lower() == ".png":
                    add(path)
                else:
                    logger.warning("DELETE", f"Skipping {path}: only .png cards and folders are accepted")
            else:
                logger.error("DELETE", f"Not found: {path}")
        return cards

    def run(self) -> None:
        content_paths = self._expand_inputs()
        if not content_paths:
            logger.error("DELETE", "No character cards, coordinates, scenes, or folders specified")
            return

        game_base = Path(self.config.config_data["Core"]["GamePath"])
        mods_ov   = Path(self.mods_dir_str)  if self.mods_dir_str  else None
        coord_ov  = Path(self.coord_dir_str) if self.coord_dir_str else None

        # Phase 1 — plan every card (which coordinate files go with it, which
        # GUIDs it needs) before touching mods, so the shared-mod check can
        # exclude the *complete* set of files about to be deleted.
        plans: list[dict] = []
        for content_path in content_paths:
            if not content_path.is_file():
                logger.error("DELETE", f"Not found: {content_path}")
                continue
            self.log_start("DELETE")
            try:
                plans.append(self._plan_card(content_path, game_base, mods_ov, coord_ov))
            except Exception as e:
                logger.error("DELETE", f"Skipping {content_path.name}: could not plan deletion: {e}")

        if not plans:
            return

        guids_in_use_elsewhere: set[str] | None = None
        if self.check_shared_mods:
            # Every card AND bundled coordinate about to be deleted — their own
            # GUIDs must not count as "still in use elsewhere".
            exclude = {f for plan in plans for f in plan["files"]}
            chara_dirs = self.chara_dirs_override or ([self.chara_dir_str] if self.chara_dir_str else None)
            guids_in_use_elsewhere = find_guids_in_use(
                "DELETE", self.config.game_path, self.use_cache, exclude, chara_dirs,
                self.scene_dir_str or None, self.coord_dir_str or None)

        # Phase 2 — resolve mods and delete.
        handled: set[str] = set()   # a coordinate can be bundled by several cards
        for plan in plans:
            self.log_start("DELETE")
            logger.info("DELETE", f"Deleting: {plan['content_path'].name}")
            files = plan["files"] + self._resolve_mods(plan, guids_in_use_elsewhere)
            files = [f for f in files if path_key(f) not in handled]
            deleted = 0

            logger.info("DELETE", f"  Sending {len(files)} file(s) to bin:")
            for f in files:
                try:
                    send2trash(str(f))
                    handled.add(path_key(f))
                    logger.removed("DELETE", f.name)
                    deleted += 1
                except Exception as e:
                    logger.error("DELETE", f"  Could not delete {f.name}: {e}")

            self.log_done("DELETE", moved=deleted,
                          skipped=len(files) - deleted)
