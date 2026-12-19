"use strict";

import { createCurtains } from "./curtains.js";
import { createLessonPointer } from "./lesson_pointer.js";
import { createLessonTimer } from "./lesson_timer.js";
import { createVideoPractice } from "./video_practice.js";
import { createLevelSearch } from "./level_search.js";
import { createVocabulary } from "./vocabulary.js";
import { createLessonPlan } from "./lesson_plan.js";
import { createLiveLesson } from "./live_lesson.js";

/* English File local player — Gate 4B front-end.
 *
 * Fixes the 8 reported UI bugs, adds the Text-box tool (T), Split-View and a
 * strict interaction finite-state machine (cursor / pen / highlighter / eraser
 * / text / pinning), plus fullscreen.  Everything is local: manifests, page
 * rasters, media and user state (SQLite) all come from the same FastAPI app.
 */

import { PageAnnotations, TextBoxLayer, listLocalDrafts, removeLocalDraft } from "./overlay.js";
import { apiFetch, getAdminToken, setAdminToken, setApiProfile } from "./api.js";
import { clearBookText, updateBookText } from "./book_text.js";

const BASE_SCALE = { 1: 2.0, 2: 1.5 }; // fixed raster resolution at 100%
const HI_RES_SCALE = 2.8;              // swapped in when zoomed past 180% (bug 7)
const HI_RES_THRESHOLD = 180;
const MIN_ZOOM = 75;                   // bug 7: 75% .. 400%
const MAX_ZOOM = 400;
const ZOOM_STEP_BUTTON = 25;
const ZOOM_STEP_WHEEL = 15;
const LS_KEY = "ef_state_v3";

const $ = (id) => document.getElementById(id);

/* Gate 14-Fix (v1.3.1): every DOM listener goes through on(), which quietly
 * skips a missing node.  The old code called addEventListener directly on
 * elements that Gate 14-UX removed from the side panel, which threw
 * "Cannot read properties of null (reading 'addEventListener')" during startup
 * and killed the rest of wireEvents(). */
function on(node, type, handler, opts) {
  if (node && typeof node.addEventListener === "function") {
    node.addEventListener(type, handler, opts);
  }
  return node;
}

const el = {
  levelSelect: $("level-select"),
  bookToggle: $("book-toggle"),
  unitSelect: $("unit-select"),
  calibrateBtn: $("calibrate-btn"),
  prevPage: $("prev-page"),
  pageInput: $("page-input"),
  pageTotal: $("page-total"),
  pageCover: $("page-cover"),
  nextPage: $("next-page"),
  viewToggle: $("view-toggle"),
  zoomOut: $("zoom-out"),
  zoomValue: $("zoom-value"),
  zoomIn: $("zoom-in"),
  zoomFit: $("zoom-fit"),
  zoomWidth: $("zoom-width"),
  drawToggle: $("draw-toggle"),
  presentToggle: $("present-toggle"),
  presentAudio: $("present-audio"),
  drawToolbar: $("draw-toolbar"),
  splitToggle: $("split-toggle"),
  setupBtn: $("setup-btn"),
  helpBtn: $("help-btn"),
  helpModal: $("help-modal"),
  helpClose: $("help-close"),
  setupModal: $("setup-modal"),
  setupClose: $("setup-close"),
  setupPath: $("setup-path"),
  setupBrowse: $("setup-browse"),
  setupBrowseServer: $("setup-browse-server"),
  setupDirPicker: $("setup-dir-picker"),
  dirUp: $("dir-up"),
  dirCurrent: $("dir-current"),
  dirLevelsBadge: $("dir-levels-badge"),
  dirClose: $("dir-close"),
  dirList: $("dir-list"),
  setupError: $("setup-error"),
  setupScan: $("setup-scan"),
  setupCancel: $("setup-cancel"),
  setupProgress: $("setup-progress"),
  setupBarFill: $("setup-bar-fill"),
  setupStatus: $("setup-status"),
  setupDb: $("setup-db"),
  setupDbCheck: $("setup-db-check"),
  setupDbBackup: $("setup-db-backup"),
  setupDbStatus: $("setup-db-status"),
  fsBtn: $("fs-btn"),
  toolModes: $("tool-modes"),
  toolColors: $("tool-colors"),
  toolSizes: $("tool-sizes"),
  undoBtn: $("undo-btn"),
  clearBtn: $("clear-btn"),
  backBtn: $("back-btn"),
  setupTeacherLockRow: $("setup-teacher-lock-row"),
  setupTeacherLock: $("setup-teacher-lock"),
  viewer: $("viewer"),
  pages: $("pages"),
  viewerStatus: $("viewer-status"),
  draftBanner: $("draft-banner"),
  draftBannerText: $("draft-banner-text"),
  draftBannerLegend: $("draft-banner-legend"),
  draftCompareGroup: $("draft-compare-group"),
  draftOpenBtn: $("draft-open-btn"),
  draftRestoreBtn: $("draft-restore-btn"),
  draftMergeBtn: $("draft-merge-btn"),
  draftKeepServerBtn: $("draft-keep-server-btn"),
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
  sidebarBackdrop: $("sidebar-backdrop"),
  sidebarHandle: $("sidebar-handle"),
  sidebarToggleBtn: $("sidebar-toggle-btn"),
  tabAudio: $("tab-audio"),
  tabVideo: $("tab-video"),
  tabKeys: $("tab-keys"),
  audioBar: $("audio-bar"),
  abMiniPlay: $("ab-mini-play"),
  audioMinimize: $("audio-minimize"),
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
  vmTranscriptBtn: $("vm-transcript-btn"),
  vmTranscript: $("vm-transcript"),
  // Gate 14A: bookmarks + profiles
  bookmarkBtn: $("bookmark-btn"),
  profileBtn: $("profile-btn"),
  profileName: $("profile-label"),
  savedCount: $("saved-count"),
  bookmarkModal: $("bookmark-modal"),
  bmHead: $("bm-head"),
  bmTitle: $("bm-title"),
  bmNote: $("bm-note"),
  bmSave: $("bm-save"),
  bmRemove: $("bm-remove"),
  bmCancel: $("bm-cancel"),
  bmClose: $("bm-close"),
  bmsQ: $("bms-q"),
  bmsLevel: $("bms-level"),
  bmsList: $("bms-list"),
  profilesModal: $("profiles-modal"),
  profilesClose: $("profiles-close"),
  profilesList: $("profiles-list"),
  profilesLan: $("profiles-lan"),
  profileNameInput: $("profile-name"),
  profileCreateBtn: $("profile-create-btn"),
  profilesAdminRow: $("profiles-admin-row"),
  profilesAdminPin: $("profiles-admin-pin"),
  profilesAdminUnlock: $("profiles-admin-unlock"),
  profilesAdminErr: $("profiles-admin-err"),
  nasUnlockModal: $("nas-unlock-modal"),
  nasClose: $("nas-close"),
  nasPinInput: $("nas-pin-input"),
  nasPinUnlock: $("nas-pin-unlock"),
  nasPinError: $("nas-pin-error"),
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
  drawVisible: window.innerWidth > 960,
  splitActive: false,
  splitBook: "tg",
  splitPage: 1,
  splitAuto: true,
  splitZoomMode: "fit",
  splitZoomPct: 100,
  splitRatio: 50,
  scope: { audio: "unit", video: "unit" },
  filter: { audio: "", video: "" },
  // Gate 14A (v1.3.0): multi-profile + global bookmarks
  profileId: "default",
  profileName: "Default",
  profiles: [],
  bookmarks: [],
  bmEditing: null,
  setupInfo: null,
  audioRate: 1.0,
  videoRate: 1.0,
  // Gate 14-Fix: per-book calibration ({ page_offset, last_page }) mirrored from
  // the manifest.  The Workbook must never inherit the Student's Book offset.
  bookState: { sb: {}, wb: {}, tg: {} },
};

const PROFILE_STORE_KEY = "ef_profile_v1";
const LAN_PICKED_KEY = "ef_lan_profile_picked";

/* Temporary reading history for pins, distant typed jumps, Find and Plan. */
window._navHistory = window._navHistory || [];

/* Display names for the bookmark cards ("Upper-Int · SB · 7A · p.70"). */
const LEVEL_SHORT = {
  "01_beginner": "Beginner",
  "02_elementary": "Elementary",
  "03_pre_intermediate": "Pre-Int",
  "04_intermediate": "Intermediate",
  "05_intermediate_plus": "Int Plus",
  "06_upper_intermediate": "Upper-Int",
  "07_advanced": "Advanced",
  "08_advanced_plus": "Adv Plus",
};

let manifest = null;
let audioById = new Map();
let videoById = new Map();
let bookPages = {};
let annos = [];
let curtainLayers = [];
let lessonMode = null;
let lessonPointer = null;
let lessonTimer = null;
let levelSearch;
let vocabulary;
let lessonPlan;
let liveLesson;
let textLayers = [];
let activeAnno = null;
const draftPrompts = new Map();
let offPageDraft = null;
let aspect = 0;
let splitAspect = 0;
let pendingPin = null;      // { media_type, media_id, label }
let selectingPdfText = false;
let presentation = null;
let hasTrack = false;
let audioBarOpen = false;
let audioMinimized = false;
let abLoopA = null;
let abLoopB = null;
let savePageTimer = null;
let pendingPageSave = false;
let prevViewBeforeSplit = 1;
let levelLoadSeq = 0;
let libraryEpoch = 1;
let currentVideo = null;
let videoSubsOn = false;
let videoTranscriptOn = false;
let videoTrack = null;
let videoPractice = null;
let videoSubsSwap = null;
let activeAudioId = null;
let lastSplitBookKey = null;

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
    if (state.splitActive && !el.pages.children.length) relayoutSplit();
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

function setAudioMinimized(min) {
  audioMinimized = !!min;
  if (el.audioBar) el.audioBar.classList.toggle("minimized", audioMinimized);
  if (el.audioMinimize) {
    el.audioMinimize.setAttribute("aria-expanded", String(!audioMinimized));
    el.audioMinimize.title = audioMinimized ? "Expand audio player" : "Minimize audio player";
  }
}

function setAudioBar(open) {
  audioBarOpen = !!open;
  el.audioBar.classList.toggle("hidden", !audioBarOpen);
  if (!audioBarOpen) setAudioMinimized(false);
}

function setSidebarCollapsed(collapsed) {
  state.sidebarCollapsed = !!collapsed;
  applySidebarVisibility();
  saveLocal();
  setTimeout(relayout, 180);
}

function applySidebarVisibility() {
  el.sidebar.classList.toggle("collapsed", state.sidebarCollapsed);
  el.sidebar.inert = state.sidebarCollapsed;
  document.body.classList.toggle("sidebar-collapsed", state.sidebarCollapsed);
  el.sidebarToggleBtn.classList.toggle("active", !state.sidebarCollapsed);
  el.sidebarToggleBtn.setAttribute("aria-expanded", String(!state.sidebarCollapsed));
  el.sidebarHandle.classList.toggle("hidden", state.sidebarCollapsed);
  if (el.sidebarBackdrop) el.sidebarBackdrop.classList.toggle("hidden", state.sidebarCollapsed);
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
  $("main-pane").style.flexGrow = String(state.splitRatio);
  el.splitPane.style.flexGrow = String(100 - state.splitRatio);
  relayout();
  if (state.splitActive && !el.pages.children.length) relayoutSplit();
}

