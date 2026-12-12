"""Synthetic tests for the lower-level SB/WB outline reader."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pymupdf

from src import indexer_lower


class LowerOutlineTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def _pdf(self, name, toc, pages=6):
        path = self.folder / name
        with pymupdf.open() as doc:
            for _ in range(pages):
                doc.new_page()
            doc.set_toc(toc)
            doc.save(path)
        return str(path)

    def test_pdf_pages_first_duplicate_and_pe(self):
        path = self._pdf(
            "sb.pdf",
            [
                [1, "Unit 1A - All about you", 2],
                [1, "Unit 1A - Repeated heading", 4],
                [1, "Unit 2B", 3],
                [1, "Practical English - Episode 1: First weeks", 5],
                [1, "Practical English - Episode 1: Repeated", 1],
                [1, "Unit 3 - Not a lesson row", 6],
            ],
        )

        units, pe = indexer_lower._outlines(path)

        self.assertEqual(
            units,
            {
                "1A": {"page": 2, "title": "All about you"},
                "2B": {"page": 3, "title": None},
            },
        )
        self.assertEqual(pe, {"PE1": {"page": 5, "title": "First weeks"}})

    def test_legacy_helpers_keep_unit_and_pe_views(self):
        path = self._pdf(
            "wb.pdf",
            [
                [1, "Unit 4C - Review", 1],
                [1, "Practical English - Episode 2: First weeks in London", 4],
            ],
        )

        self.assertEqual(indexer_lower._outline(path), {"4C": {"page": 1, "title": "Review"}})
        self.assertEqual(
            indexer_lower._outline_pe(path),
            {"PE2": {"page": 4, "title": "First weeks in London"}},
        )

    def test_one_open_and_one_get_toc_per_outline(self):
        path = self.folder / "sb.pdf"
        path.write_bytes(b"")  # only ``os.path.isfile`` is consulted
        doc = MagicMock()
        doc.__enter__.return_value = doc
        lock = indexer_lower.pdf_renderer.DOC_LOCK

        def read_toc():
            self.assertTrue(lock.locked())
            return [[1, "Unit 1A - Hello", 1], [1, "Practical English - Episode 1: Welcome", 2]]

        doc.get_toc.side_effect = read_toc
        with patch.object(indexer_lower.fitz, "open", return_value=doc) as open_mock:
            units, pe = indexer_lower._outlines(str(path))

        open_mock.assert_called_once_with(str(path))
        doc.get_toc.assert_called_once_with()
        doc.__exit__.assert_called_once()
        self.assertFalse(lock.locked())
        self.assertEqual(units, {"1A": {"page": 1, "title": "Hello"}})
        self.assertEqual(pe, {"PE1": {"page": 2, "title": "Welcome"}})

    def test_missing_file_returns_empty_outlines_without_open(self):
        with patch.object(indexer_lower.fitz, "open") as open_mock:
            result = indexer_lower._outlines(str(self.folder / "absent.pdf"))

        self.assertEqual(result, ({}, {}))
        open_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
