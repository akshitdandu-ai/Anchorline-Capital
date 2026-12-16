"use strict";
const $ = (s, r = document) => r.querySelector(s);
function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : document.createTextNode(String(c)));
  return e;
}
const money = (x) => x == null ? "—" : Number(x).toLocaleString("en-US", { style: "currency", currency: "USD" });
const pct = (x) => x == null ? "—" : Number(x).toFixed(2) + "%";
const cls = (x) => x == null ? "" : Number(x) > 0 ? "pos" : Number(x) < 0 ? "neg" : "";
const GLOSS = {
  "P&L": "Profit and loss: how much the pretend account has gained or lost versus the starting $100,000.",
  "Equity": "Cash plus the current market value of all positions.",
  "Round trip": "One complete trade: a purchase and the later sale of the same position.",
  "Score": "The system's confidence ranking for a news-driven idea (0–1). Only scores above the policy threshold can be bought.",
  "Source multiplier": "How much the system currently trusts a news source, learned from completed trades. 1.00 means neutral/not enough evidence yet.",
  "Stop loss": "A pre-set loss level at which the position is sold.", "Take profit": "A pre-set gain level at which the position is sold.",
};
const ab = (t) => h("abbr", { title: GLOSS[t] || t }, t);
async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", ...opts, headers: { "x-requested-with": "anchorline", "content-type": "application/json", "x-anchorline-view": localStorage.getItem("anc_view") || "owner", ...(opts.headers || {}) } });
  if (r.status === 401 && !path.startsWith("/api/me") && !path.startsWith("/api/login")) { state.user = null; render(); throw new Error("signed out"); }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}
const state = { user: null, view: null };
// One address per person (open-access mode): /karthik, /owner, /family/family-01 ... /family/family-14. With sign-in, the account's own role decides.
const PERSON_PATH = (v) => v === "investment_head" ? "/karthik" : v === "owner" ? "/owner" : v.startsWith("family:fam") ? "/family/family-" + v.slice(10) : "/";
function pathPersona() {
  const p = location.pathname.replace(/\/+$/, "");
  if (p === "/karthik") return "investment_head";
  if (p === "/owner") return "owner";
  const m = p.match(/^\/family(?:\/family-(\d+))?$/);
  return m ? "family:fam" + String(m[1] || "1").padStart(2, "0") : null;
}
{ const pp = pathPersona(); if (pp) localStorage.setItem("anc_view", pp); }
const NAV = { investment_head: [["overview", "Overview"], ["trades", "Trades & evidence"], ["decisions", "Decisions & no-trades"], ["sources", "Sources & learning"], ["costs", "Daily costs"], ["system", "System"], ["status", "Status"], ["verify", "Verify"]],
  admin: [["overview", "Overview"], ["system", "System"], ["costs", "Daily costs"], ["status", "Status"], ["verify", "Verify"]], family_rep: [["family", "My family"], ["status", "Status"], ["verify", "Verify"]], owner: [["owner", "Summary"], ["status", "Status"], ["verify", "Verify"]] };

function banner(kind, text) { return h("p", { class: "banner " + kind }, text); }
function setBanners(list) { const b = $("#banners"); b.replaceChildren(...list); }
function table(cols, rows, empty = "Nothing recorded yet.") {
  if (!rows.length) return h("p", { class: "muted" }, empty);
  return h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, cols.map(c => h("th", { class: c.num ? "num" : "", scope: "col" }, c.t)))),
    h("tbody", {}, rows.map(r => h("tr", {}, cols.map(c => h("td", { class: (c.num ? "num " : "") + (c.cls ? c.cls(r) : "") }, c.f(r))))))));
}
function link(url) { return url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, "source ↗") : "—"; }

