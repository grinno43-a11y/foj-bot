/* ============================================================
   FOJ's Forge — SPA controller
   ============================================================ */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const fmt = (n) => (n === null || n === undefined || n === "" ? "—" : n);
const price = (n) => (n === null || n === undefined || n === "" ? "—" : Number(n).toFixed(n >= 1000 ? 1 : n >= 100 ? 2 : 5));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const timeAgo = (iso) => {
  if (!iso || iso === "Never") return iso || "—";
  const t = new Date(iso.replace(" ", "T")).getTime();
  if (isNaN(t)) return iso;
  const s = Math.floor((Date.now() - t) / 1000);
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
};
const fmtDate = (iso) => {
  if (!iso) return "—";
  const t = new Date(iso.replace(" ", "T"));
  return isNaN(t) ? iso : t.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
};

const STATE = {
  me: null,
  setups: [],
  history: [],
  stats: null,
  status: null,
  customers: [],
  activeView: "setups",
  animOn: true,
  polling: null,
};

/* ---------- toast ---------- */
function toast(msg, kind = "") {
  const zone = $(".toast-zone");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  zone.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

/* ---------- api ---------- */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    ...opts,
  });
  if (res.status === 401) { showLogin(); throw new Error("unauthenticated"); }
  if (res.status === 403) { toast("Insufficient access for that action.", "err"); throw new Error("forbidden"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

/* ============================================================
   VIEW RENDERERS
   ============================================================ */
function renderSetupCard(s) {
  const stateCls = `st-${(s.state || "NEW_OB").replace(/[^A-Za-z0-9_]/g, "_")}`;
  const dir = (s.direction || "").toLowerCase().includes("sell") ? "sell" : "buy";
  return `
    <div class="glass hoverable setup-card">
      <div class="sc-head">
        <span class="sc-symbol">${esc(s.symbol || "—")}</span>
        <span class="sc-state ${stateCls}">${esc((s.state || "NEW_OB").replace(/_/g, " "))}</span>
      </div>
      <div class="sc-dir ${dir}">${dir === "sell" ? "SELL · Short" : "BUY · Long"}</div>
      <div class="prices">
        <div class="price-cell"><div class="p-label">Entry</div><div class="p-val ${dir}">${price(s.entry_price)}</div></div>
        <div class="price-cell"><div class="p-label">Stop</div><div class="p-val dim">${price(s.sl_price)}</div></div>
        <div class="price-cell"><div class="p-label">Target</div><div class="p-val dim">${price(s.tp_price)}</div></div>
      </div>
      <div class="sc-meta">
        <span class="sc-rr">R:R ${fmt(s.rr)}</span>
        <span class="sc-tier">${esc(s.tracking_tier || "—")}</span>
      </div>
      <div class="sc-meta">
        <span class="sc-score">score <b>${fmt(s.signal_score)}</b></span>
        <span>${timeAgo(s.ob_confirmation_time || s.ob_time || s.first_seen || s.updated_at)}</span>
      </div>
    </div>`;
}

function renderEmpty(emoji, text) {
  return `<div class="empty"><div class="big">${emoji}</div><p>${text}</p></div>`;
}

async function renderSetups() {
  const el = $("#setups-grid");
  el.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>`;
  try {
    const data = await api("/api/setups");
    STATE.setups = data.setups;
    if (!data.setups.length) { el.innerHTML = renderEmpty("🛰️", "No active setups right now. The scanner is watching the market — new setups will appear here as they form."); return; }
    el.innerHTML = data.setups.map(renderSetupCard).join("");
  } catch (e) {
    if (e.message !== "unauthenticated") el.innerHTML = renderEmpty("⚠️", "Could not load setups.");
  }
}

async function renderHistory() {
  const el = $("#history-tbody");
  el.innerHTML = `<tr><td colspan="8">Loading…</td></tr>`;
  try {
    const data = await api("/api/history?limit=60");
    STATE.history = data.setups;
    if (!data.setups.length) { el.innerHTML = `<tr><td colspan="8" class="empty">No setups in history yet.</td></tr>`; return; }
    el.innerHTML = data.setups.map((s) => {
      const dir = (s.direction || "").toLowerCase().includes("sell") ? "sell" : "buy";
      return `<tr>
        <td><span class="mono">${esc(s.setup_id || "—").slice(0, 8)}…</span></td>
        <td><span class="sym">${esc(s.symbol)}</span></td>
        <td><span class="dir ${dir}">${dir === "sell" ? "SELL" : "BUY"}</span></td>
        <td class="mono">${price(s.entry_price)}</td>
        <td class="mono">${price(s.tp_price)}</td>
        <td><span class="sc-state st-${(s.state || "").replace(/[^A-Za-z0-9_]/g, "_")}">${esc((s.state || "").replace(/_/g, " "))}</span></td>
        <td>${fmtDate(s.ob_confirmation_time || s.ob_time || s.first_seen || s.updated_at)}</td>
        <td class="mono">${fmt(s.rr)}</td>
      </tr>`;
    }).join("");
  } catch (e) { /* handled by 401 */ }
}

async function renderStats() {
  const el = $("#kpi-grid");
  el.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>`;
  try {
    const data = await api("/api/stats");
    STATE.stats = data;
    const c = data.counts_by_state || {};
    const active = data.active_count || 0;
    const hits = data.terminal?.TARGET_HIT || 0;
    const stops = data.terminal?.STOP_LOSS_HIT || 0;
    const invalid = data.terminal?.INVALIDATED || 0;
    const total = hits + stops + invalid;
    const winrate = total ? Math.round((hits / total) * 100) : null;
    el.innerHTML = `
      <div class="glass kpi"><div class="k-label">Active Setups</div><div class="k-value accent">${active}</div><div class="k-sub">across ${Object.keys(data.by_symbol || {}).length} symbols</div></div>
      <div class="glass kpi"><div class="k-label">Targets Hit</div><div class="k-value" style="color:var(--win)">${hits}</div><div class="k-sub">${winrate !== null ? winrate + "% win rate" : "no closed trades yet"}</div></div>
      <div class="glass kpi"><div class="k-label">Stop Losses</div><div class="k-value" style="color:var(--loss)">${stops}</div><div class="k-sub">${invalid} invalidated</div></div>
      <div class="glass kpi"><div class="k-label">Live Signals</div><div class="k-value">${STATE.status?.active_signals_in_memory ?? "—"}</div><div class="k-sub">in memory</div></div>
    `;
  } catch (e) { /* handled */ }
}

async function renderStatus() {
  const el = $("#status-list");
  el.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>`;
  try {
    const data = await api("/api/status");
    STATE.status = data;
    const s = data.scan || {};
    const up = data.uptime_seconds;
    const uptime = up > 86400 ? `${Math.floor(up / 86400)}d ${Math.floor((up % 86400) / 3600)}h` : up > 3600 ? `${Math.floor(up / 3600)}h ${Math.floor((up % 3600) / 60)}m` : `${Math.floor(up / 60)}m`;
    const rows = [
      ["Bot", data.bot],
      ["Status", data.status, "ok"],
      ["Data provider", data.data_provider],
      ["Watchlist", `${data.watchlist_count} symbols`],
      ["Instrument universe", data.instrument_universe],
      ["Auto-scan", data.auto_scan_enabled ? "ON" : "OFF", data.auto_scan_enabled ? "ok" : ""],
      ["AI assistant", data.ai_enabled ? "ENABLED" : "DISABLED", data.ai_enabled ? "ok" : "warn"],
      ["Scan in progress", s.active ? `YES — ${s.type}` : "no", s.active ? "ok" : ""],
      ["Last scan", timeAgo(s.last_scan_time), ""],
      ["Active signals (mem)", data.active_signals_in_memory],
      ["Uptime", uptime],
      ["Outbox pending", data.outbox?.pending ?? "—"],
    ];
    el.innerHTML = rows.map(([k, v, cls]) => `<div class="stat-row"><span class="k">${k}</span><span class="v ${cls || ""}">${esc(v)}</span></div>`).join("");
  } catch (e) { /* handled */ }
}

async function renderCustomers() {
  const el = $("#customers-list");
  el.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div>`;
  try {
    const data = await api("/api/admin/customers");
    STATE.customers = data.customers;
    if (!data.customers.length) { el.innerHTML = `<div class="empty" style="padding:30px"><p>No subscribers yet. Grant one below.</p></div>`; return; }
    el.innerHTML = data.customers.map((c) => `
      <div class="cust-row">
        <span class="cust-uid">${c.user_id}</span>
        <span class="cust-role ${c.role}">${c.role}</span>
        <span class="cust-until">${c.role === "subscriber" && c.paid_until ? "until " + fmtDate(c.paid_until) : "—"}</span>
        ${c.role === "subscriber" ? `<button class="mini-btn danger" onclick="revokeUser(${c.user_id})">revoke</button>` : ""}
      </div>`).join("");
  } catch (e) { /* handled */ }
}

function renderCustomersEmpty() {
  $("#customers-list").innerHTML = `<div class="empty" style="padding:30px"><p>No subscribers yet.</p></div>`;
}

/* ============================================================
   AI CHAT
   ============================================================ */
function appendMsg(text, who) {
  const log = $("#chat-log");
  const el = document.createElement("div");
  el.className = `msg ${who}`;
  el.innerHTML = `<div class="who">${who === "user" ? "You" : "FOJ AI"}</div>${esc(text)}`;
  log.appendChild(el);
  log.scrollTop = log.scrollHeight;
  return el;
}
function showTyping() {
  const log = $("#chat-log");
  const el = document.createElement("div");
  el.className = "msg ai typing";
  el.innerHTML = `<div class="dots"><span></span><span></span><span></span></div>`;
  log.appendChild(el);
  log.scrollTop = log.scrollHeight;
  return el;
}

async function sendAsk() {
  const input = $("#chat-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  appendMsg(text, "user");
  const typing = showTyping();
  try {
    const res = await api("/api/ai/ask", { method: "POST", body: JSON.stringify({ prompt: text }) });
    typing.remove();
    appendMsg(res.text || "(empty response)", "ai");
  } catch (e) {
    typing.remove();
    if (e.message !== "unauthenticated") appendMsg("⚠️ Could not reach the AI service.", "ai");
  }
}

function fillSuggest(text) { $("#chat-input").value = text; $("#chat-input").focus(); }

/* ============================================================
   ACTIONS
   ============================================================ */
async function triggerScan(symbol = "") {
  try {
    const res = await api("/api/scan/trigger", { method: "POST", body: JSON.stringify(symbol ? { symbol } : {}) });
    toast(res.status || `Scan started${symbol ? " for " + symbol : ""}.`, "ok");
    setTimeout(() => { renderSetups(); renderStatus(); renderStats(); }, 4000);
  } catch (e) { if (e.message !== "unauthenticated") toast(e.message, "err"); }
}

async function mutateWatchlist(action, symbols) {
  try {
    const res = await api("/api/watchlist/mutate", { method: "POST", body: JSON.stringify({ action, symbols }) });
    toast(res.status || "Watchlist updated.", "ok");
    renderStatus();
  } catch (e) { if (e.message !== "unauthenticated") toast(e.message, "err"); }
}

async function grantUser() {
  const uidEl = $("#grant-uid"); const daysEl = $("#grant-days");
  const uid = uidEl.value.trim();
  if (!uid) { toast("Enter a Telegram user ID.", "err"); return; }
  try {
    const res = await api("/api/admin/grant", { method: "POST", body: JSON.stringify({ user_id: Number(uid), days: Number(daysEl.value || 30) }) });
    toast(`Granted user ${uid} until ${fmtDate(res.paid_until)}.`, "ok");
    uidEl.value = ""; renderCustomers();
  } catch (e) { if (e.message !== "unauthenticated") toast(e.message, "err"); }
}
async function revokeUser(uid) {
  if (!confirm(`Revoke access for user ${uid}?`)) return;
  try {
    await api("/api/admin/revoke", { method: "POST", body: JSON.stringify({ user_id: uid }) });
    toast(`Revoked user ${uid}.`, "ok");
    renderCustomers();
  } catch (e) { if (e.message !== "unauthenticated") toast(e.message, "err"); }
}

/* ============================================================
   LOGIN / SESSION
   ============================================================ */
async function doLogin() {
  const code = $("#login-code").value.trim();
  const errEl = $("#login-error");
  errEl.textContent = "";
  if (!code) { errEl.textContent = "Enter the code from the bot."; return; }
  try {
    const res = await api("/api/login", { method: "POST", body: JSON.stringify({ code }) });
    await boot(res);
  } catch (e) {
    if (e.message !== "unauthenticated") errEl.textContent = e.message || "Login failed.";
  }
}

function showLogin() {
  $("#login-view").classList.remove("hidden");
  $("#shell").classList.add("hidden");
}

function showApp() {
  $("#login-view").classList.add("hidden");
  $("#shell").classList.remove("hidden");
  renderSetups();
  renderStats();
  renderStatus();
  renderHistory();
  if (STATE.me?.role === "admin") renderCustomers();
  else renderCustomersEmpty();
}

async function logout() {
  try { await api("/api/logout", { method: "POST" }); } catch (e) {}
  showLogin();
}

/* ============================================================
   NAVIGATION
   ============================================================ */
const VIEWS = ["setups", "history", "stats", "status", "ai", "admin"];
function switchView(v) {
  if (!VIEWS.includes(v)) v = "setups";
  if (v === "admin" && STATE.me?.role !== "admin") { toast("Admins only.", "err"); return; }
  STATE.activeView = v;
  $$(".nav-item").forEach((i) => i.classList.toggle("active", i.dataset.view === v));
  $$(".view").forEach((x) => x.classList.add("hidden"));
  $(`#view-${v}`)?.classList.remove("hidden");
  const titles = { setups: ["Active Setups & Signals", "Live order-block trades being tracked by FOJ"], history: ["Setup History", "Recently closed and active setups"], stats: ["Analytics", "Performance and distribution"], status: ["System Status", "Bot, scanner and market data health"], ai: ["FOJ AI Assistant", "Ask about markets, setups and strategy"], admin: ["Admin Console", "Subscriber management"] };
  const [t, s] = titles[v] || ["", ""];
  $("#page-title").textContent = t;
  $("#page-sub").textContent = s;
  const poll = { setups: renderSetups, history: renderHistory, stats: renderStats, status: renderStatus, admin: renderCustomers };
  poll[v]?.();
}

/* ============================================================
   BOOT
   ============================================================ */
async function boot(me) {
  STATE.me = me;
  showApp();
  startPolling();
}

function startPolling() {
  if (STATE.polling) clearInterval(STATE.polling);
  STATE.polling = setInterval(() => {
    if (STATE.activeView === "setups") renderSetups();
    if (STATE.activeView === "status") renderStatus();
  }, 15000);
}

document.addEventListener("DOMContentLoaded", async () => {
  // animation toggle
  const animToggle = $("#anim-toggle");
  animToggle.checked = true;
  animToggle.addEventListener("change", () => {
    STATE.animOn = animToggle.checked;
    document.body.classList.toggle("anim-off", !animToggle.checked);
  });

  // nav clicks
  $$(".nav-item").forEach((i) => i.addEventListener("click", () => switchView(i.dataset.view)));

  // login
  $("#login-btn").addEventListener("click", doLogin);
  $("#login-code").addEventListener("keydown", (e) => { if (e.key === "Enter") doLogin(); });

  // ai
  $("#chat-send").addEventListener("click", sendAsk);
  $("#chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendAsk(); }
  });
  $$(".sugg").forEach((s) => s.addEventListener("click", () => fillSuggest(s.dataset.s)));
  $("#chat-clear").addEventListener("click", () => { $("#chat-log").innerHTML = ""; });

  // scan / admin
  $("#btn-scan").addEventListener("click", () => triggerScan());
  $("#btn-scanpair").addEventListener("click", () => {
    const sym = prompt("Symbol to scan (e.g. EURUSD):");
    if (sym) triggerScan(sym.trim().toUpperCase());
  });
  $("#grant-btn").addEventListener("click", grantUser);
  $("#logout-btn").addEventListener("click", logout);

  // check session
  try {
    const me = await api("/api/me");
    boot(me);
  } catch (e) {
    showLogin();
  }
});
