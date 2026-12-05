"""Gate 5: deterministic indexer for the lower English File levels 01..04.

Isolated companion to :mod:`src.indexer` (which handles 05..08).  It reuses the
shared, already-tested helpers of ``indexer`` lazily (so there is no import
cycle) and produces manifests with the *same* JSON schema:

    {level_id, folder_name, display_name, books, units, audio, video}

Differences from 05..08 that this module handles (all evidence-based, see
``audit/inspect_01_04.txt``):

* ``01/02/04`` have a Student Book PDF outline, so ``sb_page_start`` /
  ``wb_page_start`` are the exact 1-based PDF pages taken from ``get_toc()``.
  ``03`` has no SB outline (its SB has no text layer either); only
  ``wb_page_start`` can be filled and ``sb_page_start`` stays ``null``.
* Lower Teacher's Guides do not use the ``top of p.N`` phrase, so the 05..08
  extractor finds nothing for ``01/02/04`` (their ``sb_printed_page_hint`` stays
  ``null``; they already have a precise TOC ``sb_page_start``).  ``03`` has no
  SB outline *and* no text layer, so its ``sb_printed_page_hint`` is instead
  taken from the printed Student Book page numbers of the Teacher's Guide's own
  ``Student Book contents`` spread (``1A`` -> p.8, ``1B`` -> p.10, ...).  That
  is what lets the ``Set Unit Start Here`` button calibrate ``03`` exactly like
  05..08.
* ``Practical English`` episodes (PE1..PE6, PE1..PE5 for ``04``) are promoted to
  full units.  Their ``sb_page_start`` / ``wb_page_start`` come from the SB / WB
  outline (the lower Workbooks *do* carry PE entries), their ``tg_page_start``
  from the ``PE<n>`` lesson-plan header, and — for ``03`` — their printed hint
  from the TG contents.  Units are emitted in chronological order (by SB PDF
  page, or by printed page when there is no outline).  Videos named
  ``ef5e_*_pe<n>_*`` and any PE-page ``U+E072`` audio tracks are bound to the
  matching ``PEn`` unit.
* ``01/02/04`` ship no dedicated Student Book audio-script PDF.  The Teacher's
  Guide does embed the scripts inline though (a standalone ``<U+E072> x.y``
  marker followed by the dialogue), so SB units/transcripts come from the TG.
* ``03`` has a real SB script PDF.
* Workbook audio scripts are only partly shipped: ``01``/``03`` have a
  pronunciation-only ``wb_audio_scripts.pdf``; ``02``/``04`` have none.  Only
  ``01``'s disk names carry the same ``file-track`` label as its script PDF.
  ``03``'s disk files use a flat sequential numbering (``workbook_02..58``)
  that does *not* correspond to the script labels (48 labels vs 57 files, no
  size/length correlation), so its Workbook audio is indexed but left
  unbound (``unit_id = null``).
* ``02``'s ``Audio/SB Audio`` contains four stray ``*_wb_track_7_*`` files;
  they are routed to the Workbook book and dropped as duplicates of the
  canonical ``Audio/WB Audio/..._workbook_7-*`` files.
"""

from __future__ import annotations

import os
import re
import warnings

try:
    from .json_files import write_json
except ImportError:  # standalone scripts
    from json_files import write_json


warnings.simplefilter("ignore")
import fitz  # noqa: E402

try:  # works with `python -m src.indexer_lower`
    from .config import MANIFESTS_DIR
    from .textutil import clean_readable_text
    from . import pdf_renderer
    from .tg_answer_keys import extract_unit_answers
    from .grammar_bank_keys import (
        append_grammar_bank,
        extract_grammar_bank_keys,
        find_grammar_key_pdf,
    )
except ImportError:  # pragma: no cover - fallback for direct execution
    from config import MANIFESTS_DIR
    from textutil import clean_readable_text
    import pdf_renderer  # type: ignore
    from tg_answer_keys import extract_unit_answers  # type: ignore
    from grammar_bank_keys import (  # type: ignore
        append_grammar_bank,
        extract_grammar_bank_keys,
        find_grammar_key_pdf,
    )


