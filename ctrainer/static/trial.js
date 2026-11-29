"use strict";
// Sequential-reference 2IFC presentation.
// The server decides everything about the stimulus. This page only draws the
// bytes it is given, times the phases with requestAnimationFrame, reads back
// exactly what was drawn, and reports it.

const PATCH = 256;
const TILE = 16;

const body = document.body;
const canvas = document.getElementById("canvas");
const ctx = canvas.getContext("2d", { alpha: false, colorSpace: "srgb", willReadFrequently: true });
const promptEl = document.getElementById("prompt");
const messageEl = document.getElementById("message");
const startBtn = document.getElementById("start");
const respondEl = document.getElementById("respond");
const envEl = document.getElementById("env");

let sessionId = null;
let bg = [119, 119, 119];
let stopRequested = false;
let focusLost = false;
let frameMs = null;

// One device pixel per canvas pixel: no browser resampling of the dither.
function sizeCanvas() {
  const dpr = window.devicePixelRatio || 1;
  canvas.style.width = `${PATCH / dpr}px`;
  canvas.style.height = `${PATCH / dpr}px`;
}
sizeCanvas();
clearCanvas();
window.addEventListener("resize", sizeCanvas);

window.addEventListener("blur", () => { focusLost = true; });
document.addEventListener("visibilitychange", () => { if (document.hidden) focusLost = true; });

function setBackground(rgb) {
  bg = rgb;
  const css = `rgb(${rgb[0]}, ${rgb[1]}, ${rgb[2]})`;
  document.documentElement.style.setProperty("--bg", css);
  clearCanvas();
}

function clearCanvas() {
  ctx.fillStyle = `rgb(${bg[0]}, ${bg[1]}, ${bg[2]})`;
  ctx.fillRect(0, 0, PATCH, PATCH);
}

function decodeTile(b64) {
  const bin = atob(b64);
  if (bin.length !== TILE * TILE * 3) throw new Error("bad tile length");
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

// Repeat the 16x16 tile exactly across the 256x256 patch at phase (0, 0).
function patchImage(tile) {
  const img = ctx.createImageData(PATCH, PATCH);
  const d = img.data;
  for (let y = 0; y < PATCH; y++) {
    for (let x = 0; x < PATCH; x++) {
      const t = ((y % TILE) * TILE + (x % TILE)) * 3;
      const p = (y * PATCH + x) * 4;
      d[p] = tile[t]; d[p + 1] = tile[t + 1]; d[p + 2] = tile[t + 2]; d[p + 3] = 255;
    }
  }
  return img;
}

// Draw and immediately read back what the canvas now holds.
function drawPatch(img) {
  ctx.putImageData(img, 0, 0);
  return ctx.getImageData(0, 0, PATCH, PATCH).data.slice();
}

async function sha256RGB(rgba) {
  const rgb = new Uint8Array((rgba.length / 4) * 3);
  let alphaOk = true;
  for (let i = 0, j = 0; i < rgba.length; i += 4, j += 3) {
    rgb[j] = rgba[i]; rgb[j + 1] = rgba[i + 1]; rgb[j + 2] = rgba[i + 2];
    if (rgba[i + 3] !== 255) alphaOk = false;
  }
  const digest = await crypto.subtle.digest("SHA-256", rgb);
  const hex = Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, "0")).join("");
  return { hex, alphaOk };
}

const nextFrame = () => new Promise((r) => requestAnimationFrame(r));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function measureFrame() {
  let last = await nextFrame();
  const deltas = [];
  for (let i = 0; i < 30; i++) {
    const t = await nextFrame();
    deltas.push(t - last);
    last = t;
  }
  deltas.sort((a, b) => a - b);
  return deltas[Math.floor(deltas.length / 2)];
}

// Run phases frame by frame. Each phase is drawn on a frame; its measured
// duration is the time until the next phase's frame.
async function runPhases(phases) {
  const onsets = [];
  const captures = {};
  let t = await nextFrame();
  for (const ph of phases) {
    if (ph.img) captures[ph.name] = drawPatch(ph.img); else clearCanvas();
    onsets.push(t);
    const due = t + ph.ms - (frameMs || 16.7) / 2;
    while (t < due) t = await nextFrame();
  }
  clearCanvas();
  const durations = {};
  for (let i = 0; i < phases.length; i++) {
    durations[phases[i].name] = (i + 1 < onsets.length ? onsets[i + 1] : t) - onsets[i];
  }
  return { durations, captures, endedAt: t };
}

