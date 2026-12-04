"use strict";
// Secondary tasks: colour matching, delayed estimation of hue, speeded odd-one-out.
// Shares api(), nextFrame(), sleep(), focusLost, frameMs, setBackground() and
// promptEl with trial.js. As for 2IFC, the server picks every colour; this
// page draws the given RGB, times the phases, reads back what was drawn and
// reports it.

const taskCanvas = document.getElementById("taskcanvas");
const tctx = taskCanvas.getContext("2d", { alpha: false, colorSpace: "srgb", willReadFrequently: true });
const taskControls = document.getElementById("taskcontrols");

const css = (rgb) => `rgb(${rgb[0]}, ${rgb[1]}, ${rgb[2]})`;

// ---- colour conversion, same constants as ctrainer/color.py (D65)
const WHITE = [0.95047, 1.0, 1.08883];
const XYZ_TO_RGB = [[3.2404542, -1.5371385, -0.4985314], [-0.969266, 1.8760108, 0.041556], [0.0556434, -0.2040259, 1.0572252]];
function fInv(t) { return t > 6 / 29 ? t ** 3 : 3 * (6 / 29) ** 2 * (t - 4 / 29); }
function encode(v) { return v <= 0.0031308 ? 12.92 * v : 1.055 * v ** (1 / 2.4) - 0.055; }
// LCh -> 8-bit sRGB, clipped. Returns {rgb, inGamut}.
function lchToRgb(l, c, hDeg) {
  const h = (hDeg * Math.PI) / 180;
  const a = c * Math.cos(h), b = c * Math.sin(h);
  const fy = (l + 16) / 116, fx = fy + a / 500, fz = fy - b / 200;
  const xyz = [WHITE[0] * fInv(fx), WHITE[1] * fInv(fy), WHITE[2] * fInv(fz)];
  let inGamut = true;
  const rgb = XYZ_TO_RGB.map((row) => {
    let v = row[0] * xyz[0] + row[1] * xyz[1] + row[2] * xyz[2];
    if (v < -1e-7 || v > 1 + 1e-7) inGamut = false;
    v = Math.min(1, Math.max(0, v));
    return Math.round(encode(v) * 255);
  });
  return { rgb, inGamut };
}

// ---- canvas helpers
function sizeTaskCanvas(w, h) {
  const dpr = window.devicePixelRatio || 1;
  taskCanvas.width = w; taskCanvas.height = h;
  taskCanvas.style.width = `${w / dpr}px`;
  taskCanvas.style.height = `${h / dpr}px`;
}
function tClear() { tctx.fillStyle = css(bg); tctx.fillRect(0, 0, taskCanvas.width, taskCanvas.height); }
function tRect(x, y, w, h, rgb) { tctx.fillStyle = css(rgb); tctx.fillRect(x, y, w, h); }
function readPixel(x, y) { const d = tctx.getImageData(Math.round(x), Math.round(y), 1, 1).data; return [d[0], d[1], d[2]]; }
function frameRect(x, y, w, h) {
  const px = 4;
  tRect(x - px, y - px, w + 2 * px, h + 2 * px, [0, 0, 0]);
}

// Draw-function phases with frame-based timing (like runPhases in trial.js).
async function taskPhases(phases) {
  const onsets = [];
  let t = await nextFrame();
  for (const ph of phases) {
    ph.draw();
    onsets.push(t);
    const due = t + ph.ms - (frameMs || 16.7) / 2;
    while (t < due) t = await nextFrame();
  }
  const durations = {};
  for (let i = 0; i < phases.length; i++) {
    durations[phases[i].name] = (i + 1 < onsets.length ? onsets[i + 1] : t) - onsets[i];
  }
  return durations;
}

function withTimeout(ms, setup) {
  return new Promise((resolve) => {
    const t0 = performance.now();
    let done = false;
    let cleanup = () => {};
    const finish = (value) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      cleanup();
      resolve({ response: value, rt: value === null ? null : performance.now() - t0 });
    };
    const timer = setTimeout(() => finish(null), ms);
    cleanup = setup(finish) || cleanup;
  });
}

