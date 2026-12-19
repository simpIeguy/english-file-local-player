"""Gate 2A: deterministic indexer for English File levels 05..08.

Read-only against SOURCE_ROOT. Produces:
  ./data/manifests/{level_id}.json
  ./audit/gate2a_verify.txt   (when run as `python -m src.indexer`)

No web server, no UI.
"""

import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import warnings
from collections import Counter, OrderedDict
from pathlib import Path

try:
    from . import book_search
    from .json_files import write_json
except ImportError:  # standalone scripts
    import book_search
    from json_files import write_json


warnings.simplefilter("ignore")  # silence the fitz -> pymupdf deprecation notice
import fitz  # PyMuPDF 2.x alias

try:  # works with `python -m src.indexer`
    from . import config
    from .config import LIBRARY_LOCK, MANIFESTS_DIR, get_source_root
    from .textutil import clean_readable_text
    from . import pdf_renderer
    from .tg_answer_keys import extract_unit_answers
    from .grammar_bank_keys import (
        append_grammar_bank,
        extract_grammar_bank_keys,
        find_grammar_key_pdf,
    )
except ImportError:  # pragma: no cover - fallback for direct execution
    import config  # type: ignore
    from config import LIBRARY_LOCK, MANIFESTS_DIR, get_source_root  # type: ignore
    from textutil import clean_readable_text  # type: ignore
    import pdf_renderer  # type: ignore
    from tg_answer_keys import extract_unit_answers  # type: ignore
    from grammar_bank_keys import (  # type: ignore
        append_grammar_bank,
        extract_grammar_bank_keys,
        find_grammar_key_pdf,
    )


# The library root is chosen at run time (env -> app_settings.json).  Indexing
# is single-threaded, so the root that is being walked is kept in a module
# global that ``rel_path`` reads; ``build_level`` sets it on entry.
_CURRENT_ROOT: "os.PathLike | None" = None


def set_source_root_for_indexing(source_root=None):
    """Point the indexer at ``source_root`` (or the configured one)."""
    global _CURRENT_ROOT
    root = Path(source_root) if source_root is not None else get_source_root()
    _CURRENT_ROOT = root
    return root


def _reset_current_root(prev_root):
    global _CURRENT_ROOT
    _CURRENT_ROOT = prev_root


# ---------------------------------------------------------------------------
# Level metadata
# ---------------------------------------------------------------------------
LEVELS = [
    {
        "folder_name": "05. Intermediate Plus",
        "level_id": "05_intermediate_plus",
        "display_name": "Intermediate Plus",
    },
    {
        "folder_name": "06. Upper-Intermediate",
        "level_id": "06_upper_intermediate",
        "display_name": "Upper-Intermediate",
    },
    {
        "folder_name": "07. Advanced",
        "level_id": "07_advanced",
        "display_name": "Advanced",
    },
    {
        "folder_name": "08. Advanced Plus",
        "level_id": "08_advanced_plus",
        "display_name": "Advanced Plus",
    },
]

AUDIT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "audit")
VERIFY_PATH = os.path.join(AUDIT_DIR, "gate2a_verify.txt")


# ---------------------------------------------------------------------------
# Text extraction helpers
# ---------------------------------------------------------------------------
UNIT_RE = re.compile(r"^(\d{1,2})([A-Z])\s+(\S.*)$")
SPECIAL_RE = re.compile(
    r"^(Practical English|Colloquial English|Revise\s*(?:&|and)\s*Check|"
    r"Communication|Grammar|Vocabulary)\b"
)
TRACK_RE = re.compile(r"^\d+\.\d+$")
AUDIO_RE = re.compile(r"_(\d+)_(\d+)$")
TOC_UNIT_RE = re.compile(r"^(\d{1,2})([A-Z])$")

NOISE_SUBSTR = ("photocopiable", "www.frenglish.ru")
NOISE_PREFIX = ("english file fifth edition",)
NOISE_RE = re.compile(r"^page\s+\d+\s+of\s+\d+$", re.I)


def _is_noise(line):
    low = line.lower()
    if any(s in low for s in NOISE_SUBSTR):
        return True
    if low.startswith(NOISE_PREFIX):
        return True
    # Running titles such as "Workbook answer key" / "Student's Book answer key".
    if "answer key" in low and low.startswith(("workbook", "student")):
        return True
    if NOISE_RE.match(line):
        return True
    return False


def _cluster_bounds(blocks, tol=16.0, min_count=2):
    """Detect vertical gutters from block left edges for one page.

    Blocks are grouped by their x0 (left edge) using a small tolerance so
    that indentation inside a column does not create a split.  Only groups
    with at least ``min_count`` blocks count as a real column; the returned
    values are the midpoints between consecutive kept groups.
    """
    xs = sorted(b[0] for b in blocks)
    if not xs:
        return []
    clusters = []
    cur = [xs[0]]
    for x in xs[1:]:
        if x - cur[-1] <= tol:
            cur.append(x)
        else:
            clusters.append(cur)
            cur = [x]
    clusters.append(cur)
    kept = [c for c in clusters if len(c) >= min_count]
    return [(kept[k][-1] + kept[k + 1][0]) / 2.0 for k in range(len(kept) - 1)]


