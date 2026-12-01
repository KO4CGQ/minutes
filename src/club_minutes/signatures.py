"""The fonts a typed signature may be in, on the membership application's PDF and the pages that show it. The font files
(SIL Open Font License, each with its license text) are in static/fonts; what was signed keeps the font it was signed in."""
from __future__ import annotations

import hashlib
import secrets
from pathlib import Path

HERE = Path(__file__).parent
PLAIN = "plain"
# key: (name, file, size in points on the PDF: the fonts' letters differ in height)
FONTS = {
    "delafield": ("Mrs Saint Delafield", "MrsSaintDelafield-Regular.ttf", 23),
    "muellerhoff": ("Herr Von Muellerhoff", "HerrVonMuellerhoff-Regular.ttf", 23),
    "dafoe": ("Mr Dafoe", "MrDafoe-Regular.ttf", 19),
    "sacramento": ("Sacramento", "Sacramento-Regular.ttf", 21),
    "reenie": ("Reenie Beanie", "ReenieBeanie.ttf", 22),
    "madi": ("Ms Madi", "MsMadi-Regular.ttf", 20),
    "cedarville": ("Cedarville Cursive", "Cedarville-Cursive.ttf", 16),
    "whisper": ("Whisper", "Whisper-Regular.ttf", 22),
    PLAIN: ("Plain italic", None, 17),
}
_HAND = [k for k, (_, f, _size) in FONTS.items() if f]


def pick() -> str:
    """A handwriting font at random, for someone who hasn't chosen."""
    return secrets.choice(_HAND)


def assigned(mid: str | None) -> str:
    """The font a member who hasn't chosen signs in: random, but always the same one for them."""
    return _HAND[hashlib.sha256((mid or "").encode()).digest()[0] % len(_HAND)]


def css(url, keys=FONTS) -> str:
    """@font-face and a class (sf-<key>) for each font (or those in keys). url: a font's file name -> where it's read from."""
    return "\n".join((f'@font-face {{ font-family: "sf-{k}"; src: url("{url(f)}") format("truetype"); font-display: swap; }} ' if f else "")
                     + f".sf-{k} {{ font-family: {f'\"sf-{k}\", cursive' if f else 'serif'}; font-style: {'normal' if f else 'italic'}; font-size: {size}pt; line-height: 1.15; }}"
                     for k, (_, f, size) in FONTS.items() if k in keys)


def pdf_css(keys) -> str:
    return css(lambda f: (HERE / "static" / "fonts" / f).as_uri(), keys)


def page_css() -> str:
    return css(lambda f: f"/static/fonts/{f}")
