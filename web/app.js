"use strict";

/* English File local player — Gate 4B front-end.
 *
 * Fixes the 8 reported UI bugs, adds the Text-box tool (T), Split-View and a
 * strict interaction finite-state machine (cursor / pen / highlighter / eraser
 * / text / pinning), plus fullscreen.  Everything is local: manifests, page
 * rasters, media and user state (SQLite) all come from the same FastAPI app.
 */

import { PageAnnotations, TextBoxLayer } from "./overlay.js";

const BASE_SCALE = { 1: 2.0, 2: 1.5 }; // fixed raster resolution at 100%
const HI_RES_SCALE = 2.8;              // swapped in when zoomed past 180% (bug 7)
const HI_RES_THRESHOLD = 180;
const MIN_ZOOM = 75;                   // bug 7: 75% .. 400%
const MAX_ZOOM = 400;
const ZOOM_STEP_BUTTON = 25;
const ZOOM_STEP_WHEEL = 15;
const LS_KEY = "ef_state_v3";

const $ = (id) => document.getElementById(id);

const el = {
  levelSelect: $("level-select"),
  bookToggle: $("book-toggle"),
  unitSelect: $("unit-select"),
  calibrateBtn: $("calibrate-btn"),
  prevPage: $("prev-page"),
  pageInput: $("page-input"),
  pageTotal: $("page-total"),
  nextPage: $("next-page"),
  viewToggle: $("view-toggle"),
  zoomOut: $("zoom-out"),
  zoomValue: $("zoom-value"),
  zoomIn: $("zoom-in"),
  zoomFit: $("zoom-fit"),
  zoomWidth: $("zoom-width"),
  drawToggle: $("draw-toggle"),
  drawHide: $("draw-hide"),
  drawToolbar: $("draw-toolbar"),
  splitToggle: $("split-toggle"),
  setupBtn: $("setup-btn"),
  setupModal: $("setup-modal"),
  setupClose: $("setup-close"),
  setupPath: $("setup-path"),
  setupBrowse: $("setup-browse"),
  setupError: $("setup-error"),
  setupScan: $("setup-scan"),
  setupCancel: $("setup-cancel"),
  setupProgress: $("setup-progress"),
  setupBarFill: $("setup-bar-fill"),
  setupStatus: $("setup-status"),
  fsBtn: $("fs-btn"),
  toolModes: $("tool-modes"),
  toolColors: $("tool-colors"),
  toolSizes: $("tool-sizes"),
  undoBtn: $("undo-btn"),
  clearBtn: $("clear-btn"),
  viewer: $("viewer"),
  pages: $("pages"),
  viewerStatus: $("viewer-status"),
  splitPane: $("split-pane"),
  splitBook: $("split-book"),
  splitPrev: $("split-prev"),
  splitPage: $("split-page"),
  splitTotal: $("split-total"),
  splitNext: $("split-next"),
  splitSync: $("split-sync"),
  splitAuto: $("split-auto"),
  splitZoomOut: $("split-zoom-out"),
  splitZoomValue: $("split-zoom-value"),
  splitZoomIn: $("split-zoom-in"),
  splitZoomFit: $("split-zoom-fit"),
  splitHandle: $("split-handle"),
  splitViewer: $("split-viewer"),
  splitPages: $("split-pages"),
  sidebar: $("sidebar"),
  sidebarHandle: $("sidebar-handle"),
  sidebarCollapse: $("sidebar-collapse"),
  sidebarEdge: $("sidebar-edge"),
  audioEdge: $("audio-edge"),
  audioEdgeLabel: $("audio-edge-label"),
  drawEdge: $("draw-edge"),
  tabAudio: $("tab-audio"),
  tabVideo: $("tab-video"),
  tabKeys: $("tab-keys"),
  audioBar: $("audio-bar"),
  audioClose: $("audio-close"),
  abTitle: $("ab-title"),
  abAudio: $("ab-audio"),
  abBack: $("ab-back"),
  abFwd: $("ab-fwd"),
  pinHint: $("pin-hint"),
  videoModal: $("video-modal"),
  vmTitle: $("vm-title"),
  vmClose: $("vm-close"),
  vmVideo: $("vm-video"),
  vmSubs: $("vm-subs"),
};

const state = {
  levelId: null,
  book: "sb",
  page: 1,
  view: 1,
  zoomMode: "fit",   // fit | width | custom
  zoomPct: 100,
  tool: "cursor",    // cursor | pen | highlighter | eraser | text
  color: "#3b82f6",
  size: "M",
  sidebarCollapsed: false,
  sidebarW: 360,
  drawVisible: true,
  splitActive: false,
  splitBook: "tg",
  splitPage: 1,
  splitAuto: true,
  splitZoomMode: "fit",
  splitZoomPct: 100,
  splitRatio: 50,
  scope: { audio: "unit", video: "unit" },
  filter: { audio: "", video: "" },
};

let manifest = null;
let audioById = new Map();
let videoById = new Map();
let bookPages = {};
let annos = [];
let textLayers = [];
let activeAnno = null;
let aspect = 0;
let splitAspect = 0;
let pendingPin = null;      // { media_type, media_id, label }
let hasTrack = false;
let audioBarOpen = false;
let savePageTimer = null;
let prevViewBeforeSplit = 1;
let levelLoadSeq = 0;

/* Gate 7: ResizeObserver callbacks must never resize the observed elements in
 * the same frame ("ResizeObserver loop completed with undelivered
 * notifications").  All work is coalesced into one requestAnimationFrame and
 * de-duplicated by a flag. */
let _layoutRaf = null;
function scheduleRelayout() {
  if (_layoutRaf != null) return;
  _layoutRaf = requestAnimationFrame(() => {
    _layoutRaf = null;
    relayout();
    relayoutSplit();
  });
}

let _scaleRaf = null;
const _scaleTargets = new Set();
const pageScaleObserver = new ResizeObserver((entries) => {
  for (const e of entries) _scaleTargets.add(e.target);
  if (_scaleRaf != null) return;
  _scaleRaf = requestAnimationFrame(() => {
    _scaleRaf = null;
    const targets = Array.from(_scaleTargets);
    _scaleTargets.clear();
    for (const t of targets) if (t.isConnected) setPageScale(t);
  });
});

/* Re-arm the observer on every live page after a disconnect. */
function refreshPageScaleObservers() {
  pageScaleObserver.disconnect();
  for (const wrap of el.pages.querySelectorAll(".page-wrap")) pageScaleObserver.observe(wrap);
  for (const wrap of el.splitPages.querySelectorAll(".page-wrap")) pageScaleObserver.observe(wrap);
}

/* ------------------------------------------------------------------ helpers */
function encodeRelPath(rel) {
  return String(rel).split("/").map(encodeURIComponent).join("/");
}

function mediaUrl(relPath) { return "/api/media/" + encodeRelPath(relPath); }

function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

function setPageScale(wrap) {
  if (!wrap) return;
  const w = wrap.clientWidth;
  if (w) {
    wrap.style.setProperty("--page-scale", (w / 700).toFixed(3));
    // --page-w (px) drives the "ink on paper" text size (Text tool) so typed
    // answers scale 1:1 with the textbook type at every zoom level.
    wrap.style.setProperty("--page-w", w + "px");
  }
}

function setAudioBar(open) {
  audioBarOpen = !!open;
  el.audioBar.classList.toggle("hidden", !audioBarOpen);
  updateAudioEdge();
}

// The little ▲ 🎵 tab that lives on the bottom edge while the bar is collapsed.
function updateAudioEdge() {
  const visible = hasTrack && !audioBarOpen;
  el.audioEdge.classList.toggle("hidden", !visible);
  // Gate 7: reserve bottom padding under the page only while the tab shows.
  document.body.classList.toggle("audio-edge-open", visible);
  const label = el.abTitle.textContent || "";
  el.audioEdgeLabel.textContent = (label && label !== "No track selected") ? label : "";
}

function setSidebarCollapsed(collapsed) {
  state.sidebarCollapsed = !!collapsed;
  el.sidebar.classList.toggle("collapsed", state.sidebarCollapsed);
  document.body.classList.toggle("sidebar-collapsed", state.sidebarCollapsed);
  el.sidebarEdge.classList.toggle("hidden", !state.sidebarCollapsed);
  el.sidebarHandle.classList.toggle("hidden", state.sidebarCollapsed);
  saveLocal();
  setTimeout(relayout, 180);
}

/* Gate 6B #7: sidebar width is a CSS variable, persisted in localStorage. */
function applySidebarWidth() {
  state.sidebarW = clamp(Number(state.sidebarW) || 360, 280, 680);
  document.documentElement.style.setProperty("--sidebar-w", state.sidebarW + "px");
  relayout();
}

/* Gate 6B #6: split panes share the row by flex-grow (both basis 0). */
function applySplitRatio() {
  state.splitRatio = clamp(Number(state.splitRatio) || 50, 20, 80);
  el.viewer.style.flexGrow = String(state.splitRatio);
  el.splitPane.style.flexGrow = String(100 - state.splitRatio);
  relayout();
  relayoutSplit();
}

