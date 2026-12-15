"""Gate 8/11: build the portable bundles (Windows x64 + light Mac/Linux).

Run with the project virtual environment::

    .\\.venv\\Scripts\\python.exe scripts\\build_portable.py

It produces::

    dist/EF_Local_Player/                          (Windows staging folder)
    dist/EF_Local_Player_v1.3.4_Win64_Portable.zip (ready to ship, Windows)
    dist/EF_Local_Player_Mac_Linux/                (light staging folder)
    dist/EF_Local_Player_v1.3.4_Mac_Linux.zip      (source-only, macOS/Linux)

The Windows bundle embeds the official CPython 3.14.2 *embeddable* distribution
plus the project's dependencies installed into ``runtime/Lib/site-packages``, so
it runs by double-clicking ``Start_EF_Player.bat`` on a 64-bit Windows machine
with **no Python and no internet**.

The light Mac/Linux bundle carries **no runtime**: it is just the source tree
(``src/``, ``web/``), ``requirements.txt`` and the launcher scripts, so the user
runs ``bash setup_and_run.sh`` with their own Python 3.11+.

The copyrighted library (``./data``) is never included: it is created empty on
the user's first run.  Nothing outside the project workspace is touched;
``SOURCE_ROOT`` stays strictly read-only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

try:  # UTF-8 console on Windows
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from src.config import APP_VERSION  # noqa: E402

PY_VERSION = "3.14.2"
EMBED_NAME = f"python-{PY_VERSION}-embed-amd64.zip"
EMBED_URL = f"https://www.python.org/ftp/python/{PY_VERSION}/{EMBED_NAME}"
DOWNLOAD_SRC = EMBED_URL

BUILD_CACHE = PROJECT_ROOT / "build_cache"
DIST = PROJECT_ROOT / "dist"
BUNDLE = DIST / "EF_Local_Player"
RUNTIME = BUNDLE / "runtime"
SITE_PACKAGES = RUNTIME / "Lib" / "site-packages"
ZIP_PATH = DIST / f"EF_Local_Player_v{APP_VERSION}_Win64_Portable.zip"

# Gate 11: the light, source-only macOS/Linux archive.
LIGHT_BUNDLE = DIST / "EF_Local_Player_Mac_Linux"
LIGHT_ZIP = DIST / f"EF_Local_Player_v{APP_VERSION}_Mac_Linux.zip"

REQUIREMENTS = PROJECT_ROOT / "requirements.txt"

# Only these clean, redistributable, code-only items go into the Windows bundle.
COPY_ITEMS = [
    ("dir", "src"),
    ("dir", "web"),
    ("file", "README.md"),
    ("file", "LICENSE"),
]

# Gate 11: exactly what the light macOS/Linux archive carries.
LIGHT_DIR_ITEMS = ("src", "web")
PUBLIC_DOCS = ("docs/preview_main.png", "docs/preview_split.png", "docs/revision/CHANGELOG.md")
LIGHT_ROOT_FILES = ("requirements.txt", "setup_and_run.sh", "setup_and_run.bat",
                    "README.md", "LICENSE")
# The auto-pin data files normally ride inside src/; the Gate 11 spec also lists
# them explicitly, so they are additionally copied to the archive root.
LIGHT_SHARED_JSON = ("default_pins.json", "default_offsets.json")

EXEC_MODE = 0o755   # setup_and_run.sh must be executable inside the ZIP
FILE_MODE = 0o644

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
LAN_LAUNCHER_NAME = "Start_LAN_Server.bat"

_PTH = (
    "python314.zip\n"
    ".\n"
    "Lib\\site-packages\n"
    "..\n"
    "import site\n"
)

LAUNCHER = r"""@echo off
chcp 65001 >nul
setlocal enableextensions
cd /d "%~dp0"

rem -- Already running? Then just open the browser and stop. ----------------
".\runtime\python.exe" -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/api/setup/status',timeout=2).status==200 else 1)" >nul 2>nul
if not errorlevel 1 (
  echo English File Local Player is already running. Opening the browser...
  start "" "http://127.0.0.1:8765"
  exit /b 0
)

