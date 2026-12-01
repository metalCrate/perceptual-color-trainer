// Results page: training progress (always) and measurements (after unblinding).
"use strict";

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const SERIES = () => [css("--s1"), css("--s2"), css("--s3"), css("--s4")];
const PHASE_NAME = { baseline: "Baseline", checkpoint14: "Day 14", checkpoint28: "Day 28" };
const PHASES = ["baseline", "checkpoint14", "checkpoint28"];
const charts = [];
const DE_TICKS = { tickvals: [0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8, 12], ticktext: ["0.5", "0.75", "1", "1.5", "2", "3", "4", "6", "8", "12"] };

function fmt(v, d = 2) { return v == null || Number.isNaN(v) ? "–" : Number(v).toFixed(d); }
function pct(v) { return v == null ? "–" : (v > 0 ? "+" : "") + v.toFixed(1) + "%"; }

function baseLayout(title, extra = {}) {
  const text = css("--text"), muted = css("--muted"), grid = css("--grid");
  const axis = { gridcolor: grid, zerolinecolor: grid, linecolor: css("--line"), tickfont: { color: muted },
                 title: { font: { color: muted, size: 12 } }, automargin: true };
  return {
    title: { text: title, x: 0, xanchor: "left", font: { size: 14, color: text } },
    paper_bgcolor: css("--surface"), plot_bgcolor: css("--surface"),
    font: { family: "system-ui, Segoe UI, sans-serif", color: text, size: 12 },
    margin: { l: 56, r: 16, t: 44, b: 48 },
    legend: { orientation: "h", y: -0.2, font: { color: text } },
    hovermode: "closest", hoverlabel: { font: { size: 12 } },
    ...extra,
    xaxis: { ...axis, ...(extra.xaxis || {}) },
    yaxis: { ...axis, ...(extra.yaxis || {}) },
  };
}

function plot(id, traces, layout) {
  const el = document.getElementById(id);
  if (!traces.length) {
    el.classList.add("empty");
    el.textContent = "No data yet.";
    return;
  }
  el.classList.remove("empty");
  el.textContent = "";
  Plotly.react(el, traces, layout, {
    responsive: true, displaylogo: false,
    modeBarButtonsToRemove: ["select2d", "lasso2d", "autoScale2d"],
    toImageButtonOptions: { format: "png", filename: id.replace(/^c-/, ""), scale: 2 },
  });
  if (!charts.includes(id)) charts.push(id);
}

function fitTrace(fit, name, color, xKey = "days") {
  if (!fit) return null;
  return { x: fit[xKey], y: fit.values, mode: "lines", name: `${name} trend (${pct(fit.pct_per_week)}/week)`,
           line: { color, width: 2, dash: "dash" }, hovertemplate: `${name} trend: %{y:.2f}<br>${pct(fit.pct_per_week)} per week, R² ${fmt(fit.r2)}<extra></extra>` };
}

function tiles(id, items) {
  document.getElementById(id).innerHTML = items.map(([k, v]) =>
    `<div class="tile"><div class="v">${v}</div><div class="k">${k}</div></div>`).join("");
}

