/* Dual-canvas control point editor.
 * Left canvas = user image (coords in preview pixels).
 * Right canvas = reference mosaic (coords in mosaic pixels).
 * A point pair = {id, img:{x,y}|null, ref:{x,y}|null}.
 */
(function () {
  const HIT = 9;          // screen-px hit radius for grabbing a point
  const DRAG_THRESH = 4;  // px before a press counts as a drag (pan)

  function colorFor(i) {
    const hue = (i * 67) % 360;
    return `hsl(${hue} 90% 60%)`;
  }

  class Viewer {
    constructor(canvas, side, editor) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.side = side;            // 'img' | 'ref'
      this.editor = editor;
      this.img = null;
      this.zoom = 1; this.ox = 0; this.oy = 0;
      this._press = null;          // {sx,sy, dragged, mode}
      this._bind();
      this._resizeObserver = new ResizeObserver(() => this.resize());
      this._resizeObserver.observe(canvas.parentElement);
    }

    setImage(url, w, h) {
      const im = new Image();
      im.onload = () => { this.img = im; this.iw = w; this.ih = h; this.fit(); };
      im.src = url;
    }

    resize() {
      const r = this.canvas.parentElement.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      this.canvas.width = r.width * dpr;
      this.canvas.height = r.height * dpr;
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.vw = r.width; this.vh = r.height;
      this.draw();
    }

    fit() {
      if (!this.img) return;
      this.resize();
      const z = Math.min(this.vw / this.iw, this.vh / this.ih) * 0.96;
      this.zoom = z;
      this.ox = (this.vw - this.iw * z) / 2;
      this.oy = (this.vh - this.ih * z) / 2;
      this.draw();
    }

    s2w(sx, sy) { return { x: (sx - this.ox) / this.zoom, y: (sy - this.oy) / this.zoom }; }
    w2s(wx, wy) { return { x: this.ox + wx * this.zoom, y: this.oy + wy * this.zoom }; }

    _bind() {
      const c = this.canvas;
      c.addEventListener("wheel", (e) => {
        e.preventDefault();
        const rect = c.getBoundingClientRect();
        const sx = e.clientX - rect.left, sy = e.clientY - rect.top;
        const before = this.s2w(sx, sy);
        const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
        this.zoom *= factor;
        const after = this.w2s(before.x, before.y);
        this.ox += sx - after.x; this.oy += sy - after.y;
        this.draw();
      }, { passive: false });

      c.addEventListener("mousedown", (e) => {
        const rect = c.getBoundingClientRect();
        const sx = e.clientX - rect.left, sy = e.clientY - rect.top;
        const hit = this._hitPoint(sx, sy);
        this._press = { sx, sy, lastx: sx, lasty: sy, dragged: false, hit };
      });

      window.addEventListener("mousemove", (e) => {
        if (!this._press) return;
        const rect = c.getBoundingClientRect();
        const sx = e.clientX - rect.left, sy = e.clientY - rect.top;
        const dx = sx - this._press.lastx, dy = sy - this._press.lasty;
        if (Math.abs(sx - this._press.sx) + Math.abs(sy - this._press.sy) > DRAG_THRESH)
          this._press.dragged = true;
        this._press.lastx = sx; this._press.lasty = sy;
        if (!this._press.dragged) return;
        if (this._press.hit) {
          // move the point on this side
          const w = this.s2w(sx, sy);
          this._press.hit[this.side] = { x: w.x, y: w.y };
          this.editor.changed();
        } else {
          this.ox += dx; this.oy += dy; this.draw();
        }
      });

      window.addEventListener("mouseup", (e) => {
        if (!this._press) return;
        const press = this._press; this._press = null;
        if (press.dragged) return;
        const rect = c.getBoundingClientRect();
        const sx = e.clientX - rect.left, sy = e.clientY - rect.top;
        if (press.hit) { this.editor.select(press.hit.id); return; }
        // a plain click
        if (this.editor.addMode) {
          const w = this.s2w(sx, sy);
          this.editor.placePoint(this.side, w.x, w.y);
        } else {
          this.editor.select(null);
        }
      });
    }

    _hitPoint(sx, sy) {
      for (const p of this.editor.points) {
        const c = p[this.side];
        if (!c) continue;
        const s = this.w2s(c.x, c.y);
        if (Math.hypot(s.x - sx, s.y - sy) <= HIT) return p;
      }
      return null;
    }

    draw() {
      const ctx = this.ctx;
      if (!this.vw) return;
      ctx.clearRect(0, 0, this.vw, this.vh);
      if (this.img) {
        ctx.imageSmoothingEnabled = true;
        ctx.drawImage(this.img, this.ox, this.oy,
          this.iw * this.zoom, this.ih * this.zoom);
      }
      this.editor.points.forEach((p, i) => {
        const c = p[this.side];
        if (!c) return;
        const s = this.w2s(c.x, c.y);
        const sel = p.id === this.editor.selectedId;
        const col = colorFor(i);
        ctx.lineWidth = sel ? 3 : 2;
        ctx.strokeStyle = col;
        ctx.beginPath(); ctx.arc(s.x, s.y, sel ? 9 : 6, 0, Math.PI * 2); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(s.x - 10, s.y); ctx.lineTo(s.x + 10, s.y);
        ctx.moveTo(s.x, s.y - 10); ctx.lineTo(s.x, s.y + 10); ctx.stroke();
        ctx.fillStyle = col; ctx.font = "11px sans-serif";
        ctx.fillText(String(i + 1), s.x + 11, s.y - 7);
        if (!p.img || !p.ref) {       // incomplete pair -> dashed hint ring
          ctx.setLineDash([3, 3]);
          ctx.beginPath(); ctx.arc(s.x, s.y, 13, 0, Math.PI * 2); ctx.stroke();
          ctx.setLineDash([]);
        }
      });
    }
  }

  class Editor {
    constructor(canvasImg, canvasRef) {
      this.points = [];
      this.selectedId = null;
      this.addMode = false;
      this._pendingId = null;
      this._nextId = 1;
      this.onChange = null;
      this.vImg = new Viewer(canvasImg, "img", this);
      this.vRef = new Viewer(canvasRef, "ref", this);
    }
    setImage(url, w, h) { this.vImg.setImage(url, w, h); }
    setRef(url, w, h) { this.vRef.setImage(url, w, h); }

    changed() { this.vImg.draw(); this.vRef.draw(); if (this.onChange) this.onChange(); }
    redraw() { this.vImg.draw(); this.vRef.draw(); }

    select(id) { this.selectedId = id; this.changed(); }

    setAddMode(on) { this.addMode = on; if (!on) this._pendingId = null; }

    placePoint(side, x, y) {
      let p = this._pendingId ? this.points.find(q => q.id === this._pendingId) : null;
      if (!p) {
        p = { id: this._nextId++, img: null, ref: null };
        this.points.push(p);
        this._pendingId = p.id;
        this.selectedId = p.id;
      }
      p[side] = { x, y };
      if (p.img && p.ref) this._pendingId = null;  // pair complete
      this.changed();
    }

    deleteSelected() {
      if (this.selectedId == null) return;
      this.points = this.points.filter(p => p.id !== this.selectedId);
      if (this._pendingId === this.selectedId) this._pendingId = null;
      this.selectedId = null;
      this.changed();
    }

    clear() { this.points = []; this.selectedId = null; this._pendingId = null; this.changed(); }

    loadAuto(list) {
      this.points = list.map(p => ({
        id: this._nextId++,
        img: { x: p.img_x, y: p.img_y },
        ref: { x: p.ref_x, y: p.ref_y },
      }));
      this.selectedId = null; this._pendingId = null;
      this.changed();
    }

    completePoints() {
      return this.points
        .filter(p => p.img && p.ref)
        .map(p => ({ img_x: p.img.x, img_y: p.img.y, ref_x: p.ref.x, ref_y: p.ref.y }));
    }
  }

  window.Editor = Editor;
  window.colorFor = colorFor;
})();
