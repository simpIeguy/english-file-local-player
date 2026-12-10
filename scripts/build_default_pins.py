#!/usr/bin/env python
"""Gate 10B/10C — build ``./src/default_pins.json`` automatically.

The script scans the Student's Book of a level (read-only), finds every audio
track badge and every Video capsule of each unit with local OCR + an OpenCV
colour proof, and writes page-relative pin coordinates into a JSON file that
the backend seeds into the ``pins`` SQLite table.

Usage::

    build_default_pins.py --level 05_intermediate_plus      # one whole level
    build_default_pins.py --level 01_beginner --unit 1A     # one unit (fast check)
    build_default_pins.py --all                             # every level 01..08
    build_default_pins.py --all --force                     # ignore checkpoints

Every finished unit is recorded in the ``_completed_units`` section of
``default_pins.json`` itself, so a later ``--all`` run resumes after the last
unit (``--force`` rebuilds from scratch).  ``./src/default_offsets.json``
supplies the printed-page -> PDF-page offset of the five levels whose Student's
Book has no embedded table of contents (03, 05, 06, 07, 08); levels 01, 02 and
04 use ``unit["sb_page_start"]`` straight from the manifest.

Speed (vs the Gate 10A spike):

* the page is rendered so its height is exactly ``TARGET_HEIGHT`` pixels
  (``scale = 1350 / page.rect.height``) instead of a fixed ``scale=2.0``;
* the 180-degree classifier is disabled (``use_angle_cls=False`` plus
  ``use_det=True, use_cls=False, use_rec=True`` on every call);
* the recogniser runs six crops per forward pass (``rec_batch_num=6``);
* OCR results are cached per PDF page, so the same Grammar/Vocabulary Bank page
  is never recognised twice.

Only ``./src/default_pins.json``, ``./build_cache/`` and ``./audit/gate10c_build.txt``
are written.  ``SOURCE_ROOT`` stays read-only.
No textbook text is stored in the output — only coordinates and media ids.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from rapidocr_onnxruntime import RapidOCR

try:  # UTF-8 console on Windows
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

PROJECT = Path(__file__).resolve().parents[1]
MANIFESTS = PROJECT / "data" / "manifests"
OUT_PATH = PROJECT / "src" / "default_pins.json"
OFFSETS_PATH = PROJECT / "src" / "default_offsets.json"
PAGE_MAP_PATH = PROJECT / "src" / "default_page_map.json"
CACHE_DIR = PROJECT / "build_cache"
OCR_CACHE_PATH = CACHE_DIR / "default_pins_ocr_cache.json"
PROGRESS_PATH = CACHE_DIR / "default_pins_progress.json"
REPORT_PATH = PROJECT / "audit" / "gate10c_build.txt"

# Gate 10C: a unit counts as done only when its id is listed here, inside
# default_pins.json itself, so the checkpoint travels with the data file.
COMPLETED_KEY = "_completed_units"
TOC_LEVELS = {"01_beginner", "02_elementary", "04_intermediate"}
PE_BASE_PRINTED = 8          # printed page of the first unit (1A) in every SB

TARGET_HEIGHT = 1350.0       # rendered page height in px (was 1500..2900 in the spike)
SAT_S_MIN = 45               # colour proof: saturation
SAT_V_MIN = 60               # colour proof: value
MIN_SAT_FRACTION = 0.05      # >=5% of the icon+number patch must be colourful
TAIL_UNIT_PAGES = 6          # page count assumed for the very last unit

HEAD_RE = re.compile(r"(LISTENING|VOCABULARY|PRONUNCIATION|GRAMMAR|READING|SPEAKING)", re.I)
BANK_REF_RE = re.compile(
    r"(Grammar|Vocabulary|Sound|Communication)\s*Bank.{0,20}?[pP][\.\s]*(\d{1,3})", re.I
)


# ---------------------------------------------------------------------------
# configuration helpers
# ---------------------------------------------------------------------------
def source_root() -> Path:
    cfg = json.loads((PROJECT / "data" / "app_settings.json").read_text(encoding="utf-8"))
    return Path(cfg["source_root"])


def load_manifest(level_id: str) -> dict:
    return json.loads((MANIFESTS / f"{level_id}.json").read_text(encoding="utf-8"))


def default_offsets() -> dict:
    """``{level_id: offset}`` from ``src/default_offsets.json`` (Gate 10C)."""
    if not OFFSETS_PATH.is_file():
        return {}
    try:
        data = json.loads(OFFSETS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for level_id, per_book in (data or {}).items():
        if str(level_id).startswith("_"):
            continue
        value = (per_book or {}).get("sb")
        if value is not None:
            out[level_id] = int(value)
    return out


def page_map(level_id: str) -> dict:
    """Exact ``{printed page: PDF page}`` from ``src/default_page_map.json``.

    Gate 14F: a single offset is not enough at the back of the book, where the
    Communication / Writing / Grammar Bank / Vocabulary Bank / Sound Bank
    sections are printed with a different shift.  ``scripts/solve_page_map.py``
    OCRs the page number in the corner of every page and stores the exact map;
    the jump pins resolve "p.166" through it.  An absent file simply means
    "fall back to the level offset".
    """
    try:
        data = json.loads(PAGE_MAP_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    record = (data or {}).get(level_id) or {}
    raw = record.get("printed_to_pdf") or {}
    out = {}
    for printed, pdf in raw.items():
        try:
            out[int(printed)] = int(pdf)
        except (TypeError, ValueError):
            continue
    return out


def resolve_printed(printed: int, offset, page_map_data=None):
    """PDF page for a printed page: the exact map wins, the offset is the fallback."""
    if page_map_data:
        exact = page_map_data.get(int(printed))
        if exact:
            return int(exact)
    if offset is None:
        return None
    return int(printed) + int(offset)


def first_unit(manifest: dict):
    for unit in manifest.get("units", []):
        if unit.get("unit_id") == "1A":
            return unit
    units = manifest.get("units") or []
    return units[0] if units else None


def level_offset(level_id: str, manifest: dict, solved=None):
    """Printed-page -> PDF-page offset for one Student's Book.

    * 01/02/04 keep exact TOC pages in ``sb_page_start``; their offset is
      ``1A.sb_page_start - 8`` and is used only to map "p.XXX" bank references.
    * 03/05..08 know only ``sb_printed_page_hint`` and use the solved value
      from ``src/default_offsets.json``.
    """
    solved = solved if solved is not None else default_offsets()
    value = solved.get(level_id)
    if value is not None:
        return int(value)
    unit = first_unit(manifest)
    start = unit.get("sb_page_start") if unit else None
    if start is not None:
        hint = unit.get("sb_printed_page_hint")
        return int(start) - (int(hint) if hint is not None else PE_BASE_PRINTED)
    return None


def uses_manifest_pages(level_id: str, manifest: dict) -> bool:
    """True when a unit's exact PDF page is already in the manifest (01/02/04)."""
    if level_id in TOC_LEVELS:
        return True
    unit = first_unit(manifest)
    return bool(unit and unit.get("sb_page_start") is not None)


def unit_start(unit: dict, offset, from_manifest: bool = False):
    """PDF page (1-based) where the unit opens in the Student's Book."""
    if from_manifest and unit.get("sb_page_start") is not None:
        return int(unit["sb_page_start"])
    hint = unit.get("sb_printed_page_hint")
    if hint is not None and offset is not None:
        return int(hint) + int(offset)
    start = unit.get("sb_page_start")
    return int(start) if start else None


def unit_page_ranges(manifest: dict, offset, from_manifest: bool = False):
    """``{unit_id: [pdf pages]}`` — start of the unit .. start of the next unit."""
    units = manifest.get("units", [])
    starts = [unit_start(u, offset, from_manifest) for u in units]
    ranges = {}
    for i, unit in enumerate(units):
        start = starts[i]
        if start is None:
            continue
        if i + 1 < len(units) and starts[i + 1] is not None:
            end = starts[i + 1]
        else:
            end = start + TAIL_UNIT_PAGES
        ranges[unit["unit_id"]] = list(range(start, end))
    return ranges