function saveLocal() {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify({
      levelId: state.levelId, book: state.book, page: state.page, view: state.view,
      zoomMode: state.zoomMode, zoomPct: state.zoomPct, tool: presentation?.tool ?? state.tool,
      color: state.color, size: state.size, sidebarCollapsed: state.sidebarCollapsed,
      sidebarW: state.sidebarW, drawVisible: presentation?.drawVisible ?? state.drawVisible,
      splitZoomMode: state.splitZoomMode, splitZoomPct: state.splitZoomPct,
      splitRatio: state.splitRatio,
    }));
  } catch (e) { /* ignore */ }
  // Gate 14A: the chosen profile survives a reload (per browser, not per DB).
  try {
    localStorage.setItem(PROFILE_STORE_KEY, JSON.stringify({
      id: state.profileId, name: state.profileName,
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
  try {
    const raw = localStorage.getItem(PROFILE_STORE_KEY);
    if (raw) {
      const p = JSON.parse(raw);
      if (p && typeof p.id === "string" && p.id) {
        state.profileId = p.id;
        state.profileName = typeof p.name === "string" && p.name ? p.name : p.id;
      }
    }
  } catch (e) { /* ignore corrupt storage */ }
  if (!state.drawVisible) state.tool = "cursor";
  setApiProfile(state.profileId);
}

function status(msg) {
  el.viewerStatus.textContent = msg || "";
  // Bug 8: an empty status line must not add height (it would create a stray
  // scrollbar on #viewer even while the page fits).
  el.viewerStatus.classList.toggle("hidden", !msg);
}

/* --------------------------------------------------------------- level load */
async function loadLevels() {
  const res = await apiFetch("/api/levels");
  const levels = await res.json();
  el.levelSelect.innerHTML = "";
  for (const lvl of levels) {
    const opt = document.createElement("option");
    opt.value = lvl.level_id;
    opt.textContent = lvl.display_name || lvl.level_id;
    el.levelSelect.appendChild(opt);
  }
  if (!levels.length) {
    status("Choose your English File folder in Library Setup (⚙) to get started.");
    return null;
  }
  const wanted = state.levelId || levels[0].level_id;
  state.levelId = levels.some((l) => l.level_id === wanted) ? wanted : levels[0].level_id;
  el.levelSelect.value = state.levelId;
  return levels;
}

async function loadLevel(levelId) {
  liveLesson?.close();
  levelSearch?.close();
  lessonPlan?.close();
  // Gate 7: a slow earlier request must never clobber a newer level.
  const seq = ++levelLoadSeq;
  const res = await apiFetch(`/api/levels/${encodeURIComponent(levelId)}`);
  if (!res.ok) { status(`Could not load level ${levelId} (HTTP ${res.status}).`); return; }
  const data = await res.json();
  if (seq !== levelLoadSeq) return;
  clearNavHistory();
  cancelPin();
  if (manifest && manifest.level_id !== data.level_id) {
    el.abAudio.pause();
    el.abAudio.removeAttribute("src");
    el.abAudio.load();
    activeAudioId = null;
    hasTrack = false;
    clearAudioABLoop();
    setAudioBar(false);
  }
  manifest = data;
  state.levelId = manifest.level_id;

  audioById = new Map((manifest.audio || []).map((a) => [a.id, a]));
  videoById = new Map((manifest.video || []).map((v) => [v.id, v]));
  for (const v of manifest.video || []) {
    if (v.subtitle_edition) videoById.set(v.subtitle_edition.id, v.subtitle_edition);
  }
  if (!manifest.books || !manifest.books[state.book]) {
    const avail = Object.keys(manifest.books || {}).find((k) => manifest.books[k]);
    state.book = avail || "sb";
  }

  fillUnits();
  syncBookButtons();
  syncViewButtons();
  syncToolButtons();
  syncScopeButtons();
  syncBookState();
  initBookPages();
  applyBookState();
  updateCalibrateBtn();
  applyDrawVisibility();
  syncZoomButtons();

  renderPages();
  syncUnitForCurrentPage();
  renderSidebar();
  if (state.splitActive) renderSplitPages();
  syncBookmarkButton();
  applyTeacherLockUI();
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

/* ------------------------------------------------------- printed page numbers
 * Gate 14H: the PDF page is not the number printed in the corner of the sheet.
 * The covers sit in front of the numbered block, so ``offset = pdf - printed``:
 * +2 in 05/06 (two cover pages) and +1 in 01..04, 07, 08.
 *
 * Gate 14-Fix (v1.3.1): the offset belongs to ONE book.  It is read from
 * ``state.bookState[book].page_offset`` — the manifest's per-book calibration —
 * so switching to the Workbook can never drag the Student's Book shift along. */
const FIRST_UNIT_PRINTED_PAGE = { sb: 8, wb: 4 };

// Mirror manifest.book_state (sb/wb/tg) into state.bookState.  Called after
// every loadLevel()/calibrate() so the pager and the jump pins stay per-book.
function syncBookState() {
  const bs = (manifest && manifest.book_state) || {};
  state.bookState = { sb: {}, wb: {}, tg: {} };
  for (const b of ["sb", "wb", "tg"]) {
    const entry = bs[b] || {};
    const raw = entry.page_offset;
    state.bookState[b] = {
      page_offset: (raw != null && Number.isFinite(Number(raw)))
        ? Math.max(0, Math.round(Number(raw))) : null,
      last_page: entry.last_page != null ? Number(entry.last_page) : null,
    };
  }
}

function bookOffset(book) {
  const b = book || state.book;
  if (!manifest) return 0;
  // 1) calibrated offset of *this* book only (never the other book's).
  const stored = (state.bookState && state.bookState[b] || {}).page_offset;
  if (stored != null && Number.isFinite(Number(stored))) {
    return Math.max(0, Math.round(Number(stored)));
  }
  const firstPrinted = FIRST_UNIT_PRINTED_PAGE[b];
  if (firstPrinted == null) return 0;
  // 2) uncalibrated: derive it from this book's own first unit page.
  const first = (manifest.units || [])[0] || null;
  const field = UNIT_FIELD[b];
  const start = first && field ? first[field] : null;
  if (start != null && Number.isFinite(Number(start))) {
    return Math.max(0, Math.round(Number(start)) - firstPrinted);
  }
  // 3) Workbook without calibrated page starts: the mirrored contents table.
  if (b === "wb" && first) {
    const wbStart = wbStartFor(first.unit_id);
    if (wbStart != null) return Math.max(0, wbStart - firstPrinted);
  }
  return 0;
}

function pdfToBookPage(pdfPage, book) {
  const p = Math.round(Number(pdfPage) || 0);
  return p - bookOffset(book);
}

function bookToPdfPage(bookPage, book) {
  const p = Math.round(Number(bookPage) || 0);
  return p + bookOffset(book);
}

// The first PDF pages are the cover: they have no printed number, so the pager
// keeps the PDF number and flags it with a "Cover" chip.
function isCoverPdfPage(pdfPage, book) {
  const offset = bookOffset(book);
  return offset > 0 && Math.round(Number(pdfPage) || 0) <= offset;
}

// Page of a unit in the currently open book, falling back to the TG page.
function unitPageFor(unitId) {
  const direct = unitStartInBook(unitId, state.book);
  if (direct != null) return direct;
  const unit = unitInfo(unitId);
  return unit ? unit.tg_page_start : null;
}

/* Gate 14-UX: switching SB <-> WB <-> TG keeps the reader on the same unit.
 * Levels 01..04 carry exact `wb_page_start` values in the manifest; 05/06 were
 * indexed without them, so their Workbook contents map is mirrored here
 * (PDF page = the printed page in the corner + the two cover sheets). */
const WB_UNIT_FALLBACK = {
  "05_intermediate_plus": {
    "1A": 6, "1B": 9, "2A": 14, "2B": 17, "3A": 20, "3B": 23,
    "4A": 28, "4B": 31, "5A": 34, "5B": 37, "6A": 42, "6B": 45,
    "7A": 48, "7B": 51, "8A": 56, "8B": 59, "9A": 62, "9B": 65,
    "10A": 70, "10B": 73,
  },
  "06_upper_intermediate": {
    "1A": 6, "1B": 9, "2A": 14, "2B": 17, "3A": 20, "3B": 23,
    "4A": 28, "4B": 31, "5A": 34, "5B": 37, "6A": 42, "6B": 45,
    "7A": 48, "7B": 51, "8A": 56, "8B": 59, "9A": 62, "9B": 65,
    "10A": 70, "10B": 73,
  },
  "07_advanced": {
    "1A": 5, "1B": 8, "2A": 13, "2B": 16, "3A": 19, "3B": 22,
    "4A": 27, "4B": 30, "5A": 33, "5B": 36, "6A": 41, "6B": 44,
    "7A": 47, "7B": 50, "8A": 55, "8B": 58, "9A": 61, "9B": 64,
    "10A": 69, "10B": 72,
  },
  "08_advanced_plus": {
    "1A": 5, "1B": 8, "2A": 13, "2B": 16, "3A": 19, "3B": 22,
    "4A": 27, "4B": 30, "5A": 33, "5B": 36, "6A": 41, "6B": 44,
    "7A": 47, "7B": 50, "8A": 55, "8B": 58,
  },
};

/* Gate 14-Fix: 07/08 ship no Workbook map either.  Those Workbooks are the same
 * shape as the 76-page template (20 half-units), so the template is scaled to
 * the real page count — enough for the unit selector and the keys to follow the
 * page monotonically instead of freezing on the unit the reader started from. */
const WB_TEMPLATE_PAGES = 76;
const WB_TEMPLATE = {
  "1A": 6, "1B": 9, "2A": 14, "2B": 17, "3A": 20, "3B": 23,
  "4A": 28, "4B": 31, "5A": 34, "5B": 37, "6A": 42, "6B": 45,
  "7A": 48, "7B": 51, "8A": 56, "8B": 59, "9A": 62, "9B": 65,
  "10A": 70, "10B": 73,
};

// Workbook page of `unitId` without any manifest data: the exact mirrored map
// for 05/06, else the scaled 76-page template.  Returns null only when the unit
// has no template row at all.
function wbStartFor(unitId) {
  const exact = WB_UNIT_FALLBACK[state.levelId];
  if (exact && exact[unitId] != null && Number.isFinite(Number(exact[unitId]))) {
    return Math.round(Number(exact[unitId]));
  }
  const base = WB_TEMPLATE[unitId];
  if (base == null) return null;
  const pages = pageCount("wb");
  const scale = pages > 0 ? pages / WB_TEMPLATE_PAGES : 1;
  return clamp(Math.round(base * scale), 1, Math.max(1, pages));
}

// First page of `unitId` in `book` — the manifest field when it exists, else the
// Workbook fallbacks above.  null means "this book has no page for that unit".
function unitStartInBook(unitId, book) {
  const field = UNIT_FIELD[book];
  const unit = unitInfo(unitId);
  if (unit && field) {
    const direct = unit[field];
    if (direct != null && Number.isFinite(Number(direct))) {
      return Math.round(Number(direct));
    }
  }
  if (book === "wb") return wbStartFor(unitId);
  return null;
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

// Unit start pages for one book, sorted.  Gate 14-Fix: the Workbook is never
// allowed to come back empty — after the manifest map and the mirrored tables it
// falls back to a proportional split of the TG pages, then to an even split, so
// detectUnitForPage() always has something to switch on.
function unitStarts(book) {
  const field = UNIT_FIELD[book] || "sb_page_start";
  const units = (manifest ? (manifest.units || []) : []);
  const clean = (arr) => arr
    .filter((c) => c.start != null && Number.isFinite(Number(c.start)))
    .map((c) => ({ id: c.id, start: Math.round(Number(c.start)) }))
    .sort((a, b) => a.start - b.start);

  const direct = clean(units.map((u) => ({
    id: u.unit_id,
    start: (book === "wb" && u[field] == null) ? null : u[field],
  })));
  if (direct.length) return direct;

  if (book === "wb") {
    const mirrored = clean(units.map((u) => ({ id: u.unit_id, start: wbStartFor(u.unit_id) })));
    if (mirrored.length === units.length && mirrored.length) return mirrored;

    const pages = pageCount("wb");
    const tgPages = pageCount("tg");
    const fromTg = clean(units.map((u) => ({
      id: u.unit_id,
      start: (u.tg_page_start != null && tgPages > 0)
        ? clamp(Math.round(Number(u.tg_page_start) * (pages / tgPages)), 1, Math.max(1, pages))
        : null,
    })));
    if (fromTg.length) return fromTg;

    const n = units.length;
    if (n && pages > 0) {
      return units.map((u, i) => ({
        id: u.unit_id, start: clamp(1 + Math.round(i * (pages - 1) / n), 1, pages),
      }));
    }
  }
  return [];
}

function unitAtPage(cands, page) {
  let chosen = null;
  for (const c of cands) {
    if (c.start <= page) chosen = c.id;
    else break;
  }
  return chosen;
}

// Which unit does a given page belong to?  Works whenever the book carries real
// page starts (TOC-derived for 01/02/04, calibrated for 03 and 05..08) — we do
// NOT require a user offset to exist, which is what used to freeze the unit.
//
// Gate 14G: the back-of-book Grammar Bank pages sit far past the last unit, so
// the naive lookup snapped them to the *last* unit (9B's bank page became
// 10B).  Those pages carry a reverse [↪ p.93] jump pin back to their unit; the
// server ships that as ``manifest.jump_back``.  When there is no reverse pin we
// keep the unit the reader is already on instead of jumping forward.
function detectUnitForPage(book, page) {
  if (!manifest) return null;
  const cands = unitStarts(book);
  if (!cands.length) return null;
  const lastStart = cands[cands.length - 1].start;
  if (book === "sb" && page >= lastStart + 6) {
    const jb = manifest.jump_back || {};
    const back = jb[String(page)];
    if (back != null && back < lastStart + 6) {
      const unit = unitAtPage(cands, back);
      if (unit) return unit;
    }
    return el.unitSelect.value || null;
  }
  // Gate 14-Fix: pages in front of the first unit (covers, contents) belong to
  // the first unit — never `null`, which used to leave the previous book's unit
  // stuck in the header while paging through the Workbook.
  return unitAtPage(cands, Math.round(Number(page) || 0)) || cands[0].id;
}

// True when the current Student-Book page is a Grammar Bank page (back matter
// reached through a reverse jump pin).
function isGrammarBankPage() {
  if (!manifest || state.book !== "sb") return false;
  const cands = unitStarts("sb");
  if (!cands.length) return false;
  const lastStart = cands[cands.length - 1].start;
  if (state.page < lastStart + 6) return false;
  const jb = manifest.jump_back || {};
  return jb[String(state.page)] != null;
}

// Keep #unit-select (and the Audio / Video / Keys tabs) in step with the page.
let lastBankPageKey = null;
function syncUnitForCurrentPage() {
  const detected = detectUnitForPage(state.book, state.page);
  let changed = false;
  if (detected && detected !== el.unitSelect.value) {
    const opt = Array.from(el.unitSelect.options).find((o) => o.value === detected);
    if (opt) {
      el.unitSelect.value = detected;
      changed = true;
    }
  }
  // Gate 14G: entering/leaving a Grammar Bank page must re-render the Keys tab
  // even when the unit did not change, so the GRAMMAR BANK section auto-opens.
  const bankKey = isGrammarBankPage() ? `${state.book}:${state.page}` : null;
  if (changed || bankKey !== lastBankPageKey) {
    lastBankPageKey = bankKey;
    renderSidebar();
  }
  if (changed && state.splitActive && state.splitAuto && !presentation) splitGotoUnit(detected);
}

function pageCount(book) {
  const b = book || state.book;
  const info = manifest && manifest.books && manifest.books[b];
  return info && info.pages ? info.pages : 1;
}

function initBookPages() {
  bookPages = {};
  const bs = state.bookState || {};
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
    btn.classList.toggle("active", !lessonMode && btn.dataset.tool === state.tool);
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
  const offset = bookOffset();
  const cover = offset > 0 && state.page <= offset;
  const shown = cover ? state.page : state.page - offset;   // pdfToBookPage()
  const shownTotal = total - offset;
  el.pageTotal.textContent = "/ " + shownTotal;
  el.pageInput.value = String(shown);
  el.pageInput.max = String(shownTotal);
  el.pageInput.title = cover
    ? `Cover — PDF page ${state.page} of ${total}`
    : `Printed page ${shown} (PDF page ${state.page} of ${total})`;
  el.pageInput.classList.toggle("is-cover", cover);
  if (el.pageCover) {
    el.pageCover.textContent = "Cover";
    el.pageCover.classList.toggle("hidden", !cover);
  }
  el.prevPage.disabled = state.page <= 1;
  el.nextPage.disabled = state.page >= total;
}

function schedulePageSave() {
  if (!state.levelId) return;
  pendingPageSave = true;
  if (savePageTimer) clearTimeout(savePageTimer);
  savePageTimer = setTimeout(() => savePageNow(false), 350);
}

async function savePageNow(keepalive = false) {
  if (!state.levelId) return;
  if (savePageTimer) { clearTimeout(savePageTimer); savePageTimer = null; }
  pendingPageSave = false;
  try {
    await apiFetch(`/api/state/${encodeURIComponent(state.levelId)}/${state.book}/page`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      keepalive: !!keepalive,
      body: JSON.stringify({ last_page: state.page }),
    });
  } catch (e) { /* ignore */ }
}

function gotoPage(n, fromInput) {
  uncoverReader();
  const total = pageCount();
  const target = clamp(Math.round(Number(n) || 1), 1, total);
  if (target === state.page && !fromInput) { updatePager(); syncUnitForCurrentPage(); return; }
  const direction = target < state.page ? -1 : 1;
  state.page = target;
  bookPages[state.book] = target;
  renderPages(direction);
  syncUnitForCurrentPage();
  schedulePageSave();
  saveLocal();
  syncBookmarkButton();
}

/* Gate 14E: a far manual jump (typed page, Diff > 3) behaves like a jump pin —
 * the old page is remembered so the floating "↩ Back to p.XX" can return. */
const MANUAL_BACK_THRESHOLD = 3;

/* Gate 14H: the number typed in #page-input is the *printed* page, so it has to
 * be converted back to a PDF page before the viewer moves (157 + 2 = 159). */
function gotoPageTyped(raw) {
  const total = pageCount();
  const typed = Math.round(Number(raw) || 1);
  const target = clamp(bookToPdfPage(typed), 1, total);
  if (Math.abs(target - state.page) > MANUAL_BACK_THRESHOLD) {
    rememberReadingPosition();
    updateBackButton();
  }
  gotoPage(target, true);
}

function setBook(book, exactPage = null) {
  if (!manifest || !manifest.books || !manifest.books[book]) return;
  uncoverReader();
  if (book === state.book) return;
  // Gate 14-UX: remember the unit the reader is on, then land on that same
  // unit's first page in the new book (6A in the SB -> 6A in the WB/TG).
  const unitId = activeUnit();
  const jumpTo = exactPage ?? (unitId ? unitStartInBook(unitId, book) : null);
  finishAllTextEditing();
  bookPages[state.book] = state.page;
  savePageNow();
  state.book = book;
  if (jumpTo != null && jumpTo >= 1 && jumpTo <= pageCount()) {
    state.page = jumpTo;
  } else {
    state.page = clamp(bookPages[book] || 1, 1, pageCount());
  }
  bookPages[book] = state.page;
  if (exactPage === null) clearNavHistory();
  syncBookButtons();
  updateCalibrateBtn();
  renderPages();
  syncUnitForCurrentPage();
  renderSidebar();
  schedulePageSave();
  if (exactPage === null) status(jumpTo != null
    ? `${book.toUpperCase()} · unit ${unitId} starts on page ${state.page}.`
    : `${book.toUpperCase()} · page ${state.page}.`);
  saveLocal();
  syncBookmarkButton();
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
function currentLibraryKey() {
  return String((state.setupInfo && state.setupInfo.source_root) || "local").trim() || "local";
}

function activeBannerPrompt() {
  for (const a of annos) {
    const p = draftPrompts.get(`${a.levelId}|${a.book}|${a.page}`);
    if (p) return p;
  }
  return null;
}

function refreshOffPageDraft() {
  if (draftPrompts.size > 0) {
    offPageDraft = null;
    renderDraftBanner();
    return;
  }
  const visible = new Set(annos.map((a) => `${a.levelId}|${a.book}|${a.page}`));
  const drafts = listLocalDrafts(currentLibraryKey(), state.profileId);
  offPageDraft = drafts.find((d) => !visible.has(`${d.levelId}|${d.book}|${d.page}`)) || null;
  renderDraftBanner();
}

function handleDraftPrompt(anno, info) {
  if (!annos.includes(anno)) return;
  const k = `${anno.levelId}|${anno.book}|${anno.page}`;
  if (info) draftPrompts.set(k, info);
  else draftPrompts.delete(k);
  if (draftPrompts.size > 0) offPageDraft = null;
  else refreshOffPageDraft();
  renderDraftBanner();
}

function renderDraftBanner() {
  if (!el.draftBanner) return;
  const prompt = activeBannerPrompt();
  const profLabel = state.profileName || state.profileId || "Default";
  if (prompt) {
    const dCount = (prompt.draftStrokes || []).length;
    const sCount = (prompt.serverStrokes || []).length;
    const isConflict = prompt.kind === "conflict";
    const mode = prompt.anno._compareMode || "both";
    el.draftBanner.classList.remove("hidden");
    el.draftBanner.classList.toggle("is-conflict", isConflict);
    el.draftBannerText.textContent = isConflict
      ? `Conflict on ${prompt.book.toUpperCase()} p.${prompt.page} (${profLabel}): My Draft (${dCount}) vs Server (${sCount}). Compare and choose:`
      : `Unsaved draft for ${prompt.book.toUpperCase()} p.${prompt.page} (${profLabel}): My Draft (${dCount}) vs Server (${sCount}).`;
    if (el.draftBannerLegend) el.draftBannerLegend.classList.toggle("hidden", mode !== "both");
    if (el.draftCompareGroup) {
      el.draftCompareGroup.classList.remove("hidden");
      el.draftCompareGroup.querySelectorAll("button[data-preview]").forEach((btn) => {
        const key = btn.dataset.preview;
        if (key === "draft") btn.textContent = `My Draft (${dCount})`;
        else if (key === "server") btn.textContent = `Server (${sCount})`;
        else btn.textContent = "Compare Both";
        btn.classList.toggle("active", key === mode);
      });
    }
    if (el.draftOpenBtn) el.draftOpenBtn.classList.add("hidden");
    if (el.draftRestoreBtn) {
      el.draftRestoreBtn.classList.remove("hidden");
      el.draftRestoreBtn.textContent = isConflict ? "Keep My Draft" : "Restore Draft";
    }
    if (el.draftMergeBtn) {
      el.draftMergeBtn.classList.toggle("hidden", !(isConflict || sCount > 0));
      el.draftMergeBtn.textContent = "Keep Both";
    }
    if (el.draftKeepServerBtn) {
      el.draftKeepServerBtn.classList.remove("hidden");
      el.draftKeepServerBtn.textContent = (isConflict || sCount > 0) ? "Keep Server" : "Discard Draft";
    }
    return;
  }
  if (offPageDraft) {
    const dCount = (offPageDraft.strokes || []).length;
    el.draftBanner.classList.remove("hidden", "is-conflict");
    el.draftBannerText.textContent = `Saved offline draft for ${String(offPageDraft.book || "").toUpperCase()} p.${offPageDraft.page} (${profLabel}): ${dCount} stroke(s).`;
    if (el.draftBannerLegend) el.draftBannerLegend.classList.add("hidden");
    if (el.draftCompareGroup) el.draftCompareGroup.classList.add("hidden");
    if (el.draftOpenBtn) el.draftOpenBtn.classList.remove("hidden");
    if (el.draftRestoreBtn) el.draftRestoreBtn.classList.add("hidden");
    if (el.draftMergeBtn) el.draftMergeBtn.classList.add("hidden");
    if (el.draftKeepServerBtn) {
      el.draftKeepServerBtn.classList.remove("hidden");
      el.draftKeepServerBtn.textContent = "Discard Draft";
    }
    return;
  }
  el.draftBanner.classList.add("hidden");
  el.draftBanner.classList.remove("is-conflict");
}

let previewTimer;
let pendingPreview;

function pageImageUrl(page, scale) {
  return `/api/levels/${encodeURIComponent(state.levelId)}/books/${state.book}/page/${page}?scale=${scale}&v=${libraryEpoch}&r=2`;
}

function queueAdjacentPage(direction) {
  clearTimeout(previewTimer);
  if (state.book === "tg" || !state.setupInfo?.is_local_client) return;
  const page = state.page + direction * state.view;
  if (page < 1 || page > pageCount()) return;
  const images = Array.from(el.pages.querySelectorAll(".page-img"));
  if (!images.every(img => img.complete && img.naturalWidth)) return;
  const url = pageImageUrl(page, images[0].dataset.scale);
  previewTimer = setTimeout(() => {
    if (document.hidden || state.splitActive || navigator.connection?.saveData) return;
    const preview = new Image();
    preview.fetchPriority = "low";
    preview.onload = preview.onerror = () => {
      if (pendingPreview === preview) pendingPreview = null;
    };
    pendingPreview = preview;
    preview.src = url;
  }, 400);
}

function renderPages(direction = 1) {
  liveLesson?.pageChanged();
  clearTimeout(previewTimer);
  clearTimeout(downscaleTimer);
  clearBookText(el.pages);
  for (const a of annos) a.destroy();
  for (const layer of curtainLayers) layer.destroy();
  curtainLayers = [];
  annos = [];
  for (const t of textLayers) t.destroy();
  textLayers = [];
  activeAnno = null;
  draftPrompts.clear();
  offPageDraft = null;
  renderDraftBanner();
  // Gate 7: stop observing the page wraps we are about to destroy, then
  // re-arm once the new ones exist (avoids "ResizeObserver loop" errors).
  pageScaleObserver.disconnect();
  el.pages.innerHTML = "";
  if (!manifest) return;

  const total = pageCount();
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
    on(img, "load", () => {
      if (!el.pages.contains(img)) return;
      if (!aspect && img.naturalHeight) { aspect = img.naturalWidth / img.naturalHeight; relayout(); }
      queueAdjacentPage(direction);
    });
    on(img, "error", () => { status(`Failed to render ${state.book.toUpperCase()} page ${page}.`); });
    const pageUrl = `/api/levels/${encodeURIComponent(state.levelId)}/books/${state.book}/page/${page}`;
    wrap.dataset.bookTextUrl = `${pageUrl}/text`;
    wrap.appendChild(img);

    const anno = new PageAnnotations(wrap, {
      onError: status,
      libraryKey: currentLibraryKey(),
      onDraftPrompt: (info) => handleDraftPrompt(anno, info),
      levelId: state.levelId, book: state.book, page, tool: state.tool,
      color: state.color, size: state.size,
      getMode: () => (pendingPin ? "pin" : state.tool),
      onPinActivate: (pin, e) => onPinActivate(pin, e),
      onPinDelete: (pin) => onPinDelete(pin),
      onFocus: () => { activeAnno = anno; },
      onDirty: () => { activeAnno = anno; },
    });
    anno.setDrawing(true);
    annos.push(anno);

    const tlayer = new TextBoxLayer(wrap, {
      onError: status,
      levelId: state.levelId, book: state.book, page,
      getColor: () => state.color,
      getSize: () => state.size,
      getMode: () => (pendingPin ? "pin" : state.tool),
      // Gate 7: text edits must not hijack the undo target — only a real
      // pen/highlighter stroke (PageAnnotations) updates activeAnno.
    });
    textLayers.push(tlayer);

    on(wrap, "click", (e) => onPageClick(e, wrap, anno, tlayer));
    el.pages.appendChild(wrap);

    anno.load().then(() => { if (annos.includes(anno)) refreshOffPageDraft(); });
    tlayer.load();
    const curtains = createCurtains(wrap, { levelId: state.levelId, book: state.book, page, status });
    curtains.setEditing(lessonMode === "curtains");
    curtainLayers.push(curtains);
  }

  refreshPageScaleObservers();

  status(shown ? "" : "No page to display.");
  updatePdfTextPages();
  updatePager();
  relayout();
}

/* ------------------------------------------------------------------- zoom */
function desiredScale(pct) {
  const base = BASE_SCALE[state.view] || 2.0;
  return pct > HI_RES_THRESHOLD ? HI_RES_SCALE : base;
}

let downscaleTimer;

function applyImageScale(want) {
  let changed = false;
  for (const wrap of el.pages.children) {
    const img = wrap.querySelector(".page-img");
    if (!img) continue;
    if (String(img.dataset.scale) === String(want)) continue;
    const page = wrap.dataset.page;
    img.dataset.scale = String(want);
    changed = true;
    clearTimeout(previewTimer);
    img.src = pageImageUrl(page, want);
  }
  if (changed && pendingPreview) {
    // Let the browser share an in-flight image with the newly visible page.
    const visible = Array.from(el.pages.querySelectorAll(".page-img"));
    if (!visible.some(img => img.src === pendingPreview.src)) pendingPreview.removeAttribute("src");
    pendingPreview = null;
  }
}

function relayout() {
  const wraps = Array.from(el.pages.children);
  if (!wraps.length) return;
  const pad = 16;
  const gap = 12;
  const availW = Math.max(120, el.viewer.clientWidth - pad - 2);
  const availH = Math.max(120, el.viewer.clientHeight - pad - 2);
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
  if (!zoomEntryActive) el.zoomValue.textContent = pct + "%";
  syncZoomButtons();

  // Keep the sharper raster during a quick zoom-out or page turn. New
  // pages and zoom-ins always request the desired resolution immediately.
  clearTimeout(downscaleTimer);
  const scale = desiredScale(pct);
  if (scale < HI_RES_SCALE && Number(wraps[0].querySelector(".page-img").dataset.scale) === HI_RES_SCALE) {
    downscaleTimer = setTimeout(() => applyImageScale(scale), 200);
  } else {
    applyImageScale(scale);
  }
  if (state.splitActive && !presentation) relayoutSplit();
}

function setZoomMode(mode) {
  state.zoomMode = mode;
  if (mode === "fit") state.zoomPct = 100;
  const { clientWidth, clientHeight } = el.viewer;
  relayout();
  // Settle a scrollbar change before the reader can scroll or open Find.
  if (clientWidth !== el.viewer.clientWidth || clientHeight !== el.viewer.clientHeight) relayout();
  saveLocal();
}

function nudgeZoom(delta) {
  const base = state.zoomMode === "fit" ? 100 : (state.effectivePct || state.zoomPct);
  state.zoomPct = clamp(Math.round(base + delta), MIN_ZOOM, MAX_ZOOM);
  setZoomMode("custom");
}

// Keep Fit/Width active if the displayed percentage was left unchanged.
let zoomEntryActive = false;
let zoomEntryOriginal = "";

function finishZoomEntry(commit) {
  if (!zoomEntryActive) return;
  zoomEntryActive = false;
  const raw = el.zoomValue.textContent.trim();
  el.zoomValue.textContent = (state.effectivePct || 100) + "%";
  if (!commit || raw === zoomEntryOriginal) return;
  const match = /^(\d{1,3})\s*%?$/.exec(raw);
  const pct = match ? Number(match[1]) : 0;
  if (pct < MIN_ZOOM || pct > MAX_ZOOM) {
    status(`Zoom must be between ${MIN_ZOOM}% and ${MAX_ZOOM}%.`);
    return;
  }
  state.zoomPct = pct;
  setZoomMode("custom");
  status("");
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

const lessonModes = ["curtains", "laser", "spotlight"];

function setLessonMode(mode) {
  if (lessonMode === mode) return;
  lessonMode = mode;
  const editing = mode === "curtains";
  lessonPointer?.setMode(editing ? null : mode);
  for (const layer of curtainLayers) layer.setEditing(editing);
  for (const name of lessonModes) {
    const button = $("lesson-" + name);
    button.classList.toggle("active", mode === name);
    button.setAttribute("aria-pressed", String(mode === name));
  }
  $("curtain-show").classList.toggle("hidden", !editing);
  $("curtain-hide").classList.toggle("hidden", !editing);
  syncToolButtons();
}

function toggleLessonTimer() {
  const host = $("lesson-timer");
  if (lessonTimer) {
    lessonTimer.close();
    lessonTimer = null;
  } else {
    lessonTimer = createLessonTimer(host);
  }
  host.classList.toggle("hidden", !lessonTimer);
  $("lesson-timer-toggle").classList.toggle("active", !!lessonTimer);
  $("lesson-timer-toggle").setAttribute("aria-pressed", String(!!lessonTimer));
}

function setTool(tool) {
  setLessonMode(null);
  if (tool !== "cursor" && selectingPdfText) setPdfTextSelection(false);
  if (tool !== "cursor" && !state.drawVisible) setDrawVisible(true);
  state.tool = tool;
  for (const a of annos) a.setTool(tool);
  el.viewer.classList.toggle("text-mode", tool === "text");
  syncToolButtons();
  syncToolCursor();
  if (tool !== "cursor") finishAllTextEditing(false);
  if (pendingPin && tool !== "cursor") cancelPin();
  saveLocal();
}

function updatePdfTextPages() {
  for (const root of [el.pages, el.splitPages]) {
    for (const wrap of root.querySelectorAll("[data-book-text-url]")) {
      updateBookText(wrap, selectingPdfText, status);
    }
  }
}

function setPdfTextSelection(enabled) {
  if (enabled) {
    cancelPin();
    finishAllTextEditing();
    setTool("cursor");
    status("Drag to select page text, then press Ctrl+C.");
  } else {
    const selection = document.getSelection();
    if (selection?.anchorNode?.parentElement?.closest(".pdf-page-text")) selection.removeAllRanges();
    status("");
  }
  selectingPdfText = enabled;
  el.viewer.classList.toggle("selecting-pdf-text", enabled);
  const button = $("pdf-text-toggle");
  if (button) {
    button.classList.toggle("active", enabled);
    button.setAttribute("aria-pressed", String(enabled));
  }
  updatePdfTextPages();
}

function onPageClick(event, wrap, anno, tlayer) {
  if (event.target.closest(".tb-item")) return;
  if (textLayers.some((t) => t.wasRecentlyDragged())) return;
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

async function onPinActivate(pin, event) {
  // UX fix: a pin click plays its media with ANY tool selected (the badge
  // stops propagation on pointerdown, so no stroke/text box is created).
  if (pin.media_type === "jump") {
    jumpToPinPage(pin, event);
    return;
  }
  if (pin.media_type === "audio") {
    const a = audioById.get(pin.media_id);
    if (a) playAudio(a, { fromPin: true });
    else status("This recording is missing from the index. Check the library and scan it again.");
  } else {
    const v = videoById.get(pin.media_id);
    if (v) openVideo(v);
    else status("This video is missing from the index. Check the library and scan it again.");
  }
}

/* Keep plain jumps in the main reader with its pins and Back history.
 * Only an explicit Ctrl/Cmd-click replaces the reference in Split-View. */
function jumpToPinPage(pin, event) {
  const match = /^p_(\d+)$/.exec(String(pin.media_id || ""));
  if (!match) return;
  const target = Number(match[1]);
  if (!Number.isFinite(target)) return;
  if (!presentation && (event?.ctrlKey || event?.metaKey)) {
    openSplitAt(state.book, target);
    return;
  }
  // Gate 14-Fix: a *return* pin (a [↪ p.XX] badge that points back up the book,
  // e.g. the one on a Grammar Bank page) is itself the way back.  Clicking it
  // clears the jump history and hides the floating Back button instead of
  // stacking yet another entry on the stack.
  if (target <= state.page) {
    window._navHistory = [];
  } else {
    rememberReadingPosition();
  }
  updateBackButton();
  gotoPage(target);
}

function rememberReadingPosition() {
  const { levelId, book, page, view, zoomMode, zoomPct } = state;
  const v = el.viewer;
  const history = window._navHistory;
  history.push({
    levelId, book, page, view, zoomMode, zoomPct,
    x: v.scrollLeft / Math.max(1, v.scrollWidth - v.clientWidth),
    y: v.scrollTop / Math.max(1, v.scrollHeight - v.clientHeight),
    ratios: Array.from(el.pages.querySelectorAll(".page-img"), img =>
      img.naturalHeight ? img.naturalWidth / img.naturalHeight : null),
  });
  if (history.length > 50) history.shift();
}

function uncoverReader() {
  if (!presentation && !state.sidebarCollapsed && window.matchMedia("(max-width: 960px)").matches) {
    setSidebarCollapsed(true);
  }
}

function openStudyPage(book, page) {
  if (!manifest?.books?.[book] || page < 1 || page > pageCount(book)) return;
  if (book === state.book && page === state.page) return uncoverReader();
  rememberReadingPosition();
  if (book === state.book) gotoPage(page);
  else setBook(book, page);
  updateBackButton();
  el.viewer.scrollTo(0, 0);
}

function updateBackButton() {
  const history = window._navHistory || [];
  if (!history.length) {
    el.backBtn.classList.add("hidden");
    return;
  }
  const last = history[history.length - 1];
  // Gate 14H: the button must repeat the number printed in the corner of the
  // sheet (p.93), not the raw PDF page (95), so it matches the jump pin label.
  const cover = isCoverPdfPage(last.page, last.book);
  const label = cover ? "Cover" : `p.${pdfToBookPage(last.page, last.book)}`;
  const book = last.book.toUpperCase();
  el.backBtn.textContent = `↩ Back to ${last.book === state.book ? "" : book + " "}${label}`;
  el.backBtn.title = `Return to ${book} ${label} (PDF page ${last.page})`;
  el.backBtn.classList.remove("hidden");
}

function goBack() {
  const history = window._navHistory || [];
  if (!history.length) { updateBackButton(); return; }
  const last = history.pop();
  if (last.levelId !== state.levelId || !manifest?.books?.[last.book] ||
      last.page > pageCount(last.book) || (last.book === "tg" && manifest.keys_hidden)) {
    clearNavHistory();
    return;
  }
  state.view = last.view;
  state.zoomMode = last.zoomMode;
  state.zoomPct = last.zoomPct;
  syncViewButtons();
  if (last.book !== state.book) setBook(last.book, last.page);
  else gotoPage(last.page, true);
  // Reserve the original page heights before the JPEGs arrive. A late load
  // must never move the reader after another navigation or manual scroll.
  el.pages.querySelectorAll(".page-img").forEach((img, i) => {
    if (last.ratios[i]) img.style.aspectRatio = "auto " + last.ratios[i];
  });
  // Fit uses the inner viewport, which shrinks when the scrollbars reappear.
  relayout();
  const v = el.viewer;
  v.scrollTo(last.x * (v.scrollWidth - v.clientWidth), last.y * (v.scrollHeight - v.clientHeight));
  updateBackButton();
}

function clearNavHistory() {
  window._navHistory = [];
  updateBackButton();
}

async function onPinDelete(pin) {
  if (!window.confirm(`Delete pin "${pin.label || pin.media_id}"?`)) return;
  try {
    const res = await apiFetch("/api/pins/" + pin.id, { method: "DELETE" });
    if (!res.ok) throw new Error();
  } catch {
    status("Could not delete the marker. Check the connection and try again.");
    return;
  }
  for (const a of annos) a.removePin(pin.id);
  status("Pin deleted.");
}

function startPinPlacement(mediaType, mediaId, label) {
  setLessonMode(null);
  if (selectingPdfText) setPdfTextSelection(false);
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
    const res = await anno.request("/api/pins", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        level_id: anno.levelId, book: anno.book, page, x, y,
        media_type: pending.media_type, media_id: pending.media_id, label: pending.label,
      }),
    });
    if (!res.ok) throw new Error();
    anno.addPin(await res.json());
    status(`Pin [${pending.label}] placed.`);
  } catch { status("Could not save this marker. Check the connection and try again."); }
}

/* -------------------------------------------------------------------- text */
function finishAllTextEditing(save = true) {
  let done = false;
  for (const t of textLayers) if (t.finishEditing()) done = true;
  return done;
}

/* ----------------------------------------------------------- media playback */
/* Gate 14-UX: only one track may ever be audible.  A capture-phase `play`
 * listener on the document pauses every other <audio>/<video> — the bottom
 * player, the video modal, and any media a page might carry in the future. */
function pauseOtherMedia(active) {
  for (const node of document.querySelectorAll("audio, video")) {
    if (node === active || node.paused) continue;
    try { node.pause(); } catch (e) { /* ignore */ }
  }
}

function setupMedia() {
  // Gate 14-UX: only one track may ever be audible.  A capture-phase `play`
  // listener catches the bottom player, the video modal and any <audio>/<video>
  // a page might carry, and pauses every other one.
  on(document, "play", (event) => {
    const target = event.target;
    if (!target) return;
    const tag = String(target.tagName || "").toUpperCase();
    if (tag !== "AUDIO" && tag !== "VIDEO") return;
    pauseOtherMedia(target);
    // playAudio opens the panel when a track is chosen. A delayed play event
    // from resuming in Present must not reopen it after the teacher exits.
  }, true);
}

function syncActiveAudioCards() {
  const playing = !!(el.abAudio && !el.abAudio.paused && hasTrack);
  el.presentAudio.classList.toggle("hidden", !presentation || !hasTrack);
  el.presentAudio.textContent = playing ? "Pause" : "Play";
  if (el.abMiniPlay) {
    el.abMiniPlay.textContent = playing ? "⏸" : "▶";
  }
  if (!el.tabAudio) return;
  for (const card of el.tabAudio.querySelectorAll(".audio-card")) {
    const isThis = !!(activeAudioId && card.dataset.audioId === activeAudioId);
    card.classList.toggle("is-playing", isThis);
    const pill = card.querySelector(".playing-pill");
    if (pill) {
      pill.classList.toggle("hidden", !isThis);
      if (isThis) pill.textContent = playing ? "▶ Playing" : "❚❚ Paused";
    }
  }
}

function toggleActiveAudio() {
  if (!hasTrack) return;
  if (el.abAudio.paused) el.abAudio.play().catch(() => {});
  else el.abAudio.pause();
}

function _fmtMMSS(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, "0")}`;
}

function syncAudioABButton() {
  const btn = $("ab-loop");
  if (!btn) return;
  btn.classList.remove("active", "active-a");
  if (abLoopA == null) {
    btn.textContent = "A–B";
    btn.setAttribute("aria-pressed", "false");
    btn.title = "A–B phrase repeat: click to mark start (A)";
  } else if (abLoopB == null) {
    btn.textContent = `A ${_fmtMMSS(abLoopA)}→B`;
    btn.classList.add("active-a");
    btn.setAttribute("aria-pressed", "true");
    btn.title = `Start A at ${_fmtMMSS(abLoopA)} — click again to mark end (B)`;
  } else {
    btn.textContent = `${_fmtMMSS(abLoopA)}–${_fmtMMSS(abLoopB)} ✕`;
    btn.classList.add("active");
    btn.setAttribute("aria-pressed", "true");
    btn.title = `Repeating ${_fmtMMSS(abLoopA)}–${_fmtMMSS(abLoopB)} — click to clear`;
  }
}

function clearAudioABLoop() {
  abLoopA = null;
  abLoopB = null;
  syncAudioABButton();
}

function cycleAudioABLoop() {
  if (!hasTrack || !el.abAudio) return;
  const now = Number(el.abAudio.currentTime) || 0;
  if (abLoopA == null) {
    abLoopA = now;
  } else if (abLoopB == null) {
    const lo = Math.min(abLoopA, now);
    const hi = Math.max(abLoopA, now);
    if (hi - lo < 0.25) {
      // Second click on essentially the same spot cancels A without an empty loop.
      abLoopA = null;
      abLoopB = null;
    } else {
      abLoopA = lo;
      abLoopB = hi;
      el.abAudio.currentTime = abLoopA;
      if (el.abAudio.paused) el.abAudio.play().catch(() => {});
    }
  } else {
    abLoopA = null;
    abLoopB = null;
  }
  syncAudioABButton();
}

let repeatFeedbackTimer;
function setRepeatTrack(enabled) {
  clearTimeout(repeatFeedbackTimer);
  $("repeat-feedback").textContent = "";
  el.abAudio.loop = enabled;
  const button = $("ab-repeat");
  button.classList.toggle("active", enabled);
  button.setAttribute("aria-pressed", String(enabled));
}

function playAudio(audio, { fromPin = false } = {}) {
  setRepeatTrack(false);
  clearAudioABLoop();
  activeAudioId = audio.id;
  el.abTitle.textContent = audio.unit_id ? `${audio.label} · ${audio.unit_id}` : (audio.label || audio.id);
  const player = el.abAudio;
  const src = mediaUrl(audio.rel_path) + "?v=" + encodeURIComponent(libraryEpoch);
  if (player.getAttribute("src") === src && !player.error && player.readyState >= player.HAVE_METADATA) {
    player.currentTime = 0;
  } else {
    player.src = src;
  }
  el.abAudio.playbackRate = state.audioRate || 1.0;
  el.abAudio.play().catch(() => {});
  hasTrack = true;
  if (!fromPin) {
    setAudioMinimized(false);
    if (!presentation && state.sidebarCollapsed) setSidebarCollapsed(false);
  }
  setAudioBar(true);
  syncActiveAudioCards();
}

function updateSubtitlesButton() {
  if (!el.vmSubs) return;
  if (videoTrack) videoSubsOn = videoTrack.track.mode === "showing";
  const hasSubs = !!(videoTrack || currentVideo?.sub_rel_path);
  el.vmSubs.classList.toggle("hidden", !hasSubs);
  el.vmSubs.disabled = !!videoSubsSwap;
  el.vmSubs.textContent = videoSubsOn ? "Subtitles: ON" : "Subtitles: OFF";
  el.vmSubs.classList.toggle("active", !!videoSubsOn);
  el.vmSubs.setAttribute("aria-pressed", String(videoSubsOn));
}

function setVideoPractice(enabled) {
  const host = $("vm-practice");
  videoPractice?.destroy();
  videoPractice = null;
  $("vm-practice-status").textContent = "";
  host.classList.toggle("hidden", !enabled);
  $("vm-practice-btn").setAttribute("aria-expanded", String(enabled));
  $("vm-practice-btn").classList.toggle("active", enabled);
  el.videoModal.classList.toggle("practicing", enabled);
  if (videoTrack && videoTrack.track.mode !== "showing") {
    videoTrack.track.mode = enabled ? "hidden" : "disabled";
  }
  if (enabled) {
    videoPractice = createVideoPractice(host, el.vmVideo, videoTrack, $("vm-practice-status"));
  }
}

function clearVideoSubtitles() {
  setVideoPractice(false);
  videoTrack?.remove();
  videoTrack = null;
  clearVideoSubtitleSwap();
  $("vm-subs-status").textContent = "";
}

function clearVideoSubtitleSwap() {
  videoSubsSwap?.abort();
  videoSubsSwap = null;
}

function handleVideoTrackError(track) {
  if (videoTrack !== track) return;
  track.remove();
  videoTrack = null;
  videoSubsOn = false;
  $("vm-subs-status").textContent = "Subtitle track could not load.";
  updateSubtitlesButton();
}

function toggleVideoSubtitles() {
  if (!currentVideo || !el.vmVideo || videoSubsSwap) return;
  if (videoTrack?.readyState === HTMLTrackElement.ERROR) handleVideoTrackError(videoTrack);
  if (videoTrack) {
    videoTrack.track.mode = videoTrack.track.mode === "showing"
      ? (videoPractice ? "hidden" : "disabled") : "showing";
    updateSubtitlesButton();
    return;
  }
  if (!currentVideo.sub_rel_path) return;
  const wasPlaying = !el.vmVideo.paused;
  const pos = Number.isFinite(el.vmVideo.currentTime) ? el.vmVideo.currentTime : 0;
  const loadVersion = (withSubs) => {
    videoSubsSwap = new AbortController();
    const options = { once: true, signal: videoSubsSwap.signal };
    updateSubtitlesButton();
    el.vmVideo.addEventListener("loadedmetadata", () => {
      clearVideoSubtitleSwap();
      videoSubsOn = withSubs;
      updateSubtitlesButton();
      try {
        el.vmVideo.currentTime = Number.isFinite(el.vmVideo.duration)
          ? Math.min(pos, el.vmVideo.duration) : pos;
      } catch (e) { /* ignore */ }
      if (wasPlaying) el.vmVideo.play().catch(() => {});
    }, options);
    el.vmVideo.addEventListener("error", () => {
      clearVideoSubtitleSwap();
      videoSubsOn = false;
      $("vm-subs-status").textContent = withSubs ? "Video with subtitles could not load." : "Video could not load.";
      if (withSubs) loadVersion(false);
      else updateSubtitlesButton();
    }, options);
    el.vmVideo.src = mediaUrl(withSubs ? currentVideo.sub_rel_path : currentVideo.rel_path);
    el.vmVideo.playbackRate = state.videoRate || 1.0;
  };
  $("vm-subs-status").textContent = "";
  loadVersion(!videoSubsOn);
}

function updateVideoTranscriptUI() {
  const hasTr = !!currentVideo?.transcript?.trim();
  if (el.vmTranscriptBtn) {
    el.vmTranscriptBtn.classList.toggle("hidden", !hasTr);
    el.vmTranscriptBtn.classList.toggle("active", hasTr && videoTranscriptOn);
    el.vmTranscriptBtn.setAttribute("aria-expanded", hasTr && videoTranscriptOn ? "true" : "false");
    el.vmTranscriptBtn.textContent = videoTranscriptOn ? "Transcript: ON" : "Transcript";
  }
  if (el.vmTranscript) {
    const show = hasTr && videoTranscriptOn;
    if (show && !el.vmTranscript.hasChildNodes()) {
      el.vmTranscript.innerHTML = formatTranscriptHtml(currentVideo.transcript);
    }
    el.vmTranscript.classList.toggle("hidden", !show);
    const box = el.videoModal ? el.videoModal.querySelector(".modal-box") : null;
    if (box) box.classList.toggle("has-transcript", show);
  }
}

function toggleVideoTranscript() {
  if (!currentVideo?.transcript?.trim()) return;
  videoTranscriptOn = !videoTranscriptOn;
  updateVideoTranscriptUI();
}

function openVideo(video, showTranscript = false) {
  clearVideoSubtitles();
  currentVideo = video;
  videoSubsOn = false;
  videoTranscriptOn = showTranscript && !!video.transcript?.trim();
  el.vmTitle.textContent = video.label || video.id;
  if (el.vmTranscript) el.vmTranscript.innerHTML = "";
  updateVideoTranscriptUI();
  el.vmVideo.src = mediaUrl(video.rel_path);
  if (video.sub_vtt_rel_path) {
    const track = document.createElement("track");
    track.kind = "subtitles";
    track.srclang = "en";
    track.label = "English";
    track.src = mediaUrl(video.sub_vtt_rel_path);
    track.addEventListener("error", () => handleVideoTrackError(track), { once: true });
    videoTrack = track;
    el.vmVideo.appendChild(track);
  }
  updateSubtitlesButton();
  el.vmVideo.playbackRate = state.videoRate || 1.0;
  el.videoModal.classList.remove("hidden");
  el.vmVideo.play().catch(() => {});
}

function closeVideo() {
  // Gate 14-Fix: hiding the modal is unconditional and comes first — a stray
  // `pause()` (or the global pauseOtherMedia interceptor) must never be able to
  // keep the dialog on screen.
  el.videoModal.classList.add("hidden");
  clearVideoSubtitles();
  currentVideo = null;
  videoSubsOn = false;
  videoTranscriptOn = false;
  updateSubtitlesButton();
  updateVideoTranscriptUI();
  if (el.vmTranscript) el.vmTranscript.innerHTML = "";
  if (el.vmVideo) {
    try { el.vmVideo.pause(); } catch (e) { /* ignore */ }
    try { el.vmVideo.currentTime = 0; } catch (e) { /* ignore */ }
    try { el.vmVideo.removeAttribute("src"); el.vmVideo.load(); } catch (e) { /* ignore */ }
  }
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
    on(btn, "click", () => {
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
    card.className = "card audio-card" + (activeAudioId === a.id ? " is-playing" : "");
    card.dataset.audioId = a.id;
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
    const pill = document.createElement("span");
    pill.className = "playing-pill" + (activeAudioId === a.id ? "" : " hidden");
    pill.textContent = (el.abAudio && !el.abAudio.paused) ? "▶ Playing" : "❚❚ Paused";
    label.appendChild(pill);
    row.appendChild(label);

    const btns = document.createElement("div");
    btns.className = "card-btns";

    const play = document.createElement("button");
    play.className = "mini play-btn";
    play.title = "Play track";
    play.setAttribute("aria-label", "Play track " + (a.label || a.id));
    play.innerHTML = '<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M4 2.5 13 8 4 13.5Z" fill="currentColor"/></svg>';
    on(play, "click", () => playAudio(a));
    btns.appendChild(play);

    const pin = document.createElement("button");
    pin.className = "pin-btn";
    pin.innerHTML = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M14 3l7 7-3 1-4 4-1 5-9-9 5-1 4-4zM8 16l-6 6"/></svg>';
    pin.title = "Place this track as a pin on the page";
    on(pin, "click", (e) => { e.stopPropagation(); startPinPlacement("audio", a.id, a.label || a.id); });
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
      details.addEventListener("toggle", () => {
        if (details.open && !body.hasChildNodes()) body.innerHTML = formatTranscriptHtml(a.transcript);
      });
      details.appendChild(body);
      card.appendChild(details);
    }
    el.tabAudio.appendChild(card);
  }

  if (filterInput) {
    on(filterInput, "input", () => {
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
    const play = () => openVideo(v, card.querySelector("details")?.open === true);
    on(open, "click", (e) => { e.stopPropagation(); play(); });
    btns.appendChild(open);

    if (v.subtitle_edition) {
      const edition = document.createElement("button");
      edition.className = "mini";
      edition.textContent = "CC edition";
      edition.title = "Open the separate video with built-in subtitles";
      on(edition, "click", (e) => {
        e.stopPropagation();
        openVideo(v.subtitle_edition);
      });
      btns.appendChild(edition);
    }

    const pin = document.createElement("button");
    pin.className = "pin-btn";
    pin.innerHTML = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M14 3l7 7-3 1-4 4-1 5-9-9 5-1 4-4zM8 16l-6 6"/></svg>';
    pin.title = "Place this video as a pin on the page";
    on(pin, "click", (e) => { e.stopPropagation(); startPinPlacement("video", v.id, compactVideoLabel(v)); });
    btns.appendChild(pin);

    row.appendChild(btns);
    card.appendChild(row);
    on(card, "click", play);
    if (v.transcript?.trim()) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Transcript";
      on(details, "click", (e) => e.stopPropagation());
      details.appendChild(summary);
      const body = document.createElement("div");
      body.className = "text-body transcript-body";
      details.addEventListener("toggle", () => {
        if (details.open && !body.hasChildNodes()) body.innerHTML = formatTranscriptHtml(v.transcript);
      });
      details.appendChild(body);
      card.appendChild(details);
    } else {
      const empty = document.createElement("p");
      empty.className = "text-body muted video-transcript-status";
      empty.textContent = "No transcript available for this video.";
      card.appendChild(empty);
    }
    el.tabVideo.appendChild(card);
  }

  if (filterInput) {
    on(filterInput, "input", () => {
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

function shouldUnwrapAkLine(prev, next) {
  if (!prev || !next) return false;
  if (/^[a-z]\s+/.test(next) || /^\d{1,2}\s+/.test(next)) return false;
  if (/^[A-Z]\s+/.test(next) || /^=/.test(next)) return false;
  if (/[=:]/.test(next) || /\s\/[^/]+\/\s*=/.test(next)) return false;
  if (/^\S+\s*:/.test(next)) return false;
  if (/[.!?]$/.test(prev)) return false;
  return /-$/.test(prev) || /[,;]$/.test(prev) || /^[a-z]/.test(next) ||
    /\b(of|the|a|an|to|for|and|or|in|on|with|their|your|his|her|its|from|by|as|is|are|was|were)$/i.test(prev);
}

function joinAkLines(lines) {
  const out = [];
  for (const raw of lines) {
    const ln = raw.trim();
    if (!ln) continue;
    if (out.length && shouldUnwrapAkLine(out[out.length - 1], ln)) {
      const prev = out[out.length - 1];
      out[out.length - 1] = prev.endsWith("-") ? (prev + ln) : (prev + " " + ln);
    } else {
      out.push(ln);
    }
  }
  return out;
}

export function formatAnswerKeyHtml(text) {
  if (!text) return '<div class="ak-empty">(no answer key for this book/level)</div>';
  const lines = String(text).split("\n").map((l) => l.trim());
  const sections = [];
  const loose = [];
  let current = null;
  let activeRow = null;
  const seenGb = new Set();

  const flushRow = () => {
    if (!activeRow) return;
    const joined = joinAkLines(activeRow.lines).map((ln) => markNumbers(escapeHtml(ln))).join("<br>");
    const html = `<div class="ak-row"><span class="ak-badge">${escapeHtml(activeRow.badge)}</span>` +
      `<span class="ak-text">${joined}</span></div>`;
    if (current) current.body.push(html);
    else loose.push(html);
    activeRow = null;
  };

  const push = (html) => {
    flushRow();
    if (current) current.body.push(html);
    else loose.push(html);
  };

  for (let i = 0; i < lines.length; i++) {
    let line = lines[i];
    if (!line) { push('<div class="ak-gap"></div>'); continue; }

    // Gate 14G: the Grammar Bank answers folded into the key are their own
    // section ("GRAMMAR BANK 9B") — recognise them before the numbered headers.
    let gb = line.match(/^GRAMMAR BANK\s+([0-9]{1,2}[A-C])$/i);
    if (gb) {
      flushRow();
      const unitCode = gb[1].toUpperCase();
      const isUpper = line === line.toUpperCase();
      let label = `GRAMMAR BANK ${unitCode}`;
      if (seenGb.has(unitCode)) {
        label = isUpper ? `GRAMMAR PRACTICE ${unitCode}` : `GRAMMAR BANK ${unitCode} (SB)`;
      } else {
        seenGb.add(unitCode);
      }
      current = {
        head: `<span class="ak-htext">${escapeHtml(label)}</span>`,
        body: [],
        cls: " ak-grammar",
      };
      sections.push(current);
      continue;
    }

    // Section header, e.g. "1 VOCABULARY FROM", "2 GRAMMAR", "3 PRONUNCIATION"
    let m = line.match(/^(\d+)\s+([A-Z][A-Z0-9&'’\/\- ]{2,})(.*)$/);
    if (m) {
      flushRow();
      let head = (m[2].trim() + " " + m[3].trim()).trim();
      while (i + 1 < lines.length) {
        const nxt = lines[i + 1];
        if (!nxt || /^\d/.test(nxt) || /^[a-h]\s+/.test(nxt) || /^[a-h]$/.test(nxt)) break;
        const isCaps = /^[A-Z][A-Z\s&'’\/\-]{1,}$/.test(nxt);
        const isLowerTail = !isCaps && nxt.length <= 32 && !/[=:\/]/.test(nxt) && /^[a-z]/.test(nxt);
        if (!isCaps && !isLowerTail) break;
        head += " " + nxt;
        i++;
        if (isLowerTail) break;
      }
      current = {
        head: `<span class="ak-hnum">${m[1]}</span>` +
          `<span class="ak-htext">${markNumbers(escapeHtml(head))}</span>`,
        body: [],
      };
      sections.push(current);
      continue;
    }

    // Sub-item row, e.g. "a  2  d   3  b" or standalone "c"
    m = line.match(/^([a-z])(?:\s+(.*))?$/);
    if (m && (m[2] !== undefined || /^[a-h]$/.test(line))) {
      flushRow();
      activeRow = { badge: m[1], lines: m[2] ? [m[2]] : [] };
      continue;
    }

    if (activeRow) {
      activeRow.lines.push(line);
      continue;
    }

    push(`<div class="ak-line">${markNumbers(escapeHtml(line))}</div>`);
  }
  flushRow();

  // Gate 14C: every section is a collapsed <details> micro-spoiler, so the
  // sidebar shows a tidy list and only the section the student opens reveals
  // its answers.
  const out = [];
  if (loose.length) {
    out.push('<details class="ak-section">' +
      '<summary class="ak-header"><span class="ak-htext">Answers</span></summary>' +
      `<div class="ak-body">${loose.join("")}</div></details>`);
  }
  for (const sec of sections) {
    out.push(`<details class="ak-section${sec.cls || ""}"><summary class="ak-header">${sec.head}</summary>` +
      `<div class="ak-body">${sec.body.join("")}</div></details>`);
  }
  return out.join("");
}

/* ------------------------------------------------------ transcript format */
const SPEAKER_WORDS = new Set([
  "interviewer", "presenter", "woman", "man", "narrator", "announcer",
  "host", "hostess", "teacher", "student", "guide", "customer", "waiter",
  "waitress", "receptionist", "doctor", "passenger", "driver", "officer",
  "speaker", "voice", "shop", "assistant", "reporter", "journalist",
  "male", "female",
]);
const NON_SPEAKER_COLON_WORDS = new Set([
  "note", "example", "examples", "tip", "answers", "answer", "key", "part", "extract",
]);
const SECTION_LETTERS = new Set(["G", "V", "P"]); // grammar / vocabulary / pronunciation

function isSpeakerToken(tok) {
  if (/^[A-Z]$/.test(tok)) return !SECTION_LETTERS.has(tok);
  if (/^[A-Z][0-9]$/.test(tok)) return true;
  if (tok === "Js") return true;
  return SPEAKER_WORDS.has(tok.toLowerCase());
}

function matchSpeaker(line) {
  // Colon form: "Interviewer: text" or proper names "Aasmah Mir: text"
  let m = line.match(/^([A-Za-z][A-Za-z0-9'’-]*(?:\s+[A-Za-z][A-Za-z0-9'’-]*)?):\s*(.+)$/);
  if (m) {
    const words = m[1].trim().split(/\s+/);
    if (words.every((w) => isSpeakerToken(w) || SPEAKER_WORDS.has(w.toLowerCase()))) {
      return { name: m[1].trim(), rest: m[2] };
    }
    if (
      words.length <= 2
      && words.every((w) => /^[A-Z][a-zA-Z'’-]*$/.test(w))
      && !NON_SPEAKER_COLON_WORDS.has(words[0].toLowerCase())
    ) {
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
  if (manifest.keys_hidden) {
    const h3 = document.createElement("h3");
    h3.textContent = "Keys & Teacher's Guide";
    el.tabKeys.appendChild(h3);
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "Answer keys and the Teacher's Guide are hidden in LAN Classroom mode.";
    el.tabKeys.appendChild(empty);
    return;
  }

  const unitId = activeUnit();
  const unit = unitInfo(unitId);

  const h3 = document.createElement("h3");
  h3.textContent = `Keys & Teacher's Guide — ${unitId || ""}`;
  el.tabKeys.appendChild(h3);

  // Gate 14-UX: the panel only offers the key of the book being read.  CSS
  // hides the SB blocks while the WB is open (and vice versa); the TG shows
  // both because it is the teacher's cross-reference.
  el.tabKeys.dataset.book = state.book;

  if (!unit) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "Select a unit first.";
    el.tabKeys.appendChild(empty);
    return;
  }

  const sub = document.createElement("div");
  sub.className = "muted keys-sub";
  sub.textContent = `Unit ${unit.unit_id} · Answer Key (all sections for this unit)`;
  el.tabKeys.appendChild(sub);

  const actions = document.createElement("div");
  actions.className = "keys-actions";

  const blocks = {};

  for (const [key, label] of [["sb", "SB Answer Key"], ["wb", "WB Answer Key"]]) {
    const btn = document.createElement("button");
    btn.className = "reveal-btn";
    btn.dataset.keyBook = key;
    btn.textContent = "Reveal " + label;
    on(btn, "click", () => {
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
    on(tgBtn, "click", () => {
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
    block.dataset.keyBook = key;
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

  // Gate 14-UX: only the key of the book being read is offered.  While the
  // Workbook is open the Student's Book key is hidden (and vice versa); the
  // Teacher's Guide keeps both, it is the cross-reference.  styles.css repeats
  // this through [data-book] as a second line of defence.
  if (state.book === "wb" || state.book === "sb") {
    const other = state.book === "wb" ? "sb" : "wb";
    if (blocks[other]) blocks[other].classList.add("hidden");
    const otherBtn = actions.querySelector(
      `button.reveal-btn[data-key-book="${other}"]`);
    if (otherBtn) otherBtn.classList.add("hidden");
  }

  // Gate 14G: on a back-of-book Grammar Bank page, reveal the Student's Book
  // key and auto-open its "GRAMMAR BANK <UNIT>" section.
  if (isGrammarBankPage() && blocks.sb) {
    blocks.sb.classList.remove("hidden");
    const sbBtn = actions.querySelector('button.reveal-btn[data-key-book="sb"]');
    if (sbBtn) sbBtn.textContent = "Hide SB Answer Key";
    const details = blocks.sb.querySelector("details.ak-grammar");
    if (details) details.open = true;
  }
}

/* ------------------------------------------------------------- calibration */
function updateCalibrateBtn() {
  const units = (manifest && manifest.units) || [];
  const hasHint = units.some((u) => u.sb_printed_page_hint != null);
  // Gate 14-Fix: the SB offset comes from the SB slot of the per-book state.
  const sbOffset = (state.bookState && state.bookState.sb)
    ? state.bookState.sb.page_offset : null;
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
    const res = await apiFetch(`/api/levels/${encodeURIComponent(state.levelId)}/calibrate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ book: "sb", unit_id: unitId, pdf_page: state.page }),
    });
    if (!res.ok) return;
    const data = await res.json();
    if (data.units) manifest.units = data.units;
    if (data.book_state) manifest.book_state = data.book_state;
    syncBookState();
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
  // Gate 14H: the right pane follows the same printed numbering as the left.
  const offset = bookOffset(state.splitBook);
  const shown = state.splitPage <= offset ? state.splitPage : state.splitPage - offset;
  el.splitTotal.textContent = "/ " + (total - offset);
  el.splitPage.value = String(shown);
  el.splitPage.max = String(total - offset);
  el.splitPrev.disabled = state.splitPage <= 1;
  el.splitNext.disabled = state.splitPage >= total;
}

function renderSplitPages() {
  clearBookText(el.splitPages);
  // Gate 7: detach the observer before destroying the split wraps; re-arm for
  // whatever survives/rebuilds at the end of each branch.
  pageScaleObserver.disconnect();
  el.splitPages.innerHTML = "";
  const splitKey = `${state.levelId}:${state.splitBook}`;
  if (splitKey !== lastSplitBookKey) {
    splitAspect = 0;
    lastSplitBookKey = splitKey;
  }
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
  on(img, "load", () => {
    if (img.naturalHeight) { splitAspect = img.naturalWidth / img.naturalHeight; relayoutSplit(); }
  });
  const pageUrl = `/api/levels/${encodeURIComponent(state.levelId)}/books/${book}/page/${state.splitPage}`;
  img.src = `${pageUrl}?scale=${scale}&v=${libraryEpoch}&r=2`;
  wrap.dataset.bookTextUrl = `${pageUrl}/text`;
  wrap.appendChild(img);
  el.splitPages.appendChild(wrap);
  refreshPageScaleObservers();
  updateSplitPager();
  relayoutSplit();
  updatePdfTextPages();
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
  img.src = `/api/levels/${encodeURIComponent(state.levelId)}/books/${state.splitBook}/page/${state.splitPage}?scale=${want}&v=${libraryEpoch}&r=2`;
}

function relayoutSplit() {
  if (!state.splitActive) return;
  const wrap = el.splitPages.querySelector(".page-wrap");
  if (!wrap) return;
  const availW = Math.max(120, el.splitViewer.clientWidth - 26);
  const availH = Math.max(120, el.splitViewer.clientHeight - 26);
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
    const book = btn.dataset.book;
    const avail = !manifest || !manifest.books || !!manifest.books[book];
    btn.classList.toggle("active", book === state.splitBook);
    btn.disabled = !avail;
  }
}

function splitGotoUnit(unitId) {
  const unit = unitInfo(unitId);
  if (!unit) return false;
  let target = unitStartInBook(unitId, state.splitBook);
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
let dirPickerParent = null;

function showInlineError(node, msg) {
  if (!node) return;
  node.textContent = msg || "";
  node.classList.toggle("hidden", !msg);
}

function showSetupError(msg) {
  showInlineError(el.setupError, msg);
}

async function fetchSetupStatus() {
  try {
    const res = await apiFetch("/api/setup/status");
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
  if (el.setupDirPicker) el.setupDirPicker.classList.add("hidden");
  if (typeof prefillRoot === "string") {
    el.setupPath.value = prefillRoot;
  } else if (!el.setupPath.value) {
    const st = await fetchSetupStatus();
    if (st && st.source_root) el.setupPath.value = st.source_root;
  }
  const st = await fetchSetupStatus();
  if (st) {
    state.setupInfo = st;
    if (st.library_epoch) libraryEpoch = st.library_epoch;
    if (el.setupTeacherLock) el.setupTeacherLock.checked = !!st.teacher_lock;
  }
  applySetupVisibility();
  el.setupModal.classList.remove("hidden");
  if (st && st.indexing) {
    el.setupScan.disabled = true;
    renderSetupProgress(st);
    startSetupPolling();
  } else if (!el.setupPath.value) {
    el.setupPath.focus();
  }
}

/* Gate 14B: the toggle applies immediately on the server. */
async function toggleTeacherLock() {
  const enabled = !!el.setupTeacherLock.checked;
  try {
    const res = await apiFetch("/api/setup/teacher_lock", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    if (!res.ok) {
      el.setupTeacherLock.checked = !enabled;
      showSetupError(`Could not change the classroom lock (HTTP ${res.status}).`);
      return;
    }
    const data = await res.json();
    if (state.setupInfo) state.setupInfo.teacher_lock = !!data.teacher_lock;
    status(enabled
      ? "LAN Classroom: answer keys and TG hidden from remote clients."
      : "LAN Classroom: answer keys visible to remote clients.");
  } catch (e) {
    el.setupTeacherLock.checked = !enabled;
    showSetupError("Could not change the classroom lock: " + e.message);
  }
}

async function runDatabaseAction(event) {
  if (el.setupDbCheck.disabled) return;
  const backup = event.currentTarget === el.setupDbBackup;
  const status = el.setupDbStatus;
  el.setupDbCheck.disabled = el.setupDbBackup.disabled = true;
  delete status.dataset.tone;
  status.textContent = backup ? "Creating backup…" : "Checking database…";
  try {
    const response = backup
      ? await apiFetch("/api/setup/backup", { method: "POST", headers: { "X-EF-Backup": "create" } })
      : await apiFetch("/api/setup/diagnostics");
    const data = await response.json();
    if (!response.ok) {
      status.dataset.tone = "error";
      status.textContent = data.detail || `Request failed (HTTP ${response.status}).`;
    } else if (backup) {
      status.textContent = `Backup saved in the server’s data folder.\nbackups/${data.filename}`;
    } else {
      const { cache, encoder } = data;
      const used = (cache.bytes / 1048576).toFixed(1);
      status.textContent = `Database check passed. JPEG encoder: ${encoder}.\n` +
        `Cache: ${cache.size} / ${cache.max} pages · ${used} / ${cache.max_bytes / 1048576} MiB`;
    }
  } catch {
    status.dataset.tone = "error";
    status.textContent = backup
      ? "Could not confirm the backup. Check the server’s backups folder before retrying."
      : "Could not check the database. Check the server connection.";
  } finally {
    el.setupDbCheck.disabled = el.setupDbBackup.disabled = false;
  }
}

function closeSetup() {
  el.setupModal.classList.add("hidden");
  if (setupPollTimer && !(state.setupInfo && state.setupInfo.indexing)) {
    clearInterval(setupPollTimer);
    setupPollTimer = null;
  }
}

function closeDirPicker() {
  if (el.setupDirPicker) el.setupDirPicker.classList.add("hidden");
}

async function loadServerDirs(path) {
  if (!el.dirList) return;
  showSetupError("");
  el.dirList.innerHTML = '<div class="dir-empty">Loading…</div>';
  try {
    const res = await apiFetch("/api/setup/list_dirs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: String(path || "") }),
    });
    if (!res.ok) {
      if (path) {
        await loadServerDirs("");
        return;
      }
      let detail = `HTTP ${res.status}`;
      try { const j = await res.json(); if (j && j.detail) detail = j.detail; } catch (e) { /* ignore */ }
      el.dirList.innerHTML = "";
      showSetupError("Could not list server folders: " + detail);
      return;
    }
    const data = await res.json();
    dirPickerParent = data.parent === undefined ? null : data.parent;
    if (el.dirUp) el.dirUp.disabled = !!(data.is_root || dirPickerParent === null);
    if (el.dirCurrent) {
      el.dirCurrent.textContent = data.path || (data.is_root ? "Roots / Drives" : "/");
      el.dirCurrent.title = data.path || "";
    }
    if (el.dirLevelsBadge) {
      el.dirLevelsBadge.classList.toggle("hidden", !data.has_levels);
    }
    el.dirList.innerHTML = "";
    const dirs = Array.isArray(data.dirs) ? data.dirs : [];
    if (!dirs.length) {
      const empty = document.createElement("div");
      empty.className = "dir-empty";
      empty.textContent = data.has_levels
        ? "English File level folders detected here — click Scan & Index Library."
        : "No subfolders found.";
      el.dirList.appendChild(empty);
      return;
    }
    for (const d of dirs) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "dir-row";
      const icon = document.createElement("span");
      icon.textContent = "📁";
      const name = document.createElement("span");
      name.className = "dir-row-name";
      name.textContent = d.name;
      btn.appendChild(icon);
      btn.appendChild(name);
      if (d.has_levels) {
        const badge = document.createElement("span");
        badge.className = "dir-badge";
        badge.textContent = "EF 01..08";
        btn.appendChild(badge);
      }
      on(btn, "click", () => {
        el.setupPath.value = d.path;
        loadServerDirs(d.path);
      });
      el.dirList.appendChild(btn);
    }
  } catch (e) {
    el.dirList.innerHTML = "";
    showSetupError("Could not list server folders: " + e.message);
  }
}

async function openDirPicker(initialPath) {
  if (!el.setupDirPicker) return;
  el.setupDirPicker.classList.remove("hidden");
  await loadServerDirs(initialPath || "");
}

async function setupBrowse() {
  showSetupError("");
  el.setupBrowse.disabled = true;
  // Gate 12: the finally block always restores the label to "Browse...".
  el.setupBrowse.textContent = "Opening…";
  try {
    const res = await apiFetch("/api/setup/browse", {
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
      await openDirPicker(el.setupPath.value.trim());
    }
  } catch (e) {
    showSetupError("Could not open the folder picker: " + e.message);
  } finally {
    // Gate 12: the button ALWAYS returns to a usable state.
    el.setupBrowse.disabled = false;
    el.setupBrowse.textContent = "Browse…";
  }
}

async function unlockAdminPin(pin) {
  try {
    const res = await apiFetch("/api/setup/admin/unlock", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pin: String(pin || "").trim() }),
    });
    if (!res.ok) {
      let detail = `Invalid Admin PIN (HTTP ${res.status})`;
      try { const j = await res.json(); if (j && j.detail) detail = j.detail; } catch (e) { /* ignore */ }
      return { ok: false, detail };
    }
    const data = await res.json();
    if (data && data.token) {
      setAdminToken(data.token);
    }
    const st = await fetchSetupStatus();
    if (st) state.setupInfo = st;
    applySetupVisibility();
    return { ok: true };
  } catch (e) {
    return { ok: false, detail: e.message };
  }
}

function openNasUnlock() {
  if (!el.nasUnlockModal) return;
  showInlineError(el.nasPinError, "");
  if (el.nasPinInput) el.nasPinInput.value = "";
  el.nasUnlockModal.classList.remove("hidden");
  try { if (el.nasPinInput) el.nasPinInput.focus(); } catch (e) { /* ignore */ }
}

function closeNasUnlock() {
  if (el.nasUnlockModal) el.nasUnlockModal.classList.add("hidden");
}

async function submitNasUnlock() {
  const pin = (el.nasPinInput ? el.nasPinInput.value : "").trim();
  if (!pin) { showInlineError(el.nasPinError, "Please enter the 6-digit Admin PIN."); return; }
  if (el.nasPinUnlock) el.nasPinUnlock.disabled = true;
  try {
    const res = await unlockAdminPin(pin);
    if (!res.ok) {
      showInlineError(el.nasPinError, res.detail || "Invalid Admin PIN");
      return;
    }
    closeNasUnlock();
    await openSetup("");
    await openDirPicker("");
  } finally {
    if (el.nasPinUnlock) el.nasPinUnlock.disabled = false;
  }
}

async function submitProfilesAdminUnlock() {
  const pin = (el.profilesAdminPin ? el.profilesAdminPin.value : "").trim();
  if (!pin) { showInlineError(el.profilesAdminErr, "Enter Admin PIN."); return; }
  if (el.profilesAdminUnlock) el.profilesAdminUnlock.disabled = true;
  try {
    const res = await unlockAdminPin(pin);
    if (!res.ok) {
      showInlineError(el.profilesAdminErr, res.detail || "Invalid Admin PIN");
      return;
    }
    if (el.profilesAdminPin) el.profilesAdminPin.value = "";
    showInlineError(el.profilesAdminErr, "");
    await loadProfiles();
    status("Admin unlocked — Library Setup and profile deletion are available.");
  } finally {
    if (el.profilesAdminUnlock) el.profilesAdminUnlock.disabled = false;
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
    const res = await apiFetch("/api/setup/index", {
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
  state.setupInfo = st;
  if (st.library_epoch) libraryEpoch = st.library_epoch;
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
  await refreshBookmarks();
  saveLocal();
}

/* -------------------------------------------------------- bookmarks (14A) */
function currentBookmark() {
  return state.bookmarks.find((b) =>
    b.level_id === state.levelId && b.book === state.book && b.page === state.page) || null;
}

function syncBookmarkButton() {
  const bm = currentBookmark();
  el.bookmarkBtn.classList.toggle("bookmarked", !!bm);
  el.bookmarkBtn.title = bm
    ? `Bookmark: ${bm.title} — click to edit (Esc closes)`
    : "Bookmark this page (★)";
}

function defaultBookmarkTitle() {
  const unitId = detectUnitForPage(state.book, state.page);
  const unit = unitId ? unitInfo(unitId) : null;
  if (unit && unit.title) return `${unit.unit_id} · ${unit.title}`;
  const lvl = el.levelSelect.selectedOptions[0];
  const lvlName = (lvl && lvl.textContent) || state.levelId || "Page";
  return `${lvlName} · ${state.book.toUpperCase()} p.${pdfToBookPage(state.page)}`;
}

function openBookmarkEditor(forBookmark) {
  const bm = forBookmark || currentBookmark();
  state.bmEditing = bm || null;
  el.bmHead.textContent = bm ? "Edit bookmark" : "Bookmark this page";
  el.bmTitle.value = bm ? bm.title : defaultBookmarkTitle();
  el.bmNote.value = bm ? bm.note : "";
  el.bmRemove.classList.toggle("hidden", !bm);
  el.bookmarkModal.classList.remove("hidden");
  try { (bm ? el.bmNote : el.bmTitle).focus(); } catch (e) { /* ignore */ }
}

function closeBookmarkModal() {
  state.bmEditing = null;
  el.bookmarkModal.classList.add("hidden");
}

async function refreshBookmarks() {
  const pid = state.profileId;
  try {
    const res = await apiFetch("/api/bookmarks");
    if (!res.ok) return;
    const data = await res.json();
    if (pid !== state.profileId) return;      // profile changed mid-flight
    state.bookmarks = Array.isArray(data.bookmarks) ? data.bookmarks : [];
  } catch (e) {
    return;
  }
  syncBookmarkButton();
  updateSavedCount();
  renderBookmarksList();
}

function updateSavedCount() {
  if (!el.savedCount) return;
  const n = Array.isArray(state.bookmarks) ? state.bookmarks.length : 0;
  el.savedCount.textContent = String(n);
  el.savedCount.classList.toggle("hidden", n === 0);
}

async function saveBookmark() {
  const title = el.bmTitle.value.trim();
  const note = el.bmNote.value;
  if (!title) { el.bmTitle.focus(); return; }
  try {
    let res;
    if (state.bmEditing) {
      res = await apiFetch(`/api/bookmarks/${state.bmEditing.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title, note }),
      });
    } else {
      res = await apiFetch("/api/bookmarks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          level_id: state.levelId, book: state.book, page: state.page,
          unit_id: detectUnitForPage(state.book, state.page),
          title, note,
        }),
      });
    }
    if (!res.ok) { status(`Could not save the bookmark (HTTP ${res.status}).`); return; }
    closeBookmarkModal();
    await refreshBookmarks();
    status("Bookmark saved.");
  } catch (e) {
    status("Could not save the bookmark: " + e.message);
  }
}

