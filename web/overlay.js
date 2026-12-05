"use strict";

import { pageRequests, getApiProfile } from "./api.js";

/* Per-page overlays.
 *
 * Inside every `.page-wrap` the stacking order is fixed by CSS (bug 5):
 *     img            z-index 1
 *     svg.annotation-layer   z-index 2
 *     .text-layer            z-index 3
 *     .pins-layer            z-index 4
 *
 * Geometry is normalised to [0..1] so nothing ever shifts when the page is
 * zoomed, resized or the sidebar is collapsed.  `--page-scale` (set per page
 * by app.js) keeps pins and text legible at every zoom level (bug 6).
 */

// Serialize snapshots across visits to the same page in this tab.
const strokeWrites = new Map();
const unsavedStrokes = new Map();

const VB = 1000;
const PEN_WIDTH = { S: 3, M: 6, L: 10 };
const HL_WIDTH = { S: 16, M: 26, L: 40 };
const DRAW_TOOLS = new Set(["pen", "highlighter", "eraser"]);

const SVG_NS = "http://www.w3.org/2000/svg";

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

/* ======================================================================== */
/* SVG annotations + click pins                                             */
/* ======================================================================== */
export class PageAnnotations {
  constructor(host, opts) {
    this.host = host;
    this.profile = getApiProfile();
    this.request = pageRequests(this.profile);
    this.onError = opts.onError || (() => {});
    this.loaded = false;
    this.levelId = opts.levelId;
    this.book = opts.book;
    this.page = opts.page;
    this.tool = opts.tool || "cursor";
    this.color = opts.color || "#3b82f6";
    this.size = opts.size || "M";
    this.drawingEnabled = true;
    this.getMode = opts.getMode || (() => this.tool);

    this.onPinActivate = opts.onPinActivate || (() => {});
    this.onPinDelete = opts.onPinDelete || (() => {});
    this.onFocus = opts.onFocus || (() => {});
    this.onDirty = opts.onDirty || (() => {});

    this.strokes = [];
    this.pins = [];
    this._draw = null;
    this._live = null;
    this._erasing = false;
    this._saveTimer = null;
    this._dirtySave = false;
    this._destroyed = false;
    // Gate 7: abort in-flight loads when this page's overlay is torn down.
    this._ac = new AbortController();

    this._build();
    this._bind();
    this._applyDrawing();
  }

  _build() {
    this.svg = document.createElementNS(SVG_NS, "svg");
    this.svg.setAttribute("class", "annotation-layer");
    this.svg.setAttribute("viewBox", `0 0 ${VB} ${VB}`);
    this.svg.setAttribute("preserveAspectRatio", "none");
    this.host.appendChild(this.svg);

    this.svgStrokes = document.createElementNS(SVG_NS, "g");
    this.svg.appendChild(this.svgStrokes);

    this.pinsLayer = document.createElement("div");
    this.pinsLayer.className = "pins-layer";
    this.host.appendChild(this.pinsLayer);
  }

  _bind() {
    this._onDown = this._onDown.bind(this);
    this._onMove = this._onMove.bind(this);
    this._onUp = this._onUp.bind(this);
    this.svg.addEventListener("pointerdown", this._onDown);
    this.svg.addEventListener("pointermove", this._onMove);
    this.svg.addEventListener("pointerup", this._onUp);
    this.svg.addEventListener("pointercancel", this._onUp);
    this.svg.addEventListener("pointerleave", this._onUp);
  }

  _drawingActive() {
    return this.loaded && this.drawingEnabled && DRAW_TOOLS.has(this.tool);
  }

  _applyDrawing() {
    const active = this._drawingActive();
    this.svg.style.pointerEvents = active ? "auto" : "none";
    this.host.classList.toggle("drawing", active);
  }

  setTool(tool) {
    if (this.tool !== tool && (this._draw || this._erasing)) {
      this._onUp();
    }
    this.tool = tool;
    this._applyDrawing();
  }
  setColor(color) { this.color = color; }
  setSize(size) { this.size = size; }
  setDrawing(enabled) { this.drawingEnabled = !!enabled; this._applyDrawing(); }

