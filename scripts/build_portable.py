"""Gate 8: build the standalone, offline Windows 64-bit portable bundle.

Run with the project virtual environment::

    .\\.venv\\Scripts\\python.exe scripts\\build_portable.py

It produces::

    dist/EF_Local_Player/                         (clean staging folder)
    dist/EF_Local_Player_v1.1_Win64_Portable.zip  (ready to ship)

The bundle embeds the official CPython 3.14.2 *embeddable* distribution plus the
project's dependencies installed into ``runtime/Lib/site-packages``, so it runs
by double-clicking ``Start_EF_Player.bat`` on a 64-bit Windows machine with **no
Python and no internet**.  The copyrighted library (``./data``) is never
included: it is created empty on the user's first run.

Nothing outside the project workspace is touched; ``SOURCE_ROOT`` stays strictly
read-only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

try:  # UTF-8 console on Windows
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent

PY_VERSION = "3.14.2"
EMBED_NAME = f"python-{PY_VERSION}-embed-amd64.zip"
EMBED_URL = f"https://www.python.org/ftp/python/{PY_VERSION}/{EMBED_NAME}"
DOWNLOAD_SRC = EMBED_URL

BUILD_CACHE = PROJECT_ROOT / "build_cache"
DIST = PROJECT_ROOT / "dist"
BUNDLE = DIST / "EF_Local_Player"
RUNTIME = BUNDLE / "runtime"
SITE_PACKAGES = RUNTIME / "Lib" / "site-packages"
ZIP_PATH = DIST / "EF_Local_Player_v1.1_Win64_Portable.zip"

REQUIREMENTS = PROJECT_ROOT / "requirements.txt"

# Only these clean, redistributable, code-only items go into the bundle.
COPY_ITEMS = [
    ("dir", "src"),
    ("dir", "web"),
    ("file", "README.md"),
]

SKIP_DIR_NAMES = {"__pycache__", "tests", "test", "test_data", "testdata"}
SKIP_SUFFIXES = {".pyc", ".pyo"}
UNUSED_SITE_GLOBS = (
    "onnxruntime*",
    "numpy*",
    "pymupdf_layout*",
    "pymupdf4llm*",
    "networkx*",
    "flatbuffers*",
    "google*",
    "protobuf*",
    "sympy*",
    "mpmath*",
    "coloredlogs*",
    "humanfriendly*",
    "tabulate*",
)

LAUNCHER_NAME = "Start_EF_Player.bat"

_PTH = (
    "python314.zip\n"
    ".\n"
    "Lib\\site-packages\n"
    "..\n"
    "import site\n"
)

LAUNCHER = """@echo off
chcp 65001 >nul
setlocal enableextensions
cd /d "%~dp0"

rem -- Already running? Then just open the browser and stop. ----------------
".\\runtime\\python.exe" -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/api/setup/status',timeout=2).status==200 else 1)" >nul 2>nul
if not errorlevel 1 (
  echo English File Local Player is already running. Opening the browser...
  start "" "http://127.0.0.1:8765"
  exit /b 0
)

echo ============================================================
echo   English File Local Player \u2014 \u0417\u0410\u041f\u0423\u0429\u0415\u041d / RUNNING
echo   \u0410\u0434\u0440\u0435\u0441 / URL: http://127.0.0.1:8765
echo   \u041d\u0435 \u0437\u0430\u043a\u0440\u044b\u0432\u0430\u0439\u0442\u0435 \u044d\u0442\u043e \u043e\u043a\u043d\u043e, \u043f\u043e\u043a\u0430 \u0440\u0430\u0431\u043e\u0442\u0430\u0435\u0442\u0435 \u0441 \u0443\u0447\u0435\u0431\u043d\u0438\u043a\u043e\u043c.
echo   \u0427\u0442\u043e\u0431\u044b \u0432\u044b\u043a\u043b\u044e\u0447\u0438\u0442\u044c \u043f\u043b\u0435\u0435\u0440 \u2014 \u043f\u0440\u043e\u0441\u0442\u043e \u0437\u0430\u043a\u0440\u043e\u0439\u0442\u0435 \u044d\u0442\u043e \u043e\u043a\u043d\u043e.
echo ============================================================
echo.

rem -- Open the default browser after 2 s, in the background. --------------
start "" /b ".\\runtime\\python.exe" -c "import time,webbrowser; time.sleep(2); webbrowser.open('http://127.0.0.1:8765')"

rem -- Run the server in the foreground; close this window to stop it. -----
".\\runtime\\python.exe" -m uvicorn src.server:app --host 127.0.0.1 --port 8765 --log-level warning

