"""Synthetic CDP network-failure regression tests for the page curtains.

The browser/server fixture and the synthetic PDF library are reused from
``test_split_relayout`` (the same way ``test_study_tools`` does) so this file
shares one discovery and startup path instead of duplicating it.  The tests are
hermetic: they run against the synthetic library built by the shared fixture and
never touch the real ``EF_SOURCE_ROOT`` or any working data.

They cover the two failure modes listed for the curtains feature:

* a slow save whose ``PUT`` is still in flight while the user turns the page:
  the returning page must keep the opaque ``.curtains-layer.is-loading`` cover
  until the save is released, so a saved closed area is never revealed early;
  once the request completes the saved closed curtain must become visible;
* a network drop *after* the server already committed the ``PUT``: the client
  must reconcile through a ``GET`` (``window.__curtainNet.gets``) and keep the
  saved closed curtain instead of silently discarding it.

``window.fetch`` is replaced with a small controlled wrapper that only delays or
fails ``/api/curtains/...`` traffic, so every other request still reaches the
real server.  The ``GET`` queued behind a held ``PUT`` is released strictly
after the ``PUT`` response arrives, which makes the ordering deterministic.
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

CURTAIN_URL = "/api/curtains/05_intermediate_plus/sb/1"

# Only delay writes. A concurrent GET would otherwise hide the race under test.
FETCH_WRAPPER = r'''(() => {
    const realFetch = window.__realFetch = window.fetch.bind(window);
    const state = window.__curtainNet = {released:false, gets:0, puts:0, putRejected:false};
    const gate = new Promise(resolve => {
        window.__releaseCurtains = () => { state.released=true; resolve(); };
    });
    window.fetch = async (input, init) => {
        if (!String(input).includes('/api/curtains/')) return realFetch(input, init);
        if (init?.method !== 'PUT') {
            state.gets++;
            return realFetch(input, init);
        }
        state.puts++;
        if ('__MODE__' === 'delay') await gate;
        const response = await realFetch(input, init);
        if ('__MODE__' === 'failPut' && response.ok) {
            state.putRejected = true;
            throw new TypeError('Failed to fetch');
        }
        return response;
    };
    return 'installed';
})()'''

# Reports the loading cover's class, computed background and pixel size so the
# test can assert it is an opaque, page-sized overlay.
COVER_STATE = """(() => {
    const layer = document.querySelector('#pages .curtains-layer');
    if (!layer) return null;
    const background = getComputedStyle(layer).backgroundColor;
    const numbers = (background.match(/-?[0-9.]+/g) || []).map(Number);
    const rect = layer.getBoundingClientRect();
    return {
        className: layer.className,
        background,
        alpha: numbers.length === 4 ? numbers[3] : (numbers.length ? 1 : 0),
        width: rect.width,
        height: rect.height,
    };
})()"""


class CurtainNetworkTests(unittest.TestCase):
    setUp = split.SplitRelayoutTests.setUp
    _start_session = split.SplitRelayoutTests._start_session

    # ------------------------------------------------------------- helpers
    def _dismiss_profiles_modal(self, cdp) -> None:
        """Close the startup profiles dialog if it is open over the page."""
        if cdp.eval("(() => { const m = document.getElementById('profiles-modal'); "
                    "return !!m && !m.classList.contains('hidden') && m.offsetWidth > 0; })()"):
            cdp.eval("document.querySelector('#profiles-close').click(); true")
            _wait_until(cdp, "document.getElementById('profiles-modal')"
                             ".classList.contains('hidden')")

    def _wait_ready(self, cdp) -> None:
        """Wait for the first page and its curtains layer to finish loading."""
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '1'")
        self._dismiss_profiles_modal(cdp)
        _wait_until(cdp, "(() => { const l = document.querySelector('#pages .curtains-layer'); "
                         "return !!l && !l.classList.contains('is-loading') "
                         "&& !l.classList.contains('is-pending'); })()")
        self.assertEqual(
            cdp.eval("document.querySelectorAll('#pages .curtains-layer').length"), 1)

    def _install_fetch(self, cdp, mode: str) -> None:
        self.assertIn(mode, ("delay", "failPut"))
        installed = cdp.eval(FETCH_WRAPPER.replace("__MODE__", mode))
        self.assertEqual(installed, "installed")

    def _open_curtain_editor(self, cdp) -> None:
        self._dismiss_profiles_modal(cdp)
        if not cdp.eval("document.getElementById('draw-toolbar').offsetWidth > 0"):
            cdp.eval("document.getElementById('draw-toggle').click(); true")
        _wait_until(cdp, "document.getElementById('draw-toolbar').offsetWidth > 0")
        if not cdp.eval("!!document.querySelector('#pages .curtains-layer.is-editing')"):
            cdp.eval("document.getElementById('lesson-curtains').click(); true")
        _wait_until(cdp, "!!document.querySelector('#pages .curtains-layer.is-editing')")
        self.assertEqual(
            cdp.eval("document.getElementById('lesson-curtains').getAttribute('aria-pressed')"),
            "true")

    def _draw_curtain(self, cdp) -> int:
        """Drag a closed curtain out on the current page; returns the old count."""
        before = cdp.eval("document.querySelectorAll('#pages .curtain-item').length")
        rect = cdp.eval(
            "document.querySelector('#pages .curtains-layer').getBoundingClientRect().toJSON()")
        x = rect["left"] + rect["width"] * 0.2
        y = rect["top"] + rect["height"] * 0.25
        for event, dx, dy in (
            ("mousePressed", 0, 0),
            ("mouseMoved", 90, 60),
            ("mouseReleased", 90, 60),
        ):
            cdp.send("Input.dispatchMouseEvent", {
                "type": event,
                "button": "left",
                "buttons": int(event != "mouseReleased"),
                "x": x + dx,
                "y": y + dy,
                "clickCount": 1,
            })
        return before

    # ------------------------------------------------------------- scenarios
    def test_failed_get_stays_covered_until_retry(self):
        cdp = self._start_session()
        self._wait_ready(cdp)
        cdp.eval("""window.actualFetch = window.fetch;
            window.fetch = (url, opts) => String(url).includes('/api/curtains/')
                ? Promise.reject(new TypeError('offline')) : window.actualFetch(url, opts);
            document.querySelector('#next-page').click()""")
        _wait_until(cdp, "document.querySelector('.curtain-retry')?.offsetWidth > 0")
        self.assertEqual(cdp.eval(COVER_STATE)["alpha"], 1)
        cdp.eval("window.fetch = window.actualFetch; document.querySelector('.curtain-retry').click()")
        _wait_until(cdp, "!!document.querySelector('.curtains-layer.is-editable:not(.is-loading)')")
        self.assertEqual(cdp.eval(COVER_STATE)["alpha"], 0)
        self.assertEqual(cdp.js_errors, [])

    def test_page_turn_during_slow_save_keeps_loading_cover(self):
        """A page turn before the PUT resolves must not reveal the saved cover.

        The PUT is held.  Leaving page 1 and coming back creates a fresh layer
        whose GET is queued behind the PUT; while the save is in flight that
        layer must stay an opaque ``is-loading`` cover with no curtain item
        shown.  Releasing the PUT commits it, the queued GET then returns the
        saved state and the closed curtain appears.
        """
        cdp = self._start_session()
        self._wait_ready(cdp)
        self._install_fetch(cdp, "delay")
        self._open_curtain_editor(cdp)

        self._draw_curtain(cdp)
        _wait_until(cdp, "document.querySelectorAll('#pages .curtain-item.is-closed').length === 1")
        _wait_until(cdp, "window.__curtainNet.puts === 1 && window.__curtainNet.gets === 0")
        self.assertFalse(cdp.eval("window.__curtainNet.released"))

        # Turn the page before the PUT has been released.
        cdp.eval("document.getElementById('next-page').click(); true")
        _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '2'")
        cdp.eval("document.getElementById('prev-page').click(); true")
        _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '1'")

        # Back on page 1 the layer is still waiting on the network.
        _wait_until(cdp, "!!document.querySelector('#pages .curtains-layer.is-loading')")
        _wait_until(cdp, "window.__curtainNet.gets >= 1")
        self.assertEqual(cdp.eval("window.__curtainNet.gets"), 1)  # Only page 2
        cover = cdp.eval(COVER_STATE)
        self.assertIsNotNone(cover)
        self.assertIn("is-loading", cover["className"], cover)
        self.assertEqual(cover["alpha"], 1, cover)
        self.assertGreater(cover["width"], 0, cover)
        self.assertGreater(cover["height"], 0, cover)
        # The saved closed area must not be revealed before the load finishes.
        self.assertEqual(cdp.eval("document.querySelectorAll('#pages .curtain-item').length"), 0)

        # Release the held PUT; it commits, then the queued GET returns the state.
        cdp.eval("window.__releaseCurtains(); true")
        _wait_until(cdp, "!document.querySelector('.curtains-layer.is-loading')")
        _wait_until(cdp, "document.querySelectorAll('#pages .curtain-item.is-closed').length === 1")
        self.assertEqual(
            cdp.eval("document.querySelectorAll('#pages .curtain-item.is-open').length"), 0)
        self.assertFalse(cdp.eval(
            "document.querySelector('#pages .curtains-layer').classList.contains('is-pending')"))

        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed HTTP reqs: {cdp.failed_reqs}")
        print("  [Curtain network] slow PUT + page turn kept the opaque loading cover")

    def test_dropped_connection_after_commit_reconciles_via_get(self):
        """A PUT that commits but rejects with TypeError must not lose the cover.

        The wrapper lets the real PUT commit on the server and then rejects the
        client promise with a ``TypeError``.  The client must reconcile through a
        GET and keep the saved closed curtain visible rather than reverting to
        the pre-save state.
        """
        cdp = self._start_session()
        self._wait_ready(cdp)
        self._install_fetch(cdp, "failPut")
        self._open_curtain_editor(cdp)

        self._draw_curtain(cdp)
        _wait_until(cdp, "window.__curtainNet.putRejected === true")
        self.assertEqual(cdp.eval("window.__curtainNet.puts"), 1)

        # The server committed even though the client's fetch rejected.
        stored = cdp.eval(
            "(async () => (await window.__realFetch('%s')).json())()" % CURTAIN_URL)
        self.assertEqual(len(stored["items"]), 1, stored)
        self.assertFalse(bool(stored["items"][0]["open"]), stored)

        # The client must reconcile through a GET, not silently drop the cover.
        _wait_until(cdp, "window.__curtainNet.gets >= 1")
        _wait_until(cdp, "document.querySelectorAll('#pages .curtain-item.is-closed').length === 1")
        self.assertEqual(
            cdp.eval("document.querySelectorAll('#pages .curtain-item.is-open').length"), 0)
        self.assertFalse(cdp.eval(
            "document.querySelector('.curtains-layer').classList.contains('is-loading')"))
        self.assertFalse(cdp.eval(
            "document.querySelector('#pages .curtains-layer').classList.contains('is-pending')"))

        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed HTTP reqs: {cdp.failed_reqs}")
        print("  [Curtain network] rejected PUT after commit reconciled via GET")


if __name__ == "__main__":
    unittest.main()