def _document_column_bounds(per_page_blocks):
    """Return column boundaries shared by every page, or None.

    A genuine multi-column layout (3 or more columns) is a property of the
    whole document, so it is only adopted when it is the dominant layout.
    Otherwise ``None`` is returned and the caller falls back to the simple
    two-column rule from the spec (x0 < 0.45 * width -> first column).
    This keeps two-column audio scripts read exactly left-then-right while
    still letting the three-column Workbook answer keys split correctly.
    """
    per_page = [_cluster_bounds(blocks) for blocks in per_page_blocks]
    counts = Counter(len(bnd) for bnd in per_page)
    if not counts:
        return None
    mode_n, _ = counts.most_common(1)[0]
    if mode_n < 2:
        return None
    pages = [bnd for bnd in per_page if len(bnd) == mode_n]
    bounds = []
    for i in range(mode_n):
        vals = sorted(p[i] for p in pages)
        bounds.append(vals[len(vals) // 2])
    return bounds


def extract_ordered_lines(pdf_path):
    """Return [(page_index_0based, line)] reading left column before right.

    The column count is decided once per document (see
    ``_document_column_bounds``): audio scripts are two-column, Workbook
    answer keys are three-column.  Within a page, blocks are sorted by
    ``(column, y0, x0)`` so the left-most column is always consumed before
    the next one -- otherwise e.g. 3B could be read before 3A.

    Gate 7: the raw PyMuPDF work is serialized on ``pdf_renderer.DOC_LOCK`` so
    background indexing can never touch MuPDF's C context while a request
    thread is rendering a page.
    """
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(pdf_path)
        pages = []
        for pno in range(doc.page_count):
            page = doc[pno]
            try:
                raw = page.get_text("blocks")
            except Exception:  # noqa: BLE001
                raw = []
            blocks = [
                b for b in raw if len(b) > 4 and isinstance(b[4], str) and b[4].strip()
            ]
            pages.append((pno, page.rect.width, blocks))
        doc.close()

    doc_bounds = _document_column_bounds([blocks for _p, _w, blocks in pages])

    out = []
    for pno, width, blocks in pages:
        bounds = doc_bounds if doc_bounds else [width * 0.45]

        def sort_key(b):
            x0, y0 = b[0], b[1]
            col = sum(1 for bnd in bounds if x0 > bnd)
            return (col, y0, x0)

        for b in sorted(blocks, key=sort_key):
            for raw_line in b[4].splitlines():
                s = raw_line.strip()
                if not s or _is_noise(s):
                    continue
                out.append((pno, s))
    return out


def normalize_special(head):
    h = re.sub(r"\s+", " ", head).strip()
    low = h.lower()
    if low.startswith("practical english"):
        return "Practical English"
    if low.startswith("colloquial english"):
        return "Colloquial English"
    if low.startswith("revise"):
        return "Revise & Check"
    if low.startswith("communication"):
        return "Communication"
    if low.startswith("grammar"):
        return "Grammar"
    if low.startswith("vocabulary"):
        return "Vocabulary"
    return h


def parse_script_pdf(pdf_path):
    """Parse a SB/WB audio-script PDF into ordered units and tracks."""
    lines = extract_ordered_lines(pdf_path)
    units = OrderedDict()
    cur_uid = None
    cur_track = None
    orphan_tracks = []

    def ensure(uid, title=None):
        if uid not in units:
            units[uid] = {"unit_id": uid, "title": None, "tracks": []}
        if title and not units[uid]["title"]:
            units[uid]["title"] = title

    for _pno, line in lines:
        m = UNIT_RE.match(line)
        if m and len(line) <= 120:
            uid = m.group(1) + m.group(2)
            ensure(uid, m.group(3).strip())
            cur_uid = uid
            cur_track = None
            continue

        sm = SPECIAL_RE.match(line)
        if sm and len(line) <= 60:
            uid = normalize_special(sm.group(1))
            ensure(uid, line)
            cur_uid = uid
            cur_track = None
            continue

        # WB audio scripts use a standalone unit line ("1A") with no title.
        if TOC_UNIT_RE.fullmatch(line):
            uid = line
            ensure(uid, None)
            cur_uid = uid
            cur_track = None
            continue

        if TRACK_RE.fullmatch(line):
            cur_track = {"label": line, "lines": []}
            if cur_uid is None:
                orphan_tracks.append(cur_track)
            else:
                units[cur_uid]["tracks"].append(cur_track)
            continue

        if cur_track is not None:
            cur_track["lines"].append(line)

    parsed = OrderedDict()
    for uid, u in units.items():
        tracks = []
        for t in u["tracks"]:
            txt = "\n".join(t["lines"]).strip()
            tracks.append(
                {"label": t["label"], "unit_id": uid, "transcript": txt or None}
            )
        parsed[uid] = {"unit_id": uid, "title": u["title"], "tracks": tracks}

    orphan = []
    for t in orphan_tracks:
        txt = "\n".join(t["lines"]).strip()
        orphan.append({"label": t["label"], "unit_id": None, "transcript": txt or None})
    return parsed, orphan


def label_map_of(parsed, orphan):
    m = {}
    for u in parsed.values():
        for t in u["tracks"]:
            m.setdefault(t["label"], t)
    for t in orphan:
        m.setdefault(t["label"], t)
    return m


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------
def find_one(directory, suffix):
    if not os.path.isdir(directory):
        return None
    for f in sorted(os.listdir(directory)):
        if f.lower().endswith(suffix):
            return os.path.join(directory, f)
    return None


MEDIA_NAMES = "player-names.json"


def media_names(directory):
    """Return original identifiers keyed by real filenames. Never open an alias."""
    path = Path(directory) / MEDIA_NAMES
    if not path.exists():
        return {}
    if path.resolve().parent != path.parent.resolve() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError(f"Invalid {MEDIA_NAMES}")
    names = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(names, dict):
        raise ValueError(f"Invalid {MEDIA_NAMES}")
    for actual, original in names.items():
        if (not isinstance(original, str) or re.search(r"[\\/:\x00-\x1f]", actual + original)
                or Path(actual).suffix.lower() not in {".mp3", ".mp4", ".vtt"}
                or Path(actual).suffix.lower() != Path(original).suffix.lower()):
            raise ValueError(f"Invalid filename in {MEDIA_NAMES}")
    return names


def media_files(directory):
    names = media_names(directory)
    pairs = sorted((names.get(f, f), f) for f in os.listdir(directory))
    if names and len({key.casefold() for key, _ in pairs}) != len(pairs):
        raise ValueError(f"Ambiguous names in {MEDIA_NAMES}")
    return pairs


def index_audio(level_dir, sub, book, parsed, orphan):
    d = os.path.join(level_dir, "Audio", sub)
    lmap = label_map_of(parsed, orphan)
    entries = []
    unmatched = []
    if not os.path.isdir(d):
        return entries, unmatched, 0

    disk = 0
    for original, f in media_files(d):
        if not f.lower().endswith(".mp3"):
            continue
        disk += 1
        stem = original[:-4]
        m = AUDIO_RE.search(stem)
        if not m:
            unmatched.append((f, "filename pattern not recognized"))
            continue
        file_num, track_num = int(m.group(1)), int(m.group(2))
        label = "%d.%d" % (file_num, track_num)
        t = lmap.get(label)
        uid = t["unit_id"] if t else None
        transcript = t["transcript"] if t else None
        entries.append(
            {
                "id": "%s_%s" % (book, label),
                "book": book,
                "file_num": file_num,
                "track_num": track_num,
                "label": label,
                "unit_id": uid,
                "rel_path": rel_path(os.path.join(d, f)),
                "transcript": transcript,
            }
        )
        if t is None:
            unmatched.append((f, "no matching track in audio PDF"))
        elif not transcript:
            unmatched.append((f, "track matched but transcript is empty"))

    entries.sort(key=lambda e: (e["file_num"], e["track_num"]))
    return entries, unmatched, disk


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------
STD_VID = re.compile(r"^ef5e_[a-z0-9]+_(\d{1,2})([a-z])_(.+)$")
CE_VID = re.compile(r"^ef5e_[a-z0-9]+_ce(\d+)_(.+)$")
RC_VID = re.compile(r"^ef5e_[a-z0-9]+_rc_(\d+)and(\d+)_(.+)$")
SB_VID = re.compile(r"^ef5e_soundbank_(\d+)_(.+)$")


def prettify(s):
    parts = [p for p in re.split(r"_+", s) if p]
    out = []
    for p in parts:
        if p.isdigit():
            out.append(p)
        else:
            out.append(p[:1].upper() + p[1:])
    return " ".join(out)


def classify_video(base):
    m = STD_VID.match(base)
    if m:
        uid = "%d%s" % (int(m.group(1)), m.group(2).upper())
        return uid, "%s · %s" % (uid, prettify(m.group(3)))
    m = CE_VID.match(base)
    if m:
        n = int(m.group(1))
        return "Colloquial English", "Colloquial English · CE%d · %s" % (n, prettify(m.group(2)))
    m = RC_VID.match(base)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        return "Revise & Check", "Revise & Check · %d&%d" % (a, b)
    m = SB_VID.match(base)
    if m:
        n = int(m.group(1))
        return "Sound Bank", "Sound Bank · %d · %s" % (n, prettify(m.group(2)))
    return None, prettify(base)


def unit_sort_key(uid):
    m = re.match(r"^(\d{1,2})([A-Z])$", uid or "")
    if m:
        return (0, int(m.group(1)), m.group(2), "")
    return (1, 0, "", uid or "~")


_WEBVTT_HEADER_RE = re.compile(r"^WEBVTT(?:[ \t].*)?$")
_VTT_TIMESTAMP = r"(?:[0-9]{2,}:)?[0-5][0-9]:[0-5][0-9]\.[0-9]{3}"
_VTT_TIMING_RE = re.compile(rf"{_VTT_TIMESTAMP}[ \t]+-->[ \t]+{_VTT_TIMESTAMP}(?:[ \t].*)?")


def is_webvtt_source(path, root=None):
    """Return True when ``path`` is a WebVTT file inside ``root`` (if given)."""
    try:
        candidate = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    if root is not None:
        try:
            if not candidate.is_relative_to(Path(root).resolve()):
                return False
        except (OSError, RuntimeError):
            return False
    try:
        with candidate.open("r", encoding="utf-8-sig") as fh:
            header = fh.readline().rstrip("\r\n")
            if not _WEBVTT_HEADER_RE.fullmatch(header):
                return False
            # Keep decoding to EOF even after a cue, to reject invalid UTF-8.
            found = False
            block = []
            for raw in fh:
                if found:
                    continue
                line = raw.strip()
                if not line:
                    block.clear()
                elif len(block) < 3:
                    # A cue starts with an optional ID, timing, then payload.
                    block.append(line)
                    if len(block) >= 2 and block[0].split()[0] not in ("NOTE", "STYLE", "REGION"):
                        found = bool(_VTT_TIMING_RE.fullmatch(block[-2])) and "-->" not in line
            return found
    except (OSError, UnicodeError):
        return False


def index_video(level_dir):
    d = os.path.join(level_dir, "Video")
    entries = []
    if not os.path.isdir(d):
        return entries, 0, 0, 0, []

    root = os.path.dirname(os.path.abspath(level_dir))
    names = media_files(d)
    files = [(key, f) for key, f in names if f.lower().endswith(".mp4")]
    vtt_by_stem = {}
    for key, f in names:
        if not f.lower().endswith(".vtt"):
            continue
        path = os.path.join(d, f)
        if is_webvtt_source(path, root):
            vtt_by_stem[os.path.splitext(key)[0].casefold()] = path

    groups = OrderedDict()
    for key, f in files:
        stem = key[:-4]
        is_sub = stem.endswith("_sub")
        base = stem[:-4] if is_sub else stem
        g = groups.setdefault(base, {"rel": None, "sub": None})
        rp = rel_path(os.path.join(d, f), root)
        if is_sub:
            g["sub"] = rp
        else:
            g["rel"] = rp

    for base, g in groups.items():
        uid, label = classify_video(base)
        rel = g["rel"] or g["sub"]
        sub = g["sub"] if g["rel"] else None
        vtt = vtt_by_stem.get(base.casefold())
        if vtt is None and g["sub"]:
            sub_stem = base + "_sub"
            vtt = vtt_by_stem.get(sub_stem.casefold())
        entries.append(
            {
                "id": base,
                "unit_id": uid,
                "label": label,
                "rel_path": rel,
                "sub_rel_path": sub,
                "sub_vtt_rel_path": rel_path(vtt, root) if vtt else None,
                "transcript": None,
            }
        )

    entries.sort(key=lambda e: (unit_sort_key(e["unit_id"]), e["label"], e["id"]))
    pairs = sum(1 for g in groups.values() if g["rel"] and g["sub"])
    without = [e for e in entries if e["unit_id"] is None]
    return entries, len(files), len(groups), pairs, without


_VID_MAIN_RE = re.compile(
    r"^(?:(\d{1,2}[A-Z])(?:\s+(.*))?|Colloquial\s+English\s+(\d+)|Revise\s+and\s+Check\s+(\d+)\s*&\s*(\d+))$",
    re.I,
)
_VID_SUB_RE = re.compile(
    r"(?:\((Lead-in|Part\s*\d+|Extracts?|Questions?|Conversations?)\)|^(The\s+[Cc]onversation)(?:\s*\((Extracts?)\))?$|^(Looking\s+at\s+language)$|^(Extracts?)$)",
    re.I,
)


def _strip_paren_tag(title):
    return re.sub(r"\s*\([^)]*\)\s*$", "", title or "").strip().casefold()


_MISSING_PDF_MAIN_HEADERS = {
    ("6A", "An interview with Isata Kanneh-Mason"): "6B Listening",
    ("9A", "What makes a city attractive?"): "9B Listening",
    ("10A", "Giving presentations: a voice coach"): "10B Listening",
}


def parse_video_scripts_pdf(pdf_path):
    """Parse ``*_Video.pdf`` into ``[(main_heading, sub_heading, text)]`` blocks.

    Returns ``[]`` if the file is missing or copy-restricted.
    """
    if not os.path.isfile(pdf_path):
        return []
    raw_lines = []
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(pdf_path)
        try:
            if not (doc.permissions & fitz.PDF_PERM_COPY):
                return []
            for pg in doc:
                for blk in pg.get_text("dict").get("blocks", []):
                    for ln in blk.get("lines", []):
                        spans = ln.get("spans", [])
                        if not spans:
                            continue
                        txt = "".join(s.get("text", "") for s in spans).strip()
                        if (
                            not txt
                            or txt == "Video scripts"
                            or txt.startswith("English File fifth edition")
                            or re.fullmatch(r"Page\s+\d+\s+of\s+\d+", txt)
                        ):
                            continue
                        sz = max(s.get("size", 0) for s in spans)
                        all_bold = all(
                            "Bold" in s.get("font", "") or not s.get("text", "").strip()
                            for s in spans
                        )
                        raw_lines.append((txt, sz, all_bold))
        finally:
            doc.close()

    sections = []
    cur_main = None
    cur_sub = None
    cur_lines = []
    i = 0
    while i < len(raw_lines):
        txt, sz, all_bold = raw_lines[i]
        if sz >= 15.0 and all_bold:
            merged = txt
            if merged.endswith("&") and i + 1 < len(raw_lines) and raw_lines[i + 1][1] >= 15.0:
                merged = merged + " " + raw_lines[i + 1][0]
                i += 1
            if _VID_MAIN_RE.match(merged):
                if cur_main is not None and (cur_lines or cur_sub):
                    sections.append((cur_main, cur_sub, clean_readable_text("\n".join(cur_lines).strip())))
                cur_main, cur_sub, cur_lines = merged, None, []
                i += 1
                continue
        if cur_main is None:
            i += 1
            continue

        # Handle wrapped parenthetical suffix right under a subheading (e.g. "(Extracts)" on line 2)
        if all_bold and sz < 15.0 and not cur_lines and cur_sub and txt.startswith("(") and txt.endswith(")"):
            cur_sub = cur_sub + " " + txt
            i += 1
            continue

        # Some publisher PDFs omit a main unit heading (e.g. 6B/9B/10B Listening in
        # Upper-Intermediate), leaving only the bold subheading at the boundary.
        if all_bold and sz < 15.0 and cur_main and cur_lines:
            cur_mm = _VID_MAIN_RE.match(cur_main)
            cur_uid = cur_mm.group(1).upper() if cur_mm and cur_mm.group(1) else None
            inferred = _MISSING_PDF_MAIN_HEADERS.get((cur_uid, txt))
            if inferred:
                sections.append((cur_main, cur_sub, clean_readable_text("\n".join(cur_lines).strip())))
                cur_main, cur_sub, cur_lines = inferred, txt, []
                i += 1
                continue

        is_sub = False
        if (
            all_bold
            and sz < 15.0
            and len(txt) < 90
            and "  " not in txt
            and not txt.startswith("[")
            and not re.match(r"^(?:\d+(?:\s|$)|Extract\s+\d+\b)", txt, re.I)
        ):
            if _VID_SUB_RE.search(txt) or (cur_sub is None and not cur_lines):
                is_sub = True
            elif cur_sub and re.search(r"\(Extracts?\)\s*$", cur_sub, re.I) and _strip_paren_tag(txt) == _strip_paren_tag(cur_sub):
                is_sub = True

        if is_sub:
            if cur_lines:
                sections.append((cur_main, cur_sub, clean_readable_text("\n".join(cur_lines).strip())))
                cur_lines = []
            cur_sub = txt
        else:
            m_sp = re.match(r"^([A-Z][A-Za-z0-9' .-]{0,28}?)\s{2,}(.+)$", txt)
            if m_sp and not re.match(r"^(?:Part|File|Exercise|Task)\b", m_sp.group(1)):
                line_clean = "%s: %s" % (m_sp.group(1), m_sp.group(2))
            else:
                line_clean = re.sub(r"\s{2,}", " ", txt)
            cur_lines.append(line_clean)
        i += 1

    if cur_main is not None and (cur_lines or cur_sub):
        sections.append((cur_main, cur_sub, clean_readable_text("\n".join(cur_lines).strip())))
    return [(m, s, b) for m, s, b in sections if b]


def enrich_video_from_scripts(level_dir, video_entries):
    """Attach transcripts from ``Video/*_Video.pdf`` to matching video entries."""
    if not video_entries:
        return
    vid_dir = os.path.join(level_dir, "Video")
    if not os.path.isdir(vid_dir):
        return
    pdf_names = sorted(
        f for f in os.listdir(vid_dir) if f.lower().endswith("_video.pdf")
    )
    if not pdf_names:
        return

    sections = []
    for fn in pdf_names:
        sections.extend(parse_video_scripts_pdf(os.path.join(vid_dir, fn)))
    if not sections:
        return

    used_sec = set()
    # 1) Colloquial English & Revise and Check exact bindings
    for si, (main, sub, body) in enumerate(sections):
        mm = _VID_MAIN_RE.match(main)
        if not mm:
            continue
        if mm.group(3):
            n = int(mm.group(3))
            sub_l = (sub or "").lower()
            if "(lead-in)" in sub_l or (sub_l.rstrip().endswith("(lead-") and body.lstrip().startswith("in)")):
                suffix = "ce%d_lead_in" % n
                if sub_l.rstrip().endswith("(lead-") and body.lstrip().startswith("in)"):
                    body = re.sub(r"^\s*in\)\s*", "", body, count=1)
            elif "(part 1)" in sub_l:
                suffix = "ce%d_part_1" % n
            elif "(part 2)" in sub_l:
                suffix = "ce%d_part_2" % n
            elif "(part 3)" in sub_l:
                suffix = "ce%d_part_3" % n
            elif "looking at language" in sub_l or ("interview" in sub_l and "extract" in sub_l):
                suffix = "ce%d_interview_extracts" % n
            elif "conversation" in sub_l and "extract" not in sub_l:
                suffix = "ce%d_conversation" % n
            elif "extract" in sub_l:
                suffix = "ce%d_conversation_extracts" % n
                if "conversation" not in sub_l and not any(
                    v["id"].rstrip("_").endswith("_ce%d_interview_extracts" % n) and v.get("transcript")
                    for v in video_entries
                ):
                    suffix = "ce%d_interview_extracts" % n
            else:
                suffix = None
            if suffix:
                for entry in video_entries:
                    if entry["id"].rstrip("_").endswith("_" + suffix):
                        entry["transcript"] = body
                        used_sec.add(si)
        elif mm.group(4):
            a, b = int(mm.group(4)), int(mm.group(5))
            suffix = "rc_%dand%d_video" % (a, b)
            for entry in video_entries:
                if entry["id"].endswith("_" + suffix):
                    entry["transcript"] = body
                    used_sec.add(si)

    # 2) Unit videos (1A..10B)
    for si, (main, sub, body) in enumerate(sections):
        if si in used_sec:
            continue
        mm = _VID_MAIN_RE.match(main)
        if not mm or not mm.group(1):
            continue
        uid = mm.group(1).upper()
        main_l = main.lower()
        sub_l = (sub or "").lower()
        unit_vids = [v for v in video_entries if v.get("unit_id") == uid]
        if "conversation" in sub_l and "pronunciation" not in main_l:
            is_ext = "extract" in sub_l
            cands = [
                v
                for v in unit_vids
                if "conversation" in v["id"] and (("extracts" in v["id"]) == is_ext)
            ]
        else:
            skills = [
                sk
                for sk in ("listening", "speaking", "vocabulary", "grammar", "pronunciation")
                if sk in main_l
            ]
            if skills:
                cands = [
                    v
                    for v in unit_vids
                    if any(sk in v["id"] for sk in skills) and "conversation" not in v["id"]
                ]
            else:
                cands = [v for v in unit_vids if "conversation" not in v["id"]]
        if not cands:
            continue
        if len(cands) == 1:
            if not cands[0].get("transcript"):
                cands[0]["transcript"] = body
            continue

        def _entry_size(entry):
            try:
                return os.path.getsize(os.path.join(os.path.dirname(os.path.abspath(level_dir)), entry["rel_path"]))
            except OSError:
                return 0

        pick = []
        free = [v for v in cands if not v.get("transcript")]
        pair_ab = [v for v in cands if v["id"].endswith(("_a", "_b"))]
        if "part 1" in sub_l or "questions" in sub_l:
            pick = [v for v in free if v["id"].endswith("_a")]
        elif "part 2" in sub_l or "conversations" in sub_l:
            pick = [v for v in free if v["id"].endswith("_b")]
        elif "extract" in sub_l and len(pair_ab) == 2 and all(v in free for v in pair_ab):
            # "(Extracts)" precedes the full clip on some levels and follows it on others;
            # prefer the smaller clip when sizes clearly differ, otherwise keep legacy "_b".
            s0, s1 = _entry_size(pair_ab[0]), _entry_size(pair_ab[1])
            if s0 and s1 and max(s0, s1) >= 1.3 * min(s0, s1):
                pick = [pair_ab[0] if s0 < s1 else pair_ab[1]]
            else:
                pick = [v for v in free if v["id"].endswith("_b")]
        elif "extract" in sub_l:
            pick = [v for v in free if v["id"].endswith("_b")]
        elif (not sub_l or "(" not in sub_l) and len(pair_ab) == 2 and all(v in free for v in pair_ab):
            # Single/base full section: prefer the larger clip when sizes clearly differ.
            s0, s1 = _entry_size(pair_ab[0]), _entry_size(pair_ab[1])
            if s0 and s1 and max(s0, s1) >= 1.3 * min(s0, s1):
                pick = [pair_ab[0] if s0 > s1 else pair_ab[1]]
            else:
                pick = [v for v in free if v["id"].endswith("_a")]
        elif not sub_l or "(" not in sub_l:
            pick = [v for v in free if v["id"].endswith("_a")]
        if not pick:
            pick = free
        if pick:
            pick[0]["transcript"] = body


def _parse_vtt_text(path):
    """Reuse the lower-level WebVTT parser (lazy import avoids a cycle)."""
    try:
        from .indexer_lower import _parse_vtt_transcript
    except ImportError:  # pragma: no cover - direct execution
        from indexer_lower import _parse_vtt_transcript  # type: ignore
    return _parse_vtt_transcript(path)


def enrich_video_from_vtt(level_dir, video_entries):
    """Fill empty video transcripts from their adjacent WebVTT track.

    Run after :func:`enrich_video_from_scripts`: an available PDF video script
    keeps precedence, and only missing transcripts are filled here.
    """
    if not video_entries:
        return
    vid_dir = os.path.join(level_dir, "Video")
    for entry in video_entries:
        if (entry.get("transcript") or "").strip():
            continue
        rel = entry.get("sub_vtt_rel_path")
        if not rel:
            continue
        path = os.path.join(vid_dir, os.path.basename(rel))
        try:
            text = _parse_vtt_text(path)
        except (OSError, UnicodeError):
            entry["sub_vtt_rel_path"] = None
            continue
        if text:
            entry["transcript"] = text


# ---------------------------------------------------------------------------
# Answer keys
# ---------------------------------------------------------------------------
AK_UNIT_RE = re.compile(r"^(\d{1,2})([A-Z])(?:$|\s)")


def split_answer_keys(pdf_path):
    res = OrderedDict()
    cur = None
    lines = extract_ordered_lines(pdf_path)
    for _pno, line in lines:
        m = AK_UNIT_RE.match(line)
        if m and len(line) <= 100:
            cur = m.group(1) + m.group(2)
            res.setdefault(cur, [])
            continue
        if cur is not None:
            res[cur].append(line)
    return {k: ("\n".join(v).strip() or None) for k, v in res.items()}


def index_answer_keys(level_dir):
    ak = os.path.join(level_dir, "Teacher's Resources", "Answer Keys")
    sb_file = find_one(ak, "_students_book_answer_keys.pdf")
    wb_file = find_one(ak, "_workbook_answer_keys.pdf")
    sb_map = split_answer_keys(sb_file) if sb_file else {}
    wb_map = split_answer_keys(wb_file) if wb_file else {}
    return sb_map, wb_map, sb_file, wb_file


# ---------------------------------------------------------------------------
# Teacher's Guide
# ---------------------------------------------------------------------------
def extract_sb_page_hint(text):
    # The TG phrase is often split across a line break: "top \nof p.8".
    m = re.search(r"top\s+of\s+p\.\s*(\d+)", text, re.I)
    if m:
        return int(m.group(1))
    return None


def index_tg(tg_path):
    """Return {unit_id: {"page": 1based, "hint": int|None}} for unit starts."""
    result = OrderedDict()
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(tg_path)
        for i in range(doc.page_count):
            text = doc[i].get_text("text")
            if "Lesson plan" not in text:
                continue
            lines = [x.strip() for x in text.splitlines() if x.strip()]
            for ln in lines[:8]:
                m = TOC_UNIT_RE.fullmatch(ln)
                if m:
                    uid = m.group(1) + m.group(2)
                    if uid not in result:
                        result[uid] = {"page": i + 1, "hint": extract_sb_page_hint(text)}
                    break
        doc.close()
    return result


# ---------------------------------------------------------------------------
# Paths / helpers
# ---------------------------------------------------------------------------
def rel_path(abs_path, root=None):
    base = root or _CURRENT_ROOT or get_source_root()
    if base is None:  # not configured -> fall back to an absolute posix path
        return str(abs_path).replace("\\", "/")
    rel = os.path.relpath(abs_path, str(base))
    return rel.replace("\\", "/")


def pdf_pages(path):
    with pdf_renderer.DOC_LOCK:
        doc = fitz.open(path)
        n = doc.page_count
        doc.close()
    return n


# ---------------------------------------------------------------------------
# Build one level
# ---------------------------------------------------------------------------
def build_level(meta, source_root=None):
    root = set_source_root_for_indexing(source_root)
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
            books[key] = {"rel_path": rel_path(path), "pages": pdf_pages(path)}
        else:
            books[key] = None

    # audio scripts
    sb_audio_pdf = find_one(os.path.join(level_dir, "Audio", "SB Audio"), "_sb_audio.pdf")
    wb_audio_pdf = find_one(os.path.join(level_dir, "Audio", "WB Audio"), "_wb_audio.pdf")
    sb_parsed, sb_orphan = parse_script_pdf(sb_audio_pdf) if sb_audio_pdf else ({}, [])
    wb_parsed, wb_orphan = parse_script_pdf(wb_audio_pdf) if wb_audio_pdf else ({}, [])

    sb_audio, sb_unmatched, sb_disk = index_audio(
        level_dir, "SB Audio", "sb", sb_parsed, sb_orphan
    )
    wb_audio, wb_unmatched, wb_disk = index_audio(
        level_dir, "WB Audio", "wb", wb_parsed, wb_orphan
    )

    # video (PDF scripts win; adjacent WebVTT fills the remaining gaps)
    video, vid_disk, vid_records, vid_pairs, vid_without = index_video(level_dir)
    enrich_video_from_scripts(level_dir, video)
    enrich_video_from_vtt(level_dir, video)

    # answer keys
    sb_map, wb_map, sb_key_file, wb_key_file = index_answer_keys(level_dir)

    # teacher's guide
    tg_info = index_tg(tg_pdf) if os.path.isfile(tg_pdf) else {}

    # Gate 14F: 06 ships no published Student-Book answer key, so fall back to
    # the inline ANSWERS blocks of the Teacher's Guide for the units the PDF
    # did not cover.  Only empty fields are filled.
    tg_units = sorted(
        ((uid, info) for uid, info in tg_info.items() if info.get("page")),
        key=lambda kv: kv[1]["page"],
    )
    for pos, (uid, info) in enumerate(tg_units):
        if sb_map.get(uid):
            continue
        end = tg_units[pos + 1][1]["page"] if pos + 1 < len(tg_units) else None
        text = extract_unit_answers(tg_pdf, info["page"], end)
        if text:
            sb_map[uid] = text

    # Gate 14G: fold the Grammar Bank answers (``*answer_keys_grammar*.pdf``)
    # into the matching unit keys under an explicit "GRAMMAR BANK <UNIT>"
    # section, so the Keys & TG accordion lists them next to the lesson key.
    grammar_pdf = find_grammar_key_pdf(level_dir)
    if grammar_pdf:
        for uid, gtext in extract_grammar_bank_keys(grammar_pdf).items():
            sb_map[uid] = append_grammar_bank(sb_map.get(uid), uid, gtext)

    # units union (SB audio -> WB audio -> TG)
    unit_titles = OrderedDict()
    for parsed in (sb_parsed, wb_parsed):
        for uid, u in parsed.items():
            if uid is None:
                continue
            unit_titles.setdefault(uid, u.get("title"))
            if not unit_titles[uid] and u.get("title"):
                unit_titles[uid] = u["title"]
    for uid in tg_info:
        unit_titles.setdefault(uid, None)

    units = []
    for uid in sorted(unit_titles, key=unit_sort_key):
        info = tg_info.get(uid)
        units.append(
            {
                "unit_id": uid,
                "title": unit_titles.get(uid),
                "sb_page_start": None,
                "wb_page_start": None,
                "sb_printed_page_hint": info["hint"] if info else None,
                "tg_page_start": info["page"] if info else None,
                "sb_answer_key": sb_map.get(uid),
                "wb_answer_key": wb_map.get(uid),
            }
        )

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
            "pdf": rel_path(sb_audio_pdf) if sb_audio_pdf else None,
        },
        "wb": {
            "disk": wb_disk,
            "indexed": len(wb_audio),
            "with_unit": sum(1 for e in wb_audio if e["unit_id"]),
            "with_transcript": sum(1 for e in wb_audio if e["transcript"]),
            "unmatched": wb_unmatched,
            "pdf": rel_path(wb_audio_pdf) if wb_audio_pdf else None,
        },
        "video": {
            "disk": vid_disk,
            "records": vid_records,
            "pairs": vid_pairs,
            "without": vid_without,
            "total_without": len(vid_without),
        },
        "keys": {
            "sb_file": rel_path(sb_key_file) if sb_key_file else None,
            "wb_file": rel_path(wb_key_file) if wb_key_file else None,
        },
        "audio_sb": sb_audio,
    }
    return manifest, stats


