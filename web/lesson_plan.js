"use strict";

import { getApiProfile, pageRequests } from "./api.js";

const MAX_ITEMS = 60;
const MAX_TEXT = 500;
const BADGE_LABEL = { page: "Page", audio: "Audio", video: "Video", question: "Question" };

function el(tag, className, text, attrs) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  if (attrs) for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

function mkBtn(className, text, title, onClick) {
  const b = el("button", className, text, title ? { title, "aria-label": title } : null);
  b.type = "button";
  if (onClick) b.addEventListener("click", onClick);
  return b;
}

function normalizeItem(raw) {
  if (!raw || typeof raw !== "object") return null;
  if (raw.kind === "page") {
    const page = Number(raw.page);
    return Number.isFinite(page) && page >= 1
      ? { kind: "page", book: String(raw.book || "sb").toLowerCase(), page: Math.trunc(page) }
      : null;
  }
  if (raw.kind === "audio" || raw.kind === "video") {
    const id = String(raw.id || "").trim();
    return id ? { kind: raw.kind, id } : null;
  }
  if (raw.kind === "question") {
    const question = String(raw.question || "").slice(0, MAX_TEXT);
    const answer = String(raw.answer || "").slice(0, MAX_TEXT);
    return question.trim() ? { kind: "question", question, answer } : null;
  }
  return null;
}

function formatMediaEntry(kind, entry, fallbackId) {
  if (!entry) return fallbackId;
  const label = String(entry.label || entry.id || fallbackId);
  if (kind === "audio") {
    const unit = entry.unit_id || (entry.file_num != null ? "File " + entry.file_num : "");
    return [entry.book ? String(entry.book).toUpperCase() : "", unit, label].filter(Boolean).join(" \u00b7 ");
  }
  return entry.unit_id && !label.startsWith(entry.unit_id + " \u00b7 ")
    ? entry.unit_id + " \u00b7 " + label
    : label;
}

