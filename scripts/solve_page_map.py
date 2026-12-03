"""Solve the exact ``printed page -> PDF page`` map of every Student's Book.

A single offset (``pdf - printed``) is enough for the lesson pages, but the
back of the book (Communication, Writing, Grammar Bank, Vocabulary Bank, Sound
Bank) is not always numbered with the same shift.  This script OCRs the page
number printed in a corner of every page, keeps the numbers that fit a
consistent sequence for the book, and writes the result to
``src/default_page_map.json``::

    {"06_upper_intermediate": {"offset": 2, "printed_to_pdf": {"111": 113, ...}}}

``scripts/build_default_pins.py`` then resolves every "p.XXX" reference through
this map, so ``↪ p.166`` opens the PDF page that really carries printed 166.

SOURCE_ROOT stays strictly read-only; only ``src/default_page_map.json`` and
``build_cache/`` are written.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import warnings
from collections import Counter
from pathlib import Path

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_default_pins as B  # noqa: E402

MAP_PATH = ROOT / "src" / "default_page_map.json"
NUM_RE = re.compile(r"^(\d{1,3})$")
# "◀ p.68" / "p.68" corner references are irrelevant here.
BOTTOM_Y = 0.88
TOP_Y = 0.12
CORNER_X = 0.30


def corner_numbers(boxes, width, height):
    """``[(printed, where)]`` for the bare numbers printed in the four corners."""
    out = []
    for box in boxes:
        m = NUM_RE.match(box["text"].strip())
        if not m:
            continue
        x0, y0, x1, y1 = box["box"]
        cx = 0.5 * (x0 + x1)
        cy = 0.5 * (y0 + y1)
        if not (cx < CORNER_X * width or cx > (1 - CORNER_X) * width):
            continue
        if cy > BOTTOM_Y * height:
            out.append((int(m.group(1)), "bottom"))
        elif cy < TOP_Y * height:
            out.append((int(m.group(1)), "top"))
    return out


def solve_level(level_id, engine, cache):
    manifest = B.load_manifest(level_id)
    book_info = (manifest.get("books") or {}).get("sb") or {}
    path = B.source_root() / book_info["rel_path"]
    declared = B.level_offset(level_id, manifest, B.default_offsets())
    book = B.PdfBook(path)
    page_count = book.doc.page_count
    observations = {}   # pdf page -> [printed candidates]
    try:
        for page in range(1, page_count + 1):
            img, boxes = B.render_and_ocr(engine, cache, book, level_id, page)
            height, width = img.shape[:2]
            candidates = [n for n, _ in corner_numbers(boxes, width, height)
                          if 1 <= n <= page_count]
            if candidates:
                observations[page] = candidates
    finally:
        book.close()

    # The dominant shift (pdf - printed) is the book's real offset.
    votes = Counter()
    for page, candidates in observations.items():
        for number in candidates:
            votes[page - number] += 1
    if votes:
        offset, _ = votes.most_common(1)[0]
    else:
        offset = int(declared or 0)

    printed_to_pdf = {}
    for page, candidates in observations.items():
        best = None
        for number in candidates:
            shift = page - number
            if abs(shift - offset) > 2:
                continue
            if best is None or abs(shift - offset) < abs((page - best) - offset):
                best = number
        if best is not None:
            printed_to_pdf[best] = page

    # Keep the map strictly monotonic: a page can only carry one printed number.
    seen_pdf = {}
    for printed in sorted(printed_to_pdf):
        pdf = printed_to_pdf[printed]
        if pdf in seen_pdf:
            del printed_to_pdf[printed]
        else:
            seen_pdf[pdf] = printed

    # OCR misses a page now and then (blank page, full-page illustration, the
    # number printed inside a picture).  The shift is uniform across the whole
    # book, so a hole inside the detected range is filled with the same shift
    # instead of letting the caller fall back to a possibly wrong offset.
    confirmed = len(printed_to_pdf)
    if printed_to_pdf:
        lo = min(printed_to_pdf)
        hi = max(printed_to_pdf)
        for printed in range(lo, hi + 1):
            if printed in printed_to_pdf:
                continue
            pdf = printed + offset
            if not (1 <= pdf <= page_count) or pdf in seen_pdf:
                continue
            printed_to_pdf[printed] = pdf
            seen_pdf[pdf] = printed

    cache.save()
    return {
        "level_id": level_id,
        "pages": page_count,
        "declared_offset": declared,
        "offset": offset,
        "detected": confirmed,
        "mapped": len(printed_to_pdf),
        "printed_to_pdf": {str(k): v for k, v in sorted(printed_to_pdf.items())},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--level", action="append", default=None)
    args = parser.parse_args(argv)

    engine = B.make_engine()
    cache = B.PageOCRCache(B.OCR_CACHE_PATH)
    data = {}
    if MAP_PATH.is_file():
        try:
            data = json.loads(MAP_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}

    levels = args.level or sorted(p.stem for p in B.MANIFESTS.glob("*.json"))
    for level_id in levels:
        result = solve_level(level_id, engine, cache)
        data[level_id] = {
            "offset": result["offset"],
            "printed_to_pdf": result["printed_to_pdf"],
        }
        print(
            "%-26s pages=%3d declared=%s solved=%+d detected=%3d mapped=%3d"
            % (level_id, result["pages"], result["declared_offset"],
               result["offset"], result["detected"], result["mapped"])
        )
    MAP_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    print("\nwrote %s" % MAP_PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())