# ---------------------------------------------------------------------------
# Verification report
# ---------------------------------------------------------------------------
def fmt_unmatched(items, limit=20):
    if not items:
        return "    (none)"
    out = []
    for name, reason in items[:limit]:
        out.append("    %s  ->  %s" % (name, reason))
    if len(items) > limit:
        out.append("    ... (%d more)" % (len(items) - limit))
    return "\n".join(out)


def build_verify(all_stats, manifests, source_root=None):
    L = []
    L.append("=" * 70)
    L.append("GATE 2A VERIFICATION")
    L.append("=" * 70)
    L.append("SOURCE_ROOT: %s" % (source_root or get_source_root()))
    L.append("LEVELS: 05, 06, 07, 08")
    L.append("")

    for st in all_stats:
        L.append("#" * 70)
        L.append("%s  |  %s" % (st["level_id"], st["folder_name"]))
        L.append("#" * 70)
        units = st["units"]
        L.append("units found: %d" % len(units))
        for u in units:
            L.append(
                "  - %-4s | tg_page_start=%s | sb_hint=%s | sb_key=%s | wb_key=%s"
                % (
                    u["unit_id"],
                    u["tg_page_start"],
                    u["sb_printed_page_hint"],
                    "YES" if u["sb_answer_key"] else "NO",
                    "YES" if u["wb_answer_key"] else "NO",
                )
            )
        L.append("")

        for book, label, key in (("sb", "SB Audio", "sb"), ("wb", "WB Audio", "wb")):
            s = st[key]
            L.append(
                "%s: on_disk=%d indexed=%d with_unit_id=%d with_transcript=%d"
                % (label, s["disk"], s["indexed"], s["with_unit"], s["with_transcript"])
            )
            L.append("  pdf: %s" % s["pdf"])
            L.append("  unrecognized/unmatched:")
            L.append(fmt_unmatched(s["unmatched"]))
            L.append("")

        v = st["video"]
        L.append(
            "Video: on_disk=%d unique_records=%d pairs_with_sub=%d without_unit_id=%d"
            % (v["disk"], v["records"], v["pairs"], v["total_without"])
        )
        L.append("  without unit_id:")
        if v["without"]:
            for e in v["without"][:20]:
                L.append("    %s  (label=%r)" % (e["rel_path"], e["label"]))
            if len(v["without"]) > 20:
                L.append("    ... (%d more)" % (len(v["without"]) - 20))
        else:
            L.append("    (none)")
        L.append("")

    # control test on level 05
    L.append("=" * 70)
    L.append("CONTROL: 05. Intermediate Plus two-column parsing")
    L.append("=" * 70)
    sb05 = all_stats[0]["audio_sb"]
    t3a = [e["label"] for e in sb05 if e["unit_id"] == "3A"]
    t3b = [e["label"] for e in sb05 if e["unit_id"] == "3B"]
    L.append("tracks in 3A: %s" % (", ".join(t3a) if t3a else "(none)"))
    L.append("tracks in 3B: %s" % (", ".join(t3b) if t3b else "(none)"))
    L.append("")

    def transcript_of(label):
        for e in sb05:
            if e["label"] == label:
                return e["transcript"] or ""
        return None

    for label in ("3.1", "1.8"):
        tr = transcript_of(label)
        if tr is None:
            L.append("track %s transcript: (not found)" % label)
        else:
            L.append("track %s transcript[:100]: %r" % (label, tr[:100]))
    L.append("")

    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------
