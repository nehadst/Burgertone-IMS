// Burgertone IMS dashboard. Plain ES module, no build step.
// Every piece of text from the data goes in via textContent (see h()).

/* ------------------------------------------------------------------ utils */
const view = document.getElementById("view");
const render = (...nodes) => view.replaceChildren(...nodes.flat().filter((n) => n !== null && n !== undefined && n !== false));

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "html") el.innerHTML = v; // only ever used with static strings
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

const nf0 = new Intl.NumberFormat("en-CA", { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat("en-CA", { maximumFractionDigits: 1, minimumFractionDigits: 1 });
const fmt = {
  money: (x) => (x == null ? "—" : "$" + nf0.format(x)),
  money2: (x) => (x == null ? "—" : "$" + x.toFixed(2)),
  moneyCompact: (x) => (x == null ? "—" : Math.abs(x) >= 10000 ? "$" + nf1.format(x / 1000) + "K" : "$" + nf0.format(x)),
  int: (x) => (x == null ? "—" : nf0.format(Math.round(x))),
  dec: (x) => (x == null ? "—" : nf1.format(x)),
  qty: (x) => (x == null ? "—" : Math.abs(x) >= 100 ? nf0.format(x) : nf1.format(x)),
  pct: (x, digits = 0) => (x == null ? "—" : (x * 100).toFixed(digits) + "%"),
  signedPct: (x) => (x == null ? "—" : (x >= 0 ? "+" : "−") + Math.abs(x * 100).toFixed(0) + "%"),
  day: (s) => new Date(s + "T00:00:00").toLocaleDateString("en-CA", { month: "short", day: "numeric" }),
  dow: (s) => new Date(s + "T00:00:00").toLocaleDateString("en-CA", { weekday: "short" }),
  longDay: (s) => new Date(s + "T00:00:00").toLocaleDateString("en-CA", { weekday: "short", month: "short", day: "numeric" }),
};

class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
async function api(path, opts = {}) {
  const init = { ...opts };
  if (init.body && !(init.body instanceof FormData)) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(init.body);
  }
  const r = await fetch("/api" + path, init);
  if (!r.ok) {
    let detail = r.statusText;
    try { const j = await r.json(); detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch {}
    throw new ApiError(r.status, detail);
  }
  return r.status === 204 ? null : r.json();
}

function toast(msg) {
  const el = h("div", { class: "toast", role: "status" }, msg);
  document.body.append(el);
  setTimeout(() => el.remove(), 2600);
}

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const store = {
  get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} },
};

/* ------------------------------------------------------------------ status bar */
const app = { status: null, charts: [], poll: null, route: null };

function badge(cls, text, title) {
  return h("span", { class: "badge " + cls, title }, h("span", { class: "dot" }), text);
}

function renderStatus() {
  const s = app.status;
  const area = document.getElementById("status-area");
  area.replaceChildren();
  if (!s) return;
  if (s.demo) area.append(badge("demo", "Demo data", "No TouchBistro exports found in data/reports, so generated demo data is shown."));
  if (s.data_end) area.append(badge("", "Data through " + fmt.day(s.data_end), `${s.files} export files · ${s.source}`));
  const m = s.model;
  const label = { training: "Training model…", ready: "Forecast ready", error: "Model error", idle: "No model" }[m.state];
  area.append(badge(m.state, label, m.error || (m.trained_at ? `Trained ${m.trained_at} in ${m.seconds}s` : "")));
  area.append(
    h("button", { class: "small", title: "Reload exports and retrain", onclick: refresh }, "Refresh"),
    h("button", { class: "small", title: "Add TouchBistro CSV exports", onclick: () => document.getElementById("upload-input").click() }, "Upload CSV"),
    h("button", { class: "small ghost", title: "Theme", onclick: cycleTheme }, themeLabel()),
  );
}

async function loadStatus() {
  const prev = app.status?.model?.state;
  app.status = await api("/status");
  renderStatus();
  const now = app.status.model.state;
  if (now === "training" && !app.poll) app.poll = setInterval(loadStatus, 2000);
  if (now !== "training" && app.poll) { clearInterval(app.poll); app.poll = null; }
  if (prev === "training" && now !== "training") route();
}

async function refresh() {
  toast("Reloading exports and retraining…");
  app.status = await api("/refresh", { method: "POST" });
  renderStatus();
  await loadStatus();
  route();
}

document.getElementById("upload-input").addEventListener("change", async (e) => {
  const files = [...e.target.files];
  if (!files.length) return;
  const fd = new FormData();
  files.forEach((f) => fd.append("files", f));
  try {
    const r = await api("/upload", { method: "POST", body: fd });
    toast(`Added ${r.saved.length} file(s). Retraining…`);
    await loadStatus();
    route();
  } catch (err) { toast(err.message); }
  e.target.value = "";
});

function themeLabel() { return { auto: "Theme: auto", light: "Theme: light", dark: "Theme: dark" }[store.get("theme", "auto")]; }
function applyTheme() {
  const t = store.get("theme", "auto");
  if (t === "auto") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", t);
}
function cycleTheme() {
  const next = { auto: "light", light: "dark", dark: "auto" }[store.get("theme", "auto")];
  store.set("theme", next);
  applyTheme();
  renderStatus();
  route();
}
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => route());

/* ------------------------------------------------------------------ charts */
const crosshair = {
  id: "crosshair",
  afterDatasetsDraw(chart) {
    const { ctx, chartArea } = chart;
    const mark = chart.options.plugins.crosshair?.forecastStart;
    if (mark != null) {
      const x = chart.scales.x.getPixelForValue(mark) - (chart.scales.x.width / chart.data.labels.length) / 2;
      ctx.save();
      ctx.strokeStyle = css("--axis");
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, chartArea.top); ctx.lineTo(x, chartArea.bottom); ctx.stroke();
      ctx.fillStyle = css("--muted");
      ctx.font = "11px " + css("--font");
      ctx.fillText("Forecast →", x + 6, chartArea.top + 12);
      ctx.restore();
    }
    const active = chart.tooltip?.getActiveElements?.() || [];
    if (!active.length || chart.config.type !== "line") return;
    const x = active[0].element.x;
    ctx.save();
    ctx.strokeStyle = css("--axis");
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x, chartArea.top); ctx.lineTo(x, chartArea.bottom); ctx.stroke();
    ctx.restore();
  },
};
if (window.Chart) Chart.register(crosshair);

