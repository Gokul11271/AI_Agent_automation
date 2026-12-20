"use strict";

const $ = (id) => document.getElementById(id);
const money = (v) => (v == null ? "–" : (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const signed = (v) => (v == null ? "–" : (v > 0 ? "+" : "") + money(v));
const cls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "–");
const num = (v, d = 5) => (v == null ? "–" : Number(v).toFixed(d).replace(/\.?0+$/, ""));

function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k === "dataset") Object.assign(n.dataset, v);
    else n.setAttribute(k, v);
  }
  for (const c of children) n.append(c instanceof Node ? c : document.createTextNode(c ?? ""));
  return n;
}

function toast(msg, bad = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (bad ? " bad" : "");
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), 4000);
}

async function api(path, method = "GET") {
  const res = await fetch(path, { method, headers: method === "POST" ? { "X-Panel-Request": "1" } : {} });
  if (res.status === 401) { window.location.href = "/login"; throw new Error("logged out"); }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || res.statusText);
  return body;
}

// ---------------------------------------------------------------- rendering
function renderOverview(o) {
  $("conn").textContent = o.connected ? "MT5 connected" : "MT5 DISCONNECTED";
  $("conn").className = "pill " + (o.connected ? "ok" : "bad");
  $("market").textContent = "Market " + o.market.toLowerCase();
  $("market").className = "pill " + (o.market === "OPEN" ? "ok" : "warn");
  $("mode").textContent = o.mode === "live" ? "Live broker" : "Mock (simulated)";

  $("balance").textContent = money(o.balance);
  $("equity").textContent = money(o.equity);
  $("realized").textContent = signed(o.realized_today);
  $("realized").className = "kpi-value " + cls(o.realized_today);
  $("floating").textContent = signed(o.floating);
  $("floating").className = "kpi-value " + cls(o.floating);
  $("dailyloss").textContent = o.daily_loss_pct.toFixed(2) + "%";
  $("lockout").textContent = o.daily_lockout ? "Locked until next UTC day" : "";
  $("streak").textContent = o.consecutive_losses;

  for (const card of document.querySelectorAll(".agent-card")) {
    const a = o.agents[card.dataset.agent];
    if (!a) continue;
    const pill = card.querySelector('[data-field="state"]');
    pill.textContent = a.state;
    pill.className = "state-pill " + a.state.toLowerCase();
    for (const b of card.querySelectorAll("[data-action]")) {
      const target = { start: "RUNNING", pause: "PAUSED", stop: "STOPPED" }[b.dataset.action];
      b.disabled = a.state === target;
    }
    const stats = [
      ["Open positions", a.open_positions],
      ["Trades today", a.trades_today],
      ["Floating", signed(a.floating_pnl)],
      ["Closed P&L today", signed(a.pnl_today)],
      ["30-day P&L", signed(a.pnl_30d)],
      ["30-day win rate", a.win_rate_30d == null ? "–" : a.win_rate_30d + "% of " + a.closed_30d],
      ["Avg win / loss", a.closed_30d ? money(a.avg_win_30d) + " / " + money(a.avg_loss_30d) : "–"],
      ["Risk per trade", a.risk_pct == null ? "–" : a.risk_pct + "%"],
    ];
    const dl = card.querySelector(".agent-stats");
    dl.replaceChildren(...stats.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, String(v))]));

    if (a.last_scan) {
      card.querySelector('[data-field="scan-status"]').textContent =
        "Last scan: " + a.last_scan.status + (a.last_scan.time ? " · " + fmtTime(a.last_scan.time) : "");
      const list = card.querySelector('[data-field="scan-list"]');
      list.replaceChildren(...(a.last_scan.candidates || []).slice(0, 5).map((c) =>
        el("li", { class: c.ok ? "ok" : "" },
          el("strong", {}, c.symbol), " ", c.side || "", " ",
          el("span", { class: "score" }, c.ok ? "score " + c.score : ""), " ",
          el("span", { class: "muted" }, (c.notes || []).join(" · ")))));
    }
  }

  const chips = Object.entries(o.regimes).sort().map(([s, r]) => el("span", { class: "chip regime-" + r.toLowerCase() }, s + " " + r));
  $("regimes").replaceChildren(...(chips.length ? chips : [el("span", { class: "muted" }, "Waiting for market data…")]));
}

function renderPositions(rows) {
  const body = $("positions");
  if (!rows.length) { body.replaceChildren(el("tr", {}, el("td", { colspan: 11, class: "empty" }, "No open positions."))); return; }
  body.replaceChildren(...rows.map((p) => {
    const btn = el("button", { class: "btn tiny danger-outline" }, "Close");
    btn.addEventListener("click", async () => {
      if (!confirm(`Close ${p.symbol} ${p.action} ${p.volume} lots (ticket ${p.ticket})?`)) return;
      try { await api(`/api/positions/${p.ticket}/close`, "POST"); toast("Close sent."); } catch (e) { toast(e.message, true); }
    });
    return el("tr", {},
      el("td", {}, p.agent || "–"), el("td", {}, p.symbol), el("td", { class: p.action === "BUY" ? "pos" : "neg" }, p.action),
      el("td", { class: "num" }, String(p.volume)), el("td", { class: "num" }, num(p.price)),
      el("td", { class: "num" }, num(p.price_current)), el("td", { class: "num" }, num(p.sl)), el("td", { class: "num" }, num(p.tp)),
      el("td", { class: "num " + cls(p.profit ?? p.pnl) }, signed(p.profit ?? p.pnl)),
      el("td", { class: "num " + cls(p.swap) }, p.swap ? signed(p.swap) : "–"), el("td", {}, btn));
  }));
}

