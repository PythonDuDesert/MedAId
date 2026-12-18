"use strict";
// Dashboard. Needs common.js (api, $, parseUtc, initPage). Opened through the backend:
// http://<pc>:8000/ - the API is on the same origin and the session cookie is sent with it.

// Range (seconds) -> how often the charts reload (ms)
const RANGES = { 900: 5000, 3600: 5000, 21600: 15000, 86400: 30000, 604800: 60000 };
const LIVE_MS = 2000;     // "BPM actuel" + status (P5: <= 5 s)
const ONLINE_S = 15;      // last measure younger than this = bracelet online
const THRESH = { bpmLow: 40, bpmHigh: 150, acc: 2.5 };   // backend defaults (.env)
const MAX_TABLE_ROWS = 500;

const ALERT_TYPES = {
  acc: "Choc / chute",
  bpm_high: "BPM élevé",
  bpm_low: "BPM bas",
  device: "Signalée par le bracelet",
  ai: "Anomalie (IA)",
  spo2_low: "SpO2 bas",
  battery: "Batterie faible",
  signal: "Capteur mal placé",
};

const params = new URLSearchParams(location.search);
const state = {
  device: params.get("device") || localStorage.getItem("medaid.device") || "",
  range: RANGES[params.get("range")] ? Number(params.get("range")) : 3600,
  series: null,
  alerts: [],
};

