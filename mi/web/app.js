"use strict";

/* Raraiya workbench.
 *
 * Three panes: a file tree, a centre area with tabs (editor / records /
 * proposals / jobs), and an assistant. Everything goes through the same HTTP
 * API the CLI uses; the chat talks to /api/chat, which relays to an agent when
 * one is configured and says so plainly when none is. */

const API = "api";
const state = {
  root: "",           // workspace root id ("" = server's active root)
  project: "",
  status: null,
  members: [],
  tabs: [],            // {kind, id, title, dirty}
  active: null,        // tab id
  open: {},            // tab id -> payload (path, text, sha)
  series: null,
  metrics: [],
  selected: null,
  hidden: new Set(),
  monitoring: { events: [], unseen: 0 },
  jobsDetailId: null,
  jobsPollTimer: null,
  viewer3d: null,
  side: "todo",        // current sidebar tab
  assistant: {
    connected: false,
    model: null,
    session: null,
    streaming: false,
    current: null,
    approvals: new Map(),
    models: [],
    sessions: [],
    messages: [],
    lastText: "",
    atBottom: true,
  },
};

const $ = (sel) => document.querySelector(sel);
const esc = (s) =>
  String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove("show"), 2400);
}

/* --------------------------------------------------------------- drawer */

const FOCUSABLE = 'a[href],button:not([disabled]),textarea:not([disabled]),input:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"])';

function drawerOpen() { return document.body.classList.contains("drawer-open"); }

function openDrawer() {
  if (drawerOpen()) return;
  const sidebar = $("#sidebar");
  const scrim = $("#scrim");
  const btn = $("#mb-menu");
  document.body.classList.add("drawer-open");
  sidebar.classList.add("is-open");
  sidebar.removeAttribute("aria-hidden");
  scrim.hidden = false;
  if (btn) btn.setAttribute("aria-expanded", "true");
  const first = sidebar.querySelector(FOCUSABLE);
  if (first) first.focus();
}

function closeDrawer() {
  if (!drawerOpen()) return;
  const sidebar = $("#sidebar");
  const scrim = $("#scrim");
  const btn = $("#mb-menu");
  document.body.classList.remove("drawer-open");
  sidebar.classList.remove("is-open");
  sidebar.setAttribute("aria-hidden", "true");
  scrim.hidden = true;
  if (btn) {
    btn.setAttribute("aria-expanded", "false");
    btn.focus();
  }
}

function toggleDrawer() { drawerOpen() ? closeDrawer() : openDrawer(); }

function trapTabInDrawer(ev) {
  if (!drawerOpen() || ev.key !== "Tab") return;
  const sidebar = $("#sidebar");
  const nodes = Array.from(sidebar.querySelectorAll(FOCUSABLE)).filter((n) => !n.hidden && n.offsetParent !== null);
  if (!nodes.length) return;
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  if (ev.shiftKey && document.activeElement === first) {
    ev.preventDefault();
    last.focus();
  } else if (!ev.shiftKey && document.activeElement === last) {
    ev.preventDefault();
    first.focus();
  }
}

function withProject(path) {
  const params = new URLSearchParams();
  if (state.project) params.set("project", state.project);
  if (state.root) params.set("root", state.root);
  const q = params.toString();
  if (!q) return path;
  const sep = path.includes("?") ? "&" : "?";
  return `${path}${sep}${q}`;
}

/* POST bodies also carry the workspace and project. */
function scope(extra = {}) {
  return { workspace: state.root, project: state.project, ...extra };
}

async function api(path, options = {}) {
  const res = await fetch(withProject(path), {
    ...options,
    headers: { Accept: "application/json", ...(options.headers || {}) },
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
  if (!res.ok) {
    const err = new Error((data && data.error) || `${res.status} ${res.statusText}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

const fmtBytes = (n) => {
  if (!n) return "";
  if (n < 1024) return `${n}`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)}K`;
  return `${(n / 1048576).toFixed(1)}M`;
};

/* ---------------------------------------------------------------- project */

async function loadProject(name) {
  state.project = name || "";
  let status;
  try {
    status = await api(`${API}/status`);
  } catch (err) {
    // A remembered project can disappear (renamed, removed from the workspace).
    // Fall back to the workspace default instead of failing to boot.
    if (state.project) {
      state.project = "";
      status = await api(`${API}/status`);
    } else {
      throw err;
    }
  }
  state.status = status;
  state.members = status.members || [];
  state.project = status.project;
  // Remember the project, so a reload comes back to the one you were looking at
  // (the workspace root itself is remembered by the server).
  if (status.project) localStorage.setItem("mi.project", status.project);
  state.root = status.workspaces?.active || state.root;
  $("#ws-name").textContent = status.workspace || "";
  $("#ws-name").title = status.root || "";
  const mbTitle = $("#mb-title");
  if (mbTitle) { mbTitle.textContent = status.workspace || ""; mbTitle.title = status.root || ""; }

  const picker = $("#project");
  if (state.members.length > 1) {
    picker.hidden = false;
    picker.innerHTML = state.members
      .map((m) => `<option value="${esc(m.name)}" ${m.ok ? "" : "disabled"}>${esc(m.name)}${m.ok ? "" : " (未設定)"}</option>`)
      .join("");
    picker.value = status.project;
  } else {
    picker.hidden = true;
  }
  $("#status-line").textContent =
    `${status.records} 記録 · ${status.metrics} 指標${status.writable ? "" : " · 読み取り専用"}`;
  const actor = status.actor || {};
  const el = $("#actor");
  el.textContent = actor.name || "unknown";
  el.dataset.known = String((actor.name || "unknown") !== "unknown");
  el.title = `操作している人: ${actor.name || "unknown"}（${actor.source || "?"}）`;
  document.title = `${status.project} — Raraiya`;
  if (state.side === "structure") void loadStructures();
}

/* ---------------------------------------------------------------- tree */

async function loadTree(path = "", container = null, depth = 0) {
  const box = container || $("#tree");
  if (!container) box.innerHTML = "";
  const data = await api(`${API}/tree?path=${encodeURIComponent(path)}`);
  const ul = document.createElement("ul");
  ul.setAttribute("role", "group");

  for (const entry of data.entries) {
    const li = document.createElement("li");
    li.setAttribute("role", "treeitem");
    const row = document.createElement("button");
    row.type = "button";
    row.className = "row";
    row.style.paddingLeft = `${10 + depth * 14}px`;
    row.innerHTML =
      `<span class="ic">${entry.kind === "dir" ? "▸" : "·"}</span>` +
      `<span class="nm">${esc(entry.name)}</span>` +
      (entry.kind === "file" ? `<span class="sz">${esc(fmtBytes(entry.size))}</span>` : "");
    row.dataset.path = entry.path;
    li.appendChild(row);
    ul.appendChild(li);

    row.onclick = async (ev) => {
      ev.stopPropagation();
      if (entry.kind === "dir") {
        const open = li.querySelector("ul");
        if (open) { open.remove(); row.querySelector(".ic").textContent = "▸"; return; }
        row.querySelector(".ic").textContent = "▾";
        const holder = document.createElement("div");
        li.appendChild(holder);
        await loadTree(entry.path, holder, depth + 1);
      } else {
        await openFile(entry.path);
      }
    };
  }
  box.appendChild(ul);
}

/* ---------------------------------------------------------------- tabs */

function tabId(t) { return `${t.kind}:${t.id}`; }

function findTab(kind, id) { return state.tabs.find((t) => t.kind === kind && t.id === id); }

function renderTabs() {
  const nav = $("#tabs");
  nav.innerHTML = "";
  for (const tab of state.tabs) {
    const btn = document.createElement("div");
    btn.className = `tab ${tabId(tab) === state.active ? "active" : ""}`;
    btn.setAttribute("role", "tab");
    const badge = (tab.kind === "monitoring" && state.monitoring.unseen > 0)
      ? `<span class="tab-badge" aria-label="未確認 ${state.monitoring.unseen} 件">${state.monitoring.unseen}</span>`
      : "";
    btn.innerHTML =
      `<span>${esc(tab.title)}${tab.dirty ? " *" : ""}${badge}</span>` +
      `<button class="x" type="button" aria-label="閉じる">✕</button>`;
    btn.onclick = () => activate(tabId(tab));
    btn.querySelector(".x").onclick = (ev) => { ev.stopPropagation(); closeTab(tabId(tab)); };
    nav.appendChild(btn);
  }
}

function activate(id) {
  state.active = id;
  if (!id || !id.startsWith("jobs:")) stopJobPoll();
  renderTabs();
  for (const name of ["home", "editor", "records", "proposals", "notes", "jobs", "run", "settings", "monitoring", "assistant", "viewer"]) {
    $(`#pane-${name}`).hidden = !id.startsWith(name + ":");
  }
  if (id.startsWith("editor:")) {
    const tab = state.tabs.find((t) => tabId(t) === id);
    const payload = state.open[tab.id];
    const textarea = $("#editor-text");
    $("#editor-empty").hidden = true;
    textarea.hidden = false;
    textarea.value = payload.text;
    textarea.readOnly = !(state.status && state.status.writable);
  }
  if (id.startsWith("home:")) void loadHome();
  if (id.startsWith("notes:")) void loadNotes();
  if (id.startsWith("records:")) void loadRecords().then(revealSelected);
  if (id.startsWith("proposals:")) void loadProposals();
  if (id.startsWith("jobs:")) void loadJobs();
  if (id.startsWith("run:")) void loadRun();
  if (id.startsWith("settings:")) void loadSettings();
  if (id.startsWith("assistant:")) void loadAssistant();
  if (id.startsWith("viewer:")) {
    const tab = state.tabs.find((t) => tabId(t) === id);
    if (tab) void showStructure(tab.id, tab.title);
  }
  if (id.startsWith("monitoring:")) {
    state.monitoring.unseen = 0;
    renderTabs();
    renderOpsList();
  }
}

function ensureTab(kind, id, title) {
  if (!findTab(kind, id)) state.tabs.push({ kind, id, title, dirty: false });
  return tabId({ kind, id });
}

function closeTab(id) {
  state.tabs = state.tabs.filter((t) => tabId(t) !== id);
  if (state.active === id) {
    const next = state.tabs[state.tabs.length - 1];
    state.active = next ? tabId(next) : null;
  }
  if (!state.active) {
    const home = state.tabs.find((t) => t.kind === "home");
    if (home) { activate(tabId(home)); return; }
    $("#pane-editor").hidden = false;
    $("#editor-empty").hidden = false;
    $("#editor-text").hidden = true;
  }
  renderTabs();
  if (state.active) activate(state.active);
}

async function openFile(path) {
  try {
    const file = await api(`${API}/file?path=${encodeURIComponent(path)}`);
    state.open[`file:${path}`] = { path, text: file.text, sha256: file.sha256 };
    const id = ensureTab("editor", path, path.split("/").pop());
    activate(id);
  } catch (err) {
    toast(`開けません: ${err.message}`);
  }
}

async function saveActive() {
  const tab = state.tabs.find((t) => tabId(t) === state.active);
  if (!tab || tab.kind !== "editor") return;
  const payload = state.open[tab.id];
  try {
    const saved = await api(`${API}/file`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ path: payload.path, text: $("#editor-text").value, sha256: payload.sha256 })),
    });
    payload.text = $("#editor-text").value;
    payload.sha256 = saved.sha256;
    tab.dirty = false;
    renderTabs();
    toast("保存しました");
  } catch (err) {
    toast(`保存できません: ${err.message}`);
  }
}

/* ---------------------------------------------------------------- records */

const W = 900, H = 400;
const PAD = { l: 92, r: 64, t: 24, b: 84 };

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
  const f = params && params.at_frac;
  if (!f) return "—";
  return Object.entries(f).sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `${k}${Math.round(v * 100)}`).join(" ");
}
const familyOf = (params) => {
  const f = params && params.at_frac;
  if (!f) return null;
  return Object.entries(f).sort((a, b) => b[1] - a[1])[0][0];
};
const colorClass = (fam) => `c-${["Ni","Co","Cu","Mo","Fe","Pt","Au","Ag"].includes(fam) ? fam : "other"}`;
function dopantPct(params) {
  const f = params && params.at_frac;
  if (!f) return null;
  const e = Object.entries(f).sort((a, b) => b[1] - a[1]);
  return Math.round(e.slice(1).reduce((s, [, v]) => s + v, 0) * 1000) / 10;
}

function niceTicks(min, max, count = 5) {
  if (!isFinite(min) || !isFinite(max)) return [min];
  if (min === max) { const d = min === 0 ? 1 : Math.abs(min) * 0.5; return [min - d, min, min + d]; }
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
    svg.innerHTML =
      `<text x="${W / 2}" y="${H / 2 - 24}" text-anchor="middle" class="empty-h">まだ記録がありません</text>` +
      `<text x="${W / 2}" y="${H / 2 + 2}" text-anchor="middle" class="tick">mi run &nbsp;/&nbsp; mi ingest &nbsp;/&nbsp; mi collect</text>`;
    $("#legend").innerHTML = "";
    return;
  }
  const axis = axisFor(rows);
  let pts = rows
    .map((r, i) => ({ ...r, x: axis === "composition" ? dopantPct(r.params) : axis === "temperature" ? r.params?.T_K : i }))
    .filter((r) => r.x != null && r.value != null)
    .sort((a, b) => a.x - b.x);

  let ymin = Math.min(...pts.map((p) => p.value - (p.sd || 0)));
  let ymax = Math.max(...pts.map((p) => p.value + (p.sd || 0)));
  if (ymax === ymin) { ymin -= 1; ymax += 1; }
  else { const pad = (ymax - ymin) * 0.12; ymin -= pad; ymax += pad; }
  let xmin = Math.min(...pts.map((p) => p.x));
  let xmax = Math.max(...pts.map((p) => p.x));
  if (xmax === xmin) { xmin -= 1; xmax += 1; }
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
  parts.push(yticks.map((v) =>
    `<line class="grid" x1="${PAD.l}" x2="${W - PAD.r}" y1="${Y(v)}" y2="${Y(v)}"/>` +
    `<text class="tick" x="${PAD.l - 8}" y="${Y(v) + 4}" text-anchor="end">${tickFmt(v, ystep)}</text>`).join(""));
  parts.push(xticks.map((v) =>
    `<text class="tick" x="${X(v)}" y="${H - PAD.b + 22}" text-anchor="middle">${tickFmt(v, xstep)}</text>`).join(""));
  if (ymin <= 0 && ymax >= 0) parts.push(`<line class="zero" x1="${PAD.l}" x2="${W - PAD.r}" y1="${Y(0)}" y2="${Y(0)}"/>`);
  parts.push(`<line class="axis" x1="${PAD.l}" x2="${W - PAD.r}" y1="${PAD.t + ih}" y2="${PAD.t + ih}"/>`);
  parts.push(`<text class="axis-lbl" x="${PAD.l + iw / 2}" y="${H - 16}" text-anchor="middle">${esc(X_LABEL[axis])}</text>`);
  parts.push(`<text class="axis-lbl" x="18" y="${PAD.t + ih / 2}" text-anchor="middle" transform="rotate(-90 18 ${PAD.t + ih / 2})">${esc(metric)}${unit ? ` [${esc(unit)}]` : ""}</text>`);

  const showLabels = pts.length <= 16;
  for (const p of pts) {
    const fam = familyOf(p.params);
    if (fam && state.hidden.has(fam)) continue;
    const err = p.sd ? `<line class="err" x1="${X(p.x)}" x2="${X(p.x)}" y1="${Y(p.value - p.sd)}" y2="${Y(p.value + p.sd)}"/>` : "";
    const near = X(p.x) > PAD.l + iw * 0.75;
    const label = showLabels
      ? `<text class="lbl" x="${X(p.x) + (near ? -8 : 8)}" y="${Y(p.value) + 4}" text-anchor="${near ? "end" : "start"}">${esc(p.label || p.record)}</text>` : "";
    const sel = state.selected === p.record ? " sel" : "";
    parts.push(`<g class="pt ${colorClass(fam)}${sel}" data-record="${esc(p.record)}">
      <title>${esc(p.record)} — ${esc(fmt(p.value, unit))}</title>
      ${err}<circle cx="${X(p.x)}" cy="${Y(p.value)}" r="5"/>${label}</g>`);
  }
  svg.innerHTML = parts.join("");

  const fams = axis === "composition" ? [...new Set(pts.map((p) => familyOf(p.params)))].filter(Boolean).sort() : [];
  $("#legend").innerHTML = fams.map((f) =>
    `<button class="lg ${colorClass(f)}" data-family="${esc(f)}" aria-pressed="${!state.hidden.has(f)}"><i></i>${esc(f)}</button>`).join("");
}