function saveLocal() {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify({
      levelId: state.levelId, book: state.book, page: state.page, view: state.view,
      zoomMode: state.zoomMode, zoomPct: state.zoomPct, tool: state.tool,
      color: state.color, size: state.size, sidebarCollapsed: state.sidebarCollapsed,
      sidebarW: state.sidebarW, drawVisible: state.drawVisible,
      splitZoomMode: state.splitZoomMode, splitZoomPct: state.splitZoomPct,
      splitRatio: state.splitRatio,
    }));
  } catch (e) { /* ignore */ }
}

function loadLocal() {
  try {
    const raw = localStorage.getItem(LS_KEY);
    if (!raw) return;
    const s = JSON.parse(raw);
    for (const k of ["levelId", "book", "page", "view", "zoomMode", "zoomPct",
      "tool", "color", "size", "sidebarCollapsed", "sidebarW", "drawVisible",
      "splitZoomMode", "splitZoomPct", "splitRatio"]) {
      if (s[k] !== undefined) state[k] = s[k];
    }
    if (typeof state.page !== "number" || state.page < 1) state.page = 1;
    if (state.view !== 1 && state.view !== 2) state.view = 1;
    state.zoomPct = clamp(Number(state.zoomPct) || 100, MIN_ZOOM, MAX_ZOOM);
    state.sidebarW = clamp(Number(state.sidebarW) || 360, 280, 680);
    state.splitZoomPct = clamp(Number(state.splitZoomPct) || 100, MIN_ZOOM, MAX_ZOOM);
    state.splitRatio = clamp(Number(state.splitRatio) || 50, 20, 80);
    if (!["cursor", "pen", "highlighter", "eraser", "text"].includes(state.tool)) state.tool = "cursor";
  } catch (e) { /* ignore corrupt storage */ }
}

function status(msg) {
  el.viewerStatus.textContent = msg || "";
  // Bug 8: an empty status line must not add height (it would create a stray
  // scrollbar on #viewer even while the page fits).
  el.viewerStatus.classList.toggle("hidden", !msg);
}

/* --------------------------------------------------------------- level load */
async function loadLevels() {
  const res = await fetch("/api/levels");
  const levels = await res.json();
  el.levelSelect.innerHTML = "";
  for (const lvl of levels) {
    const opt = document.createElement("option");
    opt.value = lvl.level_id;
    opt.textContent = lvl.display_name || lvl.level_id;
    el.levelSelect.appendChild(opt);
  }
  if (!levels.length) {
    status("No levels found. Run the indexer (python -m src.indexer) first.");
    return null;
  }
  const wanted = state.levelId || levels[0].level_id;
  state.levelId = levels.some((l) => l.level_id === wanted) ? wanted : levels[0].level_id;
  el.levelSelect.value = state.levelId;
  return levels;
}

async function loadLevel(levelId) {
  // Gate 7: a slow earlier request must never clobber a newer level.
  const seq = ++levelLoadSeq;
  const res = await fetch(`/api/levels/${encodeURIComponent(levelId)}`);
  if (!res.ok) { status(`Could not load level ${levelId} (HTTP ${res.status}).`); return; }
  const data = await res.json();
  if (seq !== levelLoadSeq) return;
  manifest = data;
  state.levelId = manifest.level_id;

  audioById = new Map((manifest.audio || []).map((a) => [a.id, a]));
  videoById = new Map((manifest.video || []).map((v) => [v.id, v]));
  if (!manifest.books || !manifest.books[state.book]) {
    state.book = Object.keys(manifest.books || {})[0] || "sb";
  }

  fillUnits();
  syncBookButtons();
  syncViewButtons();
  syncToolButtons();
  syncScopeButtons();
  initBookPages();
  applyBookState();
  updateCalibrateBtn();
  applyDrawVisibility();
  syncZoomButtons();

  renderPages();
  syncUnitForCurrentPage();
  renderSidebar();
  if (state.splitActive) renderSplitPages();
}

function fillUnits() {
  el.unitSelect.innerHTML = "";
  for (const u of manifest.units || []) {
    const opt = document.createElement("option");
    opt.value = u.unit_id;
    opt.textContent = `${u.unit_id} · ${u.title || ""}`.trim();
    el.unitSelect.appendChild(opt);
  }
}

function unitInfo(unitId) {
  return (manifest && (manifest.units || []).find((u) => u.unit_id === unitId)) || null;
}

// Page of a unit in the currently open book, falling back to the TG page.
function unitPageFor(unitId) {
  const unit = unitInfo(unitId);
  if (!unit) return null;
  if (state.book === "tg") return unit.tg_page_start;
  if (state.book === "wb") return unit.wb_page_start || unit.tg_page_start;
  return unit.sb_page_start || unit.tg_page_start;
}

// Jump the main viewer to the first page of a unit (used when the unit
// selector changes) so picking PE1 opens its Student Book page.
function gotoUnitPage(unitId) {
  const target = unitPageFor(unitId);
  if (target == null) return false;
  gotoPage(target);
  return true;
}

function activeUnit() {
  const v = el.unitSelect.value;
  if (v) return v;
  const units = (manifest && manifest.units) || [];
  return units.length ? units[0].unit_id : "";
}

const UNIT_FIELD = { sb: "sb_page_start", wb: "wb_page_start", tg: "tg_page_start" };

// Which unit does a given page belong to?  Works whenever the book carries real
// page starts (TOC-derived for 01/02/04, calibrated for 03 and 05..08) — we do
// NOT require a user offset to exist, which is what used to freeze the unit.
function detectUnitForPage(book, page) {
  if (!manifest) return null;
  const field = UNIT_FIELD[book] || "sb_page_start";
  const cands = (manifest.units || [])
    .map((u) => ({ id: u.unit_id, start: u[field] }))
    .filter((c) => c.start != null)
    .sort((a, b) => a.start - b.start);
  let chosen = null;
  for (const c of cands) {
    if (c.start <= page) chosen = c.id;
    else break;
  }
  return chosen;
}

// Keep #unit-select (and the Audio / Video / Keys tabs) in step with the page.
function syncUnitForCurrentPage() {
  const detected = detectUnitForPage(state.book, state.page);
  if (!detected || detected === el.unitSelect.value) return;
  const opt = Array.from(el.unitSelect.options).find((o) => o.value === detected);
  if (!opt) return;
  el.unitSelect.value = detected;
  renderSidebar();
  if (state.splitActive && state.splitAuto) splitGotoUnit(detected);
}

function pageCount(book) {
  const b = book || state.book;
  const info = manifest && manifest.books && manifest.books[b];
  return info && info.pages ? info.pages : 1;
}

function initBookPages() {
  bookPages = {};
  const bs = (manifest && manifest.book_state) || {};
  for (const book of Object.keys((manifest && manifest.books) || {})) {
    bookPages[book] = (bs[book] && bs[book].last_page) || 1;
  }
}

function applyBookState() {
  const total = pageCount();
  state.page = clamp(bookPages[state.book] || 1, 1, total);
}

function syncBookButtons() {
  for (const btn of el.bookToggle.querySelectorAll("button")) {
    const book = btn.dataset.book;
    const avail = !!(manifest && manifest.books && manifest.books[book]);
    btn.classList.toggle("active", book === state.book);
    btn.disabled = !avail;
  }
}

function syncViewButtons() {
  for (const btn of el.viewToggle.querySelectorAll("button")) {
    btn.classList.toggle("active", Number(btn.dataset.view) === state.view);
  }
}

function syncToolButtons() {
  for (const btn of el.toolModes.querySelectorAll("button")) {
    btn.classList.toggle("active", btn.dataset.tool === state.tool);
  }
  for (const btn of el.toolColors.querySelectorAll("button")) {
    btn.classList.toggle("active", btn.dataset.color === state.color);
  }
  for (const btn of el.toolSizes.querySelectorAll("button")) {
    btn.classList.toggle("active", btn.dataset.size === state.size);
  }
}

function syncScopeButtons() {
  for (const panel of [el.tabAudio, el.tabVideo]) {
    const scope = panel.querySelector(".mini-toggle");
    if (!scope) continue;
    const kind = panel.id === "tab-audio" ? "audio" : "video";
    for (const btn of scope.querySelectorAll("button")) {
      btn.classList.toggle("active", btn.dataset.scope === state.scope[kind]);
    }
  }
}

function syncZoomButtons() {
  el.zoomFit.classList.toggle("active", state.zoomMode === "fit");
  el.zoomWidth.classList.toggle("active", state.zoomMode === "width");
}

/* ------------------------------------------------------------------ paging */
function updatePager() {
  const total = pageCount();
  state.page = clamp(state.page, 1, total);
  el.pageTotal.textContent = "/ " + total;
  el.pageInput.value = String(state.page);
  el.pageInput.max = String(total);
  el.prevPage.disabled = state.page <= 1;
  el.nextPage.disabled = state.page >= total;
}

