"use strict";

import { getApiProfile, pageRequests } from "./api.js";

/* Profile vocabulary modal — self-contained UI for saving, filtering, editing,
 * deleting, and exporting profile vocabulary as Anki-compatible UTF-8 TSV.
 *
 * Usage:
 *   import { createVocabulary } from "./vocabulary.js";
 *   const vocab = createVocabulary(document.getElementById("vocabulary-modal"), status);
 *   vocab.open(selectedText);
 *   vocab.close();
 *
 * Parent owns the <div id="vocabulary-modal" class="modal hidden"> container
 * and handles global Escape. All requests use pageRequests(getApiProfile())
 * captured when open() is called.
 */

const MAX_TERM_LEN = 160;
const MAX_MEANING_LEN = 1000;
const MAX_LOCAL_MATCHES = 5;

let instanceSeq = 0;

function normalizeSelectedText(text) {
  return String(text || "").replace(/\s+/g, " ").trim().slice(0, MAX_TERM_LEN);
}

function sanitizeTsvField(value) {
  return String(value || "").replace(/[\t\r\n]+/g, " ").trim();
}

function buildAnkiTsv(items) {
  const lines = ["#separator:Tab", "#html:false"];
  for (const item of items) {
    const term = sanitizeTsvField(item && item.term);
    if (!term) continue;
    const meaning = sanitizeTsvField(item && item.meaning);
    lines.push(term + "\t" + meaning);
  }
  return lines.join("\n") + "\n";
}

function normalizeItem(raw) {
  const src = raw && raw.item && typeof raw.item === "object" ? raw.item : raw;
  return {
    id: src && src.id != null ? src.id : "",
    term: String((src && src.term) != null ? src.term : ""),
    meaning: String((src && src.meaning) != null ? src.meaning : ""),
    revision: Number(src && src.revision != null ? src.revision : 1),
  };
}

function extractErrorMessage(err, fallback) {
  const payload = err && err.payload;
  if (payload && typeof payload === "object") {
    if (typeof payload.detail === "string" && payload.detail.trim()) return payload.detail.trim();
    if (typeof payload.error === "string" && payload.error.trim()) return payload.error.trim();
    if (typeof payload.message === "string" && payload.message.trim()) return payload.message.trim();
  }
  if (err && typeof err.message === "string" && err.message.trim()) return err.message.trim();
  return fallback;
}

function findMatchingEntries(items, rawQuery) {
  const q = String(rawQuery || "").trim().toLowerCase();
  if (!q) return [];
  const scored = [];
  for (const item of items) {
    const termLower = item.term.toLowerCase();
    const meaningLower = item.meaning.toLowerCase();
    let score = 0;
    if (termLower === q) score = 4;
    else if (termLower.startsWith(q)) score = 3;
    else if (termLower.includes(q)) score = 2;
    else if (meaningLower.includes(q)) score = 1;
    if (score > 0) scored.push({ item, score });
  }
  scored.sort((a, b) => b.score - a.score || a.item.term.localeCompare(b.item.term));
  return scored.slice(0, MAX_LOCAL_MATCHES).map((entry) => entry.item);
}