# ---------------------------------------------------------------------------
# Level metadata
# ---------------------------------------------------------------------------
LOWER_LEVELS = [
    {
        "folder_name": "01. Beginner",
        "level_id": "01_beginner",
        "display_name": "Beginner",
        "sb_re": r"SB_(\d+)\.(\d+)",
        "wb_re": r"workbook_(\d+)-(\d+)",
        "sb_script_rel": None,  # no dedicated SB script -> Teacher's Guide
        "wb_script_rel": "Teacher's Resources/Methodology & Guides/ef5e_beginner_wb_audio_scripts.pdf",
        "stray_re": None,
    },
    {
        "folder_name": "02. Elementary",
        "level_id": "02_elementary",
        "display_name": "Elementary",
        "sb_re": r"student_book_(\d+)-(\d+)",
        "wb_re": r"workbook_(\d+)-(\d+)",
        "sb_script_rel": None,
        "wb_script_rel": None,
        "stray_re": r"wb_track_(\d+)_(\d+)",
    },
    {
        "folder_name": "03. Pre-Intermediate",
        "level_id": "03_pre_intermediate",
        "display_name": "Pre-Intermediate",
        "sb_re": r"student_book_(\d+)-(\d+)",
        "wb_re": None,
        "wb_seq_re": r"workbook_(\d+)$",
        "sb_script_rel": "Teacher's Resources/Methodology & Guides/ef5e_pre_int_sb_audio_scripts.pdf",
        "wb_script_rel": "Teacher's Resources/Methodology & Guides/ef5e_pre_int_wb_audio_scripts.pdf",
        "stray_re": None,
    },
    {
        "folder_name": "04. Intermediate",
        "level_id": "04_intermediate",
        "display_name": "Intermediate",
        "sb_re": r"student_book_(\d+)-(\d+)",
        "wb_re": r"WB_Track_(\d+)\.(\d+)",
        "sb_script_rel": None,
        "wb_script_rel": None,
        "stray_re": None,
    },
]

TOC_UNIT_RE = re.compile(r"^(\d{1,2})([A-Z])$")
PE_UNIT_RE = re.compile(r"^PE(\d+)$")
UNIT_WORD_RE = re.compile(r"^Unit\s+(\d{1,2})\s*([A-Z])\b\s*-?\s*(.*)$")
UNIT_DASH_RE = re.compile(r"^(\d{1,2})([A-Z])\s*-\s*(.*)$")
# Unit header on a Teacher's Guide lesson-plan page: "1A" / "1B" / "1C" or "PE3".
TG_HEADER_RE = re.compile(r"^(?:(\d{1,2})([A-C])|PE(\d+))$")
# "Practical English - Episode 2: First weeks in London" in a PDF outline.
TOC_PE_RE = re.compile(r"^Practical English\s*-\s*Episode\s+(\d+)\s*:?\s*(.*)$")
# A lesson row in the TG's printed "Student Book contents": "A  All about you".
LETTER_ROW_RE = re.compile(r"^([A-C])[\s\u2002]+(\S.*)$")
# "Practical English p.14" inside the TG's printed "Student Book contents".
TG_PE_REF_RE = re.compile(r"Practical English\s*p\.\s*(\d+)")
BARE_INT_RE = re.compile(r"^(\d{1,3})$")


def _is_unit_id(uid):
    """True for a lesson unit (``1A``..``12C``) or a PE unit (``PE1``..)."""
    return bool(uid) and bool(TOC_UNIT_RE.fullmatch(uid) or PE_UNIT_RE.fullmatch(uid))


def _header_uid(line):
    """Return the unit id for a TG lesson-plan header line, else ``None``."""
    m = TG_HEADER_RE.match(line)
    if not m:
        return None
    if m.group(3):
        return "PE%d" % int(m.group(3))
    return "%d%s" % (int(m.group(1)), m.group(2))

