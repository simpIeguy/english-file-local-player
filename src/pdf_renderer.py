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
from io import BytesIO
from math import atan2, degrees
from pathlib import Path
from time import perf_counter

import pymupdf

try:
    from PIL import Image
except ImportError:  # Existing offline installations can still use MuPDF.
    Image = None

# --- open-document cache ---------------------------------------------------
# Gate 7: bounded LRU of open documents (a level has up to 3 books, so 10 is
# plenty) so switching levels/books never leaks file descriptors.  The lock is
# public so the background indexers can serialize their raw PyMuPDF access on
# the exact same primitive used here.
MAX_OPEN_DOCS = 10
# Search reuses page_text while holding the same lock through cache publication.
_DOC_LOCK = threading.RLock()
DOC_LOCK = _DOC_LOCK
_DOCS: "OrderedDict[str, pymupdf.Document]" = OrderedDict()
_SEARCH_TEXT: OrderedDict[tuple[str, int], bytes] = OrderedDict()
_SEARCH_MAX_PAGES = 1024
_SEARCH_PAGE_BYTES = 8192  # 8 MiB total UTF-8 payload at most

# --- rendered-JPEG LRU cache ----------------------------------------------
# Bounded both by entry count and by total JPEG payload, so a handful of very
# large pages cannot make the process grow without limit.  ``_CACHE_BYTES``
# mirrors ``sum(len(v) for v in _CACHE.values())`` exactly and is only ever
# adjusted while ``_CACHE_LOCK`` is held.
_CACHE_LOCK = threading.RLock()
_CACHE: "OrderedDict[tuple, bytes]" = OrderedDict()
_CACHE_MAX = 80
_CACHE_MAX_BYTES = 64 * 1024 * 1024  # 64 MiB total JPEG payload budget
_CACHE_BYTES = 0

SCALE_MIN = 0.5
SCALE_MAX = 3.0
DEFAULT_SCALE = 1.6
JPEG_QUALITY = 85

# --- on-the-fly watermark scrub (Gate 12 / 12B) ----------------------------
# The library PDFs carry a "www.frenglish.ru" watermark in the extreme page
# margin.  It is painted over *in memory* only, right before JPEG encoding, so
# the PDF on disk is never modified.  Only hits inside the top/bottom 10% of the
# page are touched, which makes it impossible to erase textbook text.
#
# The watermark is drawn in pieces by the PDF producer, so a single search for
# the word "frenglish" can stop before the ".ru" tail (or start after the "www.").
# Both query strings are searched and every hit is broadened horizontally by 45pt
# to the left and 35pt to the right -- in page space, *before* the render scale --
# so the whole "www.frenglish.ru" strip is always covered.
WATERMARK_TEXT = "frenglish"     # primary query (kept for compatibility)
WATERMARK_TEXTS = (WATERMARK_TEXT, "www.frenglish.ru")
WATERMARK_MARGIN_RATIO = 0.10   # only the outer 10% bands of the page height
WATERMARK_LEFT_PT = 45.0        # extra page-space coverage left of a hit
WATERMARK_RIGHT_PT = 35.0       # extra page-space coverage right of a hit
WATERMARK_PAD_PX = 4            # vertical padding (device px) so edges vanish too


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
        for key_to_drop in [k for k in _SEARCH_TEXT if k[0] == _old_key]:
            del _SEARCH_TEXT[key_to_drop]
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
    global _CACHE_BYTES
    size = len(data)
    with _CACHE_LOCK:
        old = _CACHE.pop(key, None)
        if old is not None:
            # Replace keeps the byte total exact instead of double counting.
            _CACHE_BYTES -= len(old)
        if size > _CACHE_MAX_BYTES:
            # A single page larger than the whole budget would evict every
            # other page and still not fit: bypass it without touching them.
            return
        _CACHE[key] = data
        _CACHE_BYTES += size
        while len(_CACHE) > _CACHE_MAX or _CACHE_BYTES > _CACHE_MAX_BYTES:
            _, evicted = _CACHE.popitem(last=False)
            _CACHE_BYTES -= len(evicted)