  _width() {
    return this.tool === "highlighter" ? HL_WIDTH[this.size] : PEN_WIDTH[this.size];
  }

  _pt(event) {
    const r = this.host.getBoundingClientRect();
    if (!r.width || !r.height) return [0, 0];
    return [
      clamp((event.clientX - r.left) / r.width, 0, 1),
      clamp((event.clientY - r.top) / r.height, 0, 1),
    ];
  }

  /* Gate 14-UX: pen/highlighter strokes are smoothed with a moving average
   * over a 3-point window, so the hand tremor of a mouse or stylus never turns
   * into a jagged line.  Endpoints stay pinned. */
  _smooth(points) {
    if (!Array.isArray(points) || points.length < 3) return points;
    const out = [points[0]];
    for (let i = 1; i < points.length - 1; i++) {
      const a = points[i - 1];
      const b = points[i];
      const c = points[i + 1];
      out.push([(a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3]);
    }
    out.push(points[points.length - 1]);
    return out;
  }

  _d(points, tool) {
    let pts = points;
    if (tool === "pen" || tool === "highlighter") {
      pts = this._smooth(pts);
    }
    let d = "";
    for (let i = 0; i < pts.length; i++) {
      d += (i === 0 ? "M" : "L") +
        (pts[i][0] * VB).toFixed(2) + " " + (pts[i][1] * VB).toFixed(2) + " ";
    }
    return d.trim();
  }

  _makePath(stroke) {
    if (!stroke || !Array.isArray(stroke.points) || !stroke.points.length) return null;
    const path = document.createElementNS(SVG_NS, "path");
    let points = stroke.points;
    if (points.length === 1) {
      points = [points[0], [Math.min(1, points[0][0] + 0.0009), points[0][1]]];
    }
    path.setAttribute("d", this._d(points, stroke.tool));
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", stroke.color || "#3b82f6");
    path.setAttribute("stroke-width", String(stroke.width || 6));
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    path.setAttribute("opacity", stroke.tool === "highlighter" ? "0.35" : "0.95");
    return path;
  }

  _renderStrokes() {
    while (this.svgStrokes.firstChild) this.svgStrokes.removeChild(this.svgStrokes.firstChild);
    for (const stroke of this.strokes) {
      const path = this._makePath(stroke);
      if (path) this.svgStrokes.appendChild(path);
    }
  }

  strokeCount() { return this.strokes.length; }

  /* ---- drawing -------------------------------------------------------- */
  _onDown(event) {
    if (!this._drawingActive()) return;
    event.preventDefault();
    this.onFocus();
    if (this.svg.setPointerCapture) {
      try { this.svg.setPointerCapture(event.pointerId); } catch (e) { /* ignore */ }
    }
    if (this.tool === "eraser") {
      this._erasing = true;
      this._eraseAt(event.clientX, event.clientY);
      return;
    }
    const [x, y] = this._pt(event);
    this._draw = { tool: this.tool, color: this.color, width: this._width(), points: [[x, y]] };
    this._live = this._makePath(this._draw);
    if (this._live) this.svgStrokes.appendChild(this._live);
  }

  _onMove(event) {
    if (this._erasing) { this._eraseAt(event.clientX, event.clientY); return; }
    if (!this._draw) return;
    const [x, y] = this._pt(event);
    const pts = this._draw.points;
    const last = pts[pts.length - 1];
    const dx = x - last[0];
    const dy = y - last[1];
    if (dx * dx + dy * dy < 0.0000015) return;
    pts.push([x, y]);
    if (this._live) this._live.setAttribute("d", this._d(pts, this._draw.tool));
  }

  _onUp() {
    if (this._erasing) { this._erasing = false; this._scheduleSave(); return; }
    if (!this._draw) return;
    this.strokes.push(this._draw);
    this._draw = null;
    this._live = null;
    this._renderStrokes();
    this._scheduleSave();
  }

  _eraseAt(cx, cy) {
    const rect = this.host.getBoundingClientRect();
    if (!rect.width) return;
    let removed = false;
    const keep = [];
    for (const stroke of this.strokes) {
      const radius = Math.max(8, ((stroke.width || 6) / VB) * rect.width + 5);
      if (this._hit(stroke, cx, cy, rect, radius)) removed = true;
      else keep.push(stroke);
    }
    if (removed) {
      this.strokes = keep;
      this._renderStrokes();
      this._scheduleSave();
    }
  }

  _hit(stroke, cx, cy, rect, radius) {
    const points = stroke.points || [];
    if (!points.length) return false;
    const toPx = (p) => [rect.left + p[0] * rect.width, rect.top + p[1] * rect.height];
    if (points.length === 1) {
      const [x, y] = toPx(points[0]);
      return Math.hypot(cx - x, cy - y) <= radius;
    }
    for (let i = 1; i < points.length; i++) {
      const [x1, y1] = toPx(points[i - 1]);
      const [x2, y2] = toPx(points[i]);
      if (this._segDist(cx, cy, x1, y1, x2, y2) <= radius) return true;
    }
    return false;
  }

  _segDist(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const len2 = dx * dx + dy * dy;
    let t = len2 ? ((px - x1) * dx + (py - y1) * dy) / len2 : 0;
    t = clamp(t, 0, 1);
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  /* ---- persistence ---------------------------------------------------- */
  _base() {
    return `/api/annotations/${encodeURIComponent(this.levelId)}/${this.book}/${this.page}`;
  }

  _scheduleSave() {
    this.onDirty();
    this._dirtySave = true;
    if (this._saveTimer) clearTimeout(this._saveTimer);
    this._saveTimer = setTimeout(() => this.save(), 400);
  }

  save(keepalive = false) {
    if (!this.loaded) return;
    if (this._saveTimer) clearTimeout(this._saveTimer);
    this._saveTimer = null;
    this._dirtySave = false;
    const url = this._base();
    const key = this.profile + "|" + url;
    const body = JSON.stringify({ strokes: this.strokes });
    unsavedStrokes.set(key, body);
    const send = async () => {
      try {
        await this.request(url, {
          method: "PUT", headers: { "Content-Type": "application/json" }, body,
          keepalive: keepalive && new Blob([body]).size < 60000,
        });
        if (unsavedStrokes.get(key) === body) unsavedStrokes.delete(key);
      } catch {
        this._dirtySave = true;
        this.onError("Drawing could not be saved. Keep this tab open and revisit the page to retry.");
      }
    };
    const previous = strokeWrites.get(key);
    const write = previous ? previous.then(send) : send();
    strokeWrites.set(key, write);
    return write.finally(() => {
      if (strokeWrites.get(key) === write) strokeWrites.delete(key);
    });
  }

  flushSave() {
    if (this._draw || this._erasing) this._onUp();
    if (this._dirtySave) return this.save(true);
  }

  async load() {
    const options = { signal: this._ac.signal };
    const key = this.profile + "|" + this._base();
    const loadPins = async () => {
      try {
        const response = await this.request(`/api/pins/${encodeURIComponent(this.levelId)}/${this.book}/${this.page}`, options);
        const data = await response.json();
        if (!this._destroyed) this.setPins(data.pins);
      } catch {
        if (!this._destroyed) this.onError("Could not load page markers. Reopen this page to retry.");
      }
    };
    const pins = loadPins();
    try {
      await strokeWrites.get(key);
      if (this._destroyed) return;
      const draft = unsavedStrokes.get(key);
      const data = draft ? JSON.parse(draft) : await (await this.request(this._base(), options)).json();
      if (this._destroyed) return;
      if (!Array.isArray(data.strokes)) throw new Error("Invalid drawing");
      this.strokes = data.strokes;
      this.loaded = true;
      this._renderStrokes();
      this._applyDrawing();
      if (draft) this.save();
    } catch {
      if (!this._destroyed) this.onError("Drawing unavailable. Reopen this page to load your annotations.");
    }
    await pins;
  }

  undo() {
    if (!this.strokes.length) return false;
    this.strokes.pop();
    this._renderStrokes();
    this.onDirty();
    return true;
  }

  clear() {
    if (!this.strokes.length) return false;
    this.strokes = [];
    this._renderStrokes();
    this.onDirty();
    return true;
  }

  /* ---- pins ----------------------------------------------------------- */
  setPins(pins) { this.pins = Array.isArray(pins) ? pins.slice() : []; this._renderPins(); }
  addPin(pin) { this.pins.push(pin); this._renderPins(); }
  removePin(id) { this.pins = this.pins.filter((p) => p.id !== id); this._renderPins(); }

  _renderPins() {
    this.pinsLayer.innerHTML = "";
    for (const pin of this.pins) {
      const badge = document.createElement("button");
      badge.type = "button";
      const pinKind = pin.media_type === "video" ? "pin-video"
        : pin.media_type === "jump" ? "pin-jump" : "pin-audio";
      badge.className = "pin-badge " + pinKind;
      badge.style.left = (pin.x * 100) + "%";
      badge.style.top = (pin.y * 100) + "%";
      badge.dataset.pinId = pin.id;
      badge.dataset.mediaType = pin.media_type || "";
      badge.dataset.type = pin.media_type || "";

      const label = document.createElement("span");
      label.className = "pin-label";
      const prefix = pin.media_type === "audio" ? "▶ "
        : pin.media_type === "video" ? "🎬 " : "";
      label.textContent = prefix + (pin.label || "");
      badge.appendChild(label);

      const del = document.createElement("span");
      del.className = "pin-x";
      del.textContent = "×";
      del.title = "Delete pin";
      del.addEventListener("pointerdown", (e) => e.stopPropagation());
      del.addEventListener("click", (e) => { e.stopPropagation(); this.onPinDelete(pin); });
      badge.appendChild(del);

      // UX fix: a pin is always clickable, whatever tool is active.  The
      // pointerdown is stopped before the mode check so the page under the pin
      // never starts a stroke or a text box; dragging (>= 3px) is armed only in
      // Cursor (V) mode.  A click shorter than 3px always plays the media.
      let drag = null;
      badge.addEventListener("pointerdown", (e) => {
        if (e.button != null && e.button !== 0) return;
        e.stopPropagation();
        if (this.getMode() !== "cursor") return;
        drag = { id: e.pointerId, x: e.clientX, y: e.clientY, bx: pin.x, by: pin.y, moved: false };
        badge.classList.add("pin-dragging");
        if (badge.setPointerCapture) {
          try { badge.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
        }
      });
      badge.addEventListener("pointermove", (e) => {
        if (!drag || e.pointerId !== drag.id) return;
        const dx = e.clientX - drag.x;
        const dy = e.clientY - drag.y;
        if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 3) return;
        drag.moved = true;
        const r = this.host.getBoundingClientRect();
        if (!r.width || !r.height) return;
        pin.x = clamp(drag.bx + dx / r.width, 0, 1);
        pin.y = clamp(drag.by + dy / r.height, 0, 1);
        badge.style.left = (pin.x * 100) + "%";
        badge.style.top = (pin.y * 100) + "%";
      });
      const endDrag = (e) => {
        if (!drag || (e && e.pointerId != null && e.pointerId !== drag.id)) return;
        const moved = drag.moved;
        drag = null;
        badge.classList.remove("pin-dragging");
        badge.__dragged = moved;
        if (moved) this._persistPin(pin);
      };
      badge.addEventListener("pointerup", endDrag);
      badge.addEventListener("pointercancel", endDrag);

      badge.addEventListener("click", (e) => {
        e.stopPropagation();
        if (badge.__dragged) { badge.__dragged = false; return; }
        this.onPinActivate(pin, e);
      });
      badge.addEventListener("contextmenu", (e) => { e.preventDefault(); e.stopPropagation(); this.onPinDelete(pin); });
      this.pinsLayer.appendChild(badge);
    }
  }

  async _persistPin(pin) {
    try {
      await this.request(`/api/pins/${pin.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ x: pin.x, y: pin.y }),
      });
      this.onDirty();
    } catch { this.onError("Change could not be saved. Check the connection and try again."); }
  }

  destroy() {
    this._destroyed = true;
    try { this._ac.abort(); } catch (e) { /* ignore */ }
    this.flushSave();
    this.svg.removeEventListener("pointerdown", this._onDown);
    this.svg.removeEventListener("pointermove", this._onMove);
    this.svg.removeEventListener("pointerup", this._onUp);
    this.svg.removeEventListener("pointercancel", this._onUp);
    this.svg.removeEventListener("pointerleave", this._onUp);
  }
}

/* ======================================================================== */
/* Text boxes — "ink on paper"                                             */
/* ======================================================================== */
// Font size is a fixed fraction of the rendered page width (--page-w, in px),
// so typed answers scale 1:1 with the printed textbook type at every zoom.
const TEXT_RATIO = { S: 0.0145, M: 0.0180, L: 0.0225 };

export class TextBoxLayer {
  constructor(host, opts) {
    this.host = host;
    this.profile = getApiProfile();
    this.request = pageRequests(this.profile);
    this.onError = opts.onError || (() => {});
    this.loaded = false;
    this.levelId = opts.levelId;
    this.book = opts.book;
    this.page = opts.page;
    this.getColor = opts.getColor || (() => "#3b82f6");
    this.getSize = opts.getSize || (() => "M");
    this.getMode = opts.getMode || (() => "cursor");
    this.onEditStart = opts.onEditStart || (() => {});
    this.onDirty = opts.onDirty || (() => {});

    this.layer = document.createElement("div");
    this.layer.className = "text-layer";
    this.host.appendChild(this.layer);

    this.boxes = [];
    this.editing = null;
    this._justDraggedUntil = 0;
    this._destroyed = false;
    // Gate 7: abort the initial textbox load if this layer is torn down while
    // the request is still in flight.
    this._ac = new AbortController();
  }

  _base() { return `/api/textboxes/${encodeURIComponent(this.levelId)}/${this.book}/${this.page}`; }

  async load() {
    try {
      const r = await this.request(this._base(), { signal: this._ac.signal }).then((x) => x.json());
      if (this._destroyed) return;
      if (!Array.isArray(r.textboxes)) throw new Error("Invalid notes");
      this.boxes = r.textboxes;
      this.loaded = true;
    } catch (e) {
      if (this._destroyed) return;
      this.onError("Notes unavailable. Reopen this page to retry.");
      return;
    }
    this._renderAll();
  }

  _renderAll() {
    this.layer.innerHTML = "";
    const items = this.boxes.slice();
    this.boxes = [];
    for (const b of items) this._add(b);
  }

  // Exact textbook-scale type: page width (px) * size ratio, but never below a
  // readable floor (Gate 7) so small zoom levels can't render 4px text.
  _fontCss(size) {
    const ratio = TEXT_RATIO[size] || TEXT_RATIO.M;
    const floor = { S: "8.5px", M: "9.5px", L: "11px" }[size] || "9.5px";
    return `max(${floor}, calc(var(--page-w, 700px) * ${ratio}))`;
  }

  _makeEl(box) {
    const el = document.createElement("div");
    el.className = "tb-item";
    el.style.left = (box.x * 100) + "%";
    el.style.top = (box.y * 100) + "%";
    el.style.fontSize = this._fontCss(box.font_size || "M");
    el.style.color = box.color || "#111111";
    el.dataset.id = box.id != null ? box.id : "";

    const span = document.createElement("span");
    span.className = "tb-text";
    span.textContent = box.text || "";
    el.appendChild(span);

    const del = document.createElement("button");
    del.className = "tb-x";
    del.type = "button";
    del.textContent = "×";
    del.title = "Delete text box";
    el.appendChild(del);

    return { el, span, del };
  }

  _add(box) {
    const { el, span, del } = this._makeEl(box);
    const item = { ...box, el, span, del, ta: null };
    el.__box = item;
    this.boxes.push(item);
    this.layer.appendChild(el);

    del.addEventListener("pointerdown", (e) => e.stopPropagation());
    del.addEventListener("click", (e) => { e.stopPropagation(); this._delete(item); });

    this._wireDrag(item, el);
    el.addEventListener("dblclick", (e) => {
      e.stopPropagation();
      if (!item.ta) this.startEdit(item);
    });
    return item;
  }

  // Robust drag: pointerdown + setPointerCapture + pointermove (3px threshold).
  // Gate 14-UX: the whole `.tb-item` is a drag handle in **every** mode — in
  // Text mode a real drag moves the box while a plain click opens the editor
  // (the textarea inside keeps its own pointer events).
  _wireDrag(item, el) {
    let drag = null;

    el.addEventListener("pointerdown", (e) => {
      if (e.button != null && e.button !== 0) return;
      if (item.ta) return;                                  // already editing
      e.stopPropagation();
      drag = { id: e.pointerId, x: e.clientX, y: e.clientY, bx: item.x, by: item.y, moved: false };
      if (el.setPointerCapture) { try { el.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ } }
    });

    el.addEventListener("pointermove", (e) => {
      if (!drag || e.pointerId !== drag.id) return;
      const dx = e.clientX - drag.x;
      const dy = e.clientY - drag.y;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 3) return;
      drag.moved = true;
      const r = this.host.getBoundingClientRect();
      if (!r.width || !r.height) return;
      item.x = clamp(drag.bx + dx / r.width, 0, 1);
      item.y = clamp(drag.by + dy / r.height, 0, 1);
      el.style.left = (item.x * 100) + "%";
      el.style.top = (item.y * 100) + "%";
    });

    const end = (e) => {
      if (!drag || (e && e.pointerId != null && e.pointerId !== drag.id)) return;
      const moved = drag.moved;
      drag = null;
      if (moved) {
        this._justDraggedUntil = Date.now() + 120;
        this._persistPosition(item);
      } else if (this.getMode() === "text") {
        this.startEdit(item);                            // click = edit in Text mode
      }
    };
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
  }

  _autosize(ta) {
    ta.style.height = "auto";
    ta.style.height = Math.max(ta.scrollHeight || 0, 16) + "px";
    const lines = String(ta.value || "").split("\n");
    const longest = Math.max(3, ...lines.map((l) => l.length));
    // Gate 7: +2ch leaves room for the caret so the last glyph is never clipped.
    ta.style.width = Math.min(longest + 2, 48) + "ch";
  }

  beginCreate(x, y) {
    if (!this.loaded) return;
    const box = {
      id: null,
      level_id: this.levelId,
      book: this.book,
      page: this.page,
      x: clamp(x, 0, 1),
      y: clamp(y, 0, 1),
      text: "",
      color: this.getColor(),
      font_size: this.getSize(),
    };
    const item = this._add(box);
    this.startEdit(item);
    return item;
  }

  startEdit(item) {
    if (item.ta) return;                                   // already editing
    item._done = false;
    const ta = document.createElement("textarea");
    ta.rows = 1;
    ta.value = item.text || "";
    ta.style.color = item.color || "#111111";
    item.el.classList.add("editing");
    item.span.style.display = "none";
    item.ta = ta;
    item.el.insertBefore(ta, item.del);

    const autosize = () => this._autosize(ta);
    ta.addEventListener("input", autosize);
    ta.addEventListener("pointerdown", (e) => e.stopPropagation());
    ta.addEventListener("blur", () => this._finishEdit(item), { once: true });
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault(); e.stopPropagation(); this._finishEdit(item);
      } else if (e.key === "Escape") {
        // Escape priority 3: finish this edit and do NOT also reset the tool.
        e.preventDefault(); e.stopPropagation(); this._finishEdit(item);
      }
    });
    this.editing = item;
    this.onEditStart(item);
    try { ta.focus(); ta.select(); } catch (e) { /* ignore */ }
    autosize();
  }

  async _finishEdit(item) {
    if (item._done || !item.ta) return;                    // Enter + blur can both fire
    item._done = true;
    if (this.editing === item) this.editing = null;
    const ta = item.ta;
    item.ta = null;
    const text = ta.value.replace(/\s+$/, "");
    ta.remove();
    item.el.classList.remove("editing");
    item.span.style.display = "";
    if (!text.trim()) { await this._delete(item, true); return; }
    item.text = text;
    item.span.textContent = text;
    if (item.id == null) {                                 // new box: take palette style
      item.color = this.getColor();
      item.font_size = this.getSize();
      item.el.style.color = item.color;
      item.el.style.fontSize = this._fontCss(item.font_size);
    }
    try {
      if (item.id == null) {
        const res = await this.request("/api/textboxes", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          keepalive: true,
          body: JSON.stringify({
            level_id: this.levelId, book: this.book, page: this.page,
            x: item.x, y: item.y, text: item.text, color: item.color, font_size: item.font_size,
          }),
        });
        if (!res.ok) return;
        const created = await res.json();
        if (item._deleted) {
          if (created && created.id != null) {
            this.request(`/api/textboxes/${created.id}`, { method: "DELETE", keepalive: true }).catch(() => {});
          }
          return;
        }
        item.id = created.id;
        item.el.dataset.id = created.id;
      } else {
        await this.request(`/api/textboxes/${item.id}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          keepalive: true,
          body: JSON.stringify({ x: item.x, y: item.y, text: item.text, color: item.color, font_size: item.font_size }),
        });
      }
      this.onDirty();
    } catch { this.onError("Change could not be saved. Check the connection and try again."); }
  }

