"""Browser measurement & regression tests for Split-View relayout and book_text.js."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import pymupdf

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src import json_files  # noqa: E402

from browser_support import (
    _find_browser, _free_port, _http_get_json, _launch_cdp_browser, _wait_until,
)


def _build_split_library(root: Path) -> None:
    lvl_dir = root / "05. Intermediate Plus"
    lvl_dir.mkdir(parents=True, exist_ok=True)
    for fname, title in (
        ("Student's Book.pdf", "SB"),
        ("Workbook.pdf", "WB"),
        ("Teacher's Guide.pdf", "TG"),
    ):
        with pymupdf.open() as doc:
            for pno in range(1, 5):
                page = doc.new_page(width=595, height=842)
                page.insert_text((72, 90), f"{title} Page {pno}", fontname="hebo", fontsize=22)
                page.insert_text((72, 140), f"Line A {pno}", fontname="helv", fontsize=14)
                page.insert_text((72, 175), f"Line B {pno}", fontname="helv", fontsize=14)
            doc.save(lvl_dir / fname)


def _prepare_library(src_root, data_dir):
    _build_split_library(src_root)
    (data_dir / "manifests").mkdir(parents=True, exist_ok=True)
    json_files.write_json(
        data_dir / "manifests" / "05_intermediate_plus.json",
        {
            "level_id": "05_intermediate_plus",
            "display_name": "Intermediate Plus",
            "folder_name": "05. Intermediate Plus",
            "books": {
                "sb": {"rel_path": "05. Intermediate Plus/Student's Book.pdf", "pages": 4},
                "wb": {"rel_path": "05. Intermediate Plus/Workbook.pdf", "pages": 4},
                "tg": {"rel_path": "05. Intermediate Plus/Teacher's Guide.pdf", "pages": 4},
            },
            "units": [
                {
                    "unit_id": "1A",
                    "title": "Synthetic Unit",
                    "sb_page_start": 1,
                    "sb_page_end": 4,
                    "wb_page_start": 1,
                    "audio_ids": [],
                    "video_ids": [],
                }
            ],
            "audio": [],
            "video": [],
        },
    )


class SplitRelayoutTests(unittest.TestCase):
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

    def _start_session(self, *, classroom=False, prepare=_prepare_library):
        src_root = self.tmp / "lib"
        data_dir = self.tmp / "data"
        prepare(src_root, data_dir)
        json_files.write_json(data_dir / "app_settings.json", {"source_root": str(src_root)})
        port = _free_port(19110)
        env = dict(
            os.environ,
            EF_SOURCE_ROOT=str(src_root),
            EF_DATA_DIR=str(data_dir),
            EF_STATE_DB=str(data_dir / "state.db"),
            EF_HOST="127.0.0.1",
            EF_PORT=str(port),
        )
        command = [sys.executable, "-m", "uvicorn", "src.server:app", "--host", "127.0.0.1",
                   "--port", str(port), "--log-level", "warning"]
        if classroom:
            # Simulate the student in a second browser without opening a LAN socket.
            command = [sys.executable, "-c", """