# ---------------------------------------------------------------------------
# rendering + OCR (cached)
# ---------------------------------------------------------------------------
class PdfBook:
    """One open PyMuPDF document, rendered at a fixed pixel height."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.doc = pymupdf.open(str(self.path))

    def render(self, page_num: int) -> np.ndarray:
        page = self.doc[page_num - 1]
        scale = TARGET_HEIGHT / page.rect.height
        pix = page.get_pixmap(
            matrix=pymupdf.Matrix(scale, scale),
            colorspace=pymupdf.csRGB,
            alpha=False,
        )
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
        return arr[:, :, ::-1].copy()

    def close(self):
        try:
            self.doc.close()
        except Exception:  # pragma: no cover - best effort
            pass


def make_engine() -> RapidOCR:
    engine = RapidOCR(use_angle_cls=False, use_text_det=True)
    try:  # Gate 10C: recognise a batch of six crops per forward pass
        engine.text_recognizer.rec_batch_num = 6
    except Exception:  # pragma: no cover - keep the default if the attribute moves
        pass
    return engine


class PageOCRCache:
    """Per-(level, pdf page) OCR cache persisted under ``./build_cache``."""

    def __init__(self, path: Path):
        self.path = path
        self.data = {}
        self.dirty = False
        self.hits = 0
        self.misses = 0
        if path.is_file():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.data = {}

    def _key(self, level_id: str, page_num: int) -> str:
        return f"{level_id}|{int(page_num)}"

    def get(self, level_id: str, page_num: int):
        rec = self.data.get(self._key(level_id, page_num))
        if not rec:
            return None
        self.hits += 1
        boxes = [
            {"box": (b[0], b[1], b[2], b[3]), "text": b[4], "score": b[5]}
            for b in rec.get("boxes", [])
        ]
        return {"w": int(rec["w"]), "h": int(rec["h"]), "boxes": boxes}

    def put(self, level_id: str, page_num: int, shape, boxes):
        self.misses += 1
        self.data[self._key(level_id, page_num)] = {
            "w": int(shape[1]),
            "h": int(shape[0]),
            "boxes": [
                [round(b["box"][0], 1), round(b["box"][1], 1),
                 round(b["box"][2], 1), round(b["box"][3], 1),
                 b["text"], round(b["score"], 4)]
                for b in boxes
            ],
        }
        self.dirty = True

    def save(self):
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, separators=(",", ":")),
                       encoding="utf-8")
        tmp.replace(self.path)
        self.dirty = False


def ocr_page(engine: RapidOCR, img: np.ndarray):
    res, _ = engine(img, use_det=True, use_cls=False, use_rec=True)
    boxes = []
    for box, text, score in res or []:
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        boxes.append({
            "box": (min(xs), min(ys), max(xs), max(ys)),
            "text": str(text),
            "score": float(score),
        })
    return boxes


def render_and_ocr(engine, cache, book: PdfBook, level_id: str, page_num: int):
    """Return ``(img, boxes)``; OCR is skipped when the page is already cached."""
    img = book.render(page_num)
    cached = cache.get(level_id, page_num)
    if cached and cached["w"] == img.shape[1] and cached["h"] == img.shape[0]:
        return img, cached["boxes"]
    boxes = ocr_page(engine, img)
    cache.put(level_id, page_num, img.shape, boxes)
    return img, boxes


# ---------------------------------------------------------------------------
# audio pins (colour proof + badge snap)
# ---------------------------------------------------------------------------
def saturated_mask(hsv: np.ndarray) -> np.ndarray:
    mask = ((hsv[..., 1] > SAT_S_MIN) & (hsv[..., 2] > SAT_V_MIN)).astype(np.uint8)
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))


def colour_proof(hsv, x_label: float, box, h: float):
    x0, y0, x1, y1 = box
    rx0 = int(max(0, x_label - 1.25 * h))
    rx1 = int(min(hsv.shape[1], x_label + 1.55 * h))
    ry0 = int(max(0, y0 - 0.20 * h))
    ry1 = int(min(hsv.shape[0], y1 + 0.20 * h))
    roi = hsv[ry0:ry1, rx0:rx1]
    if roi.size == 0:
        return False, 0.0, 0, (rx0, ry0, rx1, ry1)
    mask = (roi[..., 1] > SAT_S_MIN) & (roi[..., 2] > SAT_V_MIN)
    px = int(mask.sum())
    frac = px / float(mask.size)
    ok = frac >= MIN_SAT_FRACTION and px >= 0.45 * h * h
    return ok, frac, px, (rx0, ry0, rx1, ry1)


def snap_to_badge(mask, cx: float, cy: float, h: float, shape):
    height, width = shape[:2]
    x0 = int(max(0, cx - 2.4 * h)); x1 = int(min(width, cx + 0.9 * h))
    y0 = int(max(0, cy - 1.1 * h)); y1 = int(min(height, cy + 1.1 * h))
    roi = mask[y0:y1, x0:x1]
    if roi.size == 0:
        return None
    n, _lab, stats, cents = cv2.connectedComponentsWithStats(roi, 8)
    best = None
    for i in range(1, n):
        _x, _y, w, hh, area = stats[i]
        if not (0.7 * h <= hh <= 2.4 * h and 0.7 * h <= w <= 2.4 * h):
            continue
        if not (0.70 <= w / float(hh) <= 1.40):
            continue
        if area < 0.35 * h * h or area / float(w * hh) < 0.50:
            continue
        cxr, cyr = cents[i]
        dist = abs((x0 + cxr) - cx)
        if best is None or area > best[3] or (area == best[3] and dist < best[2]):
            best = (x0 + cxr, y0 + cyr, dist, area)
    if best is None:
        return None
    return best[0], best[1]


def find_audio_pins(img, hsv, mask, boxes, tracks):
    """One entry per track: the first OCR box that matches the label with a badge."""
    findings = {}
    for track in tracks:
        label = str(track["label"])
        patterns = [
            re.compile(r"(?<!\d)" + re.escape(label) + r"(?!\d)"),
            re.compile(r"(?<!\d)" + re.escape(label).replace(r"\.", r"[.,]") + r"(?!\d)"),
        ]
        result = None
        for pat in patterns:
            for b in boxes:
                m = pat.search(b["text"])
                if not m:
                    continue
                x0, y0, x1, y1 = b["box"]
                h = max(1.0, y1 - y0)
                chars = max(len(b["text"]), 1)
                x_label = x0 + (m.start() / chars) * (x1 - x0)
                y_label = 0.5 * (y0 + y1)
                ok, frac, px, rect = colour_proof(hsv, x_label, b["box"], h)
                cand = {
                    "label": label, "text": b["text"], "score": b["score"],
                    "box": (x0, y0, x1, y1), "x": x_label, "y": y_label,
                    "colour_ok": ok, "colour_fraction": frac, "colour_px": px,
                    "colour_rect": rect, "badge_snapped": False, "h": h,
                }
                if ok:
                    snapped = snap_to_badge(mask, x_label, y_label, h, img.shape)
                    if snapped:
                        cand["x"], cand["y"] = snapped
                        cand["badge_snapped"] = True
                    result = cand
                    break
                if result is None:
                    result = cand
            if result and result["colour_ok"]:
                break
        findings[label] = result
    return findings


# ---------------------------------------------------------------------------
# video pins (capsule + heading) — Gate 12B improved detector
# ---------------------------------------------------------------------------
# The badge on every lesson page is a saturated round play button with a very
# dark "Video" capsule glued to its right.  RapidOCR frequently fails to read
# the small white-on-black word, so the capsule is located by fusing three
# independent signals (OCR "Video", OCR "Watch ...", direct OpenCV shape).
DARK_CAP_V = 85                  # the "Video" capsule is a very dark shape
CAP_DARK_FILL = 0.35             # dark pixels / capsule bounding box
CAP_W_MIN, CAP_W_MAX = 25, 95    # capsule width in px (1350px-tall render)
CAP_H_MIN, CAP_H_MAX = 12, 32    # capsule height in px
CIRCLE_S_MIN, CIRCLE_V_MIN = 55, 70
CIRCLE_H_MIN, CIRCLE_H_MAX = 12, 42
CIRCLE_FILL_MIN = 0.50
CIRCLE_MIN_AREA = 80
WATCH_LEFT_WINDOW = 120          # px left of a "Watch ..." box to look for the capsule

VIDEO_WORD_RE = re.compile(r"\bvideo\b", re.I)
WATCH_HEAD_RE = re.compile(r"^\s*(?:[a-eA-E]\s*)?watch\b", re.I)
HEAD_SKILLS = ("GRAMMAR", "PRONUNCIATION", "VOCABULARY", "LISTENING",
               "READING", "SPEAKING", "CONVERSATION")


def _dark_capsules(hsv):
    """Very dark blobs of capsule size that carry white 'Video' text."""
    V = hsv[..., 2]
    dark = (V < DARK_CAP_V).astype(np.uint8)
    n, _lab, stats, cents = cv2.connectedComponentsWithStats(dark, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if not (CAP_W_MIN <= w <= CAP_W_MAX and CAP_H_MIN <= h <= CAP_H_MAX):
            continue
        if area / float(w * h) < CAP_DARK_FILL:
            continue
        # The white "Video" lettering + play triangle occupy ~15-25% of the
        # pill.  A blank dark blob (photo shadow) or an unrelated dark graphic
        # falls outside this band, which kills the decorative false positives.
        roi = V[y:y + h, x:x + w]
        bright = float((roi > 180).mean()) if roi.size else 0.0
        if not (0.05 <= bright <= 0.35):
            continue
        out.append({"x0": int(x), "y0": int(y), "x1": int(x + w), "y1": int(y + h),
                    "cx": float(cents[i][0]), "cy": float(cents[i][1]),
                    "w": int(w), "h": int(h)})
    return out


def _colour_circles(hsv):
    """Saturated round play badges (S > 55, V > 70)."""
    sat = ((hsv[..., 1] > CIRCLE_S_MIN) & (hsv[..., 2] > CIRCLE_V_MIN)).astype(np.uint8)
    n, _lab, stats, cents = cv2.connectedComponentsWithStats(sat, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if not (CIRCLE_H_MIN <= h <= CIRCLE_H_MAX and 0.6 <= w / max(h, 1) <= 1.6):
            continue
        if area < CIRCLE_MIN_AREA or area / float(w * h) < CIRCLE_FILL_MIN:
            continue
        out.append({"x0": int(x), "y0": int(y), "x1": int(x + w), "y1": int(y + h),
                    "cx": float(cents[i][0]), "cy": float(cents[i][1]), "h": int(h)})
    return out


def _circle_left_of(circles, cap):
    """Coloured circle sitting immediately left of a dark capsule."""
    best = None
    for ci in circles:
        if abs(ci["cy"] - cap["cy"]) > 0.8 * cap["h"]:
            continue
        if not (0.8 * cap["h"] <= ci["h"] <= 2.0 * cap["h"]):
            continue
        dx = cap["x0"] - ci["x1"]
        if not (-0.5 * cap["h"] <= dx <= 0.60 * cap["h"]):
            continue
        if best is None or ci["x1"] > best["x1"]:
            best = ci
    return best


def _capsule_over_box(caps, box):
    """The dark capsule overlapped by (or touching) an OCR box."""
    x0, y0, x1, y1 = box
    bh = max(1.0, y1 - y0)
    best = None
    for cap in caps:
        if cap["y1"] < y0 - 0.5 * bh or cap["y0"] > y1 + 0.5 * bh:
            continue
        if cap["x1"] < x0 - 1.0 * bh or cap["x0"] > x1:
            continue
        if best is None or cap["w"] > best["w"]:
            best = cap
    return best


def _capsule_left_of_box(caps, box):
    """The dark capsule whose right edge sits just left of an OCR box."""
    x0, y0, x1, y1 = box
    bh = max(1.0, y1 - y0)
    best = None
    for cap in caps:
        if cap["y1"] < y0 - 0.6 * bh or cap["y0"] > y1 + 0.6 * bh:
            continue
        dx = x0 - cap["x1"]
        if not (-0.25 * bh <= dx <= WATCH_LEFT_WINDOW):
            continue
        if best is None or dx < best[0]:
            best = (dx, cap)
    return best[1] if best else None


def _dedup_markers(markers):
    out = []
    for m in sorted(markers, key=lambda m: (m["y"], m["x"])):
        h = max(m.get("h", 12.0), 6.0)
        if any(abs(m["x"] - o["x"]) < 0.9 * h and abs(m["y"] - o["y"]) < 0.9 * h
               for o in out):
            continue
        out.append(m)
    return out


def detect_video_markers(engine, img, boxes):
    """Reliable [coloured circle + dark 'Video' capsule] detection.

    Three fused signals:

    a) an OCR box that reads ``Video``;
    b) an OCR box that starts with ``Watch`` (optionally after ``a``/``b``/``c``)
       whose left neighbour is a dark capsule with a coloured circle;
    c) a direct OpenCV search for a coloured circle with a dark capsule right
       of it (also catches capsules OCR never recognised at all).
    """
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    caps = _dark_capsules(hsv)
    circles = _colour_circles(hsv)
    markers = []

    def add_from_capsule(cap, source, evidence):
        circle = _circle_left_of(circles, cap)
        if circle is not None:
            markers.append({"x": circle["cx"], "y": circle["cy"],
                            "h": float(circle["h"]), "source": source,
                            "evidence": evidence, "confirmed": True})
        else:
            markers.append({"x": cap["x0"] - 0.6 * cap["h"], "y": cap["cy"],
                            "h": float(cap["h"]), "source": source,
                            "evidence": evidence, "confirmed": True})

    # (a) OCR box that reads "Video"
    for b in boxes:
        text = b["text"].strip()
        if not VIDEO_WORD_RE.search(text) or len(text) > 40:
            continue
        cap = _capsule_over_box(caps, b["box"])
        if cap is not None:
            add_from_capsule(cap, "ocr-video", text)
        elif re.fullmatch(r"[\(\[]?\s*video\s*[\)\]]?[.:]?", text, re.I):
            # A standalone "Video" label whose dark pill was not segmented.
            x0, y0, x1, y1 = b["box"]
            h = max(1.0, y1 - y0)
            markers.append({"x": x0 - 0.6 * h, "y": 0.5 * (y0 + y1), "h": h,
                            "source": "ocr-video-text", "evidence": text,
                            "confirmed": True})

    # (b) OCR box that starts with "Watch" whose left neighbour is the capsule
    for b in boxes:
        text = b["text"].strip()
        if not WATCH_HEAD_RE.match(text):
            continue
        cap = _capsule_left_of_box(caps, b["box"])
        if cap is not None:
            add_from_capsule(cap, "ocr-watch", text)

    # (c) direct OpenCV: coloured circle + dark capsule to its right
    for cap in caps:
        circle = _circle_left_of(circles, cap)
        if circle is None:
            continue
        markers.append({"x": circle["cx"], "y": circle["cy"],
                        "h": float(circle["h"]), "source": "cv-capsule",
                        "evidence": "", "confirmed": True})

    return _dedup_markers(markers)


def video_capsules(img):
    """Direct OpenCV capsule search (kept for backwards compatibility)."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    circles = _colour_circles(hsv)
    out = []
    for cap in _dark_capsules(hsv):
        circle = _circle_left_of(circles, cap)
        if circle is None:
            continue
        out.append({"x": circle["cx"], "y": circle["cy"], "h": float(circle["h"]),
                    "source": "cv-capsule", "evidence": "", "confirmed": True})
    return out