function renderStats(grouped) {
  const values = grouped.map((r) => r.value).filter((v) => v != null);
  if (!values.length) { $("#stats").innerHTML = ""; return; }
  const dir = state.series?.direction || "";
  const pick = dir === "絶対値が最小" ? (a, b) => (Math.abs(b.value) < Math.abs(a.value) ? b : a)
    : dir === "最大" ? (a, b) => (b.value > a.value ? b : a)
    : (a, b) => (b.value < a.value ? b : a);
  const best = grouped.reduce(pick);
  const sorted = [...values].sort((a, b) => a - b);
  const median = sorted[Math.floor(sorted.length / 2)];
  const maxSd = Math.max(0, ...grouped.map((r) => r.sd || 0));
  $("#stats").innerHTML = [
    [grouped.length, "条件数"], [fmt(median), "中央値"],
    [fmt(best.value), `最良（${dir}）`], [fmt(maxSd), "最大 sd"],
  ].map(([n, l]) => `<div class="stat"><div class="n">${esc(n)}</div><div class="l">${esc(l)}</div></div>`).join("");
}

async function openRecord(recordId) {
  // Selecting a record must do something visible even when the row is filtered
  // out of the current metric/method series, so the detail is fetched directly
  // rather than relying on the table highlight.
  state.selected = recordId;
  activate(ensureTab("records", "main", "記録"));
  const box = $("#record-detail");
  if (!box) return;
  box.hidden = false;
  box.innerHTML = `<div class="dim small">読み込み中…</div>`;
  try {
    const d = await api(`${API}/record/${encodeURIComponent(recordId)}`);
    renderRecordDetail(recordId, d);
  } catch (err) {
    box.innerHTML = `<div class="dim small">${esc(recordId)} を読み込めません: ${esc(err.message)}</div>`;
  }
}

function renderRecordDetail(recordId, d) {
  const box = $("#record-detail");
  if (!box || !d) return;
  const params = d.params || {};
  const paramRows = Object.entries(params).map(([k, v]) =>
    `<div><dt>${esc(k)}</dt><dd class="mono">${esc(typeof v === "object" ? JSON.stringify(v) : String(v))}</dd></div>`
  ).join("");
  const metrics = (d.metrics || []).map((m) => {
    const sd = m.sd != null ? ` ± ${esc(String(m.sd))}` : "";
    const site = m.site ? ` <span class="tag">${esc(m.site)}</span>` : "";
    return `<li><span class="mono">${esc(m.name)}</span> = ${esc(String(m.value))}${m.unit ? " " + esc(m.unit) : ""}${sd}${site}</li>`;
  }).join("") || `<li class="dim">指標なし</li>`;
  const env = d.env || {};
  const envLine = [env.host && `host=${env.host}`, env.argv && `argv=${env.argv}`, d.exec && `exec=${d.exec}`]
    .filter(Boolean).join(" · ");
  box.innerHTML = `
    <div class="record-detail-head">
      <strong class="mono">${esc(recordId)}</strong>
      <button type="button" class="link-btn" id="record-detail-close" aria-label="閉じる">✕</button>
    </div>
    <div class="record-detail-body">
      <dl class="record-meta">${paramRows || "<div class='dim'>条件なし</div>"}</dl>
      <div class="record-metrics-wrap"><h4>指標</h4><ul class="record-metrics">${metrics}</ul></div>
    </div>
    ${envLine || d.when ? `<p class="dim small mono">${esc([d.when && `追加 ${fmtWhen(d.when)}`, envLine].filter(Boolean).join(" · "))}</p>` : ""}`;
  box.querySelector("#record-detail-close").addEventListener("click", () => { box.hidden = true; });
}

function revealSelected() {
  // With a few hundred rows the selected record is usually off-screen, so
  // clicking one in the sidebar looked like it did nothing.
  const row = document.querySelector("#table tr.sel");
  if (row) row.scrollIntoView({ block: "center", behavior: "smooth" });
}

function renderTable(grouped, unit) {
  const dir = state.series?.direction || "";
  const rows = [...grouped].sort((a, b) =>
    dir === "最大" ? b.value - a.value : dir === "最小" ? a.value - b.value : Math.abs(a.value) - Math.abs(b.value));
  $("#table tbody").innerHTML = rows.map((r) => {
    const sd = r.sd != null ? ` ± ${fmt(r.sd)}` : "";
    const n = r.n ? `<span class="tag">n=${r.n}</span>` : "";
    return `<tr data-record="${esc(r.record)}" class="${state.selected === r.record ? "sel" : ""}">
      <td class="mono" title="${esc(r.record)}">${esc(r.label || r.record)}</td>
      <td>${esc(composition(r.params))}${n}</td>
      <td class="num">${esc(fmt(r.value, unit))}${sd}</td>
      <td>${esc(r.site || "—")}</td>
      <td class="when">${esc(fmtWhen(r.when))}</td></tr>`;
  }).join("");
  $("#table-cap").textContent = `${rows.length} 件 — ${dir}`;
}

async function loadRecords() {
  if (!state.metrics.length) {
    const metrics = await api(`${API}/metrics`);
    state.metrics = metrics.sort((a, b) => {
      const order = ["dG_H", "dG_OH", "dG_H2O", "D", "Ea", "dE_H"];
      const ia = order.indexOf(a.name), ib = order.indexOf(b.name);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.name.localeCompare(b.name);
    });
    $("#metric").innerHTML = state.metrics
      .map((m) => `<option value="${esc(m.name)}">${esc(m.name)}${m.unit ? ` (${esc(m.unit)})` : ""}</option>`).join("");
    const methods = (state.status?.methods || []).map((m) => m.method);
    $("#method").innerHTML = `<option value="">すべて</option>` +
      methods.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
    if (methods.length) $("#method").value = methods[0];
  }
  const metric = $("#metric").value;
  if (!metric) return;
  const method = $("#method").value;
  const q = new URLSearchParams({ metric });
  if (method) q.set("method", method);
  const data = await api(`${API}/series?${q}`);
  state.series = data;
  const grouped = $("#grouped").checked ? data.grouped : data.rows;
  const unit = data.rows[0]?.unit || "";
  $("#chart-cap").textContent = `${metric}${unit ? ` [${unit}]` : ""} — ${method || "全モデル"}${$("#grouped").checked ? "（反復平均）" : "（個別）"}`;
  renderChart(grouped, metric, unit);
  renderStats(grouped);
  renderTable(grouped, unit);
}

/* ---------------------------------------------------------------- proposals / jobs */

async function loadProposals() {
  if (!state.metrics.length) {
    try {
      const metrics = await api(`${API}/metrics`);
      state.metrics = metrics.sort((a, b) => {
        const order = ["dG_H", "dG_OH", "dG_H2O", "D", "Ea", "dE_H"];
        const ia = order.indexOf(a.name), ib = order.indexOf(b.name);
        return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.name.localeCompare(b.name);
      });
    } catch { /* metrics are optional */ }
  }
  const mSel = $("#propose-metric");
  if (mSel && mSel.options.length === 0) {
    mSel.innerHTML = `<option value="">（既定）</option>` + state.metrics
      .map((m) => `<option value="${esc(m.name)}">${esc(m.name)}${m.unit ? ` (${esc(m.unit)})` : ""}</option>`)
      .join("");
  }
  const items = await api(`${API}/proposals`);
  $("#proposals").innerHTML = items.length ? items.map((p) => {
    const metric = p.metric || Object.keys(p.predicted || {})[0] || "";
    const obj = metric.startsWith("dG") ? `|${metric}|` : metric;
    const pred = p.predicted || {};
    const actions = [];
    if (p.status === "proposed") {
      actions.push(`<button class="btn primary" type="button" data-promote="${esc(p.id)}" data-status="approved">承認</button>`);
      actions.push(`<button class="btn" type="button" data-promote="${esc(p.id)}" data-status="rejected">却下</button>`);
      if (p.runnable === true) actions.push(`<span class="dim small">承認すると実行できます</span>`);
    }
    if (p.runnable === true && p.status === "approved") {
      actions.push(`<button class="btn primary" type="button" data-run-proposal="${esc(p.id)}">実行</button>`);
    }
    const actionHtml = actions.length ? `<div class="card-actions">${actions.join("")}</div>` : "";
    return `<article class="card">
      <span class="status ${esc(p.status)}">${esc(p.status)}</span>
      <h3>${esc(p.title)}</h3>
      <div class="pred">${esc(obj)} = ${esc(fmt(pred[metric]))}${pred.sd != null ? ` ± ${esc(fmt(pred.sd))}` : ""}</div>
      <p>${esc(p.rationale || "")}</p>
      ${actionHtml}
    </article>`;
  }).join("") : `<div class="empty">提案はありません（<code>mi propose</code>）</div>`;
}