// ------------------------------------------------------------ training
function renderTraining(d) {
  const col = SERIES();
  const sc = d.discrimination.staircases;
  const days = new Set(sc.flatMap((s) => s.days.map((x) => x.day)));
  const totalTrials = sc.reduce((a, s) => a + s.n_valid, 0);
  document.getElementById("subtitle").textContent = d.start_date
    ? `Study started ${d.start_date}.` : "The study has not started yet.";
  const tileList = [
    ["Training days", days.size],
    ["Discrimination training trials", totalTrials],
    ["Staircase level trend", d.discrimination.overall_fit ? pct(d.discrimination.overall_fit.pct_per_week) + "/week" : "–"],
    ["Current mean staircase level", sc.length ? fmt(Math.exp(sc.reduce((a, s) => a + Math.log(s.current_level), 0) / sc.length)) + " ΔE00" : "–"],
  ];

  plot("c-staircase", sc.map((s, i) => ({
    x: s.trials.map((t) => t.n), y: s.trials.map((t) => t.level), name: `Staircase ${s.label}`,
    mode: "lines", line: { color: col[i], width: 1.5, shape: "hv" },
    customdata: s.trials.map((t) => [t.day, t.correct ? "correct" : "wrong", t.reversal ? " · reversal" : ""]),
    hovertemplate: `Staircase ${s.label}<br>trial %{x} (day %{customdata[0]})<br>level %{y:.2f} ΔE00, %{customdata[1]}%{customdata[2]}<extra></extra>`,
  })), baseLayout("Training staircase level per trial (lower = finer discrimination)", {
    xaxis: { title: { text: "Training trial (per staircase)" } },
    yaxis: { title: { text: "Level (ΔE00)" }, type: "log", ...DE_TICKS }, hovermode: "x unified",
  }));

  const dayTraces = [];
  sc.forEach((s, i) => {
    dayTraces.push({
      x: s.days.map((x) => x.day), y: s.days.map((x) => x.gmean_level), name: `Staircase ${s.label}`,
      mode: "markers+lines", line: { color: col[i], width: 1 }, marker: { color: col[i], size: 8 },
      customdata: s.days.map((x) => [x.date, x.n, x.accuracy * 100, x.median_reversal]),
      hovertemplate: `Staircase ${s.label}, day %{x} (%{customdata[0]})<br>mean level %{y:.2f} ΔE00<br>%{customdata[1]} trials, %{customdata[2]:.0f}% correct<br>median reversal %{customdata[3]:.2f}<extra></extra>`,
    });
    const f = fitTrace(s.fit, s.label, col[i]);
    if (f) { f.showlegend = false; dayTraces.push(f); }
  });
  plot("c-staircase-days", dayTraces, baseLayout("Daily mean staircase level with trend fits", {
    xaxis: { title: { text: "Study day" }, dtick: 2 }, yaxis: { title: { text: "Geometric mean level (ΔE00)" }, type: "log", ...DE_TICKS },
  }));

  const acc = d.discrimination.overall_days;
  const accByDay = {};
  sc.forEach((s) => s.days.forEach((x) => { (accByDay[x.day] ||= []).push([x.accuracy, x.n]); }));
  const accDays = Object.keys(accByDay).map(Number).sort((a, b) => a - b);
  const accVals = accDays.map((k) => { const v = accByDay[k]; const n = v.reduce((a, x) => a + x[1], 0); return 100 * v.reduce((a, x) => a + x[0] * x[1], 0) / n; });
  plot("c-accuracy", acc.length ? [
    { x: accDays, y: accVals, mode: "markers+lines", name: "Correct", line: { color: col[0], width: 2 }, marker: { size: 8, color: col[0] },
      hovertemplate: "Day %{x}: %{y:.1f}% correct<extra></extra>" },
    { x: [accDays[0], accDays[accDays.length - 1]], y: [79.4, 79.4], mode: "lines", name: "Staircase target 79.4%",
      line: { color: css("--ref"), width: 1, dash: "dot" }, hoverinfo: "skip" },
  ] : [], baseLayout("Training accuracy per day (the staircase holds it near 79%)", {
    xaxis: { title: { text: "Study day" }, dtick: 2 }, yaxis: { title: { text: "% correct" }, range: [50, 100] },
  }));

  // Matching
  const m = d.matching;
  const mt = [];
  [["isolated", "Grey surround", col[0]], ["surround", "Coloured surround", col[1]]].forEach(([k, name, c]) => {
    const trials = m.trials.filter((t) => t.context === k);
    if (!trials.length) return;
    mt.push({ x: trials.map((t) => t.day + (Math.random() - 0.5) * 0.3), y: trials.map((t) => t.error_de00), mode: "markers",
              name: `${name} trials`, marker: { color: c, size: 5, opacity: 0.35 }, showlegend: false,
              customdata: trials.map((t) => [t.day, t.picker]),
              hovertemplate: `${name}, day %{customdata[0]}<br>error %{y:.2f} ΔE00 (%{customdata[1]})<extra></extra>` });
    mt.push({ x: m.days[k].map((x) => x.day), y: m.days[k].map((x) => x.median_de00), mode: "lines+markers", name,
              line: { color: c, width: 2 }, marker: { color: c, size: 8 },
              customdata: m.days[k].map((x) => [x.n, x.mean_de00]),
              hovertemplate: `${name}, day %{x}<br>median %{y:.2f} ΔE00, mean %{customdata[1]:.2f}<br>%{customdata[0]} trials<extra></extra>` });
    const f = fitTrace(m.fits[k], name, c);
    if (f) { f.showlegend = false; mt.push(f); }
  });
  plot("c-matching", mt, baseLayout("Matching error in training (dots: trials, line: daily median)", {
    xaxis: { title: { text: "Study day" }, dtick: 2 }, yaxis: { title: { text: "Error (ΔE00)" }, rangemode: "tozero" },
  }));

  // Delayed
  const dl = d.delayed.days;
  plot("c-delayed-err", dl.length ? [{
    x: dl.map((x) => x.day), y: dl.map((x) => x.mean_abs_error_deg), mode: "lines+markers", name: "Mean error",
    line: { color: col[0], width: 2 }, marker: { size: 8, color: col[0] },
    customdata: dl.map((x) => [x.n, x.mean_set_size, x.mean_delay_ms]),
    hovertemplate: "Day %{x}: %{y:.1f}° mean error<br>%{customdata[0]} trials, set size %{customdata[1]:.1f}, delay %{customdata[2]:.0f} ms<extra></extra>",
  }] : [], baseLayout("Colour memory: mean hue error per training day", {
    xaxis: { title: { text: "Study day" }, dtick: 2 }, yaxis: { title: { text: "Mean |error| (°)" }, rangemode: "tozero" },
  }));
  const dt = d.delayed.trials;
  plot("c-delayed-level", dt.length ? [{
    x: dt.map((t) => t.n), y: dt.map((t) => t.set_size), mode: "lines", name: "Set size",
    line: { color: col[2], width: 2, shape: "hv" }, customdata: dt.map((t) => [t.day, t.delay_ms]),
    hovertemplate: "Trial %{x} (day %{customdata[0]})<br>set size %{y}, delay %{customdata[1]} ms<extra></extra>",
  }] : [], baseLayout("Colour memory difficulty: items to remember (adapts every 6 trials)", {
    xaxis: { title: { text: "Training trial" } }, yaxis: { title: { text: "Set size" }, dtick: 1, rangemode: "tozero" },
  }));

  // Speeded
  const sp = d.speeded;
  const st = [];
  if (sp.days.length) {
    const y = sp.days.map((x) => x.threshold_ms || x.gmean_duration_ms);
    st.push({ x: sp.days.map((x) => x.day), y, mode: "lines+markers", name: "Daily threshold",
              line: { color: col[0], width: 2 }, marker: { color: col[0], size: 8 },
              customdata: sp.days.map((x) => [x.n, x.accuracy * 100, x.threshold_ms ? "threshold" : "mean display time (no threshold)"]),
              hovertemplate: "Day %{x}: %{y:.0f} ms (%{customdata[2]})<br>%{customdata[0]} trials, %{customdata[1]:.0f}% found<extra></extra>" });
    const f = fitTrace(sp.fit, "Search", col[0]);
    if (f) st.push(f);
  }
  plot("c-speeded", st, baseLayout("Quick search: display time needed to find the odd patch (lower = faster)", {
    xaxis: { title: { text: "Study day" }, dtick: 2 }, yaxis: { title: { text: "Display time (ms)" }, rangemode: "tozero" },
  }));
  const last = sp.days[sp.days.length - 1];
  if (last) tileList.push(["Latest search threshold", fmt(last.threshold_ms || last.gmean_duration_ms, 0) + " ms"]);
  tiles("train-tiles", tileList);
}