# Orchestration — index exactly the levels that are present
# ---------------------------------------------------------------------------
def _all_level_metas():
    """``[(meta, builder), ...]`` for all eight known levels (01..08)."""
    try:
        from . import indexer_lower
    except ImportError:  # pragma: no cover - direct execution
        import indexer_lower  # type: ignore
    pairs = [(meta, indexer_lower.build_level) for meta in indexer_lower.LOWER_LEVELS]
    pairs += [(meta, build_level) for meta in LEVELS]
    return pairs


# Ordered from most specific to least specific so "Intermediate Plus",
# "Upper Intermediate", and "Pre-Intermediate" always win over "Intermediate",
# and "Advanced Plus" always wins over "Advanced".
_LEVEL_MATCH_ORDER = (
    ("08_advanced_plus", "advanced plus"),
    ("05_intermediate_plus", "intermediate plus"),
    ("06_upper_intermediate", "upper intermediate"),
    ("03_pre_intermediate", "pre intermediate"),
    ("07_advanced", "advanced"),
    ("04_intermediate", "intermediate"),
    ("02_elementary", "elementary"),
    ("01_beginner", "beginner"),
)
_SKIP_WRAPPER_NAMES = {"__pycache__", "node_modules", "data", "dist", "build_cache"}


def _norm_level_name(name: str) -> str:
    s = re.sub(r"[-_.]+", " ", str(name or "").strip().lower())
    s = re.sub(r"^\s*\d+\s*", "", s)
    return re.sub(r"\s+", " ", s).strip()