function baseOptions({ money = false, forecastStart = null } = {}) {
  const tick = money ? (v) => fmt.moneyCompact(v) : (v) => fmt.int(v);
  return {
    responsive: true, maintainAspectRatio: false, animation: false,
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { display: false },
      crosshair: { forecastStart },
      tooltip: {
        backgroundColor: css("--surface"), borderColor: css("--axis"), borderWidth: 1,
        titleColor: css("--ink"), bodyColor: css("--ink-2"), padding: 10, boxWidth: 12, boxHeight: 2,
        titleFont: { weight: "600" }, bodyFont: { size: 12 },
        filter: (item) => !item.dataset.noTooltip && item.raw != null,
      },
    },
    scales: {
      x: { grid: { display: false }, border: { color: css("--axis") }, ticks: { color: css("--muted"), maxRotation: 0, autoSkip: true, maxTicksLimit: 9, font: { size: 11 } } },
      y: { beginAtZero: true, grid: { color: css("--grid") }, border: { display: false }, ticks: { color: css("--muted"), callback: tick, maxTicksLimit: 6, font: { size: 11 } } },
    },
  };
}

function makeChart(canvas, config) {
  if (!window.Chart) { canvas.replaceWith(h("div", { class: "empty" }, "Charts need an internet connection to load Chart.js.")); return null; }
  const c = new Chart(canvas, config);
  app.charts.push(c);
  return c;
}

const bar = (label, data, color, extra = {}) => ({
  type: "bar", label, data, backgroundColor: color, hoverBackgroundColor: color,
  borderRadius: 4, borderSkipped: "start", maxBarThickness: 24, categoryPercentage: 0.8, barPercentage: 0.9, ...extra,
});
const line = (label, data, color, extra = {}) => ({
  type: "line", label, data, borderColor: color, backgroundColor: color, borderWidth: 2,
  pointRadius: 0, pointHoverRadius: 4, pointHoverBorderWidth: 2, pointHoverBorderColor: css("--surface"),
  tension: 0, spanGaps: false, borderCapStyle: "round", borderJoinStyle: "round", ...extra,
});
function alpha(hex, a) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}

function legend(items) {
  return h("div", { class: "legend" }, items.map(([kind, color, label]) =>
    h("span", { class: "key" }, h("span", { class: kind, style: `background:${color}` }), label)));
}

/* ------------------------------------------------------------------ small components */
function card(title, sub, ...body) {
  return h("section", { class: "card" },
    (title || sub) && h("div", { class: "card-head" }, h("div", {}, title && h("h3", {}, title), sub && h("p", {}, sub))),
    ...body);
}
function cardWithActions(title, sub, actions, ...body) {
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("div", {}, h("h3", {}, title), sub && h("p", {}, sub)), h("div", { style: "display:flex;gap:6px;flex-wrap:wrap" }, actions)),
    ...body);
}
function tile(label, value, sub, delta, upIsGood = true) {
  let d = null;
  if (delta != null) {
    const good = upIsGood ? delta >= 0 : delta <= 0;
    d = h("span", { class: "delta " + (good ? "up" : "down") }, (delta >= 0 ? "▲ " : "▼ ") + fmt.signedPct(delta));
  }
  return h("div", { class: "card tile" }, h("div", { class: "label" }, label), h("div", { class: "value" }, value),
    h("div", { class: "sub" }, d, d && " ", sub));
}
function notice(text, cls = "") { return h("div", { class: "notice " + cls }, text); }

const STATUS = {
  out: ["Out of stock", "critical"],
  order_now: ["Order now", "critical"],
  order_soon: ["In next order", "warning"],
  ok: ["OK", "good"],
  no_count: ["No count yet", "muted"],
};
function statusIcon(kind) {
  const color = { critical: css("--critical"), warning: css("--warning"), good: css("--good"), muted: css("--muted") }[kind];
  const paths = {
    critical: '<circle cx="7" cy="7" r="6" fill="C"/><rect x="6.1" y="3.3" width="1.8" height="4.6" rx=".9" fill="#fff"/><circle cx="7" cy="10.2" r="1" fill="#fff"/>',
    warning: '<path d="M7 1.2 13 12.3H1z" fill="C"/><rect x="6.2" y="5" width="1.6" height="3.8" rx=".8" fill="#0b0b0b"/><circle cx="7" cy="10.4" r=".85" fill="#0b0b0b"/>',
    good: '<circle cx="7" cy="7" r="6" fill="C"/><path d="m4.2 7.2 1.9 1.9 3.8-4" stroke="#fff" stroke-width="1.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/>',
    muted: '<circle cx="7" cy="7" r="5.2" fill="none" stroke="C" stroke-width="1.6"/>',
  };
  const span = h("span", { html: `<svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">${paths[kind].replaceAll("C", color)}</svg>` });
  return span.firstChild;
}
function statusLabel(code) {
  const [text, kind] = STATUS[code] || ["—", "muted"];
  return h("span", { class: "status " + code }, statusIcon(kind), text);
}

function sortableTable(columns, rows, { initial, onRow, selected } = {}) {
  let sortKey = initial?.key, dir = initial?.dir || -1;
  const tbody = h("tbody");
  const head = h("tr", {}, columns.map((c) => {
    const th = h("th", { class: (c.right ? "r " : "") + (c.sort !== false ? "sortable" : "") }, c.label);
    if (c.sort !== false) th.addEventListener("click", () => {
      if (sortKey === c.key) dir = -dir; else { sortKey = c.key; dir = c.right ? -1 : 1; }
      draw();
    });
    return th;
  }));
  function draw() {
    const col = columns.find((c) => c.key === sortKey);
    const sorted = col ? [...rows].sort((a, b) => {
      const va = col.sortValue ? col.sortValue(a) : a[col.key], vb = col.sortValue ? col.sortValue(b) : b[col.key];
      if (va == null) return 1; if (vb == null) return -1;
      return (va > vb ? 1 : va < vb ? -1 : 0) * dir;
    }) : rows;
    tbody.replaceChildren(...sorted.map((r) => {
      const tr = h("tr", { class: (onRow ? "click " : "") + (selected && selected(r) ? "sel" : "") },
        columns.map((c) => h("td", { class: c.right ? "r" : "" }, c.render ? c.render(r) : r[c.key])));
      if (onRow) tr.addEventListener("click", (e) => { if (!e.target.closest("button")) onRow(r); });
      return tr;
    }));
  }
  draw();
  return h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, head), tbody));
}