async function removeBookmark() {
  if (!state.bmEditing) return;
  try {
    const res = await apiFetch(`/api/bookmarks/${state.bmEditing.id}`, { method: "DELETE" });
    if (!res.ok) { status(`Could not remove the bookmark (HTTP ${res.status}).`); return; }
    closeBookmarkModal();
    await refreshBookmarks();
    status("Bookmark removed.");
  } catch (e) {
    status("Could not remove the bookmark: " + e.message);
  }
}

function bookmarkBadge(b) {
  const short = LEVEL_SHORT[b.level_id] || b.level_display_name || b.level_id;
  const unit = b.unit_id ? ` · ${b.unit_id}` : "";
  // Gate 14H: name the printed page (p.157) for the level that is open.  Other
  // levels' offsets are not loaded, so their badges keep the raw PDF page.
  const book = b.book || "sb";
  const printed = b.level_id === state.levelId ? pdfToBookPage(b.page, book) : b.page;
  return `${short} · ${book.toUpperCase()}${unit} · p.${printed}`;
}

function fillBookmarkLevelFilter() {
  const keep = el.bmsLevel.value || "all";
  el.bmsLevel.innerHTML = "";
  const all = document.createElement("option");
  all.value = "all";
  all.textContent = "All Levels";
  el.bmsLevel.appendChild(all);
  for (const opt of el.levelSelect.options) {
    const o = document.createElement("option");
    o.value = opt.value;
    o.textContent = opt.textContent;
    el.bmsLevel.appendChild(o);
  }
  const values = Array.from(el.bmsLevel.options).map((o) => o.value);
  el.bmsLevel.value = values.includes(keep) ? keep : "all";
}

