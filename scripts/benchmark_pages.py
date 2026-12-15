"""Reproduce local page timings with python -m scripts.benchmark_pages."""
import statistics
import tempfile
from math import ceil
from pathlib import Path
from time import perf_counter

import pymupdf

from src import pdf_renderer


def main():
    cache = Path(__file__).resolve().parents[1] / "build_cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as folder:
        path = Path(folder) / "sample.pdf"
        with pymupdf.open() as doc:
            for number in range(32):
                page = doc.new_page(width=595, height=842)
                line = f"Synthetic page {number} " + "Text " * 12
                page.insert_text((32, 40), (line + "\n") * 45)
            doc.save(path)

        samples = {}
        try:
            for number in range(1, 33):
                # This separate read warms the OS cache. It is not disk latency.
                started = perf_counter()
                path.read_bytes()
                first = {"file_read": (perf_counter() - started) * 1000}
                repeat = {}
                pdf_renderer.render_page_jpeg(path, number, 2, timings=first)
                pdf_renderer.render_page_jpeg(path, number, 2, timings=repeat)
                if "jpeg_encode" not in first or "jpeg_hit" not in repeat:
                    raise RuntimeError("Expected one new render followed by a JPEG cache hit")
                for name, duration in (first | repeat).items():
                    samples.setdefault(name, []).append(duration)
        finally:
            pdf_renderer.clear_cache()

        print(f"32 pages, scale 2, {path.stat().st_size} bytes, warm filesystem cache")
        print("stage             median ms       p95 ms")
        for name, values in samples.items():
            p95 = sorted(values)[ceil(len(values) * 0.95) - 1]
            print(f"{name:16} {statistics.median(values):10.4f} {p95:12.4f}")


if __name__ == "__main__":
    main()