// ---------- helpers ----------
const nf1 = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 1 });
const nf2 = new Intl.NumberFormat("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const nf0 = new Intl.NumberFormat("fr-FR");

const fmtTime = (ms, sec) =>
  new Date(ms).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", ...(sec && { second: "2-digit" }) });
const fmtDateTime = (ms) =>
  new Date(ms).toLocaleString("fr-FR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
const fmtTick = (ms) =>
  state.range > 86400
    ? new Date(ms).toLocaleString("fr-FR", { weekday: "short", hour: "2-digit", minute: "2-digit" })
    : fmtTime(ms);

function fmtAgo(ms) {
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 60) return `il y a ${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `il y a ${m} min`;
  const h = Math.round(m / 60);
  if (h < 48) return `il y a ${h} h`;
  return `le ${fmtDateTime(ms)}`;
}

function fmtAlertValue(a) {
  if (a.value == null) return "—";
  if (a.type === "acc") return `${nf2.format(a.value)} g`;
  if (a.type.startsWith("bpm")) return `${nf0.format(a.value)} BPM`;
  return nf1.format(a.value);
}

function tokens() {
  const cs = getComputedStyle(document.body);
  const v = (n) => cs.getPropertyValue(n).trim();
  return {
    surface: v("--surface-1"), text: v("--text-primary"), text2: v("--text-secondary"),
    grid: v("--grid"), axis: v("--axis"), border: v("--border"),
    series: v("--series-1"), wash: v("--series-1-wash"), critical: v("--critical"),
  };
}

// ---------- chart plugins ----------
const charts = [];
const shared = { x: null };   // time (ms) under the pointer, shared by all charts

// Threshold lines: dashed, secondary ink, named at the right end.
const refLinesPlugin = {
  id: "refLines",
  beforeDatasetsDraw(chart, _args, opts) {
    const lines = opts.lines || [];
    const { ctx, chartArea: a, scales: { y } } = chart;
    ctx.save();
    ctx.font = "11px system-ui, -apple-system, 'Segoe UI', sans-serif";
    for (const l of lines) {
      const py = Math.round(y.getPixelForValue(l.value)) + 0.5;
      if (py < a.top || py > a.bottom) continue;
      ctx.strokeStyle = opts.color;
      ctx.lineWidth = 1.5;
      ctx.setLineDash([6, 4]);
      ctx.beginPath(); ctx.moveTo(a.left, py); ctx.lineTo(a.right, py); ctx.stroke();
      ctx.setLineDash([]);
      const w = ctx.measureText(l.label).width;
      const ty = py - a.top > 16 ? py - 5 : py + 14;
      ctx.fillStyle = opts.surface;
      ctx.fillRect(a.right - w - 8, ty - 11, w + 8, 14);
      ctx.fillStyle = opts.color;
      ctx.textAlign = "right";
      ctx.fillText(l.label, a.right - 2, ty);
    }
    ctx.restore();
  },
};

// Crosshair snapped to the nearest point, mirrored on every chart (with its tooltip).
const crosshairPlugin = {
  id: "crosshair",
  afterEvent(chart, args) {
    const e = args.event;
    if (e.type === "mousemove" && args.inChartArea) {
      const els = chart.getElementsAtEventForMode(e, "nearest", { intersect: false, axis: "x" }, false);
      if (!els.length) return;
      const x = chart.data.datasets[els[0].datasetIndex].data[els[0].index].x;
      if (x === shared.x) return;
      shared.x = x;
    } else if (e.type === "mouseout" || e.type === "mousemove") {
      if (shared.x === null) return;
      shared.x = null;
    } else {
      return;
    }
    args.changed = true;
    syncOthers(chart);
  },
  afterDatasetsDraw(chart, _args, opts) {
    if (shared.x === null) return;
    const { ctx, chartArea: a, scales: { x } } = chart;
    const px = Math.round(x.getPixelForValue(shared.x)) + 0.5;
    if (px < a.left || px > a.right) return;
    ctx.save();
    ctx.strokeStyle = opts.color;
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(px, a.top); ctx.lineTo(px, a.bottom); ctx.stroke();
    ctx.restore();
  },
};

function syncOthers(source) {
  const maxGap = (state.series ? state.series.bucket_s : 1) * 1500;
  for (const c of charts) {
    if (c === source) continue;
    let best = -1, bestD = Infinity;
    if (shared.x !== null) {
      const data = c.data.datasets[0].data;
      for (let i = 0; i < data.length; i++) {
        if (data[i].y == null) continue;
        const d = Math.abs(data[i].x - shared.x);
        if (d < bestD) { bestD = d; best = i; }
      }
    }
    if (best >= 0 && bestD <= maxGap) {
      const el = c.getDatasetMeta(0).data[best];
      c.tooltip.setActiveElements([{ datasetIndex: 0, index: best }], { x: el.x, y: el.y });
    } else {
      c.tooltip.setActiveElements([], { x: 0, y: 0 });
    }
    c.update("none");
  }
}

// ---------- charts ----------
function lineDataset(t, label) {
  return {
    label, data: [], borderColor: t.series, borderWidth: 2, borderJoinStyle: "round", borderCapStyle: "round",
    pointRadius: 0, pointHitRadius: 0, pointHoverRadius: 4,
    pointHoverBackgroundColor: t.series, pointHoverBorderColor: t.surface, pointHoverBorderWidth: 2,
    order: 1,
  };
}

function alertDataset(t) {
  return {
    label: "Alerte", data: [], showLine: false, isAlert: true,
    pointRadius: 5, pointHoverRadius: 6, pointHitRadius: 12,
    pointBackgroundColor: t.critical, pointBorderColor: t.surface, pointBorderWidth: 2,
    borderColor: t.critical, backgroundColor: t.critical, order: 0,
  };
}

function makeChart(canvasId, cfg) {
  const t = tokens();
  const chart = new Chart($(canvasId), {
    type: "line",
    data: { datasets: cfg.datasets(t) },
    options: {
      animation: false,
      responsive: true,
      maintainAspectRatio: false,
      parsing: false,
      normalized: true,
      interaction: { mode: "nearest", axis: "x", intersect: false },
      scales: {
        x: {
          type: "linear",
          grid: { color: t.grid, drawTicks: false },
          border: { color: t.axis },
          ticks: { color: t.text2, padding: 8, maxRotation: 0, maxTicksLimit: 7, callback: (v) => fmtTick(v) },
        },
        y: {
          suggestedMin: cfg.suggestedMin,
          suggestedMax: cfg.suggestedMax,
          grid: { color: t.grid, drawTicks: false },
          border: { display: false },
          ticks: { color: t.text2, padding: 8, maxTicksLimit: 6, callback: (v) => nf1.format(v) },
        },
      },
      plugins: {
        legend: { display: false },
        refLines: { lines: cfg.refLines || [], color: t.text2, surface: t.surface },
        crosshair: { color: t.axis },
        tooltip: {
          backgroundColor: t.surface, borderColor: t.border, borderWidth: 1,
          titleColor: t.text2, titleFont: { weight: "400" },
          bodyColor: t.text, bodyFont: { weight: "600" },
          padding: 10, cornerRadius: 8, caretSize: 0,
          usePointStyle: true, boxWidth: 14, boxHeight: 2,
          filter: (item) => !item.dataset.noTooltip && item.raw.y != null,
          callbacks: {
            title: (items) => (items.length ? fmtDateTime(items[0].raw.x) : ""),
            label: (ctx) => (ctx.dataset.isAlert ? ctx.raw.text : cfg.label(ctx.raw)),
            labelPointStyle: (ctx) => ({ pointStyle: ctx.dataset.isAlert ? "circle" : "line", rotation: 0 }),
            labelColor: (ctx) => ({ borderColor: ctx.dataset.borderColor, backgroundColor: ctx.dataset.borderColor, borderWidth: 2 }),
          },
        },
      },
    },
    plugins: [refLinesPlugin, crosshairPlugin],
  });
  charts.push(chart);
  return chart;
}

let cBpm, cAcc, cAngle;

function buildCharts() {
  charts.splice(0).forEach((c) => c.destroy());
  cBpm = makeChart("c-bpm", {
    suggestedMin: 30, suggestedMax: 170,
    refLines: [
      { value: THRESH.bpmHigh, label: `Seuil haut ${THRESH.bpmHigh}` },
      { value: THRESH.bpmLow, label: `Seuil bas ${THRESH.bpmLow}` },
    ],
    datasets: (t) => [
      lineDataset(t, "BPM"),
      { label: "max", data: [], borderWidth: 0, pointRadius: 0, pointHoverRadius: 0, fill: "+1", backgroundColor: t.wash, noTooltip: true, order: 3 },
      { label: "min", data: [], borderWidth: 0, pointRadius: 0, pointHoverRadius: 0, noTooltip: true, order: 3 },
      alertDataset(t),
    ],
    label: (p) => (p.min != null && p.min !== p.max
      ? `${nf1.format(p.y)} BPM   min ${p.min} – max ${p.max}`
      : `${nf1.format(p.y)} BPM`),
  });
  cAcc = makeChart("c-acc", {
    suggestedMin: 0, suggestedMax: 3,
    refLines: [{ value: THRESH.acc, label: `Seuil chute ${nf1.format(THRESH.acc)} g` }],
    datasets: (t) => [lineDataset(t, "Accélération"), alertDataset(t)],
    label: (p) => `${nf2.format(p.y)} g   pic`,
  });
  cAngle = makeChart("c-angle", {
    suggestedMin: -20, suggestedMax: 20,
    datasets: (t) => [lineDataset(t, "Angle")],
    label: (p) => `${nf1.format(p.y)}°   moyenne`,
  });
}

// Bucketed points -> chart points, with a null wherever the bracelet stopped sending,
// so the line breaks instead of bridging the gap.
function toPoints(points, bucketS, pick) {
  const gapMs = Math.max(3 * bucketS, 10) * 1000;
  const out = [];
  let prev = null;
  for (const p of points) {
    const x = parseUtc(p.t);
    if (prev !== null && x - prev > gapMs) out.push({ x: prev + bucketS * 1000, y: null });
    out.push({ x, ...pick(p) });
    prev = x;
  }
  return out;
}

function alertPoints(types, yOf) {
  return state.alerts
    .filter((a) => types.includes(a.type))
    .map((a) => ({
      x: parseUtc(a.t),
      y: yOf(a),
      text: `Alerte : ${ALERT_TYPES[a.type] || a.type} (${fmtAlertValue(a)})`,
    }))
    .sort((a, b) => a.x - b.x);
}

function setChart(chart, datasetsData, min, max) {
  datasetsData.forEach((d, i) => { chart.data.datasets[i].data = d; });
  chart.options.scales.x.min = min;
  chart.options.scales.x.max = max;
  chart.update("none");
  const hasData = datasetsData[0].some((p) => p.y != null);
  chart.canvas.parentElement.querySelector(".empty").hidden = hasData;
}

// ---------- rendering ----------
function renderCharts() {
  const s = state.series;
  if (!s) return;
  const min = parseUtc(s.since), max = parseUtc(s.until);
  const pts = s.points;
  setChart(cBpm, [
    toPoints(pts, s.bucket_s, (p) => ({ y: p.bpm_avg, min: p.bpm_min, max: p.bpm_max })),
    toPoints(pts, s.bucket_s, (p) => ({ y: p.bpm_max })),
    toPoints(pts, s.bucket_s, (p) => ({ y: p.bpm_min })),
    alertPoints(["bpm_high", "bpm_low"], (a) => a.value),
  ], min, max);
  setChart(cAcc, [
    toPoints(pts, s.bucket_s, (p) => ({ y: p.acc_max })),
    alertPoints(["acc", "device"], (a) => a.value ?? THRESH.acc),
  ], min, max);
  setChart(cAngle, [toPoints(pts, s.bucket_s, (p) => ({ y: p.angle_avg }))], min, max);
}

function renderTiles() {
  const sum = state.series.summary;
  $("kpi-avg").textContent = sum.bpm_avg != null ? nf1.format(sum.bpm_avg) : "--";
  $("kpi-avg-sub").textContent = sum.bpm_min != null
    ? `min ${sum.bpm_min} – max ${sum.bpm_max} · ${nf0.format(sum.count)} mesures`
    : `${nf0.format(sum.count)} mesures`;
  $("kpi-acc").textContent = sum.acc_max != null ? `${nf2.format(sum.acc_max)} g` : "--";
  $("kpi-acc-sub").textContent = sum.acc_max != null && sum.acc_max >= THRESH.acc
    ? `⚠ au-dessus du seuil de ${nf1.format(THRESH.acc)} g`
    : "pic sur la période";
  const open = state.alerts.filter((a) => !a.acknowledged).length;
  $("kpi-alerts").textContent = nf0.format(state.alerts.length);
  $("kpi-alerts-sub").textContent = state.alerts.length
    ? (open ? `${open} non vue${open > 1 ? "s" : ""}` : "toutes vues")
    : "aucune sur la période";
}

function cell(tr, text, cls) {
  const td = document.createElement("td");
  td.textContent = text;
  if (cls) td.className = cls;
  tr.appendChild(td);
  return td;
}

function renderAlerts() {
  const tbody = $("alerts-table").querySelector("tbody");
  tbody.replaceChildren();
  for (const a of state.alerts) {
    const tr = document.createElement("tr");
    tr.className = a.acknowledged ? "alert-done" : "alert-open";
    cell(tr, fmtDateTime(parseUtc(a.t)));
    const type = cell(tr, "");
    const icon = document.createElement("span");
    icon.className = "icon";
    icon.textContent = a.acknowledged ? "✓ " : "⚠ ";
    type.append(icon, ALERT_TYPES[a.type] || a.type);
    cell(tr, fmtAlertValue(a), "num");
    cell(tr, a.acknowledged ? "Vue" : "Non vue");
    const actions = cell(tr, "");
    if (!a.acknowledged) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = "Marquer comme vue";
      b.addEventListener("click", async () => {
        b.disabled = true;
        try { await api(`/api/v1/alerts/${a.id}/ack`, { method: "POST" }); } catch (e) { handleError(e); }
        refresh(false);
      });
      actions.appendChild(b);
    }
    tbody.appendChild(tr);
  }
  $("alerts-table").hidden = state.alerts.length === 0;
  $("alerts-empty").hidden = state.alerts.length !== 0;
}

const fmtBucket = (s) => (s < 60 ? `${s} s` : s < 3600 ? `${nf1.format(s / 60)} min` : `${nf1.format(s / 3600)} h`);

function renderTable() {
  const s = state.series;
  const rows = s.points.slice(-MAX_TABLE_ROWS).reverse();
  const tbody = $("data-table").querySelector("tbody");
  tbody.replaceChildren();
  const v = (x, f) => (x == null ? "—" : f.format(x));
  for (const p of rows) {
    const tr = document.createElement("tr");
    cell(tr, fmtDateTime(parseUtc(p.t)));
    cell(tr, v(p.bpm_avg, nf1), "num");
    cell(tr, v(p.bpm_min, nf0), "num");
    cell(tr, v(p.bpm_max, nf0), "num");
    cell(tr, v(p.acc_max, nf2), "num");
    cell(tr, v(p.angle_avg, nf1), "num");
    cell(tr, nf0.format(p.n), "num");
    tbody.appendChild(tr);
  }
  $("table-info").textContent = s.points.length
    ? `${nf0.format(s.points.length)} intervalles de ${fmtBucket(s.bucket_s)}` +
      (s.points.length > MAX_TABLE_ROWS ? ` (les ${MAX_TABLE_ROWS} plus récents affichés, tout est dans le CSV)` : "")
    : "Aucune mesure sur cette période.";
}

function exportCsv() {
  const s = state.series;
  if (!s) return;
  // ";" + decimal comma so it opens directly in French Excel
  const n = (x) => (x == null ? "" : String(x).replace(".", ","));
  const lines = ["heure_utc;bpm_moyen;bpm_min;bpm_max;acc_max_g;angle_moyen_deg;nb_mesures"];
  for (const p of s.points) {
    lines.push([p.t, n(p.bpm_avg), n(p.bpm_min), n(p.bpm_max), n(p.acc_max), n(p.angle_avg), p.n].join(";"));
  }
  const blob = new Blob(["\ufeff" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `medaid_${state.device}_${s.since.slice(0, 16).replace(/[:T]/g, "-")}.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ---------- status & errors ----------
function setStatus(kind, label, detail) {
  $("status").dataset.state = kind;
  $("status-label").textContent = label;
  $("status-detail").textContent = detail || "";
}

function setError(msg) {
  $("error").hidden = !msg;
  $("error").textContent = msg || "";
}

function handleError(e) {
  if (e.status === 401) return;   // api() is already sending the browser to the sign-in page
  if (e.status === 404) {
    setError(`Le bracelet « ${state.device} » n’existe pas ou vous n’y avez plus accès.`);
    setStatus("error", "Accès impossible");
  } else if (e.status === 0) {
    setError(e.message);
    setStatus("error", "Serveur injoignable");
  } else {
    setError(e.message);
    setStatus("error", "Erreur");
  }
}

// ---------- data loading ----------
let busy = false;

async function refresh(showLoading) {
  if (busy) return;
  busy = true;
  const dev = encodeURIComponent(state.device);
  const since = encodeURIComponent(new Date(Date.now() - state.range * 1000).toISOString());
  const dim = showLoading ? setTimeout(() => $("charts").classList.add("loading"), 200) : null;
  try {
    const [series, alerts] = await Promise.all([
      api(`/api/v1/devices/${dev}/series?since=${since}&points=900`),
      api(`/api/v1/devices/${dev}/alerts?since=${since}&limit=1000`),
    ]);
    state.series = series;
    state.alerts = alerts;
    setError(null);
    renderCharts();
    renderTiles();
    renderAlerts();
    renderTable();
    $("updated").textContent = `Mis à jour à ${fmtTime(Date.now(), true)}`;
  } catch (e) {
    handleError(e);
  } finally {
    clearTimeout(dim);
    $("charts").classList.remove("loading");
    busy = false;
  }
}

async function refreshLive() {
  try {
    const m = await api(`/api/v1/devices/${encodeURIComponent(state.device)}/latest`);
    if (!m) {
      setStatus("none", "Aucune donnée", "ce bracelet n'a encore rien envoyé");
      $("kpi-now").textContent = "--";
      $("kpi-now-sub").textContent = "";
      return;
    }
    const ms = parseUtc(m.t);
    const online = (Date.now() - ms) / 1000 <= ONLINE_S;
    setStatus(online ? "online" : "offline", online ? "En ligne" : "Hors ligne", `dernière mesure ${fmtAgo(ms)}`);
    const hasBpm = online && m.bpm > 0;
    $("kpi-now").textContent = hasBpm ? m.bpm : "--";
    $("kpi-now-sub").textContent = !online ? "bracelet hors ligne" : hasBpm ? "en direct" : "posez le doigt sur le capteur";
  } catch (e) {
    handleError(e);
  }
}

// ---------- controls ----------
let seriesTimer = null;

function syncUrl() {
  const p = new URLSearchParams({ device: state.device, range: state.range });
  history.replaceState(null, "", `?${p}`);
}

function setRange(range) {
  state.range = range;
  document.querySelectorAll("[data-range]").forEach((b) => {
    b.setAttribute("aria-pressed", String(Number(b.dataset.range) === range));
  });
  syncUrl();
  clearInterval(seriesTimer);
  seriesTimer = setInterval(() => { if (!document.hidden) refresh(false); }, RANGES[range]);
  refresh(true);
}

document.querySelectorAll("[data-range]").forEach((b) => {
  b.addEventListener("click", () => setRange(Number(b.dataset.range)));
});

$("device").addEventListener("change", () => {
  state.device = $("device").value;
  localStorage.setItem("medaid.device", state.device);
  syncUrl();
  refresh(true);
  refreshLive();
});

$("csv").addEventListener("click", exportCsv);

// Dark mode is its own set of colors: rebuild the charts when the OS theme changes.
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
  buildCharts();
  renderCharts();
});

