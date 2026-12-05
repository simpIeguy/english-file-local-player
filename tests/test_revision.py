"""Regression tests using generated data inside the project workspace."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pymupdf

from src import json_files, pdf_renderer


class RevisionTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.addCleanup(pdf_renderer.clear_cache)
        self.folder = Path(tmp.name)

    def test_failed_write_preserves_previous_index(self):
        path = self.folder / "level.json"
        json_files.write_json(path, {"unit": "1A"})
        with self.assertRaises(TypeError):
            json_files.write_json(path, {"unit": object()})
        self.assertEqual(json_files.read_index(path), {"unit": "1A"})
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_replaced_index_invalidates_cache(self):
        path = self.folder / "level.json"
        for label in ("1A", "1B"):
            json_files.write_json(path, {"unit": label})
            self.assertEqual(json_files.read_index(path)["unit"], label)

    def test_concurrent_requests_render_page_once(self):
        path = self.folder / "lesson.pdf"
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 50), "Exercise")
            doc.save(path)
        with patch.object(pdf_renderer, "_scrub_watermark",
                          wraps=pdf_renderer._scrub_watermark) as scrub:
            with ThreadPoolExecutor(max_workers=4) as pool:
                images = list(pool.map(lambda _: pdf_renderer.render_page_jpeg(path, 1), range(8)))
            self.assertEqual(scrub.call_count, 1)
            self.assertTrue(all(data == images[0] for data in images))
