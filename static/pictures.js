"use strict";
// ================================================================ pictures
// The picture editor, joining pictures into one, and working with several pictures
// on a page. Loaded after app.js and uses its helpers.

const PIC_MAX = 16_000_000;   // pixels worked on at full size: about a 400 DPI A4 page
const newCanvas = (w, h) => {
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(w)); c.height = Math.max(1, Math.round(h));
  return c;
};
const canvasBlob = (c, type = "image/png", q) => new Promise((ok, no) =>
  c.toBlob(b => (b ? ok(b) : no(new Error("That picture is too large to process."))), type, q));
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// Any picture file as a canvas, the right way up. Null if the browser can't read it.
async function pictureCanvas(source) {
  const bmp = await createImageBitmap(source).catch(() => null);
  if (!bmp) return null;
  const k = Math.min(1, Math.sqrt(PIC_MAX / (bmp.width * bmp.height)));
  const c = newCanvas(bmp.width * k, bmp.height * k);
  c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
  bmp.close();
  return c;
}

function seeThrough(canvas) {
  const k = Math.min(1, 400 / Math.max(canvas.width, canvas.height));
  const s = newCanvas(canvas.width * k, canvas.height * k), ctx = s.getContext("2d");
  ctx.drawImage(canvas, 0, 0, s.width, s.height);
  const d = ctx.getImageData(0, 0, s.width, s.height).data;
  for (let i = 3; i < d.length; i += 4) if (d[i] < 250) return true;
  return false;
}

function saveBlob(blob, name) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  toast(`${name} (${sizeLabel(blob.size)}) is in your Downloads folder.`);
}

// ---------------------------------------------------------- picture processing
const PIC_DEFAULTS = { turn: 0, flipH: false, flipV: false, angle: 0, look: "none", bright: 0, contrast: 0, colour: 0,
                       sharp: 0, opacity: 100, bg: false, bgTol: 25, bgInside: false, shape: "rect" };

// What "Auto fix", black and white, and background removal need to know about a picture.
// Measured once, so the preview and the finished picture always agree.
function pictureStats(src) {
  const k = Math.min(1, 240 / Math.max(src.width, src.height));
  const c = newCanvas(src.width * k, src.height * k), ctx = c.getContext("2d");
  ctx.drawImage(src, 0, 0, c.width, c.height);
  const d = ctx.getImageData(0, 0, c.width, c.height).data;
  const hist = new Float64Array(256), edge = [[], [], []];
  let n = 0;
  for (let i = 0; i < d.length; i += 4) {
    if (d[i + 3] < 128) continue;
    hist[Math.round(0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2])]++; n++;
    const x = (i / 4) % c.width, y = (i / 4 / c.width) | 0;
    if (x < 2 || y < 2 || x >= c.width - 2 || y >= c.height - 2) for (let j = 0; j < 3; j++) edge[j].push(d[i + j]);
  }
  const level = part => { let s = 0; for (let v = 0; v < 256; v++) { s += hist[v]; if (s >= n * part) return v; } return 255; };
  let sum = 0, best = -1, cut = 128, w0 = 0, s0 = 0;
  for (let v = 0; v < 256; v++) sum += v * hist[v];
  for (let v = 0; v < 256; v++) {      // the brightness that best separates dark from light
    w0 += hist[v]; s0 += v * hist[v];
    if (!w0 || w0 === n) continue;
    const gap = s0 / w0 - (sum - s0) / (n - w0), spread = w0 * (n - w0) * gap * gap;
    if (spread > best) { best = spread; cut = v; }
  }
  const mid = a => (a.length ? a.sort((p, q) => p - q)[a.length >> 1] : 255);
  return { lo: n ? level(0.005) : 0, hi: n ? level(0.995) : 255, cut, back: edge.map(mid) };
}

// Turned, mirrored and straightened, before any cropping.
function pictureGeometry(src, st, maxPixels, maxSide = Infinity) {
  const odd = st.turn % 2, w = odd ? src.height : src.width, h = odd ? src.width : src.height;
  const k = Math.min(1, Math.sqrt(maxPixels / (w * h)), maxSide / Math.max(w, h));
  const c = newCanvas(w * k, h * k), ctx = c.getContext("2d");
  const a = st.angle * Math.PI / 180;
  // Straightening zooms in just enough that no empty corners show.
  const zoom = Math.cos(Math.abs(a)) + Math.sin(Math.abs(a)) * Math.max(w / h, h / w);
  ctx.imageSmoothingQuality = "high";
  ctx.translate(c.width / 2, c.height / 2);
  ctx.rotate(a);
  ctx.scale(k * zoom * (st.flipH ? -1 : 1), k * zoom * (st.flipV ? -1 : 1));
  ctx.rotate(st.turn * Math.PI / 2);
  ctx.drawImage(src, -src.width / 2, -src.height / 2);
  return c;
}

