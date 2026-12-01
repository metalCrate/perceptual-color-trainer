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
const fbFrame = document.getElementById("fbframe");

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

// Interruptions are logged server-side so they can be interpreted later.
function clientEvent(kind, detail) {
  if (!sessionId) return;
  try {
    const blob = new Blob([JSON.stringify({ kind, detail: detail || {} })], { type: "application/json" });
    navigator.sendBeacon(`/api/session/${sessionId}/event`, blob);
  } catch (err) { /* logging must never break a trial */ }
}
window.addEventListener("blur", () => { focusLost = true; clientEvent("window_blur"); });
window.addEventListener("focus", () => clientEvent("window_focus"));
document.addEventListener("visibilitychange", () => {
  if (document.hidden) focusLost = true;
  clientEvent(document.hidden ? "page_hidden" : "page_visible");
});
window.addEventListener("pagehide", () => clientEvent("page_closing"));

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

// Colour-coded feedback instead of words. grade: "good" | "ok" | "bad" | "miss".
// The frame is lit for at most FEEDBACK_FLASH_MS, so the coloured edge does not
// linger long enough to adapt the eye; the rest of the feedback period, and the
// inter-trial interval after it, are neutral grey.
const FEEDBACK_FLASH_MS = 400;
async function flashFeedback(grade, ms) {
  const on = Math.min(ms, FEEDBACK_FLASH_MS);
  fbFrame.className = grade;
  await sleep(on);
  fbFrame.className = "";
  if (ms > on) await sleep(ms - on);
}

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
      if (e.key === "1" || e.key === "ArrowLeft") finish(1);
      else if (e.key === "2" || e.key === "ArrowRight") finish(2);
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
  promptEl.textContent = "Which interval differed? 1 / \u2190 or 2 / \u2192";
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
    await flashFeedback(result.feedback ? "good" : "bad", T.feedback);
  } else if (response === null) {
    await flashFeedback("miss", T.feedback);
  }
  await sleep(T.inter_trial);
}

function applyFrame(spec) {
  const px = spec.frame_px || 0;
  const c = spec.frame_rgb || [0, 0, 0];
  canvas.style.outline = px ? `${px}px solid rgb(${c[0]}, ${c[1]}, ${c[2]})` : "none";
}

function deviceId() {
  try {
    let id = localStorage.getItem("ctrainer_device_id");
    if (!id) { id = crypto.randomUUID(); localStorage.setItem("ctrainer_device_id", id); }
    return id;
  } catch (err) { return null; }
}

function clientInfo() {
  return { device_id: deviceId(), user_agent: navigator.userAgent.slice(0, 400), dpr: window.devicePixelRatio || 1,
    screen: [screen.width, screen.height], frame_ms: frameMs };
}

// Drive one session until it is done, paused, or stopped.
async function loop(mode) {
  body.classList.add("running");
  for (;;) {
    if (stopRequested) {
      stopRequested = false;
      if (mode === "practice") {
        await api(`/api/session/${sessionId}/end`, {});
        finish("Practice stopped.");
      } else {
        await api(`/api/session/${sessionId}/pause`, {});
        finish("Paused. You can continue later today with the same button.");
      }
      return;
    }
    const spec = await api(`/api/session/${sessionId}/next`, {});
    setProgress(spec.progress);
    if (spec.type === "done") {
      const text = spec.reason === "completed" ? "Session complete. Thank you." : `Session ended (${spec.reason}).`;
      finish(text, await summaryText(true));
      return;
    }
    if (spec.type === "pause") {
      const text = spec.reason === "interrupted"
        ? "The session was interrupted. Everything up to the last answered trial is saved. Press Continue when ready."
        : `Part ${spec.part} finished. Take a break of at least a minute, then press Continue.` +
          " You can also stop here and continue later today.";
      finish(text, await summaryText(false));
      return;
    }
    setBackground(spec.background_rgb);
    if (spec.type === "task_trial") {
      await runTaskTrial(spec);
      continue;
    }
    showDiscriminationCanvas();
    applyFrame(spec);
    await runTrial(spec);
  }
}

