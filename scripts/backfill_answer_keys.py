"""Backfill missing ``sb_answer_key`` / ``wb_answer_key`` in the manifests.

The 01..04 and 06 levels do not ship a ``*_students_book_answer_keys.pdf``.
Their Student-Book answers live inline in ``Teacher's Guide.pdf`` (``ANSWERS``
blocks of every lesson plan) and Gate 14C's hints removal dropped the only
fallback that used to put them into the manifests.

This script only *fills empty fields*: anything already present in a manifest is
kept untouched.  It never writes to the library folder (SOURCE_ROOT is
read-only); only ``data/manifests/*.json`` is refreshed.

Usage::

    .\\.venv\\Scripts\\python.exe -X utf8 scripts\\backfill_answer_keys.py
    .\\.venv\\Scripts\\python.exe -X utf8 scripts\\backfill_answer_keys.py --level 06_upper_intermediate
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import indexer  # noqa: E402
from src.tg_answer_keys import extract_unit_answers  # noqa: E402
from src.grammar_bank_keys import (  # noqa: E402
    append_grammar_bank,
    extract_grammar_bank_keys,
    find_grammar_key_pdf,
)

MANIFESTS = ROOT / "data" / "manifests"
SETTINGS = ROOT / "data" / "app_settings.json"

WB_KEY_GLOBS = (
    "*workbook*answer*key*.pdf",
    "*all_workbook*.pdf",
    "*_workbook_aks.pdf",
    "*_wb_aks.pdf",
)


def load_source_root():
    data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    return data.get("source_root")


def find_wb_key_pdf(level_dir: Path):
    ak = level_dir / "Teacher's Resources" / "Answer Keys"
    if not ak.is_dir():
        return None
    for pattern in WB_KEY_GLOBS:
        files = sorted(p for p in ak.glob(pattern) if p.is_file())
        if files:
            return files[0]
    return None


def split_wb_keys(pdf_path: Path):
    raw = indexer.split_answer_keys(str(pdf_path))
    from src.textutil import clean_readable_text

    return {k: clean_readable_text(v) for k, v in raw.items() if v}


def unit_page_ranges(units):
    """``[(index, start, end)]`` for the units that have a ``tg_page_start``."""
    order = sorted(
        (i for i, u in enumerate(units) if u.get("tg_page_start")),
        key=lambda i: units[i]["tg_page_start"],
    )
    out = []
    for pos, i in enumerate(order):
        start = units[i]["tg_page_start"]
        end = units[order[pos + 1]]["tg_page_start"] if pos + 1 < len(order) else None
        out.append((i, start, end))
    return out


def backfill_level(path: Path, source_root: str, overwrite: bool = False):
    manifest = json.loads(path.read_text(encoding="utf-8"))
    level_id = manifest["level_id"]
    folder = manifest["folder_name"]
    level_dir = Path(source_root) / folder
    tg_pdf = level_dir / "Teacher's Guide.pdf"
    units = manifest.get("units", [])

    stats = {
        "level_id": level_id,
        "sb_filled": 0,
        "sb_empty": 0,
        "wb_filled": 0,
        "wb_empty": 0,
        "wb_key_pdf": None,
        "changed": False,
    }

    wb_key_pdf = find_wb_key_pdf(level_dir)
    wb_map = split_wb_keys(wb_key_pdf) if wb_key_pdf else {}
    stats["wb_key_pdf"] = str(wb_key_pdf) if wb_key_pdf else None

    for index, start, end in unit_page_ranges(units):
        unit = units[index]
        if overwrite or not (unit.get("sb_answer_key") or "").strip():
            text = extract_unit_answers(str(tg_pdf), start, end)
            if text and text != unit.get("sb_answer_key"):
                unit["sb_answer_key"] = text
                stats["sb_filled"] += 1
                stats["changed"] = True

    for unit in units:
        uid = unit.get("unit_id")
        if not (unit.get("wb_answer_key") or "").strip():
            text = wb_map.get(uid)
            if text:
                unit["wb_answer_key"] = text
                stats["wb_filled"] += 1
                stats["changed"] = True

    # Gate 14G: always (re)attach the Grammar Bank block, even on levels that
    # already have a full Student's Book key.  ``append_grammar_bank`` is
    # idempotent, so re-running this script never duplicates the section.
    grammar_pdf = find_grammar_key_pdf(level_dir)
    grammar_map = extract_grammar_bank_keys(grammar_pdf) if grammar_pdf else {}
    grammar_units = 0
    for unit in units:
        uid = unit.get("unit_id")
        gtext = grammar_map.get(uid)
        if not gtext:
            continue
        merged = append_grammar_bank(unit.get("sb_answer_key"), uid, gtext)
        if merged != (unit.get("sb_answer_key") or ""):
            unit["sb_answer_key"] = merged
            grammar_units += 1
            stats["changed"] = True
    stats["grammar_units"] = grammar_units
    stats["grammar_key_pdf"] = str(grammar_pdf) if grammar_pdf else None

    stats["sb_empty"] = sum(
        1 for u in units if not (u.get("sb_answer_key") or "").strip()
    )
    stats["wb_empty"] = sum(
        1 for u in units if not (u.get("wb_answer_key") or "").strip()
    )

    if stats["changed"]:
        path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return stats


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--level", action="append", default=None,
                        help="limit to one level id (repeatable)")
    parser.add_argument("--overwrite", action="store_true",
                        help="re-extract sb_answer_key even when it already has text")
    args = parser.parse_args(argv)

    source_root = load_source_root()
    if not source_root or not os.path.isdir(source_root):
        print("ERROR: source_root is not configured in %s" % SETTINGS)
        return 2
    print("source_root : %s" % source_root)

    wanted = set(args.level or [])
    results = []
    for path in sorted(MANIFESTS.glob("*.json")):
        if wanted and path.stem not in wanted:
            continue
        stats = backfill_level(path, source_root, overwrite=args.overwrite)
        results.append(stats)
        print(
            "%-26s sb filled=%2d empty=%2d | wb filled=%2d empty=%2d | "
            "grammar=%2d | wb pdf=%s"
            % (
                stats["level_id"],
                stats["sb_filled"],
                stats["sb_empty"],
                stats["wb_filled"],
                stats["wb_empty"],
                stats.get("grammar_units", 0),
                Path(stats["wb_key_pdf"]).name if stats["wb_key_pdf"] else "-",
            )
        )

    total_empty = sum(r["sb_empty"] for r in results)
    print("\ntotal units still missing sb_answer_key: %d" % total_empty)
    return 0 if total_empty == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
