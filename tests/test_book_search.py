"""search_book API tests — synthetic isolated subprocess TestClient.

Every test spins up a fresh FastAPI ``TestClient`` in a subprocess against a
synthetic 10-page level kept in ``TemporaryDirectory`` inside ``build_cache``.
The real library (``EF_SOURCE_ROOT``) is never read or modified; all paths,
state, and manifests live under the throwaway folder. Follows the same
isolated-subprocess pattern as ``tests/test_database_backup.py`` and
``tests/test_curtains.py``.

Covered:
* batch pagination: ``start=1`` yields pages 1-8 with ``next=9``,
  ``start=9`` yields pages 9-10 with ``next=None``;
* case-insensitive matching (mixed case and extra whitespace);
* stale epoch returns 409 "Library changed";
* remote client with Teacher Lock gets 403 for TG through the real
  ``_book_page_path`` gate;
* ``page_text`` "restricted" status yields no hits, ``restricted=True``,
  ``next=None``;
* every successful search response carries ``Cache-Control: no-store``.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from src import json_files


class BookSearchTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        (self.folder / "source").mkdir()
        json_files.write_json(
            self.folder / "manifests" / "fixture.json",
            {
                "level_id": "fixture",
                "books": {
                    "sb": {"rel_path": "sb.pdf", "pages": 10},
                    "tg": {"rel_path": "tg.pdf", "pages": 10},
                },
            },
        )

    def _run_test(self, code: str) -> None:
        env = dict(
            os.environ,
            EF_SOURCE_ROOT=str(self.folder / "source"),
            EF_DATA_DIR=str(self.folder),
            EF_STATE_DB=str(self.folder / "state.db"),
            EF_ALLOW_REMOTE_SETUP="0",
            EF_HOST="127.0.0.1",
            TEMP=str(self.folder),
            TMP=str(self.folder),
            TMPDIR=str(self.folder),
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_level_search_cache_lock_and_replacement(self):
        self._run_test(r"""
import os
from pathlib import Path
from unittest.mock import patch
import pymupdf
from fastapi.testclient import TestClient
from src import server, json_files, pdf_renderer

root = Path(os.environ["EF_SOURCE_ROOT"])
def make(book, text, restricted=False):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 60), text)
        opts = dict(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner",
                    permissions=pymupdf.PDF_PERM_PRINT) if restricted else {}
        doc.save(root / (book + ".pdf"), **opts)

make("sb", "original phrase")
make("tg", "teacher phrase")
url = "/api/levels/fixture/search"
with TestClient(server.app) as client:
    def search():
        response = client.post(url, json=dict(query="PHRASE", epoch=1))
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        return response.json()["books"]
    assert client.post(url, json=dict(query="phrase", epoch=0)).status_code == 409
    assert client.post(url, json=dict(query="  ", epoch=1)).status_code == 422
    assert search()["tg"]["hits"][0]["page"] == 1
    json_files._read_version.cache_clear()
    with patch.object(pdf_renderer, "extract_book", side_effect=AssertionError):
        assert "original" in search()["sb"]["hits"][0]["snippet"]
        with patch.object(server, "get_teacher_lock", return_value=True), patch.object(server, "is_local_client", return_value=False):
            assert set(search()) == {"sb"}
    with patch.object(server, "get_teacher_lock", side_effect=[False, False, True]), patch.object(server, "is_local_client", return_value=False):
        assert set(search()) == {"sb"}
    make("sb", "different wording")
    assert search()["sb"]["hits"] == []
    make("sb", "hidden phrase", True)
    assert search()["sb"] == dict(hits=[], restricted=True, text_pages=0)