async function begin(kind) {
  disableButtons(true);
  messageEl.textContent = "";
  statsEl.textContent = "";
  stopRequested = false;
  try {
    frameMs = await measureFrame();
    if (kind === "resume") {
      await api(`/api/session/${sessionId}/resume`, {});
      await loop(currentMode);
      return;
    }
    const payload = { mode: kind, client_info: clientInfo() };
    if (kind === "practice" && practiceTask.value) payload.task = practiceTask.value;
    const start = await api("/api/session/start", payload);
    sessionId = start.session_id;
    currentMode = kind;
    setBackground(start.background_rgb);
    await loop(kind);
  } catch (err) {
    finish(`Error: ${err.message}`);
  }
}

let currentMode = null;

function setProgress(p) {
  if (typeof p === "number") progressFill.style.width = `${Math.round(p * 1000) / 10}%`;
}

const fmtMin = (s) => (s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`);

// Time and progress always; performance only on training days (never per
// colour, never compared with earlier days, so measurement stays blind).
async function summaryText(final) {
  let s;
  try { s = await (await fetch(`/api/session/${sessionId}/summary`)).json(); } catch (err) { return ""; }
  if (!s || s.active_s === undefined) return "";
  const lines = [`Active time so far: ${fmtMin(s.active_s)} in ${s.parts} part${s.parts === 1 ? "" : "s"}.` +
    (final || s.estimated_left_s === null ? "" : ` About ${fmtMin(s.estimated_left_s)} left (${Math.round(s.progress * 100)}% done).`)];
  const p = s.performance || {};
  if (p.discrimination) lines.push(`Discrimination today: ${Math.round(p.discrimination.accuracy * 100)}% correct` +
    " (difficulty adapts to keep this near 80%).");
  if (p.matching) {
    const m = Object.entries(p.matching).map(([k, v]) => `${k} ${v.median_de00.toFixed(1)}`).join(", ");
    lines.push(`Matching today, median error in \u0394E00: ${m}.`);
  }
  if (p.delayed) {
    const d = Object.entries(p.delayed).map(([k, v]) => `${v.mean_abs_error_deg.toFixed(0)}\u00b0 with ${k.split("_").pop()} colour${k.endsWith("_1") ? "" : "s"}`).join(", ");
    lines.push(`Colour memory today, mean error: ${d}.`);
  }
  if (p.speeded) lines.push(`Quick search today: ${Math.round(p.speeded.accuracy * 100)}% correct` +
    (p.speeded.duration_threshold_ms ? `, display time ${Math.round(p.speeded.duration_threshold_ms)} ms.` : "."));
  return lines.join("\n");
}

function finish(text, details) {
  body.classList.remove("running", "responding");
  if (typeof showDiscriminationCanvas === "function") showDiscriminationCanvas();
  respondEl.hidden = true;
  fbFrame.className = "";
  clearCanvas();
  promptEl.textContent = "";
  messageEl.textContent = text;
  statsEl.textContent = details || "";
  refreshToday();
}

function disableButtons(v) {
  startBtn.disabled = v;
  practiceBtn.disabled = v;
  practiceTask.disabled = v;
}

const practiceBtn = document.getElementById("practice");
const statsEl = document.getElementById("stats");
const progressFill = document.getElementById("progressfill");
const practiceTask = document.getElementById("practicetask");
const todayEl = document.getElementById("today");

// What can be done today. The server never says which colours or roles.
async function refreshToday() {
  let t;
  try {
    t = await (await fetch("/api/today")).json();
  } catch (err) {
    todayEl.textContent = "Server not reachable.";
    return;
  }
  disableButtons(false);
  startBtn.hidden = false;
  startBtn.onclick = () => begin("registered");
  if (t.state === "ready") {
    const label = { baseline: "baseline measurement", training: "training", checkpoint: "checkpoint measurement" }[t.phase];
    if (t.topup) {
      todayEl.textContent = `Day ${t.day}: today's session is done, but a task measurement ended without a result.` +
        " A short extra session finishes it (a few minutes).";
      startBtn.textContent = "Finish the measurement";
    } else {
      todayEl.textContent = `Day ${t.day}: today's session is ${label}.`;
      startBtn.textContent = "Start today's session";
    }
  } else if (t.state === "paused" || t.state === "running") {
    sessionId = t.session_id;
    currentMode = t.mode === "practice" ? "practice" : "registered";
    todayEl.textContent = `A session is in progress (part ${t.part}).` +
      (t.resume_in_s > 0 ? ` You can continue in ${t.resume_in_s} s.` : "");
    startBtn.textContent = "Continue";
    startBtn.onclick = () => begin("resume");
    practiceBtn.disabled = true;
    if (t.resume_in_s > 0) {
      startBtn.disabled = true;
      setTimeout(refreshToday, t.resume_in_s * 1000 + 500);
    }
  } else {
    startBtn.hidden = true;
    todayEl.textContent = {
      done_today: "Today's session is done. Come back tomorrow.",
      complete: "The experiment is complete.",
      no_assignment: "The experiment is not set up on this device yet. If it runs on another computer, set up" +
        " sync below. Practice is available.",
      elsewhere: `Today's session is running on ${t.device}. Finish it there; one session per day.`,
    }[t.state] || t.state;
  }
  if (t.device_note) todayEl.textContent += ` ${t.device_note}`;
}