function canvasPoint(e) {
  const r = taskCanvas.getBoundingClientRect();
  return [((e.clientX - r.left) / r.width) * taskCanvas.width, ((e.clientY - r.top) / r.height) * taskCanvas.height];
}

async function report(spec, response, rt, durations, capture) {
  return api(`/api/trial/${spec.trial_id}/response`, {
    response, rt_ms: rt, durations_ms: durations, capture, focus_lost: focusLost, frame_ms: frameMs,
    user_agent: navigator.userAgent.slice(0, 400), dpr: window.devicePixelRatio || 1,
  });
}

// Same colours as the edge frame (#fbframe in style.css).
const GRADE_RGB = { good: [95, 190, 115], ok: [205, 165, 70], bad: [170, 45, 45], miss: [40, 40, 40] };
// Fallback for feedback stored before the server sent a grade.
function gradeOf(error, good, bad) { return error < good ? "good" : (error > bad ? "bad" : "ok"); }

// ---- matching preferences (per device, never sent except as response.picker)
const PREFS_KEY = "ctrainer_matching_prefs";
function loadMatchingPrefs() {
  let p = {};
  try { p = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}") || {}; } catch (e) { p = {}; }
  return { picker: p.picker === "wheel" ? "wheel" : "sliders", size: p.size === "large" ? "large" : "normal" };
}
function saveMatchingPrefs(p) {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(p)); } catch (e) { /* private window: keep defaults */ }
}
(function wirePrefs() {
  const picker = document.getElementById("prefpicker"), size = document.getElementById("prefsize");
  if (!picker || !size) return;
  const p = loadMatchingPrefs();
  picker.value = p.picker; size.value = p.size;
  const save = () => saveMatchingPrefs({ picker: picker.value, size: size.value });
  picker.onchange = save; size.onchange = save;
})();

// ---- HSV <-> 8-bit sRGB (gamma-encoded, like most paint programs)
function rgbToHsv(rgb) {
  const [r, g, b] = rgb.map((v) => v / 255);
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn;
  let h = 0;
  if (d > 0) {
    if (mx === r) h = ((g - b) / d) % 6;
    else if (mx === g) h = (b - r) / d + 2;
    else h = (r - g) / d + 4;
    h = (h * 60 + 360) % 360;
  }
  return [h, mx > 0 ? d / mx : 0, mx];
}
function hsvToRgbF(h, s, v) {
  const f = (n) => { const k = (n + h / 60) % 6; return v - v * s * Math.max(0, Math.min(k, 4 - k, 1)); };
  return [f(5), f(3), f(1)];
}
const hsvToRgb = (h, s, v) => hsvToRgbF(h, s, v).map((x) => Math.round(Math.min(1, Math.max(0, x)) * 255));

