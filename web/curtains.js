"use strict";

import { pageRequests, getApiProfile } from "./api.js";

const MAX_CURTAINS = 64;
const DRAG_THRESHOLD_PX = 3;
const MIN_DRAW_PX = 6;
// A fast page turn can rebuild the layer before its previous PUT reaches SQLite.
const saves = new Map();

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value));
}

function normalizeItems(raw) {
  if (!Array.isArray(raw)) return [];
  const out = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const x = clamp(Number(item.x) || 0, 0, 1);
    const y = clamp(Number(item.y) || 0, 0, 1);
    const w = clamp(Number(item.w) || 0, 0, 1 - x);
    const h = clamp(Number(item.h) || 0, 0, 1 - y);
    if (w <= 0 || h <= 0) continue;
    out.push({ x, y, w, h, open: Boolean(item.open) });
    if (out.length >= MAX_CURTAINS) break;
  }
  return out;
}

function serializeItems(items) {
  return items.slice(0, MAX_CURTAINS).map((item) => ({
    x: item.x,
    y: item.y,
    w: item.w,
    h: item.h,
    open: Boolean(item.open),
  }));
}

function isCursorMode(wrap) {
  const viewer = wrap && typeof wrap.closest === "function" ? wrap.closest("#viewer") : null;
  if (!viewer) return true;
  if (viewer.classList.contains("tool-cursor")) return true;
  for (const cls of viewer.classList) {
    if (cls.startsWith("tool-") && cls !== "tool-cursor") return false;
  }
  return true;
}

function releaseCapture(el, pointerId) {
  if (!el || typeof el.releasePointerCapture !== "function") return;
  try {
    if (typeof el.hasPointerCapture !== "function" || el.hasPointerCapture(pointerId)) {
      el.releasePointerCapture(pointerId);
    }
  } catch (err) { /* ignore */ }
}