practiceBtn.addEventListener("click", () => begin("practice"));

window.addEventListener("keydown", (e) => { if (e.key === "Escape") stopRequested = true; });
refreshToday();

(async () => {
  const f = await measureFrame();
  envEl.textContent = `Display: ${Math.round(1000 / f)} Hz, pixel ratio ${window.devicePixelRatio || 1}.` +
    " For a real session, use browser zoom 100% and turn off night-light or colour filters.";
})();


// ---- devices and sync
const syncName = document.getElementById("syncname");
const syncFolder = document.getElementById("syncfolder");
const syncStatus = document.getElementById("syncstatus");

function showSync(s) {
  if (!s) return;
  if (document.activeElement !== syncName) syncName.value = s.device || "";
  if (document.activeElement !== syncFolder) syncFolder.value = s.folder || "";
  const lines = [];
  lines.push(s.folder ? (s.folder_ok ? "Sync folder reachable." : "Sync folder NOT reachable.") : "No sync folder set.");
  for (const d of s.devices || []) {
    lines.push(`${d.device}${d.this_device ? " (this device)" : ""}: ${d.sessions} session(s), last ${d.last_session_date || "-"}`);
  }
  for (const r of s.reports || []) if (!r.ok) lines.push(`Not merged: ${r.file || ""} ${r.error}`);
  for (const f of s.flags || []) lines.push(`Flag: ${f}`);
  if (s.last_error) lines.push(`Last problem: ${s.last_error}`);
  if (s.last_import_at) lines.push(`Last merged: ${new Date(s.last_import_at).toLocaleString()}`);
  syncStatus.textContent = lines.join("\n");
}

async function syncCall(path, payload) {
  syncStatus.textContent = "Working...";
  try {
    const res = await fetch(path, payload === undefined ? { method: "POST" } : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    showSync(data);
  } catch (err) {
    syncStatus.textContent = `Error: ${err.message}`;
  }
  refreshToday();
}

document.getElementById("syncsave").onclick = () =>
  syncCall("/api/sync/config", { folder: syncFolder.value, device: syncName.value });
document.getElementById("syncnow").onclick = () => syncCall("/api/sync/now");
document.getElementById("syncupload").onchange = async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  syncStatus.textContent = "Importing...";
  try {
    const res = await fetch("/api/sync/upload", { method: "POST", body: file,
      headers: { "Content-Type": "application/octet-stream" } });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    syncStatus.textContent = `Merged data from ${data.device}.`;
    const s = await (await fetch("/api/sync")).json();
    showSync(s);
  } catch (err) {
    syncStatus.textContent = `Import refused: ${err.message}`;
  }
  e.target.value = "";
  refreshToday();
};
document.getElementById("syncpanel").addEventListener("toggle", async (e) => {
  if (e.target.open) showSync(await (await fetch("/api/sync")).json());
});