function equityChart(series) {
  const pts = series.points.map(p => ({ t: new Date(p.t), v: Number(p.equity) }));
  if (pts.length < 2) return h("p", { class: "muted" }, "The equity chart needs at least two recorded account snapshots; none/one recorded so far. Nothing is drawn rather than inventing a line.");
  const W = 800, H = 260, P = 48, lo = Math.min(...pts.map(p => p.v), 100000), hi = Math.max(...pts.map(p => p.v), 100000);
  const pad = (hi - lo) * 0.1 || 500, y0 = lo - pad, y1 = hi + pad, t0 = pts[0].t, t1 = pts[pts.length - 1].t;
  const x = t => P + (t - t0) / ((t1 - t0) || 1) * (W - P - 12), y = v => H - 28 - (v - y0) / (y1 - y0) * (H - 44);
  const ns = "http://www.w3.org/2000/svg", el = (n, a) => { const e = document.createElementNS(ns, n); for (const k in a) e.setAttribute(k, a[k]); return e; };
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img", "aria-label": `Equity over time, from ${money(pts[0].v)} to ${money(pts[pts.length - 1].v)}. Dashed line is the starting 100,000 dollars.` });
  svg.append(el("line", { x1: P, x2: W - 12, y1: y(100000), y2: y(100000), stroke: "currentColor", "stroke-dasharray": "4 4", opacity: .5 }));
  svg.append(el("path", { d: pts.map((p, i) => (i ? "L" : "M") + x(p.t).toFixed(1) + " " + y(p.v).toFixed(1)).join(" "), fill: "none", stroke: "#1f5fbf", "stroke-width": 2.2 }));
  for (const v of [y0 + pad, 100000, y1 - pad]) { const tx = el("text", { x: 4, y: y(v) + 4, "font-size": 11, fill: "currentColor" }); tx.textContent = Math.round(v).toLocaleString(); svg.append(tx); }
  return svg;
}

async function viewOverview() {
  const [o, ser] = await Promise.all([api("/api/overview"), api("/api/series/equity")]);
  const p = o.portfolio, root = h("div");
  root.append(h("h1", {}, "Overview"));
  if (!p.available) root.append(h("div", { class: "card" }, h("strong", {}, "No account reading yet. "), p.reason, ". Nothing is estimated in its place."));
  else root.append(h("div", { class: "grid" },
    kpi(ab("Equity"), money(p.equity)), kpi(ab("P&L"), money(p.pnl) + " (" + pct(p.pnl_pct) + ")", cls(p.pnl)), kpi("Today", money(p.day_pnl), cls(p.day_pnl)),
    kpi("Cash", money(p.cash)), kpi("Invested", pct(p.exposure_pct)), kpi(ab("Round trip") , `${o.round_trips.completed} of 20 target`)));
  root.append(h("p", { class: "muted" }, o.round_trips.note, " Now: ", o.pilot.now, o.pilot.market_open ? " — market open" : " — market closed"));
  root.append(h("h2", {}, "Equity over time"), equityChart(ser));
  root.append(h("h2", {}, "Open positions"), table([{ t: "Symbol", f: r => r.symbol }, { t: "Qty", num: 1, f: r => r.qty }, { t: "Avg cost", num: 1, f: r => money(r.avg) }, { t: "Market value", num: 1, f: r => money(r.mv) }, { t: "Unrealised", num: 1, f: r => money(r.upl), cls: r => cls(r.upl) }], p.positions || [], "No open positions."));
  root.append(h("h2", {}, "Plain-language summary"), h("div", { class: "card big" }, o.summary.sentences.map(s => h("p", {}, s))));
  return root;
}
function kpi(label, value, c = "") { return h("div", { class: "card kpi" }, h("div", { class: "l" }, label), h("div", { class: "v " + c }, value)); }

async function viewTrades() {
  const d = await api("/api/trades"), root = h("div", {}, h("h1", {}, "Trades & evidence"));
  root.append(h("p", { class: "muted" }, `Completed round trips: ${d.round_trips.completed} (wins ${d.round_trips.wins}, losses ${d.round_trips.losses}). Every entry stores its written reason and source link before the order is sent.`));
  if (!d.trades.length) root.append(h("p", { class: "muted" }, "No trades recorded. That is the honest state; trades are never forced."));
  for (const t of d.trades) {
    const det = h("details", {}, h("summary", {}, `${t.ticker} · ${t.state}${t.quarantined ? " · QUARANTINED" : ""} · entered ${t.entry_session || "—"} · sell by ${t.exit_deadline_session || "—"} · `, h("span", { class: cls(t.return_pct) }, t.return_pct != null ? pct(t.return_pct) : "open")),
      h("p", {}, h("strong", {}, "News event: "), t.news_headline || "—", " ", link(t.source_url)),
      h("p", {}, h("strong", {}, "Written reason (recorded before buying): "), t.entry_rationale || "missing"),
      h("p", {}, h("strong", {}, "Fills: "), `bought ${t.entry_qty} @ ${t.entry_avg_price || "—"}`, t.exit_qty && Number(t.exit_qty) ? `; sold ${t.exit_qty} @ ${t.exit_avg_price} (${t.exit_reason})` : ""),
      t.exit_rationale ? h("p", {}, h("strong", {}, "Exit reason: "), t.exit_rationale) : null,
      t.entry_rationale_detail ? h("p", { class: "muted" }, "Ways it could fail: ", (t.entry_rationale_detail.ways_trade_could_fail || []).join(" · "), " | Score ", t.entry_rationale_detail.score, " | Source multiplier ", t.entry_rationale_detail.source_reliability_multiplier) : null,
      t.outcome ? h("p", { class: "muted" }, "Outcome: ", JSON.stringify(t.outcome)) : null);
    root.append(det);
  }
  return root;
}