def match_level_meta(folder_name: str):
    """Return ``(meta, builder, score)`` if ``folder_name`` names a level 01..08."""
    by_id = {meta["level_id"]: (meta, builder) for meta, builder in _all_level_metas()}
    raw = str(folder_name or "").strip()
    norm = _norm_level_name(raw)
    if not norm:
        return None
    compact = norm.replace(" ", "")

    # 1. Exact canonical folder name ("05. Intermediate Plus") or normalized ("Upper Intermediate")
    for lid, kw in _LEVEL_MATCH_ORDER:
        meta, builder = by_id[lid]
        if raw == meta["folder_name"]:
            return meta, builder, 3
        if norm == kw or compact == kw.replace(" ", ""):
            return meta, builder, 2

    # 2. Word-boundary match in strict specificity order ("EF5 Upper Intermediate")
    for lid, kw in _LEVEL_MATCH_ORDER:
        if re.search(r"(?:^|\s)" + re.escape(kw) + r"(?:\s|$)", norm):
            meta, builder = by_id[lid]
            return meta, builder, 1
    return None


def _has_level_content(folder: Path, *, strict=False) -> bool:
    """True when ``folder`` holds Student's Book.pdf or other English File materials."""
    try:
        # Path.is_file/is_dir may suppress I/O errors. A failed probe is
        # tolerable during folder selection, but not during publication.
        if not stat.S_ISDIR(folder.stat().st_mode):
            return False
        found = False
        for entry in folder.iterdir():
            if entry.suffix.lower() == ".pdf":
                matches = stat.S_ISREG
            elif entry.name.casefold() in ("audio", "video"):
                matches = stat.S_ISDIR
            else:
                continue
            try:
                mode = entry.stat().st_mode
            except OSError:
                if strict:
                    raise
                continue
            found = found or matches(mode)
            # Only the picker can stop early. Publication must catch errors
            # even if a readable entry happens to come first.
            if found and not strict:
                return True
        return found
    except OSError:
        if strict:
            raise
        return False