function changeCell(x) {
  if (x == null) return h("span", { class: "muted" }, "—");
  return h("span", { class: "delta " + (x >= 0 ? "up" : "down") }, fmt.signedPct(x));
}
function shareCell(x, max) {
  return h("div", { class: "bar-cell" }, h("span", {}, fmt.pct(x, 1)),
    h("span", { class: "track" }, h("span", { class: "fill", style: `display:block;width:${Math.max(2, (x / max) * 100)}%` })));
}

function errorView(err) {
  if (err instanceof ApiError && err.status === 503) {
    return h("div", { class: "empty" }, h("p", {}, err.message), h("p", { class: "muted" }, "This page will update by itself when the model is ready."));
  }
  if (err instanceof ApiError && err.status === 404) {
    return card("No sales data yet", null,
      h("p", { class: "secondary" }, err.message),
      h("p", { class: "secondary" }, "Put one CSV per day in data/reports (named like 2025-01-12.csv), or use Upload CSV at the top."));
  }
  return notice("Something went wrong: " + err.message, "error");
}

/* ------------------------------------------------------------------ pages */
const pages = {};

pages.overview = async (params, render) => {
  const [summary, daily, insights] = await Promise.all([
    api("/reports/summary"), api("/reports/daily"), api("/insights").catch(() => []),
  ]);
  let forecast = null, model = null, plan = null;
  try { [forecast, model] = await Promise.all([api("/forecast?days=14"), api("/model")]); } catch (e) { if (e.status !== 503) throw e; }
  if (forecast) { try { plan = await api("/inventory/plan"); } catch {} } // order sizes need the forecast

  const cur = summary.current, chg = summary.change || {};
  const next7 = forecast ? forecast.totals.slice(0, 7).reduce((s, d) => s + d.revenue, 0) : null;
  const chosen = model ? model.candidates[model.chosen] : null;
  const urgent = plan ? plan.ingredients.filter((i) => ["out", "order_now"].includes(i.status)) : [];
  const soon = plan ? plan.ingredients.filter((i) => i.status === "order_soon") : [];

  const tiles = h("div", { class: "tiles" },
    tile("Sales, last 28 days", fmt.money(cur.revenue), `${fmt.money(cur.avg_daily_revenue)}/open day vs previous 28`, chg.avg_daily_revenue),
    tile("Items sold per day", fmt.dec(cur.avg_daily_units), "vs previous 28 days", chg.avg_daily_units),
    tile("Next 7 days, projected", forecast ? fmt.money(next7) : "…", forecast ? "from the forecast" : "model training"),
    tile("Forecast error", chosen ? fmt.pct(chosen.wape) : "…", chosen ? `per item per day · ${fmt.pct(chosen.skill_vs_naive)} better than last-week rule` : "model training"),
    tile("Ingredients to order", plan ? String(urgent.length + soon.length) : "…", plan ? `${urgent.length} now · ${soon.length} soon` : "waiting for forecast"),
  );

  // Daily revenue (actual) + forecast revenue on one money axis.
  const hist = daily.slice(-56);
  const labels = hist.map((d) => d.date).concat(forecast ? forecast.totals.map((t) => t.date) : []);
  const nH = hist.length;
  const actual = hist.map((d) => d.revenue).concat(forecast ? forecast.totals.map(() => null) : []);
  const fc = hist.map(() => null).concat(forecast ? forecast.totals.map((t) => (t.closed ? 0 : t.revenue)) : []);
  const avg = hist.map((d) => d.revenue_7d_avg).concat(forecast ? forecast.totals.map(() => null) : []);
  const canvas = h("canvas", { "aria-label": "Daily sales for the last 8 weeks and forecast for the next 2 weeks", role: "img" });
  const chartCard = card("Daily sales", "Last 8 weeks and the next 2 weeks. Closed or missing days are left blank.",
    legend([["rect", css("--series-1"), "Actual"], ["rect", css("--series-2"), "Forecast"], ["line", css("--ink-2"), "7-day average"]]),
    h("div", { class: "chart-box" }, canvas));

  const insightList = h("div", { class: "insights" }, insights.length ? insights.map((i) =>
    h("div", { class: "insight" }, statusIcon(i.level === "alert" ? "critical" : i.level === "warn" ? "warning" : "muted"),
      h("div", {}, h("b", {}, i.title), h("p", {}, i.text)))) : h("div", { class: "muted" }, "Nothing to flag."));

  const orderCard = card("Order list", plan ? `Stock as of ${fmt.day(plan.data_end)} · ${Math.round(plan.service_level * 100)}% service level` : null,
    plan && urgent.length + soon.length ? h("table", {}, h("tbody", {}, [...urgent, ...soon].map((i) =>
      h("tr", {}, h("td", {}, statusLabel(i.status)), h("td", {}, i.name),
        h("td", { class: "r" }, `${i.suggested_packs} × ${fmt.qty(i.pack_size)} ${i.unit}`))))) :
      h("div", { class: "muted" }, plan ? "Nothing needs ordering right now." : "Inventory plan unavailable."),
    h("p", {}, h("a", { href: "#/inventory" }, "Open inventory →")));

  render(
    h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Overview"),
      h("p", {}, `Sales through ${fmt.longDay(cur.end)}. Comparisons are per open day, so closed days and missing exports don't skew them.`))),
    tiles,
    h("div", { class: "grid cols-2" }, chartCard, card("What to know", null, insightList)),
    h("div", { style: "height:16px" }),
    orderCard,
  );
  makeChart(canvas, {
    data: {
      labels,
      datasets: [
        line("7-day average", avg, css("--ink-2"), { order: 0 }),
        bar("Actual", actual, css("--series-1"), { order: 1 }),
        bar("Forecast", fc, css("--series-2"), { order: 1 }),
      ],
    },
    options: (() => {
      const o = baseOptions({ money: true, forecastStart: forecast ? nH : null });
      o.scales.x.ticks.callback = function (v) { return fmt.day(this.getLabelForValue(v)); };
      o.plugins.tooltip.callbacks = { title: (it) => fmt.longDay(it[0].label), label: (it) => `${it.dataset.label}: ${fmt.money(it.raw)}` };
      o.scales.x.stacked = true;
      return o;
    })(),
  });
};