def page_count(abs_path) -> int:
    """Number of pages in ``abs_path`` (thread-safe)."""
    key = _doc_key(abs_path)
    with _DOC_LOCK:
        return _get_doc(key).page_count


def _encode_jpeg(pix: pymupdf.Pixmap) -> bytes:
    if Image is not None:
        try:
            # The renderer produces opaque RGB. Avoid an extra full-sized
            # bytes copy and retain full chroma resolution for colored text.
            with Image.frombytes("RGB", (pix.width, pix.height), pix.samples_mv) as image:
                output = BytesIO()
                image.save(output, "JPEG", quality=JPEG_QUALITY, subsampling=0,
                           dpi=(pix.xres, pix.yres))
                return output.getvalue()
        except (OSError, ValueError, TypeError, ImportError, KeyError):
            # Missing JPEG support or an older decoder without buffer support.
            pass
    return pix.tobytes("jpeg", jpg_quality=JPEG_QUALITY)


def _placeholder_jpeg(page, scale: float) -> bytes:
    """White page-sized JPEG used when a broken XObject blocks rendering."""
    w = max(1, int(page.rect.width * scale))
    h = max(1, int(page.rect.height * scale))
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h))
    pix.clear_with(255)
    return _encode_jpeg(pix)


def _scrub_watermark(page, pix, scale: float) -> int:
    """White-out the ``www.frenglish.ru`` watermark in the extreme margins.

    Runs on the freshly rendered ``pix`` (never on the PDF file): every
    "frenglish" / "www.frenglish.ru" hit that sits in the top or bottom 10% of
    the page is broadened to a full-width strip and filled with pure white.
    Returns the number of rectangles painted.

    ``Page.search_for`` returns rectangles in the CropBox-normalised page space
    (the same space as ``page.rect``, whose origin is ``(0, 0)`` even when the
    raw ``page.cropbox`` starts at a non-zero ``x0``/``y0``).  The render matrix
    maps that space to ``pix`` pixels by a plain ``scale`` factor, so the raw
    CropBox origin is already accounted for via ``page.rect``.
    """
    rects = []
    for text in WATERMARK_TEXTS:
        try:
            rects.extend(page.search_for(text))
        except Exception:  # noqa: BLE001 - never let a scrub failure break a page
            continue
    if not rects:
        return 0

    page_rect = page.rect
    origin_x = page_rect.x0                 # == crop.x0 - crop.x0, i.e. (0, 0)
    origin_y = page_rect.y0
    band = page_rect.height * WATERMARK_MARGIN_RATIO
    top_limit = page_rect.y0 + band          # top 10% of the page
    bottom_limit = page_rect.y1 - band       # bottom 10% of the page
    left = WATERMARK_LEFT_PT
    right = WATERMARK_RIGHT_PT
    pad = WATERMARK_PAD_PX

    painted = 0
    for r in rects:
        # Only the extreme top/bottom margin, so book text is never touched.
        if not (r.y1 <= top_limit or r.y0 >= bottom_limit):
            continue
        # 45pt/35pt broaden in page space, then scale to device pixels.
        x0 = int((r.x0 - left - origin_x) * scale)
        y0 = int((r.y0 - origin_y) * scale) - pad
        x1 = int((r.x1 + right - origin_x) * scale) + 1
        y1 = int((r.y1 - origin_y) * scale) + pad + 1
        x0 = max(0, min(x0, pix.width))
        y0 = max(0, min(y0, pix.height))
        x1 = max(0, min(x1, pix.width))
        y1 = max(0, min(y1, pix.height))
        if x1 <= x0 or y1 <= y0:
            continue
        pix.set_rect(pymupdf.IRect(x0, y0, x1, y1), (255, 255, 255))
        painted += 1
    return painted