def read_capsule(engine, img, cx, cy, h):
    x0 = int(max(0, cx - 1.6 * h)); x1 = int(min(img.shape[1], cx + 6.5 * h))
    y0 = int(max(0, cy - 0.9 * h)); y1 = int(min(img.shape[0], cy + 0.9 * h))
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return ""
    big = cv2.resize(crop, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    res, _ = engine(big, use_det=True, use_cls=False, use_rec=True)
    return " ".join(t for _b, t, _s in (res or [])).strip()


def find_video_markers(engine, img, boxes):
    """Gate 12B: the reliable three-signal detector (engine kept unused)."""
    return detect_video_markers(engine, img, boxes)


def nearest_heading(boxes, marker_y, marker_h, marker_x=None, page_w=None):
    """Nearest uppercase section heading above a marker.

    The heading must sit roughly above the marker horizontally (the two-column
    split of some books is not exactly at the page midpoint, so a plain
    left/right test would lose the right column); ``page_w`` is accepted for
    backwards compatibility.
    """
    cands = []
    for b in boxes:
        text = b["text"].strip()
        if not HEAD_RE.search(text):
            continue
        letters = [c for c in text if c.isalpha()]
        if not letters:
            continue
        if sum(c.isupper() for c in letters) / len(letters) < 0.70:
            continue
        if b["box"][3] > marker_y - 0.3 * marker_h:
            continue
        if marker_x is not None:
            bx0, bx1 = b["box"][0], b["box"][2]
            if marker_x < bx0 - 120 or marker_x > bx1 + 120:
                continue
        cands.append(b)
    if not cands:
        return None
    return max(cands, key=lambda b: b["box"][3])


def parse_video_label(label):
    m = re.match(r"^\s*(\d+[A-Z])\s*[·.\-]\s*(\d+)\s*(.*)$", label or "")
    if not m:
        return None, ""
    return m.group(2), m.group(3).strip()


def parse_video_section(label):
    """``(section_number, {skills})`` from a label like ``'7A · 1 Grammar A'``."""
    m = re.match(r"^\s*(\d+[A-Z])\s*[·.\-]\s*(.*)$", label or "")
    rest = m.group(2) if m else (label or "")
    up = rest.upper()
    nm = re.match(r"\s*(\d+)", rest)
    num = nm.group(1) if nm else None
    skills = {s for s in HEAD_SKILLS if s in up}
    return num, skills


def capsule_section(marker, boxes, page_w):
    """``(section_number, {skills})`` of the heading above a capsule."""
    head = marker.get("heading")
    if head is None:
        head = nearest_heading(boxes, marker["y"], marker["h"], marker["x"], page_w)
    if head is None:
        return None, set()
    up = head["text"].upper()
    nm = re.search(r"(\d+)", up)
    num = nm.group(1) if nm else None
    skills = {s for s in HEAD_SKILLS if s in up}
    return num, skills


def section_score(video, marker):
    """Section evidence: the capsule heading must mention the video's skill.

    A shared skill word (LISTENING / GRAMMAR / ...) is required, which rejects
    the unrelated ``Colloquial English`` capsules that live between units; a
    matching section number only refines the ranking.
    """
    vnum, vskills = parse_video_section(video.get("label"))
    cnum, cskills = marker.get("sec_num"), marker.get("sec_skill") or set()
    if not (vskills & set(cskills)):
        return 0
    score = 3
    if vnum is not None and cnum is not None and vnum == cnum:
        score += 2
    return score


def marker_score(video, marker):
    """Backwards-compatible heading score used by ``assign_videos``."""
    vnum, vskill = parse_video_label(video.get("label"))
    head = marker.get("heading")
    if head is None:
        return 0
    htext = head["text"].upper()
    score = 0
    for word in re.findall(r"[A-Za-z]+", vskill):
        if word.upper() in ("A", "B"):
            continue
        if word.upper() in htext:
            score += 2
    if vnum is not None:
        hm = re.match(r"\s*(\d+)", head["text"])
        if hm and hm.group(1) == str(vnum):
            score += 3
    return score


def assign_videos(videos, markers):
    """Greedy one-to-one assignment of video tracks to confirmed markers.

    A marker is accepted only when it has positive heading evidence, unless the
    unit is completely unambiguous (exactly one video and one marker).  Ties are
    broken in reading order (top-to-bottom capsule, manifest order video) so an
    ``..._a`` / ``..._b`` pair keeps its natural order.
    """
    if not videos or not markers:
        return []
    if len(videos) == 1 and len(markers) == 1:
        return [(0, markers[0], marker_score(videos[0], markers[0]))]

    pairs = []
    for vi, v in enumerate(videos):
        for mi, m in enumerate(markers):
            score = marker_score(v, m)
            if score > 0:
                pairs.append((score, -mi, -vi, vi, mi))
    pairs.sort(reverse=True)
    assigned_v, assigned_m = set(), set()
    result = []
    for score, _negm, _negv, vi, mi in pairs:
        if vi in assigned_v or mi in assigned_m:
            continue
        assigned_v.add(vi)
        assigned_m.add(mi)
        result.append((vi, markers[mi], score))
    result.sort(key=lambda item: item[0])
    return result


def assign_videos_reading_order(videos, markers):
    """Assign (missing) videos to capsules, ties broken by reading order.

    ``markers`` must already be sorted in reading order (page, column, y).
    Section evidence (number + skill) is used first; any videos/capsules left
    over are paired top-to-bottom, so two videos under one section land on the
    two capsules in the order they appear on the page.  Returns
    ``[(video_index, marker_index, score), ...]``.
    """
    if not videos or not markers:
        return []
    pairs = []
    for vi, v in enumerate(videos):
        for mi, m in enumerate(markers):
            sc = section_score(v, m)
            if sc > 0:
                pairs.append((sc, -mi, -vi, vi, mi))
    pairs.sort(reverse=True)
    assigned_v, assigned_m = set(), set()
    result = []
    for sc, _negm, _negv, vi, mi in pairs:
        if vi in assigned_v or mi in assigned_m:
            continue
        assigned_v.add(vi)
        assigned_m.add(mi)
        result.append((vi, mi, sc))
    rem_v = [i for i in range(len(videos)) if i not in assigned_v]
    rem_m = [i for i in range(len(markers)) if i not in assigned_m]
    # Leftovers are paired top-to-bottom only when the counts match exactly
    # (one free capsule per free video).  That covers two videos under one
    # section and a unit whose section headings were missed, while an unrelated
    # extra capsule (e.g. a Colloquial-English page) breaks the count and is
    # left untouched.
    if rem_v and rem_m and len(rem_v) == len(rem_m):
        for vi, mi in zip(rem_v, rem_m):
            result.append((vi, mi, 0))
    result.sort(key=lambda item: item[0])
    return result


# ---------------------------------------------------------------------------
# output helpers
# ---------------------------------------------------------------------------
def load_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def normalize_out(out: dict) -> dict:
    """Sort levels, books, page keys (numeric) and pins (top-to-bottom)."""
    result = {}
    for level_id in sorted(k for k in out if not str(k).startswith("_")):
        result[level_id] = {}
        for book in sorted(out[level_id]):
            pages = out[level_id][book]
            merged = {}
            for page in sorted(pages, key=lambda s: int(s)):
                key = str(int(page))
                # Defensive: an int key left over from an older writer merges
                # into its string twin instead of replacing its pins.
                merged.setdefault(key, []).extend(pages[page])
            result[level_id][book] = {
                key: sorted(pins, key=lambda p: (p["y"], p["x"]))
                for key, pins in merged.items()
            }
    if COMPLETED_KEY in out:
        done = out[COMPLETED_KEY] or {}
        result[COMPLETED_KEY] = {
            level: list(dict.fromkeys(done[level]))   # manifest order, no dupes
            for level in sorted(done)
        }
    return result


def merge_pins(out_level_book: dict, pins_by_page: dict) -> None:
    """Merge one unit's pins, refreshing coordinates of an existing media id.

    A normal run only appends; ``--force`` re-detects the same media ids and the
    fresh coordinates replace the stored ones instead of being ignored.
    """
    for page, pins in pins_by_page.items():
        key = str(int(page))
        dst = out_level_book.setdefault(key, [])
        index = {(p["media_type"], p["media_id"]): p for p in dst}
        for pin in pins:
            ident = (pin["media_type"], pin["media_id"])
            current = index.get(ident)
            if current is None:
                dst.append(pin)
                index[ident] = pin
            else:
                current["x"] = pin["x"]
                current["y"] = pin["y"]
                current["label"] = pin["label"]
        dst.sort(key=lambda p: (round(p["y"], 4), round(p["x"], 4)))


def add_pin(pins_by_page, page, x, y, w, h, media_type, media_id, label):
    # Page keys are strings everywhere else (JSON keys, merge_pins); keep that
    # invariant so normalize_out cannot collide an int key with a str key and
    # silently drop one page's pins.
    pins_by_page.setdefault(str(int(page)), []).append({
        "x": round(float(x) / float(w), 4),
        "y": round(float(y) / float(h), 4),
        "media_type": media_type,
        "media_id": str(media_id),
        "label": str(label),
    })


# ---------------------------------------------------------------------------
# one unit
# ---------------------------------------------------------------------------
BANK_WORD_RE = re.compile(r"\b(Grammar|Vocabulary|Sound|Communication)\s*Bank", re.I)
PAGE_REF_RE = re.compile(r"\s*[pP]\.?\s*(\d{1,3})\s*")

# Gate 14B/14E: printed cross-references ("p.152", "page 70") become clickable
# jump pins.  OCR glues the reference onto the surrounding words
# ("@GrammarBank7Ap.152", "judgep.111"), so the ``p`` only has to be *not*
# preceded by a digit or a dot — a letter in front is fine.  A range such as
# "p.20-21" is skipped because it names a spread, and so is a bare "page" word
# without a number.
JUMP_REF_RE = re.compile(
    r"(?<![\d.])(?:p\s*\.|page)\s*(\d{1,3})(?!\d)(?!\s*[\u2013\-\u2014]\s*\d)",
    re.I,
)
COMPACT_BANK_JUMP_RE = re.compile(
    r"(?:Bank|phrases)\s*\d{1,2}\s*p\s*\.\s*(\d{1,3})(?!\d)(?!\s*[\u2013\-\u2014]\s*\d)",
    re.I,
)
JUMP_BACK_RANGE_RE = re.compile(
    r"(?:(?:[\u25c0\u25c4\u2190])\s*(?:p\s*\.?\s*)?|(?<![\d.])(?:p\s*\.|page)\s*)(\d{1,3})(?!\d)",
    re.I,
)
JUMP_MAX_BOX_LEN = 48
_SKIP_BACK_PAGE_WORDS = (
    "reproduced by permission",
    "acknowledgements",
    "photo credits",
    "shutterstock",
    "the publisher would like to thank",
    "teacher's guide photocopiable",
)


def find_bank_refs(boxes, offset, page_h, page_map_data=None) -> dict:
    """``{pdf page: evidence}`` for the Bank pages referenced by one page.

    Three OCR layouts are handled:

    1. the whole reference in one box (``"Grammar Bank 1A p.140"``);
    2. the reference with no space at all (``"@GrammarBank1Ap.140"``);
    3. the bank name and the page number in separate boxes of the same line
       (``"Vocabulary Bank Adjective suffixes"`` … ``"p.160"``).
    """
    refs = {}
    shift = int(offset or 0)

    def resolve(printed):
        if page_map_data:
            exact = page_map_data.get(int(printed))
            if exact:
                return int(exact)
        return int(printed) + shift

    for b in boxes:
        m = BANK_REF_RE.search(b["text"])
        if m:
            refs[resolve(int(m.group(2)))] = m.group(0)

    joined = " ".join(b["text"] for b in boxes)
    for m in BANK_REF_RE.finditer(joined):
        refs.setdefault(resolve(int(m.group(2))), m.group(0))

    bank_boxes = [b for b in boxes if BANK_WORD_RE.search(b["text"])]
    number_boxes = [b for b in boxes if PAGE_REF_RE.fullmatch(b["text"])]
    for bb in bank_boxes:
        by = 0.5 * (bb["box"][1] + bb["box"][3])
        best = None
        for nb in number_boxes:
            ny = 0.5 * (nb["box"][1] + nb["box"][3])
            dy = abs(ny - by)
            if dy <= 0.06 * page_h and (best is None or dy < best[0]):
                best = (dy, nb)
        if best is None:
            continue
        printed = int(PAGE_REF_RE.fullmatch(best[1]["text"]).group(1))
        refs.setdefault(resolve(printed), f"{bb['text'][:40]} {best[1]['text']}")
    return refs


def find_jump_pins(boxes, offset, page_num, page_count, page_map_data=None,
                   allow_range: bool = False):
    """Ready-to-store ``jump`` pins for the printed references on one page.

    Gate 14E: the badge sits on the page number itself, ``label`` carries the
    **printed** page from the book (``"↪ p.111"``) so it matches the digits on
    the paper, while ``media_id`` is the real PDF page because that is what the
    viewer has to open.
    Gate 14F: the printed -> PDF step goes through the exact page map, so a
    reference printed at the back of the book (where the shift differs by 1-2
    pages) lands on the page that really carries that number.
    Self-references and out-of-range numbers are dropped.
    """
    shift = int(offset or 0)
    found = {}
    patterns = (JUMP_BACK_RANGE_RE,) if allow_range else (JUMP_REF_RE, COMPACT_BANK_JUMP_RE)
    for b in boxes:
        text = (b["text"] or "").strip()
        if not text or len(text) > JUMP_MAX_BOX_LEN:
            continue
        if re.search(r"\b(?:go|open\s+your\s+books?)\s+(?:to|on)\s+page\s+\d+", text, re.I):
            continue
        for pat in patterns:
            for m in pat.finditer(text):
                printed = int(m.group(1))
                target = None
                if page_map_data:
                    target = page_map_data.get(printed)
                if target is None:
                    target = printed + shift
                if printed < 1 or not (1 <= target <= int(page_count)):
                    continue
                if target == int(page_num):
                    continue
                media_id = "p_%d" % target
                if media_id in found:
                    continue
                x0, y0, x1, y1 = b["box"]
                chars = max(len(text), 1)
                found[media_id] = {
                    "media_type": "jump",
                    "media_id": media_id,
                    "label": "↪ p.%d" % printed,
                    "x": x0 + (m.start(1) / float(chars)) * (x1 - x0),
                    "y": 0.5 * (y0 + y1),
                    "evidence": text,
                }
    return list(found.values())


def process_unit(engine, cache, book: PdfBook, level_id, unit, pages, audio, video, offset,
                 page_map_data=None):
    pins_by_page = {}         # pdf page -> pins (jump pins are added in the loop)
    found_audio = {}          # label -> (pdf page, finding)
    all_markers = []          # confirmed video markers with their page
    bank_refs = {}            # pdf page -> reference text
    page_costs = []

    for page_num in pages:
        t0 = time.time()
        img, boxes = render_and_ocr(engine, cache, book, level_id, page_num)
        t_ocr = time.time() - t0
        H, W = img.shape[:2]
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        mask = saturated_mask(hsv)

        findings = find_audio_pins(img, hsv, mask, boxes, audio)
        for label, finding in findings.items():
            if finding and finding["colour_ok"] and label not in found_audio:
                found_audio[label] = (page_num, finding, W, H)

        for marker in find_video_markers(engine, img, boxes):
            marker["page"] = page_num
            marker["page_w"] = W
            marker["page_h"] = H
            marker["heading"] = nearest_heading(boxes, marker["y"], marker["h"])
            all_markers.append(marker)

        bank_refs.update(find_bank_refs(boxes, offset, H, page_map_data))

        # Gate 14B: clickable "p.XX" / "page XX" cross-references.
        for jump in find_jump_pins(boxes, offset, page_num, book.doc.page_count,
                                   page_map_data):
            add_pin(pins_by_page, page_num, jump["x"], jump["y"], W, H,
                    jump["media_type"], jump["media_id"], jump["label"])

        page_costs.append({"page": page_num, "ocr_s": t_ocr})

    # audio: lesson pages first
    for track in audio:
        label = str(track["label"])
        if label not in found_audio:
            continue
        page_num, finding, W, H = found_audio[label]
        add_pin(pins_by_page, page_num, finding["x"], finding["y"], W, H,
                "audio", track["id"], label)

    # audio: missing tracks -> referenced Grammar/Vocabulary/Sound Bank pages
    missing = [t for t in audio if str(t["label"]) not in found_audio]
    bank_pages_used = []
    if missing and bank_refs:
        for bank_page in sorted(bank_refs):
            still = [t for t in missing if str(t["label"]) not in found_audio]
            if not still:
                break
            img, boxes = render_and_ocr(engine, cache, book, level_id, bank_page)
            H, W = img.shape[:2]
            hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
            mask = saturated_mask(hsv)
            findings = find_audio_pins(img, hsv, mask, boxes, still)
            bank_pages_used.append(bank_page)
            for label, finding in findings.items():
                if finding and finding["colour_ok"] and label not in found_audio:
                    found_audio[label] = (bank_page, finding, W, H)
                    add_pin(pins_by_page, bank_page, finding["x"], finding["y"], W, H,
                            "audio", next(t["id"] for t in still if str(t["label"]) == label),
                            label)

    # video
    for vi, marker, score in assign_videos(video, all_markers):
        track = video[vi]
        add_pin(pins_by_page, marker["page"], marker["x"], marker["y"],
                marker["page_w"], marker["page_h"], "video", track["id"],
                str(track.get("label") or track.get("id")))
        marker["score"] = score

    return {
        "pins_by_page": pins_by_page,
        "found_audio": found_audio,
        "markers": all_markers,
        "bank_pages": bank_pages_used,
        "bank_refs": bank_refs,
        "missing": [str(t["label"]) for t in audio if str(t["label"]) not in found_audio],
        "page_costs": page_costs,
    }


# ---------------------------------------------------------------------------
# level driver
# ---------------------------------------------------------------------------
def pin_idents(out, level_id):
    pages = ((out.get(level_id) or {}).get("sb") or {})
    return {
        (pin["media_type"], pin["media_id"])
        for pins in pages.values()
        for pin in pins
    }


def total_level_pins(out, level_id) -> int:
    pages = ((out.get(level_id) or {}).get("sb") or {})
    return sum(len(pins) for pins in pages.values())


def process_level(level_id: str, args, only_unit=None) -> dict:
    manifest = load_manifest(level_id)
    root = source_root()
    solved = default_offsets()
    offset = level_offset(level_id, manifest, solved)
    from_manifest = uses_manifest_pages(level_id, manifest)
    book_info = (manifest.get("books") or {}).get("sb")
    if not book_info or not book_info.get("rel_path"):
        raise SystemExit(f"{level_id}: no Student's Book in the manifest")
    pdf_path = root / book_info["rel_path"]

    ranges = unit_page_ranges(manifest, offset, from_manifest)
    audio_by_unit = {}
    for a in manifest.get("audio", []):
        if a.get("book") == "sb" and a.get("unit_id"):
            audio_by_unit.setdefault(a["unit_id"], []).append(a)
    video_by_unit = {}
    for v in manifest.get("video", []):
        if v.get("unit_id"):
            video_by_unit.setdefault(v["unit_id"], []).append(v)

    out = load_json(OUT_PATH, {})
    progress = load_json(PROGRESS_PATH, {})
    done = set((out.get(COMPLETED_KEY) or {}).get(level_id) or [])
    if args.force:
        done = set()

    engine = make_engine()
    cache = PageOCRCache(OCR_CACHE_PATH)
    book = PdfBook(pdf_path)
    t_level = time.time()
    mode = "manifest sb_page_start" if from_manifest else "printed hint + default_offsets"
    print(f"[{level_id}] offset={offset:+d} mode={mode} "
          f"units={len(manifest['units'])} pdf={book_info['rel_path']}", flush=True)

    total_units = len(manifest["units"])
    try:
        for index, unit in enumerate(manifest["units"], 1):
            uid = unit["unit_id"]
            if only_unit is not None and uid != only_unit:
                continue
            if uid in done:
                print(f"[{level_id}] {uid} ({index}/{total_units}) | "
                      f"skipped (checkpoint; use --force to rebuild)", flush=True)
                continue
            pages = ranges.get(uid, [])
            if not pages:
                print(f"[{level_id}] {uid} ({index}/{total_units}) | "
                      f"skipped (no page range)", flush=True)
                continue
            audio = audio_by_unit.get(uid, [])
            video = video_by_unit.get(uid, [])
            before = pin_idents(out, level_id)
            t0 = time.time()
            res = process_unit(engine, cache, book, level_id, unit, pages, audio, video, offset,
                               page_map(level_id))
            elapsed = time.time() - t0

            out.setdefault(level_id, {}).setdefault("sb", {})
            merge_pins(out[level_id]["sb"], res["pins_by_page"])
            added = pin_idents(out, level_id) - before
            out.setdefault(COMPLETED_KEY, {}).setdefault(level_id, [])
            if uid not in out[COMPLETED_KEY][level_id]:
                out[COMPLETED_KEY][level_id].append(uid)
            atomic_write_json(OUT_PATH, normalize_out(out))

            progress["done:%s" % level_id] = sorted(out[COMPLETED_KEY][level_id])
            progress["elapsed_unit:%s:%s" % (level_id, uid)] = round(elapsed, 1)
            atomic_write_json(PROGRESS_PATH, progress)
            cache.save()

            added_audio = sum(1 for kind, _mid in added if kind == "audio")
            added_video = len(added) - added_audio
            bank_pages = sorted({p for p in res["pins_by_page"] if p not in pages})
            page_txt = f"{pages[0]}..{pages[-1]}" if pages else "-"
            bank_txt = " + bank" if bank_pages else ""
            print(f"[{level_id}] {uid} ({index}/{total_units}) | "
                  f"pages {page_txt}{bank_txt} | "
                  f"+{added_audio} audio, +{added_video} video | "
                  f"total level pins: {total_level_pins(out, level_id)} | "
                  f"saved checkpoint", flush=True)
    finally:
        cache.save()
        book.close()

    elapsed_total = time.time() - t_level
    if only_unit is None:
        progress["elapsed:%s" % level_id] = round(elapsed_total, 1)
        progress["ocr:%s" % level_id] = [cache.hits, cache.misses]
        try:
            atomic_write_json(PROGRESS_PATH, progress)
        except OSError:  # pragma: no cover - best effort
            pass

    return {
        "level_id": level_id,
        "elapsed": elapsed_total,
        "ranges": ranges,
        "manifest": manifest,
        "audio_by_unit": audio_by_unit,
        "video_by_unit": video_by_unit,
        "offset": offset,
        "from_manifest": from_manifest,
        "ocr_hits": cache.hits,
        "ocr_misses": cache.misses,
    }


# ---------------------------------------------------------------------------
# videos-only pass (Gate 12B): top up missing video pins, never touch audio
# ---------------------------------------------------------------------------
MAX_VIDEO_SCAN_PAGES = 4      # a unit's real content never runs past its 4th page


def detect_unit_capsules(engine, cache, book, level_id, pages):
    """Every ``[circle + dark Video capsule]`` on a unit's lesson pages.

    The result is sorted in reading order: ``(page, column, y)``.  A capsule at
    the top of a page that continues a section opened on the previous page
    inherits that page's last heading, so ``[▶ Video]`` badges that open a new
    page still know their section.
    """
    capsules = []
    carried = None
    for page_num in pages:
        img, boxes = render_and_ocr(engine, cache, book, level_id, page_num)
        H, W = img.shape[:2]
        page_last = None
        for b in boxes:
            if not HEAD_RE.search(b["text"]):
                continue
            letters = [c for c in b["text"] if c.isalpha()]
            if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.70:
                continue
            bcx = 0.5 * (b["box"][0] + b["box"][2])
            col = 0 if bcx < W / 2.0 else 1
            key = (col, b["box"][3])
            if page_last is None or key > page_last[0]:
                page_last = (key, b)

        for marker in find_video_markers(engine, img, boxes):
            marker["page"] = page_num
            marker["page_w"] = W
            marker["page_h"] = H
            marker["col"] = 0 if marker["x"] < W / 2.0 else 1
            heading = nearest_heading(boxes, marker["y"], marker["h"],
                                      marker["x"], W)
            if heading is None and marker["y"] < 0.45 * H:
                # A badge that opens a page continues the last section of the
                # previous page (reading order runs page -> page).
                heading = carried
            marker["heading"] = heading
            marker["sec_num"], marker["sec_skill"] = capsule_section(marker, boxes, W)
            capsules.append(marker)

        if page_last is not None:
            carried = page_last[1]
    capsules.sort(key=lambda m: (m["page"], m["col"], m["y"], m["x"]))
    return capsules


def existing_unit_video_pins(out, level_id, video_ids):
    """``[(page, x, y)]`` of the unit's already-placed video pins."""
    pages = (out.get(level_id) or {}).get("sb") or {}
    placed = []
    for page, pins in pages.items():
        for pin in pins:
            if pin.get("media_type") == "video" and pin.get("media_id") in video_ids:
                placed.append((int(page), float(pin.get("x", 0.0)),
                               float(pin.get("y", 0.0))))
    return placed


def claim_capsules(existing_pins, capsules):
    """Indices of capsules already taken by a placed video pin (nearest match)."""
    claimed = set()
    for page, px, py in existing_pins:
        best = None
        for i, c in enumerate(capsules):
            if c["page"] != page:
                continue
            dx = c["x"] / float(c["page_w"]) - px
            dy = c["y"] / float(c["page_h"]) - py
            d = (dx * dx + dy * dy) ** 0.5
            if best is None or d < best[0]:
                best = (d, i)
        if best is not None and best[0] <= 0.06:
            claimed.add(best[1])
    return claimed


def is_generic_video_unit(videos):
    """True for Practical English units whose labels carry no skill word."""
    return bool(videos) and all(not parse_video_section(v.get("label"))[1]
                                for v in videos)


def assign_missing_videos(out, level_id, missing, capsules, existing_pins,
                          generic=False):
    """Attach only the not-yet-placed videos to the still-free capsules."""
    claimed = claim_capsules(existing_pins, capsules)
    free_caps = [c for i, c in enumerate(capsules) if i not in claimed]
    if generic:
        # Practical English: the manifest lists clips ``1``, ``2``, ... with no
        # skill word; they run down the spread in reading order.
        pairs = [(vi, mi, 0) for vi, mi in
                 zip(range(len(missing)), range(len(free_caps)))]
    else:
        pairs = assign_videos_reading_order(missing, free_caps)
    pages_out = out.setdefault(level_id, {}).setdefault("sb", {})
    for vi, mi, _score in pairs:
        track = missing[vi]
        cap = free_caps[mi]
        add_pin(pages_out, cap["page"], cap["x"], cap["y"],
                cap["page_w"], cap["page_h"], "video", track["id"],
                str(track.get("label") or track.get("id")))
    return len(pairs), free_caps


def process_level_videos_only(level_id: str, args, only_unit=None) -> dict:
    """Fast top-up pass: fill missing video pins without recomputing audio.

    Only the lesson pages of units whose placed video count is below the
    manifest count are scanned; no Grammar/Vocabulary Bank page is touched and
    the ``_completed_units`` checkpoint is deliberately ignored.
    """
    manifest = load_manifest(level_id)
    root = source_root()
    solved = default_offsets()
    offset = level_offset(level_id, manifest, solved)
    from_manifest = uses_manifest_pages(level_id, manifest)
    book_info = (manifest.get("books") or {}).get("sb")
    if not book_info or not book_info.get("rel_path"):
        raise SystemExit(f"{level_id}: no Student's Book in the manifest")
    pdf_path = root / book_info["rel_path"]

    ranges = unit_page_ranges(manifest, offset, from_manifest)
    video_by_unit = {}
    for v in manifest.get("video", []):
        if v.get("unit_id"):
            video_by_unit.setdefault(v["unit_id"], []).append(v)

    out = load_json(OUT_PATH, {})
    engine = make_engine()
    cache = PageOCRCache(OCR_CACHE_PATH)
    book = PdfBook(pdf_path)
    t_level = time.time()
    summary = []
    print(f"[{level_id}] videos-only offset={offset:+d} units={len(manifest['units'])} "
          f"pdf={book_info['rel_path']}", flush=True)
    try:
        for index, unit in enumerate(manifest["units"], 1):
            uid = unit["unit_id"]
            if only_unit is not None and uid != only_unit:
                continue
            unit_videos = video_by_unit.get(uid, [])
            if not unit_videos:
                continue
            placed_ids = pin_idents(out, level_id)
            missing = [v for v in unit_videos if ("video", v["id"]) not in placed_ids]
            if not missing:
                continue
            pages = ranges.get(uid, [])
            if not pages:
                continue
            scan_pages = pages[:MAX_VIDEO_SCAN_PAGES]

            capsules = detect_unit_capsules(engine, cache, book, level_id, scan_pages)
            video_ids = {v["id"] for v in unit_videos}
            existing = existing_unit_video_pins(out, level_id, video_ids)
            added, free_caps = assign_missing_videos(
                out, level_id, missing, capsules, existing,
                generic=is_generic_video_unit(unit_videos))
            if added:
                atomic_write_json(OUT_PATH, normalize_out(out))
                cache.save()

            still = len(missing) - added
            print(f"[{level_id}] {uid} ({index}/{len(manifest['units'])}) | "
                  f"pages {pages[0]}..{pages[-1]} | missing {len(missing)} -> +{added} video | "
                  f"capsules {len(capsules)} (free {len(free_caps)}) | "
                  f"still missing {still} | level pins {total_level_pins(out, level_id)}",
                  flush=True)
            summary.append({"unit": uid, "missing": len(missing), "added": added,
                            "capsules": len(capsules), "pages": pages,
                            "still": still})
    finally:
        cache.save()
        book.close()

    print(f"[{level_id}] videos-only finished in {time.time() - t_level:.1f} s", flush=True)
    return {"level_id": level_id, "summary": summary}


# ---------------------------------------------------------------------------
# jumps-only pass (Gate 14E): refresh the cross-reference pins, touch nothing else
# ---------------------------------------------------------------------------
def relabel_jump_pins(out, level_id, offset, page_map_data=None) -> int:
    """Rewrite every stored jump label as the *printed* page (no OCR needed).

    Pins found by an older run carry the PDF page in their label; the printed
    page the student sees is looked up in the exact page map (Gate 14F) or, as
    a fallback, computed as ``pdf - offset``.
    """
    shift = int(offset or 0)
    inverse = {pdf: printed for printed, pdf in (page_map_data or {}).items()}
    changed = 0
    pages = ((out.get(level_id) or {}).get("sb") or {})
    for pins in pages.values():
        for pin in pins:
            if pin.get("media_type") != "jump":
                continue
            m = re.match(r"^p_(\d+)$", str(pin.get("media_id") or ""))
            if not m:
                continue
            target = int(m.group(1))
            printed = inverse.get(target, target - shift)
            if printed < 1:
                continue
            label = "↪ p.%d" % printed
            if pin.get("label") != label:
                pin["label"] = label
                changed += 1
    return changed


def process_level_jumps_only(level_id: str, args, only_unit=None) -> dict:
    """Fast top-up pass: re-detect only the ``jump`` pins of the lesson pages.

    Audio and video pins are never recomputed and never removed.  OCR is served
    from ``build_cache/default_pins_ocr_cache.json`` when the page is already
    there, so a refresh of one level takes seconds.
    """
    manifest = load_manifest(level_id)
    root = source_root()
    offset = level_offset(level_id, manifest, default_offsets())
    from_manifest = uses_manifest_pages(level_id, manifest)
    book_info = (manifest.get("books") or {}).get("sb")
    if not book_info or not book_info.get("rel_path"):
        raise SystemExit(f"{level_id}: no Student's Book in the manifest")
    pdf_path = root / book_info["rel_path"]

    ranges = unit_page_ranges(manifest, offset, from_manifest)
    exact = page_map(level_id)
    out = load_json(OUT_PATH, {})
    relabeled = relabel_jump_pins(out, level_id, offset, exact)

    engine = make_engine()
    cache = PageOCRCache(OCR_CACHE_PATH)
    book = PdfBook(pdf_path)
    t_level = time.time()
    summary = []
    page_count = book.doc.page_count
    print(f"[{level_id}] jumps-only offset={offset:+d} page-map={len(exact)} "
          f"units={len(manifest['units'])} pdf={book_info['rel_path']}", flush=True)
    try:
        for index, unit in enumerate(manifest["units"], 1):
            uid = unit["unit_id"]
            if only_unit is not None and uid != only_unit:
                continue
            pages = ranges.get(uid, [])
            if not pages:
                continue
            jumps_by_page = {}
            for page_num in pages:
                img, boxes = render_and_ocr(engine, cache, book, level_id, page_num)
                H, W = img.shape[:2]
                for jump in find_jump_pins(boxes, offset, page_num, page_count, exact):
                    add_pin(jumps_by_page, page_num, jump["x"], jump["y"], W, H,
                            jump["media_type"], jump["media_id"], jump["label"])

            pages_out = out.setdefault(level_id, {}).setdefault("sb", {})
            for page_num in pages:
                key = str(int(page_num))
                if key in pages_out:
                    # Drop the stale jump layer of these pages only.
                    kept = [p for p in pages_out[key] if p.get("media_type") != "jump"]
                    if kept:
                        pages_out[key] = kept
                    else:
                        pages_out.pop(key)
            merge_pins(pages_out, jumps_by_page)
            atomic_write_json(OUT_PATH, normalize_out(out))
            cache.save()

            found = sum(len(v) for v in jumps_by_page.values())
            labels = sorted({p["label"] for v in jumps_by_page.values() for p in v})
            print(f"[{level_id}] {uid} ({index}/{len(manifest['units'])}) | "
                  f"pages {pages[0]}..{pages[-1]} | jump pins {found} | "
                  f"{', '.join(labels) if labels else '-'}", flush=True)
            summary.append({"unit": uid, "pages": pages, "jumps": found,
                            "labels": labels})

        # Gate 14F/16B: the Bank / Writing pages at the end of the book carry a
        # printed "◀ p.70" style reference back to the lesson.  Scan all
        # non-credits pages from ``bank_floor`` onwards so even Writing Bank or
        # Bank pages reached via un-linked text get their return pins.
        lesson_pages = set()
        for pages in ranges.values():
            lesson_pages.update(pages)
        pages_out = out.setdefault(level_id, {}).setdefault("sb", {})
        bank_floor = (max(lesson_pages) + 1) if lesson_pages else page_count + 1
        targets = set(range(bank_floor, page_count + 1))

        back_total = 0
        for page_num in sorted(targets):
            img, boxes = render_and_ocr(engine, cache, book, level_id, page_num)
            joined_low = " ".join((b.get("text") or "") for b in boxes).lower()
            if any(w in joined_low for w in _SKIP_BACK_PAGE_WORDS):
                continue
            H, W = img.shape[:2]
            back = {}
            for jump in find_jump_pins(boxes, offset, page_num, page_count, exact,
                                       allow_range=True):
                m = re.match(r"^p_(\d+)$", str(jump["media_id"]))
                if not m or int(m.group(1)) not in lesson_pages:
                    continue
                add_pin(back, page_num, jump["x"], jump["y"], W, H,
                        "jump", jump["media_id"], jump["label"])
            key = str(int(page_num))
            kept = [p for p in pages_out.get(key, []) if p.get("media_type") != "jump"]
            if kept:
                pages_out[key] = kept
            else:
                pages_out.pop(key, None)
            merge_pins(pages_out, back)
            atomic_write_json(OUT_PATH, normalize_out(out))
            cache.save()
            n_back = sum(len(v) for v in back.values())
            back_total += n_back
            labels = sorted({p["label"] for v in back.values() for p in v})
            print(f"[{level_id}] bank page {page_num} | back pins {n_back} | "
                  f"{', '.join(labels) if labels else '-'}", flush=True)
        summary.append({"unit": "_bank_back_pins", "pages": sorted(targets),
                        "jumps": back_total, "labels": []})
    finally:
        cache.save()
        book.close()

    print(f"[{level_id}] jumps-only finished in {time.time() - t_level:.1f} s "
          f"({relabeled} stale label(s) fixed)", flush=True)
    return {"level_id": level_id, "summary": summary, "relabeled": relabeled}


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------
def build_stats(level_id: str, ranges, manifest) -> dict:
    out = load_json(OUT_PATH, {})
    pages_out = (out.get(level_id) or {}).get("sb") or {}
    pins = []
    for page, items in pages_out.items():
        for pin in items:
            pins.append({**pin, "page": int(page)})

    lesson_pages = set()
    for pages in ranges.values():
        lesson_pages.update(pages)

    audio_all = [a for a in manifest.get("audio", []) if a.get("book") == "sb"]
    video_all = list(manifest.get("video", []))
    unit_ids = {u["unit_id"] for u in manifest.get("units", [])}
    video_unit = [v for v in video_all if v.get("unit_id") in unit_ids]
    video_other = [v for v in video_all if v.get("unit_id") not in unit_ids]
    audio_placed = {p["media_id"]: p for p in pins if p["media_type"] == "audio"}
    video_placed = {p["media_id"]: p for p in pins if p["media_type"] == "video"}

    def is_lesson(page):
        return page in lesson_pages

    stats = {
        "audio_total": len(audio_all),
        "video_total": len(video_all),
        "video_unit_total": len(video_unit),
        "video_unit_placed": sum(1 for v in video_unit if v["id"] in video_placed),
        "video_other_total": len(video_other),
        "audio_placed": len(audio_placed),
        "audio_lesson": sum(1 for p in audio_placed.values() if is_lesson(p["page"])),
        "audio_bank": sum(1 for p in audio_placed.values() if not is_lesson(p["page"])),
        "video_placed": len(video_placed),
        "audio_missing": [a for a in audio_all if a["id"] not in audio_placed],
        "video_missing": [v for v in video_all if v["id"] not in video_placed],
        "pins": len(pins),
    }
    return stats


def write_report(level_id, ranges, manifest, elapsed, args, ocr_hits=0, ocr_misses=0) -> str:
    stats = build_stats(level_id, ranges, manifest)
    out = load_json(OUT_PATH, {})
    pages_out = (out.get(level_id) or {}).get("sb") or {}
    lesson_pages = set()
    for pages in ranges.values():
        lesson_pages.update(pages)

    placed = {}
    for page, items in pages_out.items():
        for pin in items:
            placed[(pin["media_type"], pin["media_id"])] = int(page)

    W = 92
    L = []
    L.append("=" * W)
    L.append(f"GATE 10C — AUTOMATIC DEFAULT PINS FOR {level_id} (local OCR + OpenCV)")
    L.append("=" * W)
    L.append(f"project      : {PROJECT}")
    L.append(f"python       : {sys.executable}")
    L.append(f"source root  : {source_root()}  (strictly read-only)")
    L.append(f"target       : {OUT_PATH}")
    L.append(f"render       : height={TARGET_HEIGHT:.0f}px (scale = {TARGET_HEIGHT:.0f} / page.rect.height)")
    L.append(f"ocr          : rapidocr-onnxruntime, use_angle_cls=False, rec_batch_num=6,")
    L.append(f"               call kwargs use_det=True/use_cls=False/use_rec=True")
    L.append(f"colour proof : S > {SAT_S_MIN}, V > {SAT_V_MIN}, >= {MIN_SAT_FRACTION*100:.0f}% of the patch")
    offset_value = level_offset(level_id, manifest)
    L.append(f"offset       : sb printed -> pdf = {('+%d' % offset_value) if offset_value is not None else 'none'}"
             f"   ({'manifest sb_page_start' if uses_manifest_pages(level_id, manifest) else 'printed hint + src/default_offsets.json'})")
    L.append(f"book time    : {elapsed:.1f} s")
    L.append(f"ocr pages    : {ocr_misses} recognised fresh, {ocr_hits} served from cache")
    L.append("")
    L.append("1) PER-UNIT COVERAGE (SB audio + video found on lesson pages and on Bank pages)")
    L.append("   unit  pdf pages           audio  lesson  bank  missing   video  found")
    for unit in manifest["units"]:
        uid = unit["unit_id"]
        pages = ranges.get(uid, [])
        audio = [a for a in manifest.get("audio", [])
                 if a.get("book") == "sb" and a.get("unit_id") == uid]
        video = [v for v in manifest.get("video", []) if v.get("unit_id") == uid]
        a_lesson = a_bank = a_miss = 0
        for a in audio:
            page = placed.get(("audio", a["id"]))
            if page is None:
                a_miss += 1
            elif page in pages:
                a_lesson += 1
            else:
                a_bank += 1
        v_found = sum(1 for v in video if ("video", v["id"]) in placed)
        page_txt = (f"{pages[0]}..{pages[-1]}" if pages else "-")
        L.append(f"   {uid:<4}  {page_txt:<11} "
                 f"{len(audio):>9} {a_lesson:>7} {a_bank:>5} {a_miss:>8} "
                 f"{len(video):>7} {v_found:>6}")
    L.append("")
    L.append("2) TOTALS FOR THE WHOLE STUDENT'S BOOK")
    L.append(f"   SB audio tracks placed : {stats['audio_placed']} / {stats['audio_total']}"
             f"   (lesson pages {stats['audio_lesson']}, Bank pages {stats['audio_bank']})")
    L.append(f"   video tracks placed    : {stats['video_unit_placed']} / {stats['video_unit_total']}"
             f"   on the 20 lesson units (1A..10B)")
    L.append(f"   video whole manifest   : {stats['video_placed']} / {stats['video_total']}"
             f"   (the other {stats['video_other_total']} belong to Colloquial English /")
    L.append("                            Revise & Check, which this pass does not scan)")
    L.append(f"   total pins in JSON     : {stats['pins']}")
    if stats["audio_missing"]:
        by_unit = {}
        for a in stats["audio_missing"]:
            by_unit.setdefault(a.get("unit_id") or "?", []).append(a["label"])
        L.append(f"   audio not placed       : {len(stats['audio_missing'])} track(s)")
        for u, labels in sorted(by_unit.items()):
            L.append(f"      {u:<4} {', '.join(labels)}")
    if stats["video_missing"]:
        by_unit = {}
        for v in stats["video_missing"]:
            by_unit.setdefault(v.get("unit_id") or "?", []).append(v["label"])
        L.append(f"   video not placed       : {len(stats['video_missing'])} track(s)")
        for u, labels in sorted(by_unit.items()):
            shown = ", ".join(labels[:4]) + (f" … (+{len(labels)-4})" if len(labels) > 4 else "")
            L.append(f"      {u:<4} {shown}")
    L.append("")
    L.append("3) NOTES")
    L.append("   * video tracks with unit_id 'Colloquial English' and 'Revise & Check' are")
    L.append("     not part of units 1A..10B; they are counted in the 73 total but this pass")
    L.append("     only scans the 20 lesson units.")
    L.append("   * a missing audio track is searched on the Grammar/Vocabulary/Sound Bank")
    L.append("     pages referenced by the OCR text of the unit's lesson pages (cached).")
    L.append("   * coordinates are page-relative (x, y in 0..1, 4 decimals); no textbook")
    L.append("     text is stored in default_pins.json.")
    L.append("=" * W)
    report = "\n".join(L) + "\n"
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(report, encoding="utf-8")
    return report


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build src/default_pins.json from local OCR.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--level", help="level_id to process, e.g. 05_intermediate_plus")
    group.add_argument("--all", action="store_true",
                       help="process every manifest in data/manifests (01..08) in order")
    parser.add_argument("--unit", help="only this unit_id (quick check)")
    parser.add_argument("--force", action="store_true",
                        help="reprocess units already listed in _completed_units")
    parser.add_argument("--videos-only", action="store_true",
                        help="fast top-up: only add missing Video pins, never "
                             "recompute existing Audio pins")
    parser.add_argument("--jumps-only", action="store_true",
                        help="fast top-up: re-detect only the [↪ p.XX] cross-reference "
                             "pins (uses the OCR cache, keeps Audio/Video pins)")
    parser.add_argument("--report-only", action="store_true",
                        help="rewrite audit/gate10c_build.txt from the existing JSON "
                             "(no rendering, no OCR)")
    args = parser.parse_args(argv)

    if args.all:
        levels = sorted(p.stem for p in MANIFESTS.glob("*.json"))
    else:
        levels = [args.level]

    if args.jumps_only:
        for level_id in levels:
            if args.unit:
                manifest = load_manifest(level_id)
                if not any(u["unit_id"] == args.unit for u in manifest["units"]):
                    raise SystemExit(f"{level_id}: unit {args.unit} not found")
            process_level_jumps_only(level_id, args, only_unit=args.unit)
        return 0

    if args.videos_only:
        for level_id in levels:
            if args.unit:
                manifest = load_manifest(level_id)
                if not any(u["unit_id"] == args.unit for u in manifest["units"]):
                    raise SystemExit(f"{level_id}: unit {args.unit} not found")
            process_level_videos_only(level_id, args, only_unit=args.unit)
        return 0

    if args.report_only:
        level_id = levels[-1]
        manifest = load_manifest(level_id)
        progress = load_json(PROGRESS_PATH, {})
        elapsed = progress.get("elapsed:%s" % level_id)
        hits, misses = progress.get("ocr:%s" % level_id, (None, None))
        if elapsed is None or hits is None:
            # The report written by an older run is the only timing record left.
            if REPORT_PATH.is_file():
                text = REPORT_PATH.read_text(encoding="utf-8", errors="replace")
                m = re.search(r"book time\s*:\s*([\d.]+)\s*s", text)
                if m and elapsed is None:
                    elapsed = float(m.group(1))
                m = re.search(r"(\d+)\s+recognised fresh,\s*(\d+)\s+served from cache", text)
                if m and hits is None:
                    misses, hits = int(m.group(1)), int(m.group(2))
        report = write_report(
            level_id,
            unit_page_ranges(manifest, level_offset(level_id, manifest),
                             uses_manifest_pages(level_id, manifest)),
            manifest,
            float(elapsed or 0.0),
            args,
            int(hits or 0),
            int(misses or 0),
        )
        sys.stdout.write("\n" + report)
        return 0

    t_all = time.time()
    last = None
    for level_id in levels:
        if args.unit:
            manifest = load_manifest(level_id)
            if not any(u["unit_id"] == args.unit for u in manifest["units"]):
                raise SystemExit(f"{level_id}: unit {args.unit} not found")
        t_level = time.time()
        last = process_level(level_id, args, only_unit=args.unit)
        print(f"[{level_id}] finished in {time.time() - t_level:.1f} s | "
              f"total level pins: {total_level_pins(load_json(OUT_PATH, {}), level_id)}",
              flush=True)

    # A single level (not --all, not a single unit) also writes its statistics
    # report; --all would only describe the last level, so it prints the progress
    # lines only and leaves the report to a dedicated per-level run.
    if last is not None and not args.unit and not args.all:
        report = write_report(last["level_id"], last["ranges"], last["manifest"],
                              time.time() - t_all, args,
                              last.get("ocr_hits", 0), last.get("ocr_misses", 0))
        sys.stdout.write("\n" + report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())