def _known_level_ids():
    return [meta["level_id"] for meta, _ in _all_level_metas()]


def discover_levels(source_root, only_level_id=None, *, strict=False):
    """Level metas that exist under ``source_root`` (depth=1, fuzzy folder names).

    Matches canonical names (``05. Intermediate Plus``) as well as unprefixed or
    variant names (``Intermediate Plus``, ``5. Intermediate Plus``,
    ``Upper Intermediate``) in strict specificity order.
    """
    root = Path(source_root)
    if not root.is_dir():
        return []
    best: dict[str, tuple[int, dict, object]] = {}
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        if strict:
            raise
        return []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        matched = match_level_meta(entry.name)
        if matched is None:
            continue
        meta, builder, score = matched
        lid = meta["level_id"]
        if only_level_id is not None and lid != only_level_id:
            continue
        if not _has_level_content(entry, strict=strict):
            continue
        prev = best.get(lid)
        if prev is None or score > prev[0]:
            best[lid] = (score, dict(meta, folder_name=entry.name), builder)
    return [(meta, builder) for _, meta, builder in sorted(best.values(), key=lambda t: t[1]["level_id"])]


def resolve_library_root(selected_path) -> dict | None:
    """Smartly resolve a user-chosen library folder (read-only).

    Handles three common layouts:
      A) ``selected_path`` directly holds 1..8 level folders (canonical or unprefixed).
      B) ``selected_path`` *is* a single level folder itself (e.g. ``.../Intermediate Plus``
         with ``Student's Book.pdf``) -> ``source_root = selected_path.parent`` and
         ``only_level_id = meta["level_id"]`` so unrelated sibling files on Desktop are ignored.
      C) ``selected_path`` is a 1-2 level wrapper folder (e.g. torrent folder
         ``English File 5\\Latham-Koenig...\\05. Intermediate Plus``) -> finds the
         inner folder containing the level directories.
    """
    selected = Path(selected_path).expanduser()
    try:
        if not selected.is_dir():
            return None
    except OSError:
        return None

    # Step A: direct children (depth=1)
    direct = discover_levels(selected)
    if direct:
        return {"source_root": selected, "levels": direct, "only_level_id": None}

    # Step B: selected_path itself is one level folder
    self_match = match_level_meta(selected.name)
    if self_match is not None and _has_level_content(selected) and selected.parent != selected:
        meta, builder, _ = self_match
        return {
            "source_root": selected.parent,
            "levels": [(dict(meta, folder_name=selected.name), builder)],
            "only_level_id": meta["level_id"],
        }

    # Step C: wrapper folders 1 or 2 levels deep
    def _iter_subdirs(parent: Path):
        out = []
        try:
            for p in sorted(parent.iterdir(), key=lambda x: x.name.lower()):
                if p.name.startswith(".") or p.name.lower() in _SKIP_WRAPPER_NAMES:
                    continue
                try:
                    if p.is_dir():
                        out.append(p)
                except OSError:
                    continue
        except OSError:
            pass
        return out

    depth1 = _iter_subdirs(selected)[:100]
    for depth_dirs in (depth1, [g for d in depth1 for g in _iter_subdirs(d)][:200]):
        candidates = []
        for cand in depth_dirs:
            found = discover_levels(cand)
            if found:
                candidates.append((len(found), str(cand).lower(), cand, found))
        if candidates:
            candidates.sort(key=lambda item: (-item[0], item[1]))
            _, _, best_dir, best_levels = candidates[0]
            return {"source_root": best_dir, "levels": best_levels, "only_level_id": None}

    return None


