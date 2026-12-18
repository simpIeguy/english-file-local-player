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
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path

import psutil
import pymupdf

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src import config, indexer, json_files  # noqa: E402

from browser_support import (
    _find_browser, _free_port, _http_get_json, _launch_cdp_browser, _wait_until,
)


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

        for launcher in (
            PROJECT_ROOT / "setup_and_run.bat",
            PROJECT_ROOT / "scripts" / "lan_launcher.bat",
            PROJECT_ROOT / "scripts" / "build_portable.py",
        ):
            content = launcher.read_text(encoding="utf-8")
            self.assertIn("src.server:app", content, launcher.name)
            snippets = re.findall(r'python(?:\.exe)?"?\s+-c\s+"([^"]+)"', content)
            self.assertGreaterEqual(len(snippets), 2, launcher.name)
            for snippet in snippets:
                tree = ast.parse(snippet, filename=launcher.name)
                for node in tree.body:
                    if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                        if any(isinstance(t, ast.Name) and t.id == "code" for t in node.targets):
                            ast.parse(node.value.value, filename=launcher.name)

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
            self.assertEqual(
                [n.split("/docs/revision/")[-1] for n in names if "/docs/revision/" in n],
                ["CHANGELOG.md"],
            )
            for sheet in ("palette.css", "reader.css"):
                self.assertTrue(any(n.endswith(f"/web/{sheet}") for n in names), sheet)
            for module in ("curtains", "lesson_pointer", "lesson_timer", "video_practice",
                           "level_search", "vocabulary", "lesson_plan", "live_lesson"):
                for ext in ("js", "css"):
                    self.assertTrue(any(n.endswith(f"/web/{module}.{ext}") for n in names), module)
            # Check bat/sh launchers in archive use clean syntax / LF
            with zipfile.ZipFile(zp) as zf:
                for n in names:
                    if n.endswith("setup_and_run.sh"):
                        self.assertNotIn(b"\r\n", zf.read(n), f"{zp.name}:{n} contains CRLF")
                    if n.endswith(("Start_EF_Player.bat", "Start_LAN_Server.bat")):
                        bat_txt = zf.read(n).decode("ascii", errors="strict")
                        self.assertIn("webbrowser.open", bat_txt)

    @unittest.skipUnless(sys.platform == "win32", "Requires Windows x64 Portable runtime")
    def test_windows_portable_cold_boot_if_present(self):
        win_zip = PROJECT_ROOT / "dist" / f"EF_Local_Player_v{config.APP_VERSION}_Win64_Portable.zip"
        if not win_zip.is_file():
            self.skipTest(f"{win_zip.name} not present in dist/")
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
        env.update(EF_HOST="127.0.0.1", EF_PORT=str(port), EF_STATE_DB=str(data_dir / "state.db"))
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

    def _start_synthetic_session(self, name: str, with_audio: bool = False, *, remote=False, video=None):
        """Boot uvicorn + headless Chrome over a synthetic library with cleanup."""
        src_root = self.tmp / f"lib_{name}"
        _build_synthetic_library(src_root, with_audio=with_audio)
        videos = []
        if video:
            for clip_id, transcript in (
                ("first", "Speaker: First synthetic line.\n" * 40),
                ("second", "Speaker: Another synthetic line."),
                ("no_text", "  "),
                ("with_vtt", "Speaker: Timed synthetic line."),
                ("missing_sub", None),
            ):
                rel = f"05. Intermediate Plus/{clip_id}.mp4"
                shutil.copyfile(video, src_root / rel)
                videos.append(dict(id=clip_id, label=clip_id, unit_id="1A",
                                   rel_path=rel, transcript=transcript))
            videos[0]["sub_rel_path"] = videos[1]["rel_path"]
            vtt = src_root / "05. Intermediate Plus/with_vtt.vtt"
            vtt.write_text(
                "WEBVTT\n\n"
                "00:00:00.000 --> 00:00:00.800\nTimed synthetic line.\n\n"
                "00:00:01.000 --> 00:00:03.200\nSecond practice line.\n",
                encoding="utf-8",
            )
            videos[3]["sub_vtt_rel_path"] = "05. Intermediate Plus/with_vtt.vtt"
            videos[3]["sub_rel_path"] = videos[1]["rel_path"]
            videos[4]["sub_rel_path"] = "05. Intermediate Plus/unavailable_sub.mp4"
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
                "video": videos,
            },
        )
        json_files.write_json(data_dir / "app_settings.json", {"source_root": str(src_root)})
        env = dict(os.environ, EF_SOURCE_ROOT=str(src_root), EF_DATA_DIR=str(data_dir), EF_STATE_DB=str(data_dir / "state.db"))
        port = _free_port(18960)
        env.update(EF_HOST="127.0.0.1", EF_PORT=str(port))
        command = [sys.executable, "-m", "uvicorn", "src.server:app", "--host", "127.0.0.1",
                   "--port", str(port), "--log-level", "warning"]
        if remote:
            # Simulate the classroom peer without binding a LAN socket.
            env.update(EF_ADMIN_PIN="123456", EF_ALLOW_REMOTE_SETUP="0")
            command = [sys.executable, "-c", """
import os, uvicorn
from src import server
server.is_local_client = lambda request: False
server.is_lan_mode = lambda: True
server.lan_urls = lambda: []
server.db.create_profile("Class")
uvicorn.run(server.app, host="127.0.0.1", port=int(os.environ["EF_PORT"]), log_level="warning")
"""]
        srv = subprocess.Popen(
            command,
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

    def test_video_transcript_stays_open_during_replay(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg is required to generate the synthetic video fixture")
        clip = self.tmp / "clip.mp4"
        subprocess.run(
            [ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "color=s=160x90:r=15",
             "-t", "5", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)],
            check=True, timeout=20,
        )
        port, _, _, cdp, _ = self._start_synthetic_session("transcript", video=clip)
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        cdp.eval("document.querySelector('[data-tab=video]').click()")
        _wait_until(cdp, "document.querySelectorAll('#tab-video .video-card').length === 5")
        cards = "document.querySelectorAll('#tab-video .video-card')"
        hidden = "document.getElementById('vm-transcript').classList.contains('hidden')"
        playing = "document.getElementById('vm-video').currentTime > 0"
        close = "document.getElementById('vm-close').click()"
        play_first = f"{cards}[0].querySelector('.mini').click()"
        def replay():
            cdp.send("Runtime.evaluate", {"expression": play_first, "userGesture": True})
            _wait_until(cdp, playing)

        replay()
        self.assertTrue(cdp.eval(hidden))
        cdp.eval(close)
        cdp.eval(f"{cards}[0].querySelector('summary').click()")
        self.assertTrue(cdp.eval("document.getElementById('video-modal').classList.contains('hidden')"))
        self.assertTrue(cdp.eval(f"{cards}[0].querySelector('details').open"))

        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            replay()
            self.assertFalse(cdp.eval(hidden))
            position = cdp.eval("""(() => {
                const text = document.getElementById('vm-transcript');
                const a = document.getElementById('vm-video').getBoundingClientRect();
                const b = text.getBoundingClientRect();
                return [b.left >= a.right, b.top >= a.bottom, text.scrollHeight > text.clientHeight];
            })()""")
            self.assertEqual(position, [width == 1280, width == 390, True], f"Layout at {width}px")
            swap = cdp.eval("""(() => {
                const video = document.getElementById('vm-video');
                const button = document.getElementById('vm-subs');
                video.pause();
                video.currentTime = 1.5;
                button.click();
                button.click();
                return button.disabled;
            })()""")
            self.assertTrue(swap)
            _wait_until(cdp, "document.getElementById('vm-video').currentSrc.endsWith('/second.mp4')")
            _wait_until(cdp, "!document.getElementById('vm-subs').disabled")
            self.assertAlmostEqual(cdp.eval("document.getElementById('vm-video').currentTime"), 1.5, delta=0.1)
            self.assertTrue(cdp.eval("document.getElementById('vm-video').paused"))
            self.assertFalse(cdp.eval(hidden))
            cdp.eval(close)

        cdp.eval(f"{cards}[1].querySelector('.mini').click()")
        self.assertTrue(cdp.eval(hidden))
        cdp.eval("document.getElementById('vm-transcript-btn').click()")
        self.assertIn("Another synthetic line", cdp.eval("document.getElementById('vm-transcript').textContent"))
        cdp.eval(close)
        self.assertIn("No transcript available", cdp.eval(f"{cards}[2].textContent"))
        self.assertNotIn("No transcript available", cdp.eval(f"{cards}[0].textContent"))
        cdp.eval(f"{cards}[2].querySelector('.mini').click()")
        self.assertTrue(cdp.eval("document.getElementById('vm-transcript-btn').classList.contains('hidden')"))
        cdp.eval(close)
        url = f"http://127.0.0.1:{port}/api/media/05.%20Intermediate%20Plus/first.mp4"
        request = urllib.request.Request(url, headers={"Range": "bytes=0-31"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.read(), clip.read_bytes()[:32])
        cdp.send("Runtime.evaluate", {
            "expression": f"{cards}[3].querySelector('.mini').click()", "userGesture": True,
        })
        _wait_until(cdp, "document.getElementById('vm-video').currentTime > 0.1")
        before = cdp.eval("""(() => {
            const video = document.getElementById('vm-video');
            video.pause();
            return [video.currentSrc, video.currentTime];
        })()""")
        cdp.eval("document.getElementById('vm-subs').click()")
        _wait_until(cdp, """(() => {
            const track = document.querySelector('#vm-video track')?.track;
            return track?.mode === 'showing' && track.cues?.[0]?.text === 'Timed synthetic line.';
        })()""")
        state = cdp.eval("""(() => {
            const video = document.getElementById('vm-video');
            return [video.currentSrc, video.currentTime, video.paused];
        })()""")
        self.assertTrue(state[2])
        self.assertEqual(state[0], before[0])
        self.assertAlmostEqual(state[1], before[1], delta=0.1)
        cdp.eval("document.getElementById('vm-subs').click()")
        self.assertEqual(cdp.eval("document.querySelector('#vm-video track').track.mode"), "disabled")
        cdp.eval("document.querySelector('#vm-video track').track.mode = 'showing'")
        _wait_until(cdp, "document.getElementById('vm-subs').getAttribute('aria-pressed') === 'true'")
        cdp.eval(close)
        self.assertFalse(cdp.eval("!!document.querySelector('#vm-video track')"))
        cdp.eval(f"{cards}[4].querySelector('.mini').click()")
        _wait_until(cdp, "document.getElementById('vm-video').readyState >= 1")
        cdp.eval("""(() => {
            const video = document.getElementById('vm-video');
            video.pause();
            video.currentTime = 2;
            document.getElementById('vm-subs').click();
        })()""")
        _wait_until(cdp, """document.getElementById('vm-subs-status').textContent.includes('could not load') &&
            !document.getElementById('vm-subs').disabled""")
        self.assertTrue(cdp.eval("document.getElementById('vm-video').currentSrc.endsWith('/missing_sub.mp4')"))
        self.assertAlmostEqual(cdp.eval("document.getElementById('vm-video').currentTime"), 2, delta=0.1)
        cdp.eval(close)
        pin_id = cdp.eval("""(async () => {
            const response = await fetch('/api/pins', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({level_id: '05_intermediate_plus', book: 'sb',
                    page: 1, x: .2, y: .25, media_type: 'video', media_id: 'first', label: 'Fixture'})
            });
            return (await response.json()).id;
        })()""")
        self.assertIsInstance(pin_id, int)
        cdp.eval("location.reload(); true")
        pin = f"document.querySelector('.pin-badge[data-pin-id=\"{pin_id}\"]')"
        _wait_until(cdp, f"!!{pin}")
        cdp.send("Runtime.evaluate", {"expression": f"{pin}.click()", "userGesture": True})
        _wait_until(cdp, playing)

    def test_local_database_controls(self):
        _, _, _, cdp, _ = self._start_synthetic_session("backup")
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        cdp.eval("document.getElementById('setup-btn').click()")
        _wait_until(cdp, "document.querySelector('#setup-db summary').offsetWidth > 0")
        cdp.eval("document.querySelector('#setup-db summary').click()")
        status = "document.getElementById('setup-db-status').textContent"
        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            cdp.eval("document.getElementById('setup-db-check').click()")
            _wait_until(cdp, status + ".includes('JPEG encoder')")
            cdp.eval("document.getElementById('setup-db-backup').click()")
            _wait_until(cdp, status + ".includes('backups/')")
            filename = cdp.eval(status + ".split('backups/').pop()")
            self.assertTrue((self.tmp / "data_backup" / "backups" / filename).is_file())
            self.assertTrue(cdp.eval("""Array.from(document.querySelectorAll('.setup-box, #setup-db, #setup-db-status'))
                .every(node => node.scrollWidth <= node.clientWidth + 1)"""))
        self.assertEqual(len(list((self.tmp / "data_backup" / "backups").glob("*.db"))), 2)
        self.assertEqual(cdp.js_errors, [])

    def test_remote_profile_controls(self):
        port, _, _, cdp, _ = self._start_synthetic_session("profiles", remote=True)
        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            if width == 390:
                cdp.eval("sessionStorage.clear(); location.reload(); true")
                _wait_until(cdp, "document.querySelector('#profiles-admin-pin')?.offsetWidth > 0")
            _wait_until(cdp, "document.querySelectorAll('.profile-row').length === 2")
            self.assertFalse(cdp.eval("!!document.querySelector('.profile-del')"))
            cdp.eval("document.querySelector('#profiles-admin-pin').value='123456'; "
                     "document.querySelector('#profiles-admin-unlock').click(); true")
            _wait_until(cdp, "document.querySelector('.profile-del')?.offsetWidth > 0")
            self.assertTrue(cdp.eval("document.getElementById('setup-db').classList.contains('hidden')"))
            self.assertEqual(cdp.eval("document.querySelectorAll('.profile-del').length"), 1)
            self.assertFalse(cdp.eval("!!document.querySelector('[data-profile-id=default] .profile-del')"))
        cdp.eval("window.confirm = () => true; document.querySelector('.profile-del').click(); true")
        _wait_until(cdp, "document.querySelectorAll('.profile-row').length === 1")
        _, data = _http_get_json(f"http://127.0.0.1:{port}/api/profiles")
        self.assertEqual([p["id"] for p in data["profiles"]], ["default"])

    def test_queued_strokes_and_remote_conflict(self):
        _, _, _, cdp, _ = self._start_synthetic_session("queue", with_audio=False)
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        for width, page in ((1280, 2), (390, 3)):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            result = cdp.eval("""(async (page) => {
                const {PageAnnotations, readLocalDraft} = await import('/static/overlay.js');
                const host = document.body.appendChild(document.createElement('div'));
                host.style.cssText = 'position:fixed;inset:0';
                const a = new PageAnnotations(host, {
                    levelId: '05_intermediate_plus', book: 'sb', page, tool: 'pen'
                });
                await a.load();
                const request = a.request;
                let writes = 0;
                a.request = (...args) => {
                    if (++writes === 4) throw new Error('simulated outage');
                    return request(...args);
                };
                const stroke = x => ({tool:'pen', color:'red', width:2, points:[[x,.2],[x,.4]]});
                function draw(x) {
                    for (const type of ['pointerdown', 'pointermove', 'pointerup']) {
                        a.svg.dispatchEvent(new PointerEvent(type, {
                            pointerType:'pen', clientX:x * innerWidth, clientY:type === 'pointerdown' ? 100 : 200
                        }));
                    }
                    return a.flushSave();
                }
                const server = async () => (await request(a._base())).json();
                await Promise.all([draw(.1), draw(.2)]);
                if (a._pendingPrompt || (await server()).strokes.length !== 2) return 'self-conflict';
                await Promise.all([draw(.3), draw(.35)]);
                const saved = await server();
                const offline = readLocalDraft(a.libraryKey, a.profile, a.levelId, a.book, page);
                if (saved.strokes.length !== 3 || offline?.strokes.length !== 4 ||
                    offline.baseRevision !== saved.revision) return 'incorrect offline draft';
                await request(a._base(), {
                    method:'PUT', headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({strokes:[stroke(.8)], base_revision:saved.revision})
                });
                await Promise.all([draw(.4), draw(.5)]);
                const remote = await server();
                const draft = readLocalDraft(a.libraryKey, a.profile, a.levelId, a.book, page);
                a.destroy();
                host.remove();
                return [writes, a._pendingPrompt?.kind, a._pendingPrompt?.draftStrokes.length,
                        draft?.strokes.length, remote.strokes.length, remote.strokes[0].points[0][0]];
            })(""" + str(page) + ")")
            self.assertEqual(result, [5, "conflict", 6, 6, 1, .8], width)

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
        cdp.eval("if (!document.getElementById('draw-toolbar').offsetWidth) document.getElementById('draw-toggle').click()")
        cdp.eval("document.querySelector('#tool-modes button[data-tool=\"pen\"]').click(); true")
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

    def test_present_audio_and_layout_preferences(self):
        _, _, _, cdp, _ = self._start_synthetic_session("present", with_audio=True)
        _wait_until(cdp, "document.querySelector('#tab-audio .audio-card button') != null")
        cdp.send("Runtime.evaluate", {
            "expression": "document.querySelector('#tab-audio .audio-card button').click()",
            "userGesture": True,
        })
        _wait_until(cdp, "document.getElementById('ab-audio').currentTime > 0")
        cdp.eval("document.getElementById('sidebar-toggle-btn').click()")
        cdp.send("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 720, "deviceScaleFactor": 1, "mobile": False,
        })
        cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "code": "F8", "key": "F8"})
        _wait_until(cdp, "document.getElementById('present-audio').offsetWidth > 0")
        self.assertTrue(cdp.eval("document.getElementById('topbar').scrollWidth <= innerWidth"))
        for enabled, held in (("true", False), ("true", True), ("false", False)):
            cdp.send("Input.dispatchKeyEvent", {
                "type": "keyDown", "code": "KeyR", "key": "к", "autoRepeat": held,
            })
            self.assertTrue(cdp.eval(f"document.getElementById('ab-audio').loop === {enabled}"
                                     f" && document.getElementById('ab-repeat').getAttribute('aria-pressed') === '{enabled}'"))
        cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", "code": "KeyR", "key": "к"})
        for paused in ("true", "false"):
            cdp.send("Runtime.evaluate", {
                "expression": "document.getElementById('present-audio').click()", "userGesture": True,
            })
            _wait_until(cdp, f"document.getElementById('ab-audio').paused === {paused}")
            self.assertTrue(cdp.eval("JSON.parse(localStorage.ef_state_v3).sidebarCollapsed"))
        cdp.eval("document.getElementById('present-toggle').click()")
        # Simulate delivery of the queued play event after leaving Present.
        cdp.eval("document.getElementById('ab-audio').dispatchEvent(new Event('play'))")
        self.assertTrue(cdp.eval("JSON.parse(localStorage.ef_state_v3).sidebarCollapsed"))
        self.assertTrue(cdp.eval("document.getElementById('sidebar').classList.contains('collapsed')"))
        self.assertFalse(cdp.eval("document.body.classList.contains('presenting')"))
        self.assertEqual(cdp.js_errors, [])

    def test_audio_pin_keeps_reader_position_and_space_pauses(self):
        *_, cdp, _ = self._start_synthetic_session("pin_audio", with_audio=True)
        _wait_until(cdp, "!!document.querySelector('#tab-audio .audio-card button')")
        pin_id = cdp.eval("""(async () => (await (await fetch('/api/pins', {
            method:'POST', headers:{'Content-Type':'application/json'},
            body:JSON.stringify({level_id:'05_intermediate_plus', book:'sb', page:1,
                x:.3, y:.25, media_type:'audio', media_id:'sb_1.1', label:'1.1'})
        })).json()).id)()""")
        self.assertIsInstance(pin_id, int)
        cdp.send("Page.reload")
        _wait_until(cdp, f"""!!document.querySelector('.pin-audio[data-pin-id="{pin_id}"]')""")
        cdp.eval(f"""window.badge=document.querySelector('.pin-audio[data-pin-id="{pin_id}"]');
            window.player=document.querySelector('#ab-audio'); player.muted=true;
            if (!document.body.classList.contains('sidebar-collapsed'))
                document.querySelector('#sidebar-toggle-btn').click(); true""")
        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width":width, "height":800, "deviceScaleFactor":1, "mobile":False})
            _wait_until(cdp, """document.querySelector('#viewer').offsetWidth ===
                innerWidth - (innerWidth > 960 ? document.querySelector('#draw-toolbar').offsetWidth : 0)""")
            cdp.eval("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))")
            x, y, w = cdp.eval("""(() => {
                const r=badge.getBoundingClientRect();
                return [r.x+r.width/2,r.y+r.height/2,document.querySelector('#viewer').clientWidth]
            })()""")
            for kind in ("mousePressed", "mouseReleased"):
                cdp.send("Input.dispatchMouseEvent", {"type":kind, "x":x, "y":y,
                         "button":"left", "clickCount":1})
            _wait_until(cdp, "!player.paused && player.currentTime > .1")
            self.assertTrue(cdp.eval("document.body.classList.contains('sidebar-collapsed')"))
            self.assertEqual(cdp.eval("document.querySelector('#viewer').clientWidth"), w)
            self.assertTrue(cdp.eval("document.activeElement === badge"))
            for paused in ("true", "false", "true"):
                for kind in ("keyDown", "keyUp"):
                    cdp.send("Input.dispatchKeyEvent", {"type":kind, "code":"Space",
                             "key":" ", "windowsVirtualKeyCode":32})
                _wait_until(cdp, f"player.paused === {paused}")
            self.assertTrue(cdp.eval("player.currentTime > 0"))
            cdp.eval("""window.restarts = 0;
                player.onemptied = player.onloadstart = () => window.restarts++;
                player.currentTime = 3; true""")
            _wait_until(cdp, "!player.seeking && player.currentTime >= 2.9")
            for kind in ("keyDown", "keyUp"):
                cdp.send("Input.dispatchKeyEvent", {"type":kind, "code":"Enter",
                         "key":"Enter", "windowsVirtualKeyCode":13, "text":"\r" if kind == "keyDown" else ""})
            _wait_until(cdp, "!player.paused && player.currentTime > .1 && player.currentTime < 2")
            self.assertEqual(cdp.eval("window.restarts"), 0)
            cdp.eval("player.pause()")
        self.assertEqual(cdp.js_errors, [])

    def test_audio_focus_keeps_arrows_on_player(self):
        *_, cdp, _t0 = self._start_synthetic_session("focus", with_audio=True)
        _wait_until(cdp, "!!document.querySelector('#tab-audio .audio-card button')")
        cdp.eval("window.player = document.querySelector('#ab-audio'); player.muted = true")
        cdp.send("Runtime.evaluate", {"expression": "document.querySelector('#tab-audio .audio-card button').click()",
                                      "userGesture": True})
        _wait_until(cdp, "player.duration > 4 && !player.paused")
        cdp.eval("player.pause(); player.currentTime = 1; player.focus()")
        self.assertTrue(cdp.eval("document.activeElement === player"))
        def arrow(key, code):
            for event in ("keyDown", "keyUp"):
                cdp.send("Input.dispatchKeyEvent", {"type": event, "key": key, "code": key, "windowsVirtualKeyCode": code})
        page = "document.querySelector('#pages .page-wrap').dataset.page"
        arrow("ArrowRight", 39)
        _wait_until(cdp, "player.currentTime > 1")
        self.assertEqual(cdp.eval(page), "1")
        arrow("ArrowLeft", 37)
        _wait_until(cdp, "player.currentTime <= 1.01")
        cdp.eval("player.blur()")
        arrow("ArrowRight", 39)
        _wait_until(cdp, page + " === '2'")
        self.assertEqual(cdp.js_errors, [])
        self.assertEqual(cdp.failed_reqs, [])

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

        # The player belongs to the sidebar and never consumes the book's height.
        layout = cdp.eval("""(() => {
            const bar = document.getElementById('audio-bar').getBoundingClientRect();
            const side = document.getElementById('sidebar').getBoundingClientRect();
            const head = document.getElementById('ab-head');
            const loopBtn = document.getElementById('ab-loop');
            const speeds = Array.from(document.querySelectorAll('#ab-speeds button'));
            const ys = new Set(speeds.map((b) => Math.round(b.getBoundingClientRect().top)));
            return {
                headOverflow: head.scrollWidth > Math.ceil(head.clientWidth) + 1,
                loopRightOk: loopBtn.getBoundingClientRect().right <= Math.ceil(bar.right),
                docked: bar.width > 0 && bar.left >= side.left && bar.right <= side.right &&
                        bar.bottom <= side.bottom && bar.top > side.top,
                speedsCount: speeds.length,
                speedsSingleRow: ys.size === 1,
            };
        })()""")
        self.assertFalse(layout["headOverflow"], layout)
        self.assertTrue(layout["docked"], layout)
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

    def test_video_practice_size(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg is required to generate the synthetic video fixture")
        clip = self.tmp / "layout.mp4"
        subprocess.run([ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=s=320x180:r=15", "-t", "20", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(clip)], check=True, timeout=20)
        _, _, _, c, _ = self._start_synthetic_session("practice-size", video=clip)
        _wait_until(c, "document.querySelector('#pages img')?.naturalWidth > 0")
        c.eval("document.querySelector('[data-tab=video]').click()")
        _wait_until(c, "document.querySelectorAll('#tab-video .video-card').length === 5")
        c.send("Runtime.evaluate", {"userGesture": True, "expression":
            "document.querySelectorAll('#tab-video .video-card')[2].querySelector('.mini').click()"})
        _wait_until(c, "document.querySelector('#vm-video').currentTime > 0")
        measure = """(() => {
            const box = document.querySelector('#video-modal .modal-box');
            const v = document.querySelector('#vm-video');
            return {height:v.getBoundingClientRect().height, box:box.offsetHeight,
                    overflow:box.scrollHeight - box.clientHeight, paused:v.paused};
        })()"""
        toggle = "document.querySelector('#vm-practice-btn').click()"
        for w, h in ((1280, 720), (1920, 1080), (1024, 540), (390, 720)):
            c.send("Emulation.setDeviceMetricsOverride", dict(
                width=w, height=h, deviceScaleFactor=1, mobile=False))
            before = c.eval(measure)
            c.eval(toggle)
            after = c.eval(measure)
            print(f"[Practice] {w}x{h}: {before['height']} -> {after['height']}")
            self.assertFalse(after["paused"])
            self.assertLessEqual(after["overflow"], 1)
            if after["height"] < before["height"] - 1:
                self.assertGreaterEqual(after["box"], h * 0.96 - 1)
            c.eval(toggle)
            self.assertAlmostEqual(c.eval(measure)["height"], before["height"], delta=1)
        # A long transcript stacks under the picture on short landscape screens.
        c.eval("document.querySelector('#vm-close').click()")
        c.eval("document.querySelector('#tab-video .video-card .mini').click()")
        _wait_until(c, "document.querySelector('#vm-video').readyState >= 1")
        c.eval("document.querySelector('#vm-transcript-btn').click()")
        c.eval(toggle)
        for w, h in ((1280, 720), (640, 360)):
            c.send("Emulation.setDeviceMetricsOverride", dict(
                width=w, height=h, deviceScaleFactor=1, mobile=False))
            self.assertGreaterEqual(c.eval(measure)["height"], h * 0.3)
            self.assertTrue(c.eval("""(() => {
                const transcript = document.querySelector('#vm-transcript').getBoundingClientRect();
                const practice = document.querySelector('#vm-practice').getBoundingClientRect();
                const video = document.querySelector('#vm-video').getBoundingClientRect();
                return transcript.height > 0 && practice.height > 0 &&
                       Math.max(video.bottom, transcript.bottom) <= practice.top + 1;
            })()"""))
        self.assertFalse(c.js_errors)
        self.assertFalse(c.failed_reqs)

    def test_video_practice_modes_and_layout(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg is required to generate the synthetic video fixture")
        clip = self.tmp / "practice_clip.mp4"
        subprocess.run(
            [ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "color=s=160x90:r=15",
             "-t", "5", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)],
            check=True, timeout=20,
        )
        _, _, _, cdp, _ = self._start_synthetic_session("practice", video=clip)
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        cdp.eval("document.querySelector('[data-tab=video]').click()")
        _wait_until(cdp, "document.querySelectorAll('#tab-video .video-card').length === 5")

        cdp.send("Runtime.evaluate", {
            "expression": "document.querySelectorAll('#tab-video .video-card')[3].querySelector('.mini').click()",
            "userGesture": True,
        })
        _wait_until(cdp, "document.getElementById('vm-video').readyState >= 1")
        cdp.eval("document.getElementById('vm-video').pause(); true")

        # Open Practice bar via click -> track stays hidden (not showing) and 2 cues load
        cdp.eval("document.getElementById('vm-practice-btn').click(); true")
        _wait_until(cdp, """(() => {
            const host = document.getElementById('vm-practice');
            const cueBtn = host?.querySelector('.vp-btn-cues');
            const track = document.querySelector('#vm-video track')?.track;
            return host && !host.classList.contains('hidden')
                && track?.mode === 'hidden'
                && !host.querySelector('.vp-cue-group')?.classList.contains('hidden')
                && cueBtn?.textContent === 'Cues (2)';
        })()""", timeout=5.0)
        self.assertEqual(cdp.eval("document.getElementById('vm-practice-btn').getAttribute('aria-expanded')"), "true")

        # Desktop (1280px) and narrow (390px) layout fit without horizontal overflow
        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            layout = cdp.eval("""(() => {
                const host = document.getElementById('vm-practice');
                const box = document.querySelector('#video-modal .modal-box');
                const hr = host.getBoundingClientRect();
                const br = box.getBoundingClientRect();
                return {
                    hostH: hr.height,
                    hostOverflow: host.scrollWidth > Math.ceil(host.clientWidth) + 1,
                    boxOverflow: box.scrollWidth > Math.ceil(box.clientWidth) + 1,
                    fitsViewport: hr.right <= window.innerWidth + 1 && br.right <= window.innerWidth + 1,
                };
            })()""")
            self.assertGreater(layout["hostH"], 0, f"Width {width}: {layout}")
            self.assertFalse(layout["hostOverflow"], f"Width {width}: {layout}")
            self.assertFalse(layout["boxOverflow"], f"Width {width}: {layout}")
            self.assertTrue(layout["fitsViewport"], f"Width {width}: {layout}")

        cdp.send("Emulation.setDeviceMetricsOverride", {
            "width": 1280, "height": 720, "deviceScaleFactor": 1, "mobile": False,
        })

        # Expand cues and click cue 2 -> seeks to >= 1.0s, plays, marks cue 2 active
        cdp.eval("document.querySelector('#vm-practice .vp-btn-cues').click(); true")
        _wait_until(cdp, "document.querySelectorAll('#vm-practice .vp-cue').length === 2")
        cdp.send("Runtime.evaluate", {
            "expression": "document.querySelector('#vm-practice .vp-cue[data-cue-index=\"1\"]').click(); true",
            "userGesture": True,
        })
        _wait_until(cdp, """(() => {
            const v = document.getElementById('vm-video');
            const row = document.querySelector('#vm-practice .vp-cue[data-cue-index="1"]');
            return v.currentTime >= 1.0 && !v.paused
                && row?.classList.contains('is-active')
                && row?.getAttribute('aria-current') === 'true';
        })()""", timeout=5.0)
        cdp.eval("document.getElementById('vm-video').pause(); true")

        # Listening mode: words masked, Reveal uncovers active cue, Reveal All uncovers all
        cdp.eval("""(() => {
            const btns = Array.from(document.querySelectorAll('#vm-practice .vp-cue-group button'));
            btns.find(b => b.textContent === 'Listening').click();
        })()""")
        _wait_until(cdp, """(() => {
            const card = document.querySelector('#vm-practice .vp-cue-card');
            const txt = card?.querySelector('.vp-cue-card-text')?.textContent || '';
            return card && !card.classList.contains('hidden') && txt.includes('•') && !txt.includes('Second practice');
        })()""")
        cdp.eval("""(() => {
            const btns = Array.from(document.querySelectorAll('#vm-practice .vp-cue-card-actions button'));
            btns.find(b => b.textContent === 'Reveal').click();
        })()""")
        self.assertEqual(
            cdp.eval("document.querySelector('#vm-practice .vp-cue-card-text').textContent"),
            "Second practice line.",
        )
        cdp.eval("""(() => {
            const btns = Array.from(document.querySelectorAll('#vm-practice .vp-cue-card-actions button'));
            btns.find(b => b.textContent === 'Hide').click();
            btns.find(b => b.textContent === 'Reveal All').click();
        })()""")
        cue_texts = cdp.eval("Array.from(document.querySelectorAll('#vm-practice .vp-cue-text')).map(el => el.textContent)")
        self.assertEqual(cue_texts, ["Timed synthetic line.", "Second practice line."])

        # Repeat Cue mode: wraps back to cue 1 start when reaching/exceeding cue 1 end
        cdp.eval("""(() => {
            const v = document.getElementById('vm-video');
            v.pause();
            v.currentTime = 0.2;
            const btns = Array.from(document.querySelectorAll('#vm-practice .vp-cue-group button'));
            btns.find(b => b.textContent === 'Repeat Cue').click();
        })()""")
        self.assertEqual(cdp.eval("document.querySelector('#vm-practice .vp-status').textContent"), "Repeating cue 1/2")
        cdp.eval("""(() => {
            const v = document.getElementById('vm-video');
            v.currentTime = 0.9;
            v.dispatchEvent(new Event('timeupdate'));
        })()""")
        _wait_until(cdp, "document.getElementById('vm-video').currentTime < 0.8", timeout=3.0)

        # A-B loop: Set A at 1.0s, Set B at 2.5s -> wraps back to ~1.0s when >= 2.5s
        cdp.eval("""(() => {
            const v = document.getElementById('vm-video');
            const btns = Array.from(document.querySelectorAll('#vm-practice .vp-ab-group button'));
            v.currentTime = 1.0;
            btns.find(b => b.textContent === 'Set A').click();
            v.currentTime = 2.5;
            btns.find(b => b.textContent === 'Set B').click();
        })()""")
        ab_state = cdp.eval("""(() => {
            const btns = Array.from(document.querySelectorAll('#vm-practice .vp-ab-group button'));
            const loopBtn = btns.find(b => b.textContent === 'A–B Loop');
            return {
                pressed: loopBtn?.getAttribute('aria-pressed'),
                readout: document.querySelector('#vm-practice .vp-readout')?.textContent,
                t: document.getElementById('vm-video').currentTime,
            };
        })()""")
        self.assertEqual(ab_state["pressed"], "true", ab_state)
        self.assertTrue(cdp.eval("""(() => {
            const buttons = Array.from(document.querySelectorAll('#vm-practice .vp-ab-group button'));
            document.getElementById('vm-video').currentTime = 2.4;
            buttons.find(b => b.textContent === 'Set B').click();
            return buttons.some(b => b.getAttribute('aria-pressed') === 'true');
        })()"""))
        self.assertEqual(ab_state["readout"], "A 0:01 · B 0:02", ab_state)
        self.assertLess(ab_state["t"], 1.5, ab_state)
        cdp.eval("""(() => {
            const v = document.getElementById('vm-video');
            v.currentTime = 2.6;
            v.dispatchEvent(new Event('timeupdate'));
        })()""")
        _wait_until(cdp, "document.getElementById('vm-video').currentTime < 1.5", timeout=3.0)

        # Shadowing mode: plays cue 1, auto-pauses at cue 1 end (0.8s), then advances to cue 2
        cdp.eval("document.getElementById('vm-video').currentTime = 0.4; true")
        cdp.send("Runtime.evaluate", {
            "expression": """(() => {
                const btns = Array.from(document.querySelectorAll('#vm-practice .vp-cue-group button'));
                btns.find(b => b.textContent === 'Shadowing').click();
            })()""",
            "userGesture": True,
        })
        _wait_until(
            cdp,
            "document.querySelector('#vm-practice .vp-status')?.textContent.startsWith('Shadowing: repeat') && document.getElementById('vm-video').paused",
            timeout=5.0,
        )
        _wait_until(
            cdp,
            "document.querySelector('#vm-practice .vp-status')?.textContent === 'Shadowing cue 2/2' && document.getElementById('vm-video').currentTime >= 1.0 && !document.getElementById('vm-video').paused",
            timeout=5.0,
        )

        # Close modal while shadowing is running -> stays closed and does not resume
        cdp.eval("document.getElementById('vm-close').click(); true")
        cdp.drain(0.5)
        closed_state = cdp.eval("""(() => {
            const modal = document.getElementById('video-modal');
            const host = document.getElementById('vm-practice');
            const v = document.getElementById('vm-video');
            return {
                modalHidden: modal.classList.contains('hidden'),
                hostHidden: host.classList.contains('hidden'),
                hostChildren: host.childElementCount,
                paused: v.paused,
                t: v.currentTime,
            };
        })()""")
        self.assertEqual(
            closed_state,
            {"modalHidden": True, "hostHidden": True, "hostChildren": 0, "paused": True, "t": 0},
            closed_state,
        )

        cdp.drain(0.2)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed HTTP reqs: {cdp.failed_reqs}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