/* ---------------- Sales */
const RANGES = [["7", "7 days"], ["28", "28 days"], ["90", "90 days"], ["365", "1 year"]];
pages.sales = async (params, render) => {
  const s = app.status;
  const days = params.get("days") || (params.get("start") ? null : "28");
  let start = params.get("start"), end = params.get("end") || s.data_end;
  if (days) {
    const e = new Date(s.data_end + "T00:00:00");
    const st = new Date(e); st.setDate(e.getDate() - (Number(days) - 1));
    start = st.toISOString().slice(0, 10);
    end = s.data_end;
  }
  const q = `?start=${start}&end=${end}`;
  const [summary, daily, items, weekday] = await Promise.all([
    api("/reports/summary" + q), api("/reports/daily" + q), api("/reports/items" + q), api("/reports/weekday" + q),
  ]);
  const cur = summary.current, prev = summary.previous, chg = summary.change || {};
  const go = (p) => { location.hash = "#/sales?" + new URLSearchParams(p).toString(); };

  const startIn = h("input", { type: "date", value: start, min: s.data_start, max: s.data_end });
  const endIn = h("input", { type: "date", value: end, min: s.data_start, max: s.data_end });
  const filters = h("div", { class: "filters" },
    h("div", { class: "seg" }, RANGES.map(([v, l]) => h("button", { class: days === v ? "on" : "", onclick: () => go({ days: v }) }, l))),
    h("span", { class: "muted" }, "or"),
    startIn, h("span", { class: "muted" }, "to"), endIn,
    h("button", { onclick: () => go({ start: startIn.value, end: endIn.value }) }, "Apply"),
    h("a", { class: "btn", href: "/api/reports/export.csv" + q, style: "margin-left:auto" }, "Export CSV"),
  );

  const dayNote = [cur.closed_days && `${cur.closed_days} closed`, cur.missing_days && `${cur.missing_days} missing export`].filter(Boolean).join(", ");
  const tiles = h("div", { class: "tiles" },
    tile("Sales", fmt.money(cur.revenue), `${cur.open_days} open days${dayNote ? " · " + dayNote : ""}`),
    tile("Average per open day", fmt.money(cur.avg_daily_revenue), prev ? `vs ${fmt.money(prev.avg_daily_revenue)} the ${cur.days} days before` : "", chg.avg_daily_revenue),
    tile("Items sold per open day", fmt.dec(cur.avg_daily_units), prev ? `vs ${fmt.dec(prev.avg_daily_units)} before` : "", chg.avg_daily_units),
    tile("Best day", summary.best_day ? fmt.money(summary.best_day.revenue) : "—", summary.best_day ? fmt.longDay(summary.best_day.date) : ""),
  );

  const dCanvas = h("canvas", { role: "img", "aria-label": "Daily sales in the selected range" });
  const wCanvas = h("canvas", { role: "img", "aria-label": "Average sales by weekday" });
  const maxShare = Math.max(...items.map((i) => i.share), 0.0001);
  const table = sortableTable([
    { key: "item", label: "Item" },
    { key: "qty", label: "Sold", right: true, render: (r) => fmt.int(r.qty) },
    { key: "avg_per_day", label: "Per open day", right: true, render: (r) => fmt.dec(r.avg_per_day) },
    { key: "change", label: "vs previous", right: true, render: (r) => changeCell(r.change) },
    { key: "revenue", label: "Sales", right: true, render: (r) => fmt.money(r.revenue) },
    { key: "share", label: "Share of sales", right: true, render: (r) => shareCell(r.share, maxShare) },
    { key: "avg_price", label: "Avg price", right: true, render: (r) => fmt.money2(r.avg_price) },
    { key: "days_sold", label: "Days sold", right: true, render: (r) => `${r.days_sold}/${r.days_on_menu}` },
  ], items, { initial: { key: "revenue", dir: -1 }, onRow: (r) => { location.hash = "#/forecast?item=" + encodeURIComponent(r.item); } });

  render(
    h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Sales"),
      h("p", {}, `${fmt.longDay(cur.start)} to ${fmt.longDay(cur.end)}. "Per open day" counts every day you were open, including days an item sold none.`))),
    filters, tiles,
    h("div", { class: "grid cols-2" },
      card("Daily sales", null, legend([["rect", css("--series-1"), "Sales"], ["line", css("--ink-2"), "7-day average"]]), h("div", { class: "chart-box" }, dCanvas)),
      card("By weekday", "Average sales per open day", h("div", { class: "chart-box" }, wCanvas))),
    h("div", { style: "height:16px" }),
    card("Menu items", "Click an item to see its forecast.", table),
  );

  makeChart(dCanvas, {
    data: { labels: daily.map((d) => d.date), datasets: [
      line("7-day average", daily.map((d) => d.revenue_7d_avg), css("--ink-2"), { order: 0 }),
      bar("Sales", daily.map((d) => d.revenue), css("--series-1"), { order: 1 }),
    ] },
    options: (() => {
      const o = baseOptions({ money: true });
      o.scales.x.ticks.callback = function (v) { return fmt.day(this.getLabelForValue(v)); };
      o.plugins.tooltip.callbacks = { title: (it) => fmt.longDay(it[0].label), label: (it) => `${it.dataset.label}: ${fmt.money(it.raw)}` };
      return o;
    })(),
  });
  makeChart(wCanvas, {
    data: { labels: weekday.map((w) => w.weekday), datasets: [bar("Avg sales", weekday.map((w) => w.avg_revenue), css("--series-1"))] },
    options: (() => {
      const o = baseOptions({ money: true });
      o.interaction = { mode: "nearest", intersect: true };
      o.plugins.tooltip.callbacks = { label: (it) => `${fmt.money(it.raw)} avg over ${weekday[it.dataIndex].days} days` };
      return o;
    })(),
  });
};