async function viewDecisions() {
  const d = await api("/api/decisions"), root = h("div", {}, h("h1", {}, "Decisions & no-trade explanations"));
  root.append(h("p", { class: "muted" }, "Every evaluated idea is recorded, including those rejected, with the reasons. ", ab("Score"), " must reach the policy threshold and pass every deterministic risk check."));
  root.append(table([{ t: "When (UTC)", f: r => r.at.slice(0, 16).replace("T", " ") }, { t: "Ticker", f: r => r.ticker }, { t: "Decision", f: r => h("span", { class: "badge " + (r.decision === "BUY" ? "good" : "warn") }, r.decision) },
    { t: "Score", num: 1, f: r => r.score }, { t: "Headline", f: r => h("span", {}, r.headline || "", " ", link(r.source_url)) }, { t: "Reasons", f: r => (r.reasons || []).join("; ") || "—" }], d.decisions, "No ideas have been evaluated yet."));
  root.append(h("h2", {}, "News items rejected before evaluation"), table([{ t: "Reason", f: r => r.reason }, { t: "Count", num: 1, f: r => r.count }], d.rejected_news, "None recorded."));
  return root;
}

async function viewSources() {
  const d = await api("/api/sources"), root = h("div", {}, h("h1", {}, "Sources & learning"));
  root.append(h("p", { class: "muted" }, ab("Source multiplier"), " stays neutral (1.00) until a source has at least 3 completed-trade observations, and is bounded between 0.7 and 1.2. Documented prior tiers are not learned values."));
  root.append(table([{ t: "Source", f: r => r.name }, { t: "Status", f: r => h("span", { class: "badge " + (r.status === "ok" ? "good" : r.status === "unknown" ? "" : "bad") }, r.status) }, { t: "Last success", f: r => r.last_success_at || "never" },
    { t: "Prior", num: 1, f: r => r.prior_reliability }, { t: "Learned ×", num: 1, f: r => r.learned ? Number(r.learned.multiplier).toFixed(2) : "1.00" }, { t: "Obs", num: 1, f: r => r.learned ? Number(r.learned.observations).toFixed(1) : "0" },
    { t: "W/L/flat", f: r => r.learned ? `${r.learned.wins}/${r.learned.losses}/${r.learned.inconclusive}` : "—" }, { t: "Last error", f: r => r.last_error || "—" }], d.sources));
  root.append(h("h2", {}, "Weight-change history"), table([{ t: "When", f: r => r.at.slice(0, 16).replace("T", " ") }, { t: "Source", f: r => r.source }, { t: "Why", f: r => r.reason }], d.history, "No completed trades have taught the system anything yet."));
  return root;
}

async function viewCosts() {
  const d = await api("/api/costs"), root = h("div", {}, h("h1", {}, "Daily costs"));
  root.append(h("div", { class: "card" }, h("strong", {}, "Known/estimated total: "), money(d.known_total_usd), d.unknown_items ? h("span", { class: "badge warn" }, ` ${d.unknown_items} item(s) with UNKNOWN cost`) : null, h("p", { class: "muted" }, d.note)));
  root.append(table([{ t: "Day", f: r => r.day }, { t: "Provider", f: r => r.provider }, { t: "Known USD", num: 1, f: r => money(r.known_usd) }, { t: "Unknown items", num: 1, f: r => r.unknown_items }, { t: "Units", num: 1, f: r => r.units }, { t: "Basis", f: r => r.basis.join(", ") }], d.lines, "No costs recorded yet."));
  return root;
}