// Gate 14G: the bookmark list is now the 4th sidebar tab ("★ Saved"), not a
// modal.  Selecting the tab refreshes the level filter and the list.
function openBookmarks() {
  fillBookmarkLevelFilter();
  renderBookmarksList();
  refreshBookmarks();
}

function renderBookmarksList() {
  const q = (el.bmsQ.value || "").trim().toLowerCase();
  const level = el.bmsLevel.value || "all";
  const items = state.bookmarks.filter((b) => {
    if (level !== "all" && b.level_id !== level) return false;
    if (!q) return true;
    const hay = [b.title, b.note, b.unit_id, b.level_id, b.level_display_name, b.book]
      .map((v) => String(v || "")).join(" ").toLowerCase();
    return hay.includes(q);
  });

  el.bmsList.innerHTML = "";
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "bms-empty";
    empty.textContent = state.bookmarks.length
      ? "No bookmarks match this filter."
      : "No bookmarks yet. Open a page and press ★ to add the first one.";
    el.bmsList.appendChild(empty);
    return;
  }

  for (const b of items) {
    const card = document.createElement("div");
    card.className = "bm-card";
    card.tabIndex = 0;
    card.dataset.bookmarkId = String(b.id);

    const head = document.createElement("div");
    head.className = "bm-card-head";
    const badge = document.createElement("span");
    badge.className = "bm-badge";
    badge.textContent = bookmarkBadge(b);
    head.appendChild(badge);

    const actions = document.createElement("span");
    actions.className = "bm-actions";
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "bm-act";
    edit.title = "Edit bookmark";
    edit.textContent = "✎";
    on(edit, "click", (e) => {
      e.stopPropagation();
      openBookmarkEditor(b);
    });
    const del = document.createElement("button");
    del.type = "button";
    del.className = "bm-act danger";
    del.title = "Delete bookmark";
    del.textContent = "🗑";
    on(del, "click", async (e) => {
      e.stopPropagation();
      if (!window.confirm(`Delete bookmark "${b.title}"?`)) return;
      try {
        const res = await apiFetch(`/api/bookmarks/${b.id}`, { method: "DELETE" });
        if (res.ok) await refreshBookmarks();
      } catch (err) { /* ignore */ }
    });
    actions.appendChild(edit);
    actions.appendChild(del);
    head.appendChild(actions);
    card.appendChild(head);

    const title = document.createElement("div");
    title.className = "bm-title";
    title.textContent = b.title;
    card.appendChild(title);

    if (b.note) {
      const note = document.createElement("div");
      note.className = "bm-note";
      note.textContent = b.note;
      card.appendChild(note);
    }

    on(card, "click", () => { jumpToBookmark(b); });
    on(card, "keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); jumpToBookmark(b); }
    });
    el.bmsList.appendChild(card);
  }
}