async function runProposal(id, btn) {
  if (btn) btn.disabled = true;
  try {
    const data = await api(`${API}/proposals/${encodeURIComponent(id)}/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({})),
    });
    toast(`ジョブ ${(data.job && data.job.id) || ""} を投入しました`);
    activate(ensureTab("jobs", "main", "ジョブ"));
  } catch (err) {
    if (err.status === 403) toast(`承認が必要: ${err.message}`);
    else toast(err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function promoteProposal(id, status) {
  try {
    await api(`${API}/proposals/promote`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ id, status })),
    });
    await loadProposals();
  } catch (err) {
    toast(`失敗しました: ${err.message}`);
  }
}

async function generateProposals() {
  const metric = $("#propose-metric").value;
  const n = parseInt($("#propose-n").value, 10) || 5;
  const btn = $("#propose-btn");
  btn.disabled = true;
  try {
    const data = await api(`${API}/propose`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ metric: metric || undefined, n })),
    });
    const written = data.written || [];
    const count = written.length || (data.proposals || []).length;
    toast(`${count} 件の提案を生成しました`);
    await loadProposals();
  } catch (err) {
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
}

async function loadJobs() {
  const jobs = await api(`${API}/jobs`);
  const selectedId = state.jobsDetailId;
  $("#jobs").innerHTML = jobs.length ? `<table><thead><tr><th>id</th><th>stage</th><th>状態</th><th>exit</th></tr></thead><tbody>` +
    jobs.map((j) => `<tr data-job="${esc(j.id)}" class="job-row${j.id === selectedId ? " selected" : ""}"><td class="mono">${esc(j.id)}</td><td>${esc(j.stage)}</td><td>${esc(j.status)}</td><td class="num">${j.exit_code ?? "—"}</td></tr>`).join("") +
    `</tbody></table>` : `<div class="empty">ジョブはありません</div>`;
  if (selectedId) {
    const current = jobs.find((j) => j.id === selectedId);
    if (current) {
      await renderJobDetail(current);
      if (current.status === "queued" || current.status === "running") {
        startJobPoll(selectedId);
      } else {
        stopJobPoll();
      }
    } else {
      state.jobsDetailId = null;
      $("#job-detail").innerHTML = "";
      stopJobPoll();
    }
  }
}

async function renderJobDetail(j) {
  let detail = j;
  try {
    detail = await api(`${API}/jobs/${encodeURIComponent(j.id)}`);
  } catch { /* use list payload */ }
  const fmtTime = (t) => t ? new Date(t * 1000).toLocaleString("ja-JP") : "—";
  const logLines = (detail.log || []).slice(-200);
  const errBlock = detail.error ? `<div class="job-err"><strong>エラー:</strong> ${esc(detail.error)}</div>` : "";
  const logBlock = logLines.length
    ? `<pre class="job-log" aria-live="polite">${esc(logLines.join("\n"))}</pre>`
    : `<p class="dim small">ログはまだありません</p>`;
  $("#job-detail").innerHTML = `
    <div class="job-detail-head">
      <h3>ジョブ ${esc(detail.id)}</h3>
      <button type="button" class="link-btn" id="job-detail-close" aria-label="閉じる">✕</button>
    </div>
    <dl class="job-meta">
      <div><dt>状態</dt><dd>${esc(detail.status)}</dd></div>
      <div><dt>ステージ</dt><dd>${esc(detail.stage)}</dd></div>
      <div><dt>開始</dt><dd>${fmtTime(detail.started_at)}</dd></div>
      <div><dt>終了</dt><dd>${fmtTime(detail.finished_at)}</dd></div>
      <div><dt>exit</dt><dd class="num">${detail.exit_code ?? "—"}</dd></div>
    </dl>
    ${errBlock}
    <h4>ログ（最大 ${logLines.length} 行）</h4>
    ${logBlock}`;
}

function startJobPoll(jobId) {
  stopJobPoll();
  state.jobsPollTimer = setInterval(async () => {
    if (!state.active || !state.active.startsWith("jobs:")) { stopJobPoll(); return; }
    try {
      const j = await api(`${API}/jobs/${encodeURIComponent(jobId)}`);
      await renderJobDetail(j);
      if (j.status !== "queued" && j.status !== "running") stopJobPoll();
    } catch { stopJobPoll(); }
  }, 2000);
}

function stopJobPoll() {
  if (state.jobsPollTimer) { clearInterval(state.jobsPollTimer); state.jobsPollTimer = null; }
}

/* ---------------------------------------------------------------- home */

async function loadHome() {
  let data;
  try {
    data = await api(`${API}/overview`);
  } catch (err) {
    $("#home-title").textContent = "Raraiya";
    $("#home-sub").textContent = `読み込めません: ${err.message}`;
    return;
  }

  $("#home-title").textContent = data.project;
  const bits = [data.workspace !== data.project ? data.workspace : null,
                `${data.records} 記録`, `${data.metrics} 指標`]
    .filter(Boolean);
  $("#home-sub").textContent = bits.join(" · ");

  const actor = data.actor || {};
  const stat = (n, label, hint = "") =>
    `<div class="home-stat"><div class="n">${esc(n)}</div>
       <div class="l">${esc(label)}</div>${hint ? `<div class="h">${esc(hint)}</div>` : ""}</div>`;

  $("#home-stats").innerHTML = [
    stat(data.records, "記録"),
    stat(data.stages.length, "ステージ", data.stages.join(" · ") || "未定義"),
    stat(data.proposals.pending, "承認待ちの提案"),
    stat(data.jobs.running, "実行中ジョブ"),
    stat(data.agent.connected ? "接続中" : "未接続", "エージェント"),
    stat(actor.name || "unknown", "操作者", actor.source || ""),
  ].join("");

  const hasRecords = data.records > 0;
  const steps = [];
  if (!hasRecords) {
    steps.push(["<code>mi ingest &lt;stage&gt;</code> で既存の出力を取り込む",
                "または <code>mi run &lt;stage&gt;</code> で計算を回す"]);
  }
  if (!data.proposals.total) {
    steps.push(["<code>mi propose --metric …</code> で次の候補を出す",
                "記録が5件以上あると動きます"]);
  }
  if (!data.agent.connected) {
    steps.push(["<code>mi serve --agent 'pi --mode rpc'</code> で AI を接続",
                "右のチャット欄から依頼できるようになります"]);
  }
  if (data.notes.length === 0) {
    steps.push(["ノートタブで実験ノートを書く",
                "<code>{{dG_H}}</code> のように書くと記録の値が入ります"]);
  }
  if (!steps.length) {
    steps.push(["<code>mi propose</code> で次の実験を提案させる", ""]);
    steps.push(["<code>mi report</code> でノートとスライドを生成", ""]);
  }
  const firstStep = hasRecords
    ? `<li><button type="button" class="step-action" data-goto="records">記録を見る</button><span class="dim small">${data.records} 件の計算結果から探す</span></li>`
    : "";
  $("#home-steps").innerHTML = firstStep + steps.map(([a, b]) =>
    `<li><span>${a}</span>${b ? `<span class="dim small">${b}</span>` : ""}</li>`).join("");

  $("#home-recent").innerHTML = data.recent_records.length
    ? data.recent_records.map((r) => `
        <li><button class="home-link" data-record="${esc(r.record)}">
          <span class="mono">${esc(r.record)}</span>
          <span class="dim small">${esc(r.stage || "")}</span>
        </button></li>`).join("")
    : `<li class="dim small">まだ記録がありません</li>`;

  $("#home-metrics").innerHTML = data.metric_names.length
    ? data.metric_names.map((m) => `
        <li><button class="home-link" data-metric="${esc(m.name)}">
          <span>${esc(m.name)}</span>
          <span class="dim small">${esc(m.unit || "")} · ${m.count}</span>
        </button></li>`).join("")
    : `<li class="dim small">指標がありません</li>`;

  const todo = [];
  if (data.proposals.pending) {
    todo.push(`<li><button class="home-link" data-goto="proposals">未処理の提案 ${data.proposals.pending} 件</button></li>`);
  }
  if (data.jobs.running) {
    todo.push(`<li><button class="home-link" data-goto="jobs">実行中 ${data.jobs.running} 件</button></li>`);
  }
  if (data.notes.length) {
    todo.push(`<li><button class="home-link" data-goto="notes">ノート ${data.notes.length} 件（最新: ${esc(data.notes[0].title)}）</button></li>`);
  }
  if (!data.writable) {
    todo.push(`<li class="dim small">読み取り専用で起動中（--allow-write で編集可）</li>`);
  }
  $("#home-todo").innerHTML = todo.length ? todo.join("") : `<li class="dim small">なし</li>`;
}

/* ---------------------------------------------------------------- notes */

const noteState = { items: [], active: null, draft: null };

async function loadNotes() {
  noteState.items = await api(`${API}/notes`);
  const box = $("#note-items");
  box.innerHTML = noteState.items.length
    ? noteState.items.map((n) => `
        <button class="note-item ${noteState.active === n.id ? "active" : ""}" data-note="${esc(n.id)}">
          ${esc(n.title)}
          <span class="meta">${esc(n.created || "")} · ${esc(n.author)}</span>
        </button>`).join("")
    : `<p class="dim" style="padding:8px">まだノートはありません</p>`;
  if (noteState.active) await openNote(noteState.active);
}

async function openNote(id) {
  noteState.active = id;
  document.querySelectorAll("[data-note]").forEach((b) =>
    b.classList.toggle("active", b.dataset.note === id));
  const note = await api(`${API}/notes/${encodeURIComponent(id)}`);
  $("#note-title").value = note.title;
  $("#note-body").value = note.body;
  renderNotePreview(note.rendered);
  setNoteMode("preview");
}

function setNoteMode(mode) {
  const preview = mode !== "edit";
  $("#note-body").hidden = preview;
  $("#note-preview").hidden = !preview;
  $("#note-mode-preview").setAttribute("aria-pressed", String(preview));
  $("#note-mode-edit").setAttribute("aria-pressed", String(!preview));
  $("#note-mode-preview").classList.toggle("primary", preview);
  $("#note-mode-edit").classList.toggle("primary", !preview);
}

function renderNotePreview(rendered) {
  const box = $("#note-preview");
  if (!rendered) { box.hidden = true; return; }
  box.hidden = false;
  // The note is Markdown; render it like an article, not as preformatted text.
  let html = `<article class="note-article">${renderMarkdown(rendered.body || "")}</article>`;
  if (rendered.unresolved && rendered.unresolved.length) {
    html += `<div class="note-unresolved" role="status">未解決の参照: ${rendered.unresolved.map(esc).join(", ")}</div>`;
  }
  box.innerHTML = html;
}

async function saveNote() {
  const id = noteState.active;
  const title = $("#note-title").value.trim();
  const body = $("#note-body").value;
  if (!id) {
    const created = await api(`${API}/notes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ title: title || "無題", body })),
    });
    noteState.active = created.id;
  } else {
    await api(`${API}/notes/${encodeURIComponent(id)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ title, body })),
    });
  }
  toast("ノートを保存しました");
  await loadNotes();
}

async function newNote() {
  const created = await api(`${API}/notes`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(scope({ title: "新しいノート", body: "" })),
  });
  noteState.active = created.id;
  $("#note-title").value = created.title;
  $("#note-body").value = "";
  $("#note-preview").hidden = true;
  setNoteMode("edit");
  await loadNotes();
  $("#note-body").focus();
}

/* ---------------------------------------------------------------- workspace (roots) */

async function openWorkspaceDialog() {
  const data = await api(`${API}/workspaces`);
  $("#ws-path").textContent = state.status?.root || "";
  $("#ws-roots").innerHTML = (data.roots || []).map((r) => `
    <li>
      <button class="root" data-root="${esc(r.id)}" aria-current="${r.active}">
        ${esc(r.name)}${r.active ? " ✓" : ""}
        <span class="p mono">${esc(r.path)}</span>
        ${r.ok ? "" : `<span class="bad">${esc(r.error)}</span>`}
      </button>
    </li>`).join("");
  renderWorkspaceMembers();
  if (!picker.path) {
    const home = (data.roots.find((r) => r.active) || {}).path || "";
    await browse(home ? home.replace(/\/[^/]+$/, "") : "").catch(() => {});
  }
  $("#ws-dialog").showModal();
  $("#ws-btn").setAttribute("aria-expanded", "true");
}

const picker = { path: "", parent: null };

async function browse(path = "") {
  const data = await api(`${API}/workspaces/browse?path=${encodeURIComponent(path)}`);
  picker.path = data.path;
  picker.parent = data.parent;
  $("#pick-path").value = data.path;
  $("#pick-up").disabled = !data.parent;
  const entries = data.entries || [];
  $("#pick-list").innerHTML = entries.length
    ? entries.map((e) => `
        <li>
          <button class="pick-item" data-pick="${esc(e.path)}" data-manifest="${e.manifest}">
            <span class="ic">${e.workspace ? "◆" : e.manifest ? "●" : "▸"}</span>
            <span class="nm">${esc(e.name)}</span>
            ${e.workspace ? `<span class="tag">workspace</span>`
              : e.manifest ? `<span class="tag">project</span>` : ""}
          </button>
        </li>`).join("")
    : `<li class="dim small" style="padding:8px">サブディレクトリはありません</li>`;
  $("#pick-status").textContent = "";
}

async function openPickerAt(path) {
  await browse(path);
}

async function switchWorkspace(id) {
  await api(`${API}/workspaces/activate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id }),
  });
  await resetToProject();
  await openWorkspaceDialog();
  toast(`${id} に切り替えました`);
}