def _scan_scale(page, scale: float) -> float:
    """Keep miniature PDF pages with full-page scans readable at normal zoom."""
    bounds = page.rect * page.derotation_matrix
    longest = max(bounds.width, bounds.height)
    if longest >= 350 or longest <= 0:
        return scale

    for info in page.get_image_info():
        image_rect = pymupdf.Rect(info["bbox"])
        if (image_rect & bounds).get_area() < 0.95 * bounds.get_area():
            continue
        # Stop at the source resolution and bound the output size.
        native_scale = max(info["width"], info["height"]) / longest
        return max(scale, min(native_scale, 2048 / longest))
    return scale


def render_page_jpeg(abs_path, page_num: int, scale: float = DEFAULT_SCALE,
                     *, timings: dict[str, float] | None = None) -> bytes:
    """Render one 1-based page to JPEG bytes.

    ``scale`` is clamped to ``[SCALE_MIN, SCALE_MAX]`` and ``page_num`` is
    validated against the document length.  Raises ``ValueError`` for an
    out-of-range page so the caller can answer with HTTP 404. Optional
    timings are in milliseconds and belong to this request only.
    """
    key_path = _doc_key(abs_path)
    scale = _clamp_scale(scale)
    page_num = int(page_num)
    if page_num < 1:
        raise ValueError("page_num must be >= 1")

    cache_key = (key_path, page_num, round(scale, 2))
    started = perf_counter()
    cached = _cache_get(cache_key)
    if cached is not None:
        if timings is not None:
            timings["jpeg_hit"] = (perf_counter() - started) * 1000
        return cached

    waiting = perf_counter()
    with _DOC_LOCK:
        acquired = perf_counter()
        if timings is not None:
            timings["pdf_wait"] = (acquired - waiting) * 1000
        cached = _cache_get(cache_key)
        if cached is not None:
            if timings is not None:
                timings["jpeg_hit"] = (perf_counter() - acquired) * 1000
            return cached
        doc = _get_doc(key_path)
        if page_num > doc.page_count:
            raise ValueError(
                "page_num %d out of range (1..%d)" % (page_num, doc.page_count)
            )
        page = doc.load_page(page_num - 1)
        rendering = perf_counter()
        if timings is not None:
            timings["pdf_load"] = (rendering - acquired) * 1000
        try:
            scale = _scan_scale(page, scale)
            pix = page.get_pixmap(
                matrix=pymupdf.Matrix(scale, scale), alpha=False
            )
            # Gate 12: erase the "www.frenglish.ru" watermark in memory only.
            _scrub_watermark(page, pix, scale)
            encoding = perf_counter()
            data = _encode_jpeg(pix)
        except Exception:
            # Broken image XObject etc. -- never fail the request, draw a
            # blank page instead so the UI can still tell the page exists.
            data = _placeholder_jpeg(page, scale)
            if timings is not None:
                timings["pdf_placeholder"] = (perf_counter() - rendering) * 1000
        else:
            if timings is not None:
                timings["pdf_render"] = (encoding - rendering) * 1000
                timings["jpeg_encode"] = (perf_counter() - encoding) * 1000
        _cache_put(cache_key, data)
    return data


def cache_info() -> dict:
    with _CACHE_LOCK:
        return {
            "size": len(_CACHE),
            "max": _CACHE_MAX,
            "bytes": _CACHE_BYTES,
            "max_bytes": _CACHE_MAX_BYTES,
        }