E072 = "\ue072"
TG_MARKER_RE = re.compile(E072 + r"\s*(\d{1,2}\.\d{1,2})\s*$")
TG_OTHER_MARK_RE = re.compile(r"[\ue072\ue073]")
TG_PAREN_RE = re.compile(r"^\(.*\)$")
TG_STOP_RE = re.compile(
    r"^(?:[a-z]\t|EXTRA\b|OPTIONAL\b|ANSWERS?\b|Grammar notes\b|PHOTOCOPIABLE\b|"
    r"VIDEO\b|Audio\b|Workbook\b|For\b|Photocopiables\b|More materials\b|"
    r"Video material\b|Lesson plan\b|"
    r"\d{1,2}\s+[A-Z][A-Z &]{2,}|"
    r"Tell\b|Focus\b|Play\b|Get\b|Elicit\b|Write\b|Put\b|Ask\b|Now\b|Then\b|Give\b|"
    r"Model\b|Demonstrate\b|Explain\b|Go\b|Point\b|Remind\b|Highlight\b|Draw\b|"
    r"Divide\b|Monitor\b|Listen\b|Show\b|See\b|Repeat\b|Do\b|Read\b|Look\b|Check\b|"
    r"Say\b|Students\b|Sts\b|In\b|With\b|After\b|Before\b|Alternatively\b|"
    r"Extension\b|Either\b|Ask\b|Tell\b)"
)


def _idx():
    """Return the sibling ``indexer`` module (lazy -> no import cycle)."""
    try:
        from . import indexer as mod
    except ImportError:  # pragma: no cover - direct execution
        import indexer as mod  # type: ignore
    return mod


# ---------------------------------------------------------------------------
# Outlines
# ---------------------------------------------------------------------------
def parse_toc_units(doc):
    """Return ``{unit_id: {"page": int, "title": str|None}}`` from an outline."""
    result = {}
    for _lvl, title, page in doc.get_toc():
        t = title.strip()
        m = UNIT_WORD_RE.match(t)
        if m:
            uid = "%d%s" % (int(m.group(1)), m.group(2))
            sub = m.group(3).strip() or None
        else:
            m = UNIT_DASH_RE.match(t)
            if not m:
                continue
            uid = "%d%s" % (int(m.group(1)), m.group(2))
            sub = m.group(3).strip() or None
        if uid not in result:
            result[uid] = {"page": int(page), "title": sub}
    return result


def _outline(path):
    if not os.path.isfile(path):
        return {}
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(path)
        result = parse_toc_units(doc)
        doc.close()
    return result


def parse_toc_pe(doc):
    """Return ``{unit_id: {"page", "title"}}`` for Practical English episodes."""
    result = {}
    for _lvl, title, page in doc.get_toc():
        m = TOC_PE_RE.match(title.strip())
        if not m:
            continue
        uid = "PE%d" % int(m.group(1))
        if uid not in result:
            result[uid] = {"page": int(page), "title": m.group(2).strip() or None}
    return result


def _outline_pe(path):
    if not os.path.isfile(path):
        return {}
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(path)
        result = parse_toc_pe(doc)
        doc.close()
    return result


def _chrono_key(unit):
    """Order units by real position: SB PDF page, else printed TG page hint."""
    if unit["sb_page_start"]:
        return (0, int(unit["sb_page_start"]), unit["unit_id"])
    if unit["sb_printed_page_hint"]:
        return (0, int(unit["sb_printed_page_hint"]), unit["unit_id"])
    return (1, 0, unit["unit_id"])


# ---------------------------------------------------------------------------
# Teacher's Guide: SB unit starts + inline audio scripts
# ---------------------------------------------------------------------------
def extract_tg_scripts(tg_path):
    """Return ``{label: {"unit_id": str|None, "transcript": str|None}}``.

    The lower Teacher's Guides print the listening scripts inline: a standalone
    line consisting only of the ``U+E072`` marker and the track label, followed
    by the dialogue, until the next marker or the next instruction paragraph.
    The unit id is taken from the page's lesson-plan header and is carried over
    to continuation pages that do not repeat it.
    """
    blocks = {}
    unit = None
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(tg_path)
        for pno in range(doc.page_count):
            lines = doc[pno].get_text("text").splitlines()
            header = None
            for ln in lines:
                s = ln.strip()
                if not s:
                    continue
                uid_h = _header_uid(s)
                if uid_h is not None:
                    header = uid_h
                    break
            if header is not None:
                unit = header
            cur = None
            for ln in lines:
                s = ln.strip()
                if not s:
                    continue
                m = TG_MARKER_RE.match(s)
                if m:
                    cur = m.group(1)
                    entry = blocks.setdefault(cur, {"unit_id": unit, "lines": []})
                    if entry["unit_id"] is None:
                        entry["unit_id"] = unit
                    continue
                if cur is None:
                    continue
                if TG_OTHER_MARK_RE.search(s) or TG_STOP_RE.match(s):
                    cur = None
                    continue
                entry = blocks.get(cur)
                if entry is not None:
                    if not entry["lines"] and TG_PAREN_RE.match(s):
                        continue
                    entry["lines"].append(s)
        doc.close()

    out = {}
    for label, entry in blocks.items():
        text = clean_readable_text("\n".join(entry["lines"]).strip())
        out[label] = {"unit_id": entry["unit_id"], "transcript": text or None}
    return out