async function openWorkspace(path) {
  await api(`${API}/workspaces/open`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
  await openWorkspaceDialog();
  toast(`${path} を開きました`);
}

async function resetToProject() {
  state.root = "";
  state.project = "";
  state.tabs = [];
  state.metrics = [];
  state.open = {};
  state.series = null;
  $("#tree").innerHTML = "";
  await loadProject("");
  await loadTree();
  initTabsNav();
}

/* ---------------------------------------------------------------- workspace */

function renderWorkspaceMembers() {
  $("#ws-members").innerHTML = (state.members || []).map((m) => `
    <li>
      <button class="ws-open nm mono" type="button" data-ws-project="${esc(m.name)}" aria-current="${m.name === (state.status?.project || '') ? 'true' : 'false'}" ${m.ok ? '' : 'disabled'} title="このプロジェクトに切り替え">${esc(m.name)}</button>
      ${m.ok ? `<span class="dim">${esc(m.plugin)}</span>`
             : `<span class="bad">${esc(m.error)}</span>`}
      <button class="link-btn" data-ws-remove="${esc(m.name)}" title="外す">✕</button>
    </li>`).join("");
}

async function addWorkspaceMember(name) {
  await api(`${API}/workspace/members`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  await loadProject(state.project);
  await openWorkspaceDialog();
  await loadTree();
  toast(`${name} を追加しました`);
}

async function removeWorkspaceMember(name) {
  await api(`${API}/workspace/members/${encodeURIComponent(name)}/remove`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  await loadProject(state.project);
  await openWorkspaceDialog();
  await loadTree();
  toast(`${name} を外しました`);
}

async function switchProject(name) {
  const member = (state.members || []).find((m) => m.name === name);
  if (!member || !member.ok) return;
  await loadProject(name);
  state.tabs = [];
  state.metrics = [];
  state.open = {};
  await loadTree();
  initTabsNav();
  $("#ws-dialog").close();
  $("#ws-btn").setAttribute("aria-expanded", "false");
  toast(`${name} に切り替えました`);
}

function handleChatEvent(ev) {
  const payload = ev.payload || {};
  switch (ev.kind) {
    case "chat.delta":
      appendDelta(payload.text || "");
      break;
    case "chat.tool":
      if (payload.phase === "start") { endAssistantMessage(); addToolCard(payload); }
      break;
    case "chat.turn":
      endAssistantMessage();
      break;
    case "chat.approval":
      renderApproval(payload);
      break;
    case "chat.error":
      addMsg("assistant", payload.message || "エラー", "error");
      break;
    case "chat.stop":
      renderStopNotice(payload);
      break;
    case "chat.done":
    case "chat.agent_end": {
      state.assistant.streaming = false;
      endAssistantMessage();
      setAssistantBusy(false);
      void refreshAssistantState().then(updateAssistantLastText);
      break;
    }
    case "agent.exited":
      state.assistant.streaming = false;
      setAssistantBusy(false);
      if (payload.error) addMsg("assistant", payload.error, "error");
      void refreshAssistantState();
      break;
    case "agent.started":
      void refreshAssistantState();
      void loadSideSessions();
      break;
    case "chat.notice":
      /* approvals v2 surface via chat.approval; notices are informational */
      break;
  }
}

/* ---------------------------------------------------------------- monitoring */

const MAX_OPS = 100;
const OPS_KIND = {
  "job.anomaly": { label: "異常", cls: "anomaly" },
  "job.diagnosis": { label: "診断", cls: "diagnosis" },
  "recovery.adopted": { label: "復帰", cls: "recovery" },
  "recovery.finished": { label: "復帰", cls: "recovery" },
  "recovery.reconciled": { label: "復帰", cls: "recovery" },
};

function handleOpsEvent(ev) {
  const info = OPS_KIND[ev.kind];
  if (!info) return;
  const p = ev.payload || {};
  const subject = p.id || p.exec || "";
  let detail = "";
  switch (ev.kind) {
    case "job.anomaly":
      detail = p.detail ? `${p.anomaly || ""}: ${p.detail}` : (p.anomaly || "");
      break;
    case "job.diagnosis":
      detail = p.reply || (p.skipped ? "スキップ" : (p.budget != null ? `budget ${p.budget}` : ""));
      break;
    case "recovery.adopted":
      detail = `${p.stage || ""}/${p.action || ""} (adopted)`;
      break;
    case "recovery.finished":
      detail = `${p.stage || ""}/${p.action || ""} → ${p.reason || ""}${p.records != null ? ` (${p.records} records)` : ""}`;
      break;
    case "recovery.reconciled":
      detail = `${p.stage || ""}/${p.action || ""} → ${p.reason || ""}`;
      break;
  }
  const entry = {
    time: new Date(),
    kind: ev.kind,
    label: info.label,
    cls: info.cls,
    subject,
    detail,
  };
  state.monitoring.events.unshift(entry);
  if (state.monitoring.events.length > MAX_OPS) state.monitoring.events.length = MAX_OPS;

  const isMonitoringActive = state.active && state.active.startsWith("monitoring:");
  if (isMonitoringActive) {
    renderOpsList();
  } else {
    state.monitoring.unseen++;
  }
  renderTabs();
}

function renderOpsList() {
  const list = $("#ops-list");
  if (!list) return;
  const events = state.monitoring.events;
  const count = $("#ops-count");
  if (count) count.textContent = events.length ? `${events.length} 件` : "";
  if (!events.length) {
    list.innerHTML = `<li class="ops-empty">異常や復帰の記録はありません</li>`;
    return;
  }
  list.innerHTML = events.map((e) => {
    const t = e.time;
    const hh = String(t.getHours()).padStart(2, "0");
    const mm = String(t.getMinutes()).padStart(2, "0");
    const ss = String(t.getSeconds()).padStart(2, "0");
    return `<li class="ops-item">
      <time class="ops-time">${hh}:${mm}:${ss}</time>
      <span class="ops-badge ${esc(e.cls)}">${esc(e.label)}</span>
      <span class="ops-subject mono">${esc(e.subject)}</span>
      <span class="ops-detail">${esc(e.detail)}</span>
    </li>`;
  }).join("");
}

/* ---------------------------------------------------------------- settings */

const cfg = { state: null, view: "form" };
const agent = { data: null };

async function loadSettings() {
  cfg.state = await api(`${API}/settings`);
  renderProjectForm();
  renderTargets();
  renderStages();
  $("#raw-toml").value = cfg.state.raw;
  $("#raw-status").textContent = "";
  document.querySelectorAll(".seg-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === cfg.view));
  $("#settings-form").hidden = cfg.view !== "form";
  $("#settings-raw").hidden = cfg.view !== "raw";
  await loadAgentConfig();
}

async function loadAgentConfig() {
  try {
    agent.data = await api(`${API}/agent`);
    renderAgentForm();
  } catch (err) {
    toast(`エージェント設定の読み込みに失敗: ${err.message}`);
  }
}

// A "custom" kind is a cloud entry with a URL we did not know about: Pi needs
// baseUrl + api for any provider id it does not ship, so the form asks for both
// and the server stores it as kind="cloud" with an unknown provider id.
const AGENT_KIND_LABEL = { none: "未設定", cloud: "クラウド", local: "ローカル" };
// The provider list ends with this sentinel; choosing it reveals the URL
// fields. One list instead of a third radio: "which endpoint" is one
// question, and three radio buttons made it look like two.
const AGENT_OTHER = "__other__";

function renderAgentForm() {
  if (!agent.data) return;
  const { config, probe, cloud, local, agent: agentStatus } = agent.data;
  const statusEl = $("#agent-status");
  // A cloud config whose provider is not one we ship was entered by URL.
  const isCustom = config.kind === "cloud" && config.base_url
    && !cloud.some((p) => p.id === config.provider);
  const shownKind = config.kind;
  const kindLabel = AGENT_KIND_LABEL[shownKind] || "未設定";
  const connected = agentStatus.connected ? "接続中" : "未接続";
  const connectedClass = agentStatus.connected ? "agent-connected" : "agent-disconnected";
  statusEl.innerHTML = `
    <span class="agent-status-line">
      <strong>種類:</strong> ${esc(kindLabel)}
      ${config.model ? ` / <strong>モデル:</strong> ${esc(config.model)}` : ""}
      <span class="tag ${connectedClass}">${esc(connected)}</span>
    </span>
  `;

  const warningEl = $("#agent-warning");
  if (config.applied && !config.applied.ok && config.applied.reason) {
    warningEl.textContent = config.applied.reason;
    warningEl.hidden = false;
  } else {
    warningEl.hidden = true;
  }

  // Stored credentials, hints only. Listing them is what lets you switch back
  // to a provider whose key is already kept without retyping it.
  const keystore = $("#agent-keystore");
  const keyList = $("#agent-key-list");
  const keys = agent.data.keys || [];
  if (keys.length) {
    keystore.hidden = false;
    keyList.innerHTML = keys.map((k) => {
      const mark = k.in_use ? "使用中" : "";
      const legacy = k.legacy ? "旧形式" : "";
      const badge = [mark, legacy].filter(Boolean).join(" · ");
      return `<li class="agent-key-item">
        <button type="button" class="agent-key-use" data-key-id="${esc(k.id)}" data-key-legacy="${k.legacy ? "1" : ""}">${esc(k.id)}</button>
        <span class="agent-key-hint mono">${esc(k.hint)}</span>
        ${badge ? `<span class="tag">${esc(badge)}</span>` : ""}
      </li>`;
    }).join("");
  } else {
    keystore.hidden = true;
    keyList.innerHTML = "";
  }

  // Populate cloud presets.
  const cloudProvider = $("#agent-cloud-provider");
  cloudProvider.innerHTML = cloud.map((p) =>
    `<option value="${esc(p.id)}" ${p.id === config.provider && !isCustom ? "selected" : ""}>${esc(p.label)}</option>`
  ).join("") + `<option value="${AGENT_OTHER}" ${isCustom ? "selected" : ""}>その他（URL を直接指定）</option>`;

  // Populate local presets.
  const localPreset = $("#agent-local-preset");
  localPreset.innerHTML = local.map((p) =>
    `<option value="${esc(p.id)}" data-url="${esc(p.baseUrl)}">${esc(p.label)}</option>`
  ).join("");

  // Fill form fields.
  $("#agent-cloud-model").value = config.kind === "cloud" ? (config.model || "") : "";
  $("#agent-cloud-key").value = "";
  $("#agent-cloud-key-status").textContent = config.has_key ? "設定済み" : "";
  $("#agent-local-url").value = config.kind === "local" ? config.base_url : "";
  $("#agent-local-model").value = config.kind === "local" ? config.model : "";
  $("#agent-local-key").value = "";
  $("#agent-custom-provider").value = isCustom ? config.provider : "";
  $("#agent-custom-url").value = isCustom ? config.base_url : "";
  $("#agent-custom-api").value = isCustom ? (config.api || "openai-completions") : "openai-completions";
  $("#agent-custom-fields").hidden = !isCustom;

  // Set radio buttons.
  const radios = document.querySelectorAll('input[name="agent-kind"]');
  radios.forEach((r) => {
    r.checked = r.value === shownKind;
  });
  toggleAgentKind(shownKind);

  // Show/hide readonly hint.
  const form = $("#agent-form");
  if (agent.data.writable === false) {
    form.querySelectorAll("input, select, button").forEach((el) => el.disabled = true);
    const hint = document.createElement("p");
    hint.className = "dim small";
    hint.textContent = "読み取り専用モードです。";
    if (!form.querySelector(".agent-readonly-hint")) {
      hint.classList.add("agent-readonly-hint");
      form.appendChild(hint);
    }
  }
}

function toggleAgentKind(kind) {
  $("#agent-cloud").hidden = kind !== "cloud";
  $("#agent-local").hidden = kind !== "local";
  $("#agent-local-hint").hidden = kind !== "local";
  $("#agent-custom-fields").hidden =
    $("#agent-cloud-provider").value !== AGENT_OTHER;
}

async function saveAgentConfig(action, extra = {}) {
  const saveBtn = $("#agent-save");
  const probeBtn = $("#agent-probe");
  const clearKeyBtn = $("#agent-clear-key");
  const clearBtn = $("#agent-clear");
  const buttons = [saveBtn, probeBtn, clearKeyBtn, clearBtn];
  buttons.forEach((b) => b.disabled = true);
  try {
    const body = { action, ...extra };
    if (action === "cloud") {
      const picked = $("#agent-cloud-provider").value;
      body.provider = picked === AGENT_OTHER
        ? $("#agent-custom-provider").value.trim()
        : picked;
      if (picked === AGENT_OTHER) {
        body.base_url = $("#agent-custom-url").value.trim();
        body.api = $("#agent-custom-api").value;
      }
      body.model = $("#agent-cloud-model").value.trim();
      const key = $("#agent-cloud-key").value.trim();
      if (key) body.key = key;
    } else if (action === "local") {
      body.base_url = $("#agent-local-url").value.trim();
      body.model = $("#agent-local-model").value.trim();
      const key = $("#agent-local-key").value.trim();
      if (key) body.key = key;
    }
    agent.data = await api(`${API}/agent`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    renderAgentForm();
    toast("エージェント設定を保存しました");
  } catch (err) {
    toast(`保存に失敗: ${err.message}`);
  } finally {
    buttons.forEach((b) => b.disabled = false);
  }
}

async function probeAgent() {
  const probeBtn = $("#agent-probe");
  probeBtn.disabled = true;
  const resultEl = $("#agent-probe-result");
  resultEl.textContent = "確認中…";
  try {
    // First apply to Pi's settings, then re-read.
    await api(`${API}/agent`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "apply" }),
    });
    agent.data = await api(`${API}/agent`);
    const { probe } = agent.data;
    if (probe.ok) {
      resultEl.innerHTML = `<span class="agent-probe-ok">✓ ${esc(probe.note || probe.http || "接続可能")}</span>`;
    } else {
      resultEl.innerHTML = `<span class="agent-probe-err">✗ ${esc(probe.error || "接続不可")}</span>`;
    }
    renderAgentForm();
  } catch (err) {
    resultEl.innerHTML = `<span class="agent-probe-err">✗ ${esc(err.message)}</span>`;
  } finally {
    probeBtn.disabled = false;
  }
}

function initAgentForm() {
  const form = $("#agent-form");
  if (!form) return;

  // Radio buttons toggle the kind.
  form.querySelectorAll('input[name="agent-kind"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      if (radio.checked) toggleAgentKind(radio.value);
    });
  });

  // Local preset fills the URL.
  $("#agent-local-preset").addEventListener("change", (ev) => {
    const opt = ev.target.selectedOptions[0];
    if (opt && opt.dataset.url) {
      $("#agent-local-url").value = opt.dataset.url;
    }
  });

  // Buttons.
  $("#agent-save").addEventListener("click", () => {
    const kind = document.querySelector('input[name="agent-kind"]:checked')?.value;
    if (!kind) {
      toast("種類を選択してください");
      return;
    }
    void saveAgentConfig(kind);
  });

  $("#agent-probe").addEventListener("click", () => void probeAgent());

  // "connect first, pick a model second": save what is on screen, ask the
  // endpoint what it serves, and fill the datalist. Empty model is allowed, so
  // this works before you know the id.
  const listModels = async (button, note) => {
    button.disabled = true;
    note.textContent = "取得中…";
    try {
      const kind = document.querySelector('input[name="agent-kind"]:checked')?.value || "cloud";
      await saveAgentConfig(kind);
      const got = await api(`${API}/agent/models`);
      const ids = got.models || [];
      $("#agent-model-options").innerHTML = ids.map((m) => `<option value="${esc(m)}"></option>`).join("");
      note.textContent = ids.length
        ? `${ids.length} 件。入力欄で選択できます。`
        : "一覧を返さないエンドポイントです。モデル名を直接入力してください。";
      if (ids.length && !$("#" + (kind === "local" ? "agent-local-model" : "agent-cloud-model")).value) {
        note.textContent += " 候補: " + ids.slice(0, 3).join(", ");
      }
    } catch (err) {
      note.textContent = "";
      toast(`取得に失敗: ${err.message}`);
    } finally {
      button.disabled = false;
    }
  };
  $("#agent-list-models").addEventListener("click", () =>
    void listModels($("#agent-list-models"), $("#agent-models-note")));
  $("#agent-list-models-local").addEventListener("click", () =>
    void listModels($("#agent-list-models-local"), $("#agent-models-note-local")));

  $("#agent-key-list").addEventListener("click", (ev) => {
    const btn = ev.target.closest(".agent-key-use");
    if (!btn || btn.dataset.keyLegacy) return;
    const id = btn.dataset.keyId;
    const select = $("#agent-cloud-provider");
    const isKnown = [...select.options].some((o) => o.value === id);
    if (isKnown) {
      select.value = id;
      $("#agent-custom-fields").hidden = true;
    } else {
      select.value = AGENT_OTHER;
      $("#agent-custom-fields").hidden = false;
      $("#agent-custom-provider").value = id;
    }
    toast(`${id} のキーを使います（保存で確定）`);
  });

  $("#agent-cloud-provider").addEventListener("change", () => {
    $("#agent-custom-fields").hidden = $("#agent-cloud-provider").value !== AGENT_OTHER;
  });

  $("#agent-clear-key").addEventListener("click", () => {
    if (confirm("キーを削除しますか？")) {
      void saveAgentConfig("clear-key");
    }
  });

  $("#agent-clear").addEventListener("click", () => {
    if (confirm("エージェント設定をすべて解除しますか？")) {
      void saveAgentConfig("clear");
    }
  });
}

function field(label, name, value, type = "text", attrs = "") {
  return `<label class="cfg-field">
    <span>${esc(label)}</span>
    <input data-cfg="${esc(name)}" type="${type}" value="${esc(value ?? "")}" ${attrs} />
  </label>`;
}

function renderProjectForm() {
  const p = cfg.state.project || {};
  $("#cfg-project").innerHTML =
    field("名前", "name", p.name) +
    field("プラグイン", "plugin", p.plugin || "generic") +
    field("結果ディレクトリ", "result_dir", p.result_dir || "runs") +
    `<div class="cfg-actions"><button class="btn primary" type="button" data-save="project">プロジェクトを保存</button></div>`;
}

function renderTargets() {
  const targets = cfg.state.targets || {};
  $("#cfg-targets").innerHTML = Object.values(targets).map((t) => {
    const builtin = t.name === "local";
    return `<div class="cfg-block" data-target="${esc(t.name)}">
      <div class="cfg-block-head">
        <strong>${esc(t.name)}</strong>
        <span class="tag">${esc(t.kind)}</span>
        ${builtin ? `<span class="dim small">組み込み</span>`
                  : `<button class="link-btn" data-remove-target="${esc(t.name)}" title="削除">✕</button>`}
      </div>
      <div class="cfg-grid">
        ${builtin ? "" : field("kind", "kind", t.kind)}
        ${field("host", "host", t.host)}
        ${field("workdir", "workdir", t.workdir)}
        ${builtin ? "" : field("prefix（空白区切り）", "prefix", (t.prefix || []).join(" "))}
      </div>
      ${builtin ? "" : `<div class="cfg-actions"><button class="btn" type="button" data-save-target="${esc(t.name)}">保存</button></div>`}
    </div>`;
  }).join("");
}