// Hue ring with a rotating saturation/value triangle (as in Krita and GIMP).
// Drag on the ring for hue, inside the triangle for saturation and value.
// Hold Shift while dragging for 4x finer movement. With the picker focused,
// arrow keys nudge hue (left/right) and value (up/down); Shift+up/down nudges
// saturation.
function makeWheelPicker(container, startRgb, cssSize, onChange) {
  const dpr = window.devicePixelRatio || 1;
  const D = Math.round(cssSize * dpr), c = D / 2;
  const R = c - 2 * dpr, ringW = Math.round(D * 0.085), rInner = R - ringW, triR = rInner - 6 * dpr;
  const cv = document.createElement("canvas");
  cv.width = D; cv.height = D;
  cv.style.width = `${D / dpr}px`; cv.style.height = `${D / dpr}px`;
  cv.className = "wheelpicker"; cv.tabIndex = 0;
  cv.setAttribute("aria-label", "hue ring and saturation-value triangle");
  container.appendChild(cv);
  const ctx = cv.getContext("2d", { colorSpace: "srgb" });
  let [h, s, v] = rgbToHsv(startRgb);

  // Screen angle (radians, y up) of a hue: red on the left, then yellow, green
  // over the top, like the reference layout.
  const angOf = (hue) => ((180 - hue) * Math.PI) / 180;
  const pt = (a, r) => [c + r * Math.cos(a), c - r * Math.sin(a)];
  const verts = () => {
    const a = angOf(h);
    return { H: pt(a, triR), W: pt(a - (2 * Math.PI) / 3, triR), K: pt(a + (2 * Math.PI) / 3, triR) };
  };
  const bary = (p, { H, W, K }) => {
    const det = (W[1] - K[1]) * (H[0] - K[0]) + (K[0] - W[0]) * (H[1] - K[1]);
    const wh = ((W[1] - K[1]) * (p[0] - K[0]) + (K[0] - W[0]) * (p[1] - K[1])) / det;
    const ww = ((K[1] - H[1]) * (p[0] - K[0]) + (H[0] - K[0]) * (p[1] - K[1])) / det;
    return [wh, ww, 1 - wh - ww];
  };

  // Ring pixels never change: render once.
  const ring = document.createElement("canvas");
  ring.width = D; ring.height = D;
  {
    const rc = ring.getContext("2d");
    const img = rc.createImageData(D, D);
    for (let y = 0; y < D; y++) for (let x = 0; x < D; x++) {
      const dx = x + 0.5 - c, dy = c - (y + 0.5), r = Math.hypot(dx, dy);
      if (r < rInner || r > R) continue;
      const hue = ((180 - (Math.atan2(dy, dx) * 180) / Math.PI) % 360 + 360) % 360;
      const rgb = hsvToRgb(hue, 1, 1), i = 4 * (y * D + x);
      img.data[i] = rgb[0]; img.data[i + 1] = rgb[1]; img.data[i + 2] = rgb[2];
      img.data[i + 3] = Math.round(255 * Math.min(1, R - r, r - rInner));  // soft edge
    }
    rc.putImageData(img, 0, 0);
  }
  const tri = document.createElement("canvas");
  tri.width = D; tri.height = D;
  let triHue = null;
  const renderTriangle = () => {
    const tc = tri.getContext("2d");
    const img = tc.createImageData(D, D);
    const V = verts(), pure = hsvToRgbF(h, 1, 1);
    const x0 = Math.floor(Math.min(V.H[0], V.W[0], V.K[0])), x1 = Math.ceil(Math.max(V.H[0], V.W[0], V.K[0]));
    const y0 = Math.floor(Math.min(V.H[1], V.W[1], V.K[1])), y1 = Math.ceil(Math.max(V.H[1], V.W[1], V.K[1]));
    for (let y = Math.max(0, y0); y < Math.min(D, y1); y++) for (let x = Math.max(0, x0); x < Math.min(D, x1); x++) {
      const [wh, ww, wk] = bary([x + 0.5, y + 0.5], V);
      if (wh < -0.01 || ww < -0.01 || wk < -0.01) continue;
      const a = Math.max(0, wh), b = Math.max(0, ww), i = 4 * (y * D + x);
      for (let k = 0; k < 3; k++) img.data[i + k] = Math.round(Math.min(1, a * pure[k] + b) * 255);
      img.data[i + 3] = 255;
    }
    tc.putImageData(img, 0, 0);
    triHue = h;
  };
  const rgb = () => hsvToRgb(h, s, v);
  const draw = () => {
    if (triHue !== h) renderTriangle();
    ctx.clearRect(0, 0, D, D);
    ctx.drawImage(ring, 0, 0);
    ctx.drawImage(tri, 0, 0);
    // Hue marker: a short bar across the ring.
    const a = angOf(h), [ax, ay] = pt(a, rInner - 2 * dpr), [bx, by] = pt(a, R + 1 * dpr);
    ctx.lineCap = "round";
    ctx.strokeStyle = "rgb(20, 20, 20)"; ctx.lineWidth = 5 * dpr;
    ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke();
    ctx.strokeStyle = "rgb(235, 235, 235)"; ctx.lineWidth = 2 * dpr;
    ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(bx, by); ctx.stroke();
    // SV marker: small ring at the current point.
    const V = verts(), wh = s * v, ww = v - s * v, wk = 1 - v;
    const px = wh * V.H[0] + ww * V.W[0] + wk * V.K[0], py = wh * V.H[1] + ww * V.W[1] + wk * V.K[1];
    ctx.lineWidth = 1.5 * dpr;
    ctx.strokeStyle = "rgb(20, 20, 20)";
    ctx.beginPath(); ctx.arc(px, py, 6 * dpr, 0, 2 * Math.PI); ctx.stroke();
    ctx.strokeStyle = "rgb(235, 235, 235)";
    ctx.beginPath(); ctx.arc(px, py, 4.5 * dpr, 0, 2 * Math.PI); ctx.stroke();
  };
  const changed = () => { draw(); onChange(rgb()); };

  // Nearest point inside the triangle, as (s, v).
  const setSV = (p) => {
    const V = verts();
    let [wh, ww, wk] = bary(p, V);
    if (wh < 0 || ww < 0 || wk < 0) {
      const seg = (A, B) => {
        const ex = B[0] - A[0], ey = B[1] - A[1];
        const t = Math.max(0, Math.min(1, ((p[0] - A[0]) * ex + (p[1] - A[1]) * ey) / (ex * ex + ey * ey)));
        return [A[0] + t * ex, A[1] + t * ey];
      };
      let best = null, bd = Infinity;
      for (const q of [seg(V.H, V.W), seg(V.W, V.K), seg(V.K, V.H)]) {
        const d = Math.hypot(q[0] - p[0], q[1] - p[1]);
        if (d < bd) { bd = d; best = q; }
      }
      [wh, ww, wk] = bary(best, V).map((w) => Math.max(0, w));
      const sum = wh + ww + wk; wh /= sum; ww /= sum;
    }
    v = Math.min(1, Math.max(0, wh + ww));
    s = v > 0 ? Math.min(1, Math.max(0, wh / v)) : s;
  };
  const setHue = (p) => {
    h = ((180 - (Math.atan2(c - p[1], p[0] - c) * 180) / Math.PI) % 360 + 360) % 360;
  };

  let mode = null, last = null, virt = null;
  const local = (e) => {
    const r = cv.getBoundingClientRect();
    return [((e.clientX - r.left) / r.width) * D, ((e.clientY - r.top) / r.height) * D];
  };
  cv.addEventListener("pointerdown", (e) => {
    const p = local(e), r = Math.hypot(p[0] - c, p[1] - c);
    if (r > R + 8 * dpr) return;
    mode = r >= rInner - 4 * dpr ? "hue" : "sv";
    last = p; virt = p.slice();
    cv.setPointerCapture(e.pointerId);
    cv.focus();
    if (mode === "hue") setHue(virt); else setSV(virt);
    changed();
    e.preventDefault();
  });
  cv.addEventListener("pointermove", (e) => {
    if (!mode) return;
    const p = local(e), k = e.shiftKey ? 0.25 : 1;
    virt = [virt[0] + k * (p[0] - last[0]), virt[1] + k * (p[1] - last[1])];
    last = p;
    if (mode === "hue") setHue(virt); else setSV(virt);
    changed();
  });
  const up = () => { mode = null; };
  cv.addEventListener("pointerup", up);
  cv.addEventListener("pointercancel", up);
  cv.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: -0.5, ArrowRight: 0.5, ArrowUp: 1, ArrowDown: -1 }[e.key];
    if (step === undefined) return;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") h = (h + step + 360) % 360;
    else if (e.shiftKey) s = Math.min(1, Math.max(0, s + step * 0.005));
    else v = Math.min(1, Math.max(0, v + step * 0.005));
    changed();
    e.preventDefault();
  });
  draw();
  return { rgb, canvas: cv };
}