// ---------- start: sign-in check, then the bracelets this account may see ----------
const NO_DEVICE_TEXT = {
  user: "Aucun bracelet n’est associé à votre compte. Demandez à l’administrateur de vous en attribuer un.",
  caregiver: "Personne ne vous a encore donné accès à ses données. La personne suivie peut vous ajouter " +
             "depuis « Mon compte », ou l’administrateur depuis la page d’administration.",
};

async function start() {
  const me = await initPage(["user", "caregiver"]);
  const devices = await api("/api/v1/me/devices");
  if (!devices.length) {
    $("no-device-text").textContent = NO_DEVICE_TEXT[me.role];
    $("no-device").hidden = false;
    return;
  }
  $("device").replaceChildren(...devices.map((d) => el("option", { value: d.uid },
    d.mine ? d.uid : `${d.owner_name || d.owner_email} · ${d.uid}`)));
  if (!devices.some((d) => d.uid === state.device)) state.device = devices[0].uid;
  $("device").value = state.device;
  $("dashboard").hidden = false;

  buildCharts();
  setRange(state.range);
  refreshLive();
  setInterval(() => { if (!document.hidden) refreshLive(); }, LIVE_MS);
}

start().catch((e) => {
  if (e.status === 401 || e.message === "redirect") return;
  document.body.classList.remove("auth-pending");
  $("no-device-text").textContent = e.message;
  $("no-device").hidden = false;
});