export function createLessonPlan(root, options) {
  if (!root || typeof root.appendChild !== "function") return { open() {}, close() {} };
  const opts = options || {};
  const onPage = typeof opts.onPage === "function" ? opts.onPage : () => {};
  const onMedia = typeof opts.onMedia === "function" ? opts.onMedia : () => {};
  const printedPage = typeof opts.printedPage === "function" ? opts.printedPage : (p) => p;
  const notifyStatus = typeof opts.status === "function" ? opts.status : () => {};

  root.classList.add("lp-modal");
  root.replaceChildren();

  const box = el("div", "lp-box", null, { role: "dialog", "aria-modal": "true", "aria-labelledby": "lp-title" });
  const head = el("div", "lp-head");
  const headTitle = el("div", "lp-head-title");
  const levelEl = el("span", "lp-level");
  headTitle.append(el("span", "lp-title", "Lesson Plan", { id: "lp-title" }), levelEl);
  const countEl = el("span", "lp-count", "0 / " + MAX_ITEMS);
  const closeBtn = mkBtn("lp-close", "\u2715", "Close (Esc)", close);
  head.append(headTitle, countEl, closeBtn);

  const banner = el("div", "lp-banner hidden", null, { role: "alert" });
  const controls = el("div", "lp-controls hidden");
  const actionRow = el("div", "lp-row");
  const addPageBtn = mkBtn("lp-btn primary", "+ Add current page", null, () => {
    addItem({ kind: "page", book: currentBook, page: currentPage });
  });
  const toggleQBtn = mkBtn("lp-btn", "+ Question", null, () => {
    const openForm = qForm.classList.toggle("hidden") === false;
    toggleQBtn.textContent = openForm ? "Hide draft" : qInput.value || aInput.value ? "Resume question" : "+ Question";
    toggleQBtn.setAttribute("aria-expanded", String(openForm));
    if (openForm) qInput.focus();
  });
  toggleQBtn.setAttribute("aria-expanded", "false");
  actionRow.append(addPageBtn, toggleQBtn);

  const mediaRow = el("div", "lp-row");
  const mediaKind = el("select", "lp-select lp-media-kind", null, { "aria-label": "Media type" });
  mediaKind.append(new Option("Audio", "audio"), new Option("Video", "video"));
  const mediaPick = el("select", "lp-select lp-media-pick", null, { "aria-label": "Select audio or video" });
  const addMediaBtn = mkBtn("lp-btn", "+ Add media", null, () => {
    if (mediaPick.value) addItem({ kind: mediaKind.value === "video" ? "video" : "audio", id: mediaPick.value });
  });
  mediaRow.append(mediaKind, mediaPick, addMediaBtn);

  const qForm = el("form", "lp-qform hidden");
  const qInput = el("textarea", "lp-textarea", null, { "aria-label": "Teacher question", maxlength: String(MAX_TEXT), placeholder: "Teacher question (max 500 chars)\u2026" });
  const aInput = el("textarea", "lp-textarea", null, { "aria-label": "Teacher answer", maxlength: String(MAX_TEXT), placeholder: "Answer for Reveal answer (optional, max 500 chars)\u2026" });
  const qFoot = el("div", "lp-qform-foot");
  const qHint = el("span", "lp-hint", "Max 500 chars each");
  const addQBtn = el("button", "lp-btn primary", "Add question");
  addQBtn.type = "submit";
  qFoot.append(qHint, addQBtn);
  qForm.append(qInput, aInput, qFoot);
  controls.append(actionRow, mediaRow, qForm);

  const listEl = el("div", "lp-list", null, { role: "list" });
  box.append(head, banner, controls, listEl);
  root.appendChild(box);

  const drafts = new Map();
  let draftKey;
  let sessionSeq = 0;
  let req = null;
  let manifest = null;
  let currentBook = "sb";
  let currentPage = 1;
  let items = [];
  let revision = 0;
  let editable = false;
  let busy = false;
  let audioMap = new Map();
  let videoMap = new Map();

  function setBanner(msg, tone) {
    banner.textContent = msg || "";
    banner.className = "lp-banner" + (msg ? (tone === "warn" ? " lp-banner-warn" : " lp-banner-info") : " hidden");
  }

  function formatPageLabel(book, page) {
    const printed = Number(printedPage(page, book));
    return String(book || "sb").toUpperCase() + " \u00b7 " + (Number.isFinite(printed) && printed > 0 ? "p. " + printed : "Cover");
  }

  function populateMediaSelect() {
    const kind = mediaKind.value === "video" ? "video" : "audio";
    const entries = manifest ? (kind === "video" ? manifest.video : manifest.audio) || [] : [];
    mediaPick.replaceChildren();
    if (!entries.length) mediaPick.appendChild(new Option("No " + kind + " in this level", ""));
    else for (const e of entries) if (e && e.id) mediaPick.appendChild(new Option(formatMediaEntry(kind, e, e.id), e.id));
    syncButtons();
  }

  function syncButtons() {
    const atCap = items.length >= MAX_ITEMS;
    const canEdit = editable && !busy;
    controls.classList.toggle("hidden", !editable);
    addPageBtn.disabled = !canEdit || atCap || !currentPage;
    addPageBtn.textContent = currentPage ? "+ Add " + formatPageLabel(currentBook, currentPage) : "+ Add current page";
    toggleQBtn.disabled = !canEdit || (atCap && !qInput.value && !aInput.value && qForm.classList.contains("hidden"));
    mediaKind.disabled = !canEdit;
    mediaPick.disabled = !canEdit || !mediaPick.value;
    addMediaBtn.disabled = !canEdit || atCap || !mediaPick.value;
    qInput.disabled = !canEdit;
    aInput.disabled = !canEdit;
    addQBtn.disabled = !canEdit || atCap;
    countEl.textContent = items.length + " / " + MAX_ITEMS;
    for (const btn of listEl.querySelectorAll(".lp-act")) {
      const idx = Number(btn.dataset.idx);
      const act = btn.dataset.act;
      btn.disabled = !canEdit || (act === "up" && idx <= 0) || (act === "down" && idx >= items.length - 1);
    }
  }

  function renderList() {
    listEl.replaceChildren();
    if (!items.length) {
      listEl.appendChild(el("p", "lp-empty", busy ? "Loading lesson plan\u2026" : "No items in this lesson plan yet."));
      syncButtons();
      return;
    }
    items.forEach((item, idx) => {
      const row = el("div", "lp-item", null, { role: "listitem" });
      const main = el("div", "lp-item-main");
      main.appendChild(el("span", "lp-badge lp-badge-" + item.kind, BADGE_LABEL[item.kind] || item.kind));
      if (item.kind === "page" || item.kind === "audio" || item.kind === "video") {
        const page = item.kind === "page";
        const media = (item.kind === "audio" ? audioMap : videoMap).get(item.id);
        const available = page ? item.page <= (manifest.books?.[item.book]?.pages || 0) : !!media;
        const label = page ? formatPageLabel(item.book, item.page) : formatMediaEntry(item.kind, media, item.id);
        const go = mkBtn("lp-go", available ? label : "Unavailable - " + label, null, () => {
          close();
          if (page) onPage(item.book, item.page);
          else onMedia(item.kind, item.id);
        });
        go.disabled = !available;
        main.appendChild(go);
      } else if (item.kind === "question") {
        main.appendChild(el("div", "lp-qtext", item.question));
        if (item.answer) {
          const ansEl = el("div", "lp-answer hidden", item.answer);
          const revBtn = mkBtn("lp-reveal-btn", "Reveal answer", null, () => {
            const shown = ansEl.classList.toggle("hidden") === false;
            revBtn.textContent = shown ? "Hide answer" : "Reveal answer";
            revBtn.setAttribute("aria-expanded", String(shown));
          });
          revBtn.setAttribute("aria-expanded", "false");
          main.append(revBtn, ansEl);
        }
      }
      row.append(el("span", "lp-num", (idx + 1) + "."), main);
      if (editable) {
        const acts = el("div", "lp-item-actions");
        for (const [act, label, tip] of [["up", "\u2191", "Move up"], ["down", "\u2193", "Move down"], ["del", "\u2715", "Delete item"]]) {
          acts.appendChild(el("button", "lp-act" + (act === "del" ? " lp-act-del" : ""), label, { type: "button", title: tip, "aria-label": tip, "data-act": act, "data-idx": String(idx) }));
          acts.lastChild.addEventListener("click", () => mutate(act, idx));
        }
        row.appendChild(acts);
      }
      listEl.appendChild(row);
    });
    syncButtons();
  }

  function applyServerState(data) {
    items = Array.isArray(data && data.items) ? data.items.map(normalizeItem).filter(Boolean).slice(0, MAX_ITEMS) : [];
    revision = Number(data && data.revision != null ? data.revision : 0);
    editable = Boolean(data && data.editable);
    if (!editable) {
      qForm.classList.add("hidden");
      toggleQBtn.setAttribute("aria-expanded", "false");
      setBanner("View only. Lesson plans can only be edited on the local host.", "info");
    } else if (items.length >= MAX_ITEMS) {
      setBanner("Plan limit reached (" + MAX_ITEMS + " items).", "info");
    }
    renderList();
  }

  async function loadPlan(seq) {
    if (!manifest || !manifest.level_id || !req) return;
    busy = true;
    renderList();
    try {
      const res = await req("/api/plan/" + encodeURIComponent(manifest.level_id), { headers: { "X-EF-Require-Profile": "1" } });
      const data = await res.json();
      if (seq === sessionSeq) applyServerState(data);
    } catch (err) {
      if (seq !== sessionSeq) return;
      editable = false;
      setBanner("Failed to load lesson plan: " + (err?.payload?.detail || err?.message || "error"), "warn");
      renderList();
    } finally {
      if (seq === sessionSeq) { busy = false; renderList(); }
    }
  }

  async function savePlan(nextItems) {
    if (busy || !editable || !manifest || !manifest.level_id || !req) return false;
    const seq = sessionSeq;
    busy = true;
    setBanner("", "");
    syncButtons();
    try {
      const res = await req("/api/plan/" + encodeURIComponent(manifest.level_id), {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: nextItems.slice(0, MAX_ITEMS), base_revision: revision }),
      });
      const data = await res.json();
      if (seq !== sessionSeq) return false;
      applyServerState(data);
      notifyStatus("Lesson plan saved.");
      return true;
    } catch (err) {
      if (seq !== sessionSeq) return false;
      if (err && err.status === 409) {
        setBanner("Conflict: plan was changed elsewhere. Reloaded latest version \u2014 please review and try again.", "warn");
        try {
          const reloadRes = await req("/api/plan/" + encodeURIComponent(manifest.level_id), { headers: { "X-EF-Require-Profile": "1" } });
          const reloadData = await reloadRes.json();
          if (seq === sessionSeq) applyServerState(reloadData);
        } catch (reloadErr) {
          if (seq === sessionSeq) {
            editable = false;
            setBanner(reloadErr?.payload?.detail || "Conflict detected. Reopen the plan to retry.", "warn");
          }
        }
      } else if (err && err.status === 403) {
        editable = false;
        setBanner("Editing is only allowed on the local host.", "warn");
        renderList();
      } else {
        setBanner("Could not save lesson plan: " + (err?.payload?.detail || err?.message || "error"), "warn");
      }
      return false;
    } finally {
      if (seq === sessionSeq) { busy = false; renderList(); }
    }
  }

  function mutate(act, idx) {
    if (busy || !editable) return;
    const next = items.slice();
    if (act === "up" && idx > 0) [next[idx - 1], next[idx]] = [next[idx], next[idx - 1]];
    else if (act === "down" && idx < next.length - 1) [next[idx], next[idx + 1]] = [next[idx + 1], next[idx]];
    else if (act === "del") next.splice(idx, 1);
    else return;
    savePlan(next);
  }
  function addItem(raw) {
    if (busy || !editable) return false;
    if (items.length >= MAX_ITEMS) { setBanner("Plan limit reached (" + MAX_ITEMS + " items).", "warn"); return false; }
    const clean = normalizeItem(raw);
    return clean ? savePlan(items.concat(clean)) : false;
  }

  root.addEventListener("click", (e) => { if (e.target === root) close(); });
  mediaKind.addEventListener("change", populateMediaSelect);
  qForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const question = qInput.value.slice(0, MAX_TEXT);
    const answer = aInput.value.slice(0, MAX_TEXT);
    if (!question.trim()) { qHint.textContent = "Enter a question first."; qInput.focus(); return; }
    qHint.textContent = "Max 500 chars each";
    if (await addItem({ kind: "question", question, answer })) {
      qInput.value = "";
      aInput.value = "";
      toggleQBtn.textContent = "+ Question";
      qForm.classList.add("hidden");
      toggleQBtn.setAttribute("aria-expanded", "false");
      syncButtons();
    }
  });

  function open(nextManifest, book, page) {
    if (!nextManifest || !nextManifest.level_id) { notifyStatus("Open a level first."); return; }
    sessionSeq += 1;
    const seq = sessionSeq;
    req = pageRequests(getApiProfile());
    manifest = nextManifest;
    currentBook = String(book || "sb").toLowerCase();
    currentPage = Number(page) || 1;
    items = [];
    revision = 0;
    editable = false;
    busy = false;
    audioMap = new Map((manifest.audio || []).map((a) => [a.id, a]));
    videoMap = new Map((manifest.video || []).map((v) => [v.id, v]));
    for (const v of manifest.video || []) {
      if (v.subtitle_edition) videoMap.set(v.subtitle_edition.id, v.subtitle_edition);
    }
    draftKey = JSON.stringify([getApiProfile(), manifest.level_id]);
    const draft = drafts.get(draftKey);
    qInput.value = draft?.question ?? "";
    aInput.value = draft?.answer ?? "";
    levelEl.textContent = manifest.display_name || manifest.level_id;
    // The tutor may already be sharing the screen when reopening the plan.
    qForm.classList.add("hidden");
    toggleQBtn.textContent = draft ? "Resume question" : "+ Question";
    toggleQBtn.setAttribute("aria-expanded", "false");
    qHint.textContent = "Max 500 chars each";
    setBanner("", "");
    populateMediaSelect();
    root.classList.remove("hidden");
    loadPlan(seq);
    closeBtn.focus();
  }

  function close() {
    if (root.classList.contains("hidden")) return;
    if (qInput.value || aInput.value) {
      drafts.set(draftKey, { question: qInput.value, answer: aInput.value });
    } else drafts.delete(draftKey);
    sessionSeq += 1;
    busy = false;
    root.classList.add("hidden");
  }
  return { open, close };
}