async function viewSystem() {
  const d = await api("/api/system"), root = h("div", {}, h("h1", {}, "System"));
  root.append(h("div", { class: "card" }, `Mode: ${d.config.trading_mode} · broker host ${d.config.broker_host} · data feed ${d.config.market_data_feed} · model ${d.config.llm_model} · policy/report email: ${d.config.control_sender}`));
  root.append(h("h2", {}, "Open incidents"), table([{ t: "Kind", f: r => r.kind }, { t: "Severity", f: r => r.severity }, { t: "Since", f: r => r.since }, { t: "Detail", f: r => JSON.stringify(r.detail) }], d.health.open_incidents, "None."));
  root.append(h("h2", {}, "Heartbeats"), table([{ t: "Component", f: r => r[0] }, { t: "Age (s)", num: 1, f: r => r[1].age_seconds }, { t: "Detail", f: r => JSON.stringify(r[1].detail) }], Object.entries(d.health.heartbeats), "No heartbeat yet: the scheduler has not run."));
  root.append(h("h2", {}, "Scheduled jobs"), table([{ t: "Job", f: r => r.name }, { t: "Key", f: r => r.key }, { t: "Status", f: r => r.status }, { t: "Due (UTC)", f: r => r.due }, { t: "Attempts", num: 1, f: r => r.attempts }, { t: "Error", f: r => r.error || "" }], d.jobs));
  root.append(h("h2", {}, "Policy versions"), table([{ t: "Ver", num: 1, f: r => r.version }, { t: "Source", f: r => r.source }, { t: "Effective", f: r => r.effective_at }, { t: "Sender", f: r => r.sender || "—" }, { t: "Changes", f: r => Object.entries(r.diff).map(([k, v]) => `${k}: ${v.old}→${v.new}`).join(", ") || "baseline" }], d.policy_history));
  root.append(h("h2", {}, "Email log"), h("p", { class: "muted" }, "“accepted” means the mail provider took the message; inbox delivery is not confirmed."), table([{ t: "When", f: r => r.at.slice(0, 16).replace("T", " ") }, { t: "Dir", f: r => r.direction }, { t: "Kind", f: r => r.kind }, { t: "Subject", f: r => r.subject }, { t: "Status", f: r => r.status }, { t: "Auth", f: r => r.auth || "—" }, { t: "Receipt", f: r => r.provider_receipt || "—" }, { t: "Outcome", f: r => r.outcome && r.outcome.reason ? r.outcome.reason : "" }], d.emails, "No email activity yet."));
  return root;
}

async function viewFamily() {
  const d = await api("/api/family"), root = h("div", {}, h("h1", {}, d.family ? `${d.family} — your share` : "Your share"));
  if (!d.available) return root.append(h("div", { class: "card" }, d.reason)) || root;
  if (d.allocation_is_illustrative) root.append(banner("warn", d.allocation_note));
  root.append(h("div", { class: "grid" }, kpi("Your share of the portfolio", d.share_pct + "%"), kpi("Starting amount (pretend)", money(d.initial_capital)), kpi("Current value", money(d.equity)), kpi(ab("P&L"), money(d.pnl) + " (" + pct(d.pnl_pct) + ")", cls(d.pnl)), kpi("Today", money(d.day_pnl), cls(d.day_pnl))));
  root.append(h("p", { class: "muted" }, "As of ", d.as_of, ". This is your proportional share of one pooled paper portfolio; nobody's real money is invested."));
  root.append(h("h2", {}, "What the system did, and why"));
  if (!d.trades.length) root.append(h("p", { class: "muted" }, "No trades yet. The system only trades on specific public news and never forces a trade."));
  for (const t of d.trades) root.append(h("details", {}, h("summary", {}, `${t.ticker} · ${t.state} · `, h("span", { class: cls(t.return_pct) }, t.return_pct != null ? pct(t.return_pct) : "open")), h("p", {}, t.news_headline || "", " ", link(t.source_url)), h("p", {}, t.entry_rationale || ""), t.net_pnl_share != null ? h("p", {}, "Your share of the result: ", money(t.net_pnl_share)) : null));
  return root;
}