function pictureAdjust(c, st, stats) {
  const plain = st.look === "none" && !st.bright && !st.contrast && !st.colour && !st.sharp && st.opacity === 100 && !st.bg;
  if (plain) return c;
  const w = c.width, h = c.height, n = w * h, ctx = c.getContext("2d");
  let soft = null;
  if (st.sharp) {
    const b = newCanvas(w, h), bctx = b.getContext("2d");
    if ("filter" in bctx) {
      bctx.filter = `blur(${Math.max(0.6, Math.max(w, h) / 900)}px)`;
      bctx.drawImage(c, 0, 0);
      soft = bctx.getImageData(0, 0, w, h).data;
    }
  }
  const img = ctx.getImageData(0, 0, w, h), d = img.data;

  if (st.bg) {
    // Clear what matches the colour around the edge: from the edges inwards, or everywhere.
    const [r0, g0, b0] = stats.back, tol = 8 + st.bgTol * 1.6;
    const far = i => Math.hypot(d[i * 4] - r0, d[i * 4 + 1] - g0, d[i * 4 + 2] - b0);
    const clear = i => { const f = far(i) / tol; d[i * 4 + 3] *= f < 0.6 ? 0 : (f - 0.6) / 0.4; };
    if (st.bgInside) { for (let i = 0; i < n; i++) if (far(i) < tol) clear(i); }
    else {
      const seen = new Uint8Array(n), stack = new Int32Array(n);
      let top = 0;
      const visit = i => { if (!seen[i] && (d[i * 4 + 3] === 0 || far(i) < tol)) { seen[i] = 1; stack[top++] = i; } };
      for (let x = 0; x < w; x++) { visit(x); visit((h - 1) * w + x); }
      for (let y = 0; y < h; y++) { visit(y * w); visit(y * w + w - 1); }
      while (top) {
        const i = stack[--top], x = i % w;
        if (x) visit(i - 1);
        if (x < w - 1) visit(i + 1);
        if (i >= w) visit(i - w);
        if (i < n - w) visit(i + w);
      }
      for (let i = 0; i < n; i++) if (seen[i] && d[i * 4 + 3]) clear(i);
    }
  }

  const con = st.contrast * 1.1, f = 259 * (con + 255) / (255 * (259 - con));
  const lut = new Float32Array(256), span = Math.max(20, stats.hi - stats.lo);
  for (let v = 0; v < 256; v++) {
    let x = st.look === "auto" ? (v - stats.lo) * 255 / span : v;
    x = f * (x - 128) + 128 + st.bright * 1.1;
    lut[v] = clamp(x, 0, 255);
  }
  const bw = st.look === "bw", sat = st.look === "grey" || bw ? 0 : 1 + st.colour / 100;
  const cut = lut[stats.cut], amount = soft ? st.sharp / 40 : 0, op = st.opacity / 100;
  for (let i = 0; i < d.length; i += 4) {
    if (!d[i + 3]) continue;
    let r = d[i], g = d[i + 1], b = d[i + 2];
    if (amount) {
      r = clamp(Math.round(r + (r - soft[i]) * amount), 0, 255);
      g = clamp(Math.round(g + (g - soft[i + 1]) * amount), 0, 255);
      b = clamp(Math.round(b + (b - soft[i + 2]) * amount), 0, 255);
    }
    r = lut[r]; g = lut[g]; b = lut[b];
    if (sat !== 1) {
      let y = 0.299 * r + 0.587 * g + 0.114 * b;
      if (bw) y = clamp((y - cut) * 6 + 128, 0, 255);
      r = y + (r - y) * sat; g = y + (g - y) * sat; b = y + (b - y) * sat;
    }
    d[i] = r; d[i + 1] = g; d[i + 2] = b; d[i + 3] *= op;
  }
  ctx.putImageData(img, 0, 0);
  return c;
}

// The outline of the chosen shape inside a box.
function shapePath(ctx, shape, x, y, w, h) {
  if (shape === "circle") ctx.ellipse(x + w / 2, y + h / 2, w / 2, h / 2, 0, 0, Math.PI * 2);
  else if (shape === "round") ctx.roundRect(x, y, w, h, Math.min(w, h) * 0.12);
  else ctx.rect(x, y, w, h);
}

