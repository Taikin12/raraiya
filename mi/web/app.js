"use strict";

/* Read-only viewer. It only issues GET requests; running and approving stay in
 * the CLI so the browser never becomes a second way to spend compute. */

const state = {
  status: null,
  metrics: [],
  series: null,
  selected: null,
  hidden: new Set(),
  project: "",        // "" means the project the server was started in
};

const $ = (sel) => document.querySelector(sel);
const esc = (s) =>
  String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );

/* API paths are relative to the document so the viewer works both at "/" and
 * behind a prefix such as "/mi/" (Caddy's handle_path strips the prefix before
 * the request reaches this server). */
const API = "api";

function withProject(path) {
  if (!state.project) return path;
  const sep = path.includes("?") ? "&" : "?";
  return `${path}${sep}project=${encodeURIComponent(state.project)}`;
}

async function getJSON(path) {
  const res = await fetch(withProject(path), { headers: { Accept: "application/json" } });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json();
}

function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove("show"), 2400);
}

/* ---------------------------------------------------------------- format */

const fmt = (v, unit) => {
  if (v == null || Number.isNaN(v)) return "—";
  const a = Math.abs(v);
  let s;
  if (a !== 0 && (a < 1e-3 || a >= 1e5)) s = v.toExponential(3);
  else s = v.toFixed(a >= 100 ? 0 : a >= 1 ? 3 : 4);
  return unit ? `${s} ${unit}` : s;
};

const tickFmt = (v, step) => {
  const a = Math.abs(v);
  if (a !== 0 && (a < 1e-3 || a >= 1e5)) return v.toExponential(1);
  if (step > 0 && step < 1) {
    const d = Math.min(6, Math.max(0, -Math.floor(Math.log10(step)) + 1));
    return v.toFixed(d);
  }
  return a >= 100 ? v.toFixed(0) : a >= 1 ? v.toFixed(1) : v.toPrecision(2);
};

function composition(params) {
  const f = params?.at_frac || {};
  const entries = Object.entries(f).sort((a, b) => b[1] - a[1]);
  if (!entries.length) return "—";
  return entries.map(([k, v]) => `${k}${Math.round(v * 100)}`).join(" ");
}

function familyOf(params) {
  const f = params?.at_frac || {};
  const keys = Object.keys(f);
  if (!keys.length) return null;
  return Object.entries(f).sort((a, b) => b[1] - a[1])[0][0];
}

function colorClass(fam) {
  const known = ["Ni", "Co", "Cu", "Mo", "Fe", "Pt", "Au", "Ag"];
  return `c-${known.includes(fam) ? fam : "other"}`;
}

/* Dopant level: everything that is not the dominant element. */
function dopantPct(params) {
  const f = params?.at_frac;
  if (!f) return null;
  const entries = Object.entries(f).sort((a, b) => b[1] - a[1]);
  if (!entries.length) return null;
  return Math.round(entries.slice(1).reduce((s, [, v]) => s + v, 0) * 1000) / 10;
}

/* ---------------------------------------------------------------- chart */

const W = 900, H = 420;
const PAD = { l: 96, r: 72, t: 26, b: 92 };

function niceTicks(min, max, count = 5) {
  if (!isFinite(min) || !isFinite(max)) return [min];
  if (min === max) {
    const d = min === 0 ? 1 : Math.abs(min) * 0.5;
    return [min - d, min, min + d];
  }
  const raw = (max - min) / count;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((v) => v >= raw) || 10 * mag;
  const start = Math.floor(min / step) * step;
  const out = [];
  for (let v = start; v <= max + step * 1e-9; v += step) out.push(Math.round(v / step) * step);
  return out;
}

const stepOf = (t) => (t.length > 1 ? Math.abs(t[1] - t[0]) : 0);

function axisFor(rows) {
  if (rows.some((r) => dopantPct(r.params) != null)) return "composition";
  if (rows.some((r) => r.params && r.params.T_K != null)) return "temperature";
  return "index";
}

const X_LABEL = { composition: "添加量 (at%)", temperature: "温度 T [K]", index: "run 番号" };