function schedulePageSave() {
  if (!state.levelId) return;
  if (savePageTimer) clearTimeout(savePageTimer);
  savePageTimer = setTimeout(savePageNow, 350);
}

async function savePageNow() {
  if (!state.levelId) return;
  try {
    await fetch(`/api/state/${encodeURIComponent(state.levelId)}/${state.book}/page`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ last_page: state.page }),
    });
  } catch (e) { /* ignore */ }
}

function gotoPage(n, fromInput) {
  const total = pageCount();
  const target = clamp(Math.round(Number(n) || 1), 1, total);
  if (target === state.page && !fromInput) { updatePager(); syncUnitForCurrentPage(); return; }
  state.page = target;
  bookPages[state.book] = target;
  renderPages();
  syncUnitForCurrentPage();
  schedulePageSave();
  saveLocal();
}

function setBook(book) {
  if (!manifest || !manifest.books || !manifest.books[book]) return;
  if (book === state.book) return;
  finishAllTextEditing();
  bookPages[state.book] = state.page;
  savePageNow();
  state.book = book;
  state.page = clamp(bookPages[book] || 1, 1, pageCount());
  syncBookButtons();
  updateCalibrateBtn();
  renderPages();
  syncUnitForCurrentPage();
  renderSidebar();
  saveLocal();
}

function setView(v) {
  const next = v === 2 ? 2 : 1;
  if (next === state.view) return;
  state.view = next;
  syncViewButtons();
  renderPages();
  saveLocal();
}

/* -------------------------------------------------------------- rendering */
function renderPages() {
  for (const a of annos) a.destroy();
  annos = [];
  for (const t of textLayers) t.destroy();
  textLayers = [];
  activeAnno = null;
  // Gate 7: stop observing the page wraps we are about to destroy, then
  // re-arm once the new ones exist (avoids "ResizeObserver loop" errors).
  pageScaleObserver.disconnect();
  el.pages.innerHTML = "";
  if (!manifest) return;

  const total = pageCount();
  const baseScale = BASE_SCALE[state.view] || 2.0;
  const count = state.view;
  let shown = 0;

  for (let i = 0; i < count; i++) {
    const page = state.page + i;
    if (page > total) break;
    shown++;

    const wrap = document.createElement("div");
    wrap.className = "page-wrap";
    wrap.dataset.page = String(page);

    const img = document.createElement("img");
    img.className = "page-img";
    img.alt = `${state.book.toUpperCase()} page ${page}`;
    img.draggable = false;
    img.dataset.scale = String(baseScale);
    img.addEventListener("load", () => {
      if (!aspect && img.naturalHeight) { aspect = img.naturalWidth / img.naturalHeight; relayout(); }
    });
    img.addEventListener("error", () => { status(`Failed to render ${state.book.toUpperCase()} page ${page}.`); });
    img.src = `/api/levels/${encodeURIComponent(state.levelId)}/books/${state.book}/page/${page}?scale=${baseScale}`;
    wrap.appendChild(img);

    const anno = new PageAnnotations(wrap, {
      levelId: state.levelId, book: state.book, page, tool: state.tool,
      color: state.color, size: state.size,
      getMode: () => (pendingPin ? "pin" : state.tool),
      onPinActivate: (pin) => onPinActivate(pin),
      onPinDelete: (pin) => onPinDelete(pin),
      onFocus: () => { activeAnno = anno; },
      onDirty: () => { activeAnno = anno; },
    });
    anno.setDrawing(true);
    annos.push(anno);

    const tlayer = new TextBoxLayer(wrap, {
      levelId: state.levelId, book: state.book, page,
      getColor: () => state.color,
      getSize: () => state.size,
      getMode: () => (pendingPin ? "pin" : state.tool),
      // Gate 7: text edits must not hijack the undo target — only a real
      // pen/highlighter stroke (PageAnnotations) updates activeAnno.
    });
    textLayers.push(tlayer);

    wrap.addEventListener("click", (e) => onPageClick(e, wrap, anno, tlayer));
    el.pages.appendChild(wrap);

    anno.load();
    tlayer.load();
  }

  refreshPageScaleObservers();

  status(shown ? "" : "No page to display.");
  updatePager();
  relayout();
}

/* ------------------------------------------------------------------- zoom */
function desiredScale(pct) {
  const base = BASE_SCALE[state.view] || 2.0;
  return pct > HI_RES_THRESHOLD ? HI_RES_SCALE : base;
}

function applyImageScale(pct) {
  const want = desiredScale(pct);
  for (const wrap of el.pages.children) {
    const img = wrap.querySelector(".page-img");
    if (!img) continue;
    if (String(img.dataset.scale) === String(want)) continue;
    const page = wrap.dataset.page;
    img.dataset.scale = String(want);
    img.src = `/api/levels/${encodeURIComponent(state.levelId)}/books/${state.book}/page/${page}?scale=${want}`;
  }
}

function relayout() {
  const wraps = Array.from(el.pages.children);
  if (!wraps.length) return;
  const pad = 16;
  const gap = 12;
  const availW = Math.max(120, el.viewer.clientWidth - pad);
  const availH = Math.max(120, el.viewer.clientHeight - pad);
  const n = wraps.length;
  const a = aspect || 0.72;

  const fitW = Math.min((availW - gap * (n - 1)) / n, availH * a);
  const widthW = (availW - gap * (n - 1)) / n;

  let target;
  if (state.zoomMode === "width") target = widthW;
  else if (state.zoomMode === "custom") target = fitW * (state.zoomPct / 100);
  else target = fitW;
  target = Math.max(40, target);

  for (const w of wraps) {
    w.style.width = target + "px";
    setPageScale(w);
  }

  const pct = Math.max(1, Math.round((target / Math.max(1, fitW)) * 100));
  state.effectivePct = pct;
  el.zoomValue.textContent = pct + "%";
  syncZoomButtons();

  applyImageScale(pct);
  if (state.splitActive) relayoutSplit();
}

function setZoomMode(mode) {
  state.zoomMode = mode;
  if (mode === "fit") state.zoomPct = 100;
  relayout();
  saveLocal();
}

function nudgeZoom(delta) {
  const base = state.zoomMode === "fit" ? 100 : (state.effectivePct || state.zoomPct);
  state.zoomPct = clamp(Math.round(base + delta), MIN_ZOOM, MAX_ZOOM);
  state.zoomMode = "custom";
  relayout();
  saveLocal();
}

/* ------------------------------------------------------------- interaction */
function isPinning() { return !!pendingPin; }
function currentTool() { return state.tool; }

// UX fix: the cursor shape lives on #viewer as a single tool-* class (see
// styles.css); pin placement temporarily overrides it with tool-pin.
const TOOL_CURSOR_CLASSES = [
  "tool-cursor", "tool-pen", "tool-highlighter", "tool-eraser", "tool-text", "tool-pin",
];

function syncToolCursor() {
  const wanted = pendingPin ? "tool-pin" : `tool-${state.tool}`;
  for (const cls of TOOL_CURSOR_CLASSES) {
    el.viewer.classList.toggle(cls, cls === wanted);
  }
}

function setTool(tool) {
  state.tool = tool;
  for (const a of annos) a.setTool(tool);
  el.viewer.classList.toggle("text-mode", tool === "text");
  syncToolButtons();
  syncToolCursor();
  if (tool !== "cursor") finishAllTextEditing(false);
  if (pendingPin && tool !== "cursor") cancelPin();
  saveLocal();
}

function onPageClick(event, wrap, anno, tlayer) {
  if (event.target.closest(".tb-item")) return;
  const rect = wrap.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const x = clamp((event.clientX - rect.left) / rect.width, 0, 1);
  const y = clamp((event.clientY - rect.top) / rect.height, 0, 1);

  if (isPinning()) { placePin(x, y, wrap, anno); return; }
  if (state.tool === "text") {
    activeAnno = anno;
    tlayer.beginCreate(x, y);
  }
}

/* -------------------------------------------------------------------- pins */
function compactVideoLabel(v) {
  const raw = String(v.label || v.id);
  const compact = raw.replace(/\s*·\s*/g, "·");
  const m = compact.match(/^(\d+[AB])·(\d+)/);
  return m ? `${m[1]}·${m[2]}` : compact;
}

async function onPinActivate(pin) {
  // UX fix: a pin click plays its media with ANY tool selected (the badge
  // stops propagation on pointerdown, so no stroke/text box is created).
  if (pin.media_type === "audio") {
    const a = audioById.get(pin.media_id);
    if (a) playAudio(a);
  } else {
    const v = videoById.get(pin.media_id);
    if (v) openVideo(v);
  }
}

async function onPinDelete(pin) {
  if (!window.confirm(`Delete pin "${pin.label || pin.media_id}"?`)) return;
  try { await fetch(`/api/pins/${pin.id}`, { method: "DELETE" }); } catch (e) { /* ignore */ }
  for (const a of annos) a.removePin(pin.id);
}