function finishPicture(src, st, sel, stats) {
  const whole = pictureAdjust(pictureGeometry(src, st, PIC_MAX), st, stats);
  const x = Math.round(sel.x * whole.width), y = Math.round(sel.y * whole.height);
  const w = Math.max(1, Math.round(sel.w * whole.width)), h = Math.max(1, Math.round(sel.h * whole.height));
  const out = newCanvas(w, h), ctx = out.getContext("2d");
  if (st.shape !== "rect") { ctx.beginPath(); shapePath(ctx, st.shape, 0, 0, w, h); ctx.clip(); }
  ctx.drawImage(whole, -x, -y);
  return out;
}

// -------------------------------------------------------------- picture editor
// Resolves to { canvas, sel, turn } (sel: the part kept, as fractions of the turned
// picture), "same" when nothing was changed, or null when cancelled.
function editPicture(src, { ok = "Apply" } = {}) {
  const d = $("#picDialog"), view = $("#picCanvas");
  const stats = pictureStats(src);
  let st = { ...PIC_DEFAULTS }, sel = { x: 0, y: 0, w: 1, h: 1 }, shown = null, frame = 0, drag = null;
  $("#picOk span").textContent = ok;
  $("#picRatio").value = "free";

  const ratio = () => {
    const v = $("#picRatio").value;
    if (v === "free") return 0;
    const [a, b] = v.split(":").map(Number);
    return a / b;
  };
  const changed = () => sel.x > 0.001 || sel.y > 0.001 || sel.w < 0.999 || sel.h < 0.999
    || Object.keys(PIC_DEFAULTS).some(k => st[k] !== PIC_DEFAULTS[k] && !(k === "bgTol" || k === "bgInside"));

  const paint = () => {
    if (!shown) return;                  // the first preview is still being drawn
    const ctx = view.getContext("2d"), W = view.width, H = view.height;
    ctx.clearRect(0, 0, W, H);
    ctx.drawImage(shown, 0, 0);
    const r = { x: sel.x * W, y: sel.y * H, w: sel.w * W, h: sel.h * H };
    ctx.beginPath(); ctx.rect(0, 0, W, H); shapePath(ctx, st.shape, r.x, r.y, r.w, r.h);
    ctx.fillStyle = "rgba(10,14,22,.6)"; ctx.fill("evenodd");
    ctx.strokeStyle = "#3b82f6"; ctx.lineWidth = 2; ctx.strokeRect(r.x + 1, r.y + 1, Math.max(1, r.w - 2), Math.max(1, r.h - 2));
    ctx.fillStyle = "#fff";
    for (const [cx, cy] of [[r.x, r.y], [r.x + r.w, r.y], [r.x, r.y + r.h], [r.x + r.w, r.y + r.h]]) {
      const hx = clamp(cx - 5, 0, W - 10), hy = clamp(cy - 5, 0, H - 10);
      ctx.fillRect(hx, hy, 10, 10); ctx.strokeRect(hx, hy, 10, 10);
    }
    const odd = st.turn % 2, fw = odd ? src.height : src.width, fh = odd ? src.width : src.height;
    $("#picSize").textContent = `${Math.round(fw * sel.w).toLocaleString()} × ${Math.round(fh * sel.h).toLocaleString()} pixels`;
    $("#picOk").disabled = !changed();
  };
  const render = () => {
    if (frame) return;                   // one redraw is already on its way and will use the latest settings
    frame = requestAnimationFrame(() => {
      frame = 0;
      const room = Math.max(220, Math.min(560, (window.innerWidth || 900) * 0.9 - (window.innerWidth > 820 ? 330 : 40)));
      const tall = Math.max(200, Math.min(480, (window.innerHeight || 800) * 0.62));
      const odd = st.turn % 2, w = odd ? src.height : src.width, h = odd ? src.width : src.height;
      const k = Math.min(room / w, tall / h);
      let c = pictureGeometry(src, st, PIC_MAX, Math.max(w, h) * Math.min(1, k));
      if (k > 1) {                       // small pictures are shown larger, so they can be cropped comfortably
        const big = newCanvas(w * Math.min(k, 6), h * Math.min(k, 6));
        big.getContext("2d").drawImage(c, 0, 0, big.width, big.height); c = big;
      }
      shown = pictureAdjust(c, st, stats);
      view.width = shown.width; view.height = shown.height;
      paint();
    });
  };
  const sync = () => {
    $$("#picDialog [data-look]").forEach(b => { b.classList.toggle("on", b.dataset.look === st.look); b.setAttribute("aria-pressed", b.dataset.look === st.look); });
    $$("#picDialog [data-shape]").forEach(b => { b.classList.toggle("on", b.dataset.shape === st.shape); b.setAttribute("aria-pressed", b.dataset.shape === st.shape); });
    $$("#picDialog [data-adj]").forEach(i => { i.value = st[i.dataset.adj]; i.nextElementSibling.textContent = i.dataset.adj === "angle" ? `${st.angle}°` : i.dataset.adj === "opacity" ? `${st.opacity}%` : st[i.dataset.adj]; });
    $("#picBg").checked = st.bg; $("#picBgInside").checked = st.bgInside; $("#picBgOpts").hidden = !st.bg;
  };
  const change = part => { Object.assign(st, part); sync(); render(); };

  // The largest box of the chosen proportions, around the middle of the current one.
  const applyRatio = () => {
    const q = ratio();
    if (q) {
      const W = view.width, H = view.height, cx = (sel.x + sel.w / 2) * W, cy = (sel.y + sel.h / 2) * H;
      let w = sel.w * W, h = w / q;
      if (h > sel.h * H) { h = sel.h * H; w = h * q; }
      sel = { x: clamp(cx - w / 2, 0, W - w) / W, y: clamp(cy - h / 2, 0, H - h) / H, w: w / W, h: h / H };
    }
    paint();
  };

  const turn = dir => {
    // Seen from the front, a mirrored picture turns the other way.
    const by = st.flipH !== st.flipV ? 4 - dir : dir;
    const s = sel;
    sel = dir === 1 ? { x: 1 - s.y - s.h, y: s.x, w: s.h, h: s.w } : { x: s.y, y: 1 - s.x - s.w, w: s.h, h: s.w };
    if (ratio()) $("#picRatio").value = "free";
    change({ turn: (st.turn + by) % 4 });
  };
  $("#picRotL").onclick = () => turn(3);
  $("#picRotR").onclick = () => turn(1);
  $("#picFlipH").onclick = () => { sel.x = 1 - sel.x - sel.w; change({ flipH: !st.flipH, angle: -st.angle || 0 }); };
  $("#picFlipV").onclick = () => { sel.y = 1 - sel.y - sel.h; change({ flipV: !st.flipV, angle: -st.angle || 0 }); };
  $$("#picDialog [data-look]").forEach(b => { b.onclick = () => change({ look: b.dataset.look }); });
  $$("#picDialog [data-shape]").forEach(b => { b.onclick = () => change({ shape: b.dataset.shape }); });
  $$("#picDialog [data-adj]").forEach(i => {
    i.oninput = () => change({ [i.dataset.adj]: +i.value });
    i.ondblclick = () => change({ [i.dataset.adj]: PIC_DEFAULTS[i.dataset.adj] });
  });
  $("#picBg").onchange = e => change({ bg: e.target.checked });
  $("#picBgInside").onchange = e => change({ bgInside: e.target.checked });
  $("#picRatio").onchange = applyRatio;
  $("#picReset").onclick = () => { sel = { x: 0, y: 0, w: 1, h: 1 }; $("#picRatio").value = "free"; change({ ...PIC_DEFAULTS }); };

  // Cropping happens in the pixels of the preview.
  const at = e => {
    const r = view.getBoundingClientRect();
    return { x: clamp((e.clientX - r.left) * view.width / r.width, 0, view.width),
             y: clamp((e.clientY - r.top) * view.height / r.height, 0, view.height) };
  };
  const box = () => ({ x0: sel.x * view.width, y0: sel.y * view.height, x1: (sel.x + sel.w) * view.width, y1: (sel.y + sel.h) * view.height });
  const spot = p => {
    const b = box(), corners = [[b.x0, b.y0], [b.x1, b.y0], [b.x0, b.y1], [b.x1, b.y1]];
    const c = corners.findIndex(([x, y]) => Math.abs(x - p.x) < 14 && Math.abs(y - p.y) < 14);
    if (c >= 0) return { kind: "corner", fixed: corners[3 - c], c };
    const full = sel.w > 0.999 && sel.h > 0.999;
    if (!full && p.x > b.x0 && p.x < b.x1 && p.y > b.y0 && p.y < b.y1) return { kind: "move", from: p, start: { ...sel } };
    return { kind: "corner", fixed: [p.x, p.y], fresh: true };
  };
  view.onpointerdown = e => {
    view.setPointerCapture(e.pointerId);
    drag = spot(at(e));
    drag.before = { ...sel };
  };
  view.onpointermove = e => {
    const p = at(e);
    if (!drag) {
      const s = spot(p);
      view.style.cursor = s.kind === "move" ? "move" : s.fresh ? "crosshair" : s.c === 0 || s.c === 3 ? "nwse-resize" : "nesw-resize";
      return;
    }
    const W = view.width, H = view.height;
    if (drag.kind === "move") {
      sel.x = clamp(drag.start.x + (p.x - drag.from.x) / W, 0, 1 - sel.w);
      sel.y = clamp(drag.start.y + (p.y - drag.from.y) / H, 0, 1 - sel.h);
    } else {
      const [fx, fy] = drag.fixed, right = p.x >= fx, down = p.y >= fy, q = ratio();
      let w = Math.abs(p.x - fx), h = Math.abs(p.y - fy);
      if (q) {
        w = Math.min(Math.max(w, h * q), right ? W - fx : fx, (down ? H - fy : fy) * q);
        h = w / q;
      }
      sel = { x: (right ? fx : fx - w) / W, y: (down ? fy : fy - h) / H, w: Math.max(w, 1) / W, h: Math.max(h, 1) / H };
    }
    paint();
  };
  view.onpointerup = view.onpointercancel = () => {
    if (!drag) return;
    if (sel.w * view.width < 8 || sel.h * view.height < 8) sel = drag.before;   // a click, not a crop
    drag = null;
    paint();
  };

  sync(); render();
  return new Promise(resolve => {
    const finish = value => { d.onclose = null; cancelAnimationFrame(frame); d.close(); resolve(value); };
    $("#picOk").onclick = () => {
      if (!changed()) { finish("same"); return; }
      const button = $("#picOk"); button.disabled = true;
      // Let the button show it was pressed before the full-size picture is made.
      setTimeout(() => {
        try { finish({ canvas: finishPicture(src, st, sel, stats), sel, turn: st.turn }); }
        catch { button.disabled = false; toast("That picture is too large to process.", true); }
      }, 20);
    };
    $("#picCancel").onclick = () => finish(null);
    d.onclose = () => { d.onclose = null; cancelAnimationFrame(frame); resolve(null); };
    d.showModal();
  });
}