function renderStages() {
  const stages = cfg.state.stages || {};
  const targets = Object.keys(cfg.state.targets || {});
  $("#cfg-stages").innerHTML = Object.keys(stages).length
    ? Object.values(stages).map((st) => `<div class="cfg-block" data-stage="${esc(st.name)}">
        <div class="cfg-block-head">
          <strong>${esc(st.name)}</strong>
          ${st.heavy ? `<span class="tag">heavy</span>` : ""}
          ${st.gpu ? `<span class="tag">gpu ${esc(st.gpu)}</span>` : ""}
          <button class="link-btn" data-remove-stage="${esc(st.name)}" title="削除">✕</button>
        </div>
        <div class="cfg-grid">
          ${field("コマンド", "cmd", st.cmd)}
          <label class="cfg-field"><span>実行先</span>
            <select data-cfg="target">
              ${targets.map((t) => `<option value="${esc(t)}" ${t === st.target ? "selected" : ""}>${esc(t)}</option>`).join("")}
            </select>
          </label>
          ${field("依存（空白区切り）", "deps", (st.deps || []).join(" "))}
          ${field("plugin", "plugin", st.plugin)}
          ${field("推定分/件", "est_min_per_item", st.est_min_per_item, "number", 'step="0.1" min="0"')}
          ${field("GPU", "gpu", st.gpu, "number", 'step="1" min="0"')}
          <label class="cfg-field check">
            <input data-cfg="heavy" type="checkbox" ${st.heavy ? "checked" : ""} />
            <span>heavy（承認必須）</span>
          </label>
        </div>
        <div class="cfg-actions"><button class="btn" type="button" data-save-stage="${esc(st.name)}">保存</button></div>
      </div>`).join("")
    : `<p class="dim">ステージがありません。下から追加してください。</p>`;
}

function readBlock(el) {
  const values = {};
  el.querySelectorAll("[data-cfg]").forEach((input) => {
    const key = input.dataset.cfg;
    if (input.type === "checkbox") values[key] = input.checked;
    else if (input.type === "number") values[key] = input.value === "" ? "" : Number(input.value);
    else values[key] = input.value;
  });
  return values;
}

async function saveSettings(body) {
  Object.assign(body, scope());
  body.sha256 = cfg.state.sha256;
  try {
    cfg.state = await api(`${API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    await loadSettings();
    toast("設定を保存しました");
  } catch (err) {
    $("#raw-status").textContent = err.message;
    toast(`保存できません: ${err.message}`);
  }
}

async function saveRawToml() {
  const text = $("#raw-toml").value;
  try {
    cfg.state = await api(`${API}/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ kind: "raw", raw: text, sha256: cfg.state.sha256 })),
    });
    $("#raw-status").textContent = "保存しました";
    toast("mi.toml を保存しました");
  } catch (err) {
    $("#raw-status").textContent = err.message;
    toast(`保存できません: ${err.message}`);
  }
}

function initSettings() {
  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.onclick = () => {
      cfg.view = btn.dataset.view;
      document.querySelectorAll(".seg-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
        b.setAttribute("aria-selected", String(b === btn));
      });
      $("#settings-form").hidden = cfg.view !== "form";
      $("#settings-raw").hidden = cfg.view !== "raw";
    };
  });

  $("#settings-form").addEventListener("click", (ev) => {
    const saveProject = ev.target.closest("[data-save='project']");
    if (saveProject) {
      void saveSettings({ kind: "project", values: readBlock($("#cfg-project")) });
      return;
    }
    const saveStage = ev.target.closest("[data-save-stage]");
    if (saveStage) {
      const name = saveStage.dataset.saveStage;
      const block = document.querySelector(`[data-stage="${CSS.escape(name)}"]`);
      void saveSettings({ kind: "stage", name, values: readBlock(block) });
      return;
    }
    const saveTarget = ev.target.closest("[data-save-target]");
    if (saveTarget) {
      const name = saveTarget.dataset.saveTarget;
      const block = document.querySelector(`[data-target="${CSS.escape(name)}"]`);
      void saveSettings({ kind: "target", name, values: readBlock(block) });
      return;
    }
    const removeStage = ev.target.closest("[data-remove-stage]");
    if (removeStage) {
      if (confirm(`${removeStage.dataset.removeStage} を削除しますか？`)) {
        void saveSettings({ kind: "remove-stage", name: removeStage.dataset.removeStage });
      }
      return;
    }
    const removeTarget = ev.target.closest("[data-remove-target]");
    if (removeTarget) {
      if (confirm(`${removeTarget.dataset.removeTarget} を削除しますか？`)) {
        void saveSettings({ kind: "remove-target", name: removeTarget.dataset.removeTarget });
      }
    }
  });

  $("#stage-add").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const name = $("#stage-name").value.trim();
    if (!name) return;
    $("#stage-name").value = "";
    void saveSettings({ kind: "stage", name, values: { cmd: "true", target: "local" } });
  });

  $("#target-add").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const name = $("#target-name").value.trim();
    if (!name) return;
    $("#target-name").value = "";
    void saveSettings({ kind: "target", name, values: { kind: $("#target-kind").value } });
  });

  $("#raw-save").onclick = () => void saveRawToml();

  initAgentForm();
}

/* ---------------------------------------------------------------- assistant */

/* Deliberately minimal Markdown renderer. No external library.
 * Order: fenced code -> inline code -> headings -> lists -> bold -> links ->
 * blank-line paragraphs. All text is escaped first; raw HTML never passes. */
function renderMarkdown(src) {
  if (!src) return "";
  const blocks = [];
  // Fenced code blocks
  let text = src.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push(`<pre><code>${esc(code.replace(/\n$/, ""))}</code></pre>`);
    return `\x00B${blocks.length - 1}\x00`;
  });
  // Escape HTML in remaining text
  text = esc(text);
  // Inline code
  text = text.replace(/`([^`\n]+)`/g, (_, c) => `<code>${c}</code>`);
  // Headings
  text = text.replace(/^(#{1,6})\s+(.+)$/gm, (_, h, t) => `<h${h.length}>${t}</h${h.length}>`);
  // Pipe tables (a header row, a separator row, then body rows). An agent
  // writes these constantly; leaving them as pipes was the worst part of the
  // old rendering.
  text = text.replace(
    /(^|\n)(\|[^\n]*\|\n\|?[ :|-]+\|?\n(?:\|[^\n]*\|(?:\n|$))*)/g,
    (_, pre, block) => {
      const lines = block.trim().split("\n");
      const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const head = cells(lines[0]);
      const rows = lines.slice(2).map(cells);
      const th = head.map((h) => `<th>${h}</th>`).join("");
      const body = rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("");
      return `${pre}<table class="md-table"><thead><tr>${th}</tr></thead><tbody>${body}</tbody></table>`;
    },
  );
  // Unordered lists
  text = text.replace(/(^|\n)((?:[-*]\s+.+(?:\n|$))+)/g, (_, pre, block) => {
    const items = block.trim().split(/\n/).map((l) => `<li>${l.replace(/^[-*]\s+/, "")}</li>`).join("");
    return `${pre}<ul>${items}</ul>`;
  });
  // Ordered lists
  text = text.replace(/(^|\n)((?:\d+\.\s+.+(?:\n|$))+)/g, (_, pre, block) => {
    const items = block.trim().split(/\n/).map((l) => `<li>${l.replace(/^\d+\.\s+/, "")}</li>`).join("");
    return `${pre}<ol>${items}</ol>`;
  });
  // Bold
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  // Links (http/https only)
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    (_, t, u) => `<a href="${u}" rel="noopener noreferrer" target="_blank">${t}</a>`);
  // Blank-line paragraphs
  text = text.split(/\n{2,}/).map((p) => {
    const trimmed = p.trim();
    if (!trimmed) return "";
    if (/^<(h[1-6]|ul|ol|pre|table|blockquote)/.test(trimmed)) return trimmed;
    return `<p>${trimmed.replace(/\n/g, "<br>")}</p>`;
  }).join("\n");
  // Restore code blocks
  text = text.replace(/\x00B(\d+)\x00/g, (_, i) => blocks[Number(i)]);
  return text;
}

function fmtWhen(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function fmtRelativeTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 60) return "たった今";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 時間前`;
  if (diff < 86400 * 30) return `${Math.floor(diff / 86400)} 日前`;
  return d.toLocaleDateString("ja-JP");
}

function addMsg(role, text, cls = "") {
  const div = document.createElement("div");
  div.className = `msg ${role} ${cls}`;
  const who = role === "user" ? "あなた" : role === "tool" ? "ツール" : "アシスタント";
  const body = document.createElement("div");
  body.className = "body";
  if (role === "assistant" && text) {
    body.innerHTML = renderMarkdown(text);
  } else {
    body.textContent = text;
  }
  div.innerHTML = `<div class="who">${who}</div>`;
  div.appendChild(body);
  appendToLog(div);
  return div;
}

let assistantRenderTimer = null;

function appendDelta(text) {
  if (!state.assistant.current) {
    state.assistant.current = addMsg("assistant", "");
    state.assistant.buffer = "";
  }
  state.assistant.buffer = (state.assistant.buffer || "") + text;
  // Render as it grows: an answer that streams for a minute should not be a
  // wall of raw Markdown until it finishes. Debounced so a fast stream does not
  // re-parse on every token.
  if (assistantRenderTimer) return;
  assistantRenderTimer = setTimeout(() => {
    assistantRenderTimer = null;
    renderCurrentAssistant();
  }, 120);
}

function renderCurrentAssistant() {
  const el = state.assistant.current;
  if (!el) return;
  const body = el.querySelector(".body");
  if (!body) return;
  body.innerHTML = renderMarkdown(state.assistant.buffer || "");
  maybeScrollLog();
}

function endAssistantMessage() {
  if (assistantRenderTimer) { clearTimeout(assistantRenderTimer); assistantRenderTimer = null; }
  renderCurrentAssistant();
  state.assistant.current = null;
  state.assistant.buffer = "";
}

function addToolCard(payload) {
  const details = document.createElement("details");
  details.className = "tool-card";
  const summary = document.createElement("summary");
  summary.textContent = payload.name || "ツール";
  details.appendChild(summary);
  const body = document.createElement("div");
  body.className = "tool-card-body";
  if (payload.arguments) {
    try {
      body.textContent = JSON.stringify(payload.arguments, null, 2);
    } catch {
      body.textContent = String(payload.arguments);
    }
  } else {
    body.textContent = "（引数なし）";
  }
  details.appendChild(body);
  details.dataset.toolId = payload.id || "";
  appendToLog(details);
  return details;
}

function renderStopNotice(payload) {
  const reason = payload.reason || "";
  const error = payload.error || "";
  const div = document.createElement("div");
  div.className = "notice-card";
  if (reason === "length") {
    div.textContent = "出力上限に達しました";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn";
    btn.textContent = "続きを要求";
    btn.addEventListener("click", () => {
      void sendAssistant("続きを書いてください");
    });
    div.appendChild(btn);
  } else if (reason === "aborted") {
    div.textContent = "中断しました";
  } else if (reason === "error" || error) {
    div.classList.add("error");
    div.textContent = error || "エラーで停止しました";
    if (/api[_\s-]?key|auth/i.test(error || "")) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn";
      btn.textContent = "設定を開く";
      btn.addEventListener("click", () => {
        activate(ensureTab("settings", "main", "設定"));
      });
      div.appendChild(btn);
    }
  } else {
    div.textContent = "応答完了";
  }
  appendToLog(div);
}

function appendToLog(el) {
  const log = $("#assistant-log");
  log.appendChild(el);
  maybeScrollLog();
}

function maybeScrollLog() {
  const log = $("#assistant-log");
  if (!log) return;
  const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  state.assistant.atBottom = nearBottom;
  if (nearBottom) {
    log.scrollTop = log.scrollHeight;
    $("#assistant-jump").hidden = true;
  } else {
    $("#assistant-jump").hidden = false;
  }
}

