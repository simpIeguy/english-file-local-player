"""Grammar Bank answer keys (``*answer_keys_grammar*.pdf``) for every level.

Each level ships a small ``Teacher's Resources/Answer Keys/
*answer_keys_grammar*.pdf`` PDF with the answers of the back-of-book Grammar
Bank, grouped per unit (``1A``, ``1B`` .. ``12C``).  Gate 14G folds those
answers into the manifest's ``sb_answer_key`` under an explicit
``GRAMMAR BANK <UNIT>`` section so the ``Keys & TG`` accordion can show them.

The PDF is a two-column spread: a naive ``get_text("text")`` returns the right
column before the left one, which splits a unit that wraps from the bottom of
the left column to the top of the right one (e.g. 06 ``3B``).  We therefore
read the positioned text *blocks*, filter the page number / page title, detect
the column break and walk the blocks in real reading order.

A unit starts with a single block such as ``"9B  uncountable and plural
nouns"``; when the topic is long (``"3B  the position of adverbs and adverbial
phrases"``) the block wraps to a second line whose tail must NOT be mistaken
for an answer.  Working per block (not per line) and dropping the whole header
block keeps the answers clean.

SOURCE_ROOT stays strictly read-only; this module only reads a PDF.
"""

from __future__ import annotations

import re
import warnings
from collections import OrderedDict
from pathlib import Path

warnings.simplefilter("ignore")
import fitz  # noqa: E402

try:  # works as ``src.grammar_bank_keys`` and as a top-level import
    from .textutil import clean_readable_text
except ImportError:  # pragma: no cover - direct execution fallback
    from textutil import clean_readable_text  # type: ignore

GRAMMAR_KEY_GLOB = "*answer_keys_grammar*.pdf"

# "9B  uncountable and plural nouns" -> unit 9B.  No ``$`` anchor: the topic
# may wrap onto a second line inside the same block.
UNIT_HEADER_RE = re.compile(r"^(\d{1,2})([A-C])\s+\S")
# Front-matter blocks / worksheet sections that are NOT a Grammar Bank unit.
STOP_HEADER_RE = re.compile(r"^(Introduction|Revision)\b", re.IGNORECASE)
PAGE_NO_RE = re.compile(r"^\d{1,3}$")
TITLE_RE = re.compile(r"^Grammar\s+(activity\s+)?answers$", re.IGNORECASE)

_LEAD_NOISE = "\x07\ue100\ue101\u2002 \t"
_PART_RE = re.compile(r"^([a-h])[ \t]+(.*)$")
_ANSWER_RE = re.compile(r"^(?:\d|[\ue100\ue101✓])")


def _is_answer_start(line) -> bool:
    """True when ``line`` begins an answer (number, part letter+number, tick).

    Used to skip the *topic* lines that follow a wrapped unit header inside the
    05-style blocks (e.g. ``"9B  third conditional ...\npast perfect\na 3 ..."``):
    ``"past perfect"`` is not an answer and is dropped, while ``"a 3 ..."`` is.
    """
    s = (line or "").strip().lstrip(_LEAD_NOISE)
    if not s:
        return False
    part = _PART_RE.match(s)
    if part:
        s = part.group(2).lstrip(_LEAD_NOISE)
    return bool(_ANSWER_RE.match(s))


def find_grammar_key_pdf(level_dir):
    """Return the Grammar Bank answer-key PDF of a level, or ``None``.

    The 01 level spells the folder ``Answer keys`` (lower-case ``k``); the
    others use ``Answer Keys``.  A recursive glob keeps both working and never
    matches the ``tg_pcm_grammar_*.pdf`` worksheets.
    """
    base = Path(level_dir)
    if not base.is_dir():
        return None
    matches = sorted(p for p in base.rglob(GRAMMAR_KEY_GLOB) if p.is_file())
    return matches[0] if matches else None


def _page_blocks_ordered(page):
    """Return the text blocks of ``page`` in left-column then right-column order."""
    blocks = []
    for raw in page.get_text("blocks"):
        x0, y0, text = raw[0], raw[1], raw[4]
        body = text.strip()
        if not body:
            continue
        if PAGE_NO_RE.match(body) or TITLE_RE.match(body):
            continue
        blocks.append((x0, y0, body))
    if not blocks:
        return []

    xs = sorted({round(b[0], 1) for b in blocks})
    split = None
    if len(xs) >= 2:
        best_gap, best_at = 0.0, None
        for left, right in zip(xs, xs[1:]):
            gap = right - left
            if gap > best_gap:
                best_gap, best_at = gap, (left + right) / 2.0
        if best_gap >= 40.0 and best_at is not None:
            if any(b[0] < best_at for b in blocks) and any(
                b[0] >= best_at for b in blocks
            ):
                split = best_at

    def column(block):
        return 0 if split is None or block[0] < split else 1

    blocks.sort(key=lambda b: (column(b), b[1], b[0]))
    return [b[2] for b in blocks]


def extract_grammar_bank_keys(pdf_path):
    """Parse a Grammar Bank answer-key PDF into ``{unit_id: answer_text}``."""
    if not pdf_path:
        return {}
    result = OrderedDict()
    current = None
    with fitz.open(str(pdf_path)) as doc:
        for pno in range(doc.page_count):
            for block in _page_blocks_ordered(doc[pno]):
                head = block.splitlines()[0].strip() if block else ""
                if STOP_HEADER_RE.match(head):
                    current = None
                    continue
                match = UNIT_HEADER_RE.match(block)
                if match:
                    current = match.group(1) + match.group(2)
                    result.setdefault(current, [])
                    # A 06-style header block holds only the (possibly wrapped)
                    # topic; a 05-style one continues with the answers right
                    # below it.  Drop the header line + its orphan topic tail.
                    tail = block.splitlines()[1:]
                    pos = 0
                    while pos < len(tail) and not _is_answer_start(tail[pos]):
                        pos += 1
                    tail = tail[pos:]
                else:
                    if current is None:
                        continue
                    tail = block.splitlines()
                lines = [clean_readable_text(ln) for ln in tail]
                result[current].extend(ln for ln in lines if ln)

    out = {}
    for unit_id, lines in result.items():
        text = "\n".join(lines).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        if text:
            out[unit_id] = text
    return out


def grammar_bank_section(unit_id, answer_text) -> str:
    """The ``\\n\\nGRAMMAR BANK <UNIT>\\n...`` block appended to a unit key."""
    body = (answer_text or "").strip()
    if not body:
        return ""
    return "GRAMMAR BANK %s\n%s" % (unit_id, body)


def append_grammar_bank(sb_text, unit_id, answer_text) -> str:
    """Append (or replace) a unit's Grammar Bank block at the end of its key.

    Idempotent: an existing block for the same unit is dropped first, so
    re-running the backfill never duplicates the answers.
    """
    section = grammar_bank_section(unit_id, answer_text)
    base = (sb_text or "").rstrip()
    marker = "GRAMMAR BANK %s\n" % unit_id
    idx = base.find("\n\n" + marker)
    if idx != -1:
        base = base[:idx].rstrip()
    if not section:
        return base
    return (base + "\n\n" + section).strip()
