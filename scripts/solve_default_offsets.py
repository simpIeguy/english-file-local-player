#!/usr/bin/env python
"""Gate 10C — solve the printed-page -> PDF-page offset of the levels without a TOC.

Five Student's Books (03, 05, 06, 07, 08) carry only a printed-page hint per unit,
so the backend cannot place a unit until the book is calibrated by hand.  This
script finds the offset once, with the same local OCR pipeline that the pin
builder uses, and writes:

    ./src/default_offsets.json                     {"<level>": {"sb": <offset>}}
    ./build_cache/default_offsets_evidence.json    the OCR proof per level

How it works:

1. **locate 1A** — PDF pages 8..16 are recognised and scored on a large ``1A``
   heading, the unit title from the manifest and the audio labels ``1.1..1.3``;
   the peak score is the unit opener.  ``offset = pdf_page - sb_printed_page_hint``.
2. **cross-check** — the first three units (``1A``, ``1B``, ``2A``/``1C``) must
   each show their own heading on ``sb_printed_page_hint + offset``.

Pages already recognised by :mod:`build_default_pins` come straight from
``./build_cache/default_pins_ocr_cache.json``, so re-running is cheap.  Run with::

    .\\.venv\\Scripts\\python.exe -X utf8 scripts\\solve_default_offsets.py

``SOURCE_ROOT`` stays strictly read-only; only ``./src/default_offsets.json``,
``./build_cache/`` are written.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import time
from pathlib import Path

try:  # UTF-8 console on Windows
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

_spec = importlib.util.spec_from_file_location(
    "bdp", PROJECT / "scripts" / "build_default_pins.py")
bdp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bdp)

# Levels whose Student's Book has an exact TOC (sb_page_start) need no solving.
NO_TOC_LEVELS = ["03_pre_intermediate", "05_intermediate_plus",
                 "06_upper_intermediate", "07_advanced", "08_advanced_plus"]
SCAN_FROM, SCAN_TO = 8, 16      # PDF pages that may hold the 1A opener
PRINTED_1A = 8                  # printed page of the first unit in every book
OFFSETS_PATH = PROJECT / "src" / "default_offsets.json"
EVIDENCE_PATH = PROJECT / "build_cache" / "default_offsets_evidence.json"

HEAD_RE = re.compile(r"^1\s*A\b")
TRACK_RE = re.compile(r"^1\.[123]\b")


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


def score_page(boxes, title: str, page_h: int) -> dict:
    """Evidence of one page being the 1A opener."""
    heads, has_title, tracks, biggest = [], False, [], []
    for b in boxes:
        text = norm(b["text"])
        height = b["box"][3] - b["box"][1]
        biggest.append((round(height, 1), text))
        if HEAD_RE.match(text) and height >= 0.02 * page_h:
            heads.append((round(height, 1), text))
        if title and title.lower() in text.lower() and height >= 0.015 * page_h:
            has_title = True
        if TRACK_RE.match(text):
            tracks.append(text)
    biggest.sort(reverse=True)
    return {
        "score": 3 * bool(heads) + 3 * has_title + len(set(tracks)),
        "heads": heads,
        "title": has_title,
        "tracks": sorted(set(tracks)),
        "biggest": biggest[:4],
    }


def heading_on_page(boxes, unit_id: str, page_h: int):
    pattern = re.compile(r"^%s\b" % re.escape(unit_id), re.I)
    best = None
    for b in boxes:
        text = norm(b["text"])
        height = b["box"][3] - b["box"][1]
        if pattern.match(text) and height >= 0.02 * page_h:
            if best is None or height > best[1]:
                best = (text, height)
    return best


def solve(engine, cache, root, level_id: str, manifest: dict, book):
    unit = bdp.first_unit(manifest)
    title = (unit or {}).get("title") or ""
    print(f"\n=== {level_id} | 1A title={title!r}", flush=True)
    best = None
    for page in range(SCAN_FROM, SCAN_TO + 1):
        if page > book.doc.page_count:
            break
        img, boxes = bdp.render_and_ocr(engine, cache, book, level_id, page)
        info = score_page(boxes, title, img.shape[0])
        print(f"  pdf {page:>2}  score={info['score']:>2}  head={info['heads']}  "
              f"title={info['title']}  tracks={info['tracks']}", flush=True)
        print(f"          biggest: {info['biggest']}", flush=True)
        if info["score"] >= 3 and (best is None or info["score"] > best[1]):
            best = (page, info["score"])
        if best and best[1] >= 6 and info["score"] < best[1]:
            break   # the opener is the peak; later pages score lower
    if best is None:
        print(f"  !! no 1A evidence for {level_id}", flush=True)
        return None
    page = best[0]
    offset = page - PRINTED_1A
    print(f"  -> 1A on pdf page {page}, printed {PRINTED_1A}, offset = {offset:+d}",
          flush=True)
    return offset


def cross_check(engine, cache, root, level_id: str, manifest: dict, offset: int):
    """The first three units must each show their heading on hint + offset."""
    book = bdp.PdfBook(root / ((manifest["books"]["sb"])["rel_path"]))
    units = []
    for unit in manifest["units"][:3]:
        hint = unit.get("sb_printed_page_hint")
        if hint is None:
            continue
        pdf_page = int(hint) + offset
        if pdf_page > book.doc.page_count:
            continue
        img, boxes = bdp.render_and_ocr(engine, cache, book, level_id, pdf_page)
        hit = heading_on_page(boxes, unit["unit_id"], img.shape[0])
        units.append({
            "unit_id": unit["unit_id"],
            "printed": int(hint),
            "pdf_page": pdf_page,
            "heading": hit[0] if hit else None,
            "font_px": round(hit[1], 1) if hit else None,
            "ok": hit is not None,
        })
        print(f"  cross-check {unit['unit_id']:<3} printed {hint:>3} -> pdf {pdf_page:>3} "
              f"heading={units[-1]['heading']!r} ok={units[-1]['ok']}", flush=True)
    book.close()
    return units


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--levels", nargs="*", default=NO_TOC_LEVELS,
                        help="levels to solve (default: the five without a TOC)")
    parser.add_argument("--force", action="store_true",
                        help="solve even when src/default_offsets.json already holds a value")
    args = parser.parse_args(argv)

    root = bdp.source_root()
    existing = bdp.default_offsets()
    cache = bdp.PageOCRCache(bdp.OCR_CACHE_PATH)
    engine = bdp.make_engine()
    solved = dict(existing)
    evidence = {}
    if EVIDENCE_PATH.is_file():
        try:
            evidence = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            evidence = {}

    t0 = time.time()
    for level_id in args.levels:
        if level_id in existing and not args.force:
            print(f"\n=== {level_id} | already solved: {existing[level_id]:+d} "
                  f"(use --force to redo)", flush=True)
            continue
        manifest = bdp.load_manifest(level_id)
        book = bdp.PdfBook(root / ((manifest["books"]["sb"])["rel_path"]))
        offset = solve(engine, cache, root, level_id, manifest, book)
        book.close()
        cache.save()
        if offset is None:
            continue
        solved[level_id] = offset
        units = cross_check(engine, cache, root, level_id, manifest, offset)
        cache.save()
        evidence[level_id] = {
            "offset": offset,
            "title": (bdp.first_unit(manifest) or {}).get("title"),
            "units": units,
        }
        OFFSETS_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {lv: {"sb": int(solved[lv])} for lv in sorted(solved)
                   if not str(lv).startswith("_")}
        OFFSETS_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"  saved {OFFSETS_PATH.name}: {payload}", flush=True)

    cache.save()
    EVIDENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE_PATH.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    print(f"\nwrote {OFFSETS_PATH} and {EVIDENCE_PATH} in {time.time() - t0:.1f} s")
    print(json.dumps({lv: solved[lv] for lv in sorted(solved)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())