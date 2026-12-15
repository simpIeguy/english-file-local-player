"""Synthetic CDP tests for cancelling a level search and for the library-change
409, reusing the ``test_study_tools`` browser/server fixture.

The book-search POST reads the local indexer, so a ``window.fetch`` wrapper
stands in for it: search POSTs are delayed (the cancellation case) or answered
from ``window.__sc.queue`` (the 409 case).  Nothing here touches the real
library, ``data/`` or the network beyond the fixture's loopback server.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import test_study_tools as study  # noqa: E402
from browser_support import _wait_until  # noqa: E402

_HIDDEN = "document.getElementById('level-search').classList.contains('hidden')"
_VISIBLE = ("!document.getElementById('level-search').classList.contains('hidden')"
            " && !!document.querySelector('#level-search .ls-input')")
# The exact string level_search.js:finishStatus() writes after a 409.
_LIBRARY_CHANGED = (
    "document.querySelector('#level-search .ls-status').textContent.trim() "
    "=== 'Library changed \\u2014 reopen the library, then search again.'"
)

# A window.fetch replacement.  Book-search POSTs are counted; each is held for
# __DELAY__ ms (or, for a queued rule with ``hold: true``, until
# window.__sc.release()) and is rejected with an AbortError when its signal
# fires first.  A queued rule may instead answer with a canned ``status``
# (e.g. 409) or JSON ``body``.  Other requests pass straight through.
_FETCH_WRAPPER = """(() => {
    const real = window.fetch.bind(window);
    const ctl = window.__sc = {
        started: 0, aborted: 0, completed: 0, delay: __DELAY__, queue: [], waiters: [],
    };
    ctl.release = () => { while (ctl.waiters.length) ctl.waiters.shift()(); };
    window.fetch = function (url, opts) {
        const method = (opts && opts.method) || 'GET';
        if (method !== 'POST' || String(url).indexOf('/search') === -1) {
            return real(url, opts);
        }
        ctl.started += 1;
        const rule = ctl.queue.length ? ctl.queue.shift() : {};
        const signal = opts && opts.signal;
        return new Promise((resolve, reject) => {
            let settled = false;
            const onAbort = () => {
                if (settled) return;
                settled = true;
                if (signal) signal.removeEventListener('abort', onAbort);
                ctl.aborted += 1;
                reject(new DOMException('The operation was aborted.', 'AbortError'));
            };
            if (signal) {
                if (signal.aborted) return onAbort();
                signal.addEventListener('abort', onAbort);
            }
            const start = () => {
                if (settled) return;
                settled = true;
                if (signal) signal.removeEventListener('abort', onAbort);
                ctl.completed += 1;
                if (rule.status === 409) {
                    resolve(new Response('{"detail":"Library changed"}',
                        {status: 409, headers: {'Content-Type': 'application/json'}}));
                } else if (rule.body) {
                    resolve(new Response(JSON.stringify(rule.body),
                        {status: 200, headers: {'Content-Type': 'application/json'}}));
                } else {
                    real(url, opts).then(resolve, reject);
                }
            };
            if (rule.hold) ctl.waiters.push(start);
            else setTimeout(start, 'delay' in rule ? rule.delay : ctl.delay);
        });
    };
    return true;
})()"""


class SearchCancellationTests(unittest.TestCase):
    setUp = study.StudyToolsTests.setUp
    _start_session = study.StudyToolsTests._start_session
    _wait_ready = study.StudyToolsTests._wait_ready

    def _install(self, cdp, delay_ms=0):
        cdp.eval(_FETCH_WRAPPER.replace("__DELAY__", str(int(delay_ms))))

    def _open_find(self, cdp):
        cdp.eval("document.getElementById('level-search-btn').click()")
        _wait_until(cdp, _VISIBLE)

    def _type_and_submit(self, cdp, query):
        cdp.eval("document.querySelector('#level-search .ls-input').focus()")
        cdp.send("Input.insertText", {"text": query})
        cdp.eval("document.querySelector('#level-search .ls-submit').click()")

    def test_escape_aborts_inflight_search(self):
        """Esc during a slow POST aborts it; the next query shows only its hits."""
        cdp = self._start_session()
        self._wait_ready(cdp)

        self._open_find(cdp)
        self._install(cdp, delay_ms=1500)

        self._type_and_submit(cdp, "Page 1")
        _wait_until(cdp, "window.__sc.started === 1")

        study._press(cdp, "Escape")
        _wait_until(cdp, _HIDDEN)
        # Escape aborted the held POST before it ever reached the network.
        self.assertEqual(cdp.eval("window.__sc.aborted"), 1)
        self.assertEqual(cdp.eval("window.__sc.completed"), 0)

        # A fresh query renders only its own hits, never the aborted query's.
        self._open_find(cdp)
        self._type_and_submit(cdp, "Line B")
        _wait_until(
            cdp,
            "document.querySelector('#level-search .ls-status').textContent.trim() "
            "=== '12 results'",
            timeout=20.0,
        )
        self.assertEqual(
            cdp.eval("document.querySelectorAll('#level-search .ls-result').length"), 12)
        self.assertEqual(cdp.eval("window.__sc.started"), 4)
        self.assertEqual(cdp.eval("window.__sc.aborted"), 1)
        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed reqs: {cdp.failed_reqs}")
        print("  [Find cancel] escaped 1 POST, then 12 hits for the new query")

    def test_find_reports_partial_empty_and_restricted_books(self):
        cdp = self._start_session()
        self._wait_ready(cdp)
        self._install(cdp)
        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            self._open_find(cdp)
            cdp.eval("""window.__sc.queue.push(
                {body:{hits:[],text_pages:1,next:3}},
                {body:{hits:[],text_pages:1,next:null}},
                {body:{hits:[],text_pages:0,next:null}},
                {body:{hits:[],restricted:true,next:null}})""")
            self._type_and_submit(cdp, "unmatched")
            _wait_until(cdp, "document.querySelector('.ls-status').textContent.includes('PDF restricts copying')")
            msg = cdp.eval("document.querySelector('.ls-status').textContent")
            self.assertIn("SB — searchable text on 2/4 pages", msg)
            self.assertIn("WB — no searchable text", msg)
            self.assertIn("TG — PDF restricts copying", msg)
            self.assertTrue(cdp.eval("document.querySelector('.ls-box').scrollWidth <= document.querySelector('.ls-box').clientWidth"))
            study._press(cdp, "Escape")
        self.assertEqual(cdp.js_errors, [])
        self.assertEqual(cdp.failed_reqs, [])

    def test_library_changed_409_clears_stale_hits(self):
        """A 409 after hits were shown clears them and reports the change."""
        cdp = self._start_session()
        self._wait_ready(cdp)
        self._open_find(cdp)

        self._install(cdp, delay_ms=0)
        cdp.eval("""(() => {
            window.__sc.queue.push({body: {hits: [{page: 1, snippet: 'Synthetic hit'}],
                                          next: null}});
            window.__sc.queue.push({status: 409, hold: true});
        })()""")

        self._type_and_submit(cdp, "Line A")
        # The first book answers with one hit; the next POST is held open.
        _wait_until(cdp, "document.querySelectorAll('#level-search .ls-result').length === 1")
        self.assertEqual(cdp.eval("window.__sc.started"), 2)
        self.assertEqual(
            cdp.eval("document.querySelector('#level-search .ls-status').textContent.trim()"),
            "Searching\u2026 1 result")

        cdp.eval("window.__sc.release()")
        _wait_until(cdp, _LIBRARY_CHANGED)
        # The already-rendered hit is gone: no stale clickable rows remain.
        self.assertEqual(
            cdp.eval("document.querySelectorAll('#level-search .ls-result').length"), 0)
        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed reqs: {cdp.failed_reqs}")
        print("  [Find 409] 1 hit shown, then cleared on 'Library changed'")


if __name__ == "__main__":
    unittest.main()