function waitForResponse(windowMs) {
  return new Promise((resolve) => {
    const t0 = performance.now();
    let done = false;
    const finish = (value) => {
      if (done) return;
      done = true;
      window.removeEventListener("keydown", onKey);
      respondEl.hidden = true;
      body.classList.remove("responding");
      clearTimeout(timer);
      resolve({ response: value, rt: value === null ? null : performance.now() - t0 });
    };
    const onKey = (e) => {
      if (e.key === "1") finish(1);
      else if (e.key === "2") finish(2);
    };
    window.addEventListener("keydown", onKey);
    document.getElementById("r1").onclick = () => finish(1);
    document.getElementById("r2").onclick = () => finish(2);
    respondEl.hidden = false;
    body.classList.add("responding");
    const timer = setTimeout(() => finish(null), windowMs);
  });
}

async function api(path, payload) {
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      const res = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {}),
      });
      const data = await res.json();
      if (!res.ok) throw Object.assign(new Error(data.detail || res.statusText), { fatal: true });
      return data;
    } catch (err) {
      if (err.fatal || attempt === 4) throw err;
      await sleep(500 * (attempt + 1)); // same body again: the server is idempotent
    }
  }
}

async function runTrial(spec) {
  const T = spec.timing_ms;
  const ref = patchImage(decodeTile(spec.reference_tile_b64));
  const i1 = patchImage(decodeTile(spec.interval_1_tile_b64));
  const i2 = patchImage(decodeTile(spec.interval_2_tile_b64));
  focusLost = !document.hasFocus();
  promptEl.textContent = "";
  const { durations, captures } = await runPhases([
    { name: "reference", ms: T.reference, img: ref },
    { name: "blank_after_reference", ms: T.blank_after_reference },
    { name: "interval_1", ms: T.interval_1, img: i1 },
    { name: "isi", ms: T.isi },
    { name: "interval_2", ms: T.interval_2, img: i2 },
  ]);
  promptEl.textContent = "Which interval differed? Press 1 or 2.";
  const { response, rt } = await waitForResponse(T.response_window);
  promptEl.textContent = "";

  const capture = { alpha_ok: true };
  for (const name of ["reference", "interval_1", "interval_2"]) {
    const { hex, alphaOk } = await sha256RGB(captures[name]);
    capture[name] = hex;
    capture.alpha_ok = capture.alpha_ok && alphaOk;
  }
  const result = await api(`/api/trial/${spec.trial_id}/response`, {
    response, rt_ms: rt, durations_ms: durations, capture,
    focus_lost: focusLost, frame_ms: frameMs,
    user_agent: navigator.userAgent.slice(0, 400), dpr: window.devicePixelRatio || 1,
  });

  if (result.feedback !== null && result.feedback !== undefined) {
    promptEl.textContent = result.feedback ? "Correct" : "Incorrect";
    await sleep(T.feedback);
    promptEl.textContent = "";
  } else if (response === null) {
    promptEl.textContent = "Too slow";
    await sleep(T.feedback);
    promptEl.textContent = "";
  }
  await sleep(T.inter_trial);
}

async function runSession() {
  startBtn.disabled = true;
  messageEl.textContent = "";
  stopRequested = false;
  try {
    frameMs = await measureFrame();
    const start = await api("/api/practice/start", {
      client_info: { user_agent: navigator.userAgent.slice(0, 400), dpr: window.devicePixelRatio || 1,
        screen: [screen.width, screen.height], frame_ms: frameMs },
    });
    sessionId = start.session_id;
    setBackground(start.background_rgb);
    body.classList.add("running");
    for (;;) {
      if (stopRequested) {
        await api(`/api/session/${sessionId}/end`, {});
        finish("Stopped. You can close this page.");
        return;
      }
      const spec = await api(`/api/session/${sessionId}/next`, {});
      if (spec.type === "done") {
        finish(spec.reason === "completed" ? "Done. Thank you." : `Session ended (${spec.reason}).`);
        return;
      }
      await runTrial(spec);
    }
  } catch (err) {
    finish(`Error: ${err.message}`);
  }
}

function finish(text) {
  body.classList.remove("running", "responding");
  respondEl.hidden = true;
  clearCanvas();
  promptEl.textContent = "";
  messageEl.textContent = text;
  startBtn.disabled = false;
}

window.addEventListener("keydown", (e) => { if (e.key === "Escape") stopRequested = true; });
startBtn.addEventListener("click", runSession);

(async () => {
  const f = await measureFrame();
  envEl.textContent = `Display: ${Math.round(1000 / f)} Hz, pixel ratio ${window.devicePixelRatio || 1}.` +
    " For a real session, use browser zoom 100% and turn off night-light or colour filters.";
})();
