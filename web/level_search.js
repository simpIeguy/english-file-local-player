"use strict";

/* Level search — modal text search across one level's books and media.
 *
 * Usage (the parent owns the #level-search.modal.hidden container and the Esc
 * key handling):
 *     import { createLevelSearch } from "./level_search.js";
 *     const search = createLevelSearch(document.getElementById("level-search"), {
 *       onPage(book, page) { ... },        // show a PDF page
 *       onMedia(kind, id) { ... },         // play "audio" / "video" by id
 *       printedPage(page, book) { ... },   // printed page number, <= 0 = cover
 *     });
 *     search.open(manifest, epoch);        // manifest from GET /api/levels/{id}
 *     search.close();
 *
 * Results merge two sources, appended incrementally:
 *   1. a local, case-insensitive scan of the manifest transcripts for
 *      audio and video entries;
 *   2. sequential PDF batches POSTed to
 *      /api/levels/{level_id}/books/{book}/search, following `next` until it
 *      is null or a page cap is reached.
 *
 * The module keeps no state between sessions, never injects server text as
 * HTML, and aborts any in-flight request on close() or a new search.
 */

import { apiFetch } from "./api.js";

const MAX_RESULTS = 100;
const BOOK_ORDER = ["sb", "wb", "tg"];
const BOOK_LABELS = { sb: "Student's Book", wb: "Workbook", tg: "Teacher's Guide" };
const SNIPPET_BEFORE = 45;
const SNIPPET_AFTER = 60;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function collapse(text) {
  return String(text == null ? "" : text).replace(/\s+/g, " ").trim();
}

function makeSnippet(text, needle) {
  const flat = collapse(text);
  const pos = flat.toLowerCase().indexOf(needle.toLowerCase());
  if (pos < 0) return flat.slice(0, SNIPPET_BEFORE + needle.length + SNIPPET_AFTER);
  const left = Math.max(0, pos - SNIPPET_BEFORE);
  const right = Math.min(flat.length, pos + needle.length + SNIPPET_AFTER);
  return (left > 0 ? "\u2026" : "") + flat.slice(left, right) + (right < flat.length ? "\u2026" : "");
}

/* Append `text` as plain text, wrapping case-insensitive matches of `needle`
 * in <mark> nodes. Built from text nodes only, so server text is never HTML. */
function appendHighlighted(parent, text, needle) {
  const hay = String(text || "");
  const find = String(needle || "").toLowerCase();
  if (!find) {
    parent.appendChild(document.createTextNode(hay));
    return;
  }
  const low = hay.toLowerCase();
  let from = 0;
  let at = low.indexOf(find, from);
  while (at !== -1) {
    if (at > from) parent.appendChild(document.createTextNode(hay.slice(from, at)));
    const mark = document.createElement("mark");
    mark.textContent = hay.slice(at, at + find.length);
    parent.appendChild(mark);
    from = at + find.length;
    at = low.indexOf(find, from);
  }
  if (from < hay.length) parent.appendChild(document.createTextNode(hay.slice(from)));
}