function renderChart(rows, metric, unit) {
  const svg = $("#chart");
  if (!rows.length) {
    svg.innerHTML = `
      <text x="${W / 2}" y="${H / 2 - 30}" text-anchor="middle" class="empty-h">まだ記録がありません</text>
      <text x="${W / 2}" y="${H / 2 + 2}" text-anchor="middle" class="tick">このプロジェクトで最初のステージを実行するか、既存の出力を取り込んでください。</text>
      <text x="${W / 2}" y="${H / 2 + 30}" text-anchor="middle" class="tick mono">mi run run   /   mi ingest run   /   mi collect</text>`;
    $("#legend").innerHTML = "";
    return;
  }
  const axis = axisFor(rows);
  let pts = rows
    .map((r, i) => ({
      ...r,
      x: axis === "composition" ? dopantPct(r.params) : axis === "temperature" ? r.params?.T_K : i,
    }))
    .filter((r) => r.x != null && r.value != null)
    .sort((a, b) => a.x - b.x);

  if (!pts.length) {
    svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" text-anchor="middle" class="tick">プロットできる値がありません</text>`;
    return;
  }

  let ymin = Math.min(...pts.map((p) => p.value - (p.sd || 0)));
  let ymax = Math.max(...pts.map((p) => p.value + (p.sd || 0)));
  if (ymax === ymin) { ymin -= 1; ymax += 1; }
  else { const pad = (ymax - ymin) * 0.12; ymin -= pad; ymax += pad; }
  let xmin = Math.min(...pts.map((p) => p.x));
  let xmax = Math.max(...pts.map((p) => p.x));
  if (xmax === xmin) { xmin -= 1; xmax += 1; }
  // Keep the first and last x tick off the y axis / frame edge; otherwise the
  // y tick label and the x tick label collide in the corner.
  const xpad = (xmax - xmin) * (axis === "composition" ? 0.08 : 0.05);
  xmin -= xpad; xmax += xpad;

  const iw = W - PAD.l - PAD.r, ih = H - PAD.t - PAD.b;
  const X = (x) => PAD.l + ((x - xmin) / (xmax - xmin)) * iw;
  const Y = (y) => PAD.t + ih - ((y - ymin) / (ymax - ymin)) * ih;

  const yticks = niceTicks(ymin, ymax, 5);
  let xticks = niceTicks(xmin, xmax, 5);
  if (axis === "composition") xticks = [...new Set(xticks.map((v) => Math.round(v)))];
  const ystep = stepOf(yticks), xstep = stepOf(xticks);

  const parts = [];
  parts.push(
    yticks.map((v) =>
      `<line class="grid" x1="${PAD.l}" x2="${W - PAD.r}" y1="${Y(v)}" y2="${Y(v)}"/>
       <text class="tick" x="${PAD.l - 10}" y="${Y(v) + 4}" text-anchor="end">${tickFmt(v, ystep)}</text>`
    ).join("")
  );
  parts.push(
    xticks.map((v) =>
      `<text class="tick" x="${X(v)}" y="${H - PAD.b + 32}" text-anchor="middle">${tickFmt(v, xstep)}</text>`
    ).join("")
  );
  if (ymin <= 0 && ymax >= 0) {
    parts.push(`<line class="zero" x1="${PAD.l}" x2="${W - PAD.r}" y1="${Y(0)}" y2="${Y(0)}"/>`);
  }
  parts.push(
    `<line class="axis" x1="${PAD.l}" x2="${W - PAD.r}" y1="${PAD.t + ih}" y2="${PAD.t + ih}"/>`,
    `<text class="axis-lbl" x="${PAD.l + iw / 2}" y="${H - 12}" text-anchor="middle">${esc(X_LABEL[axis])}</text>`,
    `<text class="axis-lbl" x="20" y="${PAD.t + ih / 2}" text-anchor="middle"
       transform="rotate(-90 20 ${PAD.t + ih / 2})">${esc(metric)}${unit ? ` [${esc(unit)}]` : ""}</text>`
  );

  const showLabels = pts.length <= 16;
  for (const p of pts) {
    const fam = familyOf(p.params);
    const hidden = fam && state.hidden.has(fam);
    if (hidden) continue;
    const err = p.sd
      ? `<line class="err" x1="${X(p.x)}" x2="${X(p.x)}" y1="${Y(p.value - p.sd)}" y2="${Y(p.value + p.sd)}"/>`
      : "";
    const near = X(p.x) > PAD.l + iw * 0.75;
    const label = showLabels
      ? `<text class="lbl" x="${X(p.x) + (near ? -8 : 8)}" y="${Y(p.value) + 4}"
           text-anchor="${near ? "end" : "start"}">${esc(p.label || p.record)}</text>`
      : "";
    const sel = state.selected === p.record ? " sel" : "";
    parts.push(
      `<g class="pt ${colorClass(fam)}${sel}" data-record="${esc(p.record)}">
         <title>${esc(p.record)} — ${esc(fmt(p.value, unit))}${p.sd != null ? ` ± ${esc(fmt(p.sd))}` : ""}</title>
         ${err}<circle cx="${X(p.x)}" cy="${Y(p.value)}" r="5"/>${label}
       </g>`
    );
  }

  svg.innerHTML = parts.join("");

  const fams = axis === "composition" ? [...new Set(pts.map((p) => familyOf(p.params)))].filter(Boolean).sort() : [];
  const legend = $("#legend");
  legend.innerHTML = fams
    .map((f) => {
      const on = !state.hidden.has(f);
      return `<button class="lg ${colorClass(f)}" data-family="${esc(f)}" aria-pressed="${on}">
        <i></i>${esc(f)}</button>`;
    })
    .join("");
}