/* ---------------- Forecast */
pages.forecast = async (params, render) => {
  const all = await api("/forecast?days=14");
  if (!all.items.length) { render(card("Forecast", null, h("p", {}, "No active items to forecast."))); return; }
  const item = params.get("item") && all.items.some((i) => i.item === params.get("item")) ? params.get("item") : all.items[0].item;
  const d = await api("/forecast/item?item=" + encodeURIComponent(item) + "&history_days=56");

  const select = h("select", { onchange: (e) => { location.hash = "#/forecast?item=" + encodeURIComponent(e.target.value); } },
    all.items.map((i) => h("option", { value: i.item, selected: i.item === item }, i.item)));

  const histDates = d.history.map((x) => x.date);
  const fDates = d.forecast.map((x) => x.date);
  const labels = histDates.concat(fDates);
  const bt = Object.fromEntries(d.backtest.map((b) => [b.date, b.predicted]));
  const actual = d.history.map((x) => x.qty).concat(fDates.map(() => null));
  const predicted = histDates.map((dt) => bt[dt] ?? null).concat(d.forecast.map((x) => x.qty));
  const lo = histDates.map(() => null).concat(d.forecast.map((x) => x.lo));
  const hi = histDates.map(() => null).concat(d.forecast.map((x) => x.hi));
  const acc = d.accuracy;
  const next7 = d.forecast.slice(0, 7).reduce((s, x) => s + x.qty, 0);

  const canvas = h("canvas", { role: "img", "aria-label": `Daily ${item} sales, model predictions and forecast` });
  const tiles = h("div", { class: "tiles" },
    tile("Next 7 days", fmt.int(next7), `≈ ${fmt.money(next7 * d.avg_price)} at ${fmt.money2(d.avg_price)} avg`),
    tile("Next 14 days", fmt.int(d.forecast.reduce((s, x) => s + x.qty, 0)), "units"),
    tile("Typical error for this item", acc ? fmt.pct(acc.wape) : "—", acc ? `±${fmt.dec(acc.mae)} units/day · last-week rule: ${fmt.pct(acc.naive_wape)}` : "not enough history to test"),
    tile("Bias", acc ? fmt.signedPct(acc.bias) : "—", acc ? (Math.abs(acc.bias) < 0.05 ? "no systematic over/under" : acc.bias > 0 ? "tends to over-forecast" : "tends to under-forecast") : ""),
  );

  const fTable = h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Day"), h("th", { class: "r" }, "Forecast"), h("th", { class: "r" }, "Likely range (80%)"))),
    h("tbody", {}, d.forecast.map((x) => h("tr", {}, h("td", { style: "white-space:nowrap" }, fmt.dow(x.date) + " " + fmt.day(x.date)),
      h("td", { class: "r" }, x.closed ? "closed" : fmt.dec(x.qty)),
      h("td", { class: "r" }, x.closed ? "" : `${fmt.int(Math.floor(x.lo))} – ${fmt.int(Math.ceil(x.hi))}`)))));

  // All items x next 7 days grid.
  const days7 = all.totals.slice(0, 7).map((t) => t.date);
  const grid = h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Item"), days7.map((dt) => h("th", { class: "r" }, fmt.dow(dt) + " " + fmt.day(dt).split(" ")[1])), h("th", { class: "r" }, "7 days"), h("th", { class: "r" }, "Error"))),
    h("tbody", {}, all.items.map((it) => {
      const tr = h("tr", { class: "click " + (it.item === item ? "sel" : "") }, h("td", {}, it.item),
        it.days.slice(0, 7).map((x) => h("td", { class: "r" }, fmt.int(x.qty))),
        h("td", { class: "r" }, h("b", {}, fmt.int(it.days.slice(0, 7).reduce((s, x) => s + x.qty, 0)))),
        h("td", { class: "r muted" }, it.accuracy ? fmt.pct(it.accuracy.wape) : "—"));
      tr.addEventListener("click", () => { location.hash = "#/forecast?item=" + encodeURIComponent(it.item); });
      return tr;
    }))));

  render(
    h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Forecast"),
      h("p", {}, "The orange line on past days is what the model predicted before it saw those days. That's how it is graded, so you can judge it yourself.")),
      h("label", { class: "field" }, "Menu item", select)),
    tiles,
    card(item, `Units per day · model: ${all.model}`,
      legend([["line", css("--series-1"), "Actual"], ["line", css("--series-2"), "Model prediction"], ["band", css("--series-2"), "80% range"]]),
      h("div", { class: "chart-box" }, canvas)),
    h("div", { style: "height:16px" }),
    h("div", { class: "grid cols-2" },
      card("All items, next 7 days", "Units. Click a row to chart it.", grid),
      card(`${item}, next 14 days`, null, fTable)),
  );

  makeChart(canvas, {
    data: { labels, datasets: [
      line("Low", lo, "transparent", { noTooltip: true, pointHoverRadius: 0 }),
      line("80% range", hi, "transparent", { fill: "-1", backgroundColor: alpha(css("--series-2"), 0.14), noTooltip: true, pointHoverRadius: 0 }),
      line("Actual", actual, css("--series-1")),
      line("Model prediction", predicted, css("--series-2")),
    ] },
    options: (() => {
      const o = baseOptions({ forecastStart: histDates.length });
      o.scales.x.ticks.callback = function (v) { return fmt.day(this.getLabelForValue(v)); };
      o.plugins.tooltip.callbacks = {
        title: (it) => fmt.longDay(it[0].label),
        label: (it) => `${it.dataset.label}: ${fmt.dec(it.raw)}`,
        afterBody: (it) => { const i = it[0].dataIndex; return hi[i] != null ? [`Likely range: ${fmt.int(Math.floor(lo[i]))}–${fmt.int(Math.ceil(hi[i]))}`] : []; },
      };
      return o;
    })(),
  });
};