export function createCurtains(wrap, options = {}) {
  const { levelId, book, page, status } = options || {};
  const reportStatus = typeof status === "function" ? status : () => {};
  const profile = getApiProfile();
  const request = pageRequests(profile);
  const url = `/api/curtains/${encodeURIComponent(levelId)}/${encodeURIComponent(book)}/${encodeURIComponent(page)}`;
  const key = JSON.stringify([profile, url]);

  let items = [];
  let revision = 0;
  let editable = false;
  let editing = false;
  let loaded = false;
  let pending = false;
  let destroyed = false;
  let activeDraw = null;
  let activeMove = null;

  const layer = document.createElement("div");
  layer.className = "curtains-layer";
  layer.addEventListener("click", event => event.stopPropagation());
  wrap.appendChild(layer);

  function syncLayerClasses() {
    layer.classList.toggle("is-loading", !loaded);
    layer.classList.toggle("is-editing", loaded && editing && editable);
    layer.classList.toggle("is-editable", editable);
    layer.classList.toggle("is-pending", pending);
  }

  function applyPayload(data) {
    if (!Array.isArray(data?.items) || !Number.isSafeInteger(data.revision)) {
      throw new Error("Invalid curtain state");
    }
    items = normalizeItems(data && data.items);
    if (items.length !== data.items.length) throw new Error("Invalid curtain geometry");
    revision = data.revision;
    editable = Boolean(data && data.editable);
    loaded = true;
    syncLayerClasses();
    render();
  }

  function cancelDraw() {
    if (!activeDraw) return;
    const draw = activeDraw;
    activeDraw = null;
    if (draw.draftEl && draw.draftEl.parentNode) {
      draw.draftEl.parentNode.removeChild(draw.draftEl);
    }
    releaseCapture(layer, draw.id);
  }

  function render() {
    if (destroyed) return;
    layer.replaceChildren();
    items.forEach((item, index) => {
      const el = document.createElement("div");
      el.className = "curtain-item " + (item.open ? "is-open" : "is-closed");
      el.style.left = (item.x * 100) + "%";
      el.style.top = (item.y * 100) + "%";
      el.style.width = (item.w * 100) + "%";
      el.style.height = (item.h * 100) + "%";

      const del = document.createElement("button");
      del.type = "button";
      del.className = "curtain-del";
      del.textContent = "×";
      del.title = "Delete curtain";
      del.setAttribute("aria-label", "Delete curtain");
      del.addEventListener("pointerdown", (e) => {
        e.stopPropagation();
        e.preventDefault();
      });
      del.addEventListener("click", (e) => {
        e.stopPropagation();
        e.preventDefault();
        if (destroyed || !loaded || pending || !editing || !editable) return;
        const prev = items.map((it) => ({ ...it }));
        const next = items.filter((_, idx) => idx !== index);
        saveItems(next, prev);
      });
      el.appendChild(del);

      el.addEventListener("pointerdown", (e) => {
        if (e.button != null && e.button !== 0) return;
        if (destroyed || !loaded || pending || activeDraw || activeMove) return;
        const canEdit = editing && editable;
        const canToggle = editable && (editing || isCursorMode(wrap));
        if (!canEdit && !canToggle) return;
        e.stopPropagation();
        e.preventDefault();
        if (typeof el.setPointerCapture === "function") {
          try { el.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
        }
        activeMove = {
          id: e.pointerId,
          index,
          startX: e.clientX,
          startY: e.clientY,
          origX: item.x,
          origY: item.y,
          nx: item.x,
          ny: item.y,
          moved: false,
          el,
        };
      });

      el.addEventListener("pointermove", (e) => {
        if (!activeMove || e.pointerId !== activeMove.id || activeMove.index !== index) return;
        if (!(editing && editable)) return;
        const dx = e.clientX - activeMove.startX;
        const dy = e.clientY - activeMove.startY;
        if (!activeMove.moved && Math.abs(dx) + Math.abs(dy) < DRAG_THRESHOLD_PX) return;
        const r = layer.getBoundingClientRect();
        if (!r.width || !r.height) return;
        activeMove.moved = true;
        el.classList.add("is-dragging");
        activeMove.nx = clamp(activeMove.origX + dx / r.width, 0, 1 - item.w);
        activeMove.ny = clamp(activeMove.origY + dy / r.height, 0, 1 - item.h);
        el.style.left = (activeMove.nx * 100) + "%";
        el.style.top = (activeMove.ny * 100) + "%";
      });

      const endMove = (e) => {
        if (!activeMove || e.pointerId !== activeMove.id || activeMove.index !== index) return;
        const move = activeMove;
        activeMove = null;
        el.classList.remove("is-dragging");
        releaseCapture(el, e.pointerId);
        if (e.type === "pointercancel") {
          el.style.left = (item.x * 100) + "%";
          el.style.top = (item.y * 100) + "%";
          return;
        }
        if (destroyed || !loaded || pending) return;
        if (move.moved && editing && editable) {
          const prev = items.map((it) => ({ ...it }));
          const next = items.map((it, idx) =>
            idx === index ? { ...it, x: move.nx, y: move.ny } : it
          );
          saveItems(next, prev);
        } else if (!move.moved && editable && (editing || isCursorMode(wrap))) {
          const prev = items.map((it) => ({ ...it }));
          const next = items.map((it, idx) =>
            idx === index ? { ...it, open: !it.open } : it
          );
          saveItems(next, prev);
        }
      };

      el.addEventListener("pointerup", endMove);
      el.addEventListener("pointercancel", endMove);
      layer.appendChild(el);
    });
  }

  async function loadLatest(message = "") {
    if (destroyed) return;
    pending = true;
    loaded = false;
    layer.replaceChildren();
    syncLayerClasses();
    try {
      const saving = saves.get(key);
      if (saving) await saving.catch(() => {});
      if (destroyed) return;
      const res = await request(url, { method: "GET", cache: "no-store", signal: AbortSignal.timeout?.(15000) });
      const data = await res.json();
      if (destroyed) return;
      applyPayload(data);
      if (message) reportStatus(message);
    } catch (err) {
      if (destroyed) return;
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "curtain-retry";
      retry.textContent = "Could not load curtains. Retry";
      retry.addEventListener("click", () => loadLatest("Curtains reloaded."), { once: true });
      layer.replaceChildren(retry);
      reportStatus("Could not load curtains. Page covered until retry.");
    } finally {
      if (!destroyed) {
        pending = false;
        syncLayerClasses();
      }
    }
  }

  async function saveItems(nextItems, prevItems) {
    if (destroyed || pending) return;
    pending = true;
    syncLayerClasses();
    items = nextItems;
    render();
    // Keep previously covered areas opaque until the change is acknowledged.
    for (const old of prevItems) {
      if (old.open || items.some(c => !c.open && c.x === old.x && c.y === old.y &&
          c.w === old.w && c.h === old.h)) continue;
      const guard = document.createElement("div");
      guard.className = "curtain-guard";
      guard.style.cssText = `left:${old.x*100}%;top:${old.y*100}%;width:${old.w*100}%;height:${old.h*100}%`;
      layer.append(guard);
    }
    const saving = request(url, {
      method: "PUT",
      signal: AbortSignal.timeout?.(15000),
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items: serializeItems(nextItems), base_revision: revision }),
    }).then(res => res.json());
    saves.set(key, saving);
    try {
      const data = await saving;
      if (destroyed) return;
      applyPayload(data);
    } catch (err) {
      const conflict = err.status === 409;
      if (destroyed) {
        if (profile === getApiProfile()) reportStatus(
          `${book.toUpperCase()} PDF ${page}: ${conflict ? "Curtains changed elsewhere." : "Curtain save not confirmed."}`);
      } else {
        // A dropped response may still mean the write committed. Never replay it blindly.
        await loadLatest(conflict ? "Curtains changed elsewhere — reloaded latest."
          : "Curtain save not confirmed. Showing the server copy.");
      }
    } finally {
      if (saves.get(key) === saving) saves.delete(key);
      if (!destroyed) {
        pending = false;
        syncLayerClasses();
      }
    }
  }

  layer.addEventListener("pointerdown", (e) => {
    if (e.button != null && e.button !== 0) return;
    if (e.target !== layer) return;
    if (activeDraw || activeMove) return;
    if (destroyed || !loaded || pending || !editing || !editable) return;
    e.stopPropagation();
    e.preventDefault();
    if (items.length >= MAX_CURTAINS) {
      reportStatus("Maximum 64 curtains per page.");
      return;
    }
    const r = layer.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const sx = clamp((e.clientX - r.left) / r.width, 0, 1);
    const sy = clamp((e.clientY - r.top) / r.height, 0, 1);
    const draftEl = document.createElement("div");
    draftEl.className = "curtain-draft";
    draftEl.style.left = (sx * 100) + "%";
    draftEl.style.top = (sy * 100) + "%";
    draftEl.style.width = "0%";
    draftEl.style.height = "0%";
    layer.appendChild(draftEl);
    if (typeof layer.setPointerCapture === "function") {
      try { layer.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    }
    activeDraw = { id: e.pointerId, sx, sy, cx: sx, cy: sy, draftEl };
  });

  layer.addEventListener("pointermove", (e) => {
    if (!activeDraw || e.pointerId !== activeDraw.id) return;
    const r = layer.getBoundingClientRect();
    if (!r.width || !r.height) return;
    activeDraw.cx = clamp((e.clientX - r.left) / r.width, 0, 1);
    activeDraw.cy = clamp((e.clientY - r.top) / r.height, 0, 1);
    const x = Math.min(activeDraw.sx, activeDraw.cx);
    const y = Math.min(activeDraw.sy, activeDraw.cy);
    const w = Math.abs(activeDraw.cx - activeDraw.sx);
    const h = Math.abs(activeDraw.cy - activeDraw.sy);
    activeDraw.draftEl.style.left = (x * 100) + "%";
    activeDraw.draftEl.style.top = (y * 100) + "%";
    activeDraw.draftEl.style.width = (w * 100) + "%";
    activeDraw.draftEl.style.height = (h * 100) + "%";
  });

  function endDraw(e) {
    if (!activeDraw || e.pointerId !== activeDraw.id) return;
    const draw = activeDraw;
    cancelDraw();
    if (e.type === "pointercancel" || destroyed || !loaded || pending || !editing || !editable) {
      return;
    }
    const r = layer.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const x = Math.min(draw.sx, draw.cx);
    const y = Math.min(draw.sy, draw.cy);
    const w = Math.abs(draw.cx - draw.sx);
    const h = Math.abs(draw.cy - draw.sy);
    if (w * r.width < MIN_DRAW_PX || h * r.height < MIN_DRAW_PX) return;
    if (items.length >= MAX_CURTAINS) {
      reportStatus("Maximum 64 curtains per page.");
      return;
    }
    const prev = items.map((it) => ({ ...it }));
    const next = [...prev, { x, y, w, h, open: false }];
    saveItems(next, prev);
  }

  layer.addEventListener("pointerup", endDraw);
  layer.addEventListener("pointercancel", endDraw);

  loadLatest();

  return {
    setEditing(value) {
      if (destroyed) return;
      editing = Boolean(value);
      if (!editing) cancelDraw();
      if (!editing && activeMove) {
        releaseCapture(activeMove.el, activeMove.id);
        activeMove = null;
        render();
      }
      syncLayerClasses();
    },
    revealAll(value) {
      if (destroyed || !loaded || pending || !editable) return;
      const open = Boolean(value);
      if (!items.length || items.every((it) => Boolean(it.open) === open)) return;
      const prev = items.map((it) => ({ ...it }));
      const next = items.map((it) => ({ ...it, open }));
      saveItems(next, prev);
    },
    destroy() {
      if (destroyed) return;
      destroyed = true;
      cancelDraw();
      activeMove = null;
      layer.remove();
    },
  };
}