async function flushNudge() {
  const sel = S.selected;
  if (!sel || !sel.pending) return;
  clearTimeout(nudgeTimer);
  const target = sel.pending; sel.pending = null;
  await setImageRect(target);
}

async function editSelected() {
  await flushNudge();
  if (S.selected) await editOnPage(S.selected.p, S.selected.img);
}

async function editOnPage(p, img) {
  const rw = img.x1 - img.x0, rh = img.y1 - img.y0;
  let src = await withBusy("Opening picture…", async () => {
    const res = await fetch(`/api/image?${docParam()}&page=${p.index}&id=${img.id}&t=${Date.now()}`);
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || "That picture can't be opened.");
    return pictureCanvas(await res.blob());
  });
  if (!src) return;
  const off = (src.width / src.height) / (rw / rh);
  if (Math.abs(off - 1) > 0.01) {        // it is stretched on the page: edit it the way it looks there
    const c = off > 1 ? newCanvas(src.width, src.width * rh / rw) : newCanvas(src.height * rw / rh, src.height);
    c.getContext("2d").drawImage(src, 0, 0, c.width, c.height);
    src = c;
  }
  const result = await editPicture(src);
  if (!result || result === "same") return;
  const { sel, turn, canvas } = result, odd = turn % 2;
  const W = odd ? rh : rw, H = odd ? rw : rh, cx = (img.x0 + img.x1) / 2, cy = (img.y0 + img.y1) / 2;
  const w = W * sel.w, h = H * sel.h;
  let x = cx - W / 2 + sel.x * W, y = cy - H / 2 + sel.y * H;
  if (w <= p.w) x = clamp(x, Math.min(0, img.x0), Math.max(p.w - w, img.x1 - w));
  if (h <= p.h) y = clamp(y, Math.min(0, img.y0), Math.max(p.h - h, img.y1 - h));
  const rect = [x, y, x + w, y + h];
  const done = await withBusy("Updating picture…", async () => {
    const form = new FormData();
    form.append("file", await canvasBlob(canvas), "picture.png");
    form.append("page", p.index); form.append("id", img.id);
    ["x0", "y0", "x1", "y1"].forEach((k, i) => form.append(k, rect[i]));
    applyState(await api(`/api/image?${docParam()}`, { method: "POST", body: form }));
    return true;
  });
  if (done) await reselect(p, rect);
}

