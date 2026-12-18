"""Synthetic CDP test for Find audio transcript matches when book PDFs have no
searchable text or restrict copying, plus manual Words saving at 390px and 1280px.

Reuses the ``test_study_tools`` synthetic CDP setup.  Before reloading the page,
``Page.addScriptToEvaluateOnNewDocument`` intercepts ``GET`` requests for the
level manifest only (``/api/levels/<id>``) to inject a synthetic audio entry
with a transcript containing a unique word.  Book ``/search`` POSTs are mocked
as in ``test_search_cancellation.py`` to reply with no searchable text or
restricted copying.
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

_UNIQUE_WORD = "zebrawood"
_AUDIO_LABEL = "Track 1.1"

_FIND_HIDDEN = "document.getElementById('level-search').classList.contains('hidden')"
_FIND_VISIBLE = (
    "!document.getElementById('level-search').classList.contains('hidden')"
    " && !!document.querySelector('#level-search .ls-input')"
)
_WORDS_HIDDEN = "document.getElementById('vocabulary-modal').classList.contains('hidden')"
_WORDS_VISIBLE = (
    "!document.getElementById('vocabulary-modal').classList.contains('hidden')"
    " && !!document.querySelector('#vocabulary-modal .vocab-term')"
)

_MANIFEST_INJECTOR = f"""(() => {{
    const real = window.fetch.bind(window);
    window.__manifestInjected = false;
    window.fetch = async function (url, opts) {{
        const method = String((opts && opts.method) || 'GET').toUpperCase();
        const pathname = new URL(String(url), window.location.origin).pathname;
        if (method === 'GET' && /^\\/api\\/levels\\/[^/]+$/.test(pathname)) {{
            const res = await real(url, opts);
            if (!res.ok) return res;
            const data = await res.json();
            const audio = Array.isArray(data.audio) ? data.audio.slice() : [];
            audio.push({{
                id: 'synthetic-audio-1',
                book: 'sb',
                unit_id: '1A',
                label: '{_AUDIO_LABEL}',
                transcript: 'Synthetic transcript containing unique word {_UNIQUE_WORD}.',
            }});
            data.audio = audio;
            window.__manifestInjected = true;
            return new Response(JSON.stringify(data), {{
                status: res.status,
                statusText: res.statusText,
                headers: new Headers(res.headers),
            }});
        }}
        return real(url, opts);
    }};
}})()"""

_SEARCH_FETCH_WRAPPER = """(() => {
    const real = window.fetch.bind(window);
    const ctl = window.__sc = { queue: [] };
    window.fetch = function (url, opts) {
        const method = String((opts && opts.method) || 'GET').toUpperCase();
        if (method !== 'POST' || String(url).indexOf('/search') === -1) {
            return real(url, opts);
        }
        const rule = ctl.queue.length ? ctl.queue.shift() : {};
        if (rule.body) {
            return Promise.resolve(new Response(JSON.stringify(rule.body), {
                status: 200,
                headers: {'Content-Type': 'application/json'},
            }));
        }
        return real(url, opts);
    };
    return true;
})()"""


class OriginalFindTests(unittest.TestCase):
    setUp = study.StudyToolsTests.setUp
    _start_session = study.StudyToolsTests._start_session
    _wait_ready = study.StudyToolsTests._wait_ready
    _assert_no_horizontal_overflow = study.StudyToolsTests._assert_no_horizontal_overflow

    def test_find_audio_match_and_manual_words_save(self):
        """Find shows injected audio match even when all books have no text or are restricted;
        manual Words entry saves cleanly at 390px and 1280px."""
        cdp = self._start_session()
        self._wait_ready(cdp)

        cdp.send("Page.enable")
        cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": _MANIFEST_INJECTOR})
        cdp.send("Page.reload", {"ignoreCache": True})
        _wait_until(
            cdp,
            "window.__manifestInjected === true && document.querySelector('#pages img')?.naturalWidth > 0",
        )

        cdp.eval(_SEARCH_FETCH_WRAPPER)

        for width in (390, 1280):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            study._frame(cdp)
            self.assertEqual(cdp.eval("window.innerWidth"), width)

            # --- Find: audio match survives no-text / restricted book /search replies ---
            cdp.eval("document.getElementById('level-search-btn').click()")
            _wait_until(cdp, _FIND_VISIBLE)
            self._assert_no_horizontal_overflow(cdp, f"find open {width}")

            cdp.eval("""window.__sc.queue.push(
                {body: {hits: [], text_pages: 0, next: null}},
                {body: {hits: [], text_pages: 0, next: null}},
                {body: {hits: [], restricted: true, next: null}})""")
            cdp.eval("document.querySelector('#level-search .ls-input').focus()")
            cdp.send("Input.insertText", {"text": _UNIQUE_WORD})
            cdp.eval("document.querySelector('#level-search .ls-submit').click()")

            _wait_until(
                cdp,
                "document.querySelectorAll('#level-search .ls-result').length === 1 && "
                "document.querySelector('#level-search .ls-status').textContent.includes('PDF restricts copying')",
            )
            status_text = cdp.eval("document.querySelector('#level-search .ls-status').textContent")
            self.assertIn("1 result", status_text)
            self.assertIn("SB — no searchable text", status_text)
            self.assertIn("WB — no searchable text", status_text)
            self.assertIn("TG — PDF restricts copying", status_text)

            self.assertEqual(
                cdp.eval("document.querySelector('#level-search .ls-result-kind').textContent"),
                "Audio",
            )
            self.assertEqual(
                cdp.eval("document.querySelector('#level-search .ls-result-where').textContent"),
                _AUDIO_LABEL,
            )
            snippet = cdp.eval("document.querySelector('#level-search .ls-result-snippet').textContent")
            self.assertIn(_UNIQUE_WORD, snippet.lower())
            self.assertTrue(
                cdp.eval("document.querySelector('#level-search .ls-empty').classList.contains('hidden')")
            )
            self._assert_no_horizontal_overflow(cdp, f"find audio result {width}")

            study._press(cdp, "Escape")
            _wait_until(cdp, _FIND_HIDDEN)

            # --- Words: manual entry can be saved ---
            term = f"{_UNIQUE_WORD}_{width}"
            meaning = f"synthetic meaning {width}"

            cdp.eval("document.getElementById('vocabulary-btn').click()")
            _wait_until(cdp, _WORDS_VISIBLE)
            # The dialog appears before the profile's saved words arrive.
            _wait_until(cdp, "document.querySelector('#vocabulary-modal .vocab-save')?.disabled === false")
            self._assert_no_horizontal_overflow(cdp, f"words open {width}")

            cdp.eval(
                "document.querySelector('#vocabulary-modal .vocab-term').value = '';"
                "document.querySelector('#vocabulary-modal .vocab-meaning').value = '';"
            )
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-term').focus()")
            cdp.send("Input.insertText", {"text": term})
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-meaning').focus()")
            cdp.send("Input.insertText", {"text": meaning})
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-save').click()")

            _wait_until(
                cdp,
                "document.querySelector('#vocabulary-modal .vocab-feedback')?.textContent === 'Added to vocabulary.' && "
                f"[...document.querySelectorAll('#vocabulary-modal .vocab-item-term')].some((n) => n.textContent === '{term}')",
            )
            meanings = cdp.eval(
                "[...document.querySelectorAll('#vocabulary-modal .vocab-item-meaning')].map((n) => n.textContent)"
            )
            self.assertIn(meaning, meanings)
            self._assert_no_horizontal_overflow(cdp, f"words saved {width}")

            study._press(cdp, "Escape")
            _wait_until(cdp, _WORDS_HIDDEN)

        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed reqs: {cdp.failed_reqs}")


if __name__ == "__main__":
    unittest.main()