async function jumpToBookmark(b) {
  if (!b || !b.level_id) return;
  clearNavHistory();
  if (b.level_id !== state.levelId) {
    flushPendingSaves();
    if (b.book) state.book = b.book;
    state.levelId = b.level_id;
    el.levelSelect.value = b.level_id;
    await loadLevel(b.level_id);
  } else if (b.book && manifest && manifest.books && manifest.books[b.book]
      && b.book !== state.book) {
    setBook(b.book);
  }
  gotoPage(b.page);
  saveLocal();
  syncBookmarkButton();
}

/* --------------------------------------------------------- profiles (14A) */
function updateProfileButton() {
  el.profileName.textContent = state.profileName || "Default";
  el.profileBtn.title = `Profile: ${state.profileName || "Default"}`;
}

function openProfiles() {
  showInlineError(el.profilesAdminErr, "");
  if (el.profilesAdminPin) el.profilesAdminPin.value = "";
  applySetupVisibility();
  el.profilesModal.classList.remove("hidden");
  loadProfiles();
}

function closeProfiles() {
  el.profilesModal.classList.add("hidden");
}

let profileListRequest = 0;
async function loadProfiles() {
  const request = ++profileListRequest;
  el.profilesList.replaceChildren();
  try {
    const res = await apiFetch("/api/profiles");
    if (!res.ok) throw new Error("Profiles unavailable");
    const data = await res.json();
    if (request !== profileListRequest) return;
    state.profiles = Array.isArray(data.profiles) ? data.profiles : [];
    el.profilesLan.classList.toggle("hidden", !data.lan_mode);
    const canDelete = data.can_delete_profiles === true;
    el.profilesAdminRow.classList.toggle("hidden", !data.lan_mode || canDelete);
    renderProfilesList(canDelete);
  } catch (e) {
    if (request === profileListRequest) {
      el.profilesList.textContent = "Could not load profiles. Reopen this window to retry.";
    }
  }
}