/* ---------------------------------------------------------------- render */

function renderStats(grouped) {
  const values = grouped.map((r) => r.value).filter((v) => v != null);
  if (!values.length) { $("#stats").innerHTML = ""; return; }
  const dir = state.series?.direction || "";
  const abs = dir === "絶対値が最小";
  const best = abs
    ? grouped.reduce((a, b) => (Math.abs(b.value) < Math.abs(a.value) ? b : a))
    : dir === "最大"
      ? grouped.reduce((a, b) => (b.value > a.value ? b : a))
      : grouped.reduce((a, b) => (b.value < a.value ? b : a));
  const median = [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)];
  const maxSd = Math.max(0, ...grouped.map((r) => r.sd || 0));
  const stat = (n, l) => `<div class="stat"><div class="n">${esc(n)}</div><div class="l">${esc(l)}</div></div>`;
  $("#stats").innerHTML = [
    stat(grouped.length, "条件数"),
    stat(fmt(median), "中央値"),
    stat(fmt(best.value), `最良（${dir}）`),
    stat(fmt(maxSd), "最大 sd"),
  ].join("");
}

function renderTable(grouped, unit) {
  const tbody = $("#table tbody");
  const rows = [...grouped].sort((a, b) => {
    const dir = state.series?.direction || "";
    if (dir === "最大") return b.value - a.value;
    if (dir === "最小") return a.value - b.value;
    return Math.abs(a.value) - Math.abs(b.value);
  });
  tbody.innerHTML = rows
    .map((r) => {
      const sd = r.sd != null ? ` ± ${fmt(r.sd)}` : "";
      const n = r.n ? `<span class="tag">n=${r.n}</span>` : "";
      return `<tr data-record="${esc(r.record)}" class="${state.selected === r.record ? "sel" : ""}">
        <td class="mono" title="${esc(r.record)}">${esc(r.label || r.record)}</td>
        <td>${esc(composition(r.params))}${n}</td>
        <td class="num">${esc(fmt(r.value, unit))}${sd}</td>
        <td>${esc(r.site || "—")}</td>
      </tr>`;
    })
    .join("");
  $("#table-cap").textContent = `${rows.length} 件 — ${state.series?.direction || ""}`;
}

function renderEmptyState() {
  $("#stats").innerHTML = "";
  $("#chart-cap").textContent = "";
  $("#table-cap").textContent = "";
  $("#table tbody").innerHTML = "";
  $("#legend").innerHTML = "";
  document.querySelector(".note").hidden = true;
  renderChart([], "", "");
}

async function loadSeries() {
  const metric = $("#metric").value;
  const method = $("#method").value;
  if (!metric) { renderEmptyState(); return; }
  const q = new URLSearchParams({ metric });
  if (method) q.set("method", method);
  try {
    const data = await getJSON(`${API}/series?${q}`);
    state.series = data;
    const grouped = $("#grouped").checked ? data.grouped : data.rows;
    const unit = data.rows[0]?.unit || "";
    document.querySelector(".note").hidden = false;
    $("#chart-cap").textContent = `${metric}${unit ? ` [${unit}]` : ""} — ${
      method ? `モデル ${method}` : "全モデル"
    }${$("#grouped").checked ? "（反復を平均）" : "（個別）"}`;
    renderChart(grouped, metric, unit);
    renderStats(grouped);
    renderTable(grouped, unit);
  } catch (err) {
    toast(`読み込みに失敗: ${err.message}`);
  }
}

async function loadProposals() {
  try {
    const items = await getJSON(`${API}/proposals`);
    const box = $("#proposals");
    if (!items.length) {
      box.innerHTML = `<div class="empty">提案はありません。<br><code>mi propose --metric dG_H</code> で生成できます。</div>`;
      return;
    }
    box.innerHTML = items
      .map((p) => {
        const metric = p.metric || Object.keys(p.predicted || {})[0] || "";
        const obj = metric.startsWith("dG") ? `|${metric}|` : metric;
        const pred = p.predicted || {};
        const value = pred[metric];
        const sd = pred.sd;
        const ei = pred.ei;
        return `<article class="card">
          <span class="status ${esc(p.status)}">${esc(p.status)}</span>
          <h3>${esc(p.title)}</h3>
          <div class="pred">${esc(obj)} = ${esc(fmt(value))}${sd != null ? ` ± ${esc(fmt(sd))}` : ""}</div>
          ${ei != null ? `<p class="mono">EI ${ei.toFixed(4)}</p>` : ""}
          <p>${esc(p.rationale || "")}</p>
          <p class="mono">${esc(p.id)} · ${esc(p.proposed_by || "")}</p>
        </article>`;
      })
      .join("");
  } catch (err) {
    toast(`提案の読み込みに失敗: ${err.message}`);
  }
}