function startPinPlacement(mediaType, mediaId, label) {
  finishAllTextEditing();
  // FSM: entering pin mode resets any drawing/text tool and disables the svg
  state.tool = "cursor";
  for (const a of annos) a.setTool("cursor");
  el.viewer.classList.toggle("text-mode", false);
  syncToolButtons();
  pendingPin = { media_type: mediaType, media_id: mediaId, label };
  el.pinHint.classList.remove("hidden");
  el.pinHint.textContent = `Click on page to place pin [${label}] — Esc to cancel`;
  el.viewer.classList.add("pinning");
  syncToolCursor();
}

function cancelPin() {
  if (!pendingPin) return false;
  pendingPin = null;
  el.pinHint.classList.add("hidden");
  el.viewer.classList.remove("pinning");
  syncToolCursor();
  return true;
}

async function placePin(x, y, wrap, anno) {
  const pending = pendingPin;
  const page = Number(wrap.dataset.page);
  cancelPin();                                    // back to base mode right away
  for (const a of annos) a.setTool("cursor");
  state.tool = "cursor";
  syncToolButtons();
  if (!pending) return;
  try {
    const res = await fetch("/api/pins", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        level_id: state.levelId, book: state.book, page, x, y,
        media_type: pending.media_type, media_id: pending.media_id, label: pending.label,
      }),
    });
    if (!res.ok) return;
    anno.addPin(await res.json());
  } catch (e) { /* ignore */ }
}

/* -------------------------------------------------------------------- text */
function finishAllTextEditing(save = true) {
  let done = false;
  for (const t of textLayers) if (t.finishEditing()) done = true;
  return done;
}

/* ----------------------------------------------------------- media playback */
function playAudio(audio) {
  el.abTitle.textContent = `${audio.label} · ${audio.unit_id || ""}`.trim();
  el.abAudio.src = mediaUrl(audio.rel_path);
  el.abAudio.play().catch(() => {});
  hasTrack = true;
  setAudioBar(true);
}

function openVideo(video) {
  el.vmTitle.textContent = video.label || video.id;
  el.vmVideo.src = mediaUrl(video.rel_path);
  el.videoModal.classList.remove("hidden");
  el.vmSubs.classList.toggle("hidden", !video.sub_rel_path);
  el.vmVideo.play().catch(() => {});
}

function closeVideo() {
  el.videoModal.classList.add("hidden");
  try { el.vmVideo.pause(); } catch (e) { /* ignore */ }
  el.vmVideo.removeAttribute("src");
  el.vmVideo.load();
}

/* ----------------------------------------------------------------- sidebar */
function renderSidebar() {
  renderAudioPanel();
  renderVideoPanel();
  renderKeysPanel();
}

function makeScopeToggle(kind) {
  const wrap = document.createElement("div");
  wrap.className = "mini-toggle";
  for (const scope of ["unit", "all"]) {
    const btn = document.createElement("button");
    btn.dataset.scope = scope;
    btn.textContent = scope === "unit" ? "Unit" : "All";
    btn.classList.toggle("active", state.scope[kind] === scope);
    btn.addEventListener("click", () => {
      state.scope[kind] = scope;
      syncScopeButtons();
      if (kind === "audio") renderAudioPanel(); else renderVideoPanel();
    });
    wrap.appendChild(btn);
  }
  return wrap;
}

function renderAudioPanel() {
  el.tabAudio.innerHTML = "";
  if (!manifest) return;

  const head = document.createElement("div");
  head.className = "panel-head";
  const h3 = document.createElement("h3");
  h3.textContent = "Audio";
  head.appendChild(h3);
  head.appendChild(makeScopeToggle("audio"));
  el.tabAudio.appendChild(head);

  const bookAudio = (manifest.audio || []).filter((a) => a.book === state.book);
  const unit = activeUnit();
  const fallbackIds = new Set();
  let list;
  if (state.scope.audio === "all") {
    list = bookAudio;
  } else {
    // Smart fallback for unbound Workbook audio: a track with no unit_id is
    // shown in the unit whose numeric prefix matches its file number
    // (1A/1B -> file 1).  Only labelled tracks (track_num present) qualify, so
    // the sequential 03 Workbook numbering never leaks into other units.
    const um = /^(\d{1,2})/.exec(unit || "");
    const unitFileNum = um ? Number(um[1]) : null;
    list = bookAudio.filter((a) => {
      if (a.unit_id === unit) return true;
      if (a.unit_id !== null) return false;
      if (unitFileNum === null) return false;
      if (a.track_num === null || a.track_num === undefined) return false;
      if (a.file_num !== unitFileNum) return false;
      fallbackIds.add(a.id);
      return true;
    });
  }

  const sub = document.createElement("div");
  sub.className = "panel-sub";
  sub.textContent = state.scope.audio === "all"
    ? `All ${bookAudio.length} tracks · ${state.book.toUpperCase()}`
    : `Unit ${unit || "—"} · ${list.length} track(s)`;
  el.tabAudio.appendChild(sub);

  let filterInput = null;
  if (state.scope.audio === "all") {
    const box = document.createElement("div");
    box.className = "filter-box";
    filterInput = document.createElement("input");
    filterInput.type = "search";
    filterInput.placeholder = "Filter: 3.12 / listening…";
    filterInput.value = state.filter.audio;
    box.appendChild(filterInput);
    el.tabAudio.appendChild(box);
  }

  if (!list.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "No audio for this selection.";
    el.tabAudio.appendChild(empty);
    return;
  }

  for (const a of list) {
    const card = document.createElement("div");
    card.className = "card audio-card";
    card.dataset.search = `${a.unit_id} ${a.label} ${a.id}`.toLowerCase();

    const row = document.createElement("div");
    row.className = "row";

    const label = document.createElement("div");
    label.className = "label";
    const unitBadge = document.createElement("span");
    unitBadge.className = "unit";
    if (fallbackIds.has(a.id)) {
      unitBadge.classList.add("file-badge");
      unitBadge.textContent = `File ${a.file_num}`;
      unitBadge.title = "Matched by file number (audio not bound to a unit)";
    } else if (a.unit_id) {
      unitBadge.textContent = a.unit_id;
    } else {
      unitBadge.classList.add("file-badge");
      unitBadge.textContent = a.file_num != null ? `File ${a.file_num}` : "—";
    }
    label.appendChild(unitBadge);
    label.appendChild(document.createTextNode(a.label || a.id));
    row.appendChild(label);

    const btns = document.createElement("div");
    btns.className = "card-btns";

    const play = document.createElement("button");
    play.className = "mini play-btn";
    play.title = "Play track";
    play.setAttribute("aria-label", "Play track");
    play.innerHTML = '<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M4 2.5 13 8 4 13.5Z" fill="currentColor"/></svg>';
    play.addEventListener("click", () => playAudio(a));
    btns.appendChild(play);

    const pin = document.createElement("button");
    pin.className = "pin-btn";
    pin.textContent = "📌";
    pin.title = "Place this track as a pin on the page";
    pin.addEventListener("click", (e) => { e.stopPropagation(); startPinPlacement("audio", a.id, a.label || a.id); });
    btns.appendChild(pin);

    row.appendChild(btns);
    card.appendChild(row);

    if (a.transcript) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Transcript";
      details.appendChild(summary);
      const body = document.createElement("div");
      body.className = "text-body transcript-body";
      body.innerHTML = formatTranscriptHtml(a.transcript);
      details.appendChild(body);
      card.appendChild(details);
    }
    el.tabAudio.appendChild(card);
  }

  if (filterInput) {
    filterInput.addEventListener("input", () => {
      state.filter.audio = filterInput.value.trim().toLowerCase();
      filterCards(el.tabAudio);
    });
    if (state.filter.audio) filterCards(el.tabAudio);
  }
}