def describe_unrecognized_folder(selected_path) -> str:
    """Human-friendly 400 detail naming what subfolders were actually seen."""
    selected = Path(selected_path).expanduser()
    subdirs: list[str] = []
    try:
        for p in sorted(selected.iterdir(), key=lambda x: x.name.lower()):
            if p.name.startswith("."):
                continue
            try:
                if p.is_dir():
                    subdirs.append(p.name)
                    if len(subdirs) >= 5:
                        break
            except OSError:
                continue
    except OSError:
        pass
    seen = ", ".join(subdirs) if subdirs else "(no subfolders found)"
    return (
        f"No English File level folders (01. Beginner .. 08. Advanced Plus with "
        f"Student's Book.pdf) found in {selected} (checked 2 levels deep). "
        f"Subfolders seen: {seen}."
    )


def _write_manifest(manifest, manifests_dir=None):
    target_dir = Path(manifests_dir) if manifests_dir is not None else Path(MANIFESTS_DIR)
    os.makedirs(str(target_dir), exist_ok=True)
    out_path = str(target_dir / (manifest["level_id"] + ".json"))
    write_json(out_path, manifest)
    return out_path


_PUBLISH_RECOVERY_DIR = ".publish_recovery"
_RECOVERY_ACTIVE = "ACTIVE"
_RECOVERY_META = "meta.json"


def _recovery_dir(target_dir: Path) -> Path:
    return target_dir.parent / _PUBLISH_RECOVERY_DIR


def _write_synced_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _clear_publish_recovery(recovery_dir: Path) -> None:
    (recovery_dir / _RECOVERY_ACTIVE).unlink(missing_ok=True)
    shutil.rmtree(recovery_dir, ignore_errors=True)