function renderProjectPicker(s) {
  const select = $("#project");
  const members = s.members || [];
  if (members.length <= 1) {
    select.hidden = true;
    return;
  }
  select.hidden = false;
  select.innerHTML = members
    .map((m) =>
      `<option value="${esc(m.name)}" ${m.ok ? "" : "disabled"}>
        ${esc(m.name)}${m.ok ? "" : "（未設定）"}</option>`)
    .join("");
  select.value = s.project;
}

async function loadStatus() {
  const s = await getJSON(`${API}/status`);
  state.status = s;
  state.project = s.project;
  renderProjectPicker(s);
  const ws = s.workspace && s.workspace !== s.project ? `${s.workspace} / ` : "";
  $("#summary").textContent =
    `${ws}${s.project} · ${s.records} records · ${s.metrics} metrics · ${s.stages.join(", ")}`;
  document.title = `${s.project} — mi-harness`;
}

async function loadMetrics() {
  const metrics = await getJSON(`${API}/metrics`);
  state.metrics = metrics;
  const order = ["dG_H", "dG_OH", "dG_H2O", "D", "Ea", "dE_H"];
  metrics.sort((a, b) => {
    const ia = order.indexOf(a.name), ib = order.indexOf(b.name);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.name.localeCompare(b.name);
  });
  $("#metric").innerHTML = metrics
    .map((m) => `<option value="${esc(m.name)}">${esc(m.name)}${m.unit ? ` (${esc(m.unit)})` : ""}</option>`)
    .join("");

  // status.methods is [{method, metrics}], not a list of strings. Using it as
  // strings produced "[object Object]" options and silently disabled filtering.
  const methods = (state.status?.methods || []).map((m) => m.method);
  $("#method").innerHTML =
    `<option value="">すべて（モデル混在）</option>` +
    methods.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
  // Default to the best-covered method: mixing MLPs in one ranking answers a
  // question nobody asked ("which MLP is closest to DFT"), not "which alloy".
  if (methods.length) $("#method").value = methods[0];
}

/* ---------------------------------------------------------------- events */

function initTabs() {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.onclick = () => {
      document.querySelectorAll(".tab").forEach((t) => {
        t.classList.toggle("active", t === tab);
        t.setAttribute("aria-selected", String(t === tab));
      });
      for (const name of ["records", "proposals", "about"]) {
        document.getElementById(`tab-${name}`).hidden = name !== tab.dataset.tab;
      }
      if (tab.dataset.tab === "proposals") void loadProposals();
    };
  });
}

function initControls() {
  $("#project").onchange = () => {
    state.project = $("#project").value;
    state.selected = null;
    void (async () => {
      await loadStatus();
      await loadMetrics();
      await loadSeries();
    })();
  };
  $("#metric").onchange = () => { state.selected = null; void loadSeries(); };
  $("#method").onchange = () => { state.selected = null; void loadSeries(); };
  $("#grouped").onchange = () => void loadSeries();

  $("#chart").addEventListener("click", (ev) => {
    const g = ev.target.closest("[data-record]");
    if (g) selectRecord(g.dataset.record);
  });
  $("#table").addEventListener("click", (ev) => {
    const tr = ev.target.closest("[data-record]");
    if (tr) selectRecord(tr.dataset.record);
  });
  $("#legend").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-family]");
    if (!b) return;
    const fam = b.dataset.family;
    if (state.hidden.has(fam)) state.hidden.delete(fam);
    else state.hidden.add(fam);
    const grouped = $("#grouped").checked ? state.series.grouped : state.series.rows;
    renderChart(grouped, state.series.metric, state.series.rows[0]?.unit || "");
  });
}

async function selectRecord(id) {
  state.selected = id;
  const grouped = $("#grouped").checked ? state.series.grouped : state.series.rows;
  renderChart(grouped, state.series.metric, state.series.rows[0]?.unit || "");
  renderTable(grouped, state.series.rows[0]?.unit || "");
  try {
    const d = await getJSON(`${API}/record/${encodeURIComponent(id)}`);
    const metrics = d.metrics.map((m) => `${m.name}=${fmt(m.value, m.unit)}`).join("  ");
    toast(`${d.record}  ${metrics}`);
  } catch {
    /* the record may be a grouped alias rather than a real file */
  }
}

async function boot() {
  initTabs();
  initControls();
  try {
    await loadStatus();
    await loadMetrics();
    await loadSeries();
  } catch (err) {
    $("#summary").textContent = `読み込みに失敗: ${err.message}`;
  }
}

void boot();