function renderVideoPanel() {
  el.tabVideo.innerHTML = "";
  if (!manifest) return;

  const head = document.createElement("div");
  head.className = "panel-head";
  const h3 = document.createElement("h3");
  h3.textContent = "Video";
  head.appendChild(h3);
  head.appendChild(makeScopeToggle("video"));
  el.tabVideo.appendChild(head);

  const all = manifest.video || [];
  const unit = activeUnit();
  const list = state.scope.video === "all" ? all : all.filter((v) => v.unit_id === unit);

  const sub = document.createElement("div");
  sub.className = "panel-sub";
  sub.textContent = state.scope.video === "all" ? `All ${all.length} videos` : `Unit ${unit || "—"} · ${list.length} video(s)`;
  el.tabVideo.appendChild(sub);

  let filterInput = null;
  if (state.scope.video === "all") {
    const box = document.createElement("div");
    box.className = "filter-box";
    filterInput = document.createElement("input");
    filterInput.type = "search";
    filterInput.placeholder = "Filter: 3.12 / listening…";
    filterInput.value = state.filter.video;
    box.appendChild(filterInput);
    el.tabVideo.appendChild(box);
  }

  if (!list.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "No video for this selection.";
    el.tabVideo.appendChild(empty);
    return;
  }

  for (const v of list) {
    const card = document.createElement("div");
    card.className = "card video-card";
    card.dataset.search = `${v.unit_id} ${v.label} ${v.id}`.toLowerCase();

    const row = document.createElement("div");
    row.className = "row";

    const label = document.createElement("div");
    label.className = "label";
    const unitBadge = document.createElement("span");
    unitBadge.className = "unit";
    unitBadge.textContent = v.unit_id || "";
    label.appendChild(unitBadge);
    // Gate 7 (P2-3): the badge already shows the unit, so drop the duplicate
    // "1B · " prefix some labels carry (was "1B · 1B · 1 Vocabulary").
    let vtext = v.label || v.id;
    const vprefix = (v.unit_id || "") + " · ";
    if (vprefix !== " · " && vtext.startsWith(vprefix)) vtext = vtext.slice(vprefix.length);
    label.appendChild(document.createTextNode(vtext));
    row.appendChild(label);

    const btns = document.createElement("div");
    btns.className = "card-btns";

    const open = document.createElement("button");
    open.className = "mini";
    open.textContent = "Open";
    open.addEventListener("click", (e) => { e.stopPropagation(); openVideo(v); });
    btns.appendChild(open);

    const pin = document.createElement("button");
    pin.className = "pin-btn";
    pin.textContent = "📌";
    pin.title = "Place this video as a pin on the page";
    pin.addEventListener("click", (e) => { e.stopPropagation(); startPinPlacement("video", v.id, compactVideoLabel(v)); });
    btns.appendChild(pin);

    row.appendChild(btns);
    card.appendChild(row);
    card.addEventListener("click", () => openVideo(v));
    el.tabVideo.appendChild(card);
  }

  if (filterInput) {
    filterInput.addEventListener("input", () => {
      state.filter.video = filterInput.value.trim().toLowerCase();
      filterCards(el.tabVideo);
    });
    if (state.filter.video) filterCards(el.tabVideo);
  }
}

function filterCards(panel) {
  const kind = panel.id === "tab-audio" ? "audio" : "video";
  const needle = state.filter[kind];
  for (const card of panel.querySelectorAll(".card")) {
    const hay = card.dataset.search || "";
    card.style.display = !needle || hay.includes(needle) ? "" : "none";
  }
}

/* ------------------------------------------------------- answer key format */
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function markNumbers(escaped) {
  return escaped.replace(/(^|\s)(\d{1,2})(?=\s|$)/g, '$1<span class="ak-num">$2</span>');
}