def extract_tg_label_units(tg_path):
    """Map every ``U+E072 x.y`` track label to the unit of its TG page.

    Independent of the inline scripts: some tracks are only referenced (their
    transcript lives in the Student Book), yet we still want a unit for them.
    The unit is carried over to continuation pages without a repeated header.
    """
    out = {}
    unit = None
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(tg_path)
        for pno in range(doc.page_count):
            text = doc[pno].get_text("text")
            header = None
            for ln in text.splitlines():
                s = ln.strip()
                if not s:
                    continue
                uid_h = _header_uid(s)
                if uid_h is not None:
                    header = uid_h
                    break
            if header is not None:
                unit = header
            if unit is None:
                continue
            for m in re.finditer(E072 + r"\s*(\d{1,2})\.(\d{1,2})", text):
                label = "%d.%d" % (int(m.group(1)), int(m.group(2)))
                out.setdefault(label, unit)
        doc.close()
    return out


def index_tg_lower(tg_path):
    """``{unit_id: {"page": 1based, "hint": int|None}}`` for lesson + PE starts.

    Same idea as :func:`indexer.index_tg`, but it also recognises ``PE<n>``
    lesson-plan headers.  The ``top of p.N`` hint is only found in 05..08, so it
    stays ``None`` here except for ``03`` (filled by
    :func:`extract_tg_contents_hints`).
    """
    result = {}
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(tg_path)
        for i in range(doc.page_count):
            text = doc[i].get_text("text")
            if "Lesson plan" not in text:
                continue
            head = [x.strip() for x in text.splitlines() if x.strip()][:10]
            for ln in head:
                uid = _header_uid(ln)
                if uid is None:
                    continue
                if uid not in result:
                    result[uid] = {"page": i + 1, "hint": _idx().extract_sb_page_hint(text)}
                break
        doc.close()
    return result


