"""Teacher's-Guide answer extraction (fallback for levels without a published key).

The 01..04 and 06 levels ship no ``*_students_book_answer_keys.pdf``: their
Student-Book answers only exist inline in the Teacher's Guide, inside
``ANSWERS`` / ``SUGGESTED ANSWERS`` blocks of each lesson plan.  Gate 14C
dropped the old hints layer that used to carry this text, so the manifests of
those levels ended up with ``sb_answer_key = null`` and the ``Keys & TG`` tab
fell back to "no answer key for this book/level".

This module rebuilds the same shape the published answer keys have::

    1\\t GRAMMAR past modals
    a\\t 1 must have   2 must have   3 can't have

so :func:`web.app.js::formatAnswerKeyHtml` renders the accordion unchanged.

It reads the Teacher's Guide only; the library folder stays untouched.
"""

from __future__ import annotations

import os
import re
import warnings

warnings.simplefilter("ignore")
import fitz  # noqa: E402

# "1 GRAMMAR past modals: must have, etc." -> (1, "GRAMMAR")
SECTION_RE = re.compile(
    r"^(\d{1,2})\s+"
    r"((?:[A-Z][A-Z0-9&'’/\\-]*)(?:\s+(?:&|OR\b)?\s*[A-Z][A-Z0-9&'’/\\-]*)*)"
    r"(?=\s|$)"
)
# "a Put Sts in pairs..." -> exercise letter for the following ANSWERS block.
LETTER_RE = re.compile(r"^([a-h])\s+[A-Z]")
ANSWER_MARKERS = {
    "ANSWERS",
    "ANSWER",
    "SUGGESTED ANSWERS",
    "SUGGESTED ANSWER",
    "POSSIBLE ANSWERS",
    "POSSIBLE ANSWER",
}
# Instruction / layout lines that end an answers block.
STOP_PREFIXES = (
    "Tell ", "Focus ", "Get ", "Play ", "Check ", "Now ", "Elicit ", "Put ",
    "Ask ", "Give ", "Model ", "Demonstrate ", "Explain ", "Go ", "Point ",
    "Remind ", "Highlight ", "Draw ", "Divide ", "Monitor ", "Listen ",
    "Show ", "See ", "Repeat ", "Do ", "Read ", "Look ", "Say ", "Students ",
    "Sts ", "After ", "Before ", "Alternatively ", "Extension ", "Either ",
    "Then ", "In ", "With ", "For ", "Workbook ", "Audio ", "Video ",
    "VIDEO ", "EXTRA ", "OPTIONAL ", "Photocopiables ", "More materials ",
    "Grammar notes ", "PHOTOCOPIABLE ", "Lesson plan ", "www.", "©",
    "(script", "(Script", "See extracts",
)
PAGE_NUM_RE = re.compile(r"^\d{1,3}$")
UNIT_HEADER_RE = re.compile(r"^(\d{1,2}[A-C]|PE\d+|CE\d+)$")
# "S = Sara, T = Tom, E = Emma" starts a video script, not an answer.
SPEAKER_LEGEND_RE = re.compile(r"^[A-Z]\s*=\s*[A-Z]")
MARKER_CHARS = "\ue072\ue073"


def _clean_line(line: str) -> str:
    return re.sub(r"\s+", " ", line).strip()


def _page_is_revise_and_check(lines) -> bool:
    """True for the ``Revise and Check N&M`` opener page of the TG.

    The last unit of a book runs to the end of the Teacher's Guide, which ends
    with the Revise-and-Check lesson plan + video scripts.  Those pages hold
    test answers that do not belong to the unit, so the scan stops there.
    """
    seen = 0
    for line in lines:
        text = _clean_line(line)
        if not text or PAGE_NUM_RE.match(text):
            continue
        seen += 1
        if seen > 3:
            break
        if text == "Revise and Check":
            return True
    return False


def extract_unit_answers(tg_path, start_page, end_page=None):
    """Return the answers text of one unit, or ``None`` when nothing was found.

    ``start_page`` is the 1-based PDF page of the unit's lesson-plan header
    (``tg_page_start``); ``end_page`` is the next unit's start (exclusive) or
    ``None`` for the last unit of the book.
    """
    if not tg_path or not os.path.isfile(tg_path) or not start_page:
        return None
    with fitz.open(tg_path) as doc:
        total = doc.page_count
        start = max(1, int(start_page))
        end = min(int(end_page) if end_page else total + 1, total + 1)
        if start >= end:
            return None

        blocks = []          # [(section_no, section_head, letter, [lines])]
        section = None       # (no, head)
        letter = None
        collecting = False
        current = None
        saw_answer = False

        def start_block():
            nonlocal current, saw_answer
            # An ``ANSWERS`` block that appears before the first "1 GRAMMAR"
            # header (e.g. the one-page 12B lesson) is still the unit's key.
            if section is None:
                current = (1, "ANSWERS", letter, [])
            else:
                current = (section[0], section[1], letter, [])
            blocks.append(current)
            saw_answer = True

        for pno in range(start - 1, end - 1):
            raw_lines = doc[pno].get_text("text").splitlines()
            if saw_answer and _page_is_revise_and_check(raw_lines):
                break
            for raw in raw_lines:
                line = raw.strip()
                if not line:
                    continue
                if line in ANSWER_MARKERS:
                    collecting = True
                    start_block()
                    continue
                if UNIT_HEADER_RE.match(line) or PAGE_NUM_RE.match(line):
                    collecting = False
                    continue
                if line.startswith("www.") or line.startswith("©"):
                    collecting = False
                    continue
                if any(ch in line for ch in MARKER_CHARS):
                    collecting = False
                    continue
                sm = SECTION_RE.match(line)
                if sm and not line[:1].islower():
                    collecting = False
                    section = (int(sm.group(1)), _clean_line(sm.group(2)))
                    letter = None
                    continue
                lm = LETTER_RE.match(line)
                if lm:
                    collecting = False
                    letter = lm.group(1)
                    continue
                if SPEAKER_LEGEND_RE.match(line):
                    collecting = False
                    continue
                if any(line.startswith(p) for p in STOP_PREFIXES):
                    collecting = False
                    continue
                if not collecting or current is None:
                    continue
                text = _clean_line(line)
                if text:
                    current[3].append(text)

    # --- serialise in the published-answer-key shape ------------------------
    out = []
    last_section = None
    last_letter = None
    for no, head, letter, lines in blocks:
        if not lines:
            continue
        if (no, head) != last_section:
            out.append("%d\t %s" % (no, head))
            last_section = (no, head)
            last_letter = None
        if letter and letter != last_letter:
            out.append("")  # let the app start a fresh exercise group
            last_letter = letter
        if letter:
            out.append("%s\t %s" % (letter, lines[0]))
            out.extend(lines[1:])
        else:
            out.extend(lines)
    text = "\n".join(out).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text or None


def backup_if_empty(path, text):
    """True when ``text`` should be used as a fallback for ``path``."""
    return bool(text)