function renderProfilesList(canDelete) {
  el.profilesList.innerHTML = "";
  for (const p of state.profiles) {
    const row = document.createElement("div");
    row.className = "profile-row" + (p.id === state.profileId ? " active" : "");
    row.dataset.profileId = p.id;

    const name = document.createElement("span");
    name.className = "profile-row-name";
    name.textContent = p.name;
    row.appendChild(name);

    const id = document.createElement("span");
    id.className = "profile-row-id";
    id.textContent = p.id;
    row.appendChild(id);

    if (p.id === state.profileId) {
      const badge = document.createElement("span");
      badge.className = "profile-badge";
      badge.textContent = "active";
      row.appendChild(badge);
    }
    if (canDelete && p.id !== "default") {
      const del = document.createElement("button");
      del.type = "button";
      del.className = "profile-del";
      del.title = `Delete profile "${p.name}"`;
      del.textContent = "✕";
      on(del, "click", (e) => {
        e.stopPropagation();
        deleteProfileFromUI(p);
      });
      row.appendChild(del);
    }

    on(row, "click", () => switchProfile(p.id, p.name));
    el.profilesList.appendChild(row);
  }
}

async function createProfileFromUI() {
  const name = el.profileNameInput.value.trim();
  if (!name) { el.profileNameInput.focus(); return; }
  try {
    const res = await apiFetch("/api/profiles", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try { const j = await res.json(); if (j && j.detail) detail = j.detail; } catch (e) { /* ignore */ }
      status("Could not create the profile: " + detail);
      return;
    }
    const created = await res.json();
    el.profileNameInput.value = "";
    await switchProfile(created.id, created.name);
  } catch (e) {
    status("Could not create the profile: " + e.message);
  }
}

async function deleteProfileFromUI(p) {
  if (!p || p.id === "default") return;
  if (!window.confirm(`Delete profile "${p.name}" and all of its progress?`)) return;
  try {
    const res = await apiFetch(`/api/profiles/${encodeURIComponent(p.id)}`, { method: "DELETE" });
    if (res.status === 403) {
      el.profilesAdminRow.classList.remove("hidden");
      await loadProfiles();
      showInlineError(el.profilesAdminErr, "Enter the Admin PIN to delete profiles.");
      return;
    }
    if (!res.ok) { status(`Could not delete the profile (HTTP ${res.status}).`); return; }
    if (p.id === state.profileId) {
      await switchProfile("default", "Default");
    } else {
      await loadProfiles();
    }
  } catch (e) {
    status("Could not delete the profile: " + e.message);
  }
}

async function switchProfile(profileId, name) {
  const target = String(profileId || "default");
  if (target === state.profileId) { closeProfiles(); return; }
  flushPendingSaves();
  clearNavHistory();
  liveLesson?.close();
  state.profileId = target;
  state.profileName = name || target;
  setApiProfile(target);
  try { localStorage.setItem(LAN_PICKED_KEY, "1"); } catch (e) { /* ignore */ }
  updateProfileButton();
  saveLocal();
  closeProfiles();
  state.bookmarks = [];
  syncBookmarkButton();
  status("");
  if (state.levelId) await loadLevel(state.levelId);
  await refreshBookmarks();
  status(`Profile: ${state.profileName}`);
}

function syncAppMeta(st) {
  if (!st) return;
  if (st.version) {
    for (const node of document.querySelectorAll(".app-ver")) {
      node.textContent = "v" + st.version;
    }
  }
  if (st.github_url) {
    const href = String(st.github_url).replace(/\/+$/, "") + "/releases";
    for (const node of document.querySelectorAll(".app-gh")) {
      node.href = href;
    }
  }
}

function syncTeacherLockVisibility(st) {
  const isLan = !!(st && st.lan_mode === true);
  const isAdmin = !!(st && (st.is_admin === true || st.is_local_client !== false));
  if (el.setupTeacherLockRow) {
    el.setupTeacherLockRow.classList.toggle("hidden", !(isLan && isAdmin));
  }
}

function applySetupVisibility() {
  const st = state.setupInfo;
  liveLesson?.configure(st);
  const isAdmin = !!(st && (st.is_admin === true || st.is_local_client !== false));
  const guiSupported = st ? (st.browse_gui_supported !== false && st.is_local_client !== false) : true;
  if (el.setupBtn) el.setupBtn.classList.toggle("hidden", !isAdmin);
  if (el.setupBrowse) el.setupBrowse.classList.toggle("hidden", !guiSupported);
  if (el.setupBrowseServer) el.setupBrowseServer.classList.toggle("hidden", guiSupported);
  // Database diagnostics/backup are for the local client only.
  if (el.setupDb) el.setupDb.classList.toggle("hidden", !(st && st.is_local_client === true));
  $("plan-btn").classList.toggle("hidden", st?.is_local_client !== true);
  syncTeacherLockVisibility(st);
  syncAppMeta(st);
}

/* Gate 14B: when the server stripped the answer keys for a remote student,
 * hide the Keys & TG tab and the TG book buttons. */
function applyTeacherLockUI() {
  const hidden = !!(manifest && manifest.keys_hidden);
  if (hidden && lessonMode === "curtains") setLessonMode(null);
  $("lesson-curtains").classList.toggle("hidden", hidden);
  const units = (manifest && manifest.units) || [];
  const hasKeys = units.some((u) => u.sb_answer_key || u.wb_answer_key);
  const remote = !!(state.setupInfo && state.setupInfo.is_local_client === false);
  // Local teachers keep the TG even for levels whose SB key is missing (06);
  // remote students lose it when the lock stripped the keys.
  const show = !hidden && (hasKeys || !remote);

  const keysTab = document.querySelector('.tabs button[data-tab="keys"]');
  if (keysTab) keysTab.classList.toggle("hidden", !show);
  if (!show && keysTab && keysTab.classList.contains("active")) {
    const audioTab = document.querySelector('.tabs button[data-tab="audio"]');
    if (audioTab) audioTab.click();
  }

  const tgBtn = el.bookToggle.querySelector('button[data-book="tg"]');
  if (tgBtn) tgBtn.classList.toggle("hidden", !show);
  const splitTg = el.splitBook.querySelector('button[data-book="tg"]');
  if (splitTg) splitTg.classList.toggle("hidden", !show);

  if (!show && state.book === "tg" && manifest && manifest.books && manifest.books.sb) {
    setBook("sb");
  }
  if (!show && state.splitActive && state.splitBook === "tg") {
    state.splitBook = "sb";
    syncSplitBookButtons();
    renderSplitPages();
  }
}