def extract_tg_contents_hints(tg_path):
    """``{unit_id: printed SB page}`` from the TG's ``Student Book contents``.

    The lower Teacher's Guides reprint the Student Book contents with the
    *printed* SB page for every lesson and Practical English episode.  ``1A`` row
    pages are bare integers preceding an ``A/B/C`` row; PE pages are the
    explicit ``Practical English p.N`` references.  Only ``03`` needs this (it
    has no Student Book outline), but the parser also works for the others.
    """
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(tg_path)
        start = None
        for i in range(min(12, doc.page_count)):
            if "Student Book contents" in doc[i].get_text("text"):
                start = i
                break
        if start is None:
            doc.close()
            return {}

        lines = []
        for i in range(start, min(start + 6, doc.page_count)):
            page_lines = [x.strip() for x in doc[i].get_text("text").splitlines() if x.strip()]
            has_letters = any(LETTER_ROW_RE.match(x) for x in page_lines)
            has_pe = any(TG_PE_REF_RE.search(x) for x in page_lines)
            if i > start and not has_letters and not has_pe:
                break  # end of the contents spread (introduction/overview begins)
            lines.extend(page_lines)
        doc.close()

    rows = []
    pe_pages = []
    for j, ln in enumerate(lines):
        m = LETTER_ROW_RE.match(ln)
        if m:
            page = None
            for k in range(j - 1, -1, -1):
                b = BARE_INT_RE.match(lines[k])
                if b:
                    page = int(b.group(1))
                    break
            rows.append((m.group(1), page))
        pm = TG_PE_REF_RE.search(ln)
        if pm:
            pe_pages.append(int(pm.group(1)))

    hints = {}
    if rows:
        per_file = next((i for i in range(1, len(rows)) if rows[i][0] == "A"), 3)
        for idx, (letter, page) in enumerate(rows):
            if page is None:
                continue
            hints["%d%s" % (idx // per_file + 1, letter)] = page
    for n, page in enumerate(sorted(set(pe_pages)), start=1):
        hints["PE%d" % n] = page
    return hints


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------
def _entry(book, file_num, track_num, label, unit_id, abs_path, transcript):
    return {
        "id": "%s_%s" % (book, label),
        "book": book,
        "file_num": file_num,
        "track_num": track_num,
        "label": label,
        "unit_id": unit_id,
        "rel_path": _idx().rel_path(abs_path),
        "transcript": clean_readable_text(transcript) if transcript else None,
    }


def scan_audio_book(directory, book, regex, lmap, stray_re=None):
    """Index a SB/WB audio dir.  ``stray_re`` matches files to route elsewhere."""
    entries = []
    unmatched = []
    if not os.path.isdir(directory):
        return entries, unmatched, 0
    disk = 0
    for f in sorted(os.listdir(directory)):
        if not f.lower().endswith(".mp3"):
            continue
        stem = f[:-4]
        if stray_re and stray_re.search(stem):
            continue  # handled as a routed Workbook file
        disk += 1
        m = regex.search(stem)
        if not m:
            unmatched.append((f, "filename pattern not recognized"))
            continue
        file_num, track_num = int(m.group(1)), int(m.group(2))
        label = "%d.%d" % (file_num, track_num)
        t = lmap.get(label)
        entries.append(
            _entry(
                book,
                file_num,
                track_num,
                label,
                t["unit_id"] if t else None,
                os.path.join(directory, f),
                t["transcript"] if t else None,
            )
        )
        if t is None:
            unmatched.append((f, "no matching track in audio script / Teacher's Guide"))
        elif not t.get("transcript"):
            unmatched.append((f, "track matched but transcript is empty"))
    entries.sort(key=lambda e: (e["file_num"], e["track_num"]))
    return entries, unmatched, disk


def scan_audio_seq(directory, book, seq_re):
    """Index a workbook-audio dir whose names are a flat sequence (03)."""
    entries = []
    unmatched = []
    if not os.path.isdir(directory):
        return entries, unmatched, 0
    disk = 0
    for f in sorted(os.listdir(directory)):
        if not f.lower().endswith(".mp3"):
            continue
        disk += 1
        m = seq_re.search(f[:-4])
        if not m:
            unmatched.append((f, "filename pattern not recognized"))
            continue
        num = int(m.group(1))
        label = "%02d" % num
        entries.append(
            {
                "id": "%s_%s" % (book, label),
                "book": book,
                "file_num": num,
                "track_num": None,
                "label": label,
                "unit_id": None,
                "rel_path": _idx().rel_path(os.path.join(directory, f)),
                "transcript": None,
            }
        )
        unmatched.append(
            (f, "sequential workbook numbering; no label mapping in wb_audio_scripts.pdf")
        )
    entries.sort(key=lambda e: e["file_num"])
    return entries, unmatched, disk


# ---------------------------------------------------------------------------
# Answer keys
# ---------------------------------------------------------------------------
def find_wb_key(level_dir):
    for dirname in ("Answer Keys", "Answer keys"):
        ak = os.path.join(level_dir, "Teacher's Resources", dirname)
        if not os.path.isdir(ak):
            continue
        for suffix in ("_workbook_answer_keys.pdf", "_workbook_aks.pdf"):
            found = _idx().find_one(ak, suffix)
            if found:
                return found
    return None


PE_AK_RE = re.compile(r"^Practical\s+English\s*(\d+)\b", re.I)


def split_wb_answer_keys(pdf_path):
    """Split a Workbook answer-key PDF into unit blocks, ``PE<n>`` included.

    Gate 7: ``Practical English 1`` .. ``6`` headings used to fall through to
    the previous lesson key (e.g. all of PE1 ended up in ``1B``).  They are now
    treated as section separators and bound to the ``PE1``..``PE6`` units.
    """
    idx = _idx()
    res = {}
    cur = None
    for _pno, line in idx.extract_ordered_lines(pdf_path):
        m = idx.AK_UNIT_RE.match(line)
        if m and len(line) <= 100:
            cur = m.group(1) + m.group(2)
            res.setdefault(cur, [])
            continue
        pm = PE_AK_RE.match(line)
        if pm and len(line) <= 100:
            cur = "PE%d" % int(pm.group(1))
            res.setdefault(cur, [])
            continue
        if cur is not None:
            res[cur].append(line)
    return {k: ("\n".join(v).strip() or None) for k, v in res.items()}


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------
# "ef5e_beg_pe3_4_useful_phrases", "ef5e_elem_pe1_2_yousay", ...
PE_VIDEO_RE = re.compile(r"^ef5e_[a-z0-9]+_pe(\d+)_(.+)$")
_PE_REST_FIX = (
    ("socialenglish", "social_english"),
    ("yousay", "you_say"),
)


def classify_pe_video(entry):
    """Bind an ``ef5e_*_pe<n>_*`` video to ``PEn`` with a readable label."""
    m = PE_VIDEO_RE.match(entry["id"])
    if not m:
        return entry
    uid = "PE%d" % int(m.group(1))
    rest = re.sub(r"(\d)mp4$", r"\1", m.group(2))  # "..._pe5_3mp4" typo
    for old, new in _PE_REST_FIX:
        rest = rest.replace(old, new)
    entry["unit_id"] = uid
    entry["label"] = "%s · %s" % (uid, _idx().prettify(rest))
    return entry


def index_video_lower(level_dir):
    """``indexer.index_video`` + Practical English binding for the lower levels."""
    idx = _idx()
    entries, disk, records, pairs, _ = idx.index_video(level_dir)
    for entry in entries:
        if entry["unit_id"] is None:
            classify_pe_video(entry)
    entries.sort(key=lambda e: (idx.unit_sort_key(e["unit_id"]), e["label"], e["id"]))
    without = [e for e in entries if e["unit_id"] is None]
    return entries, disk, records, pairs, without


# ---------------------------------------------------------------------------
# Build one level
# ---------------------------------------------------------------------------
def build_level(meta, source_root=None):
    idx = _idx()
    root = idx.set_source_root_for_indexing(source_root)
    if root is None:
        raise RuntimeError("library folder is not configured")
    folder = meta["folder_name"]
    level_dir = os.path.join(str(root), folder)

    sb_pdf = os.path.join(level_dir, "Student's Book.pdf")
    wb_pdf = os.path.join(level_dir, "Workbook.pdf")
    tg_pdf = os.path.join(level_dir, "Teacher's Guide.pdf")

    books = {}
    for key, path in (("sb", sb_pdf), ("wb", wb_pdf), ("tg", tg_pdf)):
        if os.path.isfile(path):
            books[key] = {"rel_path": idx.rel_path(path), "pages": idx.pdf_pages(path)}
        else:
            books[key] = None

    sb_toc = _outline(sb_pdf)
    wb_toc = _outline(wb_pdf)
    # Practical English episodes live in the same outlines; merge them in.
    sb_all = dict(sb_toc)
    sb_all.update(_outline_pe(sb_pdf))
    wb_all = dict(wb_toc)
    wb_all.update(_outline_pe(wb_pdf))

    # ---- Student Book audio: unit + transcript per label ------------------
    if meta.get("sb_script_rel"):
        sb_script_pdf = os.path.join(level_dir, meta["sb_script_rel"])
        parsed, orphan = idx.parse_script_pdf(sb_script_pdf)
        sb_lmap = idx.label_map_of(parsed, orphan)
        sb_script_found = sb_script_pdf
    else:
        sb_script_pdf = None
        sb_script_found = None
        tg_scripts = extract_tg_scripts(tg_pdf) if os.path.isfile(tg_pdf) else {}
        tg_units = extract_tg_label_units(tg_pdf) if os.path.isfile(tg_pdf) else {}
        sb_lmap = {}
        for label in set(tg_units) | set(tg_scripts):
            block = tg_scripts.get(label, {})
            sb_lmap[label] = {
                "unit_id": tg_units.get(label) or block.get("unit_id"),
                "transcript": block.get("transcript"),
            }

    sb_re = re.compile(meta["sb_re"])
    stray_re = re.compile(meta["stray_re"]) if meta.get("stray_re") else None
    sb_audio, sb_unmatched, sb_disk = scan_audio_book(
        os.path.join(level_dir, "Audio", "SB Audio"), "sb", sb_re, sb_lmap, stray_re
    )

    # ---- Workbook audio: unit + transcript per label ----------------------
    wb_lmap = {}
    if meta.get("wb_script_rel"):
        wb_script_pdf = os.path.join(level_dir, meta["wb_script_rel"])
        parsed, orphan = idx.parse_script_pdf(wb_script_pdf)
        wb_lmap = idx.label_map_of(parsed, orphan)

    wb_dir = os.path.join(level_dir, "Audio", "WB Audio")
    if meta.get("wb_seq_re"):
        wb_audio, wb_unmatched, wb_disk = scan_audio_seq(
            wb_dir, "wb", re.compile(meta["wb_seq_re"])
        )
    else:
        wb_audio, wb_unmatched, wb_disk = scan_audio_book(
            wb_dir, "wb", re.compile(meta["wb_re"]), wb_lmap
        )

    # route stray WB files found under SB Audio into the WB list (dedup)
    stray_routed = []
    if stray_re:
        sb_dir = os.path.join(level_dir, "Audio", "SB Audio")
        seen = {e["label"] for e in wb_audio}
        for f in (sorted(os.listdir(sb_dir)) if os.path.isdir(sb_dir) else []):
            if not f.lower().endswith(".mp3"):
                continue
            m = stray_re.search(f[:-4])
            if not m:
                continue
            file_num, track_num = int(m.group(1)), int(m.group(2))
            label = "%d.%d" % (file_num, track_num)
            src = os.path.join(sb_dir, f)
            if label in seen:
                wb_unmatched.append(
                    (os.path.join("SB Audio", f).replace("\\", "/"),
                     "routed to WB; duplicate of WB Audio track %s (skipped)" % label)
                )
                stray_routed.append((f, label, "duplicate-skipped"))
                continue
            entry = _entry("wb", file_num, track_num, label, None, src, None)
            wb_audio.append(entry)
            seen.add(label)
            stray_routed.append((f, label, "added"))
        wb_audio.sort(key=lambda e: (e["file_num"], e["track_num"]))
        wb_disk += len(stray_routed)

    # ---- video ------------------------------------------------------------
    video, vid_disk, vid_records, vid_pairs, vid_without = index_video_lower(level_dir)

    # ---- answer keys ------------------------------------------------------
    wb_key_file = find_wb_key(level_dir)
    wb_map = {}
    if wb_key_file:
        raw = split_wb_answer_keys(wb_key_file)
        wb_map = {k: clean_readable_text(v) for k, v in raw.items()}

    # ---- teacher's guide unit starts -------------------------------------
    tg_info = index_tg_lower(tg_pdf) if os.path.isfile(tg_pdf) else {}
    # ``03`` has no SB outline; take its printed SB pages from the TG contents
    # so the Set-Unit-Start-Here button can calibrate it like 05..08.
    if meta["level_id"] == "03_pre_intermediate" and os.path.isfile(tg_pdf):
        for uid, page in extract_tg_contents_hints(tg_pdf).items():
            info = tg_info.setdefault(uid, {"page": None, "hint": None})
            info["hint"] = page

    # ---- unit set (union of outlines + audio units + TG) -----------------
    unit_ids = {}
    for src in (sb_all, wb_all):
        for uid in src:
            if _is_unit_id(uid):
                unit_ids.setdefault(uid, None)
    for e in sb_audio + wb_audio:
        uid = e["unit_id"]
        if _is_unit_id(uid):
            unit_ids.setdefault(uid, None)
    for uid in tg_info:
        if _is_unit_id(uid):
            unit_ids.setdefault(uid, None)

    units = []
    for uid in unit_ids:
        title = None
        if uid in sb_all and sb_all[uid].get("title"):
            title = sb_all[uid]["title"]
        elif uid in wb_all and wb_all[uid].get("title"):
            title = wb_all[uid]["title"]
        info = tg_info.get(uid)
        units.append(
            {
                "unit_id": uid,
                "title": clean_readable_text(title) if title else None,
                "sb_page_start": sb_all.get(uid, {}).get("page"),
                "wb_page_start": wb_all.get(uid, {}).get("page"),
                "sb_printed_page_hint": info["hint"] if info else None,
                "tg_page_start": info["page"] if info else None,
                "sb_answer_key": None,
                "wb_answer_key": wb_map.get(uid),
            }
        )

    # Gate 14F: 01..04 ship no Student-Book answer-key PDF, so rebuild the keys
    # from the inline ANSWERS blocks of the Teacher's Guide (the hints layer
    # used to carry this text; it was removed in Gate 14C).
    tg_order = sorted(
        ((uid, info) for uid, info in tg_info.items() if info.get("page")),
        key=lambda kv: kv[1]["page"],
    )
    tg_ends = {}
    for pos, (uid, info) in enumerate(tg_order):
        tg_ends[uid] = tg_order[pos + 1][1]["page"] if pos + 1 < len(tg_order) else None
    for unit in units:
        if unit.get("sb_answer_key"):
            continue
        info = tg_info.get(unit["unit_id"])
        if not info or not info.get("page"):
            continue
        text = extract_unit_answers(tg_pdf, info["page"], tg_ends.get(unit["unit_id"]))
        if text:
            unit["sb_answer_key"] = text

    # Gate 14G: fold the Grammar Bank answers (``*answer_keys_grammar*.pdf``)
    # into each unit key under an explicit "GRAMMAR BANK <UNIT>" section.
    grammar_pdf = find_grammar_key_pdf(level_dir)
    if grammar_pdf:
        grammar_map = extract_grammar_bank_keys(grammar_pdf)
        for unit in units:
            uid = unit["unit_id"]
            if uid in grammar_map:
                unit["sb_answer_key"] = append_grammar_bank(
                    unit.get("sb_answer_key"), uid, grammar_map[uid]
                )
    # chronological order: SB PDF page, else the printed TG page hint (03).
    units.sort(key=_chrono_key)

    manifest = {
        "level_id": meta["level_id"],
        "folder_name": folder,
        "display_name": meta["display_name"],
        "books": books,
        "units": units,
        "audio": sb_audio + wb_audio,
        "video": video,
    }

    stats = {
        "level_id": meta["level_id"],
        "folder_name": folder,
        "units": units,
        "sb": {
            "disk": sb_disk,
            "indexed": len(sb_audio),
            "with_unit": sum(1 for e in sb_audio if e["unit_id"]),
            "with_transcript": sum(1 for e in sb_audio if e["transcript"]),
            "unmatched": sb_unmatched,
            "pdf": idx.rel_path(sb_script_found) if sb_script_found else None,
        },
        "wb": {
            "disk": wb_disk,
            "indexed": len(wb_audio),
            "with_unit": sum(1 for e in wb_audio if e["unit_id"]),
            "with_transcript": sum(1 for e in wb_audio if e["transcript"]),
            "unmatched": wb_unmatched,
            "pdf": idx.rel_path(os.path.join(level_dir, meta["wb_script_rel"]))
            if meta.get("wb_script_rel") else None,
        },
        "video": {
            "disk": vid_disk,
            "records": vid_records,
            "pairs": vid_pairs,
            "without": vid_without,
            "total_without": len(vid_without),
        },
        "keys": {
            "wb_file": idx.rel_path(wb_key_file) if wb_key_file else None,
        },
        "stray_routed": stray_routed,
    }
    return manifest, stats


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
def build_all():
    return [(meta,) + build_level(meta) for meta in LOWER_LEVELS]


def write_all():
    """Write the four lower manifests; returns ``[(meta, manifest, stats)]``."""
    os.makedirs(str(MANIFESTS_DIR), exist_ok=True)
    results = []
    for meta, manifest, stats in build_all():
        out_path = os.path.join(str(MANIFESTS_DIR), meta["level_id"] + ".json")
        write_json(out_path, manifest)
        print(
            "wrote %s  (units=%d, audio=%d, video=%d)"
            % (out_path, len(manifest["units"]), len(manifest["audio"]), len(manifest["video"]))
        )
        results.append((meta, manifest, stats))
    return results


def main():
    write_all()


if __name__ == "__main__":
    main()