/* ---------------- Inventory */
const STATUS_ORDER = { out: 0, order_now: 1, order_soon: 2, no_count: 3, ok: 4 };
pages.inventory = async (params, render) => {
  let plan, modelNote = null;
  plan = await api("/inventory/plan");
  if (!app.status.model || app.status.model.state !== "ready") modelNote = notice("The forecast is still training, so order suggestions will appear in a moment.");
  const rows = plan.ingredients;
  const selId = Number(params.get("id")) || null;
  const urgent = rows.filter((r) => ["out", "order_now"].includes(r.status));
  const soon = rows.filter((r) => r.status === "order_soon");
  const cost = rows.reduce((s, r) => s + (r.suggested_cost || 0), 0);
  const uncounted = rows.filter((r) => r.status === "no_count" && r.used_by.length);

  const tiles = h("div", { class: "tiles" },
    tile("Order now", String(urgent.length), "will run short before a delivery could arrive"),
    tile("In next order", String(soon.length), "below target for the next order cycle"),
    tile("Suggested order value", fmt.money(cost), "at your cost per unit"),
    tile("Not counted yet", String(uncounted.length), "count them to get suggestions"),
  );

  const table = sortableTable([
    { key: "status", label: "Status", render: (r) => statusLabel(r.status), sortValue: (r) => STATUS_ORDER[r.status] ?? 9 },
    { key: "name", label: "Ingredient" },
    { key: "on_hand", label: "On hand", right: true, render: (r) => r.on_hand == null ? "—" : `${fmt.qty(Math.max(0, r.on_hand))} ${r.unit}` },
    { key: "days_of_cover", label: "Lasts", right: true, sortValue: (r) => r.on_hand == null ? null : r.cover_beyond_horizon ? 99 : r.days_of_cover,
      render: (r) => r.on_hand == null ? "—" : r.cover_beyond_horizon ? "14+ days" : `${fmt.dec(r.days_of_cover)} days` },
    { key: "forecast_usage_next_7d", label: "Next 7 days use", right: true, render: (r) => r.forecast_usage_next_7d == null ? "—" : `${fmt.qty(r.forecast_usage_next_7d)} ${r.unit}` },
    { key: "suggested_packs", label: "Suggested order", right: true, render: (r) => r.suggested_packs ? `${r.suggested_packs} × ${fmt.qty(r.pack_size)} ${r.unit}` : h("span", { class: "muted" }, "—") },
    { key: "lead_time_days", label: "Lead / cycle", right: true, render: (r) => `${r.lead_time_days}d / ${r.order_every_days}d` },
    { key: "actions", label: "", sort: false, render: (r) => h("div", { style: "display:flex;gap:4px;justify-content:flex-end" },
      h("button", { class: "small", onclick: () => stockDialog(r, "count") }, "Count"),
      h("button", { class: "small", onclick: () => stockDialog(r, "delivery") }, "Delivery"),
      h("button", { class: "small ghost", onclick: () => stockDialog(r, "waste") }, "Waste"),
      h("button", { class: "small ghost", onclick: () => ingredientDialog(r) }, "Edit")) },
  ], rows, { initial: { key: "status", dir: 1 }, onRow: (r) => { location.hash = "#/inventory?id=" + r.id; }, selected: (r) => r.id === selId });

  const detail = selId ? await ingredientDetail(selId) : null;
  render(
    h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Inventory"),
      h("p", {}, `Stock as of ${fmt.longDay(plan.data_end)}: your last count, plus deliveries, minus waste and what sales used since. Orders are sized to cover lead time plus the next order cycle at a ${Math.round(plan.service_level * 100)}% service level.`)),
      h("button", { class: "primary", onclick: () => ingredientDialog(null) }, "Add ingredient")),
    modelNote, tiles,
    plan.items_without_recipe.length ? notice(`${plan.items_without_recipe.length} menu item(s) have no recipe, so their sales don't use any stock: ${plan.items_without_recipe.join(", ")}.`) : null,
    detail, detail && h("div", { style: "height:16px" }),
    cardWithActions("Ingredients", "Click a row for its usage history.", [h("button", { class: "small", onclick: () => copyOrder(rows) }, "Copy order list")], table),
  );
  if (detail) detail.scrollIntoView({ block: "nearest" });
};

async function ingredientDetail(id) {
  const d = await api(`/ingredients/${id}/usage?days=56`);
  const p = d.plan;
  if (!p) return null;
  const canvas = h("canvas", { role: "img", "aria-label": `Daily ${p.name} usage` });
  const f = p.forecast_daily_usage || [];
  const labels = d.history.map((x) => x.date).concat(f.map((x) => x.date));
  const events = h("table", {}, h("tbody", {}, d.events.length ? d.events.map((e) => h("tr", {},
    h("td", {}, fmt.day(e.day)), h("td", {}, e.kind), h("td", { class: "r" }, `${fmt.qty(e.qty)} ${p.unit}`), h("td", { class: "muted" }, e.note),
    h("td", { class: "r" }, h("button", { class: "small ghost", title: "Delete this entry", onclick: async () => {
      if (!confirm(`Delete this ${e.kind} of ${e.qty} ${p.unit}?`)) return;
      await api(`/events/${e.id}`, { method: "DELETE" }); toast("Deleted"); route();
    } }, "Delete")))) : h("tr", {}, h("td", { class: "muted" }, "No counts or deliveries recorded."))));
  const section = h("div", { class: "grid cols-2" },
    card(p.name, `Daily usage from sales × recipes. Used in: ${p.used_by.join(", ") || "no recipes"}`,
      legend([["rect", css("--series-1"), "Actual use"], ["rect", css("--series-2"), "Forecast use"]]),
      h("div", { class: "chart-box short" }, canvas)),
    card("Stock history", p.last_count ? `Last count ${fmt.qty(p.last_count.qty)} ${p.unit} on ${fmt.day(p.last_count.day)}; since then used ${fmt.qty(p.used_since_count)}, received ${fmt.qty(p.delivered_since_count)}, wasted ${fmt.qty(p.wasted_since_count)}.` : "Not counted yet.", events));
  setTimeout(() => makeChart(canvas, {
    data: { labels, datasets: [
      bar("Actual use", d.history.map((x) => x.qty).concat(f.map(() => null)), css("--series-1")),
      bar("Forecast use", d.history.map(() => null).concat(f.map((x) => x.qty)), css("--series-2")),
    ] },
    options: (() => {
      const o = baseOptions({ forecastStart: d.history.length });
      o.scales.x.stacked = true;
      o.scales.x.ticks.callback = function (v) { return fmt.day(this.getLabelForValue(v)); };
      o.plugins.tooltip.callbacks = { title: (it) => fmt.longDay(it[0].label), label: (it) => `${it.dataset.label}: ${fmt.qty(it.raw)} ${p.unit}` };
      return o;
    })(),
  }));
  return section;
}

function copyOrder(rows) {
  const lines = rows.filter((r) => r.suggested_packs > 0).map((r) => `${r.name}: ${r.suggested_packs} × ${r.pack_size} ${r.unit}`);
  if (!lines.length) { toast("Nothing to order"); return; }
  navigator.clipboard?.writeText(lines.join("\n")).then(() => toast("Order list copied"), () => toast("Couldn't copy"));
}