// --------------------------------------------------------- measurements
function renderMeasurements(d) {
  const col = SERIES();
  const roleCol = { training: col[0], holdout: col[1], unassigned: css("--ref") };
  const region = Object.fromEntries(d.regions.map((r) => [r.region, r]));
  const s = d.comparison.summary;
  tiles("measure-tiles", [
    ["Trained colours, Day 28 vs baseline", pct(s.training_checkpoint28)],
    ["Held-out colours, Day 28 vs baseline", pct(s.holdout_checkpoint28)],
    ["Trained colours, Day 14", pct(s.training_checkpoint14)],
    ["Transfer (held-out / trained gain)", s.transfer_checkpoint28 == null ? "–" : fmt(s.transfer_checkpoint28)],
  ]);

  // Pairs: slope chart Baseline -> Day 14 -> Day 28, coloured by role.
  const tr = [];
  const seen = {};
  d.pairs.forEach((p) => {
    ["training", "holdout"].forEach((role) => {
      const rid = p[role];
      const th = d.thresholds[rid] || {};
      const xs = PHASES.filter((ph) => th[ph] != null);
      tr.push({
        x: xs.map((ph) => PHASE_NAME[ph]), y: xs.map((ph) => th[ph]), mode: "lines+markers",
        name: role === "training" ? "Trained" : "Held out", legendgroup: role, showlegend: !seen[role],
        line: { color: roleCol[role], width: 2, dash: role === "holdout" ? "dash" : "solid" },
        marker: { color: roleCol[role], size: 9 },
        hovertemplate: `${rid} (${role === "training" ? "trained" : "held out"}, ${p.axis} pair with ${role === "training" ? p.holdout : p.training})<br>%{x}: %{y:.2f} ΔE00<extra></extra>`,
      });
      seen[role] = true;
    });
  });
  plot("c-pairs", tr, baseLayout("Thresholds of each matched pair (lower = better)", {
    yaxis: { title: { text: "Threshold (ΔE00, 79.4% correct)" }, type: "log", ...DE_TICKS },
  }));

  // Regions: thresholds with 95% intervals per phase.
  const order = d.regions.slice().sort((a, b) => ["training", "holdout", "unassigned"].indexOf(a.role) - ["training", "holdout", "unassigned"].indexOf(b.role) || a.region.localeCompare(b.region));
  const label = (r) => `${r.region} ${r.role === "training" ? "(T)" : r.role === "holdout" ? "(H)" : ""}`.trim();
  const rt = PHASES.map((ph, i) => {
    const runs = d.runs.filter((r) => r.phase === ph && r.threshold != null);
    const off = (i - 1) * 0.22 + 0;
    const xIdx = Object.fromEntries(order.map((r, k) => [r.region, k]));
    return {
      x: runs.map((r) => xIdx[r.region] + off + (r.rep > 1 ? 0.07 : 0)), y: runs.map((r) => r.threshold), mode: "markers",
      name: PHASE_NAME[ph], marker: { color: col[i], size: 8 },
      error_y: { type: "data", symmetric: false, array: runs.map((r) => r.ci95 ? r.ci95[1] - r.threshold : 0),
                 arrayminus: runs.map((r) => r.ci95 ? r.threshold - r.ci95[0] : 0), color: col[i], thickness: 1, width: 0 },
      customdata: runs.map((r) => [r.region, region[r.region].axis, region[r.region].role, r.rep, r.ci95 ? r.ci95[0] : null, r.ci95 ? r.ci95[1] : null, r.date]),
      hovertemplate: `%{customdata[0]} (%{customdata[1]}, %{customdata[2]}) ${PHASE_NAME[ph]} run %{customdata[3]}<br>%{y:.2f} ΔE00, 95% %{customdata[4]:.2f}–%{customdata[5]:.2f}<br>%{customdata[6]}<extra></extra>`,
    };
  }).filter((t) => t.x.length);
  plot("c-regions", rt, baseLayout("Psi thresholds by region with 95% intervals (T = trained, H = held out)", {
    xaxis: { tickvals: order.map((_, k) => k), ticktext: order.map(label), title: { text: "Region" } },
    yaxis: { title: { text: "Threshold (ΔE00)" }, type: "log", ...DE_TICKS },
  }));

  // Psi explorer.
  const sel = document.getElementById("psi-region");
  const withRuns = order.filter((r) => d.runs.some((x) => x.region === r.region && x.fit));
  sel.innerHTML = withRuns.map((r) => `<option value="${r.region}">${label(r)} · ${r.axis}</option>`).join("");
  const drawPsi = () => {
    const rid = sel.value;
    const t = [];
    d.runs.filter((r) => r.region === rid && r.fit).forEach((r) => {
      const c = col[PHASES.indexOf(r.phase)];
      const name = `${PHASE_NAME[r.phase]}${r.rep > 1 ? " (repeat)" : ""}`;
      t.push({ x: r.fit.x, y: r.fit.p.map((p) => p * 100), mode: "lines", name, line: { color: c, width: 2, dash: r.rep > 1 ? "dot" : "solid" },
               hovertemplate: `${name} fit: %{y:.1f}% at %{x:.2f} ΔE00<br>α ${fmt(r.fit.alpha)}, β ${fmt(r.fit.beta)}<extra></extra>`, legendgroup: name });
      t.push({ x: r.fit.data.map((p) => p.level), y: r.fit.data.map((p) => 100 * p.k / p.n), mode: "markers", name, showlegend: false, legendgroup: name,
               marker: { color: c, size: r.fit.data.map((p) => 5 + 3 * Math.sqrt(p.n)), opacity: 0.6, line: { color: css("--surface"), width: 1 } },
               customdata: r.fit.data.map((p) => [p.k, p.n]),
               hovertemplate: `${name}: %{customdata[0]}/%{customdata[1]} correct at %{x:.2f} ΔE00<extra></extra>` });
      if (r.threshold != null) {
        t.push({ x: [r.threshold], y: [79.4], mode: "markers", name, showlegend: false, legendgroup: name,
                 marker: { color: c, size: 12, symbol: "diamond", line: { color: css("--surface"), width: 2 } },
                 hovertemplate: `${name} threshold %{x:.2f} ΔE00 (95% ${fmt(r.ci95 && r.ci95[0])}–${fmt(r.ci95 && r.ci95[1])})<extra></extra>` });
      }
    });
    plot("c-psi", t, baseLayout(`Psychometric functions for ${rid} (dots: proportion correct, size = trials; ◆ threshold)`, {
      xaxis: { title: { text: "Difference (ΔE00)" }, type: "log", ...DE_TICKS }, yaxis: { title: { text: "% correct" }, range: [40, 102] },
    }));
  };
  sel.onchange = drawPsi;
  if (withRuns.length) drawPsi();

  // Task measurements.
  const tm = d.tasks || {};
  const bars = (id, title, ytitle, groups) => {
    const traces = PHASES.map((ph, i) => ({
      x: groups.map((g) => g[0]), y: groups.map((g) => g[1](tm[g[2]] && tm[g[2]][ph])), type: "bar", name: PHASE_NAME[ph],
      marker: { color: col[i], line: { color: css("--surface"), width: 2 } },
      hovertemplate: `%{x}, ${PHASE_NAME[ph]}: %{y:.2f}<extra></extra>`,
    })).filter((t) => t.y.some((v) => v != null));
    plot(id, traces, baseLayout(title, { barmode: "group", yaxis: { title: { text: ytitle }, rangemode: "tozero" } }));
  };
  const g = (path) => (r) => path.reduce((o, k) => (o == null ? null : o[k]), r);
  bars("c-m-matching", "Matching: median error", "ΔE00",
       [["Grey surround", g(["isolated", "median_de00"]), "matching"], ["Coloured surround", g(["surround", "median_de00"]), "matching"]]);
  bars("c-m-delayed", "Colour memory: mean error", "|error| (°)",
       [["1 item", g(["set_size_1", "mean_abs_error_deg"]), "delayed"], ["3 items", g(["set_size_3", "mean_abs_error_deg"]), "delayed"]]);
  bars("c-m-speeded", "Quick search: display time threshold", "ms",
       [["Threshold", g(["duration_threshold_ms"]), "speeded"]]);
}