def _prose_columns(lines):
    """Find sustained prose columns when OCR noise interrupts an otherwise clear gutter."""
    if len(lines) < 40:
        return None
    body = [line["box"] for line in lines if line["angle"] == 0 and
            len(line["text"]) >= 16 and line["box"][2] - line["box"][0] >= .20]
    if len(body) < max(36, len(lines) * .46):
        return None
    # Short cells, sparse exercises and pages with a different layout in each
    # section should keep their existing XY-cut ordering.
    starts = sorted(b[0] for b in body)
    anchors = []
    while starts:
        cluster = [x for x in starts if x <= starts[0] + .035]
        if len(cluster) >= 13:
            anchors.append(cluster[len(cluster) // 2])
        starts = starts[len(cluster):]
    if len(anchors) not in (2, 3) or anchors[0] > .2:
        return None
    cuts = []
    for left, right in zip(anchors, anchors[1:]):
        if right - left < .23:
            return None
        cut = min((right - i / 1000 for i in range(8, 41, 2)),
                  key=lambda x: sum(a < x < b for a, _, b, _ in body))
        if sum(a < cut < b for a, _, b, _ in body) > len(body) * .04:
            return None
        cuts.append(cut)
    for start, end in zip([0, *cuts], [*cuts, 1]):
        group = [b for b in body if start <= b[0] < end and b[2] <= end + .005]
        if len(group) < 13 or max(b[3] for b in group) - min(b[1] for b in group) < .35:
            return None
    return cuts


def _sort_lines_reading_order(lines: list[dict]) -> list[dict]:
    """Order normalized-box lines cleanly across multi-column layouts via recursive XY-cut."""
    if len(lines) <= 1:
        return lines

    def _xy_cut(items: list[dict]) -> list[dict]:
        if len(items) <= 1:
            return items
        # 1. Vertical X-gutter split (only split if gap >= 0.03 and both sides span >= 0.12)
        xs = sorted((it["box"][0], it["box"][2]) for it in items)
        max_x1 = xs[0][1]
        best_xgap = (0.0, None)
        for x0, x1 in xs[1:]:
            if x0 - max_x1 > best_xgap[0]:
                best_xgap = (x0 - max_x1, (max_x1 + x0) / 2.0)
            if x1 > max_x1:
                max_x1 = x1
        if best_xgap[0] >= 0.03 and best_xgap[1] is not None:
            mid_x = best_xgap[1]
            left = [it for it in items if it["box"][2] <= mid_x]
            right = [it for it in items if it["box"][0] >= mid_x]
            if left and right:
                l_span = max(it["box"][2] for it in left) - min(it["box"][0] for it in left)
                r_span = max(it["box"][2] for it in right) - min(it["box"][0] for it in right)
                if l_span >= 0.12 and r_span >= 0.12:
                    return _xy_cut(left) + _xy_cut(right)

        # 2. Horizontal Y-gap split across full-width elements
        ys = sorted((it["box"][1], it["box"][3]) for it in items)
        max_y1 = ys[0][1]
        best_ygap = (0.0, None)
        for y0, y1 in ys[1:]:
            if y0 - max_y1 > best_ygap[0]:
                best_ygap = (y0 - max_y1, (max_y1 + y0) / 2.0)
            if y1 > max_y1:
                max_y1 = y1
        if best_ygap[0] >= 0.002 and best_ygap[1] is not None:
            mid_y = best_ygap[1]
            top = [it for it in items if it["box"][3] <= mid_y]
            bot = [it for it in items if it["box"][1] >= mid_y]
            if top and bot:
                return _xy_cut(top) + _xy_cut(bot)

        return sorted(items, key=lambda it: (round(it["box"][1], 3), it["box"][0]))

    ordered = _xy_cut(lines)
    cuts = _prose_columns(lines)
    if not cuts:
        return ordered
    # Require evidence of row-wise interleaving before changing an existing order.
    flow = [(sum(x > cut for cut in cuts), y) for line in ordered
            for x, y, end, _ in [line["box"]] if end - x >= .2 and len(line["text"]) >= 16]
    if sum(a != b and abs(y - z) < .045 for (a, y), (b, z) in zip(flow, flow[1:])) < 15:
        return ordered
    columns = [[] for _ in range(len(cuts) + 1)]
    result = []
    for line in sorted(lines, key=lambda it: (it["box"][1], it["box"][0])):
        x, _, end, _ = line["box"]
        if any(x + .04 < cut < end - .04 for cut in cuts):
            for column in columns:
                result.extend(_xy_cut(column))
                column.clear()
            result.append(line)
        else:
            columns[sum((x + end) / 2 > cut for cut in cuts)].append(line)
    for column in columns:
        result.extend(_xy_cut(column))
    return result


def page_text(abs_path, page_num: int) -> dict:
    """Return copyable text in normalized rendered-page coordinates."""
    with _DOC_LOCK:
        doc = _get_doc(_doc_key(abs_path))
        return _page_text(doc, page_num)


def extract_book(path):
    """Use a fresh handle after replacement; release the renderer lock between pages."""
    with _DOC_LOCK:
        doc = pymupdf.open(str(path))
    try:
        with _DOC_LOCK:
            if not doc.permissions & pymupdf.PDF_PERM_COPY:
                return []
            count = doc.page_count
        result = []
        for number in range(1, count + 1):
            with _DOC_LOCK:
                data = _page_text(doc, number)
            result.append(" ".join(" ".join(line["text"] for line in data["lines"]).split()))
        return result
    finally:
        with _DOC_LOCK:
            doc.close()


def _page_text(doc, page_num):
    if not 1 <= page_num <= doc.page_count:
        raise ValueError(f"page_num {page_num} out of range (1..{doc.page_count})")
    if not doc.permissions & pymupdf.PDF_PERM_COPY:
        return {"status": "restricted", "lines": []}
    page = doc.load_page(page_num - 1)
    bounds = page.rect
    extracted = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for line in block.get("lines", ()):
            text = "".join(span["text"] for span in line["spans"])
            if not text.strip():
                continue
            box = pymupdf.Rect(line["bbox"])
            direction = line["dir"]
            if extracted and direction == (1, 0) and extracted[-1][2] == direction:
                old_text, old_box, _ = extracted[-1]
                height = min(box.height, old_box.height)
                overlap = min(box.y1, old_box.y1) - max(box.y0, old_box.y0)
                gap = box.x0 - old_box.x1
                # The OCR layer may expose adjacent words as separate lines.
                if height > 0 and overlap >= .7 * height and -.15 * height <= gap <= .85 * height:
                    extracted[-1] = (old_text.rstrip() + " " + text.lstrip(),
                                     old_box | box, direction)
                    continue
            extracted.append((text, box, direction))
    lines = []
    for text, raw_box, (dx, dy) in extracted:
        box = raw_box * page.rotation_matrix & bounds
        if box.is_empty:
            continue
        angle = round((degrees(atan2(dy, dx)) + page.rotation) / 90) * 90 % 360
        lines.append({
            "text": text,
            "angle": angle,
            "box": [(x - bounds.x0) / bounds.width if i % 2 == 0
                    else (x - bounds.y0) / bounds.height for i, x in enumerate(box)],
        })
    ordered = _sort_lines_reading_order(lines)
    return {"status": "available" if ordered else "no_text", "lines": ordered}


def search_text(abs_path, page_num: int) -> str | None:
    """Cache only copyable, normalized text while the corresponding PDF is open."""
    key = (_doc_key(abs_path), page_num)
    with _DOC_LOCK:
        cached = _SEARCH_TEXT.get(key)
        if cached is not None:
            _SEARCH_TEXT.move_to_end(key)
            return cached.decode("utf-8")
        data = page_text(abs_path, page_num)
        if data["status"] == "restricted":
            return None
        text = " ".join(" ".join(line["text"] for line in data["lines"]).split())
        payload = text.encode("utf-8")
        if len(payload) <= _SEARCH_PAGE_BYTES:
            _SEARCH_TEXT[key] = payload
            if len(_SEARCH_TEXT) > _SEARCH_MAX_PAGES:
                _SEARCH_TEXT.popitem(last=False)
        return text


def clear_cache() -> None:
    """Drop every open document and rendered page (called after re-indexing).

    Re-pointing the library at a different folder must not leave stale PDF
    handles or an image cache keyed on the previous files.
    """
    global _CACHE_BYTES
    with _DOC_LOCK:
        for doc in _DOCS.values():
            try:
                doc.close()
            except Exception:  # noqa: BLE001 - best effort
                pass
        _DOCS.clear()
        _SEARCH_TEXT.clear()
        with _CACHE_LOCK:
            _CACHE.clear()
            _CACHE_BYTES = 0
