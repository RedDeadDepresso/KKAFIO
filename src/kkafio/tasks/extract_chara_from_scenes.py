# coding:utf-8
"""
extract_chara_from_scenes.py — Save the characters inside Studio scenes as
character cards.

Every character object in each scene in ScenePaths (scene PNGs and/or folders of them) is written out as its own
card PNG (the card picture is the character's face thumbnail). Only the sexes
ticked in the option are extracted: Female, Male, or both.

Where the cards go:
  * CharaDir set        -> every extracted card goes into that one folder.
  * CharaDir left blank -> the game's chara folders: females into
                           UserData/chara/female, males into UserData/chara/male.
                           (Pointing CharaDir at UserData/chara itself means the
                           same thing, as for the other chara tasks.)
"""

import copy
import os
import re
from pathlib import Path

from kkafio.core.errors import InputError
from kkafio.core.logger import logger
from kkafio.tasks.base_task import BaseTask, expand_png_inputs

TAG = "EXTRACT"

_SEX_MALE, _SEX_FEMALE = 0, 1
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _clean(text: str) -> str:
    return _INVALID_CHARS.sub("", text or "").strip().strip(".")


class ExtractCharaFromScenes(BaseTask):
    def __init__(self, config, file_manager, settings: dict | None = None):
        """`settings` replaces the ExtractCharaFromScenes config section — used by Organize Library, which
        hands this task the scenes left in its To Extract list together with its own options."""
        super().__init__(config, file_manager)
        cfg = settings if settings is not None else self.config.extract_chara_from_scenes
        self.scene_paths: list[str] = cfg.get("ScenePaths", [])
        self.female     : bool      = cfg.get("Female", True)
        self.male       : bool      = cfg.get("Male", False)
        self.chara_dir_str: str     = cfg.get("CharaDir", "")

    # ------------------------------------------------------------------

    def _output_dirs(self) -> dict[int, Path]:
        """{sex: folder} for each sex that is being extracted."""
        game = self.config.game_path
        female, male = Path(game["charaFemale"]), Path(game["charaMale"])
        custom = (self.chara_dir_str or "").strip()

        if not custom:
            dirs = {_SEX_FEMALE: female, _SEX_MALE: male}
        else:
            folder = Path(custom)
            if os.path.normcase(os.path.realpath(folder)) == \
                    os.path.normcase(os.path.realpath(female.parent)):
                dirs = {_SEX_FEMALE: female, _SEX_MALE: male}
            else:
                dirs = {_SEX_FEMALE: folder, _SEX_MALE: folder}

        wanted = {sex: path for sex, path in dirs.items()
                  if (sex == _SEX_FEMALE and self.female) or (sex == _SEX_MALE and self.male)}
        for path in wanted.values():
            path.mkdir(parents=True, exist_ok=True)
        return wanted

    @staticmethod
    def _unique(folder: Path, stem: str) -> Path:
        dest = folder / f"{stem}.png"
        n = 1
        while dest.exists():
            dest = folder / f"{stem}_{n}.png"
            n += 1
        return dest

    @staticmethod
    def _char_name(chara) -> str:
        try:
            p = chara["Parameter"]
            name = f"{p['lastname']}{p['firstname']}"
        except Exception:
            name = ""
        return _clean(name) or "Unnamed"

    # ------------------------------------------------------------------

    def run(self) -> None:
        if not (self.female or self.male):
            raise InputError("Select at least one of Female / Male to extract.", tag=TAG)
        scenes = expand_png_inputs(TAG, self.scene_paths)
        if not scenes:
            raise InputError("No scenes selected. Add scene PNGs or folders to Scene Paths in MXU.", tag=TAG)

        from kkloader import KoikatuSceneData

        out_dirs = self._output_dirs()
        wanted = ", ".join(n for n, on in (("Female", self.female), ("Male", self.male)) if on)
        logger.info(TAG, f"Extracting: {wanted}")

        saved = skipped_sex = failed_scenes = 0
        for scene_path in scenes:
            logger.line()
            logger.info("SCENE", scene_path.name)
            if not scene_path.is_file():
                logger.error(TAG, f"File not found: {scene_path}")
                failed_scenes += 1
                continue
            try:
                scene = KoikatuSceneData.load(str(scene_path))
                found = list(scene.walk(object_type=KoikatuSceneData.CHARACTER))
            except Exception as e:
                logger.error(TAG, f"Could not read {scene_path.name}: {e}")
                failed_scenes += 1
                continue

            count = 0
            for _, obj_info in found:
                try:
                    chara = obj_info["data"]["character"]
                    sex = int(chara["Parameter"]["sex"])
                except Exception as e:
                    logger.warning(TAG, f"Skipped a character that could not be read: {e}")
                    continue
                folder = out_dirs.get(sex)
                if folder is None:
                    skipped_sex += 1
                    continue
                try:
                    # Use the face thumbnail as the card picture.
                    chara.image = copy.deepcopy(chara.face_image)
                    dest = self._unique(folder, f"{self._char_name(chara)}_{scene_path.stem}")
                    chara.save(str(dest))
                except Exception as e:
                    logger.error(TAG, f"Could not save a character from {scene_path.name}: {e}")
                    continue
                logger.success(TAG, f"{dest.name} -> {folder}")
                count += 1
            saved += count
            if not count:
                logger.info(TAG, "No matching characters in this scene")

        logger.line()
        extra = f"{skipped_sex} skipped (other sex)" if skipped_sex else None
        if failed_scenes:
            extra = (extra + ", " if extra else "") + f"{failed_scenes} scene(s) failed"
        logger.success(TAG, f"Done - {saved} character(s) extracted"
                            + (f" ({extra})" if extra else ""))