/* -------------------------------------------------------------- fullscreen */
async function toggleFullscreen() {
  const exiting = !!document.fullscreenElement;
  if (!exiting && typeof document.documentElement.requestFullscreen !== "function") {
    status("Fullscreen is not supported in this browser.");
    return;
  }
  try {
    if (exiting) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch {
    status(exiting ? "Could not leave fullscreen." : "Fullscreen was blocked. Check browser permissions.");
  }
}

function togglePresentation() {
  if (!manifest || document.querySelector(".modal:not(.hidden)")) return;
  finishAllTextEditing();
  if (presentation) {
    const previous = presentation;
    presentation = null;
    document.body.classList.remove("presenting");
    state.drawVisible = previous.drawVisible;
    setTool(previous.tool);
    if (previous.selectingText) setPdfTextSelection(true);
    if (state.splitActive && state.splitAuto && previous.unit !== el.unitSelect.value) {
      splitGotoUnit(el.unitSelect.value);
    }
  } else {
    if (isPinning()) cancelPin();
    presentation = {
      tool: state.tool, drawVisible: state.drawVisible,
      selectingText: selectingPdfText, unit: el.unitSelect.value,
    };
    if (selectingPdfText) setPdfTextSelection(false);
    document.body.classList.add("presenting");
    state.drawVisible = false;
    setTool("cursor");
  }
  el.presentToggle.setAttribute("aria-pressed", String(!!presentation));
  syncCompactBar();
  el.presentToggle.textContent = presentation ? "Exit" : "Present";
  el.presentToggle.title = presentation ? "Exit presentation (F8 or Esc)" : "Present this book (F8)";
  applyDrawVisibility();
  syncActiveAudioCards();
  if (presentation) document.activeElement?.blur();
  else el.presentToggle.focus({ preventScroll: true });
  scheduleRelayout();
}

/* -------------------------------------------------------------- draw panel */
function setDrawVisible(visible) {
  if (!visible) setLessonMode(null);
  state.drawVisible = !!visible;
  if (!visible && state.tool !== "cursor") setTool("cursor");
  applyDrawVisibility();
  saveLocal();
}

function applyDrawVisibility() {
  el.drawToolbar.classList.toggle("hidden", !state.drawVisible);
  el.drawToggle.classList.toggle("active", state.drawVisible);
  el.drawToggle.setAttribute("aria-pressed", String(state.drawVisible));
  el.drawToggle.title = state.drawVisible ? "Hide drawing tools" : "Show drawing tools";
  el.drawToggle.setAttribute("aria-label", el.drawToggle.title);
  document.body.classList.toggle("draw-hidden", !state.drawVisible);
}

/* -------------------------------------------------------------- wire events */
const compactScreen = window.matchMedia("(max-width: 1259px)");
const narrowScreen = window.matchMedia("(max-width: 960px)");
const extraPanel = $("topbar-extra");
const moreButton = $("topbar-more");
// Keep the original controls, event handlers and per-book state across layouts.
const readerControls = ["book-toggle", "page-capsule", "view-toggle", "zoom-capsule"];
const extraControls = ["book-toggle", "page-capsule", "level-select", "unit-select", "calibrate-btn", "view-toggle",
  "zoom-capsule", "mode-capsule", "live-btn", "profile-btn", "help-btn", "setup-btn", "fs-btn"]
  .map(id => {
    const node = $(id);
    const anchor = document.createComment(id);
    node.before(anchor);
    return { node, anchor };
  });

function setExtraOpen(open) {
  moreButton.setAttribute("aria-expanded", String(open));
  extraPanel.classList.toggle("hidden", !open);
  if (open) extraPanel.scrollTop = 0;
}

function syncCompactBar() {
  const compact = compactScreen.matches && !presentation;
  setExtraOpen(false);
  for (const { node, anchor } of extraControls) {
    if (!narrowScreen.matches && !presentation && readerControls.includes(node.id)) {
      if (node.parentNode !== $("reader-head")) $("reader-head").append(node);
    } else if (compact && (narrowScreen.matches
        ? !["book-toggle", "page-capsule"].includes(node.id)
        : ["live-btn", "profile-btn", "help-btn", "setup-btn", "fs-btn"].includes(node.id))) {
      extraPanel.append(node);
    } else if (node.parentNode !== anchor.parentNode) anchor.after(node);
  }
  const study = [$("level-search-btn"), $("vocabulary-btn"), $("plan-btn")];
  // The profile can be in More on phones. Its anchor remains in the header.
  const target = narrowScreen.matches || presentation
    ? extraControls.find(({ node }) => node === $("profile-btn")).anchor : $("mode-capsule");
  target.before(...study);
  // Keep the toggle above the rail, even when the rail itself is hidden.
  if (!narrowScreen.matches && !presentation) $("topbar").prepend(el.drawToggle);
  else el.splitToggle.before(el.drawToggle);
  $("topbar").scrollLeft = 0;
}

function wireEvents() {
  syncCompactBar();
  compactScreen.addEventListener("change", syncCompactBar);
  narrowScreen.addEventListener("change", syncCompactBar);
  on(moreButton, "click", () => setExtraOpen(extraPanel.classList.contains("hidden")));
  function dismissExtra(e) {
    if (!extraPanel.classList.contains("hidden") && !extraPanel.contains(e.target) &&
        !moreButton.contains(e.target)) setExtraOpen(false);
  }
  on(document, "pointerdown", dismissExtra, true);
  on(document, "focusin", dismissExtra);
  on(extraPanel, "click", e => {
    const button = e.target.closest("button");
    if (button && !button.closest("#zoom-capsule, #view-toggle")) setExtraOpen(false);
  });
  on(extraPanel, "change", e => {
    if (e.target.tagName === "SELECT") setExtraOpen(false);
  });
  setupMedia();
  liveLesson = createLiveLesson($("live-btn"), $("live-modal"), () =>
    manifest && manifest.level_id === state.levelId
      ? { level_id: state.levelId, book: state.book, page: state.page, epoch: libraryEpoch }
      : null, status);
  vocabulary = createVocabulary($("vocabulary-modal"), status);
  on($("vocabulary-btn"), "click", () => vocabulary.open(window.getSelection()?.toString()));
  const studyActions = {
    status,
    printedPage: pdfToBookPage,
    onPage: openStudyPage,
    onMedia(kind, id) {
      if (kind === "audio" && audioById.has(id)) playAudio(audioById.get(id));
      if (kind === "video" && videoById.has(id)) openVideo(videoById.get(id), true);
    },
  };
  levelSearch = createLevelSearch($("level-search"), studyActions);
  lessonPlan = createLessonPlan($("plan-modal"), studyActions);
  on($("plan-btn"), "click", () => lessonPlan.open(manifest, state.book, state.page));
  on($("level-search-btn"), "click", () => {
    if (manifest) levelSearch.open(manifest, libraryEpoch);
    else status("Open a level to search.");
  });
  on($("vm-practice-btn"), "click", () => setVideoPractice(!videoPractice));
  lessonPointer = createLessonPointer(el.viewer);
  for (const mode of lessonModes) {
    on($("lesson-" + mode), "click", () => {
      const next = lessonMode === mode ? null : mode;
      if (isPinning()) cancelPin();
      if (selectingPdfText) setPdfTextSelection(false);
      finishAllTextEditing();
      setTool("cursor");
      setLessonMode(next);
    });
  }
  on($("curtain-show"), "click", () => curtainLayers.forEach(layer => layer.revealAll(true)));
  on($("curtain-hide"), "click", () => curtainLayers.forEach(layer => layer.revealAll(false)));
  on($("lesson-timer-toggle"), "click", toggleLessonTimer);

  on(el.levelSelect, "change", async () => {
    el.levelSelect.blur();
    clearNavHistory();
    await savePageNow();
    state.page = 1;
    state.levelId = el.levelSelect.value;
    await loadLevel(state.levelId);
    saveLocal();
  });

  on(el.bookToggle, "click", (e) => {
    const btn = e.target.closest("button[data-book]");
    if (btn && !btn.disabled) setBook(btn.dataset.book);
  });

  on(el.unitSelect, "change", () => {
    el.unitSelect.blur();
    clearNavHistory();
    gotoUnitPage(activeUnit());
    renderSidebar();
  });
  on(el.calibrateBtn, "click", calibrate);

  on(el.prevPage, "click", () => gotoPage(state.page - state.view));
  on(el.nextPage, "click", () => gotoPage(state.page + state.view));
  on(el.pageInput, "change", () => gotoPageTyped(el.pageInput.value));
  on(el.pageInput, "keydown", (e) => {
    if (e.key === "Enter") gotoPageTyped(el.pageInput.value);
  });

  on(el.viewToggle, "click", (e) => {
    const btn = e.target.closest("button[data-view]");
    if (btn) setView(Number(btn.dataset.view));
  });

  on(el.zoomIn, "click", () => nudgeZoom(ZOOM_STEP_BUTTON));
  on(el.zoomOut, "click", () => nudgeZoom(-ZOOM_STEP_BUTTON));
  on(el.zoomFit, "click", () => setZoomMode("fit"));
  on(el.zoomWidth, "click", () => setZoomMode("width"));

  // Older engines do not support contenteditable="plaintext-only"; fall back to
  // the generic editable mode (paste is sanitised below either way).
  if (!el.zoomValue.isContentEditable) el.zoomValue.setAttribute("contenteditable", "true");
  on(el.zoomValue, "focus", () => {
    zoomEntryActive = true;
    zoomEntryOriginal = el.zoomValue.textContent;
    window.getSelection()?.selectAllChildren(el.zoomValue);
  });
  on(el.zoomValue, "click", () => {
    // Chrome moves the caret during the click after the focus handler ran; a
    // collapsed caret on this tiny field means "replace the whole draft".
    if (!zoomEntryActive) return;
    const sel = window.getSelection();
    if (sel?.isCollapsed) sel.selectAllChildren(el.zoomValue);
  });
  on(el.zoomValue, "blur", () => finishZoomEntry(true));
  on(el.zoomValue, "keydown", (e) => {
    e.stopPropagation();
    if (e.isComposing || !["Enter", "Escape"].includes(e.key)) return;
    e.preventDefault();
    finishZoomEntry(e.key === "Enter");
    el.zoomValue.blur();
  });
  on(el.zoomValue, "paste", (e) => {
    e.preventDefault();
    el.zoomValue.textContent = e.clipboardData.getData("text/plain").trim();
  });

  on(el.viewer, "pointerdown", () => {
    const active = document.activeElement;
    if (active && active !== document.body && !active.closest("textarea, input")) {
      if (typeof active.blur === "function") active.blur();
    }
  });
  on(el.viewer, "wheel", (e) => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    nudgeZoom(e.deltaY < 0 ? ZOOM_STEP_WHEEL : -ZOOM_STEP_WHEEL);
  }, { passive: false });

  on(el.drawToggle, "click", () => setDrawVisible(!state.drawVisible));
  on(el.presentToggle, "click", togglePresentation);
  on(el.presentAudio, "click", toggleActiveAudio);

  on(el.splitToggle, "click", toggleSplit);
  on(el.fsBtn, "click", toggleFullscreen);
  on(document, "fullscreenchange", () => {
    if (el.fsBtn) el.fsBtn.classList.toggle("active", !!document.fullscreenElement);
  });

  on(el.splitBook, "click", (e) => {
    const btn = e.target.closest("button[data-book]");
    if (!btn || btn.disabled) return;
    state.splitBook = btn.dataset.book;
    syncSplitBookButtons();
    // Gate 7: with Auto on, follow the main unit into the newly chosen book.
    if (state.splitAuto && splitGotoUnit(activeUnit())) return;
    renderSplitPages();
  });
  on(el.splitPrev, "click", () => { state.splitPage -= 1; renderSplitPages(); });
  on(el.splitNext, "click", () => { state.splitPage += 1; renderSplitPages(); });
  on(el.splitPage, "change", () => {
    // Gate 14H: typed numbers are printed page numbers -> convert to PDF.
    state.splitPage = clamp(bookToPdfPage(Number(el.splitPage.value) || 1, state.splitBook),
                            1, splitPageCount());
    renderSplitPages();
  });
  on(el.splitPage, "keydown", (e) => {
    if (e.key === "Enter") {
      state.splitPage = clamp(bookToPdfPage(Number(el.splitPage.value) || 1, state.splitBook),
                              1, splitPageCount());
      renderSplitPages();
    }
  });
  on(el.splitSync, "click", splitSyncUnit);
  on(el.splitAuto, "click", () => {
    state.splitAuto = !state.splitAuto;
    syncSplitAutoButton();
    if (state.splitAuto) splitGotoUnit(activeUnit());
  });

  on(el.splitZoomIn, "click", () => nudgeSplitZoom(ZOOM_STEP_BUTTON));
  on(el.splitZoomOut, "click", () => nudgeSplitZoom(-ZOOM_STEP_BUTTON));
  on(el.splitZoomFit, "click", () => setSplitZoomMode("fit"));
  on(el.splitViewer, "wheel", (e) => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    nudgeSplitZoom(e.deltaY < 0 ? ZOOM_STEP_WHEEL : -ZOOM_STEP_WHEEL);
  }, { passive: false });

  wireSplitter();
  wireSidebarResize();

  on(el.setupBtn, "click", () => openSetup());
  on(el.helpBtn, "click", () => { if (el.helpModal) el.helpModal.classList.remove("hidden"); });
  on(el.helpClose, "click", () => { if (el.helpModal) el.helpModal.classList.add("hidden"); });
  on(el.helpModal, "click", (e) => { if (e.target === el.helpModal) el.helpModal.classList.add("hidden"); });
  on(el.setupClose, "click", closeSetup);
  on(el.setupCancel, "click", closeSetup);
  on(el.setupBrowse, "click", setupBrowse);
  on(el.setupBrowseServer, "click", () => {
    if (el.setupDirPicker && !el.setupDirPicker.classList.contains("hidden")) {
      closeDirPicker();
    } else {
      openDirPicker(el.setupPath.value.trim());
    }
  });
  on(el.dirUp, "click", () => {
    if (dirPickerParent === null) return;
    if (dirPickerParent) el.setupPath.value = dirPickerParent;
    loadServerDirs(dirPickerParent);
  });
  on(el.dirClose, "click", closeDirPicker);
  on(el.setupScan, "click", setupScan);
  on(el.setupDbCheck, "click", runDatabaseAction);
  on(el.setupDbBackup, "click", runDatabaseAction);
  on(el.setupTeacherLock, "change", toggleTeacherLock);
  on(el.setupPath, "keydown", (e) => { if (e.key === "Enter") setupScan(); });
  on(el.setupModal, "click", (e) => { if (e.target === el.setupModal) closeSetup(); });

  // Gate 14A: bookmarks + profiles
  on(el.bookmarkBtn, "click", () => openBookmarkEditor());
  on(el.profileBtn, "click", openProfiles);

  on(el.bmSave, "click", saveBookmark);
  on(el.bmRemove, "click", removeBookmark);
  on(el.bmCancel, "click", closeBookmarkModal);
  on(el.bmClose, "click", closeBookmarkModal);
  on(el.bookmarkModal, "click", (e) => {
    if (e.target === el.bookmarkModal) closeBookmarkModal();
  });
  on(el.bmTitle, "keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); saveBookmark(); }
  });
  on(el.bmNote, "keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); saveBookmark(); }
  });

  on(el.bmsQ, "input", renderBookmarksList);
  on(el.bmsLevel, "change", renderBookmarksList);

  on(el.profilesClose, "click", closeProfiles);
  on(el.profilesModal, "click", (e) => {
    if (e.target === el.profilesModal) closeProfiles();
  });
  on(el.profileCreateBtn, "click", createProfileFromUI);
  on(el.profileNameInput, "keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); createProfileFromUI(); }
  });
  on(el.profilesAdminUnlock, "click", submitProfilesAdminUnlock);
  on(el.profilesAdminPin, "keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); submitProfilesAdminUnlock(); }
  });

  on(el.nasClose, "click", closeNasUnlock);
  on(el.nasUnlockModal, "click", (e) => {
    if (e.target === el.nasUnlockModal) closeNasUnlock();
  });
  on(el.nasPinUnlock, "click", submitNasUnlock);
  on(el.nasPinInput, "keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); submitNasUnlock(); }
  });

  on(el.sidebarToggleBtn, "click", () => setSidebarCollapsed(!state.sidebarCollapsed));
  on(el.sidebarBackdrop, "click", () => setSidebarCollapsed(true));
  on($("pdf-text-toggle"), "click", () => setPdfTextSelection(!selectingPdfText));

  on(el.toolModes, "click", (e) => {
    const btn = e.target.closest("button[data-tool]");
    if (btn) setTool(btn.dataset.tool);
  });
  on(el.toolColors, "click", (e) => {
    const btn = e.target.closest("button[data-color]");
    if (!btn) return;
    state.color = btn.dataset.color;
    for (const a of annos) a.setColor(state.color);
    // Gate 14-UX: picking a colour while Cursor or Eraser is active means the
    // reader wants to draw right away — switch to the Pen.
    if (state.tool === "cursor" || state.tool === "eraser") setTool("pen");
    syncToolButtons();
    saveLocal();
  });
  on(el.toolSizes, "click", (e) => {
    const btn = e.target.closest("button[data-size]");
    if (!btn) return;
    state.size = btn.dataset.size;
    for (const a of annos) a.setSize(state.size);
    syncToolButtons();
    saveLocal();
  });

  on(el.undoBtn, "click", undoLast);
  on(el.backBtn, "click", goBack);
  on($("restore-pins"), "click", async (event) => {
    const anno = annos[0];
    if (!anno) return;
    const page = pdfToBookPage(anno.page, anno.book);
    if (!window.confirm(`Restore built-in markers and their positions on page ${page}?`)) return;
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const response = await anno.request(
        `/api/pins/restore/${encodeURIComponent(anno.levelId)}/${anno.book}/${anno.page}`,
        { method: "POST" },
      );
      const data = await response.json();
      if (annos.includes(anno)) {
        anno.setPins(data.pins);
        status(`Built-in markers restored on page ${page}.`);
      }
    } catch {
      if (annos.includes(anno)) status("Could not restore the page markers. Try again.");
    } finally {
      button.disabled = false;
    }
  });
  on(el.clearBtn, "click", async () => {
    const drawings = annos.slice();
    const notes = textLayers.slice();
    if (![...drawings, ...notes].every(layer => layer.loaded)) {
      status("Wait for the annotations to load before clearing the page.");
      return;
    }
    const scope = drawings.length > 1 ? "both visible pages" : "this page";
    if (!window.confirm("Clear all drawings and text on " + scope + "?")) return;
    await Promise.all([
      ...drawings.filter(layer => layer.clear()).map(layer => layer.save()),
      ...notes.map(layer => layer.clearAll()),
    ]);
  });

  document.querySelectorAll(".tabs button").forEach((btn) => {
    on(btn, "click", () => {
      document.querySelectorAll(".tabs button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      for (const p of document.querySelectorAll(".tab-panel")) p.classList.remove("active");
      const panel = document.getElementById("tab-" + btn.dataset.tab);
      if (panel) panel.classList.add("active");
      if (btn.dataset.tab === "saved") openBookmarks();
    });
  });

  document.querySelectorAll("#audio-bar .ab-controls button[data-rate]").forEach((btn) => {
    on(btn, "click", () => {
      state.audioRate = Number(btn.dataset.rate) || 1.0;
      el.abAudio.playbackRate = state.audioRate;
      document.querySelectorAll("#audio-bar .ab-controls button[data-rate]").forEach((b) => b.classList.toggle("active", b === btn));
    });
  });
  on($("ab-loop"), "click", cycleAudioABLoop);
  on($("ab-repeat"), "click", () => setRepeatTrack(!el.abAudio.loop));
  on(el.abAudio, "timeupdate", () => {
    if (abLoopA != null && abLoopB != null && el.abAudio.currentTime >= abLoopB) {
      el.abAudio.currentTime = abLoopA;
    }
  });
  on(el.abAudio, "error", () => {
    if (hasTrack && el.abAudio.hasAttribute("src")) {
      status("Could not play this recording. Check that the audio file exists, then scan the library again.");
    }
  });
  on(el.abBack, "click", () => { el.abAudio.currentTime = Math.max(0, el.abAudio.currentTime - 5); });
  on(el.abFwd, "click", () => { el.abAudio.currentTime = el.abAudio.currentTime + 5; });
  on(el.abMiniPlay, "click", toggleActiveAudio);
  on(el.audioMinimize, "click", () => setAudioMinimized(!audioMinimized));
  on(el.audioClose, "click", () => {
    if (el.abAudio) el.abAudio.pause();
    hasTrack = false;
    activeAudioId = null;
    clearAudioABLoop();
    syncActiveAudioCards();
    setAudioBar(false);
  });
  on(el.abAudio, "play", syncActiveAudioCards);
  on(el.abAudio, "pause", syncActiveAudioCards);
  on(el.abAudio, "ended", () => {
    if (abLoopA != null && abLoopB != null && el.abAudio) {
      el.abAudio.currentTime = abLoopA;
      el.abAudio.play().catch(() => {});
    }
    syncActiveAudioCards();
  });

  on(el.vmClose, "click", closeVideo);
  on(el.vmSubs, "click", toggleVideoSubtitles);
  on(el.vmVideo.textTracks, "change", updateSubtitlesButton);
  if (el.vmTranscriptBtn) on(el.vmTranscriptBtn, "click", toggleVideoTranscript);
  on(el.videoModal, "click", (e) => { if (e.target === el.videoModal) closeVideo(); });
  document.querySelectorAll("#video-modal .modal-controls button[data-rate]").forEach((btn) => {
    on(btn, "click", () => {
      state.videoRate = Number(btn.dataset.rate) || 1.0;
      el.vmVideo.playbackRate = state.videoRate;
      document.querySelectorAll("#video-modal .modal-controls button[data-rate]").forEach((b) => b.classList.toggle("active", b === btn));
    });
  });

  on(document, "keydown", onKeyDown);
  on(window, "pagehide", flushPendingSaves);
  on(window, "resize", scheduleRelayout);

  if (el.draftCompareGroup) {
    el.draftCompareGroup.querySelectorAll("button[data-preview]").forEach((btn) => {
      on(btn, "click", () => {
        const prompt = activeBannerPrompt();
        if (!prompt) return;
        prompt.anno.previewDraftCompare(btn.dataset.preview);
        renderDraftBanner();
      });
    });
  }
  on(el.draftOpenBtn, "click", async () => {
    if (!offPageDraft) return;
    const target = offPageDraft;
    if (target.levelId && target.levelId !== state.levelId) {
      el.levelSelect.value = target.levelId;
      await loadLevel(target.levelId);
    }
    const bookChanged = target.book && target.book !== state.book && manifest && manifest.books && manifest.books[target.book];
    if (bookChanged) {
      state.book = target.book;
      syncBookButtons();
      updateCalibrateBtn();
    }
    gotoPage(target.page, true);
    if (bookChanged) renderSidebar();
  });
  on(el.draftRestoreBtn, "click", async () => {
    const prompt = activeBannerPrompt();
    if (prompt) await prompt.anno.resolveDraft("draft");
  });
  on(el.draftMergeBtn, "click", async () => {
    const prompt = activeBannerPrompt();
    if (prompt) await prompt.anno.resolveDraft("merge");
  });
  on(el.draftKeepServerBtn, "click", async () => {
    const prompt = activeBannerPrompt();
    if (prompt) {
      await prompt.anno.resolveDraft("server");
      return;
    }
    if (offPageDraft) {
      removeLocalDraft(offPageDraft.libraryKey, offPageDraft.profile, offPageDraft.levelId, offPageDraft.book, offPageDraft.page);
      offPageDraft = null;
      renderDraftBanner();
    }
  });
  // Gate 7: both viewers share one rAF-coalesced callback so resizing an
  // observed element can never re-enter the observer in the same frame.
  if (el.viewer) new ResizeObserver(scheduleRelayout).observe(el.viewer);
  if (el.splitViewer) new ResizeObserver(scheduleRelayout).observe(el.splitViewer);
}