async function sendAssistant(text) {
  addMsg("user", text);
  state.assistant.current = null;
  state.assistant.streaming = true;
  setAssistantBusy(true);
  try {
    const data = await api(`${API}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ message: text })),
    });
    if (data.error) {
      const div = document.createElement("div");
      div.className = "notice-card error";
      div.textContent = data.error;
      if (/api[_\s-]?key|auth/i.test(data.error)) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn";
        btn.textContent = "設定を開く";
        btn.addEventListener("click", () => {
          activate(ensureTab("settings", "main", "設定"));
        });
        div.appendChild(btn);
      }
      appendToLog(div);
    }
  } catch (err) {
    const div = document.createElement("div");
    div.className = "notice-card error";
    div.textContent = err.message;
    appendToLog(div);
    setAssistantBusy(false);
  }
}

let busyWatchTimer = null;

function startBusyWatch() {
  stopBusyWatch();
  state.assistant.busyIdle = 0;
  // If a terminal SSE event is lost, the button would say 実行中… forever.
  // The server's own state is authoritative, so ask it while busy.
  busyWatchTimer = setInterval(async () => {
    if (!state.assistant.streaming) { stopBusyWatch(); return; }
    try {
      const st = await api(`${API}/chat/state`);
      if (st.streaming) { state.assistant.busyIdle = 0; return; }
      state.assistant.busyIdle = (state.assistant.busyIdle || 0) + 1;
      if (state.assistant.busyIdle >= 2) {
        state.assistant.streaming = false;
        endAssistantMessage();
        setAssistantBusy(false);
        void refreshAssistantState().then(updateAssistantLastText);
        toast("応答が終了しました");
      }
    } catch { /* transient */ }
  }, 4000);
}

function stopBusyWatch() {
  if (busyWatchTimer) { clearInterval(busyWatchTimer); busyWatchTimer = null; }
}

function setAssistantBusy(busy) {
  const input = $("#assistant-input");
  if (input) input.disabled = false;
  const send = $("#assistant-send");
  if (send) send.textContent = busy ? "実行中…" : "送信";
  const abort = $("#assistant-abort");
  if (abort) abort.hidden = !busy;
  if (busy) startBusyWatch(); else stopBusyWatch();
}

function renderApproval(ev) {
  const card = document.createElement("div");
  card.className = "msg approval";
  const options = ev.method === "select" && ev.options?.length
    ? `<div class="approval-options">${ev.options.map((o, i) =>
        `<button class="btn" data-approve="${esc(ev.id)}" data-value="${esc(o)}">${esc(o)}</button>`).join("")}</div>`
    : `<div class="approval-options">
         <button class="btn primary" data-approve="${esc(ev.id)}" data-confirm="true">許可</button>
         <button class="btn" data-approve="${esc(ev.id)}" data-confirm="false">拒否</button>
       </div>`;
  card.innerHTML = `
    <div class="who">確認</div>
    <div class="body">
      <strong>${esc(ev.title || "確認")}</strong>
      ${ev.message ? `<div class="approval-message">${esc(ev.message)}</div>` : ""}
      ${options}
    </div>`;
  appendToLog(card);
  state.assistant.approvals.set(ev.id, card);
}

async function answerApproval(id, payload) {
  const card = state.assistant.approvals.get(id);
  if (card) {
    card.querySelectorAll("button").forEach((b) => (b.disabled = true));
    const note = document.createElement("div");
    note.className = "dim small";
    note.textContent = payload.confirmed === false ? "拒否しました" : payload.value ?? "回答しました";
    card.querySelector(".body").appendChild(note);
    state.assistant.approvals.delete(id);
  }
  try {
    await api(`${API}/chat/answer`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    toast(err.message);
  }
}

function updateAssistantLastText() {
  const messages = state.assistant.messages || [];
  let text = "";
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role === "assistant" && m.text) { text = m.text; break; }
  }
  state.assistant.lastText = text;
  const btn = $("#assistant-save-note");
  if (btn) btn.disabled = !text.trim();
}

function noteTitleFromText(text) {
  const line = String(text || "").split(/\r?\n/).find((l) => l.trim());
  let title = line ? line.replace(/^\s*#+\s*/, "").trim() : "";
  if (!title) {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    title = `計画 ${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  return title.slice(0, 60);
}

async function saveAssistantNote() {
  const text = state.assistant.lastText || "";
  if (!text.trim()) return;
  const btn = $("#assistant-save-note");
  if (btn) btn.disabled = true;
  const title = noteTitleFromText(text);
  try {
    await api(`${API}/notes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ title, body: text })),
    });
    toast(title);
  } catch (err) {
    toast(err.message);
  } finally {
    if (btn) btn.disabled = !(state.assistant.lastText || "").trim();
  }
}

async function refreshAssistantState() {
  try {
    const st = await api(`${API}/chat/state`);
    state.assistant.connected = st.connected;
    state.assistant.model = st.model;
    state.assistant.session = st.session;
    state.assistant.streaming = st.streaming;
    renderAssistantHeader(st);
    if (st.messages && st.messages.length) {
      renderTranscript(st.messages);
    }
  } catch {
    /* state is cosmetic */
  }
}

function renderAssistantHeader(st) {
  const status = $("#assistant-status");
  if (status) {
    status.textContent = st.connected ? "接続中" : "未接続";
    status.dataset.on = String(st.connected);
  }
  const nameInput = $("#assistant-session-name");
  if (nameInput && st.session) {
    nameInput.value = st.session.name || st.session.id || "";
    nameInput.placeholder = st.session.id ? `セッション ${st.session.id.slice(0, 8)}` : "セッション名";
  }
  const stats = $("#assistant-stats");
  if (stats && st.stats) {
    const s = st.stats;
    const parts = [];
    if (s.tokens?.total) parts.push(`${s.tokens.total} tok`);
    if (s.cost != null) parts.push(`$${Number(s.cost).toFixed(3)}`);
    if (s.contextUsage?.percent != null) parts.push(`文脈 ${Math.round(s.contextUsage.percent)}%`);
    stats.textContent = parts.join(" · ");
  }
  const modelSel = $("#assistant-model");
  if (modelSel && state.assistant.models.length) {
    const current = st.model ? `${st.model.provider}/${st.model.id}` : "";
    modelSel.innerHTML = state.assistant.models.map((m) => {
      const val = `${m.provider}/${m.id}`;
      const label = m.name || m.id;
      return `<option value="${esc(val)}"${val === current ? " selected" : ""}>${esc(label)}</option>`;
    }).join("");
    if (!current) modelSel.value = "";
  }
}

async function loadAssistantModels() {
  try {
    const data = await api(`${API}/chat/models`);
    state.assistant.models = data.models || [];
  } catch {
    state.assistant.models = [];
  }
}

async function loadAssistantTranscript() {
  try {
    const data = await api(`${API}/chat/messages`);
    renderTranscript(data.messages || []);
  } catch {
    /* transcript is cosmetic */
  }
}

function renderTranscript(messages) {
  const log = $("#assistant-log");
  log.innerHTML = "";
  state.assistant.approvals.clear();
  state.assistant.messages = messages;
  for (const m of messages) {
    if (m.role === "user") {
      addMsg("user", m.text || "");
    } else if (m.role === "assistant") {
      if (m.text) addMsg("assistant", m.text);
      if (m.toolCalls?.length) {
        for (const tc of m.toolCalls) {
          const card = addToolCard({ name: tc.name, arguments: tc.arguments, id: tc.id });
          card.dataset.toolId = tc.id || "";
        }
      }
      if (m.stopReason) {
        renderStopNotice({ reason: m.stopReason });
      }
    } else if (m.role === "toolResult") {
      // Attach to the preceding tool card if possible
      const tr = m.toolResult;
      if (tr) {
        const cards = log.querySelectorAll(".tool-card");
        let attached = false;
        for (let i = cards.length - 1; i >= 0; i--) {
          const c = cards[i];
          const body = c.querySelector(".tool-card-body");
          if (body && !c.querySelector(".tool-card-result")) {
            const res = document.createElement("div");
            res.className = "tool-card-result" + (tr.isError ? " tool-card-error" : "");
            res.textContent = tr.text || "";
            body.appendChild(res);
            attached = true;
            break;
          }
        }
        if (!attached) {
          const div = document.createElement("div");
          div.className = "msg tool";
          div.innerHTML = `<div class="who">${esc(tr.name || "ツール結果")}</div>`;
          const body = document.createElement("div");
          body.className = "body";
          body.textContent = tr.text || "";
          if (tr.isError) body.classList.add("tool-card-error");
          div.appendChild(body);
          appendToLog(div);
        }
      }
    }
  }
  state.assistant.atBottom = true;
  log.scrollTop = log.scrollHeight;
  updateAssistantLastText();
}

async function loadAssistant() {
  await loadAssistantModels();
  await refreshAssistantState();
  await loadAssistantTranscript();
}

/* ---------------------------------------------------------------- sidebar */

function setSideTab(name) {
  state.side = name;
  try { localStorage.setItem("mi.side", name); } catch { /* ignore */ }
  document.querySelectorAll(".side-switch button").forEach((b) => {
    b.setAttribute("aria-selected", String(b.dataset.side === name));
  });
  for (const key of ["todo", "sessions", "proposals", "records", "notes", "files", "structure"]) {
    const el = $(`#side-${key}`);
    if (el) el.hidden = key !== name;
  }
  if (name === "todo") void loadSideTodo();
  else if (name === "sessions") void loadSideSessions();
  else if (name === "proposals") void loadSideProposals();
  else if (name === "records") void loadSideRecords();
  else if (name === "notes") void loadSideNotes();
  else if (name === "structure") void loadStructures();
}

async function loadSideSessions() {
  const box = $("#side-sessions");
  if (!box) return;
  box.innerHTML = "";
  const newBtn = document.createElement("button");
  newBtn.type = "button";
  newBtn.className = "side-new";
  newBtn.textContent = "＋ 新しいセッション";
  newBtn.addEventListener("click", async () => {
    try {
      await api(`${API}/chat/new`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      await loadSideSessions();
      await refreshAssistantState();
    } catch (err) {
      toast(err.message);
    }
  });
  box.appendChild(newBtn);
  try {
    const data = await api(`${API}/chat/sessions`);
    state.assistant.sessions = data.sessions || [];
    const current = data.current || "";
    if (!state.assistant.connected && !state.assistant.sessions.length) {
      const empty = document.createElement("div");
      empty.className = "side-empty";
      empty.textContent = "エージェント未接続";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn";
      btn.textContent = "設定";
      btn.addEventListener("click", () => {
        activate(ensureTab("settings", "main", "設定"));
      });
      empty.appendChild(document.createElement("br"));
      empty.appendChild(btn);
      box.appendChild(empty);
      return;
    }
    if (!state.assistant.sessions.length) {
      const empty = document.createElement("div");
      empty.className = "side-empty";
      empty.textContent = "セッションがありません";
      box.appendChild(empty);
      return;
    }
    for (const s of state.assistant.sessions) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "side-row";
      if (s.path === current) row.setAttribute("aria-current", "true");
      const name = s.name || s.id?.slice(0, 8) || "セッション";
      row.innerHTML =
        `<span class="nm">${esc(name)}</span>` +
        `<span class="meta">${esc(fmtRelativeTime(s.updated_at))}</span>` +
        `<span class="x" title="削除" aria-label="削除">✕</span>`;
      row.addEventListener("click", async (ev) => {
        if (ev.target.closest(".x")) {
          ev.stopPropagation();
          if (!confirm("このセッションを削除しますか?")) return;
          try {
            await api(`${API}/chat/session/delete`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: s.path }),
            });
            await loadSideSessions();
          } catch (err) {
            toast(err.message);
          }
          return;
        }
        try {
          await api(`${API}/chat/switch`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: s.path }),
          });
          activate(ensureTab("assistant", "main", "アシスタント"));
          await refreshAssistantState();
          await loadSideSessions();
        } catch (err) {
          toast(err.message);
        }
      });
      box.appendChild(row);
    }
  } catch (err) {
    const empty = document.createElement("div");
    empty.className = "side-empty";
    empty.textContent = `読み込めません: ${err.message}`;
    box.appendChild(empty);
  }
}

async function loadSideRecords() {
  const box = $("#side-records");
  if (!box) return;
  box.innerHTML = "";
  try {
    const data = await api(`${API}/overview`);
    const recent = data.recent_records || [];
    if (!recent.length) {
      box.innerHTML = `<div class="side-empty">記録がありません</div>`;
      return;
    }
    for (const r of recent) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "side-row";
      // The record id already starts with the stage ("screen/chgnet/Ag_100/H"),
      // so showing the stage alone made every row read "screen" and there was no
      // way to tell them apart. Show what varies; keep the stage as the meta.
      const full = r.record || "";
      const stage = r.stage || full.split("/")[0] || "";
      const rest = full.startsWith(stage + "/") ? full.slice(stage.length + 1) : full;
      row.title = `${full}${r.when ? ` · ${fmtWhen(r.when)}` : ""}`;
      row.innerHTML =
        `<span class="nm">${esc(rest || stage)}</span>` +
        `<span class="meta">${esc(r.when ? fmtWhen(r.when) : stage)}</span>`;
      row.addEventListener("click", () => void openRecord(r.record));
      box.appendChild(row);
    }
  } catch (err) {
    box.innerHTML = `<div class="side-empty">読み込めません: ${esc(err.message)}</div>`;
  }
}

async function loadSideNotes() {
  const box = $("#side-notes");
  if (!box) return;
  box.innerHTML = "";
  try {
    const data = await api(`${API}/notes`);
    if (!data.length) {
      box.innerHTML = `<div class="side-empty">ノートがありません</div>`;
      return;
    }
    for (const n of data) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "side-row";
      row.innerHTML =
        `<span class="nm">${esc(n.title || n.id)}</span>` +
        `<span class="meta">${esc(n.author || "")}</span>`;
      row.addEventListener("click", () => {
        activate(ensureTab("notes", "main", "ノート"));
        // The notes pane will load and we select this note
        setTimeout(() => {
          const item = $(`#note-items [data-note="${CSS.escape(n.id)}"]`);
          if (item) item.click();
        }, 50);
      });
      box.appendChild(row);
    }
  } catch (err) {
    box.innerHTML = `<div class="side-empty">読み込めません: ${esc(err.message)}</div>`;
  }
}

function setTodoBadge(total) {
  const btn = document.querySelector('.side-switch button[data-side="todo"]');
  if (!btn) return;
  let badge = btn.querySelector(".side-badge");
  if (total > 0) {
    if (!badge) {
      badge = document.createElement("span");
      badge.className = "side-badge";
      btn.appendChild(badge);
    }
    badge.textContent = String(total);
  } else if (badge) {
    badge.remove();
  }
}

function heatLevel(runs, peak) {
  if (!runs || !peak) return 0;
  return Math.max(1, Math.min(4, Math.ceil((runs / peak) * 4)));
}

async function loadActivity() {
  const strip = $("#activity-heatmap");
  const summary = $("#activity-summary");
  if (!strip || !summary) return;
  try {
    const data = await api(`${API}/activity?days=30`);
    const days = data.days || [];
    const peak = Math.max(0, ...days.map((d) => d.runs || 0));
    strip.innerHTML = "";
    for (const day of days) {
      const level = heatLevel(day.runs || 0, peak);
      const cell = document.createElement("span");
      cell.className = level ? `activity-cell l${level}` : "activity-cell";
      const [, month, date] = (day.date || "").split("-");
      cell.title = `${month || ""}/${date || ""}: ${day.runs || 0} runs・${day.records || 0} records`;
      strip.appendChild(cell);
    }
    const s = data.summary || {};
    strip.setAttribute(
      "aria-label",
      `直近${data.window_days || days.length}日: ${s.active_days || 0}日 / ${s.runs || 0} runs / ${s.records || 0} records`,
    );
    summary.textContent =
      `直近${data.window_days || days.length}日 · 活動${s.active_days || 0}日 · ` +
      `${s.runs || 0} runs · ${s.records || 0} records · ${s.proposals || 0} 提案`;
    strip.hidden = false;
    summary.hidden = false;
  } catch {
    strip.hidden = true;
    summary.hidden = true;
  }
}

async function makePlanDraft() {
  let data;
  try {
    data = await api(`${API}/brief`);
  } catch (err) {
    toast(err.message);
    return;
  }
  activate(ensureTab("assistant", "main", "アシスタント"));
  const input = $("#assistant-input");
  input.value =
    "次の現状をもとに、次にやる実験の計画を立ててください。\n\n" +
    "守ること:\n" +
    "- ここに書かれた数値以外を使わない（測定値・収率・フィット値を作らない）\n" +
    "- スクリーニング → 最適化の順に、根拠・反復数・受け入れ基準・反例条件・所要時間を含める\n" +
    "- 既に変動していない因子（distinct = 1）があれば最初に指摘する\n" +
    "- 出力は Markdown。保存する場合は mi_note を使う\n\n" +
    "--- brief ---\n" +
    (data.markdown || "");
  input.focus();
  toast("内容を確認して送信してください");
}

async function loadSideTodo() {
  const box = $("#side-todo");
  const list = $("#todo-items");
  if (!box || !list) return;
  void loadActivity();
  list.innerHTML = "";
  try {
    const data = await api(`${API}/todo`);
    setTodoBadge(data.total || 0);
    const items = data.items || [];
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "side-empty";
      empty.innerHTML =
        "<p>やることはありません</p>" +
        '<p class="dim">提案・失敗したジョブ・取り込みの除外がここに出ます</p>';
      list.appendChild(empty);
      return;
    }
    for (const item of items) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "side-row todo-row";
      const severity = ["error", "attention", "info"].includes(item.severity) ? item.severity : "info";
      row.innerHTML =
        `<span class="todo-dot ${severity}" aria-hidden="true"></span>` +
        `<span class="nm">${esc(item.title)}</span>` +
        `<span class="side-badge">${esc(item.count)}</span>` +
        `<span class="todo-detail">${esc(item.detail || "")}</span>`;
      row.addEventListener("click", () => {
        const pane = item.link && item.link.pane;
        if (pane === "proposals") activate(ensureTab("proposals", "main", "提案"));
        else if (pane === "jobs") activate(ensureTab("jobs", "main", "ジョブ"));
        else if (pane === "run") activate(ensureTab("run", "main", "実行"));
      });
      list.appendChild(row);
    }
  } catch (err) {
    list.innerHTML = `<div class="side-empty">読み込めません: ${esc(err.message)}</div>`;
  }
}