def _prepare_publish_recovery(
    target_dir: Path,
    backup: dict[Path, bytes | None],
    settings_meta: dict | None,
) -> Path:
    recovery_dir = _recovery_dir(target_dir)
    if recovery_dir.exists():
        shutil.rmtree(recovery_dir, ignore_errors=True)
    backup_dir = recovery_dir / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)

    backed_up_ids = []
    absent_ids = []
    for dest in sorted(backup):
        lid = dest.stem
        data = backup[dest]
        if data is None:
            absent_ids.append(lid)
        else:
            _write_synced_bytes(backup_dir / (lid + ".bak"), data)
            backed_up_ids.append(lid)

    meta = {
        "backed_up_ids": backed_up_ids,
        "absent_ids": absent_ids,
        "settings": settings_meta,
    }
    _write_synced_bytes(
        recovery_dir / _RECOVERY_META,
        json.dumps(meta, ensure_ascii=False).encode("utf-8"),
    )

    active_path = recovery_dir / _RECOVERY_ACTIVE
    fd = os.open(str(active_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        os.write(fd, b"active\n")
        os.fsync(fd)
    finally:
        os.close(fd)
    return recovery_dir


def recover_pending_publication(manifests_dir=None, *, cleanup_stale_staging: bool = False) -> bool:
    """Restore manifests and settings if a previous publish crashed mid-commit."""
    target_dir = Path(manifests_dir) if manifests_dir is not None else Path(MANIFESTS_DIR)
    parent_dir = target_dir.parent
    recovery_dir = _recovery_dir(target_dir)
    active_path = recovery_dir / _RECOVERY_ACTIVE
    recovered = False

    with LIBRARY_LOCK:
        if active_path.exists():
            try:
                meta = json.loads((recovery_dir / _RECOVERY_META).read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    raise ValueError("Invalid recovery metadata")
                backed_up = list(meta.get("backed_up_ids") or [])
                absent = list(meta.get("absent_ids") or [])
                backup_dir = recovery_dir / "backup"
                snapshots = [(lid, (backup_dir / (lid + ".bak")).read_bytes()) for lid in backed_up]
            except (OSError, ValueError, TypeError) as exc:
                quarantine = parent_dir / (".publish_recovery_corrupt_%d" % time.time_ns())
                try:
                    shutil.move(str(recovery_dir), str(quarantine))
                except OSError:
                    _clear_publish_recovery(recovery_dir)
                print("Publish recovery journal unusable (%s); moved aside." % exc, file=sys.stderr)
            else:
                os.makedirs(str(target_dir), exist_ok=True)
                for lid, data in snapshots:
                    dest = target_dir / (lid + ".json")
                    tmp = dest.with_suffix(".restore.tmp")
                    _write_synced_bytes(tmp, data)
                    os.replace(str(tmp), str(dest))

                for lid in absent:
                    (target_dir / (lid + ".json")).unlink(missing_ok=True)

                for pattern in ("*.rollback.tmp", "*.restore.tmp"):
                    for stray in target_dir.glob(pattern):
                        stray.unlink(missing_ok=True)

                config.restore_source_root_snapshot(meta.get("settings"))
                _clear_publish_recovery(recovery_dir)
                pdf_renderer.clear_cache()
                recovered = True
        elif recovery_dir.exists():
            shutil.rmtree(recovery_dir, ignore_errors=True)

        if cleanup_stale_staging and parent_dir.is_dir():
            for entry in parent_dir.iterdir():
                if entry.is_dir() and entry.name.startswith(".manifests_stage_"):
                    shutil.rmtree(entry, ignore_errors=True)

    return recovered


def _commit_staged_manifests(staging_dir: Path, target_dir: Path, present_ids: set[str],
                             finalize=None):
    """Keep backups until both publication and the optional settings write succeed.

    Snapshots any existing known-level manifests both in memory and in a
    persistent recovery journal before touching ``target_dir`` so either an
    in-process exception or a sudden process termination restores the previous
    set cleanly on recovery instead of leaving a half-replaced library.
    """
    os.makedirs(str(target_dir), exist_ok=True)
    if _recovery_dir(target_dir).exists():
        recover_pending_publication(manifests_dir=target_dir)

    known = set(_known_level_ids())
    backup: dict[Path, bytes | None] = {}
    for lid in sorted(known | present_ids):
        dest = target_dir / (lid + ".json")
        try:
            backup[dest] = dest.read_bytes()
        except FileNotFoundError:
            backup[dest] = None

    settings_meta = config.snapshot_source_root() if finalize is not None else None
    recovery_dir = _prepare_publish_recovery(target_dir, backup, settings_meta)

    staged_files = {p.name: p for p in sorted(staging_dir.glob("*.json"))}
    removed = []
    changed = []
    try:
        for fname, staged_path in staged_files.items():
            dest = target_dir / fname
            os.replace(str(staged_path), str(dest))
            changed.append(dest)
        for level_id in _known_level_ids():
            if level_id in present_ids:
                continue
            stale = target_dir / (level_id + ".json")
            if backup[stale] is not None:
                os.remove(str(stale))
                changed.append(stale)
                removed.append(level_id)
        if finalize is not None:
            finalize()
    except Exception:
        failed = []
        for dest in reversed(changed):
            data = backup[dest]
            try:
                if data is None:
                    dest.unlink(missing_ok=True)
                else:
                    tmp = dest.with_suffix(".rollback.tmp")
                    tmp.write_bytes(data)
                    os.replace(str(tmp), str(dest))
            except OSError:
                failed.append(dest.name)
        if failed:
            raise OSError("Manifest rollback failed: " + ", ".join(sorted(failed)))
        config.restore_source_root_snapshot(settings_meta)
        _clear_publish_recovery(recovery_dir)
        raise
    _clear_publish_recovery(recovery_dir)
    return removed


def index_all_levels(source_root, progress_cb=None, only_level_id=None, *, finalize=None):
    """Index levels under ``source_root`` and roll back if publication fails.

    * All discovered levels are built and written into a sibling temporary
      staging directory first so an error mid-scan never leaves partial
      manifests or breaks the previously active library.
    * When ``only_level_id`` is set (single-level selection), only that level is
      indexed so unrelated sibling folders are untouched.
    * Stale manifests of *known* levels that are no longer present are removed
      only after every new level builds cleanly.
    * ``progress_cb(step, total, level_folder, status)`` is called before and
      after each level.
    * The server passes a final settings write as ``finalize``. CLI calls omit it.
    * The renderer's open-document / image cache is cleared at the end.
    * Nothing is written to ``./audit`` here (only the explicit CLI ``--verify``
      flag does that).
    """
    prev_root = _CURRENT_ROOT
    root = set_source_root_for_indexing(source_root)
    if root is None or not Path(root).is_dir():
        _reset_current_root(prev_root)
        raise ValueError("library folder does not exist: %s" % (source_root,))

    target_dir = Path(MANIFESTS_DIR)
    try:
        os.makedirs(str(target_dir.parent), exist_ok=True)
        recover_pending_publication(manifests_dir=target_dir)
        discovered = discover_levels(root, only_level_id=only_level_id, strict=True)
        if not discovered:
            raise ValueError("No accessible levels found. The previous index was kept.")
        total = len(discovered)
        indexed = []
        present = {meta["level_id"] for meta, _ in discovered}
        # Failure to remove an empty staging directory must not undo success.
        with tempfile.TemporaryDirectory(
            prefix=".manifests_stage_", dir=target_dir.parent, ignore_cleanup_errors=True
        ) as tmp:
            staging_dir = Path(tmp)
            for step, (meta, builder) in enumerate(discovered, start=1):
                name = meta["folder_name"]
                if progress_cb:
                    progress_cb(step, total, name, "indexing")
                manifest, _stats = builder(meta, root)
                _write_manifest(manifest, manifests_dir=staging_dir)
                for book, info in manifest["books"].items():
                    if info and info.get("rel_path"):
                        pdf = (Path(root) / info["rel_path"]).resolve(strict=True)
                        pdf.relative_to(Path(root).resolve())
                        if progress_cb:
                            progress_cb(step, total, name, "indexing search (%s)" % book.upper())
                        book_search.pages(target_dir.parent / "search", meta["level_id"], book, pdf)
                indexed.append(
                    {
                        "level_id": meta["level_id"],
                        "folder_name": name,
                        "units": len(manifest["units"]),
                        "audio": len(manifest["audio"]),
                        "video": len(manifest["video"]),
                    }
                )
                if progress_cb:
                    progress_cb(step, total, name, "done")

            with LIBRARY_LOCK:
                removed = _commit_staged_manifests(staging_dir, target_dir, present, finalize)
                pdf_renderer.clear_cache()
    except Exception:
        _reset_current_root(prev_root)
        raise

    return {
        "source_root": str(root),
        "total": total,
        "indexed": indexed,
        "removed": removed,
        "skipped": [lid for lid in _known_level_ids() if lid not in present],
    }


def _print_progress(step, total, name, status):
    print("[%d/%d] %s %s" % (step, total, name, status))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    write_audit = ("--verify" in argv) or ("--audit" in argv)

    root = get_source_root()
    if root is None:
        print(
            "No library folder configured. Set EF_SOURCE_ROOT, or pick a folder "
            "in the app (Library Setup), then run again."
        )
        return 2
    print("SOURCE_ROOT: %s" % root)

    try:
        result = index_all_levels(root, progress_cb=_print_progress)
    except (OSError, ValueError) as exc:
        print("Indexing failed: %s" % exc, file=sys.stderr)
        return 1
    for lid in result["removed"]:
        print("removed stale manifest %s" % (Path(MANIFESTS_DIR) / (lid + ".json")))
    for entry in result["indexed"]:
        out_path = Path(MANIFESTS_DIR) / (entry["level_id"] + ".json")
        print(
            "wrote %s  (units=%d, audio=%d, video=%d)"
            % (out_path, entry["units"], entry["audio"], entry["video"])
        )
    print(
        "indexed %d level(s); removed %d stale manifest(s)"
        % (len(result["indexed"]), len(result["removed"]))
    )

    if write_audit:  # explicit opt-in only; never during normal UI indexing
        all_stats = []
        manifests = {}
        for meta in LEVELS:
            manifest, stats = build_level(meta, root)
            all_stats.append(stats)
            manifests[meta["level_id"]] = manifest
        os.makedirs(AUDIT_DIR, exist_ok=True)
        with open(VERIFY_PATH, "w", encoding="utf-8") as f:
            f.write(build_verify(all_stats, manifests, root))
        print("wrote %s" % VERIFY_PATH)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
