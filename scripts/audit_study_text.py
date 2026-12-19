"""Read-only coverage audit. Report metadata and page numbers, never extracted text."""
import argparse
import csv
from pathlib import Path
import sys
import pymupdf as pdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import indexer, indexer_lower


def inspect_pdf(path):
    with pdf.open(path) as doc:
        if doc.needs_pass or not (doc.permissions & pdf.PDF_PERM_COPY):
            return "restricted", len(doc), "", "", ""
        empty, sparse, encoding = [], [], []
        for i, page in enumerate(doc, 1):
            text = page.get_text("text")
            count = sum(c.isalnum() for c in text)
            bad = sum(c == "\ufffd" or (ord(c) < 32 and c not in "\n\r\t") for c in text)
            if bad > max(5, len(text) * .05):
                encoding.append(i)
            if not count:
                empty.append(i)
            elif count < 30:
                sparse.append(i)
        return ("check" if empty or sparse or encoding else "text", len(doc),
                *(" ".join(map(str, pages)) for pages in (empty, sparse, encoding)))


def audit(root, report):
    if report.is_relative_to(root):
        raise ValueError("Keep the report outside the library")
    report.mkdir()
    with (report / "media.csv").open("x", encoding="utf-8-sig", newline="") as out:
        rows = csv.writer(out)
        rows.writerow(["level", "kind", "id", "characters", "vtt", "status", "file"])
        for module, metas in ((indexer_lower, indexer_lower.LOWER_LEVELS), (indexer, indexer.LEVELS)):
            for meta in metas:
                folder = root / meta["folder_name"]
                if not folder.is_dir():
                    continue
                m, _ = module.build_level(meta, root)
                seen = set()
                for kind in ("audio", "video"):
                    for item in m[kind]:
                        length = len((item.get("transcript") or "").strip())
                        for key in ("rel_path", "sub_rel_path"):
                            if item.get(key):
                                seen.add(item[key])
                                rows.writerow([folder.name, kind, item["id"], length,
                                               int(bool(item.get("sub_vtt_rel_path"))),
                                               "text" if length else "missing", item[key]])
                for f in sorted(folder.rglob("*")):
                    if f.suffix.lower() in {".mp3", ".mp4", ".wav", ".m4a", ".webm", ".mov"}:
                        name = f.relative_to(root).as_posix()
                        if name not in seen:
                            rows.writerow([folder.name, f.suffix, "", "", "", "unindexed", name])
                out.flush()
                print(folder.name, len(seen), flush=True)
    with (report / "pdf.csv").open("x", encoding="utf-8-sig", newline="") as out:
        rows = csv.writer(out)
        rows.writerow(["file", "status", "pages", "empty_pages", "sparse_pages", "encoding_pages"])
        for f in sorted(root.rglob("*")):
            if f.suffix.lower() == ".pdf":
                f.resolve(strict=True).relative_to(root)
                try:
                    result = inspect_pdf(f)
                except (RuntimeError, ValueError, OSError) as exc:
                    result = (type(exc).__name__, "", "", "", "")
                rows.writerow([f.relative_to(root).as_posix(), *result])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    audit(args.source.resolve(strict=True), args.report.resolve())
