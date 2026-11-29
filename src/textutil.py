"""Readable-text helpers for answer keys and audio transcripts.

The English File PDFs embed several private-use-area (PUA) glyphs and stray
control characters that have no Unicode meaning outside their original font,
so a browser renders them as ``□`` boxes.  Gate 4B diagnosed *all four*
manifests (05..08) and found exactly these offenders:

    U+0007  x455   BEL control char left over from the PDF text layer
                   (e.g. 07_advanced 1A wb_answer_key: "1\\t \\x07VOCABULARY FROM")
    U+E100  x232   tick / "correct as is"
    U+E101  x144   tick / "this is the answer"
    U+E073  x10    decorative pointer before "CAN YOU ...?" headings

No U+25A1 / U+FFFD are present, but they are handled defensively anyway.

After :func:`clean_readable_text` not a single PUA glyph, box, replacement or
control character survives in any manifest.
"""

from __future__ import annotations

import re

# PUA glyphs that stand for a check mark -> rendered as a real tick.
_TICK_GLYPHS = (
    "\ue100",  # EFL tick ("correct as is")
    "\ue101",  # EFL tick ("this is the answer")
    "\uf0fc",  # Font Awesome check (square)
    "\uf00c",  # Font Awesome check (solid)
    "\uf00d",  # Font Awesome cross
    "\uf046",  # Font Awesome circle-o
    "\uf058",  # Font Awesome check-circle
    "\u2713",
    "\u2714",
)

# Any remaining private-use glyph is meaningless -> neutral bullet.
_PUA_RE = re.compile(r"[\ue000-\uf8ff]")
# Zero-width helpers: drop them entirely.
_ZWS_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
# Box / replacement characters that would render as "□" -> a plain space.
_BOX_RE = re.compile(r"[\u25a1\u25a0\u25fb\u25fc\u2610\u2612\ufffd]")
# Stray C0/C1 control characters (BEL, VT, FF, ESC, ...) except newline.
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# Runs of spacing characters (tab, unicode spaces, nbsp, plain space) -> one space.
_WS_RE = re.compile(r"[\t\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\xa0 ]+")


def clean_readable_text(text):
    """Return ``text`` with broken glyphs and spacing noise cleaned up.

    * PUA tick glyphs become ``✓``; any other PUA glyph becomes ``•``.
    * Box / replacement characters and stray control chars become a space.
    * Tabs, unicode/NBSP spaces and runs of 2+ spaces collapse to one space.
    * Line breaks are preserved; leading/trailing spaces on each line are
      stripped so there are no dangling spaces at line ends.
    """
    if text is None:
        return None
    s = str(text)

    s = s.replace("\r\n", "\n").replace("\r", "\n")

    for glyph in _TICK_GLYPHS:
        if glyph in s:
            s = s.replace(glyph, "\u2713")

    s = _ZWS_RE.sub("", s)
    s = _PUA_RE.sub("\u2022", s)
    s = _BOX_RE.sub(" ", s)
    s = _CTRL_RE.sub(" ", s)

    lines = s.split("\n")
    cleaned = [_WS_RE.sub(" ", line).strip() for line in lines]
    return "\n".join(cleaned)


def find_bad_chars(text):
    """Return the sorted set of offending code points left in ``text``.

    Used by the audit script to prove that a cleaned string is completely
    free of PUA / box / control characters.
    """
    bad = set()
    for ch in text or "":
        o = ord(ch)
        if 0xE000 <= o <= 0xF8FF:
            bad.add(o)
        elif o in (0x25A1, 0x25A0, 0x25FB, 0x25FC, 0x2610, 0x2612, 0xFFFD):
            bad.add(o)
        elif o < 0x20 and o != 0x0A:
            bad.add(o)
        elif 0x7F <= o <= 0x9F:
            bad.add(o)
    return sorted(bad)