// ---- 1. matching by adjustment
async function runMatching(spec) {
  const S = spec.surround_px, P = spec.patch_px, gap = 48;
  sizeTaskCanvas(2 * S + gap, S);
  const tx = (S - P) / 2, ty = (S - P) / 2, mx = S + gap + (S - P) / 2;
  const prefs = loadMatchingPrefs();
  const large = prefs.size === "large";
  let matchRgb = null, inGamut = true;
  const draw = () => {
    tClear();
    if (spec.surround_rgb) tRect(0, 0, S, S, spec.surround_rgb);
    else frameRect(tx, ty, P, P);
    tRect(tx, ty, P, P, spec.target_rgb);
    frameRect(mx, ty, P, P);
    tRect(mx, ty, P, P, matchRgb);
    gamutEl.textContent = inGamut ? "" : "Outside the display range: shown clipped.";
  };
  taskControls.classList.toggle("large", large);
  let gamutEl;
  if (prefs.picker === "wheel") {
    taskControls.innerHTML = `
      <div class="wheelwrap"></div>
      <div class="wheelside">
        <span class="note">Drag the ring for hue and inside the triangle for saturation and brightness.
          Hold <kbd>Shift</kbd> while dragging for finer steps. Arrow keys nudge hue and brightness; <kbd>Shift</kbd>+up/down nudges saturation.</span>
        <span id="gamut" class="note"></span>
        <button id="mDone" type="button">Done (Enter)</button>
      </div>`;
    gamutEl = document.getElementById("gamut");
    const start = lchToRgb(spec.start_lch[0], spec.start_lch[1], spec.start_lch[2]).rgb;
    const picker = makeWheelPicker(taskControls.querySelector(".wheelwrap"), start, large ? 440 : 300,
      (rgb) => { matchRgb = rgb; draw(); });
    matchRgb = picker.rgb();
    setTimeout(() => picker.canvas.focus(), 0);
  } else {
    const lch = spec.start_lch.slice();
    taskControls.innerHTML = `
      <label>Lightness <input id="mL" type="range" min="0" max="100" step="0.1"></label>
      <label>Chroma <input id="mC" type="range" min="0" max="60" step="0.1"></label>
      <label>Hue <input id="mH" type="range" min="0" max="360" step="0.2"></label>
      <span id="gamut" class="note"></span>
      <button id="mDone" type="button">Done (Enter)</button>`;
    gamutEl = document.getElementById("gamut");
    const fromLch = () => { ({ rgb: matchRgb, inGamut } = lchToRgb(lch[0], lch[1], lch[2])); };
    const inputs = ["mL", "mC", "mH"].map((id) => document.getElementById(id));
    inputs.forEach((el, i) => { el.value = lch[i]; el.oninput = () => { lch[i] = parseFloat(el.value); fromLch(); draw(); }; });
    fromLch();
  }
  focusLost = !document.hasFocus();
  body.classList.add("responding");
  taskControls.hidden = false;
  promptEl.textContent = "Adjust the right patch until it matches the centre of the left square.";
  draw();
  const { response, rt } = await withTimeout(spec.timeout_ms, (finish) => {
    const done = () => {
      const capture = { target: readPixel(tx + P / 2, ty + P / 2), match: readPixel(mx + P / 2, ty + P / 2) };
      if (spec.surround_rgb) capture.surround = readPixel(4, 4);
      finish({ rgb: matchRgb.slice(), picker: prefs.picker, capture });
    };
    document.getElementById("mDone").onclick = done;
    const onKey = (e) => { if (e.key === "Enter") { e.preventDefault(); done(); } };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });
  taskControls.hidden = true;
  taskControls.innerHTML = "";
  body.classList.remove("responding");
  promptEl.textContent = "";
  const capture = response ? response.capture : {};
  const result = await report(spec, response ? { rgb: response.rgb, picker: response.picker } : null, rt, {}, capture);
  if (result.feedback) {
    tRect(mx, ty, P / 2, P, spec.target_rgb);  // left half of the match shows the target
    await flashFeedback(result.feedback.grade || gradeOf(result.feedback.error_de00, 3, 6), spec.feedback_ms);
  } else if (response === null) await flashFeedback("miss", spec.feedback_ms);
  tClear();
  await sleep(300);
}

