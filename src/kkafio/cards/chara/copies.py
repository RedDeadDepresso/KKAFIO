"""
copies.py — Recognise the Koikatsu and Koikatsu Sunshine copies of one character.

The two copies can't be matched by file name, file bytes or cover image: saving a
card in the other game gives it a new timestamp and a new cover, reorders the
outfit slots, rewrites the plugin data and can nudge the body sliders. What does
carry over, and is compared here:

  * the profile: names, sex, personality, blood type and birthday (must be equal),
  * the face sliders and hair colours (each value may differ a little),
  * the items worn in each outfit (see chara_outfit_items): the clothes must be the
    same and most accessories shared. Colours and positions are ignored, since
    conversion and small edits change them.

Most distinct outfits (of the card that has fewer) must be on the other card. Items
that a KK card takes from a "kks." mod count as the built-in KKS items.

A match can get a card deleted. Because colours are ignored, a recoloured variant of
a character counts as a copy.
"""

from __future__ import annotations

from dataclasses import dataclass

from kkloader import KoikatuCharaData

from kkafio.cards.chara.outfits import chara_outfit_items
from kkafio.core.logger import logger

_PROFILE_FIELDS = ("lastname", "firstname", "nickname", "sex", "personality",
                   "bloodType", "birthMonth", "birthDay")

_HAIR_COLOR_FIELDS = ("baseColor", "startColor", "endColor")

_FACE_TOLERANCE = 0.07    # largest difference allowed in any one face slider
_HAIR_TOLERANCE = 0.05    # largest difference allowed in any one hair colour channel
_ACCESSORY_PERCENT = 80   # share of two outfits' accessories that must be in both
_OUTFIT_PERCENT = 70      # share of the smaller card's outfits that must be shared


@dataclass(frozen=True)
class CopySignature:
    identity: tuple                # profile (compared exactly)
    outfits: frozenset[tuple]      # (clothes, accessories) of each outfit
    face: tuple[float, ...] = ()   # face sliders (compared with a tolerance)
    hair: tuple[float, ...] = ()   # hair colour channels (compared with a tolerance)

    def matches(self, other: CopySignature) -> bool:
        if (self.identity != other.identity
                or not _close(self.face, other.face, _FACE_TOLERANCE)
                or not _close(self.hair, other.hair, _HAIR_TOLERANCE)):
            return False
        fewer, more = sorted((self.outfits, other.outfits), key=len)
        shared = sum(any(_same_outfit(a, b) for b in more) for a in fewer)
        return shared * 100 >= len(fewer) * _OUTFIT_PERCENT


def _close(a: tuple, b: tuple, tolerance: float) -> bool:
    # The margin keeps a difference of exactly the tolerance in, despite float error.
    return len(a) == len(b) and all(abs(x - y) <= tolerance + 1e-6 for x, y in zip(a, b))


def _same_outfit(a: tuple, b: tuple) -> bool:
    (clothes_a, accessories_a), (clothes_b, accessories_b) = a, b
    either = accessories_a | accessories_b
    both = accessories_a & accessories_b
    return clothes_a == clothes_b and len(both) * 100 >= len(either) * _ACCESSORY_PERCENT


def copy_signature(data: bytes, name: str = "") -> CopySignature | None:
    """The signature of a chara card's bytes, or None if the card can't be read
    (which makes it nobody's copy)."""
    try:
        kc = KoikatuCharaData.load(data)
        profile = tuple(kc["Parameter"][f] for f in _PROFILE_FIELDS)
        face = tuple(float(v) for v in kc["Custom"]["face"]["shapeValueFace"])
        hair = tuple(float(v) for part in kc["Custom"]["hair"]["parts"]
                     for f in _HAIR_COLOR_FIELDS for v in part[f])
        outfits = frozenset(chara_outfit_items(kc, kks_mods_as_builtin=True))
        return CopySignature(profile, outfits, face, hair)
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
