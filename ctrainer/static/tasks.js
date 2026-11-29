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

async function showFeedback(text, ms) {
  promptEl.textContent = text;
  await sleep(ms);
  promptEl.textContent = "";
}

// ---- 1. matching by adjustment
async function runMatching(spec) {
  const S = spec.surround_px, P = spec.patch_px, gap = 48;
  sizeTaskCanvas(2 * S + gap, S);
  const tx = (S - P) / 2, ty = (S - P) / 2, mx = S + gap + (S - P) / 2;
  const lch = spec.start_lch.slice();
  let matchRgb = null;
  const draw = () => {
    tClear();
    if (spec.surround_rgb) tRect(0, 0, S, S, spec.surround_rgb);
    else frameRect(tx, ty, P, P);
    tRect(tx, ty, P, P, spec.target_rgb);
    frameRect(mx, ty, P, P);
    const { rgb, inGamut } = lchToRgb(lch[0], lch[1], lch[2]);
    matchRgb = rgb;
    tRect(mx, ty, P, P, rgb);
    gamutEl.textContent = inGamut ? "" : "Outside the display range: shown clipped.";
  };
  taskControls.innerHTML = `
    <label>Lightness <input id="mL" type="range" min="0" max="100" step="0.5"></label>
    <label>Chroma <input id="mC" type="range" min="0" max="60" step="0.5"></label>
    <label>Hue <input id="mH" type="range" min="0" max="360" step="1"></label>
    <span id="gamut" class="note"></span>
    <button id="mDone" type="button">Done (Enter)</button>`;
  const gamutEl = document.getElementById("gamut");
  const inputs = ["mL", "mC", "mH"].map((id) => document.getElementById(id));
  inputs.forEach((el, i) => { el.value = lch[i]; el.oninput = () => { lch[i] = parseFloat(el.value); draw(); }; });
  focusLost = !document.hasFocus();
  body.classList.add("responding");
  taskControls.hidden = false;
  promptEl.textContent = "Adjust the right patch until it matches the centre of the left square.";
  draw();
  const { response, rt } = await withTimeout(spec.timeout_ms, (finish) => {
    const done = () => {
      const capture = { target: readPixel(tx + P / 2, ty + P / 2), match: readPixel(mx + P / 2, ty + P / 2) };
      if (spec.surround_rgb) capture.surround = readPixel(4, 4);
      finish({ rgb: matchRgb.slice(), capture });
    };
    document.getElementById("mDone").onclick = done;
    const onKey = (e) => { if (e.key === "Enter") done(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });
  taskControls.hidden = true;
  body.classList.remove("responding");
  promptEl.textContent = "";
  const capture = response ? response.capture : {};
  const result = await report(spec, response ? { rgb: response.rgb } : null, rt, {}, capture);
  if (result.feedback) {
    tRect(mx, ty, P / 2, P, spec.target_rgb);  // left half of the match shows the target
    await showFeedback(`Error ${result.feedback.error_de00} ΔE00 (left half of the right patch now shows the target).`,
      spec.feedback_ms);
  } else if (response === null) await showFeedback("Time is up", spec.feedback_ms);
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
    const e = result.feedback.error_deg;
    await showFeedback(`Off by ${Math.abs(e)}°`, spec.feedback_ms);
  } else if (response === null) await showFeedback("Time is up", spec.feedback_ms);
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
  tClear();
  const t0 = performance.now();
  promptEl.textContent = "Which one was different? 1 2 / 3 4";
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
  if (result.feedback) await showFeedback(result.feedback.correct ? "Correct" : "Incorrect", spec.feedback_ms);
  else if (response === null) await showFeedback("Too slow", spec.feedback_ms);
  await sleep(300);
}

const TASK_TITLES = {
  matching: "Colour matching: adjust the right patch to match the left one. Take your time.",
  delayed: "Colour memory: remember the colours, then click the one that was in the outlined place.",
  speeded: "Quick search: four patches flash briefly; press 1-4 for the one that differs.",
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