// ------------------------------------------------------- one picture on the page
async function changeSelected(body, text) {
  await flushNudge();
  const s = S.selected;
  if (!s) return;
  const { p, img } = s;
  const rect = body.rect || [img.x0, img.y0, img.x1, img.y1];
  if (await op({ page: p.index, id: img.id, ...body }, text)) await reselect(p, rect);
}

function duplicateSelected() {
  const s = S.selected;
  if (!s) return;
  const b = s.pending ? { x0: s.pending[0], y0: s.pending[1], x1: s.pending[2], y1: s.pending[3] } : s.img;
  const w = b.x1 - b.x0, h = b.y1 - b.y0;
  // A little down and to the right, or the other way when there is no room.
  const x = b.x1 + 14 <= s.p.w ? b.x0 + 14 : Math.max(0, b.x0 - 14), y = b.y1 + 14 <= s.p.h ? b.y0 + 14 : Math.max(0, b.y0 - 14);
  changeSelected({ type: "duplicate_image", rect: [x, y, x + w, y + h] }, "Copying…");
}

$("#iEdit").onclick = editSelected;
$("#iFlipH").onclick = () => changeSelected({ type: "flip_image", axis: "h" });
$("#iFlipV").onclick = () => changeSelected({ type: "flip_image", axis: "v" });
$("#iFront").onclick = () => changeSelected({ type: "layer_image", where: "front" });
$("#iBack").onclick = () => changeSelected({ type: "layer_image", where: "back" });
$("#iCopy").onclick = duplicateSelected;
$("#iSave").onclick = async () => {
  await flushNudge();
  const s = S.selected;
  if (s) downloadFrom(`/api/image?${docParam()}&page=${s.p.index}&id=${s.img.id}&download=1`, "Saving picture…");
};

