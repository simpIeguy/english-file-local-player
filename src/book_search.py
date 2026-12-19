"""Local per-book text cache. Keep literal substring search, including short words."""
from pathlib import Path
import threading

try:
    from . import pdf_renderer
    from .json_files import read_index, write_json
except ImportError:
    import pdf_renderer
    from json_files import read_index, write_json

_BUILD_LOCK = threading.Lock()


def signature(path):
    stat = path.stat()
    return [1, str(path), stat.st_size, stat.st_mtime_ns, stat.st_ino]


def pages(directory, level, book, path):
    path = Path(path).resolve(strict=True)
    target = Path(directory) / (level + "." + book + ".search")
    stamp = signature(path)

    def cached():
        try:
            data = read_index(target)
            if isinstance(data, dict) and data.get("source") == stamp:
                value = data.get("pages")
                if isinstance(value, list) and all(isinstance(s, str) for s in value):
                    return value
        except (ValueError, OSError):
            pass
        return None

    result = cached()
    if result is None:
        with _BUILD_LOCK:
            result = cached()
            if result is None:
                result = pdf_renderer.extract_book(path)
                if signature(path) != stamp:
                    raise ValueError("PDF changed during extraction")
                write_json(target, {"source": stamp, "pages": result})
    return stamp, result


def search(texts, needle, limit):
    hits = []
    for number, text in enumerate(texts, 1):
        pos = text.casefold().find(needle)
        if pos < 0:
            continue
        left, right = max(0, pos - 45), pos + len(needle) + 60
        snippet = ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")
        hits.append({"page": number, "snippet": snippet})
        if len(hits) >= limit:
            break
    return {"hits": hits, "restricted": not texts, "text_pages": sum(bool(t) for t in texts)}