// ---- 2. delayed estimation of hue
async function runDelayed(spec) {
  const W = 480, c = W / 2, ringR = 110, wheelR = 200, wheelW = 28, P = spec.patch_px;
  sizeTaskCanvas(W, W);
  const pos = (p) => {
    const a = (Math.PI / 4) + (p * 2 * Math.PI) / spec.positions;
    return [c + ringR * Math.cos(a) - P / 2, c - ringR * Math.sin(a) - P / 2];
  };
  const fixation = () => { tRect(c - 3, c - 3, 6, 6, [30, 30, 30]); };
  const items = () => {
    tClear(); fixation();
    for (const it of spec.items) { const [x, y] = pos(it.position); tRect(x, y, P, P, it.rgb); }
  };
  focusLost = !document.hasFocus();
  promptEl.textContent = "";
  tClear(); fixation();
  await sleep(500);
  let captured = null;
  const durations = await taskPhases([
    { name: "target", ms: spec.target_ms, draw: () => {
      items();
      captured = {};
      spec.items.forEach((it, i) => { const [x, y] = pos(it.position); captured[`item${i}`] = readPixel(x + P / 2, y + P / 2); });
    } },
    { name: "delay", ms: spec.delay_ms, draw: () => { tClear(); fixation(); } },
  ]);
  // Response screen: cue outline at the tested position, rotated hue wheel.
  tClear(); fixation();
  const [cx, cy] = pos(spec.cue_position);
  tctx.strokeStyle = "rgb(20, 20, 20)"; tctx.lineWidth = 3; tctx.strokeRect(cx, cy, P, P);
  const [wl, wc] = spec.wheel_lch;
  for (let d = 0; d < 360; d += 1) {
    const a0 = (-(d + spec.wheel_rotation_deg) * Math.PI) / 180;
    const a1 = (-(d + 1.2 + spec.wheel_rotation_deg) * Math.PI) / 180;
    tctx.beginPath();
    tctx.arc(c, c, wheelR, a1, a0);
    tctx.arc(c, c, wheelR - wheelW, a0, a1, true);
    tctx.closePath();
    tctx.fillStyle = css(lchToRgb(wl, wc, d).rgb);
    tctx.fill();
  }
  promptEl.textContent = "Click the colour that was in the outlined place.";
  body.classList.add("responding");
  const { response, rt } = await withTimeout(spec.timeout_ms, (finish) => {
    const onClick = (e) => {
      const [x, y] = canvasPoint(e);
      const r = Math.hypot(x - c, y - c);
      if (r < wheelR - wheelW - 20 || r > wheelR + 20) return;
      const screenDeg = (Math.atan2(c - y, x - c) * 180) / Math.PI;
      finish({ hue_deg: (((screenDeg - spec.wheel_rotation_deg) % 360) + 360) % 360 });
    };
    taskCanvas.addEventListener("click", onClick);
    return () => taskCanvas.removeEventListener("click", onClick);
  });
  body.classList.remove("responding");
  promptEl.textContent = "";
  const result = await report(spec, response, rt, durations, captured || {});
  if (result.feedback) {
    // Show the answer in place, without text: the cued square fills with the
    // colour it had; on the wheel a dark notch and a large dot in the true
    // colour mark where the answer lay, a small white-rimmed dot in the picked
    // colour marks the click, and an arc between them in the grade's colour
    // (as the edge frame) shows how far off it was.
    const fb = result.feedback;
    const grade = fb.grade || gradeOf(Math.abs(fb.error_deg), 20, 40);
    const cued = spec.items.find((it) => it.position === spec.cue_position);
    if (cued) {
      tRect(cx, cy, P, P, cued.rgb);
      tctx.strokeStyle = "rgb(20, 20, 20)"; tctx.lineWidth = 3; tctx.strokeRect(cx, cy, P, P);
    }
    // Hue -> canvas angle (canvas y points down, hence the minus sign).
    const ang = (hue) => (-(hue + spec.wheel_rotation_deg) * Math.PI) / 180;
    const at = (hue, r) => [c + r * Math.cos(ang(hue)), c + r * Math.sin(ang(hue))];
    const line = (hue, r0, r1, rgb, width) => {
      const [x0, y0] = at(hue, r0), [x1, y1] = at(hue, r1);
      tctx.strokeStyle = css(rgb); tctx.lineWidth = width; tctx.lineCap = "butt";
      tctx.beginPath(); tctx.moveTo(x0, y0); tctx.lineTo(x1, y1); tctx.stroke();
    };
    const dot = (hue, r, radius, fill, rim, rimW) => {
      const [x, y] = at(hue, r);
      tctx.beginPath(); tctx.arc(x, y, radius, 0, 2 * Math.PI);
      tctx.fillStyle = css(fill); tctx.fill();
      tctx.strokeStyle = css(rim); tctx.lineWidth = rimW; tctx.stroke();
    };
    const target = typeof fb.target_hue === "number" ? fb.target_hue : null;
    const inner = wheelR - wheelW;
    if (response && target !== null) {
      const err = ((((response.hue_deg - target) % 360) + 540) % 360) - 180;
      if (Math.abs(err) >= 1) {
        // The short way round from the answer to the click, just inside the wheel.
        tctx.strokeStyle = css(GRADE_RGB[grade] || GRADE_RGB.bad); tctx.lineWidth = 6; tctx.lineCap = "round";
        tctx.beginPath(); tctx.arc(c, c, inner - 9, ang(target), ang(target + err), err > 0); tctx.stroke();
        tctx.lineCap = "butt";
      }
    }
    if (response) {
      line(response.hue_deg, inner, wheelR, [240, 240, 240], 2);
      dot(response.hue_deg, inner - 9, 7, lchToRgb(wl, wc, response.hue_deg).rgb, [240, 240, 240], 2);
    }
    if (target !== null) {
      line(target, inner - 2, wheelR + 2, [20, 20, 20], 5);
      dot(target, wheelR + 17, 12, lchToRgb(wl, wc, target).rgb, [20, 20, 20], 3);
    }
    await flashFeedback(grade, spec.feedback_ms);
  } else if (response === null) await flashFeedback("miss", spec.feedback_ms);
  tClear();
  await sleep(300);
}