async function viewOwner() {
  const d = await api("/api/owner"), root = h("div", {}, h("h1", {}, "How is the pilot going?"));
  if (d.simulated) root.append(banner("warn", "SIMULATED DATA — this is a test fixture, not the paper account."));
  root.append(h("div", { class: "card big" }, d.summary.sentences.map(s => h("p", {}, s))));
  if (d.summary.stale) root.append(banner("warn", "The latest account reading is old or missing, so the numbers above may be out of date."));
  return root;
}

async function viewStatus() {
  const d = await api("/api/status"), root = h("div", {}, h("h1", {}, "Status"));
  const c = d.control;
  root.append(h("div", { class: "card" }, c.close_all ? h("span", { class: "badge bad" }, "PAUSED AND CLOSING: all positions are being sold, no new entries") : c.paused ? h("span", { class: "badge warn" }, "PAUSED: no new entries (exits still run)") : h("span", { class: "badge good" }, "Running normally"),
    c.since ? h("p", { class: "muted" }, `Last control command: ${c.command || "?"} at ${c.since}. Only an authenticated email from the control address can change this.`) : null,
    h("p", { class: "muted" }, "Account data age: ", d.account_data_age_seconds == null ? "no reading yet (readings are taken while the market is open)" : Math.round(d.account_data_age_seconds / 60) + " min", " · checked ", d.now)));
  if (d.open_incidents.length) root.append(banner("bad", d.open_incidents.length + " open incident(s): " + d.open_incidents.map(i => i.kind).join(", ")));
  if (d.orders_not_confirmed_by_broker.length) root.append(banner("bad", d.orders_not_confirmed_by_broker.length + " order(s) not confirmed by the broker for over 10 minutes: " + d.orders_not_confirmed_by_broker.map(o => o.ticker + " " + o.side).join(", ")));
  root.append(h("h2", {}, "Scheduled jobs"), table([{ t: "Job", f: r => r.name }, { t: "Last run (UTC)", f: r => r.last_run ? r.last_run.slice(0, 19).replace("T", " ") : "never" }, { t: "Result", f: r => r.last_status ? h("span", { class: "badge " + (r.last_status === "done" ? "good" : "bad") }, r.last_status) : "—" },
    { t: "Next due (UTC)", f: r => r.next_due ? r.next_due.slice(0, 19).replace("T", " ") : "none queued" }, { t: "Failures (total)", num: 1, f: r => r.failed_total }, { t: "Last error", f: r => r.last_error || "—" }], d.jobs, "No jobs have been scheduled yet."));
  root.append(h("h2", {}, "News sources"), table([{ t: "Source", f: r => r.name }, { t: "Status", f: r => h("span", { class: "badge " + (r.status === "ok" ? "good" : r.status === "unknown" ? "" : "bad") }, r.status) }, { t: "Last success", f: r => r.last_success_at || "never" }, { t: "Last error", f: r => r.last_error || "—" }], d.sources));
  return root;
}

async function viewVerify() {
  const d = await api("/api/verify"), root = h("div", {}, h("h1", {}, "Verify this site against Alpaca"));
  root.append(h("div", { class: "card" }, h("strong", {}, "Running version: "), h("code", {}, d.running_commit)));
  root.append(h("ol", {}, d.steps.map(x => h("li", {}, x))));
  root.append(h("h2", {}, "Recent orders (newest first)"), table([{ t: "Ticker", f: r => r.ticker }, { t: "Side", f: r => r.side }, { t: "Qty", num: 1, f: r => r.qty }, { t: "Filled", num: 1, f: r => r.filled_qty }, { t: "Avg fill", num: 1, f: r => r.avg_fill_price || "—" },
    { t: "Status", f: r => r.status }, { t: "Submitted (UTC)", f: r => r.submitted_at ? r.submitted_at.slice(0, 19).replace("T", " ") : "—" }, { t: "Alpaca order id", f: r => h("code", {}, r.broker_order_id || "not yet assigned") }, { t: "Client order id", f: r => h("code", {}, r.client_order_id) }], d.orders, "No orders placed yet."));
  return root;
}

const VIEWS = { overview: viewOverview, trades: viewTrades, decisions: viewDecisions, sources: viewSources, costs: viewCosts, system: viewSystem, family: viewFamily, owner: viewOwner, status: viewStatus, verify: viewVerify };