export function createLevelSearch(root, options) {
  if (!root || typeof root.appendChild !== "function") {
    return { open: function () {}, close: function () {} };
  }

  const opts = options || {};
  const onPage = typeof opts.onPage === "function" ? opts.onPage : function () {};
  const onMedia = typeof opts.onMedia === "function" ? opts.onMedia : function () {};
  const printedPage =
    typeof opts.printedPage === "function" ? opts.printedPage : function (page) { return page; };

  // ------------------------------------------------------------------- DOM
  root.replaceChildren();

  const box = el("div", "ls-box");
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-modal", "true");
  box.setAttribute("aria-labelledby", "ls-title");

  const head = el("div", "ls-head");
  const title = el("span", "ls-title", "Search level");
  title.id = "ls-title";
  const closeBtn = el("button", "ls-close", "\u2715");
  closeBtn.type = "button";
  closeBtn.setAttribute("aria-label", "Close search");
  closeBtn.title = "Close (Esc)";
  head.append(title, closeBtn);

  const form = el("form", "ls-form");
  form.setAttribute("aria-label", "Search this level");

  const input = el("input", "ls-input");
  input.type = "search";
  input.maxLength = 160;
  input.placeholder = "Search text in this level\u2026";
  input.setAttribute("aria-label", "Search text");
  input.autocomplete = "off";
  input.spellcheck = false;

  const submit = el("button", "ls-submit primary", "Search");
  submit.type = "submit";

  const cancel = el("button", "ls-cancel", "Cancel");
  cancel.type = "button";

  form.append(input, submit, cancel);

  const status = el("div", "ls-status");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");

  const empty = el("p", "ls-empty", "Type a word or phrase, then press Search.");

  const results = el("div", "ls-results");
  results.setAttribute("role", "list");
  results.setAttribute("aria-label", "Search results");

  box.append(head, form, status, empty, results);
  root.appendChild(box);
  root.classList.add("hidden");

  // ----------------------------------------------------------------- state
  let manifest = null;
  let epoch = 1;
  let controller = null;
  let items = [];
  let rendered = 0;
  let truncated = false;
  let lastQuery = "";
  let lastFocus = null;

  // --------------------------------------------------------------- helpers
  function setStatus(text) {
    status.textContent = text || "";
  }

  function showEmpty(text) {
    empty.textContent = text;
    empty.classList.remove("hidden");
  }

  function hideEmpty() {
    empty.classList.add("hidden");
  }

  function setBusy(busy) {
    submit.disabled = busy;
    input.setAttribute("aria-busy", busy ? "true" : "false");
  }

  function abortActive() {
    if (controller) {
      try {
        controller.abort();
      } catch (e) {
        /* ignore */
      }
      controller = null;
    }
  }

  function pageLabel(book, page) {
    let n;
    try {
      n = Number(printedPage(page, book));
    } catch (e) {
      n = NaN;
    }
    return Number.isFinite(n) && n > 0 ? String(n) : "Cover";
  }

  function searchableBooks() {
    const info = (manifest && manifest.books) || {};
    const keysHidden = !!(manifest && manifest.keys_hidden);
    return BOOK_ORDER.filter(function (book) {
      if (book === "tg" && keysHidden) return false;
      return !!info[book];
    });
  }

  // ---------------------------------------------------------------- render
  function buildResult(item) {
    const row = el("div", "ls-result-item");
    row.setAttribute("role", "listitem");

    const btn = el("button", "ls-result");
    btn.type = "button";

    const isMedia = item.type === "media";
    const headEl = el("span", "ls-result-head");
    const kind = el(
      "span",
      "ls-result-kind " + (isMedia ? "ls-kind-media" : "ls-kind-page"),
      isMedia
        ? (item.media === "audio" ? "Audio" : "Video")
        : (BOOK_LABELS[item.book] || item.book)
    );
    let whereText;
    if (isMedia) {
      whereText = item.label || item.id;
    } else {
      const printed = pageLabel(item.book, item.page);
      whereText = printed === "Cover" ? "Cover" : "Page " + printed;
    }
    const where = el("span", "ls-result-where", whereText);
    headEl.append(kind, where);

    const snippet = el("span", "ls-result-snippet");
    appendHighlighted(snippet, item.snippet, lastQuery);

    btn.append(headEl, snippet);
    btn.addEventListener("click", function () {
      select(item);
    });

    row.appendChild(btn);
    return row;
  }

  function appendPending() {
    for (let i = rendered; i < items.length; i += 1) {
      results.appendChild(buildResult(items[i]));
    }
    rendered = items.length;
  }

  function resetResults() {
    items = [];
    rendered = 0;
    truncated = false;
    results.replaceChildren();
    hideEmpty();
  }

  function progressStatus() {
    const n = items.length;
    setStatus(n > 0 ? "Searching\u2026 " + n + (n === 1 ? " result" : " results") : "Searching\u2026");
  }

  function finishStatus(failed, changed, coverage) {
    if (changed) {
      resetResults();
      setStatus("Library changed \u2014 reopen the library, then search again.");
      return;
    }
    const n = items.length;
    let msg;
    if (failed) {
      msg = n > 0
        ? "Search stopped early \u2014 " + n + (n === 1 ? " result" : " results") + " shown."
        : "Search failed. Please try again.";
    } else if (n === 0) {
      msg = "No results.";
    } else {
      msg = n + (n === 1 ? " result" : " results");
      if (truncated) msg += " (first " + MAX_RESULTS + " shown)";
    }
    if (coverage.length) msg += " " + coverage.join(" · ");
    setStatus(msg);
  }

  // ------------------------------------------------------------- searching
  function addLocalResults(list, media, needle) {
    if (!Array.isArray(list) || !needle) return;
    const find = needle.toLowerCase();
    for (let i = 0; i < list.length; i += 1) {
      if (items.length >= MAX_RESULTS) {
        truncated = true;
        return;
      }
      const entry = list[i] || {};
      const transcript = collapse(entry.transcript);
      if (!transcript || transcript.toLowerCase().indexOf(find) < 0) continue;
      items.push({
        type: "media",
        media: media,
        id: entry.id,
        label: entry.label || entry.id,
        snippet: makeSnippet(transcript, needle),
      });
    }
  }

  async function runSearch(rawQuery) {
    const query = collapse(rawQuery);
    if (!query) {
      setStatus("Enter search text.");
      try {
        input.focus();
      } catch (e) {
        /* ignore */
      }
      return;
    }

    abortActive();
    const ctrl = new AbortController();
    controller = ctrl;
    const signal = ctrl.signal;

    lastQuery = query;
    input.value = query;
    resetResults();
    setBusy(true);
    progressStatus();

    const levelId = manifest ? manifest.level_id : null;
    if (!levelId) {
      setBusy(false);
      setStatus("No level is open.");
      return;
    }

    addLocalResults(manifest.audio, "audio", query);
    addLocalResults(manifest.video, "video", query);
    appendPending();
    if (items.length) progressStatus();

    const coverage = [];
    let failed = false;
    let changed = false;

    const books = searchableBooks();
    searchBooks:
    for (let b = 0; b < books.length; b += 1) {
      const book = books[b];
      if (signal.aborted || truncated) break;
      let start = 1;
      let textPages = 0;
      let counted = true;
      while (start != null) {
        if (signal.aborted || truncated) break;

        const url =
          "/api/levels/" + encodeURIComponent(levelId) +
          "/books/" + encodeURIComponent(book) + "/search";
        let response;
        try {
          response = await apiFetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ query: query, start: start, epoch: epoch }),
            signal: signal,
          });
        } catch (err) {
          if (signal.aborted || (err && err.name === "AbortError")) return;
          failed = true;
          break searchBooks;
        }
        if (signal.aborted) return;

        if (response.status === 409) {
          changed = true;
          break searchBooks;
        }
        if (response.status === 403) break; // book locked or hidden: skip it
        if (!response.ok) {
          failed = true;
          break searchBooks;
        }

        let data;
        try {
          data = await response.json();
        } catch (err) {
          if (signal.aborted) return;
          failed = true;
          break searchBooks;
        }
        if (signal.aborted) return;

        const label = book.toUpperCase();
        if (data.restricted) {
          coverage.push(label + " — PDF restricts copying");
        } else {
          counted = counted && Number.isInteger(data.text_pages);
          if (counted) textPages += data.text_pages;
          const total = manifest.books[book].pages;
          if (counted && data.next == null && textPages < total) {
            coverage.push(label + (textPages ? " — searchable text on " + textPages + "/" + total + " pages" : " — no searchable text"));
          }
        }
        const hits = (data && data.hits) || [];
        for (let h = 0; h < hits.length; h += 1) {
          if (items.length >= MAX_RESULTS) {
            truncated = true;
            break;
          }
          items.push({
            type: "page",
            book: book,
            page: Number(hits[h].page),
            snippet: String(hits[h].snippet || ""),
          });
        }
        appendPending();
        progressStatus();

        const next = data && data.next != null ? Number(data.next) : null;
        start = data.restricted || next == null || !(next > start) ? null : next;
      }
    }

    if (signal.aborted) return;
    setBusy(false);
    if (!changed && !failed && items.length === 0) {
      showEmpty(coverage.length ? "No matches in available text or transcripts." : "No matches found.");
    }
    finishStatus(failed, changed, coverage);
  }

  function select(item) {
    close();
    if (item.type === "media") onMedia(item.media, item.id);
    else onPage(item.book, item.page);
  }

  // ------------------------------------------------------------ open/close
  function open(nextManifest, nextEpoch) {
    manifest = nextManifest || null;
    const parsedEpoch = nextEpoch == null ? 1 : Number(nextEpoch);
    epoch = Number.isFinite(parsedEpoch) ? parsedEpoch : 1;

    abortActive();
    setBusy(false);
    resetResults();
    input.value = "";
    setStatus("");
    showEmpty("Type a word or phrase, then press Search.");

    lastFocus = document.activeElement;
    root.classList.remove("hidden");
    try {
      input.focus();
      input.select();
    } catch (e) {
      /* ignore */
    }
  }

  function close() {
    abortActive();
    setBusy(false);
    items = [];
    rendered = 0;
    truncated = false;
    results.replaceChildren();
    root.classList.add("hidden");
    if (lastFocus && document.contains(lastFocus) && typeof lastFocus.focus === "function") {
      try {
        lastFocus.focus();
      } catch (e) {
        /* ignore */
      }
    }
    lastFocus = null;
  }

  // --------------------------------------------------------------- wiring
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    runSearch(input.value);
  });

  cancel.addEventListener("click", close);
  closeBtn.addEventListener("click", close);

  root.addEventListener("click", function (event) {
    if (event.target === root) close();
  });

  return { open: open, close: close };
}