import os, uvicorn
from src import server
server.is_lan_mode = lambda: True
server.lan_urls = lambda: []
server.is_local_client = lambda request: not request.headers.get("X-Test-Student")
uvicorn.run(server.app, host="127.0.0.1", port=int(os.environ["EF_PORT"]), log_level="warning")
"""]
        srv = subprocess.Popen(
            command,
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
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
        while time.time() < deadline:
            try:
                if _http_get_json(f"http://127.0.0.1:{port}/api/setup/status")[0] == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise AssertionError("uvicorn did not become ready")

        chrome_proc, cdp = _launch_cdp_browser(
            self.chrome_exe, f"http://127.0.0.1:{port}/", self.tmp / "chrome"
        )
        state["chrome"] = chrome_proc
        state["cdp"] = cdp
        return cdp

    def test_split_jump_keeps_reference_and_back(self):
        def beginner(root, data):
            # Real shipped Beginner pin and offsets, blank synthetic PDFs.
            folder = root / "01. Beginner"
            folder.mkdir(parents=True)
            books = {}
            for book, pages in (("sb", 138), ("tg", 8), ("wb", 8)):
                with pymupdf.open() as pdf:
                    for _ in range(pages):
                        pdf.new_page()
                    path = folder / (book + ".pdf")
                    pdf.save(path)
                books[book] = dict(rel_path=path.relative_to(root).as_posix(), pages=pages)
            (data / "manifests").mkdir(parents=True)
            json_files.write_json(data / "manifests/01_beginner.json", dict(
                level_id="01_beginner", display_name="Beginner", folder_name=folder.name,
                books=books, audio=[], video=[], units=[dict(
                    unit_id="7B", title="Fixture", sb_page_start=45, sb_page_end=46,
                    tg_page_start=2, wb_page_start=2, audio_ids=[], video_ids=[])]))

        c = self._start_session(prepare=beginner)
        _wait_until(c, "document.querySelector('#profiles-close')?.offsetWidth > 0")
        c.eval("window.q = s => document.querySelector(s)")
        c.eval("q('#profiles-close').click()")
        _wait_until(c, "q('#pages img')?.naturalWidth > 0")
        c.eval("q('#split-toggle').click()")
        c.eval("q('#page-input').value=44; q('#page-input').dispatchEvent(new Event('change'))")
        pin = "q('#pages .pin-jump')"
        for width, book in ((1280, "tg"), (390, "wb")):
            c.send("Emulation.setDeviceMetricsOverride", dict(
                width=width, height=800, deviceScaleFactor=1, mobile=False))
            c.eval(f"""q('#split-book [data-book={book}]').click();
                q('#split-page').value=5; q('#split-page').dispatchEvent(new Event('change'))""")
            reference = (f"q('#split-book [data-book={book}].active') && "
                         "q('#split-page').value==='5' && q('#split-auto.active')")
            _wait_until(c, f"{reference} && {pin}?.textContent.includes('104')")
            _wait_until(c, "q('#pages img')?.naturalWidth > 0 && !q('#pages .curtains-layer.is-loading')")
            if width == 1280:
                pos = c.eval(f"""(() => {{
                    const pin = {pin};
                    pin.scrollIntoView({{block:'center', inline:'center'}});
                    const r = pin.getBoundingClientRect();
                    return {{x:r.left+r.width/2, y:r.top+r.height/2}};
                }})()""")
                for event in ("mousePressed", "mouseReleased"):
                    c.send("Input.dispatchMouseEvent", dict(type=event, button="left", clickCount=1, **pos))
            else:
                c.eval(f"{pin}.click()")
            self.assertEqual(c.eval("q('#page-input').value"), "104")
            _wait_until(c, "q('#pages img')?.naturalWidth > 0 && document.querySelectorAll('#pages .pin-audio').length === 4")
            self.assertTrue(c.eval(f"!!({reference})"))
            _wait_until(c, "q('#back-btn:not(.hidden)')?.textContent.includes('44')")
            c.eval("q('#back-btn').click()")
            _wait_until(c, f"q('#page-input').value==='44' && {pin} && !!({reference})")
        c.eval(f"{pin}.dispatchEvent(new MouseEvent('click', {{ctrlKey:true}}))")
        _wait_until(c, "q('#split-book [data-book=sb].active') && q('#split-page').value==='104'")
        self.assertEqual(c.eval("q('#page-input').value"), "44")
        self.assertFalse(c.js_errors)
        self.assertFalse(c.failed_reqs)

    def test_live_classroom_two_browsers(self):
        teacher = self._start_session(classroom=True)
        _wait_until(teacher, "document.querySelector('#profiles-modal:not(.hidden) #profiles-close')?.offsetWidth > 0")
        teacher.eval("document.querySelector('#profiles-close').click()")
        proc, student = _launch_cdp_browser(self.chrome_exe, "about:blank", self.tmp / "student")
        self.addCleanup(proc.wait, timeout=8)
        self.addCleanup(student.close)
        student.send("Network.enable")
        student.send("Network.setExtraHTTPHeaders", {"headers": {"X-Test-Student": "yes"}})
        student.send("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 720, "deviceScaleFactor": 1, "mobile": False,
        })
        student.send("Page.navigate", {"url": teacher.eval("location.href")})
        _wait_until(student, "document.querySelector('#profiles-modal:not(.hidden) #profiles-close')?.offsetWidth > 0")
        student.eval("document.querySelector('#profiles-close').click()")
        self.assertEqual(student.eval("document.querySelector('#live-btn').textContent"), "Follow")
        self.assertFalse(student.eval("!!document.querySelector('#plan-btn').offsetWidth"))
        student.eval("document.querySelector('#live-btn').click()")
        _wait_until(student, "document.querySelector('.ll-empty').offsetWidth > 0")
        self.assertTrue(teacher.eval("""(async () => (await fetch('/api/curtains/05_intermediate_plus/sb/1', {
            method:'PUT', headers:{'Content-Type':'application/json'},
            body: JSON.stringify({items:[{x:0.1,y:0.1,w:0.4,h:0.2,open:false}],base_revision:0})
        })).ok)()"""))
        teacher.eval("document.querySelector('#live-btn').click()")
        _wait_until(student, "document.querySelector('.ll-curtain')?.offsetWidth > 0")
        self.assertTrue(student.eval("""(() => {
            const page = document.querySelector('.ll-page-img').getBoundingClientRect();
            const mask = document.querySelector('.ll-curtain').getBoundingClientRect();
            return page.right <= innerWidth && Math.abs(mask.width / page.width - 0.4) < 0.01;
        })()"""))
        teacher.eval("document.querySelector('#next-page').click()")
        _wait_until(student, "document.querySelector('.ll-page-img').currentSrc.includes('/page/2?')")
        self.assertFalse(student.eval("!!document.querySelector('.ll-curtain')"))
        self.assertEqual(student.eval("document.querySelector('#pages .page-wrap').dataset.page"), "1")
        teacher.eval("document.querySelector('#book-toggle [data-book=tg]').click()")
        _wait_until(student, "document.querySelector('.ll-empty').offsetWidth > 0")
        self.assertEqual(teacher.eval("document.querySelector('#live-btn').getAttribute('aria-pressed')"), "false")
        student.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape"})
        self.assertTrue(student.eval("document.querySelector('#live-modal').classList.contains('hidden')"))
        for browser in (teacher, student):
            self.assertEqual(browser.js_errors, [])
            self.assertEqual(browser.failed_reqs, [])

    def test_plan_navigation_and_question(self):
        cdp = self._start_session()
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            cdp.eval("document.querySelector('#plan-btn').click()")
            _wait_until(cdp, "document.querySelector('.lp-controls')?.offsetWidth > 0")
            if width == 1280:
                cdp.eval("document.querySelector('.lp-controls .primary').click()")
                _wait_until(cdp, "document.querySelector('.lp-go') && !document.querySelector('.lp-act-del').disabled")
                cdp.eval("""(() => {
                    document.querySelector('.lp-controls .lp-btn[aria-expanded]').click();
                    const fields = document.querySelectorAll('.lp-textarea');
                    fields[0].value = 'Test prompt';
                    fields[1].value = 'Test answer';
                    document.querySelector('.lp-qform').requestSubmit();
                })()""")
            _wait_until(cdp, "document.querySelector('.lp-reveal-btn')?.offsetWidth > 0")
            self.assertTrue(cdp.eval("document.querySelector('.lp-answer').hidden || !document.querySelector('.lp-answer').offsetWidth"))
            cdp.eval("document.querySelector('.lp-reveal-btn').click()")
            self.assertEqual(cdp.eval("document.querySelector('.lp-answer').innerText"), "Test answer")
            self.assertTrue(cdp.eval("Array.from(document.querySelectorAll('.lp-list,.lp-box')).every(x=>x.scrollWidth<=x.clientWidth+1)"))
            cdp.eval("document.querySelector('.lp-go').click()")
            _wait_until(cdp, "document.querySelector('#pages .page-wrap').dataset.page === '1'")
            cdp.eval("document.querySelector('#next-page').click()")
            _wait_until(cdp, "document.querySelector('#pages .page-wrap').dataset.page === '2'")
        self.assertEqual(cdp.js_errors, [])
        self.assertEqual(cdp.failed_reqs, [])

    def test_zoom_input_and_fullscreen_failure(self):
        cdp = self._start_session()
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        zoom = "document.getElementById('zoom-value')"
        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            if width == 390:
                _wait_until(cdp, "!!document.querySelector('#topbar-extra #zoom-value')")
                cdp.eval("document.querySelector('#topbar-more').click()")
            _wait_until(cdp, "document.querySelector('#zoom-value').offsetWidth > 0")
            for value, key in (("213", "Enter"), ("350", "Escape"), ("401", "blur")):
                pos = cdp.eval(f"""(() => {{
                    const r = {zoom}.getBoundingClientRect();
                    return {{x:r.left+r.width/2, y:r.top+r.height/2}};
                }})()""")
                for event in ("mousePressed", "mouseReleased"):
                    cdp.send("Input.dispatchMouseEvent", dict(type=event, button="left", clickCount=1, **pos))
                _wait_until(cdp, f"document.activeElement === {zoom}")
                cdp.send("Input.insertText", {"text": value})
                if key == "blur":
                    cdp.eval(f"{zoom}.blur()")
                else:
                    cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": key, "code": key})
                self.assertEqual(cdp.eval(f"{zoom}.textContent"), "213%", (width, key))
            cdp.eval("document.getElementById('zoom-fit').click()")
            self.assertEqual(cdp.eval(f"{zoom}.textContent"), "100%")
            cdp.eval("""document.documentElement.requestFullscreen = () => Promise.reject(new Error('blocked'));
                        document.getElementById('fs-btn').click()""")
            _wait_until(cdp, "document.getElementById('viewer-status').textContent.includes('Fullscreen')")
            self.assertFalse(cdp.eval("document.getElementById('fs-btn').classList.contains('active')"))
        self.assertEqual(cdp.js_errors, [])

    def test_quick_fit_and_page_turn_skip_old_page_downscale(self):
        cdp = self._start_session()
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        cdp.eval("""for (let i = 0; i < 4; i++) document.getElementById('zoom-in').click()""")
        _wait_until(cdp, """(() => {
            const img = document.querySelector('#pages img');
            return img.complete && img.naturalWidth && img.currentSrc.includes('scale=2.8');
        })()""")
        cdp.eval("""(() => {
            const previous = document.querySelector('#pages img');
            window.oldPageChanges = [];
            new MutationObserver(records => window.oldPageChanges.push(...records.map(r => r.attributeName)))
                .observe(previous, {attributes: true, attributeFilter: ['src']});
            document.getElementById('zoom-fit').click();
            document.getElementById('next-page').click();
        })()""")
        _wait_until(cdp, """(() => {
            const img = document.querySelector('#pages img');
            return img.complete && img.naturalWidth && img.currentSrc.includes('/page/2?scale=2&');
        })()""")
        self.assertEqual(cdp.eval("window.oldPageChanges"), [])
        self.assertEqual(cdp.js_errors, [])

    def test_adjacent_page_prefetch_avoids_second_transfer(self):
        cdp = self._start_session()
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        transfers = """performance.getEntriesByType('resource').filter(entry =>
            new URL(entry.name).pathname.endsWith('/books/sb/page/2') &&
            entry.transferSize > 0).length"""
        _wait_until(cdp, transfers + " >= 1", timeout=4)
        self.assertEqual(cdp.eval("document.querySelector('#pages .page-wrap').dataset.page"), "1")
        cdp.eval("document.getElementById('next-page').click()")
        _wait_until(cdp, """(() => {
            const img = document.querySelector('#pages img');
            return img.complete && img.naturalWidth && img.currentSrc.includes('/books/sb/page/2?');
        })()""")
        self.assertEqual(cdp.eval(transfers), 1)
        self.assertEqual(cdp.js_errors, [])
        self.assertEqual(cdp.failed_reqs, [])

    def test_split_relayout_counts_and_modes(self):
        cdp = self._start_session()
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")

        # Install lightweight spies on zoom readouts, setProperty('--page-w'), and measureText (positionLines).
        cdp.eval("""(() => {
            const c = window.__relayoutCounters = {
                relayoutCalls: 0,
                relayoutSplitCalls: 0,
                mainScaleWrites: 0,
                splitScaleWrites: 0,
                textPosCalls: 0,
                roLoops: 0,
                reset() {
                    this.relayoutCalls = 0;
                    this.relayoutSplitCalls = 0;
                    this.mainScaleWrites = 0;
                    this.splitScaleWrites = 0;
                    this.textPosCalls = 0;
                }
            };
            window.addEventListener('error', (e) => {
                if (String(e.message || '').includes('ResizeObserver')) c.roLoops++;
            });
            const tcDesc = Object.getOwnPropertyDescriptor(Node.prototype, 'textContent');
            for (const [id, key] of [['zoom-value', 'relayoutCalls'], ['split-zoom-value', 'relayoutSplitCalls']]) {
                const node = document.getElementById(id);
                Object.defineProperty(node, 'textContent', {
                    configurable: true,
                    get() { return tcDesc.get.call(this); },
                    set(v) { c[key]++; return tcDesc.set.call(this, v); }
                });
            }
            const origMeasureText = CanvasRenderingContext2D.prototype.measureText;
            CanvasRenderingContext2D.prototype.measureText = function(text) {
                c.textPosCalls++;
                return origMeasureText.call(this, text);
            };
            const origSetProp = CSSStyleDeclaration.prototype.setProperty;
            CSSStyleDeclaration.prototype.setProperty = function(prop, val, prio) {
                if (prop === '--page-w') {
                    for (const w of document.querySelectorAll('#pages .page-wrap')) {
                        if (w.style === this) c.mainScaleWrites++;
                    }
                    for (const w of document.querySelectorAll('#split-pages .page-wrap')) {
                        if (w.style === this) c.splitScaleWrites++;
                    }
                }
                return origSetProp.call(this, prop, val, prio);
            };
            window.__watchWraps = () => {};
        })()""")

        # Open Split-View and enable text layer so book_text.js:positionLines is active
        cdp.eval("document.getElementById('split-toggle').click(); true")
        try:
            _wait_until(cdp, "document.querySelector('#split-pages img')?.naturalWidth > 0", timeout=8.0)
        except AssertionError as exc:
            dbg = cdp.eval("({splitActive: !document.getElementById('split-pane').classList.contains('hidden'), html: document.getElementById('split-pages').innerHTML})")
            raise AssertionError(f"{exc}; dbg={dbg}, js_errors={cdp.js_errors}, failed_reqs={cdp.failed_reqs}")
        cdp.eval("document.getElementById('pdf-text-toggle').click(); true")
        _wait_until(cdp, "document.querySelectorAll('.pdf-page-text span').length >= 6")
        cdp.eval("window.__watchWraps(); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

        # 1) Window resize while Split-View is active -> 1 main + 1 split (not 2 split!)
        cdp.eval("window.__relayoutCounters.reset(); window.dispatchEvent(new Event('resize')); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        resize_counts = cdp.eval("({...window.__relayoutCounters})")

        # 2) Rapid splitter drag burst (6 pointermoves + pointerup, large enough to resize page width for positionLines)
        cdp.eval("""(() => {
            window.__relayoutCounters.reset();
            const h = document.getElementById('split-handle');
            const rect = h.getBoundingClientRect();
            const x0 = rect.left + rect.width / 2;
            const y0 = rect.top + rect.height / 2;
            h.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 1, button: 0, clientX: x0, clientY: y0}));
            for (let i = 1; i <= 6; i++) {
                h.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, pointerId: 1, clientX: x0 - i * 30, clientY: y0}));
            }
            h.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, pointerId: 1, clientX: x0 - 180, clientY: y0}));
        })()""")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r))))")
        drag_counts = cdp.eval("({...window.__relayoutCounters})")

        # 2b) Rapid sidebar resize drag burst (6 pointermoves + pointerup) while Split-View is active
        cdp.eval("""(() => {
            window.__relayoutCounters.reset();
            const h = document.getElementById('sidebar-handle');
            const rect = h.getBoundingClientRect();
            const x0 = rect.left + rect.width / 2;
            const y0 = rect.top + rect.height / 2;
            h.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 2, button: 0, clientX: x0, clientY: y0}));
            for (let i = 1; i <= 6; i++) {
                h.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, pointerId: 2, clientX: x0 - i * 15, clientY: y0}));
            }
            h.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, pointerId: 2, clientX: x0 - 90, clientY: y0}));
        })()""")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r))))")
        sidebar_drag_counts = cdp.eval("({...window.__relayoutCounters})")

        # 3) Close Split-View (hidden split panel with existing DOM child) & resize in 1P and 2P
        cdp.eval("document.getElementById('split-toggle').click(); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        cdp.eval("window.__relayoutCounters.reset(); window.dispatchEvent(new Event('resize')); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        hidden_1p = cdp.eval("({...window.__relayoutCounters})")

        cdp.eval('document.querySelector(\'#view-toggle button[data-view="2"]\').click(); true')
        _wait_until(cdp, "document.querySelectorAll('#pages .page-wrap').length === 2")
        cdp.eval("window.__watchWraps(); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        cdp.eval("window.__relayoutCounters.reset(); window.dispatchEvent(new Event('resize')); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        hidden_2p = cdp.eval("({...window.__relayoutCounters})")

        # 4) Narrow viewport (390px) with Split-View active: no errors or RO loops
        cdp.send("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 720, "deviceScaleFactor": 1, "mobile": False,
        })
        cdp.eval("document.getElementById('split-toggle').click(); true")
        _wait_until(cdp, "!document.getElementById('split-pane').classList.contains('hidden')")
        cdp.eval("""(() => {
            const toggle = document.getElementById('sidebar-toggle-btn');
            if (toggle.getAttribute('aria-expanded') === 'true') toggle.click();
        })()""")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        narrow_zoom = cdp.eval("({main: document.getElementById('zoom-value').textContent, split: document.getElementById('split-zoom-value').textContent})")
        # Drag along the vertical axis without changing the horizontal coordinate.
        handle = cdp.eval("""(() => {
            const r = document.getElementById('split-handle').getBoundingClientRect();
            const x = r.left + r.width / 2, y = r.top + r.height / 2;
            return {x, y, target: document.elementFromPoint(x, y)?.id,
                    element: document.elementFromPoint(x, y)?.outerHTML.slice(0, 100)};
        })()""")
        before = cdp.eval("document.getElementById('viewer').getBoundingClientRect().height")
        x, y = handle["x"], handle["y"]
        self.assertEqual(handle["target"], "split-handle", handle)
        cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y,
                                             "button": "left", "clickCount": 1})
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y + 60,
                                             "button": "left", "buttons": 1})
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y + 60,
                                             "button": "left", "clickCount": 1})
        after = cdp.eval("document.getElementById('viewer').getBoundingClientRect().height")
        self.assertGreater(after, before + 30)
        new_y = cdp.eval("""(() => {
            const r = document.getElementById('split-handle').getBoundingClientRect();
            return r.top + r.height / 2;
        })()""")
        for event, points in (
            ("touchStart", [{"x": x, "y": new_y}]),
            ("touchMove", [{"x": x, "y": new_y - 60}]),
            ("touchEnd", []),
        ):
            cdp.send("Input.dispatchTouchEvent", {"type": event, "touchPoints": points})
        after_touch = cdp.eval("document.getElementById('viewer').getBoundingClientRect().height")
        self.assertLess(after_touch, after - 25)
        self.assertFalse(cdp.eval("document.body.classList.contains('row-resizing')"))

        print(
            f"  [Split Relayout] resize={resize_counts} | drag6={drag_counts} | "
            f"sidebar_drag6={sidebar_drag_counts} | hidden_1p={hidden_1p} | hidden_2p={hidden_2p} | narrow={narrow_zoom}"
        )

        cdp.drain(0.2)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed HTTP reqs: {cdp.failed_reqs}")
        self.assertEqual(resize_counts["roLoops"], 0)
        self.assertEqual(resize_counts["relayoutCalls"], 1, resize_counts)
        self.assertEqual(resize_counts["relayoutSplitCalls"], 1, resize_counts)
        self.assertEqual(resize_counts["mainScaleWrites"], 1, resize_counts)
        self.assertEqual(resize_counts["splitScaleWrites"], 1, resize_counts)
        self.assertLessEqual(drag_counts["relayoutCalls"], 2, drag_counts)
        self.assertLessEqual(drag_counts["relayoutSplitCalls"], 2, drag_counts)
        self.assertGreater(drag_counts["textPosCalls"], 0, drag_counts)
        self.assertLessEqual(sidebar_drag_counts["relayoutCalls"], 2, sidebar_drag_counts)
        self.assertLessEqual(sidebar_drag_counts["relayoutSplitCalls"], 2, sidebar_drag_counts)
        self.assertEqual(hidden_1p["relayoutSplitCalls"], 0, hidden_1p)
        self.assertEqual(hidden_1p["splitScaleWrites"], 0, hidden_1p)
        self.assertEqual(hidden_2p["relayoutSplitCalls"], 0, hidden_2p)
        self.assertEqual(hidden_2p["splitScaleWrites"], 0, hidden_2p)

    def test_present_toggle_and_navigation(self):
        cdp = self._start_session()
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")

        def press(code):
            for event in ("keyDown", "keyUp"):
                cdp.send("Input.dispatchKeyEvent", {"type": event, "key": code, "code": code})

        cdp.eval("document.getElementById('split-toggle').click()")
        press("KeyP")
        presenting = "document.body.classList.contains('presenting')"
        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            cdp.eval("document.getElementById('present-toggle').click()")
            self.assertTrue(cdp.eval(presenting))
            self.assertTrue(cdp.eval("""['sidebar', 'split-pane', 'draw-toolbar'].every(id =>
                document.getElementById(id).offsetWidth === 0)"""))
            self.assertTrue(cdp.eval("""['page-capsule', 'present-toggle', 'draw-toggle'].every(id => {
                const r = document.getElementById(id).getBoundingClientRect();
                return r.width > 0 && r.left >= 0 && r.right <= innerWidth;
            })"""))
            self.assertEqual(cdp.eval("!!document.querySelector('#zoom-capsule').offsetWidth"), width >= 680)
            cdp.eval("document.querySelector('#draw-toggle').click()")
            self.assertTrue(cdp.eval("""['lesson-curtains','lesson-laser','lesson-spotlight','lesson-timer-toggle'].every(id => {
                const r = document.getElementById(id).getBoundingClientRect();
                return r.width > 0 && r.left >= 0 && r.right <= innerWidth;
            })"""))
            cdp.eval("document.querySelector('#draw-toggle').click()")
            if width >= 680:
                cdp.eval("document.querySelector('#zoom-in').click()")
                _wait_until(cdp, "document.querySelector('#zoom-value').textContent === '125%'")
                cdp.eval("document.querySelector('#zoom-fit').click()")
                _wait_until(cdp, "document.querySelector('#zoom-value').textContent === '100%'")
                self.assertTrue(cdp.eval(presenting))
            for key, page in (("PageDown", 2), ("PageUp", 1)):
                press(key)
                _wait_until(cdp, f"document.querySelector('#pages .page-wrap').dataset.page === '{page}'")
            press("KeyH")
            self.assertTrue(cdp.eval("document.querySelector('#viewer').classList.contains('tool-highlighter')"))
            self.assertEqual(cdp.eval("JSON.parse(localStorage.ef_state_v3).tool"), "pen")
            press("?")
            press("Escape")
            self.assertTrue(cdp.eval(presenting))
            press("Escape")
            self.assertFalse(cdp.eval(presenting))
            self.assertTrue(cdp.eval("document.querySelector('#viewer').classList.contains('tool-pen')"))
            self.assertTrue(cdp.eval("document.getElementById('split-pane').offsetWidth > 0"))
            self.assertTrue(cdp.eval("document.getElementById('draw-toolbar').offsetWidth > 0"))
        self.assertEqual(cdp.js_errors, [])
        self.assertEqual(cdp.failed_reqs, [])

    def test_lesson_tools_curtains_laser_timer(self):
        """Lesson tools: curtain draw + persistence, laser pointer and timer.

        Covers both interaction paths at desktop (1280) and narrow (390) widths:
        the draw toolbar opens via #draw-toggle, #lesson-curtains enables the
        edit layer which persists a closed curtain across page navigation,
        #lesson-laser shows the pointer dot on move and Esc deactivates it, and
        #lesson-timer-toggle opens #lesson-timer whose Start button toggles
        Start <-> Pause.
        """
        cdp = self._start_session()
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")

        def press(key):
            for event in ("keyDown", "keyUp"):
                cdp.send("Input.dispatchKeyEvent", {"type": event, "key": key, "code": key})

        editing_layer = ("document.querySelector('#pages .curtains-layer.is-editing') || "
                         "document.querySelector('.curtains-layer.is-editing')")

        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })

            if width == 390:
                press("F8")
                _wait_until(cdp, "document.body.classList.contains('presenting')")

            # The lesson controls live in the drawing toolbar: open it first.
            if not cdp.eval("document.getElementById('draw-toolbar').offsetWidth > 0"):
                cdp.eval("document.getElementById('draw-toggle').click(); true")
            _wait_until(cdp, "document.getElementById('draw-toolbar').offsetWidth > 0")
            self.assertFalse(cdp.eval(
                "document.getElementById('draw-toolbar').classList.contains('hidden')"))

            # --- Curtains: enter edit mode and drag one out on the page.
            if not cdp.eval("!!document.querySelector('.curtains-layer.is-editing')"):
                cdp.eval("document.getElementById('lesson-curtains').click(); true")
            _wait_until(cdp, f"!!({editing_layer})")
            self.assertEqual(cdp.eval("document.getElementById('lesson-curtains').getAttribute('aria-pressed')"), "true")
            self.assertFalse(cdp.eval("document.getElementById('curtain-show').classList.contains('hidden')"))

            before = cdp.eval("document.querySelectorAll('#pages .curtain-item').length")
            rect = cdp.eval("document.querySelector('#pages .curtains-layer').getBoundingClientRect().toJSON()")
            y = rect["top"] + rect["height"] * (0.2 if width == 1280 else 0.55)
            x = rect["left"] + rect["width"] * 0.2
            for event, dx, dy in (("mousePressed", 0, 0), ("mouseMoved", 80, 55), ("mouseReleased", 80, 55)):
                cdp.send("Input.dispatchMouseEvent", {
                    "type": event, "button": "left", "buttons": int(event != "mouseReleased"),
                    "x": x + dx, "y": y + dy, "clickCount": 1,
                })
            _wait_until(cdp, f"document.querySelectorAll('#pages .curtain-item').length > {before}")
            _wait_until(cdp, "(() => { const l = document.querySelector('#pages .curtains-layer'); "
                             "return !!l && !l.classList.contains('is-pending'); })()")
            drawn = cdp.eval("document.querySelectorAll('#pages .curtain-item').length")
            self.assertGreaterEqual(
                cdp.eval("document.querySelectorAll('#pages .curtain-item.is-closed').length"), 1)

            # ...then confirm the closed cover survives leaving the page and coming back.
            cdp.eval("document.getElementById('next-page').click(); true")
            _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '2'")
            _wait_until(cdp, f"document.querySelectorAll('#pages .curtain-item').length < {drawn}")
            cdp.eval("document.getElementById('prev-page').click(); true")
            _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '1'")
            _wait_until(cdp, f"document.querySelectorAll('#pages .curtain-item.is-closed').length >= {drawn}")

            # --- Laser: activating shows the pointer dot on move; Esc deactivates.
            if not cdp.eval("(() => { const o = document.querySelector('.lesson-pointer-overlay'); "
                            "return !!o && !o.hidden && o.dataset.mode === 'laser'; })()"):
                cdp.eval("document.getElementById('lesson-laser').click(); true")
            _wait_until(cdp, "(() => { const o = document.querySelector('.lesson-pointer-overlay'); "
                             "return !!o && !o.hidden && o.dataset.mode === 'laser'; })()")
            point = cdp.eval("""(() => {
                const o = document.querySelector('.lesson-pointer-overlay').getBoundingClientRect();
                return {x: o.left + o.width * 0.3, y: o.top + o.height * 0.7};
            })()""")
            cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": point["x"], "y": point["y"]})
            _wait_until(cdp, "(() => { const d = document.querySelector('.lesson-pointer-dot'); "
                             "return !!d && !d.hidden; })()")
            press("Escape")
            _wait_until(cdp, "(() => { const o = document.querySelector('.lesson-pointer-overlay'); "
                             "return !!o && o.hidden; })()")
            self.assertEqual(cdp.eval("document.getElementById('lesson-laser').getAttribute('aria-pressed')"), "false")

            cdp.eval("document.getElementById('lesson-spotlight').click()")
            _wait_until(cdp, "document.querySelector('.lesson-pointer-spotlight').hidden === false")
            self.assertTrue(cdp.eval("""(() => {
                const r = document.querySelector('.curtain-item').getBoundingClientRect();
                return !!document.elementFromPoint(r.left + 5, r.top + 5)?.closest('.lesson-pointer-overlay');
            })()"""))
            press("Escape")
            self.assertEqual(cdp.eval("document.querySelectorAll('.curtain-item.is-closed').length"), drawn)

            # --- Timer: the toggle opens the panel and Start toggles to Pause.
            if cdp.eval("document.getElementById('lesson-timer').classList.contains('hidden')"):
                cdp.eval("document.getElementById('lesson-timer-toggle').click(); true")
            _wait_until(cdp, "(() => { const t = document.getElementById('lesson-timer'); "
                             "const p = t && t.querySelector('.lt-panel'); "
                             "return !!p && !t.classList.contains('hidden') && p.getBoundingClientRect().width > 0; })()")
            cdp.eval("document.querySelector('#lesson-timer .lt-start').click(); true")
            _wait_until(cdp, "document.querySelector('#lesson-timer .lt-start').textContent === 'Pause'")
            cdp.eval("document.querySelector('#lesson-timer .lt-start').click(); true")
            _wait_until(cdp, "document.querySelector('#lesson-timer .lt-start').textContent === 'Start'")
            # Close again so the next width starts from a clean lesson state.
            cdp.eval("document.getElementById('lesson-timer-toggle').click(); true")
            _wait_until(cdp, "document.getElementById('lesson-timer').classList.contains('hidden')")

            print(f"  [Lesson tools] width={width} curtains={drawn}")

        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed HTTP reqs: {cdp.failed_reqs}")