// ---- 3. speeded odd-one-out
async function runSpeeded(spec) {
  const P = spec.patch_px, gap = 24, W = 2 * P + gap;
  sizeTaskCanvas(W, W);
  const xy = (i) => [(i % 2) * (P + gap), Math.floor(i / 2) * (P + gap)];
  const mask = () => {
    tClear();
    for (let i = 0; i < 4; i++) {
      const [x, y] = xy(i);
      for (let yy = 0; yy < P; yy += 8) for (let xx = 0; xx < P; xx += 8) {
        const g = ((xx + yy) / 8) % 2 ? 100 : 138;
        tRect(x + xx, y + yy, 8, 8, [g, g, g]);
      }
    }
  };
  focusLost = !document.hasFocus();
  promptEl.textContent = "";
  tClear(); tRect(W / 2 - 3, W / 2 - 3, 6, 6, [30, 30, 30]);
  await sleep(500);
  let captured = {};
  const durations = await taskPhases([
    { name: "stimulus", ms: spec.duration_ms, draw: () => {
      tClear();
      spec.patches.forEach((rgb, i) => { const [x, y] = xy(i); tRect(x, y, P, P, rgb); captured[`patch${i}`] = readPixel(x + P / 2, y + P / 2); });
    } },
    { name: "mask", ms: spec.mask_ms, draw: mask },
  ]);
  // Response screen: numbered outlines in the four places (1 2 on top, 3 4 below).
  tClear();
  tctx.strokeStyle = "rgb(60, 60, 60)"; tctx.lineWidth = 2;
  tctx.fillStyle = "rgb(40, 40, 40)";
  tctx.font = `${Math.round(P * 0.4)}px system-ui, sans-serif`;
  tctx.textAlign = "center"; tctx.textBaseline = "middle";
  for (let i = 0; i < 4; i++) {
    const [x, y] = xy(i);
    tctx.strokeRect(x + 1, y + 1, P - 2, P - 2);
    tctx.fillText(String(i + 1), x + P / 2, y + P / 2);
  }
  const t0 = performance.now();
  promptEl.textContent = "Which one was different? Press its number or click it.";
  body.classList.add("responding");
  const { response } = await withTimeout(spec.timeout_ms, (finish) => {
    const onKey = (e) => { if (["1", "2", "3", "4"].includes(e.key)) finish({ position: Number(e.key) }); };
    const onClick = (e) => {
      const [x, y] = canvasPoint(e);
      finish({ position: 1 + (x > W / 2 ? 1 : 0) + (y > W / 2 ? 2 : 0) });
    };
    window.addEventListener("keydown", onKey);
    taskCanvas.addEventListener("click", onClick);
    return () => { window.removeEventListener("keydown", onKey); taskCanvas.removeEventListener("click", onClick); };
  });
  // RT from the end of the mask (the response window the server checks).
  const rt = response ? performance.now() - t0 : null;
  body.classList.remove("responding");
  promptEl.textContent = "";
  const result = await report(spec, response, rt, durations, captured);
  if (result.feedback) {
    const odd = result.feedback.odd_position;
    if (odd) {  // thick outline on the place that held the odd one
      const [x, y] = xy(odd - 1);
      tctx.strokeStyle = "rgb(20, 20, 20)"; tctx.lineWidth = 6;
      tctx.strokeRect(x + 3, y + 3, P - 6, P - 6);
    }
    await flashFeedback(result.feedback.correct ? "good" : "bad", spec.feedback_ms);
  } else if (response === null) await flashFeedback("miss", spec.feedback_ms);
  await sleep(300);
}