echo.
echo Server stopped. / \u0421\u0435\u0440\u0432\u0435\u0440 \u043e\u0441\u0442\u0430\u043d\u043e\u0432\u043b\u0435\u043d.
endlocal
"""


def log(text: str = "") -> None:
    print(text, flush=True)


def human_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def download_embed() -> Path:
    BUILD_CACHE.mkdir(parents=True, exist_ok=True)
    dest = BUILD_CACHE / EMBED_NAME
    if dest.is_file() and dest.stat().st_size > 1_000_000:
        log(f"  using cached  : {dest.name}  ({human_mb(dest.stat().st_size)})")
        return dest
    log(f"  downloading   : {EMBED_URL}")
    tmp = dest.with_suffix(".part")
    with urllib.request.urlopen(EMBED_URL, timeout=120) as resp, open(tmp, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    tmp.replace(dest)
    log(f"  saved         : {dest.name}  ({human_mb(dest.stat().st_size)})")
    return dest


def extract_runtime(embed_zip: Path) -> None:
    if RUNTIME.exists():
        shutil.rmtree(RUNTIME)
    RUNTIME.mkdir(parents=True)
    with zipfile.ZipFile(embed_zip) as zf:
        zf.extractall(RUNTIME)
    log(f"  runtime       : {RUNTIME.relative_to(PROJECT_ROOT)}")


def write_pth() -> None:
    # The embeddable distribution ships python314._pth; replace it so the bundle
    # sees site-packages (Lib\\site-packages) AND the project root (..) so that
    # `python -m uvicorn src.server:app` resolves `src` from the bundle root.
    SITE_PACKAGES.mkdir(parents=True, exist_ok=True)
    pth = RUNTIME / "python314._pth"
    if pth.is_file():
        pth.unlink()
    pth.write_text(_PTH, encoding="utf-8", newline="\n")
    log(f"  wrote         : {pth.relative_to(PROJECT_ROOT)}")


def pip_install() -> None:
    cmd = [
        sys.executable, "-m", "pip", "install",
        "--no-compile",           # no *.pyc / __pycache__ in the archive
        "--upgrade",
        "--no-warn-script-location",
        "--target", str(SITE_PACKAGES),
        "-r", str(REQUIREMENTS),
    ]
    log("  pip install --no-compile --target runtime/Lib/site-packages -r requirements.txt")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        log(proc.stdout or "")
        log(proc.stderr or "")
        raise SystemExit(f"pip install failed (exit {proc.returncode})")
    tail = [ln for ln in (proc.stdout or "").splitlines() if "Successfully installed" in ln]
    for ln in tail:
        log(f"    {ln.strip()}")


def prune_site_packages() -> int:
    removed = 0
    for pattern in UNUSED_SITE_GLOBS:
        for p in list(SITE_PACKAGES.glob(pattern)):
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
                removed += 1
            elif p.is_file():
                p.unlink(missing_ok=True)
                removed += 1
    for p in list(SITE_PACKAGES.rglob("*")):
        name = p.name
        if p.is_dir() and (name in SKIP_DIR_NAMES or name.startswith("~")):
            shutil.rmtree(p, ignore_errors=True)
            removed += 1
        elif p.is_file() and p.suffix.lower() in SKIP_SUFFIXES:
            p.unlink(missing_ok=True)
            removed += 1
    log(f"  pruned        : {removed} unused/cache/test items")
    return removed


def copy_project() -> list[str]:
    copied = []
    for kind, name in COPY_ITEMS:
        src = PROJECT_ROOT / name
        dst = BUNDLE / name
        if not src.exists():
            raise SystemExit(f"missing project item: {src}")
        if kind == "dir":
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(
                src, dst,
                ignore=shutil.ignore_patterns(*SKIP_DIR_NAMES, "*.pyc", "*.pyo"),
            )
        else:
            shutil.copy2(src, dst)
        copied.append(name)
        log(f"  copied        : {name}")
    return copied


def write_launcher() -> None:
    bat = BUNDLE / LAUNCHER_NAME
    # UTF-8 without BOM, CRLF line endings (chcp 65001 inside the script).
    bat.write_bytes(LAUNCHER.replace("\n", "\r\n").encode("utf-8"))
    log(f"  wrote         : {bat.relative_to(PROJECT_ROOT)}")


def make_zip() -> Path:
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in sorted(BUNDLE.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(DIST).as_posix())
    log(f"  wrote         : {ZIP_PATH.relative_to(PROJECT_ROOT)}")
    return ZIP_PATH


def main() -> int:
    log("=" * 78)
    log("GATE 8 — building the portable Windows 64-bit bundle")
    log("=" * 78)
    log(f"project : {PROJECT_ROOT}")
    log(f"python  : {sys.executable}  ({PY_VERSION})")
    log("")

    log("1) Fetch the official embeddable distribution")
    embed_zip = download_embed()
    log("")

    log("2) Stage the clean bundle folder")
    if BUNDLE.exists():
        shutil.rmtree(BUNDLE)
    BUNDLE.mkdir(parents=True)
    extract_runtime(embed_zip)
    write_pth()
    log("")

    log("3) Install dependencies into runtime/Lib/site-packages")
    pip_install()
    prune_site_packages()
    log("")

    log("4) Copy clean project files (src/, web/, README.md)")
    copied = copy_project()
    write_launcher()
    log("")

    log("5) Package the ZIP")
    zip_path = make_zip()
    log("")

    bundle_bytes = dir_size(BUNDLE)
    zip_bytes = zip_path.stat().st_size
    log("=" * 78)
    log(f"source        : {DOWNLOAD_SRC}")
    log(f"project items : {', '.join(copied)}")
    log(f"staged folder : {BUNDLE}   ({human_mb(bundle_bytes)}, {sum(1 for _ in BUNDLE.rglob('*') if _.is_file())} files)")
    log(f"portable zip  : {zip_path.name}   ({human_mb(zip_bytes)})")
    log("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
