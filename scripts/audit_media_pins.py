"""List Student's Book marker candidates from existing OCR and manifests."""
import argparse
import json
import re
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
AUDIO_LABEL = re.compile(
    r"^\s*(?:[a-f]\s+)?(\d{1,2})\s*[.,]\s*([0-9o]{1,2})\s*"
    r"(?=listen|watch|say|look|check|repeat|read|match|complete)",
    re.IGNORECASE,
)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def audit(manifest, pins, cached_pages):
    tracks = {track["label"]: track for track in manifest["audio"] if track["book"] == "sb"}
    pinned_ids = {pin["media_id"] for entries in pins.values() for pin in entries}
    candidates = []
    for page, ocr in sorted(cached_pages.items()):
        page_ids = {pin["media_id"] for pin in pins.get(str(page), [])}
        for x0, y0, x1, y1, text, confidence in ocr["boxes"]:
            match = AUDIO_LABEL.match(text)
            if not match:
                continue
            label = f"{match[1]}.{match[2].lower().replace('o', '0')}"
            track = tracks.get(label)
            if track is None or track["id"] in page_ids:
                continue
            candidates.append({
                "pdf_page": page,
                "media_id": track["id"],
                "label": label,
                "pinned_elsewhere": track["id"] in pinned_ids,
                "ocr_box": [x0 / ocr["w"], y0 / ocr["h"], x1 / ocr["w"], y1 / ocr["h"]],
                "ocr_text": text,
                "confidence": confidence,
            })
    return {
        "cached_pages": len(cached_pages),
        "audio_candidates": candidates,
        "video_without_pins": [
            {"media_id": video["id"], "label": video["label"], "unit": video.get("unit_id")}
            for video in manifest["video"] if video["id"] not in pinned_ids
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--level", help="Limit the report to one level ID.")
    args = parser.parse_args()
    cache = read_json(PROJECT / "build_cache" / "default_pins_ocr_cache.json")
    pins = read_json(PROJECT / "src" / "default_pins.json")
    reports = {}
    for path in sorted((PROJECT / "data" / "manifests").glob("*.json")):
        level = path.stem
        if args.level and args.level != level:
            continue
        cached_pages = {
            int(key.rsplit("|", 1)[1]): value
            for key, value in cache.items() if key.startswith(f"{level}|")
        }
        reports[level] = audit(read_json(path), pins.get(level, {}).get("sb", {}), cached_pages)
    if not reports:
        parser.error("No matching level manifests.")
    print(json.dumps(reports, indent=2))


if __name__ == "__main__":
    main()