function renderTrades(rows) {
  const body = $("trades");
  const closed = rows.filter((t) => t.status === "CLOSED");
  if (!closed.length) { body.replaceChildren(el("tr", {}, el("td", { colspan: 9, class: "empty" }, "No closed trades yet."))); return; }
  body.replaceChildren(...closed.slice(0, 30).map((t) => el("tr", {},
    el("td", {}, fmtTime(t.close_time || t.timestamp)), el("td", {}, t.agent || "legacy"), el("td", {}, t.symbol),
    el("td", {}, t.action), el("td", { class: "num" }, String(t.volume)), el("td", { class: "num" }, num(t.price)),
    el("td", { class: "num" }, num(t.close_price)), el("td", { class: "num " + cls(t.pnl) }, signed(t.pnl)),
    el("td", { class: "muted" }, t.close_reason || "–"))));
}

function renderLogs(rows) {
  $("logs").replaceChildren(...(rows.length ? rows.slice(0, 15).map((r) =>
    el("li", {}, el("span", { class: "muted" }, fmtTime(r.timestamp) + " · " + r.component), el("br"), r.message))
    : [el("li", { class: "muted" }, "Nothing to report.")]));
}

// ---------------------------------------------------------------- actions
for (const card of document.querySelectorAll(".agent-card")) {
  for (const b of card.querySelectorAll("[data-action]")) {
    b.addEventListener("click", async () => {
      const agent = card.dataset.agent, action = b.dataset.action;
      if (action === "stop" && !confirm(`Stop the ${agent} agent and close all of its positions?`)) return;
      try {
        const r = await api(`/api/agents/${agent}/${action}`, "POST");
        toast(`${agent} → ${r.state}` + (r.closed_positions ? ` (${r.closed_positions} closed)` : ""));
        refresh();
      } catch (e) { toast(e.message, true); }
    });
  }
}

$("kill-btn").addEventListener("click", async () => {
  if (!confirm("KILL SWITCH: stop both agents and close every open position now?")) return;
  try { const r = await api("/api/kill", "POST"); toast(`Stopped. ${r.closed_positions} position(s) closed.`); refresh(); }
  catch (e) { toast(e.message, true); }
});
$("reset-btn").addEventListener("click", async () => {
  if (!confirm("Reset loss-streak counters and the daily lockout?")) return;
  try { await api("/api/reset_circuit_breaker", "POST"); toast("Circuit breaker reset."); refresh(); }
  catch (e) { toast(e.message, true); }
});
$("logout-btn").addEventListener("click", async () => { await api("/api/logout", "POST").catch(() => {}); window.location.href = "/login"; });

// ---------------------------------------------------------------- data flow
async function refresh() {
  try {
    const [o, p] = await Promise.all([api("/api/overview"), api("/api/positions")]);
    renderOverview(o); renderPositions(p);
  } catch (e) { /* handled by api() */ }
}
async function refreshSlow() {
  try { renderTrades(await api("/api/trades?limit=60")); renderLogs(await api("/api/logs")); } catch (e) { }
}

// ---------------------------------------------------------------- live updates
let lastUpdate = 0, wsOpen = false, pollTimer = null;

function markUpdated() { lastUpdate = Date.now(); }

function connectWs() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onopen = () => { wsOpen = true; if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } };
  ws.onmessage = (m) => { const d = JSON.parse(m.data); renderOverview(d.overview); renderPositions(d.positions); markUpdated(); };
  ws.onclose = () => {
    wsOpen = false;
    if (!pollTimer) pollTimer = setInterval(() => refresh().then(markUpdated), 2000);  // fallback while reconnecting
    setTimeout(connectWs, 3000);
  };
}

setInterval(() => {
  const pill = $("live");
  const age = lastUpdate ? (Date.now() - lastUpdate) / 1000 : Infinity;
  if (age < 5) { pill.textContent = (wsOpen ? "Live" : "Polling") + " · updated " + Math.floor(age) + "s ago"; pill.className = "pill ok"; }
  else if (age < 30) { pill.textContent = "Delayed · " + Math.floor(age) + "s ago"; pill.className = "pill warn"; }
  else { pill.textContent = "No updates - bot offline?"; pill.className = "pill bad"; }
}, 1000);

refresh().then(markUpdated); refreshSlow();
connectWs();
setInterval(refreshSlow, 10000);