function makeSafeFilename(profile) {
  const slug = String(profile || "default")
    .trim()
    .replace(/[^a-zA-Z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return "vocabulary-" + (slug || "default") + ".tsv";
}

export function createVocabulary(root, status) {
  if (!root || typeof root.appendChild !== "function") return null;

  const notifyStatus = typeof status === "function" ? status : null;
  const uid = "vocab-" + (++instanceSeq);

  root.classList.add("vocab-modal");
  root.setAttribute("role", "dialog");
  root.setAttribute("aria-modal", "true");
  root.setAttribute("aria-labelledby", uid + "-title");
  root.replaceChildren();

  const box = document.createElement("div");
  box.className = "modal-box vocab-box";

  // Header
  const head = document.createElement("div");
  head.className = "modal-head vocab-head";

  const headLeft = document.createElement("div");
  headLeft.className = "vocab-head-left";

  const titleEl = document.createElement("span");
  titleEl.id = uid + "-title";
  titleEl.className = "vocab-title";
  titleEl.textContent = "Vocabulary";

  const profileBadge = document.createElement("span");
  profileBadge.className = "vocab-profile-badge";
  profileBadge.textContent = "default";

  headLeft.append(titleEl, profileBadge);

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "vocab-close";
  closeBtn.title = "Close (Esc)";
  closeBtn.setAttribute("aria-label", "Close vocabulary");
  closeBtn.textContent = "\u2715";

  head.append(headLeft, closeBtn);

  // Form
  const form = document.createElement("form");
  form.className = "vocab-form";
  form.noValidate = true;

  const formModeRow = document.createElement("div");
  formModeRow.className = "vocab-form-mode hidden";
  const formModeLabel = document.createElement("span");
  formModeLabel.className = "vocab-mode-label";
  formModeLabel.textContent = "Editing entry";
  formModeRow.appendChild(formModeLabel);

  const termLabel = document.createElement("label");
  termLabel.className = "field-label";
  termLabel.htmlFor = uid + "-term";
  termLabel.textContent = "Term";

  const termInput = document.createElement("input");
  termInput.id = uid + "-term";
  termInput.className = "vocab-term";
  termInput.type = "text";
  termInput.maxLength = MAX_TERM_LEN;
  termInput.autocomplete = "off";
  termInput.placeholder = "Word or phrase (required, max 160)";
  termInput.required = true;

  const meaningLabel = document.createElement("label");
  meaningLabel.className = "field-label";
  meaningLabel.htmlFor = uid + "-meaning";
  meaningLabel.textContent = "Meaning / note";

  const meaningInput = document.createElement("textarea");
  meaningInput.id = uid + "-meaning";
  meaningInput.className = "vocab-meaning";
  meaningInput.rows = 2;
  meaningInput.maxLength = MAX_MEANING_LEN;
  meaningInput.placeholder = "Definition, translation, or example (optional, max 1000)";

  const formActions = document.createElement("div");
  formActions.className = "vocab-form-actions";

  const saveBtn = document.createElement("button");
  saveBtn.type = "submit";
  saveBtn.className = "vocab-save primary";
  saveBtn.textContent = "Add";

  const cancelEditBtn = document.createElement("button");
  cancelEditBtn.type = "button";
  cancelEditBtn.className = "vocab-cancel-edit hidden";
  cancelEditBtn.textContent = "Cancel";

  const formSpacer = document.createElement("span");
  formSpacer.className = "spacer";

  const charHint = document.createElement("span");
  charHint.className = "vocab-char-hint muted";
  charHint.setAttribute("aria-hidden", "true");

  formActions.append(saveBtn, cancelEditBtn, formSpacer, charHint);

  const feedbackEl = document.createElement("div");
  feedbackEl.className = "vocab-feedback hidden";
  feedbackEl.setAttribute("role", "status");
  feedbackEl.setAttribute("aria-live", "polite");

  form.append(
    formModeRow,
    termLabel,
    termInput,
    meaningLabel,
    meaningInput,
    formActions,
    feedbackEl
  );

  // Local matching entries preview (shown when adding and term matches saved entries)
  const matchesWrap = document.createElement("div");
  matchesWrap.className = "vocab-matches hidden";
  matchesWrap.setAttribute("aria-live", "polite");

  const matchesTitle = document.createElement("div");
  matchesTitle.className = "vocab-matches-title";

  const matchesList = document.createElement("div");
  matchesList.className = "vocab-matches-list";

  matchesWrap.append(matchesTitle, matchesList);

  // Toolbar: filter + count + export
  const toolbar = document.createElement("div");
  toolbar.className = "vocab-toolbar";

  const filterLabel = document.createElement("label");
  filterLabel.className = "sr-only";
  filterLabel.htmlFor = uid + "-filter";
  filterLabel.textContent = "Filter vocabulary";

  const filterInput = document.createElement("input");
  filterInput.id = uid + "-filter";
  filterInput.className = "vocab-filter";
  filterInput.type = "search";
  filterInput.autocomplete = "off";
  filterInput.placeholder = "Filter saved vocabulary...";

  const countEl = document.createElement("span");
  countEl.className = "vocab-count muted";
  countEl.textContent = "0 entries";

  const exportBtn = document.createElement("button");
  exportBtn.type = "button";
  exportBtn.className = "vocab-export";
  exportBtn.title = "Download local Anki-compatible UTF-8 TSV";
  exportBtn.textContent = "Export Anki TSV";
  exportBtn.disabled = true;

  toolbar.append(filterLabel, filterInput, countEl, exportBtn);

  // Vocabulary list
  const listEl = document.createElement("div");
  listEl.className = "vocab-list";
  listEl.setAttribute("role", "list");

  box.append(head, form, matchesWrap, toolbar, listEl);
  root.appendChild(box);

  // State
  const drafts = new Map();
  let original = null;
  let prefilledTerm = "";
  let copy = false;
  let sessionSeq = 0;

  function dirty() {
    return copy || termInput.value !== (original?.term ?? prefilledTerm) ||
      meaningInput.value !== (original?.meaning ?? "");
  }
  let activeProfile = "default";
  let activeReq = null;
  let items = [];
  let loading = false;
  let loadError = "";
  let saving = false;
  let editingId = null;
  let editingBaseRevision = null;
  let confirmDeleteId = null;

  function setStatus(msg) {
    if (notifyStatus) notifyStatus(msg);
  }

  function showFeedback(msg, tone = "info") {
    if (!msg) {
      feedbackEl.textContent = "";
      feedbackEl.className = "vocab-feedback hidden";
      return;
    }
    feedbackEl.textContent = msg;
    feedbackEl.className = "vocab-feedback vocab-feedback-" + tone;
  }

  function updateCharHint() {
    const termLen = termInput.value.trim().length;
    const meaningLen = meaningInput.value.length;
    charHint.textContent = termLen + "/" + MAX_TERM_LEN + " \u00b7 " + meaningLen + "/" + MAX_MEANING_LEN;
  }

  function syncFormMode() {
    const isEditing = editingId !== null;
    formModeRow.classList.toggle("hidden", !isEditing);
    cancelEditBtn.classList.toggle("hidden", !isEditing && !dirty());
    cancelEditBtn.textContent = isEditing ? "Cancel" : "Discard draft";
    saveBtn.textContent = isEditing ? "Save changes" : copy ? "Save a copy" : "Add";
    saveBtn.disabled = saving || loading || !!loadError;
    termInput.readOnly = meaningInput.readOnly = saving;
    cancelEditBtn.disabled = saving;
    updateCharHint();
  }

  function enterEditMode(item) {
    if (saving) return;
    if (dirty()) {
      showFeedback("Save or discard your draft before editing another entry.", "warn");
      return;
    }
    original = item;
    prefilledTerm = "";
    editingId = item.id;
    editingBaseRevision = item.revision;
    confirmDeleteId = null;
    termInput.value = item.term;
    meaningInput.value = item.meaning;
    showFeedback("");
    syncFormMode();
    renderMatches();
    renderList();
    try {
      termInput.focus();
      termInput.setSelectionRange(termInput.value.length, termInput.value.length);
    } catch (e) { /* ignore */ }
  }

  function exitEditMode(clearFields = true) {
    original = null;
    prefilledTerm = "";
    copy = false;
    editingId = null;
    editingBaseRevision = null;
    if (clearFields) {
      termInput.value = "";
      meaningInput.value = "";
    }
    syncFormMode();
    renderMatches();
  }

  function renderMatches() {
    matchesList.replaceChildren();
    if (editingId !== null || loading) {
      matchesWrap.classList.add("hidden");
      return;
    }
    const matches = findMatchingEntries(items, termInput.value);
    if (matches.length === 0) {
      matchesWrap.classList.add("hidden");
      return;
    }

    matchesWrap.classList.remove("hidden");
    matchesTitle.textContent =
      "Matching local " + (matches.length === 1 ? "entry" : "entries") + " (" + matches.length + ")";

    for (const item of matches) {
      const row = document.createElement("div");
      row.className = "vocab-match-row";

      const textCol = document.createElement("div");
      textCol.className = "vocab-match-text";

      const termSpan = document.createElement("span");
      termSpan.className = "vocab-match-term";
      termSpan.textContent = item.term;
      textCol.appendChild(termSpan);

      if (item.meaning) {
        const meaningSpan = document.createElement("span");
        meaningSpan.className = "vocab-match-meaning";
        meaningSpan.textContent = " \u2014 " + item.meaning;
        textCol.appendChild(meaningSpan);
      }

      const editMatchBtn = document.createElement("button");
      editMatchBtn.type = "button";
      editMatchBtn.className = "vocab-match-edit";
      editMatchBtn.textContent = "Edit";
      editMatchBtn.setAttribute("aria-label", "Edit " + item.term);
      editMatchBtn.addEventListener("click", () => enterEditMode(item));

      row.append(textCol, editMatchBtn);
      matchesList.appendChild(row);
    }
  }

  function getFilteredItems() {
    const q = filterInput.value.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (item) =>
        item.term.toLowerCase().includes(q) ||
        item.meaning.toLowerCase().includes(q)
    );
  }

  function updateToolbar(filteredCount) {
    const total = items.length;
    if (filterInput.value.trim()) {
      countEl.textContent = filteredCount + " / " + total;
    } else {
      countEl.textContent = total + (total === 1 ? " entry" : " entries");
    }
    exportBtn.disabled = total === 0 || loading;
  }

  function renderList() {
    listEl.replaceChildren();
    const filtered = getFilteredItems();
    updateToolbar(filtered.length);

    if (loading && items.length === 0) {
      const stateEl = document.createElement("div");
      stateEl.className = "vocab-empty";
      stateEl.textContent = "Loading vocabulary...";
      listEl.appendChild(stateEl);
      return;
    }

    if (loadError && items.length === 0) {
      const stateEl = document.createElement("div");
      stateEl.className = "vocab-empty vocab-empty-error";
      const msg = document.createElement("div");
      msg.textContent = loadError;
      const retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "vocab-retry";
      retryBtn.textContent = "Retry";
      retryBtn.addEventListener("click", () => loadVocabulary());
      stateEl.append(msg, retryBtn);
      listEl.appendChild(stateEl);
      return;
    }

    if (items.length === 0) {
      const stateEl = document.createElement("div");
      stateEl.className = "vocab-empty";
      stateEl.textContent = "No vocabulary saved yet. Add a word or phrase above.";
      listEl.appendChild(stateEl);
      return;
    }

    if (filtered.length === 0) {
      const stateEl = document.createElement("div");
      stateEl.className = "vocab-empty";
      stateEl.textContent = "No saved entries match your filter.";
      listEl.appendChild(stateEl);
      return;
    }

    for (const item of filtered) {
      const card = document.createElement("div");
      card.className = "vocab-item";
      if (editingId === item.id) card.classList.add("is-editing");
      card.setAttribute("role", "listitem");

      const main = document.createElement("div");
      main.className = "vocab-item-main";

      const termEl = document.createElement("div");
      termEl.className = "vocab-item-term";
      termEl.textContent = item.term;
      main.appendChild(termEl);

      if (item.meaning) {
        const meaningEl = document.createElement("div");
        meaningEl.className = "vocab-item-meaning";
        meaningEl.textContent = item.meaning;
        main.appendChild(meaningEl);
      }

      const actions = document.createElement("div");
      actions.className = "vocab-item-actions";

      if (confirmDeleteId === item.id) {
        const askEl = document.createElement("span");
        askEl.className = "vocab-confirm-label";
        askEl.textContent = "Delete?";

        const confirmBtn = document.createElement("button");
        confirmBtn.type = "button";
        confirmBtn.className = "vocab-del-yes danger";
        confirmBtn.textContent = "Confirm";
        confirmBtn.setAttribute("aria-label", "Confirm delete " + item.term);
        confirmBtn.disabled = saving;
        confirmBtn.addEventListener("click", () => deleteEntry(item));

        const cancelDelBtn = document.createElement("button");
        cancelDelBtn.type = "button";
        cancelDelBtn.className = "vocab-del-no";
        cancelDelBtn.textContent = "Cancel";
        cancelDelBtn.disabled = saving;
        cancelDelBtn.addEventListener("click", () => {
          confirmDeleteId = null;
          renderList();
        });

        actions.append(askEl, confirmBtn, cancelDelBtn);
      } else {
        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "vocab-edit";
        editBtn.textContent = "Edit";
        editBtn.setAttribute("aria-label", "Edit " + item.term);
        editBtn.disabled = saving;
        editBtn.addEventListener("click", () => enterEditMode(item));

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "vocab-del danger";
        delBtn.textContent = "Delete";
        delBtn.setAttribute("aria-label", "Delete " + item.term);
        delBtn.disabled = saving;
        delBtn.addEventListener("click", () => {
          confirmDeleteId = item.id;
          renderList();
        });

        actions.append(editBtn, delBtn);
      }

      card.append(main, actions);
      listEl.appendChild(card);
    }
  }

  async function loadVocabulary() {
    if (!activeReq) return;
    const seq = sessionSeq;
    loading = true;
    loadError = "";
    renderList();
    renderMatches();

    try {
      const res = await activeReq("/api/vocabulary", { headers: { "X-EF-Require-Profile": "1" } });
      const data = await res.json();
      if (seq !== sessionSeq) return;
      const rawItems = Array.isArray(data && data.items) ? data.items : [];
      items = rawItems.map(normalizeItem);
      loading = false;
      renderMatches();
      renderList();
    } catch (err) {
      if (seq !== sessionSeq) return;
      loading = false;
      loadError = extractErrorMessage(err, "Failed to load vocabulary.");
      renderList();
      setStatus(loadError);
    } finally {
      if (seq === sessionSeq) syncFormMode();
    }
  }

  async function submitForm(e) {
    e.preventDefault();
    if (saving || loading || loadError || !activeReq) return;

    const term = termInput.value.trim();
    const meaning = meaningInput.value.trim();

    if (!term) {
      showFeedback("Term is required.", "error");
      try { termInput.focus(); } catch (err) { /* ignore */ }
      return;
    }
    if (term.length > MAX_TERM_LEN) {
      showFeedback("Term must be at most " + MAX_TERM_LEN + " characters.", "error");
      try { termInput.focus(); } catch (err) { /* ignore */ }
      return;
    }
    if (meaning.length > MAX_MEANING_LEN) {
      showFeedback("Meaning must be at most " + MAX_MEANING_LEN + " characters.", "error");
      try { meaningInput.focus(); } catch (err) { /* ignore */ }
      return;
    }

    const seq = sessionSeq;
    const isEdit = editingId !== null;
    const targetId = editingId;
    const baseRev = editingBaseRevision;

    saving = true;
    showFeedback("");
    syncFormMode();
    renderList();

    try {
      if (isEdit) {
        const res = await activeReq("/api/vocabulary/" + encodeURIComponent(String(targetId)), {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ term, meaning, base_revision: baseRev }),
        });
        const updated = normalizeItem(await res.json());
        if (seq !== sessionSeq) return;
        const idx = items.findIndex((it) => it.id === updated.id);
        if (idx >= 0) items[idx] = updated;
        else items.unshift(updated);
        exitEditMode(true);
        showFeedback("Saved changes.", "good");
        setStatus("Vocabulary entry updated.");
      } else {
        const res = await activeReq("/api/vocabulary", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ term, meaning }),
        });
        const created = normalizeItem(await res.json());
        if (seq !== sessionSeq) return;
        items.unshift(created);
        exitEditMode(true);
        showFeedback("Added to vocabulary.", "good");
        setStatus("Vocabulary entry added.");
        try { termInput.focus(); } catch (err) { /* ignore */ }
      }
    } catch (err) {
      if (seq !== sessionSeq) return;
      if (err && err.status === 409) {
        if (isEdit) {
          exitEditMode(false);
          copy = true;
        }
        items = [];
        await loadVocabulary();
        if (seq !== sessionSeq) return;
        showFeedback(loadError || "Conflict: entry changed elsewhere. Save your draft as a separate copy or discard it.", "warn");
      } else {
        showFeedback(extractErrorMessage(err, "Failed to save vocabulary entry."), "error");
        setStatus("Failed to save vocabulary entry.");
      }
    } finally {
      if (seq === sessionSeq) {
        saving = false;
        syncFormMode();
        renderMatches();
        renderList();
      }
    }
  }

  async function deleteEntry(item) {
    if (saving || loading || loadError || !activeReq) return;
    const seq = sessionSeq;
    saving = true;
    showFeedback("");
    syncFormMode();
    renderList();

    try {
      await activeReq(
        "/api/vocabulary/" + encodeURIComponent(String(item.id)) +
        "?base_revision=" + encodeURIComponent(String(item.revision)),
        { method: "DELETE" }
      );
      if (seq !== sessionSeq) return;
      items = items.filter((it) => it.id !== item.id);
      confirmDeleteId = null;
      if (editingId === item.id) {
        exitEditMode(true);
      }
      showFeedback("Entry deleted.", "good");
      setStatus("Vocabulary entry deleted.");
    } catch (err) {
      if (seq !== sessionSeq) return;
      confirmDeleteId = null;
      if (err && err.status === 409) {
        items = [];
        await loadVocabulary();
        if (seq !== sessionSeq) return;
        showFeedback(loadError || "Conflict: entry changed elsewhere. Review the refreshed list.", "warn");
      } else {
        showFeedback(extractErrorMessage(err, "Failed to delete entry."), "error");
        setStatus("Failed to delete vocabulary entry.");
      }
    } finally {
      if (seq === sessionSeq) {
        saving = false;
        syncFormMode();
        renderMatches();
        renderList();
      }
    }
  }

  function exportAnkiTsv() {
    if (items.length === 0) return;
    const tsv = buildAnkiTsv(items);
    const blob = new Blob([tsv], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = makeSafeFilename(activeProfile);
    link.className = "hidden";
    document.body.appendChild(link);
    try {
      link.click();
    } finally {
      document.body.removeChild(link);
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
    showFeedback("Downloaded Anki TSV (" + items.length + ").", "good");
    setStatus("Exported Anki TSV.");
  }

  // Event wiring
  closeBtn.addEventListener("click", () => close());
  root.addEventListener("click", (e) => {
    if (e.target === root) close();
  });
  form.addEventListener("submit", submitForm);
  cancelEditBtn.addEventListener("click", () => {
    exitEditMode(true);
    showFeedback("");
    try { termInput.focus(); } catch (e) { /* ignore */ }
  });
  termInput.addEventListener("input", () => {
    syncFormMode();
    renderMatches();
  });
  meaningInput.addEventListener("input", () => {
    syncFormMode();
  });
  filterInput.addEventListener("input", () => {
    confirmDeleteId = null;
    renderList();
  });
  exportBtn.addEventListener("click", exportAnkiTsv);

  function open(selectedText = "") {
    sessionSeq += 1;
    activeProfile = getApiProfile();
    activeReq = pageRequests(activeProfile);
    profileBadge.textContent = activeProfile;

    items = [];
    loading = true;
    loadError = "";
    saving = false;
    editingId = null;
    editingBaseRevision = null;
    confirmDeleteId = null;

    const prefill = normalizeSelectedText(selectedText);
    const draft = drafts.get(activeProfile);
    prefilledTerm = draft ? "" : prefill;
    original = draft?.original ?? null;
    editingId = original?.id ?? null;
    editingBaseRevision = original?.revision ?? null;
    copy = draft?.copy ?? false;
    termInput.value = draft?.term ?? prefill;
    meaningInput.value = draft?.meaning ?? "";
    filterInput.value = "";
    showFeedback(draft ? "Restored unsaved draft from this tab." : "");
    syncFormMode();
    renderMatches();
    renderList();

    root.classList.remove("hidden");
    loadVocabulary();

    try {
      if (prefill) meaningInput.focus();
      else termInput.focus();
    } catch (e) { /* ignore */ }
  }

  function close() {
    if (root.classList.contains("hidden")) return;
    if (dirty()) drafts.set(activeProfile, {
      original, copy, term: termInput.value, meaning: meaningInput.value,
    });
    else drafts.delete(activeProfile);
    sessionSeq += 1;
    confirmDeleteId = null;
    root.classList.add("hidden");
  }

  return { open, close };
}
