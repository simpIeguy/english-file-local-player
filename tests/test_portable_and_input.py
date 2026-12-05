"""P2 portable launch, input (touch & stylus), first-render latency & zoom memory tests.

Consolidates portable/launcher/offline/LAN checks from legacy audit scripts
using strictly synthetic workspace fixtures (never reads SOURCE_ROOT), plus
real headless-browser verification of:
  1. Time-to-readable-page and interactive drawing tool readiness (measured first).
  2. Touch (W3C touch dispatch) and stylus (pointerType="pen") stroke drawing & persistence.
  3. Peak server + browser memory after zooming into high-DPI page renders (measured separately).
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import psutil
import pymupdf
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src import config, indexer, json_files  # noqa: E402

CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def _find_browser() -> str | None:
    return next((c for c in CHROME_CANDIDATES if Path(c).exists()), None)


def _free_port(start: int = 18910) -> int:
    for port in range(start, start + 150):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("No free localhost port")


def _http_get_json(url: str) -> tuple[int, dict | list]:
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


class _CDP:
    def __init__(self, ws_url: str):
        from websockets.sync.client import connect
        kw = {"max_size": None}
        if "legacy" in connect.__code__.co_varnames:
            kw["legacy"] = True
        self.ws = connect(ws_url, **kw)
        self.seq = 0
        self.js_errors: list[str] = []
        self.failed_reqs: list[tuple] = []

    def _record(self, msg: dict) -> None:
        m = msg.get("method")
        p = msg.get("params", {})
        if m == "Runtime.exceptionThrown":
            self.js_errors.append(str(p.get("exceptionDetails", p)))
        elif m == "Log.entryAdded":
            ent = p.get("entry", {})
            if ent.get("level") == "error":
                self.js_errors.append(str(ent.get("text", "")))
        elif m == "Network.responseReceived":
            resp = p.get("response", {})
            if resp.get("status", 200) >= 400:
                self.failed_reqs.append((resp.get("status"), resp.get("url")))
        elif m == "Network.loadingFailed" and not p.get("canceled"):
            self.failed_reqs.append(("FAILED", p.get("errorText")))

    def send(self, method: str, params: dict | None = None) -> dict:
        self.seq += 1
        mid = self.seq
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv(timeout=20))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"CDP error on {method}: {msg['error']}")
                return msg.get("result", {})
            self._record(msg)

    def drain(self, seconds: float = 0.25) -> None:
        end = time.time() + seconds
        while time.time() < end:
            try:
                msg = json.loads(self.ws.recv(timeout=0.05))
                self._record(msg)
            except Exception:
                break

    def eval(self, expr: str):
        res = self.send(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"Eval exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    def close(self) -> None:
        try:
            self.send("Browser.close")
        except Exception:
            pass
        try:
            self.ws.close()
        except Exception:
            pass


def _launch_cdp_browser(chrome_exe: str, url: str, prof_dir: Path):
    prof_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [
            chrome_exe,
            "--headless=new",
            "--disable-gpu",
            "--enable-precise-memory-info",
            f"--user-data-dir={prof_dir}",
            "--remote-debugging-port=0",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=1280,720",
            url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    dp_file = prof_dir / "DevToolsActivePort"
    dp = None
    for _ in range(120):
        if dp_file.exists():
            lines = dp_file.read_text(encoding="utf-8", errors="ignore").splitlines()
            if lines:
                dp = int(lines[0])
                break
        time.sleep(0.05)
    if not dp:
        proc.kill()
        raise RuntimeError("DevToolsActivePort missing")
    ws_url = None
    for _ in range(80):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{dp}/json/list", timeout=2) as r:
                for tgt in json.load(r):
                    if tgt.get("type") == "page":
                        ws_url = tgt["webSocketDebuggerUrl"]
                        break
            if ws_url:
                break
        except Exception:
            pass
        time.sleep(0.05)
    if not ws_url:
        proc.kill()
        raise RuntimeError("No page CDP target")
    cdp = _CDP(ws_url)
    cdp.send("Runtime.enable")
    cdp.send("Log.enable")
    cdp.send("Network.enable")
    return proc, cdp


def _wait_until(cdp: _CDP, expr: str, timeout: float = 15.0):
    end = time.perf_counter() + timeout
    last = None
    while time.perf_counter() < end:
        try:
            last = cdp.eval(expr)
            if last:
                return last
        except Exception:
            pass
        time.sleep(0.05)
    raise AssertionError(f"Timeout waiting for {expr}; last={last!r}")


def _write_silent_mp3(path: Path, seconds: float = 6.0) -> None:
    """Create a valid exact-integer CBR MPEG-1 Layer III (192 kbps, 48 kHz, mono) MP3."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # 144 * 192000 / 48000 = 576 bytes exact (4-byte header + 572 payload zero bytes)
    frame = b"\xff\xfb\xb4\xc0" + (b"\x00" * 572)
    count = max(1, int(round(seconds / (1152.0 / 48000.0))))
    path.write_bytes(frame * count)