// ------------------------------------------------- merging pictures on the page
const picks = { on: false, items: [] };       // further pictures chosen besides the selected one

function clearPicks() {
  picks.items.forEach(i => i.node.classList.remove("pick"));
  picks.on = false; picks.items = [];
  syncPicks();
}

function syncPicks() {
  const n = picks.items.length;
  document.body.classList.toggle("picking", picks.on);
  $("#iMergeHint").hidden = !picks.on;
  $("#iMergeHint").textContent = n ? `${n + 1} pictures chosen. Click more to add them, or a chosen one to leave it out.`
                                   : "Click the other pictures on this page that should join this one.";
  $("#iMerge span").textContent = n ? `Merge ${n + 1} pictures` : picks.on ? "Cancel merging" : "Merge with other pictures";
  $("#iMerge").classList.toggle("primary", n > 0);
  $("#iMerge").classList.toggle("ghost", !n); $("#iMerge").classList.toggle("outline", !n);
}

// Called for every click on a picture. True when the click chose it for merging.
function pickImage(p, img, node, ev) {
  const s = S.selected;
  if (!s || !(picks.on || ev.shiftKey || ev.ctrlKey)) return false;
  if (s.p !== p) { toast("Choose pictures on the same page."); return true; }
  if (s.img.id === img.id) return picks.on;
  picks.on = true;
  const at = picks.items.findIndex(i => i.img.id === img.id);
  if (at >= 0) picks.items.splice(at, 1); else picks.items.push({ img, node });
  node.classList.toggle("pick", at < 0);
  syncPicks();
  return true;
}

$("#iMerge").onclick = async () => {
  const s = S.selected;
  if (!s) return;
  if (!picks.items.length) {
    if (!picks.on && s.p.layout.images.filter(i => !i.background).length < 2) {
      toast("This is the only picture on this page. Add another one first, or use Join pictures.");
      return;
    }
    picks.on = !picks.on; syncPicks();
    return;
  }
  if (s.pending) { toast("One moment, the picture is still being moved."); return; }
  const all = [s.img, ...picks.items.map(i => i.img)], p = s.p;
  const rect = [Math.max(0, Math.min(...all.map(i => i.x0))), Math.max(0, Math.min(...all.map(i => i.y0))),
                Math.min(p.w, Math.max(...all.map(i => i.x1))), Math.min(p.h, Math.max(...all.map(i => i.y1)))];
  if (await op({ type: "merge_images", page: p.index, ids: all.map(i => i.id) }, "Merging pictures…")) {
    await reselect(p, rect);
    toast(`Merged ${all.length} pictures into one.`);
  }
};

// ---------------------------------------------------------- join pictures into one
const join = { items: [], layout: "row", gap: 2, clear: false, cols: 2, frame: 0 };
const isPicture = f => f.type.startsWith("image/") || /\.(png|jpe?g|webp|gif|bmp|avif)$/i.test(f.name);