// ---------------------------------------------------------------- shell
const state = { measureLoaded: false };

async function getJSON(url) {
  const r = await fetch(url);
  if (r.status === 423) return { locked: true };
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
}

function showTab(which) {
  const isT = which === "training";
  document.getElementById("tab-training").setAttribute("aria-selected", String(isT));
  document.getElementById("tab-measure").setAttribute("aria-selected", String(!isT));
  document.getElementById("view-training").hidden = !isT;
  document.getElementById("view-measure").hidden = isT;
  if (!isT && !state.measureLoaded) loadMeasurements();
  // Plotly sizes hidden charts at zero; resize the visible ones.
  charts.forEach((id) => { const el = document.getElementById(id); if (el.offsetParent) Plotly.Plots.resize(el); });
  try { localStorage.setItem("results-tab", which); } catch (e) { /* storage unavailable */ }
}

async function loadMeasurements() {
  state.measureLoaded = true;
  try {
    const d = await getJSON("/api/results/measurements");
    if (d.locked) { document.getElementById("locked").hidden = false; return; }
    document.getElementById("measure-content").hidden = false;
    renderMeasurements(d);
  } catch (e) { showError(e); }
}

function showError(e) {
  const el = document.getElementById("error");
  el.hidden = false;
  el.textContent = `Could not load results: ${e.message}`;
}

async function exportAll() {
  for (const id of charts) {
    const el = document.getElementById(id);
    if (!el.offsetParent) continue;
    await Plotly.downloadImage(el, { format: "png", filename: id.replace(/^c-/, ""), scale: 2, width: el.clientWidth, height: el.clientHeight });
  }
}

document.getElementById("tab-training").onclick = () => showTab("training");
document.getElementById("tab-measure").onclick = () => showTab("measure");
document.getElementById("export").onclick = exportAll;

(async () => {
  try {
    renderTraining(await getJSON("/api/results/training"));
    let tab = null;
    try { tab = localStorage.getItem("results-tab"); } catch (e) { /* ignore */ }
    if (tab === "measure") showTab("measure");
  } catch (e) { showError(e); }
})();
