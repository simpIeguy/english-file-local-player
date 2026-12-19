"""Contract + cache tests for the planned ``pdf_renderer.search_text``.

These tests pin the public contract that ``src.pdf_renderer.search_text`` must
satisfy and the caching guarantees that make it cheap to call per page during
library search:

* returns the page's text as a single string with flattened whitespace
  (no newlines, tabs, runs of spaces or leading/trailing blanks);
* returns ``""`` for a page that carries no extractable text;
* returns ``None`` for a copy-restricted page, and never even asks PyMuPDF for
  the text (restricted pages must not be extracted);
* extracts a given ``(book, page)`` only once while it stays cached, even when
  requested repeatedly;
* keys the cache on the book path, so two books / two pages never collide;
* drops cached text when ``clear_cache()`` runs, so re-pointing at a replaced
  file at the same path yields the new content.

Everything runs on synthetic PDFs inside a ``TemporaryDirectory`` under
``build_cache``; the real library (``EF_SOURCE_ROOT``) is never read or
modified. Each test clears the renderer cache on entry and on cleanup so no
state leaks between tests.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

from src import pdf_renderer


class SearchTextCacheTests(unittest.TestCase):
    def test_tight_gutters_and_short_table_cells(self):
        def line(x, y, width, text):
            return {"box": [x, y, x + width, y + .014], "angle": 0, "text": text}

        rows = [[line(x, .12 + i * .025, .28, f"Long example sentence {i} {x}")
                 for x in (.06, .36, .66)] for i in range(24)]
        header = line(.05, .02, .90, "Wide heading")
        ordered = pdf_renderer._sort_lines_reading_order([header] + sum(rows, []))
        self.assertEqual(ordered, [header] + [cell for col in zip(*rows) for cell in col])
        cells = [line(x, .12 + i * .025, .28, str(i))
                 for i in range(24) for x in (.06, .36, .66)]
        self.assertEqual(pdf_renderer._sort_lines_reading_order(cells), cells)

    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        # Drop anything a previous test left behind, and make sure this test's
        # own entries never outlive it. clear_cache() is the single invalidation
        # point the whole process relies on.
        pdf_renderer.clear_cache()
        self.addCleanup(pdf_renderer.clear_cache)
        self.folder = Path(tmp.name)

    def _make_book(self, name: str, pages, *, restricted: bool = False) -> Path:
        """Write a synthetic book; ``pages`` maps 1-based page number -> text."""
        path = self.folder / name
        with pymupdf.open() as doc:
            for page_num in sorted(pages):
                page = doc.new_page(width=400, height=600)
                for line_no, line in enumerate(pages[page_num]):
                    page.insert_text((50, 100 + line_no * 40), line, fontname="helv", fontsize=12)
            if restricted:
                doc.save(
                    path,
                    encryption=pymupdf.PDF_ENCRYPT_AES_128,
                    owner_pw="owner",
                    permissions=int(pymupdf.PDF_PERM_PRINT),
                )
            else:
                doc.save(path)
        return path

    def test_flattens_whitespace_for_allowed_page(self):
        """Multi-line and multi-space text collapses to a single spaced string."""
        book = self._make_book(
            "flatten.pdf",
            {1: ["Alpha   Beta", "Gamma Delta"]},
        )
        text = pdf_renderer.search_text(book, 1)
        self.assertIsInstance(text, str)
        # Whitespace is flattened: lines joined, runs collapsed, no padding.
        self.assertNotIn("\n", text)
        self.assertNotIn("\r", text)
        self.assertNotIn("\t", text)
        self.assertNotIn("  ", text)
        self.assertEqual(text, text.strip())
        self.assertEqual(text, "Alpha Beta Gamma Delta")

    def test_blank_page_returns_empty_string(self):
        """A page without extractable text yields exactly ``""`` (never None)."""
        book = self._make_book("blank.pdf", {1: []})
        self.assertEqual(pdf_renderer.search_text(book, 1), "")

    def test_restricted_page_returns_none_without_extraction(self):
        """Copy-restricted page: ``None`` returned and PyMuPDF text never called."""
        book = self._make_book("locked.pdf", {1: ["Secret"]}, restricted=True)
        # Sanity: the fixture really is copy-restricted for page_text.
        self.assertEqual(
            pdf_renderer.page_text(book, 1), {"status": "restricted", "lines": []}
        )
        with patch.object(pymupdf.Page, "get_text", autospec=True) as extract:
            self.assertIsNone(pdf_renderer.search_text(book, 1))
            extract.assert_not_called()

    def test_repeated_page_extraction_once(self):
        """Requesting the same book page twice extracts it only once."""
        book = self._make_book("repeat.pdf", {1: ["Repeatable sentence"]})
        original = pymupdf.Page.get_text
        with patch.object(
            pymupdf.Page, "get_text", autospec=True, side_effect=original
        ) as extract:
            first = pdf_renderer.search_text(book, 1)
            second = pdf_renderer.search_text(book, 1)
            # A cached hit must not touch the PDF again; exactly one extraction.
            self.assertEqual(extract.call_count, 1)
        self.assertEqual(first, "Repeatable sentence")
        self.assertEqual(second, first)

    def test_cache_is_isolated_between_books_and_pages(self):
        """Cache key includes the book path and page number."""
        book_a = self._make_book("a.pdf", {1: ["Book A page one"], 2: ["Book A page two"]})
        book_b = self._make_book("b.pdf", {1: ["Book B page one"]})

        self.assertEqual(pdf_renderer.search_text(book_a, 1), "Book A page one")
        self.assertEqual(pdf_renderer.search_text(book_b, 1), "Book B page one")
        self.assertEqual(pdf_renderer.search_text(book_a, 2), "Book A page two")
        # Same page number in another book must not have been served stale.
        self.assertNotEqual(
            pdf_renderer.search_text(book_a, 1), pdf_renderer.search_text(book_b, 1)
        )
        # And the first entry is still intact after the other lookups.
        self.assertEqual(pdf_renderer.search_text(book_a, 1), "Book A page one")

    def test_clear_cache_invalidates_replaced_same_path(self):
        """clear_cache() drops cached text so a replaced file is re-read."""
        book = self._make_book("replace.pdf", {1: ["Version One"]})
        self.assertEqual(pdf_renderer.search_text(book, 1), "Version One")

        # Same path, new content. Close cached handles first so the overwrite is
        # possible on Windows, then confirm the stale text is gone.
        pdf_renderer.clear_cache()
        self._make_book("replace.pdf", {1: ["Version Two"]})

        self.assertEqual(pdf_renderer.search_text(book, 1), "Version Two")


if __name__ == "__main__":
    unittest.main()
