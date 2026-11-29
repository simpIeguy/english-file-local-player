"""Gate 3: thread-safe, cached PDF page renderer.

PyMuPDF is *not* safe to render from several threads at once against the same
document, so every access to a cached ``pymupdf.Document`` (and every render)
is serialized with a single module-level ``threading.Lock``.  Rendered JPEG
bytes are kept in a small in-memory LRU cache so that repeated requests for
the same page are served without touching the PDF again.

Read-only: this module only ever *reads* PDF files that the API layer has
already validated to live under ``SOURCE_ROOT``.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path

import pymupdf

# --- open-document cache ---------------------------------------------------
# Gate 7: bounded LRU of open documents (a level has up to 3 books, so 10 is
# plenty) so switching levels/books never leaks file descriptors.  The lock is
# public so the background indexers can serialize their raw PyMuPDF access on
# the exact same primitive used here.
MAX_OPEN_DOCS = 10
_DOC_LOCK = threading.Lock()
DOC_LOCK = _DOC_LOCK
_DOCS: "OrderedDict[str, pymupdf.Document]" = OrderedDict()

# --- rendered-JPEG LRU cache ----------------------------------------------
_CACHE_LOCK = threading.RLock()
_CACHE: "OrderedDict[tuple, bytes]" = OrderedDict()
_CACHE_MAX = 80

SCALE_MIN = 0.5
SCALE_MAX = 3.0
DEFAULT_SCALE = 1.6
JPEG_QUALITY = 85


def _clamp_scale(scale) -> float:
    try:
        s = float(scale)
    except (TypeError, ValueError):
        s = DEFAULT_SCALE
    if s < SCALE_MIN:
        s = SCALE_MIN
    elif s > SCALE_MAX:
        s = SCALE_MAX
    return s


def _doc_key(abs_path) -> str:
    return str(Path(abs_path))


def _get_doc(key: str) -> "pymupdf.Document":
    """Return a cached open document (caller must hold ``DOC_LOCK``).

    Documents are kept in access order; when the cache grows past
    ``MAX_OPEN_DOCS`` the least-recently-used document is closed so no file
    handles leak.
    """
    doc = _DOCS.get(key)
    if doc is not None:
        _DOCS.move_to_end(key)
        return doc
    doc = pymupdf.open(key)
    _DOCS[key] = doc
    while len(_DOCS) > MAX_OPEN_DOCS:
        _old_key, old_doc = _DOCS.popitem(last=False)
        try:
            old_doc.close()
        except Exception:  # noqa: BLE001 - best effort
            pass
    return doc


def _cache_get(key: tuple):
    with _CACHE_LOCK:
        data = _CACHE.get(key)
        if data is not None:
            _CACHE.move_to_end(key)
        return data


def _cache_put(key: tuple, data: bytes) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = data
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)


def page_count(abs_path) -> int:
    """Number of pages in ``abs_path`` (thread-safe)."""
    key = _doc_key(abs_path)
    with _DOC_LOCK:
        return _get_doc(key).page_count


def _placeholder_jpeg(page, scale: float) -> bytes:
    """White page-sized JPEG used when a broken XObject blocks rendering."""
    w = max(1, int(page.rect.width * scale))
    h = max(1, int(page.rect.height * scale))
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h))
    pix.clear_with(255)
    return pix.tobytes("jpeg", jpg_quality=JPEG_QUALITY)


def render_page_jpeg(abs_path, page_num: int, scale: float = DEFAULT_SCALE) -> bytes:
    """Render one 1-based page to JPEG bytes.

    ``scale`` is clamped to ``[SCALE_MIN, SCALE_MAX]`` and ``page_num`` is
    validated against the document length.  Raises ``ValueError`` for an
    out-of-range page so the caller can answer with HTTP 404.
    """
    key_path = _doc_key(abs_path)
    scale = _clamp_scale(scale)
    page_num = int(page_num)
    if page_num < 1:
        raise ValueError("page_num must be >= 1")

    cache_key = (key_path, page_num, round(scale, 2))
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    with _DOC_LOCK:
        doc = _get_doc(key_path)
        if page_num > doc.page_count:
            raise ValueError(
                "page_num %d out of range (1..%d)" % (page_num, doc.page_count)
            )
        page = doc.load_page(page_num - 1)
        try:
            pix = page.get_pixmap(
                matrix=pymupdf.Matrix(scale, scale), alpha=False
            )
            data = pix.tobytes("jpeg", jpg_quality=JPEG_QUALITY)
        except Exception:
            # Broken image XObject etc. -- never fail the request, draw a
            # blank page instead so the UI can still tell the page exists.
            data = _placeholder_jpeg(page, scale)

    _cache_put(cache_key, data)
    return data


def cache_info() -> dict:
    with _CACHE_LOCK:
        return {"size": len(_CACHE), "max": _CACHE_MAX}


def clear_cache() -> None:
    """Drop every open document and rendered page (called after re-indexing).

    Re-pointing the library at a different folder must not leave stale PDF
    handles or an image cache keyed on the previous files.
    """
    with _DOC_LOCK:
        for doc in _DOCS.values():
            try:
                doc.close()
            except Exception:  # noqa: BLE001 - best effort
                pass
        _DOCS.clear()
    with _CACHE_LOCK:
        _CACHE.clear()