function wireSplitter() {
  let drag = null;
  on(el.splitHandle, "pointerdown", (e) => {
    if (!state.splitActive) return;
    if (e.button != null && e.button !== 0) return;
    e.preventDefault();
    const vr = el.viewer.getBoundingClientRect();
    const sr = el.splitPane.getBoundingClientRect();
    const vertical = getComputedStyle($("workspace-panes")).flexDirection === "column";
    drag = {
      id: e.pointerId,
      vertical,
      start: vertical ? e.clientY : e.clientX,
      mainSize: vertical ? vr.height : vr.width,
      splitSize: vertical ? sr.height : sr.width,
    };
    el.splitHandle.classList.add("dragging");
    document.body.classList.add(vertical ? "row-resizing" : "col-resizing");
    if (el.splitHandle.setPointerCapture) {
      try { el.splitHandle.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    }
  });
  on(el.splitHandle, "pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const total = Math.max(1, drag.mainSize + drag.splitSize);
    const position = drag.vertical ? e.clientY : e.clientX;
    const minSize = Math.min(drag.vertical ? 100 : 250, total / 2);
    const mainSize = clamp(drag.mainSize + position - drag.start, minSize, total - minSize);
    state.splitRatio = clamp((mainSize / total) * 100, 20, 80);
    $("main-pane").style.flexGrow = String(state.splitRatio);
    el.splitPane.style.flexGrow = String(100 - state.splitRatio);
    scheduleRelayout();
  });
  const end = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    document.body.classList.remove(drag.vertical ? "row-resizing" : "col-resizing");
    drag = null;
    el.splitHandle.classList.remove("dragging");
    saveLocal();
    scheduleRelayout();
  };
  on(el.splitHandle, "pointerup", end);
  on(el.splitHandle, "pointercancel", end);
  on(el.splitHandle, "lostpointercapture", end);
}

function wireSidebarResize() {
  let drag = null;
  on(el.sidebarHandle, "pointerdown", (e) => {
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
  on(el.sidebarHandle, "pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x;
    state.sidebarW = clamp(Math.round(drag.w - dx), 280, 680);
    document.documentElement.style.setProperty("--sidebar-w", state.sidebarW + "px");
    scheduleRelayout();
  });
  const end = () => {
    if (!drag) return;
    drag = null;
    el.sidebar.classList.remove("resizing");
    el.sidebarHandle.classList.remove("dragging");
    document.body.classList.remove("col-resizing");
    saveLocal();
    scheduleRelayout();
  };
  on(el.sidebarHandle, "pointerup", end);
  on(el.sidebarHandle, "pointercancel", end);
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

function flushPendingSaves() {
  if (pendingPageSave || savePageTimer) savePageNow(true);
  for (const a of annos) a.flushSave();
  finishAllTextEditing();
}

function onKeyDown(e) {
  if (e.key === "Escape" && !extraPanel.classList.contains("hidden") &&
      !document.querySelector(".modal:not(.hidden)")) {
    setExtraOpen(false);
    moreButton.focus();
    return;
  }
  // Escape has a strict priority order (see Gate 4B addendum).
  if (e.key === "Escape" || e.code === "Escape") {
    if (!$("level-search").classList.contains("hidden")) { levelSearch.close(); return; }
    if (!$("vocabulary-modal").classList.contains("hidden")) { vocabulary.close(); return; }
    if (!$("plan-modal").classList.contains("hidden")) { lessonPlan.close(); return; }
    if (!$("live-modal").classList.contains("hidden")) { liveLesson.close(); return; }
    if (el.helpModal && !el.helpModal.classList.contains("hidden")) { el.helpModal.classList.add("hidden"); return; }
    if (el.nasUnlockModal && !el.nasUnlockModal.classList.contains("hidden")) { closeNasUnlock(); return; }
    if (!el.setupModal.classList.contains("hidden")) { closeSetup(); return; }
    if (!el.videoModal.classList.contains("hidden")) { closeVideo(); return; }
    if (!el.bookmarkModal.classList.contains("hidden")) { closeBookmarkModal(); return; }
    if (!el.profilesModal.classList.contains("hidden")) { closeProfiles(); return; }
    if (isPinning()) { cancelPin(); setTool("cursor"); return; }
    if (selectingPdfText) { setPdfTextSelection(false); return; }
    if (finishAllTextEditing()) return;
    if (editableTarget(e.target) && typeof e.target.blur === "function") {
      e.target.blur();
    }
    if (lessonMode) { setLessonMode(null); return; }
    if (presentation) { togglePresentation(); return; }
    if (state.tool !== "cursor") { setTool("cursor"); return; }
    return;
  }

  if (document.querySelector(".modal:not(.hidden)")) return;
  if (e.code === "F8" && !e.ctrlKey && !e.altKey && !e.metaKey) {
    if (editableTarget(e.target) && e.target !== el.pageInput) return;
    e.preventDefault();
    if (!e.repeat) togglePresentation();
    return;
  }
  if (editableTarget(e.target)) return;   // bug 4: never steal keys while typing
  // Let the browser handle playback and seeking inside native audio controls.
  if (e.target === el.abAudio && ["ArrowLeft", "ArrowRight", "Space"].includes(e.code)) return;

  if (e.key === "/" && !e.ctrlKey && !e.altKey && !e.metaKey && manifest) {
    e.preventDefault();
    levelSearch.open(manifest, libraryEpoch);
    return;
  }

  if (e.key === "?" && !e.ctrlKey && !e.altKey && !e.metaKey) {
    e.preventDefault();
    if (el.helpModal) el.helpModal.classList.toggle("hidden");
    return;
  }

  if (e.code === "Space" && !e.ctrlKey && !e.altKey && !e.metaKey && hasTrack &&
      el.videoModal.classList.contains("hidden") && el.setupModal.classList.contains("hidden") &&
      el.bookmarkModal.classList.contains("hidden") && el.profilesModal.classList.contains("hidden") &&
      (!el.nasUnlockModal || el.nasUnlockModal.classList.contains("hidden")) &&
      (!el.helpModal || el.helpModal.classList.contains("hidden"))) {
    const focused = document.activeElement;
    if (focused?.tagName === "BUTTON" &&
        !(focused.matches(".pin-audio") && focused.dataset.mediaId === activeAudioId)) return;
    e.preventDefault();
    if (!e.repeat) toggleActiveAudio();
    return;
  }

  // bug 4: compare on e.code so RU/any layout still works
  if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.code === "KeyZ") {
    e.preventDefault(); undoLast(); return;
  }
  if (e.ctrlKey || e.altKey || e.metaKey) return;

  if (hasTrack && e.code === "KeyR" && !e.shiftKey) {
    e.preventDefault();
    if (!e.repeat) {
      setRepeatTrack(!el.abAudio.loop);
      const feedback = $("repeat-feedback");
      feedback.textContent = el.abAudio.loop ? "Repeat recording on" : "Repeat recording off";
      repeatFeedbackTimer = setTimeout(() => { feedback.textContent = ""; }, 1300);
    }
    return;
  }

  const map = { KeyV: "cursor", KeyP: "pen", KeyH: "highlighter", KeyE: "eraser", KeyT: "text" };
  if (e.code in map) { e.preventDefault(); setTool(map[e.code]); return; }

  if (e.code === "ArrowRight" || (presentation && e.code === "PageDown")) {
    e.preventDefault();
    gotoPage(state.page + state.view);
  } else if (e.code === "ArrowLeft" || (presentation && e.code === "PageUp")) {
    e.preventDefault();
    gotoPage(state.page - state.view);
  }
}

async function reconcileActiveProfile() {
  try {
    const res = await apiFetch("/api/profiles");
    if (!res.ok) return;
    const data = await res.json();
    const list = Array.isArray(data.profiles) ? data.profiles : [];
    state.profiles = list;
    const activeId = data.active_profile || "default";
    const match = list.find((p) => p.id === activeId) || list.find((p) => p.id === "default");
    if (match) {
      state.profileId = match.id;
      state.profileName = match.name;
      setApiProfile(match.id);
      updateProfileButton();
      saveLocal();
    }
  } catch (e) { /* ignore */ }
}

/* ------------------------------------------------------------------- start */
async function init() {
  const hadStoredState = !!localStorage.getItem(LS_KEY);
  loadLocal();
  if (!hadStoredState && window.innerWidth <= 960) {
    state.sidebarCollapsed = true;
  }
  updateProfileButton();
  updateBackButton();
  wireEvents();
  applySidebarVisibility();
  el.splitToggle.classList.toggle("active", state.splitActive);
  el.splitHandle.classList.toggle("hidden", !state.splitActive);
  el.viewer.classList.toggle("text-mode", state.tool === "text");
  syncToolButtons();
  syncViewButtons();
  syncZoomButtons();
  syncToolCursor();
  applySidebarWidth();
  applySplitRatio();
  syncSplitZoomButtons();
  applyDrawVisibility();
  setAudioBar(false);
  syncSplitBookButtons();
  syncSplitAutoButton();

  await reconcileActiveProfile();

  // Gate 6/16: first-run / empty library -> open Library Setup (or NAS Admin PIN prompt).
  const setup = await fetchSetupStatus();
  if (getAdminToken() && setup && !setup.is_admin) {
    setAdminToken("");
  }
  state.setupInfo = setup;
  if (setup && setup.library_epoch) libraryEpoch = setup.library_epoch;
  applySetupVisibility();
  if (setup && (!setup.source_valid || setup.manifest_count === 0 || setup.indexing)) {
    if (setup.is_admin) {
      await openSetup(setup.source_root || "");
      if (setup.is_local_client === false && !setup.source_valid && !setup.indexing) {
        await openDirPicker("");
      }
    } else {
      status("The library is not configured on the host computer yet.");
      if (setup.lan_mode && !setup.source_valid && setup.manifest_count === 0 && !setup.indexing) {
        openNasUnlock();
      }
    }
  }

  const levels = await loadLevels();
  if (!levels) {
    await refreshBookmarks();
    return;
  }
  await loadLevel(state.levelId);
  await refreshBookmarks();
  saveLocal();

  // Gate 14A: in LAN mode every classroom computer must pick its own profile
  // the first time it connects, so students never share one progress file.
  let lanPicked = false;
  try { lanPicked = !!localStorage.getItem(LAN_PICKED_KEY); } catch (e) { /* ignore */ }
  if (setup && setup.lan_mode && !lanPicked && setup.source_valid) {
    await openProfiles();
  }
}

init().catch((err) => { status("Startup error: " + err.message); });