""")

    def test_batch_next_start_9(self):
        """10-page book: pages 1-8 then cursor 9, pages 9-10 then None."""
        code = r'''
import os
import pymupdf
from pathlib import Path
from fastapi.testclient import TestClient
from src import server

FOLDER = Path(os.environ["EF_DATA_DIR"])
SOURCE = Path(os.environ["EF_SOURCE_ROOT"])

with pymupdf.open() as doc:
    for page_no in range(1, 11):
        page = doc.new_page(width=595, height=842)
        page.insert_text(
            (72, 90), f"Synthetic Student Book page {page_no}", fontname="helv", fontsize=14
        )
    doc.save(SOURCE / "sb.pdf")

SEARCH = "/api/levels/fixture/books/sb/search"

with TestClient(server.app) as client:
    # The word appears on every page: first batch is pages 1-8, cursor 9.
    r = client.post(SEARCH, json={"query": "student", "start": 1, "epoch": 1})
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store", r.headers
    payload = r.json()
    assert [hit["page"] for hit in payload["hits"]] == list(range(1, 9)), payload
    assert payload["text_pages"] == 8
    assert payload["next"] == 9, payload
    assert payload["restricted"] is False

    # Last batch: pages 9-10 only, no further cursor.
    r = client.post(SEARCH, json={"query": "student", "start": 9, "epoch": 1})
    assert r.status_code == 200, r.text
    payload = r.json()
    assert [hit["page"] for hit in payload["hits"]] == [9, 10], payload
    assert payload["text_pages"] == 2
    assert payload["next"] is None, payload
    assert payload["restricted"] is False

    # Absent query: no hits, cursor semantics unchanged.
    r = client.post(SEARCH, json={"query": "zzz-absent-zzz", "start": 1, "epoch": 1})
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["hits"] == [], payload
    assert payload["text_pages"] == 8
    assert payload["next"] == 9, payload

    # Empty or whitespace-only query is rejected.
    assert client.post(SEARCH, json={"query": "", "start": 1, "epoch": 1}).status_code == 422
    assert client.post(SEARCH, json={"query": "   ", "start": 1, "epoch": 1}).status_code == 422
'''
        self._run_test(code)

    def test_case_insensitive_match(self):
        """Query matches regardless of case or internal whitespace."""
        code = r'''
import os
import pymupdf
from pathlib import Path
from fastapi.testclient import TestClient
from src import server

FOLDER = Path(os.environ["EF_DATA_DIR"])
SOURCE = Path(os.environ["EF_SOURCE_ROOT"])

with pymupdf.open() as doc:
    for page_no in range(1, 11):
        page = doc.new_page(width=595, height=842)
        if page_no == 1:
            page.insert_text(
                (72, 90), "Hello World, searchable text on page one.", fontname="helv", fontsize=14
            )
        else:
            page.insert_text((72, 90), f"Other content on page {page_no}.", fontname="helv", fontsize=14)
    doc.save(SOURCE / "sb.pdf")

SEARCH = "/api/levels/fixture/books/sb/search"

with TestClient(server.app) as client:
    # Case folding: mixed case and extra whitespace still match page one.
    for query in (
        "hello world",
        "HELLO WORLD",
        "  hElLo   wOrLd  ",
        "Searchable",
        "searchable text",
    ):
        r = client.post(SEARCH, json={"query": query, "start": 1, "epoch": 1})
        assert r.status_code == 200, (query, r.text)
        assert r.headers["cache-control"] == "no-store", r.headers
        assert [hit["page"] for hit in r.json()["hits"]] == [1], (query, r.text)

    # No match anywhere.
    r = client.post(SEARCH, json={"query": "absolutely absent word", "start": 1, "epoch": 1})
    assert r.status_code == 200, r.text
    assert r.json()["hits"] == [], r.text
'''
        self._run_test(code)

    def test_stale_epoch_409(self):
        """A stale ``epoch`` is rejected with 409 before any page is scanned."""
        code = r'''
import os
import pymupdf
from pathlib import Path
from fastapi.testclient import TestClient
from src import server

SOURCE = Path(os.environ["EF_SOURCE_ROOT"])

with pymupdf.open() as doc:
    for page_no in range(1, 11):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 90), f"page {page_no}", fontname="helv", fontsize=14)
    doc.save(SOURCE / "sb.pdf")

# Simulate the library being re-indexed while a client holds an old epoch.
server._index_state["epoch"] = 2

SEARCH = "/api/levels/fixture/books/sb/search"
with TestClient(server.app) as client:
    # Stale epoch is rejected before any page is scanned.
    r = client.post(SEARCH, json={"query": "page", "start": 1, "epoch": 1})
    assert r.status_code == 409, r.text
    assert "Library changed" in r.text, r.text

    # Current epoch searches normally.
    r = client.post(SEARCH, json={"query": "page", "start": 1, "epoch": 2})
    assert r.status_code == 200, r.text
    assert [hit["page"] for hit in r.json()["hits"]] == list(range(1, 9)), r.text
    assert r.headers["cache-control"] == "no-store", r.headers
'''
        self._run_test(code)

    def test_locked_remote_tg_403_through_real_path(self):
        """Remote client + Teacher Lock: TG search 403 via real _book_page_path, SB works."""
        code = r'''
import os
import pymupdf
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server

FOLDER = Path(os.environ["EF_DATA_DIR"])
SOURCE = Path(os.environ["EF_SOURCE_ROOT"])

with pymupdf.open() as doc:
    for page_no in range(1, 11):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 90), f"Student's Book page {page_no}", fontname="helv", fontsize=14)
    doc.save(SOURCE / "sb.pdf")
with pymupdf.open() as doc:
    for page_no in range(1, 11):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 90), f"Teacher's Guide page {page_no}", fontname="helv", fontsize=14)
    doc.save(SOURCE / "tg.pdf")

SEARCH_TG = "/api/levels/fixture/books/tg/search"
SEARCH_SB = "/api/levels/fixture/books/sb/search"
BODY = {"query": "page", "start": 1, "epoch": 1}

with TestClient(server.app) as client:
    with patch.object(server, "get_teacher_lock", return_value=True), patch.object(
        server, "is_local_client", return_value=False
    ):
        # Remote + Teacher Lock: the real _book_page_path hides TG -> 403.
        r = client.post(SEARCH_TG, json=BODY)
        assert r.status_code == 403, r.text
        assert "Teacher's Guide" in r.text, r.text

        # SB remains searchable under the same remote conditions.
        r = client.post(SEARCH_SB, json=BODY)
        assert r.status_code == 200, r.text
        assert [hit["page"] for hit in r.json()["hits"]] == list(range(1, 9)), r.text
'''
        self._run_test(code)

    def test_restricted_status_no_hits(self):
        """page_text "restricted" status: no hits, restricted=True, next=None."""
        code = r'''
import os
import pymupdf
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server

SOURCE = Path(os.environ["EF_SOURCE_ROOT"])

with pymupdf.open() as doc:
    for page_no in range(1, 11):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 90), f"page {page_no}", fontname="helv", fontsize=14)
    doc.save(SOURCE / "sb.pdf")

def restricted_page_text(abs_path, page_num: int):
    return {"status": "restricted", "lines": []}

SEARCH = "/api/levels/fixture/books/sb/search"
with TestClient(server.app) as client:
    with patch.object(server.pdf_renderer, "page_text", restricted_page_text):
        r = client.post(SEARCH, json={"query": "page", "start": 1, "epoch": 1})
        assert r.status_code == 200, r.text
        payload = r.json()
        assert payload["hits"] == [], payload
        assert payload["restricted"] is True, payload
        assert payload["text_pages"] == 0
        assert payload["next"] is None, payload
        assert r.headers["cache-control"] == "no-store", r.headers
'''
        self._run_test(code)


if __name__ == "__main__":
    unittest.main()