function loginForm() {
  const err = h("p", { class: "neg", role: "alert" });
  return h("form", { class: "login", onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    try { state.user = await api("/api/login", { method: "POST", body: JSON.stringify({ username: $("#u").value, password: $("#p").value }) }); state.view = null; render(); }
    catch (ex) { err.textContent = ex.message; }
  } }, h("h1", {}, "Sign in"), h("label", { for: "u" }, "Username"), h("input", { id: "u", autocomplete: "username", required: true }),
    h("label", { for: "p" }, "Password"), h("input", { id: "p", type: "password", autocomplete: "current-password", required: true }), err, h("button", { class: "btn primary", type: "submit" }, "Sign in"));
}

async function render() {
  const main = $("#main"), nav = $("#nav"), who = $("#who");
  if (!state.user) {
    try { state.user = await api("/api/me"); } catch (e) { state.user = null; }
  }
  if (!state.user) { nav.replaceChildren(); who.replaceChildren(); setBanners([]); main.replaceChildren(loginForm()); return; }
  const items = NAV[state.user.role] || [];
  state.view = state.view && items.some(i => i[0] === state.view) ? state.view : items[0][0];
  nav.replaceChildren(...items.map(([k, label]) => h("button", { "aria-current": k === state.view ? "page" : null, onclick: () => { state.view = k; render(); } }, label)));
  if (state.user.open_access) {
    const fams = (await api("/api/families").catch(() => ({ families: [] }))).families;
    const cur = localStorage.getItem("anc_view") || "owner";
    const sel = h("select", { "aria-label": "Choose which view to open", onchange: (e) => { localStorage.setItem("anc_view", e.target.value); history.replaceState(null, "", PERSON_PATH(e.target.value)); state.user = null; state.view = null; render(); } },
      h("option", { value: "owner" }, "Owner summary (plain language)"), h("option", { value: "investment_head" }, "Investment Head (full evidence and costs)"),
      ...fams.map(f => h("option", { value: "family:" + f.id }, "Family: " + f.name)));
    sel.value = cur;
    const famFirst = fams[0] ? "/family/" + fams[0].slug : "/family";
    const people = h("span", { class: "people", "aria-label": "Pages for each person" },
      [["/karthik", "Karthik", cur === "investment_head"], [famFirst, "Family", cur.startsWith("family:")], ["/owner", "Owner", cur === "owner"]]
        .map(([href, label, on]) => h("a", { href, "aria-current": on ? "page" : null }, label)));
    who.replaceChildren(people, h("label", { class: "muted" }, " View: "), sel);
  } else {
    who.replaceChildren(h("span", { class: "muted" }, state.user.display_name + " "), h("button", { class: "btn", onclick: async () => { await api("/api/logout", { method: "POST" }).catch(() => {}); state.user = null; render(); } }, "Sign out"));
  }
  main.replaceChildren(h("p", { class: "muted" }, "Loading…"));
  try {
    main.replaceChildren(await VIEWS[state.view]());
    try {
      if (["investment_head", "admin"].includes(state.user.role)) {
        const o = await api("/api/overview"), b = [];
        if (o.simulated) b.push(banner("warn", "SIMULATED DATA: figures come from a test fixture, not the Alpaca paper account."));
        if (o.portfolio.available && o.pilot.market_open && o.portfolio.age_seconds > 900) b.push(banner("warn", `Account data is ${Math.round(o.portfolio.age_seconds / 60)} minutes old during market hours. The scheduler may be down.`));
        if (o.health.open_incidents.length) b.push(banner("bad", `${o.health.open_incidents.length} open incident(s): ` + o.health.open_incidents.map(i => i.kind).join(", ")));
        if (state.user.open_access) b.unshift(banner("warn", "Open access: this dashboard has no sign-in, so anyone with the link can open any view, including every family's share."));
        setBanners(b);
      } else setBanners(state.user.open_access ? [banner("warn", "Open access: this dashboard has no sign-in, so anyone with the link can open any view, including every family's share.")] : []);
    } catch (e) { /* banners are best-effort */ }
  } catch (e) { main.replaceChildren(h("div", { class: "card" }, h("strong", { class: "neg" }, "Could not load this view: "), e.message)); }
  main.focus({ preventScroll: true });
}
render();
