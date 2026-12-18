"""Synthetic CDP regression tests for the compact responsive topbar.

Reuses the hermetic browser/server fixture and synthetic PDF library from
``test_split_relayout``.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import test_split_relayout as split  # noqa: E402
from browser_support import _wait_until  # noqa: E402

REQUIRED_TOPBAR_SELECTORS = (
    "#prev-page",
    "#next-page",
    "#present-toggle",
    "#sidebar-toggle-btn",
    "#book-toggle button[data-book='wb']",
    "#level-search-btn",
    "#vocabulary-btn",
    "#plan-btn",
)

EXTRA_DRAWER_SELECTORS = (
    "#level-select",
    "#unit-select",
    "#zoom-fit",
    "#setup-btn",
    "#draw-toggle",
)


def _press(cdp, key: str) -> None:
    for event in ("keyDown", "keyUp"):
        cdp.send("Input.dispatchKeyEvent", {"type": event, "key": key, "code": key})


def _frame(cdp) -> None:
    cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


class CompactTopbarTests(unittest.TestCase):
    setUp = split.SplitRelayoutTests.setUp
    _start_session = split.SplitRelayoutTests._start_session

    def _wait_ready(self, cdp) -> None:
        _wait_until(
            cdp,
            "document.querySelector('#pages img')?.naturalWidth > 0"
            " && !document.getElementById('plan-btn')?.classList.contains('hidden')",
        )

    def _assert_topbar_controls(self, cdp, width: int) -> None:
        tb = cdp.eval("""(() => {
            const el = document.getElementById('topbar');
            return { scrollWidth: el.scrollWidth, clientWidth: el.clientWidth };
        })()""")
        self.assertLessEqual(
            tb["scrollWidth"],
            tb["clientWidth"] + 1,
            f"width={width}: #topbar overflows ({tb})",
        )

        results = cdp.eval(f"""(() => {{
            const selectors = {list(REQUIRED_TOPBAR_SELECTORS)!r};
            const vw = window.innerWidth;
            const vh = window.innerHeight;
            return selectors.map((sel) => {{
                const el = document.querySelector(sel);
                if (!el) return {{ sel, missing: true }};
                const cs = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                const cx = r.left + r.width / 2;
                const cy = r.top + r.height / 2;
                const hit = (r.width > 0 && r.height > 0) ? document.elementFromPoint(cx, cy) : null;
                return {{
                    sel,
                    missing: false,
                    visible: cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0,
                    inViewport: r.left >= -0.5 && r.top >= -0.5 && r.right <= vw + 0.5 && r.bottom <= vh + 0.5,
                    unobstructed: !!hit && (hit === el || el.contains(hit)),
                    rect: {{ left: r.left, top: r.top, right: r.right, bottom: r.bottom }},
                }};
            }});
        }})()""")
        for item in results:
            self.assertFalse(item["missing"], f"width={width}: missing {item['sel']}")
            self.assertTrue(item["visible"], f"width={width}: not visible {item}")
            self.assertTrue(item["inViewport"], f"width={width}: out of viewport {item}")
            self.assertTrue(item["unobstructed"], f"width={width}: obstructed {item}")

    def test_narrow_reader_uncovered_after_navigation(self):
        cdp = self._start_session()
        self._wait_ready(cdp)
        cdp.send("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 720, "deviceScaleFactor": 1, "mobile": False,
        })
        _frame(cdp)
        def open_sidebar():
            cdp.eval("if (document.querySelector('#sidebar').inert) document.querySelector('#sidebar-toggle-btn').click()")
            _wait_until(cdp, "document.querySelector('#sidebar-backdrop').offsetWidth > 0")

        def check_page(alt):
            _wait_until(cdp, f"document.querySelector('#pages img').alt === '{alt}' && document.querySelector('#sidebar').inert")
            self.assertEqual(cdp.eval("document.querySelector('#sidebar-backdrop').offsetWidth"), 0)

        cdp.eval("""document.querySelector('#bookmark-btn').click();
                    document.querySelector('#bm-title').value='Return here';
                    document.querySelector('#bm-save').click()""")
        _wait_until(cdp, "document.querySelector('#saved-count').textContent === '1'")
        open_sidebar()
        cdp.eval("document.querySelector('#next-page').click()")
        check_page("SB page 2")
        open_sidebar()
        cdp.eval("document.querySelector('#book-toggle button[data-book=wb]').click()")
        check_page("WB page 1")
        open_sidebar()
        cdp.eval("document.querySelector('[data-tab=saved]').click()")
        _wait_until(cdp, "document.querySelector('.bm-card')?.offsetWidth > 0")
        cdp.eval("document.querySelector('.bm-card').click()")
        check_page("SB page 1")
        self.assertEqual(cdp.js_errors, [])
        self.assertEqual(cdp.failed_reqs, [])

    def test_preview_palette_and_pane_controls(self):
        cdp = self._start_session()
        self._wait_ready(cdp)
        cdp.eval("window.q = s => document.querySelector(s); q('#profiles-close').click()")
        for width in (1440, 1024, 390, 1280):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 800, "deviceScaleFactor": 1, "mobile": False,
            })
            _frame(cdp)
            if not cdp.eval("q('#draw-toolbar').offsetWidth"):
                cdp.eval("q('#draw-toggle').click()")
            _frame(cdp)
            self.assertTrue(cdp.eval("""(() => {
                const rail = q('#draw-toolbar').getBoundingClientRect();
                const viewer = q('#viewer').getBoundingClientRect();
                if (innerWidth <= 960) return rail.bottom <= viewer.top &&
                    q('#topbar').contains(q('#page-capsule'));
                const toggle = q('#draw-toggle').getBoundingClientRect();
                const center = rail.left + rail.width / 2;
                const colors = [...document.querySelectorAll('#tool-colors [data-color]')]
                    .map(el => el.getBoundingClientRect());
                return rail.right <= viewer.left && rail.width === 44 &&
                    Math.abs(toggle.left + toggle.width / 2 - center) < 1 &&
                    toggle.bottom <= rail.top && colors.length === 4 &&
                    colors.every((r,i) => Math.abs(r.left + r.width / 2 - center) < 1 &&
                        (!i || r.top >= colors[i-1].bottom)) &&
                    q('#reader-head').contains(q('#page-capsule')) &&
                    q('#reader-head').getBoundingClientRect().bottom <= viewer.top &&
                    q('[data-tool=pen] svg').getBoundingClientRect().width > 0;
            })()"""), width)
            if width <= 960:
                continue
            cdp.eval("q('[data-tool=pen] svg').dispatchEvent(new MouseEvent('click',{bubbles:true}))")
            _wait_until(cdp, "q('#viewer').classList.contains('tool-pen')")
            before = cdp.eval("q('#viewer').clientWidth")
            pos = cdp.eval("""(() => {
                const r = q('#draw-toggle').getBoundingClientRect();
                return {x:r.left+r.width/2, y:r.top+r.height/2};
            })()""")
            def click_toggle():
                for event in ("mousePressed", "mouseReleased"):
                    cdp.send("Input.dispatchMouseEvent", dict(type=event, button="left", clickCount=1, **pos))
            click_toggle()
            _wait_until(cdp, f"q('#viewer').clientWidth > {before}")
            click_toggle()
            _wait_until(cdp, "q('#draw-toolbar').offsetWidth === 44")
        cdp.eval("q('#split-toggle').click()")
        _wait_until(cdp, "q('#split-pages img')?.naturalWidth > 0")
        self.assertTrue(cdp.eval("""q('#reader-head').getBoundingClientRect().right <=
            q('#split-head').getBoundingClientRect().left && q('#split-head').contains(q('#split-page'))"""))
        self.assertFalse(cdp.js_errors)

    def test_compact_topbar_responsive_and_drawer(self):
        cdp = self._start_session()
        self._wait_ready(cdp)

        for width in (320, 360, 390, 719, 720, 768, 960, 961, 1024, 1259, 1260, 1280):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            _frame(cdp)
            self.assertEqual(cdp.eval("window.innerWidth"), width)
            self._assert_topbar_controls(cdp, width)

        # Narrow phone flow at 390px: overflow drawer, Escape focus return, sidebar clearance.
        cdp.send("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 720, "deviceScaleFactor": 1, "mobile": False,
        })
        _frame(cdp)

        cdp.eval("""(() => {
            const more = document.getElementById('topbar-more');
            more.focus();
            more.click();
        })()""")
        _wait_until(
            cdp,
            "(() => { const ex = document.getElementById('topbar-extra');"
            " if (!ex || ex.classList.contains('hidden')) return false;"
            " const cs = getComputedStyle(ex);"
            " return cs.display !== 'none' && ex.getBoundingClientRect().height > 0; })()",
        )

        extra_visible = cdp.eval(f"""(() => {{
            const selectors = {list(EXTRA_DRAWER_SELECTORS)!r};
            return selectors.map((sel) => {{
                const el = document.querySelector(sel);
                if (!el) return {{ sel, visible: false, missing: true }};
                const cs = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return {{
                    sel,
                    missing: false,
                    visible: cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0,
                }};
            }});
        }})()""")
        for item in extra_visible:
            self.assertFalse(item["missing"], f"390 drawer: missing {item['sel']}")
            self.assertTrue(item["visible"], f"390 drawer: not visible {item}")

        _press(cdp, "Escape")
        _wait_until(
            cdp,
            "(() => { const ex = document.getElementById('topbar-extra');"
            " return !ex || ex.classList.contains('hidden')"
            " || getComputedStyle(ex).display === 'none'"
            " || ex.getBoundingClientRect().height === 0; })()",
        )
        self.assertEqual(cdp.eval("document.activeElement?.id"), "topbar-more")

        if not cdp.eval("document.getElementById('sidebar').classList.contains('collapsed')"):
            cdp.eval("document.getElementById('sidebar-toggle-btn').click()")
            _wait_until(cdp, "document.getElementById('sidebar').classList.contains('collapsed')")
        cdp.eval("document.getElementById('sidebar-toggle-btn').click()")
        _wait_until(cdp, "!document.getElementById('sidebar').classList.contains('collapsed')")
        _frame(cdp)

        overlap = cdp.eval("""(() => {
            const tb = document.getElementById('topbar').getBoundingClientRect();
            const sb = document.getElementById('sidebar').getBoundingClientRect();
            return { tbBottom: tb.bottom, sbTop: sb.top, sbWidth: sb.width, sbHeight: sb.height };
        })()""")
        self.assertGreater(overlap["sbWidth"], 0)
        self.assertGreater(overlap["sbHeight"], 0)
        self.assertGreaterEqual(overlap["sbTop"], overlap["tbBottom"] - 1, f"sidebar overlaps topbar: {overlap}")

        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")


if __name__ == "__main__":
    unittest.main()
