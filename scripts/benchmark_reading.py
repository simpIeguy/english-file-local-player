"""Benchmark page rendering alone vs concurrent search_text with python -m scripts.benchmark_reading."""
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path
import statistics
import tempfile
import threading
from time import perf_counter

import pymupdf

from src import pdf_renderer

PAGES = 84
SCALE = 1.5


def _p95(values: list[float]) -> float:
    return sorted(values)[ceil(len(values) * 0.95) - 1]


def _render_pass(path: Path) -> tuple[list[float], list[float]]:
    walls, waits = [], []
    for n in range(1, PAGES + 1):
        timings: dict[str, float] = {}
        started = perf_counter()
        pdf_renderer.render_page_jpeg(path, n, SCALE, timings=timings)
        walls.append((perf_counter() - started) * 1000)
        waits.append(timings.get("pdf_wait", 0.0))
    return walls, waits


def _search_worker(path: Path, barrier: threading.Barrier) -> int:
    barrier.wait()
    verified = 0
    for n in range(1, PAGES + 1):
        text = pdf_renderer.search_text(path, n)
        if not text or f"token-{n:03d}" not in text:
            raise RuntimeError(f"Unexpected search_text output on page {n}: {text!r}")
        verified += 1
    return verified


def main() -> None:
    cache = Path(__file__).resolve().parents[1] / "build_cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as folder:
        path = Path(folder) / "reading_sample.pdf"
        with pymupdf.open() as doc:
            for n in range(1, PAGES + 1):
                page = doc.new_page(width=240, height=320)
                page.insert_text((20, 30), f"Synthetic page {n} token-{n:03d}\n" * 6)
            doc.save(path)

        try:
            pdf_renderer.clear_cache()
            alone_wall, alone_wait = _render_pass(path)
            stats_after_alone = pdf_renderer.cache_info()

            hit_t: dict[str, float] = {}
            pdf_renderer.render_page_jpeg(path, PAGES, SCALE, timings=hit_t)
            if "jpeg_hit" not in hit_t:
                raise RuntimeError("Expected JPEG cache hit on most recent page")

            evict_t: dict[str, float] = {}
            pdf_renderer.render_page_jpeg(path, 1, SCALE, timings=evict_t)
            if "jpeg_hit" in evict_t or stats_after_alone["size"] != stats_after_alone["max"]:
                raise RuntimeError(f"Expected LRU eviction after {PAGES} pages: {stats_after_alone}")

            pdf_renderer.clear_cache()
            barrier = threading.Barrier(2)
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(_search_worker, path, barrier)
                barrier.wait()
                conc_wall, conc_wait = _render_pass(path)
                verified_text = future.result()
            stats_after_conc = pdf_renderer.cache_info()
        finally:
            pdf_renderer.clear_cache()

        evicted = PAGES - stats_after_alone["max"]
        print(f"{PAGES} pages, scale {SCALE}, {path.stat().st_size} bytes")
        print(f"counts: rendered={PAGES}, text_verified={verified_text}, hit_ok=1, evicted={evicted}")
        print(f"cache_stats alone={stats_after_alone} concurrent={stats_after_conc}")
        print("mode             metric       median ms       p95 ms")
        for label, values in (
            ("alone", alone_wall),
            ("alone_wait", alone_wait),
            ("concurrent", conc_wall),
            ("concurrent_wait", conc_wait),
        ):
            print(f"{label:16} {'wall' if 'wait' not in label else 'pdf_wait':12} "
                  f"{statistics.median(values):10.4f} {_p95(values):12.4f}")


if __name__ == "__main__":
    main()