async function openJoin(files = []) {
  join.items = [];
  const doc = S.view === "editor" && !!S.doc;
  $("#joinSeparate").hidden = !doc;
  if (join.layout === "separate" && !doc) join.layout = "row";
  $("#joinAdd").hidden = !doc;
  $("#joinPdf").className = doc ? "ghost outline" : "primary";
  renderJoin();
  if (!$("#joinDialog").open) $("#joinDialog").showModal();
  await addToJoin(files);
}

async function addToJoin(files) {
  const bad = [];
  for (const f of files) {
    const canvas = await pictureCanvas(f);
    if (canvas) join.items.push({ canvas, name: f.name }); else bad.push(f.name);
    renderJoin();
  }
  if (bad.length) toast(`${bad.join(", ")} can't be opened as a picture. Please use JPG, PNG or WebP.`, true);
}

function composeJoin(maxPixels) {
  const list = join.items.map(i => i.canvas), n = list.length;
  if (!n) return null;
  let cells, W, H;
  if (join.layout === "grid") {
    // Equal cells; each picture keeps its proportions, centred in its cell.
    const cols = Math.min(join.cols, n), rows = Math.ceil(n / cols);
    const cw = Math.max(...list.map(c => c.width)), ch = Math.max(...list.map(c => c.height)), gap = join.gap / 100 * Math.max(cw, ch);
    W = cols * cw + (cols - 1) * gap; H = rows * ch + (rows - 1) * gap;
    cells = list.map((c, i) => {
      const k = Math.min(cw / c.width, ch / c.height), w = c.width * k, h = c.height * k;
      return { x: (i % cols) * (cw + gap) + (cw - w) / 2, y: ((i / cols) | 0) * (ch + gap) + (ch - h) / 2, w, h };
    });
  } else {
    const row = join.layout !== "column";
    const side = Math.max(...list.map(c => (row ? c.height : c.width))), gap = join.gap / 100 * side;
    let at = 0;
    cells = list.map(c => {
      const w = row ? c.width * side / c.height : side, h = row ? side : c.height * side / c.width;
      const cell = row ? { x: at, y: 0, w, h } : { x: 0, y: at, w, h };
      at += (row ? w : h) + gap;
      return cell;
    });
    at -= gap; W = row ? at : side; H = row ? side : at;
  }
  const k = Math.min(1, Math.sqrt(maxPixels / (W * H)), 16000 / Math.max(W, H));
  const c = newCanvas(W * k, H * k), ctx = c.getContext("2d");
  if (!join.clear) { ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, c.width, c.height); }
  ctx.imageSmoothingQuality = "high";
  cells.forEach((r, i) => ctx.drawImage(list[i], r.x * k, r.y * k, r.w * k, r.h * k));
  return c;
}

function renderJoin() {
  const list = join.items, separate = join.layout === "separate";
  $("#joinEmpty").hidden = !!list.length;
  $("#joinOpts").hidden = !list.length;
  $("#joinStage").hidden = !list.length || separate;
  $$("#joinDialog [data-join]").forEach(b => { b.classList.toggle("on", b.dataset.join === join.layout); b.setAttribute("aria-pressed", b.dataset.join === join.layout); });
  $("#joinCols").parentElement.hidden = join.layout !== "grid";
  $("#joinLook").hidden = separate;
  $("#joinPdf").hidden = $("#joinDownload").hidden = separate;
  $("#joinGapVal").textContent = `${join.gap}%`;
  ["#joinAdd", "#joinPdf", "#joinDownload"].forEach(id => { $(id).disabled = !list.length; });
  $("#joinDownload span").textContent = join.clear ? "Download PNG" : "Download JPG";
  $("#joinAdd span").textContent = separate && list.length > 1 ? `Add ${list.length} pictures` : "Add to page";
  $("#joinList").replaceChildren(...list.map((it, i) => {
    const li = el("li"), thumb = newCanvas(40, 40), k = Math.min(40 / it.canvas.width, 40 / it.canvas.height);
    thumb.getContext("2d").drawImage(it.canvas, 20 - it.canvas.width * k / 2, 20 - it.canvas.height * k / 2, it.canvas.width * k, it.canvas.height * k);
    li.appendChild(thumb);
    const nm = el("span", "nm", li);
    el("b", "", nm).textContent = it.name;
    el("span", "", nm).textContent = `${it.canvas.width.toLocaleString()} × ${it.canvas.height.toLocaleString()} pixels`;
    const btn = (name, label, fn, disabled, cls) => {
      const b = el("button", cls || "", li); b.innerHTML = icon(name); b.title = label; b.setAttribute("aria-label", `${label}: ${it.name}`);
      b.disabled = !!disabled; b.onclick = fn;
    };
    btn("pencil", "Edit picture", async () => {
      const r = await editPicture(it.canvas);
      if (r && r !== "same") { it.canvas = r.canvas; renderJoin(); }
    });
    btn("up", "Move up", () => { [list[i - 1], list[i]] = [list[i], list[i - 1]]; renderJoin(); }, i === 0);
    btn("down", "Move down", () => { [list[i + 1], list[i]] = [list[i], list[i + 1]]; renderJoin(); }, i === list.length - 1);
    btn("x", "Remove", () => { list.splice(i, 1); renderJoin(); }, false, "danger");
    return li;
  }));
  cancelAnimationFrame(join.frame);
  join.frame = requestAnimationFrame(() => {
    const c = !separate && composeJoin(PIC_MAX / 4), view = $("#joinCanvas");
    if (!c) return;
    const k = Math.min(1, 560 / c.width, 240 / c.height);
    view.width = Math.max(1, Math.round(c.width * k)); view.height = Math.max(1, Math.round(c.height * k));
    const ctx = view.getContext("2d");
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(c, 0, 0, view.width, view.height);
  });
}