function openDialog(title, fields, onSubmit, submitLabel = "Save") {
  const err = h("div", { class: "notice error hidden" });
  const dlg = h("dialog", {}, h("form", { method: "dialog" },
    h("h3", {}, title), fields, err,
    h("div", { class: "actions" },
      h("button", { type: "button", onclick: () => dlg.close() }, "Cancel"),
      h("button", { class: "primary", value: "ok" }, submitLabel))));
  dlg.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await onSubmit(dlg); dlg.close(); route(); }
    catch (ex) { err.textContent = ex.message; err.classList.remove("hidden"); }
  });
  dlg.addEventListener("close", () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  dlg.querySelector("input")?.focus();
}

function stockDialog(r, kind) {
  const titles = { count: `Count ${r.name}`, delivery: `Delivery of ${r.name}`, waste: `Waste of ${r.name}` };
  const help = {
    count: "How much is physically on hand right now (end of day). This resets the running estimate.",
    delivery: "Received (or booked for a future date). Future-dated deliveries count as incoming stock.",
    waste: "Thrown out, spoiled or comped.",
  };
  const qty = h("input", { type: "number", step: "any", min: "0", required: true, name: "qty" });
  const day = h("input", { type: "date", value: app.status.data_end, required: true });
  const note = h("input", { type: "text", maxlength: "200", placeholder: "optional" });
  openDialog(titles[kind], [
    h("p", { class: "secondary", style: "margin:0" }, help[kind]),
    h("div", { class: "form-grid" },
      h("label", { class: "field" }, `Quantity (${r.unit})`, qty),
      h("label", { class: "field" }, "Date", day)),
    h("label", { class: "field" }, "Note", note),
  ], async () => {
    await api(`/ingredients/${r.id}/events`, { method: "POST", body: { kind, qty: Number(qty.value), day: day.value, note: note.value } });
    toast("Saved");
  });
}

function ingredientDialog(r) {
  const f = (name, label, value, attrs = {}) => {
    const input = h("input", { name, value: value ?? "", ...attrs });
    return h("label", { class: "field" }, label, input);
  };
  const isNew = !r;
  openDialog(isNew ? "Add ingredient" : `Edit ${r.name}`, [
    f("name", "Name", r?.name, { required: true, maxlength: "120" }),
    h("div", { class: "form-grid" },
      f("unit", "Unit (each, g, kg, ml…)", r?.unit ?? "each", { required: true }),
      f("pack_size", "Pack size (units per case)", r?.pack_size ?? 1, { type: "number", step: "any", min: "0.001", required: true }),
      f("lead_time_days", "Lead time (days)", r?.lead_time_days ?? 2, { type: "number", min: "0", max: "60", required: true }),
      f("order_every_days", "Order every (days)", r?.order_every_days ?? 7, { type: "number", min: "1", max: "60", required: true }),
      f("cost_per_unit", "Cost per unit ($)", r?.cost_per_unit ?? 0, { type: "number", step: "any", min: "0" })),
    !isNew && h("button", { type: "button", class: "ghost", style: "justify-self:start;color:var(--bad-ink)", onclick: async (e) => {
      if (!confirm(`Delete ${r.name}? It is removed from every recipe and its stock history is deleted. This can't be undone.`)) return;
      await api(`/ingredients/${r.id}`, { method: "DELETE" });
      e.target.closest("dialog").close(); toast("Deleted"); location.hash = "#/inventory";
    } }, "Delete ingredient"),
  ], async (dlg) => {
    const body = {};
    for (const el of dlg.querySelectorAll("input[name]")) body[el.name] = el.type === "number" ? Number(el.value) : el.value.trim();
    if (isNew) await api("/ingredients", { method: "POST", body });
    else await api(`/ingredients/${r.id}`, { method: "PUT", body });
    toast("Saved");
  });
}

/* ---------------- Recipes */
pages.recipes = async (params, render) => {
  const [recipes, ingredients] = await Promise.all([api("/recipes"), api("/ingredients")]);
  const active = recipes.filter((r) => r.sold);
  const sel = params.get("item") || (active[0] || recipes[0])?.item;
  const current = recipes.find((r) => r.item === sel);

  const list = h("div", { class: "item-list" }, recipes.map((r) =>
    h("button", { class: r.item === sel ? "on" : "", onclick: () => { location.hash = "#/recipes?item=" + encodeURIComponent(r.item); } },
      h("span", {}, r.item),
      !r.lines.length ? h("span", { class: "pill warn" }, "no recipe") : !r.sold ? h("span", { class: "pill" }, "not in sales") : !r.active ? h("span", { class: "pill" }, "inactive") : null)));

  const rowsBox = h("div");
  const options = (selected) => [h("option", { value: "" }, "Choose ingredient…"),
    ...ingredients.map((i) => h("option", { value: i.id, selected: i.id === selected }, `${i.name} (${i.unit})`))];
  function addRow(line) {
    const sel = h("select", {}, options(line?.ingredient_id));
    const qty = h("input", { type: "number", step: "any", min: "0", value: line?.qty ?? "" });
    const unit = h("span", { class: "muted" }, line?.unit || "");
    sel.addEventListener("change", () => { unit.textContent = ingredients.find((i) => i.id === Number(sel.value))?.unit || ""; });
    const row = h("div", { class: "recipe-row" }, sel, qty, unit, h("button", { class: "small ghost", title: "Remove", onclick: () => row.remove() }, "✕"));
    rowsBox.append(row);
  }
  (current?.lines || []).forEach(addRow);
  if (!current?.lines?.length) addRow(null);

  const editor = current ? card(current.item, "Ingredients used for one sold item. Sales × this recipe = stock used.",
    h("div", { class: "recipe-row muted", style: "font-size:12px;font-weight:600" }, h("span", {}, "Ingredient"), h("span", {}, "Qty per item"), h("span", {}, "Unit"), h("span")),
    rowsBox,
    h("div", { style: "display:flex;gap:8px;margin-top:10px" },
      h("button", { onclick: () => addRow(null) }, "Add ingredient"),
      h("button", { class: "primary", onclick: async () => {
        const lines = [...rowsBox.children].map((row) => {
          const [s, q] = row.querySelectorAll("select, input");
          return { ingredient_id: Number(s.value), qty: Number(q.value) };
        }).filter((l) => l.ingredient_id && l.qty > 0);
        try { await api("/recipes?item=" + encodeURIComponent(current.item), { method: "PUT", body: lines }); toast("Recipe saved"); route(); }
        catch (e) { toast(e.message); }
      } }, "Save recipe"))) : card("No items", null, h("p", {}, "No menu items yet."));

  render(
    h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Recipes"),
      h("p", {}, "Map each menu item to the ingredients it uses. Names must match the POS item name exactly (after the aliases in data/item_aliases.json)."))),
    h("div", { class: "recipe-layout" }, card("Menu items", null, list), editor),
  );
};

