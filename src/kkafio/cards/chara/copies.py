"""
copies.py — Recognise the Koikatsu and Koikatsu Sunshine copies of one character.

The two copies can't be matched by file name, file bytes or cover image: saving a
card in the other game gives it a new timestamp and a new cover, reorders the
outfit slots, rewrites the plugin data and can nudge the body sliders. What does
carry over, and is compared here:

  * the profile: names, sex, personality, blood type and birthday,
  * the face sliders,
  * the hair colours,
  * the outfits (see chara_outfit_digests, which already ignores the KKS-only
    fields and the outfit's slot number).

The profile and hair colours must be equal. Each face slider may differ a little,
and most distinct outfits (of the card that has fewer) must be on the other card,
since one may have been edited or converted imperfectly. Items that a KK card takes
from a "kks." mod count as the built-in KKS items.

The matching errs towards "not a copy", because a match can get a card deleted.
"""

from __future__ import annotations

from dataclasses import dataclass

from kkloader import KoikatuCharaData

from kkafio.cards.chara.outfits import chara_outfit_digests
from kkafio.core.logger import logger

_PROFILE_FIELDS = ("lastname", "firstname", "nickname", "sex", "personality",
                   "bloodType", "birthMonth", "birthDay")

_HAIR_COLOR_FIELDS = ("baseColor", "startColor", "endColor")

_FACE_TOLERANCE = 0.03    # largest difference allowed in any one face slider
_OUTFIT_PERCENT = 70      # share of the smaller card's outfits that must be shared


@dataclass(frozen=True)
class CopySignature:
    identity: tuple              # profile, hair colours (compared exactly)
    outfits: frozenset[str]      # outfit digests
    face: tuple[float, ...] = ()   # face sliders (compared with a tolerance)

    def matches(self, other: CopySignature) -> bool:
        if self.identity != other.identity or len(self.face) != len(other.face):
            return False
        if any(abs(a - b) > _FACE_TOLERANCE for a, b in zip(self.face, other.face)):
            return False
        shared = len(self.outfits & other.outfits)
        smaller = min(len(self.outfits), len(other.outfits))
        return shared * 100 >= smaller * _OUTFIT_PERCENT


def _rounded(values) -> tuple:
    return tuple(round(float(v), 3) for v in values)


def copy_signature(data: bytes, name: str = "") -> CopySignature | None:
    """The signature of a chara card's bytes, or None if the card can't be read
    (which makes it nobody's copy)."""
    try:
        kc = KoikatuCharaData.load(data)
        profile = tuple(kc["Parameter"][f] for f in _PROFILE_FIELDS)
        face = tuple(float(v) for v in kc["Custom"]["face"]["shapeValueFace"])
        hair = tuple(_rounded(part[f]) for part in kc["Custom"]["hair"]["parts"]
                     for f in _HAIR_COLOR_FIELDS)
        outfits = frozenset(chara_outfit_digests(kc, kks_mods_as_builtin=True))
        return CopySignature((profile, hair), outfits, face)
    except Exception as e:
        logger.warning("SCRIPT", f"Could not compare {name or 'a card'} with other cards: {e}")
        return None


class CopyIndex:
    """The cards of one game, looked up by the signature of a card of the other."""

    def __init__(self) -> None:
        self._by_identity: dict[tuple, list[CopySignature]] = {}

    def add(self, signature: CopySignature | None) -> None:
        if signature is not None:
            self._by_identity.setdefault(signature.identity, []).append(signature)

    def has_copy(self, signature: CopySignature | None) -> bool:
        return signature is not None and any(
            signature.matches(s) for s in self._by_identity.get(signature.identity, ()))