const joinName = () => `${(join.items[0]?.name || "Pictures").replace(/\.[^.]+$/, "")}${join.items.length > 1 ? " - joined" : ""}`;
const joinBlob = () => {
  const c = composeJoin(PIC_MAX * 1.5);
  return join.clear || seeThrough(c) ? canvasBlob(c) : canvasBlob(c, "image/jpeg", 0.93);
};

$("#joinUpload").onclick = () => $("#fileJoin").click();
$("#fileJoin").onchange = e => { const f = [...e.target.files]; e.target.value = ""; addToJoin(f); };
$$("#joinDialog [data-join]").forEach(b => { b.onclick = () => { join.layout = b.dataset.join; renderJoin(); }; });
$("#joinCols").onchange = e => { join.cols = clamp(Math.round(+e.target.value) || 2, 1, 10); e.target.value = join.cols; renderJoin(); };
$("#joinGap").oninput = e => { join.gap = +e.target.value; renderJoin(); };
$("#joinClear").onchange = e => { join.clear = e.target.checked; renderJoin(); };
$("#joinCancel").onclick = () => $("#joinDialog").close();
$("#joinDialog").addEventListener("close", () => { join.items = []; });
$("#joinDownload").onclick = () => withBusy("Making picture…", async () => {
  const blob = await joinBlob();
  saveBlob(blob, `${joinName()}.${blob.type === "image/png" ? "png" : "jpg"}`);
});
$("#joinPdf").onclick = async () => {
  const state = await withBusy("Making PDF…", async () => {
    const blob = await joinBlob(), form = new FormData();
    form.append("file", blob, blob.type === "image/png" ? "picture.png" : "picture.jpg");
    form.append("name", joinName());
    return api("/api/open", { method: "POST", body: form });
  });
  if (!state) return;
  $("#joinDialog").close();
  await openInTab(state);
};
$("#joinAdd").onclick = async () => {
  const page = S.pages[S.currentPage];
  const blobs = await withBusy("Making picture…", async () => {
    if (join.layout !== "separate") return [await joinBlob()];
    return Promise.all(join.items.map(i => (seeThrough(i.canvas) ? canvasBlob(i.canvas) : canvasBlob(i.canvas, "image/jpeg", 0.95))));
  });
  if (!blobs) return;
  $("#joinDialog").close();
  S.replaceImage = null;
  for (const [n, blob] of blobs.entries()) {
    // Several pictures step down the page, so none hides another completely.
    const point = blobs.length > 1 ? { x: page.w / 2 + (n % 5 - 2) * 24, y: page.h / 3 + (n % 5 - 2) * 36 } : null;
    await addImageFile(blob, page, point);
  }
};

$("#landingJoin").onclick = $("#docJoin").onclick = () => openJoin();
// A scan or full-page photo can't be clicked like other pictures, so it has a button of its own.
const pagePicture = p => p && p.layout && p.layout.images.find(i => i.background);
function syncPagePicture() { $("#docEditPage").hidden = !pagePicture(S.pages[S.currentPage]); }
$("#docEditPage").onclick = async () => {
  await commitEditor();
  const p = S.pages[S.currentPage], img = pagePicture(p);
  if (img) editOnPage(p, img);
};
$("#docAddPages").onclick = () => openCombine("add");
renderJoin();