async function loadSideProposals() {
  const box = $("#side-proposals");
  if (!box) return;
  box.innerHTML = "";
  try {
    const data = await api(`${API}/proposals`);
    if (!data.length) {
      box.innerHTML = `<div class="side-empty">提案がありません</div>`;
      return;
    }
    const labels = { proposed: "承認待ち", approved: "承認済み", rejected: "却下" };
    for (const p of data) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "side-row";
      row.innerHTML =
        `<span class="nm">${esc(p.title || p.id)}</span>` +
        `<span class="meta">${esc(labels[p.status] || p.status)}</span>`;
      row.addEventListener("click", () => {
        activate(ensureTab("proposals", "main", "提案"));
      });
      box.appendChild(row);
    }
  } catch (err) {
    box.innerHTML = `<div class="side-empty">読み込めません: ${esc(err.message)}</div>`;
  }
}

async function refreshTodoBadge() {
  try {
    const data = await api(`${API}/todo`);
    setTodoBadge(data.total || 0);
  } catch {
    /* the badge is an enhancement */
  }
}

/* ---------------------------------------------------------------- run */

const runState = { plan: [] };

function fmtMin(n) {
  if (n == null || Number.isNaN(n)) return "—";
  return Number(n).toFixed(1);
}

async function loadRun() {
  void loadNodes();
  void loadPlugins();
}

async function loadNodes() {
  const tbody = $("#run-nodes-table tbody");
  try {
    const data = await api(`${API}/nodes`);
    const nodes = data.nodes || [];
    if (!nodes.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="dim">ノードがありません</td></tr>`;
      return;
    }
    tbody.innerHTML = nodes.map((n) => {
      const isDefault = n.default || n.name === data.default;
      const gpuCount = (n.gpus || []).length;
      const heldCount = (n.held_gpus || []).length;
      return `<tr${isDefault ? ' class="run-default"' : ""}>
        <td>${esc(n.name)}${isDefault ? " ★" : ""}</td>
        <td>${esc(n.kind)}</td>
        <td>${esc(n.host || "")}</td>
        <td class="mono">${esc(n.workdir || "")}</td>
        <td class="num">${gpuCount}</td>
        <td class="num">${heldCount}</td>
      </tr>`;
    }).join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="dim">読み込めません: ${esc(err.message)}</td></tr>`;
  }
}

async function runPlan() {
  const stagesRaw = $("#run-stages").value.trim();
  if (!stagesRaw) { toast("ステージを入力してください"); return; }
  const stages = stagesRaw.split(/[\s,]+/).filter(Boolean);
  const items = Math.max(1, parseInt($("#run-items").value, 10) || 1);
  const btn = $("#run-plan-btn");
  btn.disabled = true;
  try {
    const data = await api(`${API}/plan`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ stage: stages, items, params: {} })),
    });
    runState.plan = Array.isArray(data) ? data : [];
    renderPlanResult();
  } catch (err) {
    runState.plan = [];
    $("#run-plan-result").innerHTML = `<p class="run-error">失敗: ${esc(err.message)}</p>`;
    updateSubmitState();
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
}

function renderPlanResult() {
  const steps = runState.plan;
  if (!steps.length) {
    $("#run-plan-result").innerHTML = `<p class="dim">計画結果がありません</p>`;
    updateSubmitState();
    return;
  }
  const total = steps.reduce((s, st) => s + (Number(st.estimated_min) || 0), 0);
  const rows = steps.map((st) => {
    const denied = !st.allowed;
    return `<tr class="${denied ? "run-denied" : ""}">
      <td>${esc(st.stage)}</td>
      <td>${esc(st.target || "")}</td>
      <td class="num">${fmtMin(st.estimated_min)}</td>
      <td>${denied ? "不可" : "可"}</td>
      <td>${esc(st.reason || "")}</td>
    </tr>`;
  }).join("");
  $("#run-plan-result").innerHTML =
    `<table><thead><tr><th>ステージ</th><th>実行先</th><th>推定分</th><th>可否</th><th>理由</th></tr></thead>` +
    `<tbody>${rows}</tbody></table>` +
    `<p class="dim small">合計: ${fmtMin(total)} 分</p>`;
  updateSubmitState();
}

function updateSubmitState() {
  const first = runState.plan[0];
  const btn = $("#run-submit-btn");
  const hint = $("#run-submit-hint");
  if (!first) {
    btn.disabled = true;
    hint.hidden = true;
    return;
  }
  const needsApproval = Boolean(first.needs_approval);
  const blocked = needsApproval || !first.allowed;
  btn.disabled = blocked;
  hint.hidden = !needsApproval;
}

async function runSubmit() {
  const stagesRaw = $("#run-stages").value.trim();
  const stages = stagesRaw ? stagesRaw.split(/[\s,]+/).filter(Boolean) : [];
  const firstStage = stages[0] || (runState.plan[0] && runState.plan[0].stage);
  if (!firstStage) { toast("ステージを入力してください"); return; }
  const btn = $("#run-submit-btn");
  btn.disabled = true;
  try {
    const data = await api(`${API}/jobs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ stage: firstStage, params: {} })),
    });
    toast(`ジョブ ${data.id || ""} を投入しました`);
    activate(ensureTab("jobs", "main", "ジョブ"));
  } catch (err) {
    toast(err.message);
  } finally {
    updateSubmitState();
  }
}

async function dataIngest() {
  const source = $("#data-source").value.trim();
  if (!source) { toast("CSV パスを入力してください"); return; }
  const btn = $("#data-ingest-btn");
  btn.disabled = true;
  try {
    const data = await api(`${API}/curate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ source })),
    });
    const lines = [
      `rows_in: ${data.rows_in ?? "—"}`,
      `rows_out: ${data.rows_out ?? "—"}`,
      `issues: ${data.issues ?? "—"}`,
      `dropped: ${data.dropped ?? "—"}`,
      `records: ${data.records ?? "—"}`,
    ];
    if (data.report) lines.push(`report: ${data.report}`);
    $("#run-data-result").innerHTML = `<pre class="run-pre">${esc(lines.join("\n"))}</pre>`;
  } catch (err) {
    $("#run-data-result").innerHTML = `<p class="run-error">失敗: ${esc(err.message)}</p>`;
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
}

async function dataVerify() {
  const btn = $("#data-verify-btn");
  btn.disabled = true;
  try {
    const data = await api(`${API}/verify`);
    const checked = data.checked ?? 0;
    const errors = data.errors || [];
    const warnings = data.warnings || [];
    const head = `checked: ${checked} / errors: ${errors.length} / warnings: ${warnings.length}`;
    const shown = warnings.slice(0, 10);
    const warnText = shown.length ? `\n\n警告:\n${shown.join("\n")}` : "";
    $("#run-data-result").innerHTML = `<pre class="run-pre">${esc(head + warnText)}</pre>`;
  } catch (err) {
    $("#run-data-result").innerHTML = `<p class="run-error">失敗: ${esc(err.message)}</p>`;
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
}

async function dataCollect() {
  const btn = $("#data-collect-btn");
  btn.disabled = true;
  try {
    const data = await api(`${API}/collect`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({})),
    });
    toast(`記録 ${data.records ?? 0} 件（新規 ${data.new ?? 0}）`);
  } catch (err) {
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
}

async function loadPlugins() {
  const sel = $("#newproj-plugin");
  if (!sel || sel.options.length > 0) return;
  try {
    const data = await api(`${API}/plugins`);
    const plugins = data.plugins || [];
    sel.innerHTML = plugins.map((p) => {
      const name = typeof p === "string" ? p : (p.name || String(p));
      return `<option value="${esc(name)}"${name === "generic" ? " selected" : ""}>${esc(name)}</option>`;
    }).join("");
    if (!plugins.length) sel.innerHTML = `<option value="generic">generic</option>`;
  } catch {
    sel.innerHTML = `<option value="generic">generic</option>`;
  }
}

async function createProject() {
  const name = $("#newproj-name").value.trim();
  if (!name) { toast("名前を入力してください"); return; }
  const path = $("#newproj-path").value.trim();
  const plugin = $("#newproj-plugin").value;
  const btn = $("#newproj-btn");
  const result = $("#run-newproj-result");
  btn.disabled = true;
  try {
    const data = await api(`${API}/projects`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ name, path: path || undefined, plugin })),
    });
    toast(`作成しました: ${data.root}`);
    const files = data.files || [];
    result.innerHTML = files.length
      ? `<p>ルート: <span class="mono">${esc(data.root)}</span></p><ul class="run-file-list">${files.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>`
      : `<p>ルート: <span class="mono">${esc(data.root)}</span></p>`;
    await loadProject(state.project);
    await loadTree();
    $("#newproj-name").value = "";
    $("#newproj-path").value = "";
  } catch (err) {
    result.innerHTML = `<p class="run-error">失敗: ${esc(err.message)}</p>`;
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
}