export function formatAnswerKeyHtml(text) {
  if (!text) return '<div class="ak-empty">(no answer key for this book/level)</div>';
  const lines = String(text).split("\n").map((l) => l.trim());
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    let line = lines[i];
    if (!line) { out.push('<div class="ak-gap"></div>'); continue; }

    // Section header, e.g. "1 VOCABULARY FROM", "2 GRAMMAR", "3 PRONUNCIATION"
    let m = line.match(/^(\d+)\s+([A-Z][A-Z0-9&'’\/\- ]{2,})(.*)$/);
    if (m) {
      let head = (m[2].trim() + " " + m[3].trim()).trim();
      // Gate 7 (P1-7): an ALL-CAPS header wrapped onto a second line
      // ("4 WORDS AND PHRASES TO" / "LEARN") is rejoined into one header.
      while (i + 1 < lines.length) {
        const nxt = lines[i + 1];
        if (!nxt || /^\d/.test(nxt)) break;
        if (!/^[A-Z][A-Z\s&'’\/\-]{1,}$/.test(nxt)) break;
        head += " " + nxt;
        i++;
      }
      out.push(`<div class="ak-header"><span class="ak-hnum">${m[1]}</span>` +
        `<span class="ak-htext">${markNumbers(escapeHtml(head))}</span></div>`);
      continue;
    }

    // Sub-item row, e.g. "a  2  d   3  b"
    m = line.match(/^([a-z])\s+(.*)$/);
    if (m) {
      out.push(`<div class="ak-row"><span class="ak-badge">${escapeHtml(m[1])}</span>` +
        `<span class="ak-text">${markNumbers(escapeHtml(m[2]))}</span></div>`);
      continue;
    }

    out.push(`<div class="ak-line">${markNumbers(escapeHtml(line))}</div>`);
  }
  return out.join("");
}

/* ------------------------------------------------------ transcript format */
const SPEAKER_WORDS = new Set([
  "interviewer", "presenter", "woman", "man", "narrator", "announcer",
  "host", "hostess", "teacher", "student", "guide", "customer", "waiter",
  "waitress", "receptionist", "doctor", "passenger", "driver", "officer",
  "speaker", "voice", "shop", "assistant", "reporter", "journalist",
]);
const SECTION_LETTERS = new Set(["G", "V", "P"]); // grammar / vocabulary / pronunciation

function isSpeakerToken(tok) {
  if (/^[A-Z]$/.test(tok)) return !SECTION_LETTERS.has(tok);
  if (/^[A-Z][0-9]$/.test(tok)) return true;
  if (tok === "Js") return true;
  return SPEAKER_WORDS.has(tok.toLowerCase());
}

function matchSpeaker(line) {
  // Colon form: "Interviewer: text"
  let m = line.match(/^([A-Za-z][A-Za-z0-9]*(?:\s+[A-Za-z][A-Za-z0-9]*)?):\s*(.+)$/);
  if (m) {
    const words = m[1].trim().split(/\s+/);
    if (words.every((w) => isSpeakerToken(w) || SPEAKER_WORDS.has(w.toLowerCase()))) {
      return { name: m[1].trim(), rest: m[2] };
    }
  }
  // Token form: "J1  text", "A text", "Woman  text"
  m = line.match(/^([A-Za-z][A-Za-z0-9]*)\s+(.+)$/);
  if (m && isSpeakerToken(m[1])) return { name: m[1], rest: m[2] };
  return null;
}

function formatTranscriptInline(raw) {
  const escaped = escapeHtml(raw);
  // Single pass so our own inserted tags can never be re-matched.
  return escaped.replace(/\/([^/\s]{1,60})\/|\(([^()]{1,60})\)/g, (m, ipa, remark) => (
    ipa !== undefined
      ? `<span class="tr-ipa">/${ipa}/</span>`
      : `<span class="tr-remark">(${remark})</span>`
  ));
}

export function formatTranscriptHtml(text) {
  if (!text) return "";
  const out = [];
  for (const rawLine of String(text).split(/\r?\n/)) {
    const line = rawLine.replace(/\s+$/, "");
    if (!line.trim()) { out.push('<div class="tr-gap"></div>'); continue; }

    // Speaker legend, e.g. "J = journalist, C = Cindy"
    let m = line.match(/^([A-Za-z][A-Za-z0-9]{0,9})\s*=\s*(.+)$/);
    if (m) {
      out.push('<div class="tr-legend"><span class="tr-speaker">' + escapeHtml(m[1]) +
        '</span><span class="tr-eq"> = </span><span class="tr-names">' +
        formatTranscriptInline(m[2]) + '</span></div>');
      continue;
    }

    const sp = matchSpeaker(line);
    if (sp) {
      out.push('<div class="tr-line tr-speaker-line"><span class="tr-speaker">' +
        escapeHtml(sp.name) + '</span><span class="tr-text">' +
        formatTranscriptInline(sp.rest) + '</span></div>');
      continue;
    }

    // Numbered exercise line, e.g. "1 fish /ɪ/"
    m = line.match(/^(\d{1,2})[\.\)]?\s+(.+)$/);
    if (m) {
      out.push('<div class="tr-line tr-num-line"><span class="tr-num">' + m[1] +
        '</span><span class="tr-text">' + formatTranscriptInline(m[2]) + '</span></div>');
      continue;
    }

    out.push('<div class="tr-line"><span class="tr-text">' +
      formatTranscriptInline(line) + '</span></div>');
  }
  return out.join("");
}

function renderKeysPanel() {
  el.tabKeys.innerHTML = "";
  if (!manifest) return;

  const unitId = activeUnit();
  const unit = unitInfo(unitId);

  const h3 = document.createElement("h3");
  h3.textContent = `Keys & Teacher's Guide — ${unitId || ""}`;
  el.tabKeys.appendChild(h3);

  if (!unit) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "Select a unit first.";
    el.tabKeys.appendChild(empty);
    return;
  }

  const actions = document.createElement("div");
  actions.className = "keys-actions";

  const blocks = {};

  for (const [key, label] of [["sb", "SB Answer Key"], ["wb", "WB Answer Key"]]) {
    const btn = document.createElement("button");
    btn.className = "reveal-btn";
    btn.textContent = "Reveal " + label;
    btn.addEventListener("click", () => {
      const block = blocks[key];
      const hidden = block.classList.toggle("hidden");
      btn.textContent = (hidden ? "Reveal " : "Hide ") + label;
    });
    actions.appendChild(btn);
  }

  if (unit.tg_page_start != null) {
    const tgBtn = document.createElement("button");
    tgBtn.className = "reveal-btn";
    tgBtn.textContent = `Open TG page ${unit.tg_page_start}`;
    tgBtn.addEventListener("click", () => {
      if (!manifest.books || !manifest.books.tg) {
        window.alert("Teacher's Guide is not available for this level.");
        return;
      }
      if (state.book === "tg") {
        gotoPage(unit.tg_page_start);      // already in TG: just navigate
      } else {
        // Keep SB/WB on the left, show the TG on the right.
        openSplitAt("tg", unit.tg_page_start);
      }
    });
    actions.appendChild(tgBtn);
  }
  el.tabKeys.appendChild(actions);

  for (const [key, label] of [["sb", "Student's Book key"], ["wb", "Workbook key"]]) {
    const block = document.createElement("div");
    block.className = "key-block hidden";
    const h4 = document.createElement("h4");
    h4.textContent = label;
    block.appendChild(h4);
    const body = document.createElement("div");
    body.className = "ak";
    body.innerHTML = formatAnswerKeyHtml(unit[key + "_answer_key"]);
    block.appendChild(body);
    blocks[key] = block;
    el.tabKeys.appendChild(block);
  }
}

/* ------------------------------------------------------------- calibration */
function updateCalibrateBtn() {
  const units = (manifest && manifest.units) || [];
  const hasHint = units.some((u) => u.sb_printed_page_hint != null);
  const bs = (manifest && manifest.book_state) || {};
  const sbOffset = bs.sb ? bs.sb.page_offset : null;
  // 01/02/04 carry exact TOC pages, so there is nothing to calibrate: hide ⌖.
  // 03 and 05..08 only know a printed-page hint -> show it, and light it up
  // blue while the book is still uncalibrated.
  el.calibrateBtn.classList.toggle("hidden", !hasHint);
  el.calibrateBtn.classList.toggle("needs-setup", hasHint && sbOffset == null);
}

async function calibrate() {
  if (!manifest) return;
  const unitId = activeUnit();
  if (!unitId) return;
  try {
    const res = await fetch(`/api/levels/${encodeURIComponent(state.levelId)}/calibrate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ book: "sb", unit_id: unitId, pdf_page: state.page }),
    });
    if (!res.ok) return;
    const data = await res.json();
    if (data.units) manifest.units = data.units;
    if (data.book_state) manifest.book_state = data.book_state;
    fillUnits();
    el.unitSelect.value = unitId;
    updateCalibrateBtn();
    renderSidebar();
    status(`Calibrated: unit ${unitId} starts on page ${data.pdf_page} (offset ${data.offset}).`);
  } catch (e) { /* ignore */ }
}

/* --------------------------------------------------------------- split view */
function toggleSplit() {
  state.splitActive = !state.splitActive;
  el.splitToggle.classList.toggle("active", state.splitActive);
  el.splitPane.classList.toggle("hidden", !state.splitActive);
  el.splitHandle.classList.toggle("hidden", !state.splitActive);
  if (state.splitActive) {
    prevViewBeforeSplit = state.view;
    if (state.view !== 1) setView(1);
    applySplitRatio();
    // Gate 6: with Auto on, open on the active unit, not on page 1.
    if (!(state.splitAuto && splitGotoUnit(activeUnit()))) renderSplitPages();
    relayout();
  } else if (prevViewBeforeSplit === 2) {
    setView(2);
  }
  saveLocal();
  setTimeout(relayout, 60);
}

// Gate 6B #6: open Split-View directly on a given book/page without changing
// the main book (used by "Open TG page XX" while SB/WB is open).
function openSplitAt(book, page) {
  if (!manifest || !manifest.books || !manifest.books[book]) return false;
  state.splitBook = book;
  state.splitPage = page;
  if (!state.splitActive) {
    state.splitActive = true;
    el.splitToggle.classList.add("active");
    el.splitPane.classList.remove("hidden");
    el.splitHandle.classList.remove("hidden");
    prevViewBeforeSplit = state.view;
    if (state.view !== 1) setView(1);
  }
  state.splitAuto = false;                 // keep the requested page
  syncSplitAutoButton();
  syncSplitBookButtons();
  applySplitRatio();
  renderSplitPages();
  relayout();
  saveLocal();
  setTimeout(relayout, 60);
  return true;
}

function splitPageCount() {
  const info = manifest && manifest.books && manifest.books[state.splitBook];
  return info && info.pages ? info.pages : 1;
}

function updateSplitPager() {
  const total = splitPageCount();
  state.splitPage = clamp(state.splitPage, 1, total);
  el.splitTotal.textContent = "/ " + total;
  el.splitPage.value = String(state.splitPage);
  el.splitPage.max = String(total);
  el.splitPrev.disabled = state.splitPage <= 1;
  el.splitNext.disabled = state.splitPage >= total;
}

function renderSplitPages() {
  // Gate 7: detach the observer before destroying the split wraps; re-arm for
  // whatever survives/rebuilds at the end of each branch.
  pageScaleObserver.disconnect();
  el.splitPages.innerHTML = "";
  splitAspect = 0;
  if (!manifest || !state.splitActive) { refreshPageScaleObservers(); return; }
  const book = state.splitBook;
  if (!manifest.books || !manifest.books[book]) {
    el.splitPages.innerHTML = '<div class="empty">Book not available.</div>';
    updateSplitPager();
    refreshPageScaleObservers();
    return;
  }
  const total = splitPageCount();
  state.splitPage = clamp(state.splitPage, 1, total);

  const wrap = document.createElement("div");
  wrap.className = "page-wrap";
  wrap.dataset.page = String(state.splitPage);
  const img = document.createElement("img");
  img.className = "page-img";
  img.alt = `${book.toUpperCase()} page ${state.splitPage}`;
  img.draggable = false;
  const scale = desiredSplitScale();
  img.dataset.scale = String(scale);
  img.addEventListener("load", () => {
    if (img.naturalHeight) { splitAspect = img.naturalWidth / img.naturalHeight; relayoutSplit(); }
  });
  img.src = `/api/levels/${encodeURIComponent(state.levelId)}/books/${book}/page/${state.splitPage}?scale=${scale}`;
  wrap.appendChild(img);
  el.splitPages.appendChild(wrap);
  refreshPageScaleObservers();
  updateSplitPager();
  relayoutSplit();
}

function desiredSplitScale() {
  const pct = state.splitZoomMode === "fit" ? 100 : state.splitZoomPct;
  return pct > HI_RES_THRESHOLD ? HI_RES_SCALE : BASE_SCALE[1];
}

function applySplitImageScale() {
  const wrap = el.splitPages.querySelector(".page-wrap");
  const img = wrap && wrap.querySelector(".page-img");
  if (!img || !state.levelId) return;
  const want = desiredSplitScale();
  if (String(img.dataset.scale) === String(want)) return;
  img.dataset.scale = String(want);
  img.src = `/api/levels/${encodeURIComponent(state.levelId)}/books/${state.splitBook}/page/${state.splitPage}?scale=${want}`;
}

function relayoutSplit() {
  const wrap = el.splitPages.querySelector(".page-wrap");
  if (!wrap) return;
  const availW = Math.max(120, el.splitViewer.clientWidth - 24);
  const availH = Math.max(120, el.splitViewer.clientHeight - 24);
  const a = splitAspect || aspect || 0.72;
  const fit = Math.max(40, Math.min(availW, availH * a));
  const target = state.splitZoomMode === "custom"
    ? Math.max(40, fit * (state.splitZoomPct / 100))
    : fit;
  wrap.style.width = target + "px";
  setPageScale(wrap);
  const pct = Math.max(1, Math.round((target / Math.max(1, fit)) * 100));
  state.splitEffectivePct = pct;
  el.splitZoomValue.textContent = pct + "%";
  syncSplitZoomButtons();
  applySplitImageScale();
}

function syncSplitZoomButtons() {
  el.splitZoomFit.classList.toggle("active", state.splitZoomMode === "fit");
}

function setSplitZoomMode(mode) {
  state.splitZoomMode = mode;
  if (mode === "fit") state.splitZoomPct = 100;
  relayoutSplit();
  saveLocal();
}

function nudgeSplitZoom(delta) {
  const base = state.splitZoomMode === "fit" ? 100 : (state.splitEffectivePct || state.splitZoomPct);
  state.splitZoomPct = clamp(Math.round(base + delta), MIN_ZOOM, MAX_ZOOM);
  state.splitZoomMode = "custom";
  relayoutSplit();
  saveLocal();
}

function syncSplitBookButtons() {
  for (const btn of el.splitBook.querySelectorAll("button")) {
    btn.classList.toggle("active", btn.dataset.book === state.splitBook);
  }
}

function splitGotoUnit(unitId) {
  const unit = unitInfo(unitId);
  if (!unit) return false;
  let target = null;
  if (state.splitBook === "tg") target = unit.tg_page_start;
  else if (state.splitBook === "wb") target = unit.wb_page_start || unit.tg_page_start;
  else target = unit.sb_page_start || unit.tg_page_start;
  if (target == null) target = unit.tg_page_start;
  if (target == null) return false;
  state.splitPage = target;
  renderSplitPages();
  return true;
}

function splitSyncUnit() { splitGotoUnit(activeUnit()); }

function syncSplitAutoButton() {
  el.splitAuto.classList.toggle("active", !!state.splitAuto);
}

/* ----------------------------------------------------------- library setup */
let setupPollTimer = null;

function showSetupError(msg) {
  el.setupError.textContent = msg || "";
  el.setupError.classList.toggle("hidden", !msg);
}

async function fetchSetupStatus() {
  try {
    const res = await fetch("/api/setup/status");
    if (!res.ok) return null;
    return await res.json();
  } catch (e) {
    return null;
  }
}

async function openSetup(prefillRoot) {
  showSetupError("");
  el.setupProgress.classList.add("hidden");
  el.setupBarFill.style.width = "0%";
  if (typeof prefillRoot === "string") {
    el.setupPath.value = prefillRoot;
  } else if (!el.setupPath.value) {
    const st = await fetchSetupStatus();
    if (st && st.source_root) el.setupPath.value = st.source_root;
  }
  el.setupModal.classList.remove("hidden");
  if (!el.setupPath.value) el.setupPath.focus();
}

function closeSetup() {
  el.setupModal.classList.add("hidden");
  if (setupPollTimer) { clearInterval(setupPollTimer); setupPollTimer = null; }
}

async function setupBrowse() {
  showSetupError("");
  el.setupBrowse.disabled = true;
  // Gate 12: the finally block always restores the label to "Browse...".
  el.setupBrowse.textContent = "Opening…";
  try {
    const res = await fetch("/api/setup/browse", {
      method: "POST",
      // Gate 12: never let the button stick in "Opening..." forever.
      signal: AbortSignal.timeout(125000),
    });
    const data = res.ok ? await res.json() : null;
    if (data && data.path) {
      el.setupPath.value = data.path;
    } else if (data && data.error === "timeout") {
      showSetupError("The folder picker timed out. Please try again, or paste the folder path manually.");
    } else if (data && !data.supported) {
      showSetupError("The native folder picker is unavailable in this environment — paste the folder path manually.");
    }
  } catch (e) {
    showSetupError("Could not open the folder picker: " + e.message);
  } finally {
    // Gate 12: the button ALWAYS returns to a usable state.
    el.setupBrowse.disabled = false;
    el.setupBrowse.textContent = "Browse...";
  }
}

function renderSetupProgress(st) {
  const p = (st && st.progress) || {};
  const total = p.total || 0;
  const cur = p.current || 0;
  const pct = total > 0 ? Math.round((cur / total) * 100) : 0;
  el.setupBarFill.style.width = pct + "%";
  el.setupStatus.textContent = p.message || (st && st.indexing
    ? `Indexing (${cur}/${total})...` : "Working…");
  el.setupProgress.classList.remove("hidden");
}

async function setupScan() {
  showSetupError("");
  const root = el.setupPath.value.trim();
  if (!root) { showSetupError("Please choose the English File folder first."); return; }
  el.setupScan.disabled = true;
  el.setupProgress.classList.remove("hidden");
  el.setupBarFill.style.width = "0%";
  el.setupStatus.textContent = "Starting…";
  try {
    const res = await fetch("/api/setup/index", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source_root: root }),
    });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try { const j = await res.json(); if (j && j.detail) detail = j.detail; } catch (e) { /* ignore */ }
      showSetupError(detail);
      el.setupScan.disabled = false;
      el.setupProgress.classList.add("hidden");
      return;
    }
    startSetupPolling();
  } catch (e) {
    showSetupError("Could not start indexing: " + e.message);
    el.setupScan.disabled = false;
  }
}

function startSetupPolling() {
  if (setupPollTimer) clearInterval(setupPollTimer);
  setupPollTimer = setInterval(pollSetup, 500);
  pollSetup();
}

async function pollSetup() {
  const st = await fetchSetupStatus();
  if (!st) return;
  renderSetupProgress(st);
  if (st.last_error) showSetupError("Indexing failed: " + st.last_error);
  if (!st.indexing) {
    if (setupPollTimer) { clearInterval(setupPollTimer); setupPollTimer = null; }
    el.setupScan.disabled = false;
    if (!st.last_error) {
      el.setupStatus.textContent = st.progress.message || "Done.";
      el.setupBarFill.style.width = "100%";
      setTimeout(async () => {
        closeSetup();
        await reloadLevels();
      }, 400);
    }
  }
}

async function reloadLevels() {
  const levels = await loadLevels();
  if (!levels || !levels.length) return;
  await loadLevel(state.levelId || levels[0].level_id);
  saveLocal();
}

/* -------------------------------------------------------------- fullscreen */
function toggleFullscreen() {
  if (!document.fullscreenElement) {
    const p = document.documentElement.requestFullscreen();
    if (p && p.catch) p.catch(() => {});
  } else {
    document.exitFullscreen().catch(() => {});
  }
}

/* -------------------------------------------------------------- draw panel */
function setDrawVisible(visible) {
  state.drawVisible = !!visible;
  applyDrawVisibility();
  saveLocal();
}

function applyDrawVisibility() {
  el.drawToolbar.classList.toggle("hidden", !state.drawVisible);
  el.drawToggle.classList.toggle("active", state.drawVisible);
  el.drawEdge.classList.toggle("hidden", state.drawVisible);
}

/* -------------------------------------------------------------- wire events */
function wireEvents() {
  el.levelSelect.addEventListener("change", async () => {
    await savePageNow();
    state.page = 1;
    state.levelId = el.levelSelect.value;
    await loadLevel(state.levelId);
    saveLocal();
  });

  el.bookToggle.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-book]");
    if (btn && !btn.disabled) setBook(btn.dataset.book);
  });

  el.unitSelect.addEventListener("change", () => {
    gotoUnitPage(activeUnit());
    renderSidebar();
  });
  el.calibrateBtn.addEventListener("click", calibrate);

  el.prevPage.addEventListener("click", () => gotoPage(state.page - state.view));
  el.nextPage.addEventListener("click", () => gotoPage(state.page + state.view));
  el.pageInput.addEventListener("change", () => gotoPage(el.pageInput.value, true));
  el.pageInput.addEventListener("keydown", (e) => { if (e.key === "Enter") gotoPage(el.pageInput.value, true); });

  el.viewToggle.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-view]");
    if (btn) setView(Number(btn.dataset.view));
  });

  el.zoomIn.addEventListener("click", () => nudgeZoom(ZOOM_STEP_BUTTON));
  el.zoomOut.addEventListener("click", () => nudgeZoom(-ZOOM_STEP_BUTTON));
  el.zoomFit.addEventListener("click", () => setZoomMode("fit"));
  el.zoomWidth.addEventListener("click", () => setZoomMode("width"));

  el.viewer.addEventListener("wheel", (e) => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    nudgeZoom(e.deltaY < 0 ? ZOOM_STEP_WHEEL : -ZOOM_STEP_WHEEL);
  }, { passive: false });

  el.drawToggle.addEventListener("click", () => setDrawVisible(!state.drawVisible));
  el.drawHide.addEventListener("click", () => setDrawVisible(false));
  el.drawEdge.addEventListener("click", () => setDrawVisible(true));

  el.splitToggle.addEventListener("click", toggleSplit);
  el.fsBtn.addEventListener("click", toggleFullscreen);
  document.addEventListener("fullscreenchange", () => el.fsBtn.classList.toggle("active", !!document.fullscreenElement));

  el.splitBook.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-book]");
    if (!btn) return;
    state.splitBook = btn.dataset.book;
    syncSplitBookButtons();
    // Gate 7: with Auto on, follow the main unit into the newly chosen book.
    if (state.splitAuto && splitGotoUnit(activeUnit())) return;
    renderSplitPages();
  });
  el.splitPrev.addEventListener("click", () => { state.splitPage -= 1; renderSplitPages(); });
  el.splitNext.addEventListener("click", () => { state.splitPage += 1; renderSplitPages(); });
  el.splitPage.addEventListener("change", () => { state.splitPage = Number(el.splitPage.value) || 1; renderSplitPages(); });
  el.splitSync.addEventListener("click", splitSyncUnit);
  el.splitAuto.addEventListener("click", () => {
    state.splitAuto = !state.splitAuto;
    syncSplitAutoButton();
    if (state.splitAuto) splitGotoUnit(activeUnit());
  });

  el.splitZoomIn.addEventListener("click", () => nudgeSplitZoom(ZOOM_STEP_BUTTON));
  el.splitZoomOut.addEventListener("click", () => nudgeSplitZoom(-ZOOM_STEP_BUTTON));
  el.splitZoomFit.addEventListener("click", () => setSplitZoomMode("fit"));
  el.splitViewer.addEventListener("wheel", (e) => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    nudgeSplitZoom(e.deltaY < 0 ? ZOOM_STEP_WHEEL : -ZOOM_STEP_WHEEL);
  }, { passive: false });

  wireSplitter();
  wireSidebarResize();

  el.setupBtn.addEventListener("click", () => openSetup());
  el.setupClose.addEventListener("click", closeSetup);
  el.setupCancel.addEventListener("click", closeSetup);
  el.setupBrowse.addEventListener("click", setupBrowse);
  el.setupScan.addEventListener("click", setupScan);
  el.setupPath.addEventListener("keydown", (e) => { if (e.key === "Enter") setupScan(); });
  el.setupModal.addEventListener("click", (e) => { if (e.target === el.setupModal) closeSetup(); });

  el.sidebarCollapse.addEventListener("click", () => setSidebarCollapsed(true));
  el.sidebarEdge.addEventListener("click", () => setSidebarCollapsed(false));

  el.toolModes.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-tool]");
    if (btn) setTool(btn.dataset.tool);
  });
  el.toolColors.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-color]");
    if (!btn) return;
    state.color = btn.dataset.color;
    for (const a of annos) a.setColor(state.color);
    syncToolButtons();
    saveLocal();
  });
  el.toolSizes.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-size]");
    if (!btn) return;
    state.size = btn.dataset.size;
    for (const a of annos) a.setSize(state.size);
    syncToolButtons();
    saveLocal();
  });

  el.undoBtn.addEventListener("click", undoLast);
  el.clearBtn.addEventListener("click", async () => {
    if (!window.confirm("Clear all drawings and text on this page?")) return;
    for (const a of annos) { a.clear(); await a.save(); }
    for (const t of textLayers) { await t.clearAll(); }
  });

  document.querySelectorAll(".tabs button").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tabs button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      for (const p of document.querySelectorAll(".tab-panel")) p.classList.remove("active");
      const panel = document.getElementById("tab-" + btn.dataset.tab);
      if (panel) panel.classList.add("active");
    });
  });

  document.querySelectorAll("#audio-bar .ab-controls button[data-rate]").forEach((btn) => {
    btn.addEventListener("click", () => {
      el.abAudio.playbackRate = Number(btn.dataset.rate);
      document.querySelectorAll("#audio-bar .ab-controls button[data-rate]").forEach((b) => b.classList.toggle("active", b === btn));
    });
  });
  el.abBack.addEventListener("click", () => { el.abAudio.currentTime = Math.max(0, el.abAudio.currentTime - 5); });
  el.abFwd.addEventListener("click", () => { el.abAudio.currentTime = el.abAudio.currentTime + 5; });
  el.audioClose.addEventListener("click", () => setAudioBar(false));
  el.audioEdge.addEventListener("click", () => setAudioBar(true));

  el.vmClose.addEventListener("click", closeVideo);
  el.videoModal.addEventListener("click", (e) => { if (e.target === el.videoModal) closeVideo(); });
  document.querySelectorAll("#video-modal .modal-controls button[data-rate]").forEach((btn) => {
    btn.addEventListener("click", () => {
      el.vmVideo.playbackRate = Number(btn.dataset.rate);
      document.querySelectorAll("#video-modal .modal-controls button[data-rate]").forEach((b) => b.classList.toggle("active", b === btn));
    });
  });

  document.addEventListener("keydown", onKeyDown);
  window.addEventListener("resize", scheduleRelayout);
  // Gate 7: both viewers share one rAF-coalesced callback so resizing an
  // observed element can never re-enter the observer in the same frame.
  new ResizeObserver(scheduleRelayout).observe(el.viewer);
  new ResizeObserver(scheduleRelayout).observe(el.splitViewer);
}

function wireSplitter() {
  let drag = null;
  el.splitHandle.addEventListener("pointerdown", (e) => {
    if (!state.splitActive) return;
    if (e.button != null && e.button !== 0) return;
    e.preventDefault();
    const vr = el.viewer.getBoundingClientRect();
    const sr = el.splitPane.getBoundingClientRect();
    drag = { id: e.pointerId, x: e.clientX, vw: vr.width, sw: sr.width };
    el.splitHandle.classList.add("dragging");
    document.body.classList.add("col-resizing");
    if (el.splitHandle.setPointerCapture) {
      try { el.splitHandle.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    }
  });
  el.splitHandle.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const total = Math.max(1, drag.vw + drag.sw);
    const dx = e.clientX - drag.x;
    // Gate 7: never let either pane collapse into an unreadable thumbnail.
    const vw = clamp(drag.vw + dx, 250, Math.max(250, total - 250));
    state.splitRatio = clamp((vw / total) * 100, 20, 80);
    el.viewer.style.flexGrow = String(state.splitRatio);
    el.splitPane.style.flexGrow = String(100 - state.splitRatio);
    relayout();
    relayoutSplit();
  });
  const end = () => {
    if (!drag) return;
    drag = null;
    el.splitHandle.classList.remove("dragging");
    document.body.classList.remove("col-resizing");
    saveLocal();
    relayout();
    relayoutSplit();
  };
  el.splitHandle.addEventListener("pointerup", end);
  el.splitHandle.addEventListener("pointercancel", end);
}

function wireSidebarResize() {
  let drag = null;
  el.sidebarHandle.addEventListener("pointerdown", (e) => {
    if (state.sidebarCollapsed) return;
    if (e.button != null && e.button !== 0) return;
    e.preventDefault();
    drag = { id: e.pointerId, x: e.clientX, w: el.sidebar.getBoundingClientRect().width };
    el.sidebar.classList.add("resizing");
    el.sidebarHandle.classList.add("dragging");
    document.body.classList.add("col-resizing");
    if (el.sidebarHandle.setPointerCapture) {
      try { el.sidebarHandle.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    }
  });
  el.sidebarHandle.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x;
    state.sidebarW = clamp(Math.round(drag.w - dx), 280, 680);
    document.documentElement.style.setProperty("--sidebar-w", state.sidebarW + "px");
    relayout();
    if (state.splitActive) relayoutSplit();
  });
  const end = () => {
    if (!drag) return;
    drag = null;
    el.sidebar.classList.remove("resizing");
    el.sidebarHandle.classList.remove("dragging");
    document.body.classList.remove("col-resizing");
    saveLocal();
    relayout();
    if (state.splitActive) relayoutSplit();
  };
  el.sidebarHandle.addEventListener("pointerup", end);
  el.sidebarHandle.addEventListener("pointercancel", end);
}

function editableTarget(target) {
  if (!target) return false;
  const tag = (target.tagName || "").toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable === true;
}

function undoLast() {
  const target = (activeAnno && annos.includes(activeAnno)) ? activeAnno : annos[annos.length - 1];
  if (target && target.undo()) target.save();
}

function onKeyDown(e) {
  // Escape has a strict priority order (see Gate 4B addendum).
  if (e.key === "Escape" || e.code === "Escape") {
    if (!el.setupModal.classList.contains("hidden")) { closeSetup(); return; }
    if (!el.videoModal.classList.contains("hidden")) { closeVideo(); return; }
    if (isPinning()) { cancelPin(); setTool("cursor"); return; }
    if (finishAllTextEditing()) return;
    if (state.tool !== "cursor") { setTool("cursor"); return; }
    return;
  }

  if (editableTarget(e.target)) return;   // bug 4: never steal keys while typing

  // bug 4: compare on e.code so RU/any layout still works
  if (e.ctrlKey && !e.altKey && e.code === "KeyZ") { e.preventDefault(); undoLast(); return; }
  if (e.ctrlKey || e.altKey || e.metaKey) return;

  const map = { KeyV: "cursor", KeyP: "pen", KeyH: "highlighter", KeyE: "eraser", KeyT: "text" };
  if (e.code in map) { e.preventDefault(); setTool(map[e.code]); return; }

  if (e.code === "ArrowRight") { e.preventDefault(); gotoPage(state.page + state.view); }
  else if (e.code === "ArrowLeft") { e.preventDefault(); gotoPage(state.page - state.view); }
}

/* ------------------------------------------------------------------- start */
async function init() {
  loadLocal();
  wireEvents();
  el.sidebar.classList.toggle("collapsed", state.sidebarCollapsed);
  document.body.classList.toggle("sidebar-collapsed", state.sidebarCollapsed);
  el.sidebarEdge.classList.toggle("hidden", !state.sidebarCollapsed);
  el.sidebarHandle.classList.toggle("hidden", state.sidebarCollapsed);
  el.drawToggle.classList.toggle("active", state.drawVisible);
  el.splitToggle.classList.toggle("active", state.splitActive);
  el.splitHandle.classList.toggle("hidden", !state.splitActive);
  el.viewer.classList.toggle("text-mode", state.tool === "text");
  syncToolCursor();
  applySidebarWidth();
  applySplitRatio();
  syncSplitZoomButtons();
  applyDrawVisibility();
  setAudioBar(false);
  syncSplitBookButtons();
  syncSplitAutoButton();

  // Gate 6: first-run / empty library -> open the Library Setup dialog.
  const setup = await fetchSetupStatus();
  if (setup && (!setup.source_valid || setup.manifest_count === 0)) {
    await openSetup(setup.source_root || "");
  }

  const levels = await loadLevels();
  if (!levels) return;
  await loadLevel(state.levelId);
  saveLocal();
}

init().catch((err) => { status("Startup error: " + err.message); });