/* ---------------- Model */
pages.model = async (params, render) => {
  const m = await api("/model");
  const cands = Object.entries(m.candidates).map(([k, v]) => ({ key: k, ...v }));
  const chosen = m.candidates[m.chosen];
  const items = Object.entries(m.items || {}).map(([k, v]) => ({ item: k, ...v }));
  const hs = Object.keys(chosen?.wape_by_horizon || {});

  const table = h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Method"), h("th", { class: "r" }, "Error (WAPE)"), hs.map((x) => h("th", { class: "r" }, `${x} day${x === "1" ? "" : "s"} ahead`)),
      h("th", { class: "r" }, "Bias"), h("th", { class: "r" }, "Avg miss (units)"), h("th", { class: "r" }, "vs last-week rule"))),
    h("tbody", {}, cands.sort((a, b) => a.wape - b.wape).map((c) => h("tr", { class: c.key === m.chosen ? "sel" : "" },
      h("td", {}, h("b", {}, c.description), c.key === m.chosen ? h("span", { class: "pill", style: "margin-left:8px" }, "in use") : null),
      h("td", { class: "r" }, fmt.pct(c.wape, 1)), hs.map((x) => h("td", { class: "r" }, fmt.pct(c.wape_by_horizon[x], 1))),
      h("td", { class: "r" }, fmt.signedPct(c.bias)), h("td", { class: "r" }, fmt.dec(c.mae)),
      h("td", { class: "r" }, c.skill_vs_naive != null ? (c.skill_vs_naive >= 0 ? fmt.pct(c.skill_vs_naive) + " better" : fmt.pct(-c.skill_vs_naive) + " worse") : "—")))));

  const itemTable = sortableTable([
    { key: "item", label: "Item" },
    { key: "wape", label: "Error (WAPE)", right: true, render: (r) => fmt.pct(r.wape, 1) },
    { key: "naive_wape", label: "Last-week rule", right: true, render: (r) => fmt.pct(r.naive_wape, 1) },
    { key: "mae", label: "Avg miss (units/day)", right: true, render: (r) => fmt.dec(r.mae) },
    { key: "bias", label: "Bias", right: true, render: (r) => fmt.signedPct(r.bias) },
    { key: "n", label: "Days tested", right: true },
  ], items, { initial: { key: "wape", dir: 1 }, onRow: (r) => { location.hash = "#/forecast?item=" + encodeURIComponent(r.item); } });

  render(
    h("div", { class: "page-head" }, h("div", {}, h("h2", {}, "Forecast model"),
      h("p", {}, `Every method below was tested the same way: train only on data before a cutoff, forecast the next ${m.horizon} days, compare with what really sold. Repeated ${m.folds} times from ${fmt.longDay(m.start)} to ${fmt.longDay(m.end)}. The most accurate one is used.`)),
      h("button", { onclick: refresh }, "Retrain now")),
    card("Backtest results", `Trained ${m.trained_at.replace("T", " ")} in ${fmt.dec(m.seconds)}s. WAPE = total units missed ÷ total units sold (lower is better).`, h("div", { class: "table-wrap" }, table)),
    h("div", { style: "height:16px" }),
    h("div", { class: "grid cols-even" },
      card("How it works", null,
        h("p", { class: "secondary" }, "One gradient-boosted tree model is trained across all menu items at once, so slow sellers borrow patterns from busy ones. It is the same approach that won the M5 retail forecasting competition."),
        h("p", { class: "secondary" }, "It looks at: the same weekday over recent weeks, the last 7 and 28 days, how the whole restaurant is trending, the same time last year, season, Ontario holidays, and how far ahead it is forecasting. It predicts each of the next 14 days directly, using only information available on the forecast day."),
        h("p", { class: "secondary" }, "The ranges come from each item's real backtest misses. The inventory page uses them to size safety stock.")),
      card("What was wrong before", null,
        h("ul", { class: "secondary", style: "margin:0;padding-left:18px" },
          h("li", {}, "The R² shown on the old dashboard was Math.random()."),
          h("li", {}, "Training features included the day being predicted, so the model scored itself on answers it had already seen."),
          h("li", {}, "Rows were shuffled before testing, so it was graded on days in the middle of its training data."),
          h("li", {}, "Days with zero sales were missing, so averages were inflated and \"last week\" could mean weeks ago."),
          h("li", {}, "All 7 forecast days got identical inputs apart from the weekday.")))),
    h("div", { style: "height:16px" }),
    card("Accuracy by item", "Low-volume items always look worse in percent terms. A miss of 1 on an item that sells 2 a day is 50%.", itemTable),
  );
};

/* ------------------------------------------------------------------ router */
async function route() {
  const [path, query] = (location.hash.slice(1) || "/").split("?");
  const name = path.replace(/^\//, "") || "overview";
  const page = pages[name] || pages.overview;
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.page === (pages[name] ? name : "overview")));
  const token = (app.route = Symbol());
  view.classList.add("loading"); // keep the previous render visible (dimmed) while loading
  const old = app.charts;
  app.charts = [];
  try {
    if (!app.status) await loadStatus();
    // A slower, older navigation must not paint over the page you're on now.
    await page(new URLSearchParams(query || ""), (...nodes) => { if (token === app.route) render(...nodes); });
  } catch (err) {
    if (token !== app.route) return;
    render(errorView(err));
  } finally {
    old.forEach((c) => c.destroy());
    if (token === app.route) view.classList.remove("loading");
  }
}

applyTheme();
window.addEventListener("hashchange", route);
loadStatus().then(route).catch((err) => render(errorView(err)));