async function approveStage() {
  const stage = $("#approve-stage").value.trim();
  if (!stage) { toast("ステージ名を入力してください"); return; }
  const minutes = parseInt($("#approve-minutes").value, 10) || 30;
  const btn = $("#approve-btn");
  const result = $("#run-approve-result");
  btn.disabled = true;
  try {
    const data = await api(`${API}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(scope({ stage, minutes })),
    });
    const approved = data.approved || [];
    toast(`${approved.length} 件を承認しました`);
    result.innerHTML = approved.length
      ? `<p>${approved.length} 件を承認しました</p><ul class="run-file-list">${approved.map((a) => `<li>${esc(a.stage)}${a.fingerprint ? ` — ${esc(a.fingerprint)}` : ""}</li>`).join("")}</ul>`
      : `<p class="dim">承認対象がありませんでした</p>`;
    await runPlan();
  } catch (err) {
    result.innerHTML = `<p class="run-error">失敗: ${esc(err.message)}</p>`;
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
}

async function resolveCite() {
  const text = $("#cite-text").value.trim();
  if (!text) { toast("引用テキストを入力してください"); return; }
  const btn = $("#cite-btn");
  const result = $("#run-cite-result");
  btn.disabled = true;
  try {
    const data = await api(`${API}/cite?text=${encodeURIComponent(text)}`);
    let html = `<div class="run-pre">${esc(data.body || "")}</div>`;
    const bib = data.bibliography || [];
    if (bib.length) {
      html += `<div class="run-cite-bib"><dl>` + bib.map((b) => {
        if (typeof b === "string") return `<dt>${esc(b)}</dt>`;
        return `<dt>${esc(b.key || "")}</dt><dd>${esc(b.text || "")}</dd>`;
      }).join("") + `</dl></div>`;
    }
    const unresolved = data.unresolved || [];
    if (unresolved.length) {
      html += `<p class="run-cite-unresolved">未解決: ${esc(unresolved.join(", "))}</p>`;
    }
    if (data.backend_available === false) {
      html += `<p class="dim small">(Zotero 未接続: キャッシュのみ)</p>`;
    }
    result.innerHTML = html;
  } catch (err) {
    result.innerHTML = `<p class="run-error">失敗: ${esc(err.message)}</p>`;
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
}

/* ---------------------------------------------------------------- wiring */

function initTabsNav() {
  ensureTab("home", "main", "ホーム");
  activate(tabId(state.tabs[0]));
}

async function initEvents() {
  try {
    const last = await api(`${API}/events/last-id`);
    const lastId = last.last_id || 0;
    const es = new EventSource(withProject(`${API}/events?last_id=${lastId}`));
    es.onmessage = (ev) => {
      let data;
      try { data = JSON.parse(ev.data); } catch { return; }
      if (data.kind === "records.collected") toast(`記録を ${data.payload.count} 件追加`);
      if (data.kind === "job.finished") toast(`ジョブ ${data.payload.id}: ${data.payload.status}`);
      if (data.kind === "records.collected") void loadActivity();
      if (["job.finished", "job.anomaly", "proposals.generated", "records.collected"].includes(data.kind)) {
        if (state.side === "todo") void loadSideTodo();
        else void refreshTodoBadge();
      }
      handleChatEvent(data);
      handleOpsEvent(data);
    };
  } catch { /* SSE is an enhancement */ }
}

/* ---------------------------------------------------------------- 3D viewer */

async function loadStructures() {
  const box = $("#structure-list");
  if (!box) return;
  if (!state.project) {
    box.innerHTML = `<div class="side-empty">プロジェクトを選択してください</div>`;
    return;
  }
  box.innerHTML = `<div class="side-empty">読み込み中…</div>`;
  let count = 0;
  const addGroup = (label) => {
    if (!label) return;
    const heading = document.createElement("div");
    heading.className = "structure-group";
    heading.textContent = label;
    box.appendChild(heading);
  };
  const addItem = (path, label, meta) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "structure-item";
    btn.dataset.structure = path;
    btn.dataset.title = label;
    btn.innerHTML = `<span>${esc(label)}</span>${meta ? `<span class="meta">${esc(meta)}</span>` : ""}`;
    box.appendChild(btn);
    count += 1;
  };
  try {
    let manifest = null;
    try {
      const file = await api(`${API}/file?path=${encodeURIComponent("web/manifest.json")}`);
      const raw = file && typeof file.text === "string" ? file.text : null;
      manifest = raw ? JSON.parse(raw) : file;
    } catch { manifest = null; }

    box.innerHTML = "";
    if (manifest && Array.isArray(manifest.groups)) {
      for (const group of manifest.groups) {
        const entries = Array.isArray(group.entries) ? group.entries : [];
        addGroup(group.label || group.name || group.title || "");
        for (const entry of entries) {
          if (!entry || !entry.url) continue;
          const label = entry.label || entry.id || entry.url;
          const metaParts = [];
          if (entry.charge != null) metaParts.push(`電荷 ${entry.charge}`);
          if (entry.coordination != null) metaParts.push(`配位 ${entry.coordination}`);
          addItem(`web/${entry.url}`, label, metaParts.join(" · "));
        }
      }
    } else {
      const tree = await api(`${API}/tree?path=${encodeURIComponent("web/structures")}`);
      const files = (tree.entries || []).filter((e) =>
        e.kind !== "dir" && /\.xyz$/i.test(e.name || e.path || ""));
      addGroup("web/structures");
      for (const entry of files) {
        const label = (entry.name || entry.path || "").replace(/\.xyz$/i, "");
        addItem(entry.path, label, "");
      }
    }
    if (!count) {
      box.innerHTML = `<div class="side-empty">構造ファイルが見つかりません（web/manifest.json または web/structures/*.xyz）</div>`;
    }
  } catch (err) {
    box.innerHTML = `<div class="side-empty">構造を読み込めません: ${esc(err.message)}</div>`;
  }
}

function viewerSpec(kind) {
  if (kind === "ballstick") return { stick: { radius: 0.12 }, sphere: { scale: 0.25 } };
  if (kind === "sphere") return { sphere: { scale: 0.35 } };
  if (kind === "line") return { line: { linewidth: 2 } };
  return { stick: { radius: 0.15 } };
}

async function showStructure(path, title) {
  const host = $("#viewer-3d");
  if (!host) return;
  const label = $("#viewer-label");
  if (label) label.textContent = title || path || "";
  if (!window.$3Dmol) {
    host.innerHTML = `<div class="empty-hint">3Dmol が読み込まれていません。</div>`;
    return;
  }
  try {
    const file = await api(`${API}/file?path=${encodeURIComponent(path)}`);
    const text = file && typeof file.text === "string" ? file.text : "";
    if (!state.viewer3d) {
      host.innerHTML = "";
      state.viewer3d = window.$3Dmol.createViewer(host, { backgroundColor: "white" });
    }
    const viewer = state.viewer3d;
    viewer.clear();
    viewer.addModel(text, "xyz");
    const select = $("#viewer-style");
    viewer.setStyle({}, viewerSpec(select ? select.value : "stick"));
    viewer.zoomTo();
    viewer.render();
    requestAnimationFrame(() => { viewer.resize(); viewer.render(); });
  } catch (err) {
    host.innerHTML = `<div class="empty-hint">構造を表示できません: ${esc(err.message)}</div>`;
  }
}

function applyViewerStyle() {
  if (!state.viewer3d) return;
  const select = $("#viewer-style");
  state.viewer3d.setStyle({}, viewerSpec(select ? select.value : "stick"));
  state.viewer3d.render();
}

async function boot() {
  $("#project").onchange = async () => {
    await loadProject($("#project").value);
    state.tabs = []; state.metrics = []; state.open = {};
    $("#tree").innerHTML = "";
    await loadTree();
    initTabsNav();
  };

  $("#editor-text").addEventListener("input", () => {
    const tab = state.tabs.find((t) => tabId(t) === state.active);
    if (tab && tab.kind === "editor") { tab.dirty = true; renderTabs(); }
  });
  document.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key === "s") { ev.preventDefault(); void saveActive(); }
    if ((ev.ctrlKey || ev.metaKey) && ev.key === "p") { ev.preventDefault(); openFilePrompt(); }
    if (ev.key === "Escape" && drawerOpen()) { ev.preventDefault(); closeDrawer(); }
    trapTabInDrawer(ev);
  });

  /* ---- mobile drawer wiring ---- */
  const mbMenu = $("#mb-menu");
  if (mbMenu) mbMenu.addEventListener("click", () => toggleDrawer());
  const scrim = $("#scrim");
  if (scrim) scrim.addEventListener("click", () => closeDrawer());
  const mbSettings = $("#mb-settings");
  if (mbSettings) mbSettings.addEventListener("click", () => {
    closeDrawer();
    activate(ensureTab("settings", "main", "設定"));
  });

  /* Close drawer when a file row or the project select is used */
  $("#tree").addEventListener("click", (ev) => {
    if (ev.target.closest(".row") && window.matchMedia("(max-width: 720px)").matches) closeDrawer();
  }, true);
  $("#project").addEventListener("change", () => {
    if (window.matchMedia("(max-width: 720px)").matches) closeDrawer();
  });

  /* Close drawer if viewport grows past mobile breakpoint */
  window.matchMedia("(max-width: 720px)").addEventListener("change", (mq) => {
    if (!mq.matches && drawerOpen()) closeDrawer();
  });

  /* Set initial aria-hidden on sidebar (mobile) */
  if (window.matchMedia("(max-width: 720px)").matches) {
    $("#sidebar").setAttribute("aria-hidden", "true");
  }

  $("#metric").onchange = () => { state.selected = null; void loadRecords(); };
  $("#method").onchange = () => { state.selected = null; void loadRecords(); };
  $("#grouped").onchange = () => void loadRecords();
  $("#chart").addEventListener("click", (ev) => {
    const g = ev.target.closest("[data-record]");
    if (g) void openRecord(g.dataset.record);
  });
  $("#table").addEventListener("click", (ev) => {
    const tr = ev.target.closest("[data-record]");
    if (tr) void openRecord(tr.dataset.record);
  });
  $("#legend").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-family]");
    if (!b) return;
    const fam = b.dataset.family;
    if (state.hidden.has(fam)) state.hidden.delete(fam); else state.hidden.add(fam);
    void loadRecords();
  });

  $("#pane-home").addEventListener("click", (ev) => {
    const rec = ev.target.closest("[data-record]");
    if (rec) { void openRecord(rec.dataset.record); return; }
    const metric = ev.target.closest("[data-metric]");
    if (metric) {
      $("#metric").value = metric.dataset.metric;
      activate(ensureTab("records", "main", "記録"));
      return;
    }
    const go = ev.target.closest("[data-goto]");
    if (go) {
      const kind = go.dataset.goto;
      const titles = { assistant: "アシスタント", records: "記録", notes: "ノート", proposals: "提案", jobs: "ジョブ", run: "実行", monitoring: "監視" };
      activate(ensureTab(kind, "main", titles[kind] || kind));
    }
  });

  $("#proposals").addEventListener("click", (ev) => {
    const run = ev.target.closest("[data-run-proposal]");
    if (run) { void runProposal(run.dataset.runProposal, run); return; }
    const b = ev.target.closest("[data-promote]");
    if (!b) return;
    void promoteProposal(b.dataset.promote, b.dataset.status);
  });
  $("#propose-btn").addEventListener("click", () => void generateProposals());

  $("#jobs").addEventListener("click", (ev) => {
    const row = ev.target.closest("[data-job]");
    if (!row) return;
    state.jobsDetailId = row.dataset.job;
    $("#jobs").querySelectorAll(".job-row").forEach((r) => r.classList.toggle("selected", r === row));
    void loadJobs();
  });
  $("#job-detail").addEventListener("click", (ev) => {
    if (ev.target.closest("#job-detail-close")) {
      state.jobsDetailId = null;
      $("#job-detail").innerHTML = "";
      $("#jobs").querySelectorAll(".job-row.selected").forEach((r) => r.classList.remove("selected"));
      stopJobPoll();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopJobPoll();
  });

  $("#pane-run").addEventListener("click", (ev) => {
    const t = ev.target;
    if (t.closest("#run-plan-btn")) void runPlan();
    else if (t.closest("#run-submit-btn")) void runSubmit();
    else if (t.closest("#data-ingest-btn")) void dataIngest();
    else if (t.closest("#data-verify-btn")) void dataVerify();
    else if (t.closest("#data-collect-btn")) void dataCollect();
    else if (t.closest("#newproj-btn")) void createProject();
    else if (t.closest("#approve-btn")) void approveStage();
    else if (t.closest("#cite-btn")) void resolveCite();
  });

  // The note list is delegated: rows are re-rendered on every load, and until
  // this listener existed clicking a note simply did nothing.
  $("#note-items").addEventListener("click", (ev) => {
    const item = ev.target.closest("[data-note]");
    if (item) void openNote(item.dataset.note).catch((e) => toast(e.message));
  });
  $("#note-save").addEventListener("click", () => void saveNote().catch((e) => toast(e.message)));
  $("#note-new").addEventListener("click", () => void newNote().catch((e) => toast(e.message)));
  $("#note-body").addEventListener("input", () => setNoteMode("edit"));
  $("#note-mode-preview").addEventListener("click", () => {
    // Re-resolve against the current records, so the preview is not stale.
    if (noteState.active) void openNote(noteState.active);
    else setNoteMode("preview");
  });
  $("#note-mode-edit").addEventListener("click", () => setNoteMode("edit"));

  $("#ws-btn").addEventListener("click", () => void openWorkspaceDialog());
  $("#ws-edit").addEventListener("click", () => { activate(ensureTab("settings", "main", "設定")); });
  $("#ws-close").addEventListener("click", () => {
    $("#ws-dialog").close();
    $("#ws-btn").setAttribute("aria-expanded", "false");
  });
  $("#ws-roots").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-root]");
    if (b && b.getAttribute("aria-current") !== "true") {
      void switchWorkspace(b.dataset.root).catch((err) => toast(err.message));
    }
  });
  $("#pick-up").addEventListener("click", () => {
    if (picker.parent) void openPickerAt(picker.parent).catch((e) => toast(e.message));
  });
  $("#pick-go").addEventListener("click", () => {
    const path = $("#pick-path").value.trim();
    if (path) void openPickerAt(path).catch((e) => toast(e.message));
  });
  $("#pick-path").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      const path = $("#pick-path").value.trim();
      if (path) void openPickerAt(path).catch((e) => toast(e.message));
    }
  });
  $("#pick-list").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-pick]");
    if (!b) return;
    if (b.dataset.manifest === "true") {
      $("#pick-status").textContent = `${b.dataset.pick} を開けます`;
      $("#pick-list").querySelectorAll(".pick-item").forEach((el) =>
        el.classList.toggle("active", el === b));
      picker.selected = b.dataset.pick;
      return;
    }
    void openPickerAt(b.dataset.pick).catch((e) => toast(e.message));
  });
  $("#pick-list").addEventListener("dblclick", (ev) => {
    const b = ev.target.closest("[data-pick]");
    if (b) void openWorkspace(b.dataset.pick).catch((e) => toast(e.message));
  });
  $("#pick-open").addEventListener("click", () => {
    const path = picker.selected || picker.path;
    if (path) void openWorkspace(path).catch((e) => toast(e.message));
  });
  $("#ws-add").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const name = $("#ws-member-name").value.trim();
    if (!name) return;
    $("#ws-member-name").value = "";
    void addWorkspaceMember(name).catch((err) => toast(err.message));
  });
  $("#ws-members").addEventListener("click", (ev) => {
    const openBtn = ev.target.closest("[data-ws-project]");
    if (openBtn && !openBtn.disabled) {
      void switchProject(openBtn.dataset.wsProject).catch((err) => toast(err.message));
      return;
    }
    const b = ev.target.closest("[data-ws-remove]");
    if (b) void removeWorkspaceMember(b.dataset.wsRemove).catch((err) => toast(err.message));
  });

  /* Sidebar switch */
  $("#structure-list").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-structure]");
    if (!b) return;
    activate(ensureTab("viewer", b.dataset.structure, b.dataset.title || b.dataset.structure));
  });
  const viewerStyle = $("#viewer-style");
  if (viewerStyle) viewerStyle.addEventListener("change", () => applyViewerStyle());
  const viewerReset = $("#viewer-reset");
  if (viewerReset) viewerReset.addEventListener("click", () => {
    if (!state.viewer3d) return;
    state.viewer3d.zoomTo();
    state.viewer3d.render();
    state.viewer3d.resize();
  });
  document.querySelectorAll(".side-switch button").forEach((btn) => {
    btn.addEventListener("click", () => setSideTab(btn.dataset.side));
  });
  $("#plan-draft-btn").addEventListener("click", () => void makePlanDraft());
  try {
    const saved = localStorage.getItem("mi.side");
    if (saved && ["todo", "sessions", "proposals", "records", "notes", "files", "structure"].includes(saved)) {
      setSideTab(saved);
    } else {
      setSideTab("todo");
    }
  } catch {
    setSideTab("todo");
  }

  /* Assistant pane */
  $("#assistant-save-note").addEventListener("click", () => void saveAssistantNote());
  $("#assistant-log").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-approve]");
    if (!b) return;
    const id = b.dataset.approve;
    if ("value" in b.dataset) void answerApproval(id, { id, value: b.dataset.value });
    else void answerApproval(id, { id, confirmed: b.dataset.confirm === "true" });
  });
  $("#assistant-log").addEventListener("scroll", () => {
    const log = $("#assistant-log");
    const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    state.assistant.atBottom = nearBottom;
    if (nearBottom) $("#assistant-jump").hidden = true;
  });
  $("#assistant-jump").addEventListener("click", () => {
    const log = $("#assistant-log");
    log.scrollTop = log.scrollHeight;
    $("#assistant-jump").hidden = true;
    state.assistant.atBottom = true;
  });
  $("#assistant-abort").addEventListener("click", () => {
    void api(`${API}/chat/abort`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
      .catch((e) => toast(e.message));
  });
  $("#assistant-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const text = $("#assistant-input").value.trim();
    if (!text) return;
    $("#assistant-input").value = "";
    void sendAssistant(text);
  });
  $("#assistant-input").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      $("#assistant-form").requestSubmit();
    } else if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
      ev.preventDefault();
      $("#assistant-form").requestSubmit();
    }
  });
  $("#assistant-model").addEventListener("change", async () => {
    const val = $("#assistant-model").value;
    if (!val) return;
    const [provider, ...rest] = val.split("/");
    const modelId = rest.join("/");
    try {
      await api(`${API}/chat/model`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider, modelId }),
      });
      await refreshAssistantState();
    } catch (err) {
      toast(err.message);
    }
  });
  const sessionNameInput = $("#assistant-session-name");
  const commitSessionName = async () => {
    const name = sessionNameInput.value.trim();
    try {
      await api(`${API}/chat/session/name`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      await loadSideSessions();
    } catch (err) {
      toast(err.message);
    }
  };
  sessionNameInput.addEventListener("blur", commitSessionName);
  sessionNameInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      sessionNameInput.blur();
    }
  });
  $("#assistant-settings").addEventListener("click", () => {
    activate(ensureTab("settings", "main", "設定"));
  });

  initSettings();
  void refreshAssistantState();
  void loadSideSessions();
  try {
    // Come back to the project you were looking at; the root itself is
    // remembered by the server.
    await loadProject(localStorage.getItem("mi.project") || "");
    await loadTree();
    initTabsNav();
    await initEvents();
  } catch (err) {
    $("#status-line").textContent = `読み込み失敗: ${err.message}`;
  }
}

async function openFilePrompt() {
  const path = prompt("開くファイル（プロジェクトからの相対パス）");
  if (path) await openFile(path);
}

void boot();

// Test/debug hook. app.js is a module, so integration tests cannot reach these
// otherwise. Nothing here exposes credentials; it is the same state the UI uses.
window.__mi = { state, renderMarkdown, appendDelta, setAssistantBusy };
