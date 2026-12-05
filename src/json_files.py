"""Index files are shared read-only snapshots, published with atomic replacement."""
import json
import os
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile


@lru_cache(maxsize=12)
def _read_version(path, mtime_ns, size, inode):
    return json.loads(path.read_text(encoding="utf-8"))


def read_index(path):
    path = Path(path)
    stat = path.stat()
    return _read_version(path, stat.st_mtime_ns, stat.st_size, stat.st_ino)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    try:
        with tmp:
            json.dump(value, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