  async _persistPosition(item) {
    if (item.id == null) return;
    try {
      await this.request(`/api/textboxes/${item.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ x: item.x, y: item.y, text: item.text || "", color: item.color, font_size: item.font_size }),
      });
      this.onDirty();
    } catch { this.onError("Note position could not be saved."); }
  }

  async _delete(item, keepSilent) {
    if (item.id != null) {
      try {
        await this.request("/api/textboxes/" + item.id, { method: "DELETE" });
      } catch {
        this.onError("Could not delete the note. Try again.");
        return;
      }
    }
    item._deleted = true;
    if (item.ta) { const ta = item.ta; item.ta = null; ta.remove(); }
    item.el.remove();
    this.boxes = this.boxes.filter((b) => b !== item);
    if (item.id != null || !keepSilent) this.onDirty();
  }

  async clearAll() {
    if (!this.boxes.length) return false;
    const clearing = this.boxes.slice();
    try {
      await this.request(this._base(), { method: "DELETE" });
    } catch {
      this.onError("Could not clear the notes. Try again.");
      return false;
    }
    for (const box of clearing) {
      if (this.editing === box) this.editing = null;
      box._deleted = true;
      if (box.ta) { const ta = box.ta; box.ta = null; ta.remove(); }
      box.el.remove();
    }
    this.boxes = this.boxes.filter(box => !clearing.includes(box));
    this.onDirty();
    return true;
  }

  wasRecentlyDragged() {
    return Date.now() < this._justDraggedUntil;
  }

  finishEditing() {
    if (this.editing) {
      this._finishEdit(this.editing);
      return true;
    }
    return false;
  }

  beginPinMode() { this.finishEditing(); }

  destroy() {
    // Gate 7: commit any in-progress edit (keepalive fetch) before tearing the
    // layer down, then abort the initial load if it is still pending.
    this.finishEditing();
    this._destroyed = true;
    try { this._ac.abort(); } catch (e) { /* ignore */ }
  }
}