echo ============================================================
echo   English File Local Player - RUNNING
echo   URL: http://127.0.0.1:8765
echo   Keep this window open while studying.
echo   Close this window to stop the player.
echo ============================================================
echo.

rem -- Open the default browser once the server is listening (up to 15 s). --
start "" /b ".\runtime\python.exe" -c "import time,urllib.request,webbrowser; end=time.time()+15; code='while time.time()<end:\n try:\n  if urllib.request.urlopen(u,timeout=1).status==200: break\n except Exception: time.sleep(0.3)'; exec(code, {'time':time,'urllib':urllib,'end':end,'u':'http://127.0.0.1:8765/api/setup/status'}); webbrowser.open('http://127.0.0.1:8765')"

rem -- Run the server in the foreground; close this window to stop it. -----
".\runtime\python.exe" -m uvicorn src.server:app --host 127.0.0.1 --port 8765 --log-level warning

echo.
echo Server stopped.
endlocal
"""

# Gate 14A/14E/14F: LAN classroom launcher.  STRICTLY ASCII English (a
# raster-font cmd.exe would show Cyrillic as ??????).  It binds 0.0.0.0 and
# prints every local IPv4 address so the teacher can dictate
# http://192.168.x.x:8765.
# Gate 14F fixes:
#   * a missing firewall rule is created through a real UAC prompt
#     (``profile=any`` for every network profile), not a silent no-op;
#   * the player opens in the teacher's own browser 2 s after launch;
#   * real LAN addresses (192.168.* / 10.*) print STRICTLY above the
#     172.16..31.* private range and any virtual/VPN adapter.
# Gate 14G: the batch lives in ``scripts/lan_launcher.bat`` so the firewall
# section (drop stale BLOCK rules, then allow both TCP 8765 and the bundled
# ``runtime\python.exe`` by program) stays readable and free of Python
# escaping.  The template is ASCII and is shipped only inside the bundle.
LAN_LAUNCHER_PATH = PROJECT_ROOT / "scripts" / "lan_launcher.bat"
LAN_LAUNCHER = LAN_LAUNCHER_PATH.read_text(encoding="ascii").replace("\r\n", "\n")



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


def copy_public_docs(bundle: Path) -> None:
    # Internal audit reports and local test paths stay out of both packages.
    for name in PUBLIC_DOCS:
        target = bundle / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PROJECT_ROOT / name, target)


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
    copy_public_docs(BUNDLE)
    return copied + list(PUBLIC_DOCS)


def verify_default_pins(bundle: Path) -> None:
    """Gate 10B/10C: the auto-pin data files must ship inside the bundle."""
    missing = []
    for name in ("default_pins.json", "default_offsets.json", "default_page_map.json", "default_pin_upgrades.json"):
        source = PROJECT_ROOT / "src" / name
        bundled = bundle / "src" / name
        if bundled.is_file():
            log(f"  verified      : src/{name} "
                f"({bundled.stat().st_size} bytes)")
        elif source.is_file():
            missing.append(name)
        else:
            log(f"  note          : src/{name} is absent in the source tree")
    if missing:
        raise SystemExit(
            "not copied into the bundle: " + ", ".join("src/" + n for n in missing))


def write_launcher() -> None:
    bat = BUNDLE / LAUNCHER_NAME
    # UTF-8 without BOM, CRLF line endings (chcp 65001 inside the script).
    bat.write_bytes(LAUNCHER.replace("\n", "\r\n").encode("utf-8"))
    log(f"  wrote         : {bat.relative_to(PROJECT_ROOT)}")


def write_lan_launcher() -> None:
    """Gate 14A: the LAN classroom launcher, strictly ASCII."""
    bat = BUNDLE / LAN_LAUNCHER_NAME
    payload = LAN_LAUNCHER.replace("\n", "\r\n").encode("ascii")
    bat.write_bytes(payload)
    log(f"  wrote         : {bat.relative_to(PROJECT_ROOT)}  (ASCII, "
        f"{len(payload)} bytes)")


def make_zip() -> Path:
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in sorted(BUNDLE.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(DIST).as_posix())
    log(f"  wrote         : {ZIP_PATH.relative_to(PROJECT_ROOT)}")
    return ZIP_PATH


def _stage_light_bundle() -> None:
    """Copy only the source items the macOS/Linux archive needs (no runtime)."""
    if LIGHT_BUNDLE.exists():
        shutil.rmtree(LIGHT_BUNDLE)
    LIGHT_BUNDLE.mkdir(parents=True)
    copy_public_docs(LIGHT_BUNDLE)

    for name in LIGHT_DIR_ITEMS:
        src = PROJECT_ROOT / name
        if not src.is_dir():
            raise SystemExit(f"missing project folder: {src}")
        shutil.copytree(
            src, LIGHT_BUNDLE / name,
            ignore=shutil.ignore_patterns(*SKIP_DIR_NAMES, "*.pyc", "*.pyo"),
        )
        log(f"  copied        : {name}/")

    for name in LIGHT_ROOT_FILES:
        src = PROJECT_ROOT / name
        if not src.is_file():
            raise SystemExit(f"missing project file: {src}")
        shutil.copy2(src, LIGHT_BUNDLE / name)
        log(f"  copied        : {name}")

    for name in LIGHT_SHARED_JSON:
        src = PROJECT_ROOT / "src" / name
        if src.is_file():
            shutil.copy2(src, LIGHT_BUNDLE / name)
            log(f"  copied        : {name}  (from src/)")
        else:
            log(f"  note          : src/{name} is absent in the source tree")


def _write_zip_member(zf: zipfile.ZipFile, path: Path, arcname: str, mode: int) -> None:
    """Add one file with an explicit POSIX mode (so .sh keeps +x)."""
    info = zipfile.ZipInfo(arcname, date_time=time.localtime(path.stat().st_mtime)[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (mode & 0xFFFF) << 16
    zf.writestr(info, path.read_bytes())


def make_light_zip() -> Path:
    """Gate 11: pack the light macOS/Linux source archive, +x on the launcher."""
    if LIGHT_ZIP.exists():
        LIGHT_ZIP.unlink()
    with zipfile.ZipFile(LIGHT_ZIP, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in sorted(LIGHT_BUNDLE.rglob("*")):
            if not p.is_file():
                continue
            arc = p.relative_to(DIST).as_posix()
            mode = EXEC_MODE if p.name == "setup_and_run.sh" else FILE_MODE
            _write_zip_member(zf, p, arc, mode)
    log(f"  wrote         : {LIGHT_ZIP.relative_to(PROJECT_ROOT)}")
    return LIGHT_ZIP


def build_light_bundle() -> Path:
    """Stage and zip the light macOS/Linux archive.  Returns the ZIP path."""
    _stage_light_bundle()
    return make_light_zip()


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
    verify_default_pins(BUNDLE)
    write_launcher()
    write_lan_launcher()
    log("")

    log("5) Package the Windows ZIP")
    zip_path = make_zip()
    log("")

    log("6) Package the light macOS/Linux ZIP (source only, no runtime)")
    light_zip = build_light_bundle()
    log("")

    bundle_bytes = dir_size(BUNDLE)
    zip_bytes = zip_path.stat().st_size
    light_bytes = light_zip.stat().st_size
    log("=" * 78)
    log(f"source        : {DOWNLOAD_SRC}")
    log(f"project items : {', '.join(copied)}")
    log(f"staged folder : {BUNDLE}   ({human_mb(bundle_bytes)}, {sum(1 for _ in BUNDLE.rglob('*') if _.is_file())} files)")
    log(f"portable zip  : {zip_path.name}   ({human_mb(zip_bytes)})")
    log(f"light zip     : {light_zip.name}   ({human_mb(light_bytes)})")
    log("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