def _build_synthetic_library(root: Path, with_audio: bool = False) -> None:
    """Create a minimal synthetic multi-page level inside ``root``."""
    lvl_dir = root / "05. Intermediate Plus"
    lvl_dir.mkdir(parents=True, exist_ok=True)
    sb_pdf = lvl_dir / "Student's Book.pdf"
    with pymupdf.open() as doc:
        for pno in range(1, 5):
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 90), f"Synthetic Study Sheet {pno}", fontname="hebo", fontsize=22, color=(0.1, 0.1, 0.1))
            page.draw_rect(pymupdf.Rect(72, 130, 520, 760), color=(0.75, 0.78, 0.85), width=1.5)
            page.insert_text((90, 220), f"Practice block {pno}A", fontname="helv", fontsize=14, color=(0.15, 0.15, 0.15))
        doc.save(sb_pdf)
    if with_audio:
        _write_silent_mp3(lvl_dir / "Audio" / "1.01.mp3", seconds=6.0)
        _write_silent_mp3(lvl_dir / "Audio" / "1.02.mp3", seconds=6.0)


class PortableLauncherAndOfflineTests(unittest.TestCase):
    def setUp(self):
        cache = PROJECT_ROOT / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_launchers_and_shell_script_sanity(self):
        sh_path = PROJECT_ROOT / "setup_and_run.sh"
        raw_sh = sh_path.read_bytes()
        self.assertNotIn(b"\r\n", raw_sh, "setup_and_run.sh must use LF only (for macOS/Linux)")
        text_sh = raw_sh.decode("utf-8")
        self.assertIn("--lan", text_sh)
        self.assertIn('export EF_HOST="0.0.0.0"', text_sh)
        self.assertIn("python3 -m uvicorn src.server:app", text_sh)

        bash_exe = shutil.which("bash")
        if bash_exe:
            # Skip WSL System32 bash shim if no distro is installed; only run genuine GNU bash if it accepts --version
            ver = subprocess.run([bash_exe, "--version"], capture_output=True, text=True)
            if ver.returncode == 0:
                chk = subprocess.run([bash_exe, "-n", str(sh_path)], capture_output=True, text=True)
                self.assertEqual(chk.returncode, 0, f"bash -n failed: {chk.stderr}")

        bat_files = [
            PROJECT_ROOT / "setup_and_run.bat",
            PROJECT_ROOT / "scripts" / "lan_launcher.bat",
        ]
        build_py = (PROJECT_ROOT / "scripts" / "build_portable.py").read_text(encoding="utf-8")
        # Extract python -c openers from build_portable.py & .bat files and AST-check them
        for m in re.finditer(r'python\.exe\s+-c\s+"([^"]+)"', build_py):
            snippet = m.group(1)
            ast.parse(snippet.replace(";", "\n"))
        for bf in bat_files:
            content = bf.read_text(encoding="utf-8")
            self.assertIn("src.server:app", content, bf.name)
            for m in re.finditer(r'python(?:\.exe)?\s+-c\s+"([^"]+)"', content):
                ast.parse(m.group(1).replace(";", "\n"))

    def test_smart_library_resolution_and_offline_guarantees(self):
        # Strictly offline guarantee in server & frontend
        srv_txt = (PROJECT_ROOT / "src" / "server.py").read_text(encoding="utf-8")
        app_txt = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("api.github.com", srv_txt)
        self.assertNotIn("urllib.request.urlopen", srv_txt)
        self.assertNotIn("api.github.com", app_txt)

        # Synthetic wrapper + unprefixed level folder resolution
        wrapper = self.tmp / "Папка Проекта" / "Archive" / "Inner"
        _build_synthetic_library(wrapper)
        resolved = indexer.resolve_library_root(self.tmp / "Папка Проекта" / "Archive")
        self.assertEqual(resolved["source_root"], wrapper)
        self.assertEqual(len(resolved["levels"]), 1)
        self.assertEqual(resolved["levels"][0][0]["level_id"], "05_intermediate_plus")

    def test_windows_and_mac_release_zips_if_present(self):
        dist = PROJECT_ROOT / "dist"
        win_zip = dist / f"EF_Local_Player_v{config.APP_VERSION}_Win64_Portable.zip"
        mac_zip = dist / f"EF_Local_Player_v{config.APP_VERSION}_Mac_Linux.zip"
        if not win_zip.is_file() or not mac_zip.is_file():
            self.skipTest(f"Release ZIPs for v{config.APP_VERSION} not present in dist/")

        for zp in (win_zip, mac_zip):
            with zipfile.ZipFile(zp) as zf:
                names = zf.namelist()
            self.assertFalse(any("/data/" in n or n.endswith("/data") for n in names), zp.name)
            self.assertFalse(any("/audit/" in n or n.endswith(".db") for n in names), zp.name)
            # Check bat/sh launchers in archive use clean syntax / LF
            with zipfile.ZipFile(zp) as zf:
                for n in names:
                    if n.endswith("setup_and_run.sh"):
                        self.assertNotIn(b"\r\n", zf.read(n), f"{zp.name}:{n} contains CRLF")
                    if n.endswith(("Start_EF_Player.bat", "Start_LAN_Server.bat")):
                        bat_txt = zf.read(n).decode("ascii", errors="strict")
                        self.assertIn("webbrowser.open", bat_txt)

        # Cold-boot extracted portable runtime in a path with space + Cyrillic chars
        ext_root = self.tmp / "EF Тест Портабл"
        with zipfile.ZipFile(win_zip) as zf:
            zf.extractall(ext_root)
        bundle = ext_root / "EF_Local_Player"
        py_exe = bundle / "runtime" / "python.exe"
        self.assertTrue(py_exe.is_file())
        port = _free_port(18930)
        data_dir = self.tmp / "portable_data"
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME") and not k.startswith("EF_")}
        env["EF_DATA_DIR"] = str(data_dir)
        proc = subprocess.Popen(
            [str(py_exe), "-m", "uvicorn", "src.server:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(bundle), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 20.0
            status_obj = None
            while time.time() < deadline:
                try:
                    code, status_obj = _http_get_json(f"http://127.0.0.1:{port}/api/setup/status")
                    if code == 200:
                        break
                except Exception:
                    time.sleep(0.15)
            self.assertIsNotNone(status_obj, "Portable runtime server did not start")
            self.assertEqual(status_obj["version"], config.APP_VERSION)
            self.assertFalse(status_obj["source_valid"])
            self.assertEqual(status_obj["manifest_count"], 0)
            code2, lvls = _http_get_json(f"http://127.0.0.1:{port}/api/levels")
            self.assertEqual((code2, lvls), (200, []))
        finally:
            proc.terminate()
            proc.wait(timeout=5)


class BrowserInputAndPerfTests(unittest.TestCase):
    def setUp(self):
        chrome = _find_browser()
        if not chrome:
            self.skipTest("Chrome/Edge not installed on host")
        self.chrome_exe = chrome
        cache = PROJECT_ROOT / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def _start_synthetic_session(self, name: str, with_audio: bool = False):
        """Boot uvicorn + headless Chrome over a synthetic library with cleanup."""
        src_root = self.tmp / f"lib_{name}"
        _build_synthetic_library(src_root, with_audio=with_audio)
        data_dir = self.tmp / f"data_{name}"
        (data_dir / "manifests").mkdir(parents=True, exist_ok=True)
        audio_list = (
            [
                {"id": "sb_1.1", "book": "sb", "unit_id": "1A", "track_num": "1.1", "file_num": 1, "label": "1.1", "rel_path": "05. Intermediate Plus/Audio/1.01.mp3"},
                {"id": "sb_1.2", "book": "sb", "unit_id": "1A", "track_num": "1.2", "file_num": 1, "label": "1.2", "rel_path": "05. Intermediate Plus/Audio/1.02.mp3"},
            ]
            if with_audio else []
        )
        json_files.write_json(
            data_dir / "manifests" / "05_intermediate_plus.json",
            {
                "level_id": "05_intermediate_plus",
                "display_name": "Intermediate Plus",
                "folder_name": "05. Intermediate Plus",
                "books": {"sb": {"rel_path": "05. Intermediate Plus/Student's Book.pdf", "pages": 4}, "wb": None, "tg": None},
                "units": [{"unit_id": "1A", "title": "Synthetic Unit", "sb_page_start": 1, "sb_page_end": 4, "audio_ids": [a["id"] for a in audio_list], "video_ids": []}],
                "audio": audio_list,
                "video": [],
            },
        )
        json_files.write_json(data_dir / "app_settings.json", {"source_root": str(src_root)})
        env = dict(os.environ, EF_SOURCE_ROOT=str(src_root), EF_DATA_DIR=str(data_dir), EF_STATE_DB=str(data_dir / "state.db"))
        port = _free_port(18960)
        srv = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "src.server:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(PROJECT_ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        state = {"srv": srv, "chrome": None, "cdp": None}

        def _cleanup():
            if state["cdp"]:
                state["cdp"].close()
            if state["chrome"]:
                try:
                    state["chrome"].wait(timeout=3)
                except Exception:
                    state["chrome"].terminate()
                    state["chrome"].wait(timeout=5)
            srv.terminate()
            srv.wait(timeout=5)

        self.addCleanup(_cleanup)

        deadline = time.time() + 15.0
        ready = False
        while time.time() < deadline:
            try:
                if _http_get_json(f"http://127.0.0.1:{port}/api/setup/status")[0] == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.1)
        self.assertTrue(ready, "uvicorn did not become ready")

        t0 = time.perf_counter()
        chrome_proc, cdp = _launch_cdp_browser(self.chrome_exe, f"http://127.0.0.1:{port}/", self.tmp / f"chrome_{name}")
        state["chrome"] = chrome_proc
        state["cdp"] = cdp
        return port, srv, chrome_proc, cdp, t0

    def test_first_render_latency_touch_stylus_and_zoom_peak_memory(self):
        port, srv, chrome_proc, cdp, t0 = self._start_synthetic_session("perf", with_audio=False)

        # 1) Measure FIRST: time until readable page image + enabled drawing tools
        _wait_until(
            cdp,
            "(() => { const img = document.querySelector('#pages img'); return !!(img && img.complete && img.naturalWidth > 0); })()",
            timeout=15.0,
        )
        first_page_ms = (time.perf_counter() - t0) * 1000.0

        _wait_until(
            cdp,
            "(() => { const pen = document.querySelector('#tool-modes button[data-tool=\"pen\"]'); return !!(pen && !pen.disabled && document.querySelector('.page-wrap .annotation-layer')); })()",
            timeout=10.0,
        )
        tools_ready_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(first_page_ms, 8000.0)
        self.assertLess(tools_ready_ms, 10000.0)

        # Activate Pen drawing & verify touch-action: none protects against page scroll
        cdp.eval("document.getElementById('draw-toggle').click(); document.querySelector('#tool-modes button[data-tool=\"pen\"]').click(); true")
        _wait_until(cdp, "document.querySelector('.page-wrap')?.classList.contains('drawing')")
        touch_action = cdp.eval("getComputedStyle(document.querySelector('.page-wrap.drawing .annotation-layer')).touchAction")
        self.assertEqual(touch_action, "none", f"Expected touch-action: none while drawing, got {touch_action!r}")

        box = cdp.eval("(() => { const r = document.querySelector('.page-wrap .annotation-layer').getBoundingClientRect(); return {x: r.left, y: r.top, w: r.width, h: r.height}; })()")
        tx, ty = float(box["x"]) + float(box["w"]) * 0.25, float(box["y"]) + float(box["h"]) * 0.25

        # 2a) Touch input stroke via CDP Input.dispatchTouchEvent
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": tx, "y": ty, "id": 1}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": tx + 30, "y": ty + 18, "id": 1}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": tx + 60, "y": ty + 28, "id": 1}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        cdp.drain(0.25)

        # 2b) Stylus ("pen") input stroke via CDP Input.dispatchMouseEvent with pointerType="pen"
        sx, sy = float(box["x"]) + float(box["w"]) * 0.55, float(box["y"]) + float(box["h"]) * 0.45
        cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": sx, "y": sy, "button": "left", "clickCount": 1, "pointerType": "pen"})
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": sx + 35, "y": sy + 22, "button": "left", "buttons": 1, "pointerType": "pen"})
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": sx + 65, "y": sy + 10, "button": "left", "buttons": 1, "pointerType": "pen"})
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": sx + 65, "y": sy + 10, "button": "left", "clickCount": 1, "pointerType": "pen"})

        # Wait until both touch + stylus strokes exist in SVG and flush to SQLite
        _wait_until(cdp, "document.querySelectorAll('.page-wrap .annotation-layer > g:not(.annotation-compare) path').length === 2")
        saved_strokes = None
        wait_end = time.time() + 5.0
        while time.time() < wait_end:
            _, anno_data = _http_get_json(f"http://127.0.0.1:{port}/api/annotations/05_intermediate_plus/sb/1")
            if len(anno_data.get("strokes", [])) == 2:
                saved_strokes = anno_data["strokes"]
                break
            time.sleep(0.1)
        self.assertIsNotNone(saved_strokes, "Touch + stylus strokes did not persist to SQLite")
        self.assertEqual(len(saved_strokes), 2)

        # 3) Measure SEPARATELY afterwards: Peak memory during multi-step Zoom + page pan
        srv_ps = psutil.Process(srv.pid)
        chrome_ps = psutil.Process(chrome_proc.pid)

        def _rss_tree_mb(proc: psutil.Process) -> float:
            total = proc.memory_info().rss
            for ch in proc.children(recursive=True):
                try:
                    total += ch.memory_info().rss
                except psutil.NoSuchProcess:
                    pass
            return total / (1024.0 * 1024.0)

        base_srv_mb = _rss_tree_mb(srv_ps)
        base_chrome_mb = _rss_tree_mb(chrome_ps)
        peak_srv_mb = base_srv_mb
        peak_chrome_mb = base_chrome_mb

        for _ in range(5):
            cdp.eval("document.getElementById('zoom-in').click(); true")
            time.sleep(0.2)
            peak_srv_mb = max(peak_srv_mb, _rss_tree_mb(srv_ps))
            peak_chrome_mb = max(peak_chrome_mb, _rss_tree_mb(chrome_ps))
        cdp.eval("document.getElementById('next-page').click(); true")
        _wait_until(cdp, "(() => { const img = document.querySelector('#pages img'); return !!(img && img.complete && img.naturalWidth > 0 && Number(document.querySelector('.page-wrap')?.dataset.page) === 2); })()")
        time.sleep(0.3)
        peak_srv_mb = max(peak_srv_mb, _rss_tree_mb(srv_ps))
        peak_chrome_mb = max(peak_chrome_mb, _rss_tree_mb(chrome_ps))
        js_heap_mb = cdp.eval("performance.memory ? (performance.memory.usedJSHeapSize / (1024*1024)) : null")

        cdp.drain(0.2)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed HTTP reqs: {cdp.failed_reqs}")
        self.assertLess(peak_srv_mb, 500.0)
        heap_str = f"{js_heap_mb:.1f} MB" if js_heap_mb is not None else "n/a"
        print(
            f"  [Startup & Perf] first_page={first_page_ms:.0f} ms, tools_ready={tools_ready_ms:.0f} ms | "
            f"zoom_peak_srv={peak_srv_mb:.1f} MB (base {base_srv_mb:.1f} MB), "
            f"zoom_peak_browser={peak_chrome_mb:.1f} MB (base {base_chrome_mb:.1f} MB, js_heap={heap_str})"
        )

    def test_compact_audio_ab_phrase_repeat(self):
        _port, _srv, _chrome, cdp, _t0 = self._start_synthetic_session("ab", with_audio=True)
        _wait_until(cdp, "!!document.querySelector('#tab-audio .audio-card button')")
        cdp.eval("document.querySelector('#tab-audio .audio-card button').click(); true")
        _wait_until(cdp, "!document.getElementById('audio-bar').classList.contains('hidden')")
        try:
            _wait_until(cdp, "Number.isFinite(document.getElementById('ab-audio').duration) && document.getElementById('ab-audio').duration >= 5.0", timeout=5.0)
        except AssertionError:
            dbg = cdp.eval("(() => { const a = document.getElementById('ab-audio'); return {src: a.src, rs: a.readyState, ns: a.networkState, dur: a.duration, err: a.error && {c: a.error.code, m: a.error.message}, status: document.getElementById('viewer-status')?.textContent}; })()")
            raise AssertionError(f"Audio did not load: {dbg}, failed_reqs={cdp.failed_reqs}, js_errors={cdp.js_errors}")

        # Compact layout check inside 360px sidebar (zero overflow, 6 speed btns on 1 row)
        layout = cdp.eval("""(() => {
            const sb = document.getElementById('sidebar').getBoundingClientRect();
            const head = document.getElementById('ab-head');
            const loopBtn = document.getElementById('ab-loop');
            const speeds = Array.from(document.querySelectorAll('#ab-speeds button'));
            const ys = new Set(speeds.map((b) => Math.round(b.getBoundingClientRect().top)));
            return {
                headOverflow: head.scrollWidth > Math.ceil(head.clientWidth) + 1,
                loopRightOk: loopBtn.getBoundingClientRect().right <= Math.ceil(sb.right),
                speedsCount: speeds.length,
                speedsSingleRow: ys.size === 1,
            };
        })()""")
        self.assertFalse(layout["headOverflow"], layout)
        self.assertTrue(layout["loopRightOk"] and layout["speedsCount"] == 6 and layout["speedsSingleRow"], layout)

        # Set A at 1.2s -> Set B at 3.5s -> loops back to A when >= B -> clears cleanly -> resets on track switch
        cdp.eval("document.getElementById('ab-audio').currentTime = 1.2; document.getElementById('ab-loop').click(); true")
        st_a = cdp.eval("({txt: document.getElementById('ab-loop').textContent, cls: document.getElementById('ab-loop').className})")
        self.assertEqual(st_a["txt"], "A 0:01→B", st_a)
        self.assertIn("active-a", st_a["cls"])

        cdp.eval("document.getElementById('ab-audio').currentTime = 3.5; document.getElementById('ab-loop').click(); true")
        st_ab = cdp.eval("({txt: document.getElementById('ab-loop').textContent, pressed: document.getElementById('ab-loop').getAttribute('aria-pressed'), t: document.getElementById('ab-audio').currentTime})")
        self.assertEqual(st_ab["txt"], "0:01–0:03 ✕", st_ab)
        self.assertEqual(st_ab["pressed"], "true")
        self.assertLess(st_ab["t"], 2.0, "Setting B should jump back to A")

        # Simulate reaching B -> timeupdate wraps back to ~1.2s
        cdp.eval("(() => { const a = document.getElementById('ab-audio'); a.currentTime = 4.0; a.dispatchEvent(new Event('timeupdate')); })()")
        t_wrapped = float(cdp.eval("document.getElementById('ab-audio').currentTime"))
        self.assertLess(t_wrapped, 2.0, f"Expected A-B wrap to ~1.2s, got {t_wrapped}")

        # 1-click clear returns to A-B without closing player
        cdp.eval("document.getElementById('ab-loop').click(); true")
        st_clr = cdp.eval("({txt: document.getElementById('ab-loop').textContent, pressed: document.getElementById('ab-loop').getAttribute('aria-pressed'), barHidden: document.getElementById('audio-bar').classList.contains('hidden')})")
        self.assertEqual((st_clr["txt"], st_clr["pressed"], st_clr["barHidden"]), ("A–B", "false", False), st_clr)

        # Verify minimize hides #ab-loop and keeps 36px strip height, then expand back
        cdp.eval("document.getElementById('audio-minimize').click(); true")
        min_st = cdp.eval("({h: Math.round(document.getElementById('audio-bar').getBoundingClientRect().height), loopDisp: getComputedStyle(document.getElementById('ab-loop')).display})")
        self.assertTrue(34 <= min_st["h"] <= 38 and min_st["loopDisp"] == "none", min_st)
        cdp.eval("document.getElementById('audio-minimize').click(); true")

        # Set A-B again then switch to track 1.2 -> must reset A-B state automatically
        cdp.eval("(() => { const a = document.getElementById('ab-audio'); a.currentTime = 1.0; document.getElementById('ab-loop').click(); a.currentTime = 3.0; document.getElementById('ab-loop').click(); document.querySelectorAll('#tab-audio .audio-card .play-btn')[1].click(); })()")
        st_sw = cdp.eval("({txt: document.getElementById('ab-loop').textContent, pressed: document.getElementById('ab-loop').getAttribute('aria-pressed')})")
        self.assertEqual((st_sw["txt"], st_sw["pressed"]), ("A–B", "false"), st_sw)

        cdp.drain(0.2)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed HTTP reqs: {cdp.failed_reqs}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