const TASK_TITLES = {
  matching: "Colour matching: adjust the right patch to match the left one. Take your time.",
  delayed: "Colour memory: remember the colours, then click the one that was in the outlined place.",
  speeded: "Quick search: four patches flash briefly; then press the number of the one that differed, or click its place.\n"
    + "1 = top left, 2 = top right, 3 = bottom left, 4 = bottom right.",
};
let lastTask = null;

// Self-paced screen between tasks: what comes next, time so far and left.
async function taskIntro(task) {
  const details = await summaryText(false);
  body.classList.add("responding");
  promptEl.textContent = `${TASK_TITLES[task]}\n\n${details}\n\nPress Space or click to start.`;
  await new Promise((resolve) => {
    const go = (e) => {
      if (e.type === "keydown" && e.key !== " ") return;
      window.removeEventListener("keydown", go);
      promptEl.removeEventListener("click", go);
      resolve();
    };
    window.addEventListener("keydown", go);
    promptEl.addEventListener("click", go);
  });
  body.classList.remove("responding");
  promptEl.textContent = "";
}

async function runTaskTrial(spec) {
  canvas.hidden = true;
  taskCanvas.hidden = false;
  if (spec.task !== lastTask) {
    lastTask = spec.task;
    tClear();
    await taskIntro(spec.task);
  }
  if (spec.task === "matching") await runMatching(spec);
  else if (spec.task === "delayed") await runDelayed(spec);
  else if (spec.task === "speeded") await runSpeeded(spec);
  else throw new Error(`unknown task ${spec.task}`);
}

function showDiscriminationCanvas() {
  canvas.hidden = false;
  taskCanvas.hidden = true;
  taskControls.hidden = true;
  lastTask = null;
}
