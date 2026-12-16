"use strict";
/* Anchorline dashboard (vanilla JS, no framework, no inline HTML from data: everything is built with textContent). */
const $ = (s, r = document) => r.querySelector(s);
const NS = "http://www.w3.org/2000/svg";
function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : document.createTextNode(String(c)));
  return e;
}
function s(tag, attrs, ...kids) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) e.setAttribute(k, v);
  for (const c of kids.flat()) if (c != null) e.append(c.nodeType ? c : document.createTextNode(String(c)));
  return e;
}
const ICONS = {
  anchor: ["circle|cx=12,cy=5,r=2.4", "path|d=M12 7.5V21M7 12h10M4 15c0 3.5 3.5 6 8 6s8-2.5 8-6"], home: ["path|d=M3 11l9-8 9 8M5 10v10h14V10"], trend: ["path|d=M3 17l6-6 4 4 8-8"],
  ban: ["circle|cx=12,cy=12,r=9", "path|d=M5.6 5.6l12.8 12.8"], file: ["path|d=M7 3h8l4 4v14H7zM15 3v4h4"], inbox: ["path|d=M3 13h5l1 3h6l1-3h5M5 5h14l2 8v6H3v-6z"],
  wifi: ["path|d=M5 12a10 10 0 0 1 14 0M8 15a6 6 0 0 1 8 0M12 19h.01"], pulse: ["path|d=M3 12h4l3-8 4 16 3-8h4"], menu: ["path|d=M4 7h16M4 12h16M4 17h16"],
};
function icon(name, size = 16) {
  const el = s("svg", { width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
  for (const spec of ICONS[name] || []) { const [t, a] = spec.split("|"); const p = {}; a.split(/,(?=[a-z-]+=)/).forEach(kv => { const i = kv.indexOf("="); p[kv.slice(0, i)] = kv.slice(i + 1); }); el.append(s(t, p)); }
  return el;
}
const money = (x, d = 2) => x == null ? "—" : Number(x).toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: d, maximumFractionDigits: d });
const pct = (x, d = 2) => x == null ? "—" : (Number(x) > 0 ? "+" : "") + Number(x).toFixed(d) + "%";
const tone = (x) => x == null ? "" : Number(x) > 0 ? "up" : Number(x) < 0 ? "down" : "";
function safeUrl(u) { try { const x = new URL(u); return x.protocol === "https:" || x.protocol === "http:" ? x.href : null; } catch (e) { return null; } }
function ext(u, text) { const ok = safeUrl(u); return ok ? h("a", { class: "link", href: ok, target: "_blank", rel: "noopener noreferrer" }, text || u) : h("span", { class: "muted" }, "no link recorded"); }
function fmtT(iso) {
  if (!iso) return "—";
  const d = new Date(iso); if (isNaN(d)) return String(iso);
  const f = (tz, o) => new Intl.DateTimeFormat("en-GB", { timeZone: tz, ...o }).format(d);
  return `${f("Asia/Kolkata", { weekday: "short", day: "numeric", month: "short" })}, ${f("Asia/Kolkata", { hour: "2-digit", minute: "2-digit", hour12: false })} IST (${f("America/New_York", { hour: "2-digit", minute: "2-digit", hour12: false })} ET)`;
}
const short = (iso) => iso ? iso.slice(0, 16).replace("T", " ") : "—";

/* ---------------------------------------------------------------- api + state */
const state = { user: null, route: null, families: null, menuOpen: false };
async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", ...opts, headers: { "x-requested-with": "anchorline", "content-type": "application/json", "x-anchorline-view": localStorage.getItem("anc_view") || "owner", ...(opts.headers || {}) } });
  if (r.status === 401 && !path.startsWith("/api/me") && !path.startsWith("/api/login")) { state.user = null; throw Object.assign(new Error("signed out"), { status: 401 }); }
  if (!r.ok) throw Object.assign(new Error((await r.json().catch(() => ({}))).detail || r.statusText), { status: r.status });
  return r.json();
}

/* ---------------------------------------------------------------- routing: one address per page and per person */
const PLAIN = { "/": "overview", "/trades": "trades", "/news": "news", "/ideas": "ideas", "/rules": "rules", "/inbox": "inbox", "/sources": "sources", "/status": "status", "/verify": "verify", "/costs": "costs", "/system": "system", "/karthik": "karthik", "/owner": "owner", "/family": "family" };
function matchRoute(path) {
  path = path.replace(/\/+$/, "") || "/";
  let m;
  if ((m = path.match(/^\/trades\/([^/]+)$/))) return { view: "trade", id: m[1], path };
  if ((m = path.match(/^\/family\/family-(\d+)$/))) return { view: "family", n: String(m[1]).padStart(2, "0"), path };
  return { view: PLAIN[path] || "notfound", path };
}
const PERSON_PATH = (v) => v === "investment_head" ? "/karthik" : v === "owner" ? "/owner" : v.startsWith("family:fam") ? "/family/family-" + v.slice(10) : "/";
function personaOf(route) {
  if (route.view === "karthik") return "investment_head";
  if (route.view === "owner") return "owner";
  if (route.view === "family") return "family:fam" + (route.n || "01");
  return null;
}
function go(path) { if (path !== location.pathname + location.search) history.pushState(null, "", path); state.menuOpen = false; render(); window.scrollTo(0, 0); }
document.addEventListener("click", (e) => {
  const a = e.target.closest && e.target.closest("a[data-go]");
  if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
  e.preventDefault();
  go(a.getAttribute("href"));
});
addEventListener("popstate", () => render());
const nav = (href, ...kids) => h("a", { href, "data-go": "" }, ...kids);

/* ---------------------------------------------------------------- small components */
const tag = (text, kind = "") => h("span", { class: "tag " + kind }, text);
const stateTag = (st) => tag(st, st === "closed" ? "violet" : /open|filled/.test(st) ? "good" : /reject|cancel|quarantine/.test(st) ? "bad" : "warn");
function table(cols, rows, empty = "Nothing recorded yet.", rowHref) {
  if (!rows.length) return h("p", { class: "empty" }, empty);
  return h("div", { class: "scroll" }, h("table", { class: "table" }, h("thead", {}, h("tr", {}, cols.map(c => h("th", { class: c.num ? "num" : "", scope: "col" }, c.t)))),
    h("tbody", {}, rows.map(r => h("tr", { class: rowHref ? "row" : "" }, cols.map(c => h("td", { class: c.num ? "num" : "" }, c.f(r))))))));
}
const kv = (pairs) => h("dl", { class: "kv" }, pairs.filter(Boolean).map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v))));
const tile = (label, value, sub, toneClass) => h("div", { class: "tile" }, h("span", {}, label), h("strong", { class: toneClass || "" }, value), sub != null ? h("small", {}, sub) : null);
const card = (title, ...kids) => h("section", { class: "card" }, title ? h("h2", {}, title) : null, ...kids);
function pageHead(title, lead, facts) { return h("div", { class: "head" }, h("h1", {}, title), lead ? h("p", {}, lead) : null, facts ? h("div", { class: "facts" }, facts) : null); }
const note = (text, bad) => h("p", { class: "notice" + (bad ? " bad" : "") }, text);

/* line chart of account value over time (only real snapshots), with the SPY / S&P 500 line when real SPY prices were recorded */
function chart(points, bench) {
  const W = 640, H = 230, L = 58, R = 12, T = 12, B = 26;
  if (points.length < 2) return h("p", { class: "empty" }, "The chart appears once the account has been read at least twice (readings are taken while the market is open).");
  const ys = points.map(p => Number(p.equity)), ts = points.map(p => new Date(p.t).getTime());
  const bs = bench && bench.series.length > 1 ? bench.series.map(p => Number(p.value)) : [], bts = bench && bs.length ? bench.series.map(p => new Date(p.t).getTime()) : [];
  let lo = Math.min(...ys, ...bs), hi = Math.max(...ys, ...bs); if (hi - lo < 50) { const m = (hi + lo) / 2; lo = m - 25; hi = m + 25; } const pad = (hi - lo) * 0.12; lo -= pad; hi += pad;
  const x0 = Math.min(...ts, ...bts), x1 = Math.max(...ts, ...bts) || x0 + 1, X = (t) => L + (x1 === x0 ? 0 : (t - x0) / (x1 - x0)) * (W - L - R), Y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const line = points.map((p, i) => `${i ? "L" : "M"}${X(ts[i]).toFixed(1)} ${Y(ys[i]).toFixed(1)}`).join(" ");
  const bline = bs.length ? bs.map((v, i) => `${i ? "L" : "M"}${X(bts[i]).toFixed(1)} ${Y(v).toFixed(1)}`).join(" ") : "";
  const area = `${line} L${X(ts[ts.length - 1]).toFixed(1)} ${H - B} L${X(ts[0]).toFixed(1)} ${H - B} Z`;
  const day = (t) => new Intl.DateTimeFormat("en-GB", { timeZone: "America/New_York", weekday: "short", day: "numeric", month: "short" }).format(new Date(t));
  const grid = [0, .5, 1].map(f => { const v = hi - f * (hi - lo), y = T + f * (H - T - B); return [s("line", { x1: L, x2: W - R, y1: y, y2: y, stroke: "rgba(255,255,255,.07)" }), s("text", { x: L - 8, y: y + 4, "text-anchor": "end", class: "lbl" }, "$" + Math.round(v).toLocaleString("en-US"))]; });
  const sg = (v) => (Number(v) >= 0 ? "+" : "") + Number(v).toFixed(2) + "%";
  const legend = bs.length ? h("p", { class: "legend" }, h("span", { class: "sw acc" }), "Portfolio ", h("b", {}, sg(bench.portfolio_return_pct)), h("span", { class: "sw spy" }), "S&P 500 (SPY) ", h("b", {}, sg(bench.spy_return_pct)),
    h("span", { class: "muted" }, " since " + new Intl.DateTimeFormat("en-GB", { timeZone: "America/New_York", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(bench.from)) + " ET. " + bench.note)) : null;
  return h("div", { class: "chart" }, s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Account value from ${day(x0)} to ${day(x1)}, latest ${money(ys[ys.length - 1])}` + (bs.length ? `; S&P 500 fund over the same time ${sg(bench.spy_return_pct)}, portfolio ${sg(bench.portfolio_return_pct)}` : "") },
    s("defs", {}, s("linearGradient", { id: "ga", x1: 0, y1: 0, x2: 0, y2: 1 }, s("stop", { offset: "0", "stop-color": "#17be62", "stop-opacity": ".45" }), s("stop", { offset: "1", "stop-color": "#17be62", "stop-opacity": "0" }))),
    ...grid.flat(), s("path", { d: area, fill: "url(#ga)" }), s("path", { d: line, fill: "none", stroke: "#1fc46b", "stroke-width": 2, "stroke-linejoin": "round" }),
    bs.length ? s("path", { d: bline, fill: "none", stroke: "#c9d1cc", "stroke-width": 1.6, "stroke-dasharray": "5 4", "stroke-linejoin": "round" }) : null,
    s("text", { x: L, y: H - 6, class: "lbl" }, day(x0)), s("text", { x: W - R, y: H - 6, "text-anchor": "end", class: "lbl" }, day(x1))), legend);
}

function calendar(pilot) {
  const start = new Date(pilot.start + "T00:00:00Z"), y = start.getUTCFullYear(), m = start.getUTCMonth();
  const first = new Date(Date.UTC(y, m, 1)), lead = (first.getUTCDay() + 6) % 7, days = new Date(Date.UTC(y, m + 1, 0)).getUTCDate(), sess = new Set(pilot.sessions);
  const cells = ["M", "T", "W", "T", "F", "S", "S"].map(d => h("b", {}, d));
  for (let i = 0; i < lead; i++) cells.push(h("span", { class: "off" }, ""));
  for (let d = 1; d <= days; d++) {
    const iso = `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    cells.push(h("span", { class: iso === pilot.today ? "now" : sess.has(iso) ? "on" : "", title: sess.has(iso) ? "pilot trading day" : null }, d));
  }
  return h("div", {}, h("h2", {}, new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", month: "long", year: "numeric" }).format(first)), h("div", { class: "cal", role: "img", "aria-label": "Pilot trading days are highlighted" }, cells));
}

/* ---------------------------------------------------------------- shell (header, pills, view picker) */
const OPEN = () => !!(state.user && state.user.open_access);
function allowed() {
  const r = state.user.role;
  return { karthik: OPEN() || r === "investment_head" || r === "admin", owner: OPEN() || r === "owner", family: OPEN() || r === "family_rep", costs: r === "investment_head" || r === "admin", system: r === "investment_head" || r === "admin" };
}
function familyHref() {
  const cur = localStorage.getItem("anc_view") || "";
  if (cur.startsWith("family:fam")) return "/family/family-" + cur.slice(10);
  if (state.user && state.user.family_id && state.user.family_id.startsWith("fam")) return "/family/family-" + state.user.family_id.slice(3);
  return "/family/family-01";
}
function setPersona(path) { const p = personaOf(matchRoute(path)); if (p) { if (localStorage.getItem("anc_view") !== p) { localStorage.setItem("anc_view", p); if (OPEN()) state.user = null; } } }

function header(route) {
  const a = allowed(), here = route.view;
  const items = [["/", "Overview", here === "overview"], ["/trades", "Trades", here === "trades" || here === "trade"]];
  if (a.karthik) items.push(["/karthik", "Karthik", here === "karthik"]);
  if (a.family) items.push([familyHref(), "Family", here === "family"]);
  if (a.owner) items.push(["/owner", "Owner", here === "owner"]);
  items.push(["/verify", "Verify", here === "verify"]);
  const link = ([href, label, on]) => h("a", { href, "data-go": "", "aria-current": on ? "page" : null }, label);
  const sheet = state.menuOpen ? h("nav", { class: "sheet", id: "menu", "aria-label": "All pages" }, [...items, ["/news", "News", here === "news"], ["/ideas", "Ideas skipped", here === "ideas"], ["/rules", "Rules", here === "rules"], ["/inbox", "Inbox", here === "inbox"], ["/sources", "Sources", here === "sources"], ["/status", "Status", here === "status"]].map(link)) : null;
  const logo = h("a", { class: "logo", href: "/", "data-go": "" }, icon("anchor", 24), h("span", {}, "Anchorline"));
  const cta = h("a", { class: "cta", href: "/verify", "data-go": "" }, "How to verify");
  return h("header", { class: "nav" }, logo, h("nav", { class: "menu", "aria-label": "Main" }, items.map(link)), cta,
    h("button", { class: "burger", type: "button", "aria-expanded": String(state.menuOpen), "aria-controls": "menu", onclick: () => { state.menuOpen = !state.menuOpen; render(); } }, h("span", { class: "sr" }, "Menu"), icon("menu", 22)), sheet);
}
function subPills(route) {
  const a = allowed(), here = route.view;
  const pills = [["/trades", "Trades", here === "trades" || here === "trade"], ["/news", "News", here === "news"], ["/ideas", "Ideas skipped", here === "ideas"], ["/rules", "Rules", here === "rules"], ["/inbox", "Inbox", here === "inbox"], ["/sources", "Sources", here === "sources"], ["/status", "Status", here === "status"]];
  if (a.costs) pills.push(["/costs", "Daily costs", here === "costs"], ["/system", "System", here === "system"]);
  if (a.karthik) pills.push(["/karthik", "Karthik", here === "karthik"]);
  if (a.family) pills.push([familyHref(), "Family", here === "family"]);
  if (a.owner) pills.push(["/owner", "Owner", here === "owner"]);
  pills.push(["/verify", "Verify", here === "verify"]);
  return h("nav", { class: "sub", "aria-label": "Pages" }, pills.map(([href, label, on]) => h("a", { href, "data-go": "", "aria-current": on ? "page" : null }, label)));
}
async function viewBar() {
  if (!OPEN()) return h("div", { class: "viewbar" }, h("span", {}, "Signed in as " + state.user.display_name), h("button", { class: "btn", onclick: async () => { await api("/api/logout", { method: "POST" }).catch(() => {}); state.user = null; render(); } }, "Sign out"));
  if (!state.families) state.families = (await api("/api/families").catch(() => ({ families: [] }))).families;
  const cur = localStorage.getItem("anc_view") || "owner";
  const sel = h("select", { "aria-label": "Choose which view to open", onchange: (e) => { localStorage.setItem("anc_view", e.target.value); state.user = null; go(PERSON_PATH(e.target.value)); } },
    h("option", { value: "owner" }, "Owner summary (plain language)"), h("option", { value: "investment_head" }, "Investment Head (full evidence and costs)"), ...state.families.map(f => h("option", { value: "family:" + f.id }, "Family: " + f.name)));
  sel.value = cur;
  return h("div", { class: "viewbar" }, h("label", {}, "Viewing as "), sel, h("span", {}, "Open access: this dashboard has no sign-in, so anyone with the link can open any view."));
}


/* ---------------------------------------------------------------- extra widgets (real data only; the one decorative piece is labelled as such) */
/* Decoration only: a drawn candlestick chart with no prices on it, behind the headline. */
function candles() {
  const W = 1200, H = 420, STEP = 16, N = Math.ceil(W / STEP);
  let seed = 11; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const level = (x) => 235 + Math.sin(x / 150) * 70 + Math.sin(x / 41) * 20 - (x / W) * 55;
  const parts = []; let open = level(0);
  for (let i = 0; i < N; i++) {
    const x = i * STEP + 3, close = level(x + STEP) + (rnd() - 0.5) * 30, up = close < open, top = Math.min(open, close), hgt = Math.max(4, Math.abs(close - open)), col = up ? "#1fc46b" : "#b04038";
    parts.push(s("line", { x1: x + 4, x2: x + 4, y1: (top - 3 - rnd() * 14).toFixed(1), y2: (top + hgt + 3 + rnd() * 14).toFixed(1), stroke: col, "stroke-width": 1.2 }),
      s("rect", { x, y: top.toFixed(1), width: 8, height: hgt.toFixed(1), rx: 1, fill: col }));
    open = close;
  }
  return s("svg", { class: "candles", viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "xMidYMid slice", "aria-hidden": "true", focusable: "false" }, ...parts);
}
const OUTCOME = { traded: ["Bought", "good"], stopped: ["Passed scoring, stopped by a rule", "warn"], skipped: ["Read, not traded", "warn"], refused: ["Refused by a check", "bad"], waiting: ["Waiting to be read", ""], duplicate: ["Duplicate of another story", ""] };
/* A moving row of the latest headlines. Stops under the pointer, while focused, and with its button; stays still if the visitor asks for less motion. */
function marquee(cards) {
  const items = cards.slice(0, 14);
  if (!items.length) return null;
  const one = (hidden) => h("div", Object.assign({ class: "mq-set" }, hidden ? { "aria-hidden": "true", inert: "" } : {}),
    items.map(c => h("span", { class: "mq-item" }, tag((OUTCOME[c.outcome] || [c.outcome])[0], (OUTCOME[c.outcome] || [])[1] || ""), " ", ext(c.url, c.headline.length > 110 ? c.headline.slice(0, 107) + "…" : c.headline), h("small", {}, " " + c.source))));
  const root = h("section", { class: "mq", "aria-label": "Latest headlines the system has read" });
  const track = h("div", { class: "mq-track", style: `--mq-time:${Math.max(30, items.length * 7)}s` }, one(false), one(true));
  const btn = h("button", { class: "mq-btn", type: "button", "aria-pressed": "false", onclick: () => { const off = root.classList.toggle("off"); btn.setAttribute("aria-pressed", String(off)); btn.lastChild.textContent = off ? "Play headlines" : "Pause headlines"; } },
    icon("pulse", 14), h("span", { class: "sr" }, "Pause headlines"));
  root.append(h("div", { class: "mq-window" }, track), btn);
  return root;
}
const two = (n) => String(n).padStart(2, "0");
function countdownText(ms) { const x = Math.max(0, Math.floor(ms / 1000)); return `${two(Math.floor(x / 3600))}:${two(Math.floor(x / 60) % 60)}:${two(x % 60)}`; }
/* Counts down to the next step of the trading day. Uses the server's clock as the starting point so a wrong laptop clock cannot mislead. */
function nextUp(nx) {
  if (!nx) return card("Next up", h("p", { class: "empty" }, "The pilot's trading days are over."));
  const base = new Date(nx.now).getTime(), t0 = Date.now(), steps = nx.steps.map(x => ({ ...x, ms: new Date(x.at).getTime() })), nowMs = () => base + (Date.now() - t0);
  const out = h("b", { class: "cd", role: "timer", "aria-live": "off" }), what = h("span", {}), list = h("ol", { class: "steps" });
  const paint = () => {
    const n = nowMs(), i = steps.findIndex(x => x.ms > n);
    what.textContent = i < 0 ? "All steps for today are done" : steps[i].label;
    out.textContent = i < 0 ? "done" : countdownText(steps[i].ms - n);
    [...list.children].forEach((li, k) => { li.className = k < (i < 0 ? steps.length : i) ? "done" : k === i ? "next" : ""; });
  };
  steps.forEach(x => list.append(h("li", {}, h("span", {}, x.label), h("small", {}, fmtT(x.at)))));
  paint();
  const id = setInterval(() => { if (!out.isConnected) { clearInterval(id); return; } paint(); }, 1000);
  return card("Next up · " + nx.session, h("p", { class: "next" }, what, out), list);
}
function pips(done, open, total) {
  return h("div", { class: "pips", role: "img", "aria-label": `${done} completed and ${open} open, of ${total} wanted` }, Array.from({ length: total }, (_, i) => h("i", { class: i < done ? "full" : i < done + open ? "half" : "" })));
}
function cashBar(cashPct, floor) {
  const inv = Math.max(0, 100 - cashPct);
  return h("div", {}, h("div", { class: "bar", role: "img", "aria-label": `${inv.toFixed(0)} percent in stocks, ${cashPct.toFixed(0)} percent in cash` }, h("i", { style: `width:${inv}%` }), h("b", { class: "floor", style: `left:${100 - floor}%`, title: `Cash floor ${floor}%` })),
    h("p", { class: "muted" }, `${inv.toFixed(1)}% in stocks · ${cashPct.toFixed(1)}% cash · the cash floor is ${floor}%`));
}
const arrow = () => s("svg", { class: "flowarrow", viewBox: "0 0 44 24", "aria-hidden": "true" }, s("path", { class: "rail", d: "M2 12H36" }), s("path", { class: "dash", d: "M2 12H36" }), s("path", { class: "head", d: "M31 5l8 7-8 7" }));
function flow(f) {
  const steps = [["Stories read", f.read, "from public sources"], ["Analysed by the AI", f.analysed, "it only proposes"], ["Scored in code", f.scored, "ranked ideas"], ["Passed the twelve checks", f.passed, `of ${f.checked} tried`], ["Orders sent", f.orders, "to Alpaca paper"]];
  return h("div", { class: "flow" }, steps.flatMap(([l, n, sub], i) => [i ? arrow() : null, h("div", { class: "fstep" }, h("strong", {}, String(n)), h("span", {}, l), h("small", {}, sub))]));
}
const ICON_CHECK = (p) => p === true ? h("span", { class: "ck ok", title: "passed" }, "✓") : p === false ? h("span", { class: "ck no", title: "failed" }, "✕") : h("span", { class: "ck na", title: "not reached" }, "–");
function checksTable(checks) {
  if (!checks || !checks.length) return h("p", { class: "empty" }, "No rule-check record was stored for this decision.");
  return h("div", { class: "scroll" }, h("table", { class: "table checks" }, h("thead", {}, h("tr", {}, ["", "Check", "Found", "Needed"].map(x => h("th", { scope: "col" }, x)))),
    h("tbody", {}, checks.map(c => h("tr", {}, h("td", {}, ICON_CHECK(c.passed)), h("td", {}, c.n + ". " + c.name), h("td", {}, c.found), h("td", { class: "muted" }, c.needed))))));
}
/* Recomputes the fingerprint in the reader's own browser, so nobody has to take the stored one on trust. */
function hashCheck(text, expected) {
  const out = h("span", { role: "status" });
  const go = async () => {
    try {
      const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
      const hex = [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, "0")).join("");
      out.replaceChildren(hex === expected ? h("span", { class: "up" }, "✓ The text above still gives the fingerprint stored when the trade was planned.") : h("span", { class: "down" }, "✕ The text gives a different fingerprint: ", h("span", { class: "mono" }, hex)));
    } catch (e) { out.replaceChildren(h("span", { class: "muted" }, "This browser only allows the check on a secure page.")); }
  };
  return h("div", { class: "hashcheck" }, h("div", { class: "row" }, h("button", { class: "btn", type: "button", onclick: go }, "Check the fingerprint"), out),
    h("p", { class: "muted" }, "SHA-256 stored when the trade was planned: ", h("span", { class: "mono" }, expected)));
}

/* ---------------------------------------------------------------- pages */
async function viewOverview() {
  const [d, nb] = await Promise.all([api("/api/landing"), api("/api/news").catch(() => ({ cards: [] }))]), p = d.portfolio, rt = d.round_trips, pl = d.pilot;
  const hero = h("section", { class: "hero" }, candles(), h("h1", {}, h("em", {}, "Anchorline"), " Reads the News, Trades by the Rules."),
    h("p", {}, `An autonomous pilot trading a $100,000 paper portfolio in US stocks, ${pl.start} to ${pl.end}. Every position starts from a dated public news event, carries a written reason, and clears code-enforced risk checks before it reaches the broker.`),
    h("div", { class: "actions" }, h("a", { class: "btn primary", href: "/trades", "data-go": "" }, "See every trade"), h("a", { class: "btn", href: "/verify", "data-go": "" }, "How to verify")));
  const search = h("input", { type: "search", placeholder: "Trade ID or ticker", "aria-label": "Search trades by ticker or trade ID", onkeydown: (e) => { if (e.key === "Enter" && e.target.value.trim()) go("/trades?q=" + encodeURIComponent(e.target.value.trim())); } });
  const side = h("aside", { class: "side" }, h("div", { class: "brand" }, icon("anchor", 22), "Anchorline"), search,
    h("nav", { "aria-label": "Pages" }, [["/", "Overview", "home"], ["/trades", "Trades", "trend"], ["/news", "News", "wifi"], ["/ideas", "Ideas skipped", "ban"], ["/rules", "Rules", "file"], ["/inbox", "Inbox", "inbox"], ["/sources", "Sources", "wifi"], ["/status", "Status", "pulse"]]
      .map(([href, label, ic]) => h("a", { href, "data-go": "", "aria-current": href === "/" ? "page" : null }, icon(ic), label))),
    h("div", { class: "promo" }, h("div", {}, pl.day_no ? `Pilot day ${pl.day_no} of ${pl.days_total}` : `${pl.days_total} pilot sessions`), h("div", {}, h("strong", {}, rt.completed), ` / ${rt.target} trades`), h("a", { href: "/verify", "data-go": "" }, "Verify")));
  const ageMin = p.available ? Math.round(p.age_seconds / 60) : null;
  const strip = h("div", { class: "strip" }, h("span", { class: "badge" + (pl.market_open ? " open" : "") }, pl.market_open ? "Market open" : "Market closed"), h("span", {}, "Paper account"),
    h("span", {}, p.available ? (ageMin < 2 ? "Reconciled with Alpaca just now" : `Last account reading ${ageMin} min ago`) : "No account reading yet (taken while the market is open)"),
    d.control.paused ? tag(d.control.close_all ? "Paused and closing" : "Paused", "warn") : null, h("a", { class: "pill", href: "/rules", "data-go": "" }, d.policy_version ? `Rules v${d.policy_version}` : "Rules"));
  const stats = h("div", { class: "sidecard" }, calendar(pl), h("dl", { class: "rows" },
    ...[["Open positions", d.open_positions], ["Win rate", d.win_rate_pct != null ? d.win_rate_pct + "%" : "—"], ["Average hold", d.avg_hold_days != null ? d.avg_hold_days + " days" : "—"], ["Cash", d.cash_pct != null ? d.cash_pct + "%" : "—"],
      ["Largest position", d.largest_position_pct != null ? d.largest_position_pct + "% of 10%" : "—"], ["Open incidents", d.open_incidents.length]].map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, String(v))))));
  const main = h("div", { class: "main" }, d.series_source === "fixture" ? note("SIMULATED DATA: these figures come from a test fixture, not the Alpaca paper account.", true) : null, strip,
    h("div", { class: "grid3" },
      h("div", { class: "stat" }, h("span", {}, "Portfolio value"), h("strong", {}, p.available ? money(p.equity, 0) : "—"), h("i", { class: tone(p.pnl) }, p.available ? pct(p.pnl_pct) : "")),
      h("div", { class: "stat" }, h("span", {}, "Completed trades"), h("strong", {}, rt.completed + " / " + rt.target), h("i", {}, d.open_positions + " open")),
      stats,
      h("div", { class: "chartbox" }, h("h2", {}, "Account value over the pilot"), chart(d.series, d.benchmark))),
    h("div", { class: "extras" }, nextUp(d.next),
      card("Where the money is", p.available && d.cash_pct != null ? cashBar(Number(d.cash_pct), Number(d.cash_floor_pct || 15)) : h("p", { class: "empty" }, "No account reading yet."), h("p", { class: "muted", style: "margin-top:14px" }, "Trades wanted: ", String(rt.completed), " done, ", String(d.open_positions), " open, of ", String(rt.target)), pips(rt.completed, d.open_positions, rt.target)),
      Object.assign(card("Today's flow", flow(d.flow), h("p", { class: "muted" }, "Counted from the records since midnight New York time. Stories the sources refuse or the AI skips are normal; the system never forces a trade.")), { className: "card wide" })));
  return h("div", {}, hero, marquee(nb.cards), h("div", { class: "panel" }, side, main));
}


async function viewNews() {
  const d = await api("/api/news"), want = new URLSearchParams(location.search).get("o") || "all";
  const list = d.cards.filter(c => want === "all" || c.outcome === want);
  const pills = [["all", "All", d.cards.length], ...Object.keys(OUTCOME).filter(k => d.counts[k]).map(k => [k, OUTCOME[k][0], d.counts[k]])];
  return h("div", { class: "stack" }, pageHead("News", "What the system has read, how it rated each story, and what it did about it. Every headline opens the original."),
    h("nav", { class: "sub", "aria-label": "Filter by outcome" }, pills.map(([k, l, n]) => h("a", { href: k === "all" ? "/news" : "/news?o=" + k, "data-go": "", "aria-current": k === want ? "page" : null }, `${l} (${n})`))),
    list.length ? h("div", { class: "newslist" }, list.map(c => h("article", { class: "newsrow" },
      h("div", { class: "meta" }, tag((OUTCOME[c.outcome] || [c.outcome])[0], (OUTCOME[c.outcome] || [])[1] || ""), h("span", {}, c.source), c.ticker ? h("b", {}, c.ticker) : null, h("span", { class: "muted" }, "read " + fmtT(c.read_at))),
      h("h3", {}, ext(c.url, c.headline)), c.why.length ? h("p", { class: "muted" }, c.why.join(" · ")) : null,
      c.trade_id ? nav("/trades/" + c.trade_id, "Open the trade →") : null))) : card(null, h("p", { class: "empty" }, d.cards.length ? "Nothing in this group." : "No stories read yet.")));
}

async function viewTrades() {
  const d = await api("/api/trades"), q = (new URLSearchParams(location.search).get("q") || "").toLowerCase();
  const rows = d.trades.filter(t => !q || t.ticker.toLowerCase().includes(q) || t.id.toLowerCase().includes(q) || (t.news_headline || "").toLowerCase().includes(q));
  const rt = d.round_trips;
  const col = [
    { t: "Trade", f: t => nav("/trades/" + t.id, h("strong", {}, t.ticker), h("div", { class: "mono muted" }, t.id.slice(0, 12))) },
    { t: "News", f: t => t.news_headline || "—" }, { t: "Status", f: t => stateTag(t.state) },
    { t: "Bought", f: t => t.entry_avg_price ? `${t.entry_qty} @ ${money(t.entry_avg_price)}` : "—" }, { t: "Sold", f: t => t.exit_avg_price ? `${t.exit_qty} @ ${money(t.exit_avg_price)}` : "—" },
    { t: "Result", num: 1, f: t => t.return_pct != null ? h("span", { class: tone(t.return_pct) }, pct(t.return_pct)) : "open" }, { t: "Rules", num: 1, f: t => "v" + t.policy_version },
  ];
  return h("div", { class: "stack" }, pageHead("Trades", "Every position the system has taken, with the news it was based on and the reason written before buying.",
    [h("span", {}, "Completed ", h("b", {}, `${rt.completed} of ${rt.target}`), ` (wins ${rt.wins}, losses ${rt.losses})`), h("span", {}, rt.note)]),
    q ? note(`Showing trades matching “${q}”. `) : null, card(null, table(col, rows, q ? "No trade matches that." : "No trades yet. The system only trades on specific public news that passes every check, and never forces a trade.", true)));
}

async function viewTrade(route) {
  let t;
  try { t = await api("/api/trades/" + encodeURIComponent(route.id)); } catch (e) { if (e.status === 404) return h("div", { class: "stack" }, pageHead("Trade not found", "No trade has that ID."), nav("/trades", "← All trades")); throw e; }
  const rd = t.entry_rationale_detail || {}, n = t.news, o = t.opportunity, sz = rd.sizing || {};
  const resultTone = tone(t.return_pct);
  const bar = h("div", { class: "tradebar" },
    tile("Result", t.return_pct != null ? pct(t.return_pct) : "Open", t.net_pnl != null ? money(t.net_pnl) : "not sold yet", resultTone),
    tile("Bought", t.entry_avg_price ? money(t.entry_avg_price) : "—", t.entry_avg_price ? `${t.entry_qty} shares, ${fmtT(t.entry_at)}` : "no fill yet"),
    tile("Sold", t.exit_avg_price ? money(t.exit_avg_price) : "—", t.exit_avg_price ? `${t.exit_qty} shares, ${fmtT(t.exit_at)}` : `must be sold by the close of ${t.exit_deadline_session}`),
    tile("Entry session", t.entry_session || "—", "day 1 of the hold"), tile("Planned size", sz.pct_of_equity != null ? sz.pct_of_equity + "%" : "—", "of the whole portfolio"));
  const news = card("1. The news", n ? [ext(n.url, n.headline), kv([["Source", n.source], ["Kind", n.kind], ["Published", fmtT(n.published_at)], ["Read by the system", fmtT(n.read_at)],
    rd.link_note ? ["Link", tag("could not be machine-checked", "warn")] : ["Link", tag("checked before buying", "good")]]),
    rd.link_note ? note(rd.link_note[0].toUpperCase() + rd.link_note.slice(1) + ".") : null,
    n.saved_text ? h("div", {}, h("p", { class: "muted" }, "Text saved at the time"), h("div", { class: "quote" }, n.saved_text.slice(0, 1800)), rd.news_text_sha256 ? hashCheck(n.saved_text, rd.news_text_sha256) : h("p", { class: "muted" }, "No fingerprint was stored for this older item.")) : null] : h("p", { class: "empty" }, "No news record is linked to this trade."));
  const reason = card("2. The reason, written before buying", h("p", {}, t.entry_rationale ? (rd.reason_for_entry || t.entry_rationale) : "No written reason recorded."),
    rd.evidence_excerpt ? h("div", { class: "quote" }, rd.evidence_excerpt) : null,
    kv([rd.what_is_new ? ["What is new", rd.what_is_new] : null, rd.expected_catalyst ? ["Expected catalyst", rd.expected_catalyst] : null, rd.expected_direction ? ["Expected direction", rd.expected_direction] : null,
      rd.priced_in_assessment ? ["Already priced in?", rd.priced_in_assessment] : null, rd.confidence != null ? ["Conviction", Math.round(rd.confidence * 100) + "%"] : null,
      rd.source_reliability_multiplier ? ["Trust in this source then", rd.source_reliability_multiplier] : null,
      rd.exit_conditions ? ["Sell for a gain at", "+" + rd.exit_conditions.take_profit_pct + "%"] : null, rd.exit_conditions ? ["Sell to stop a loss at", "−" + rd.exit_conditions.stop_loss_pct + "%"] : null,
      rd.ways_trade_could_fail && rd.ways_trade_could_fail.length ? ["What would prove it wrong", rd.ways_trade_could_fail.join(" ")] : null]));
  const comps = o && o.components ? Object.entries(o.components).map(([k, v]) => [k.replace(/_/g, " "), typeof v === "number" ? v.toFixed(3) : String(v)]) : [];
  const measured = card("3. What the system measured", h("p", { class: "lead" }, "Code, not the AI, makes the final decision. These are the numbers it used for this trade, from rules version " + t.policy_version + "."),
    kv([o ? ["Score (must reach the minimum)", o.score] : null, o ? ["Decision", o.decision] : null, ...comps, sz.pct_of_equity != null ? ["Size, share of portfolio", sz.pct_of_equity + "%"] : null,
      sz.qty != null ? ["Shares planned", String(sz.qty)] : null, ["Rules version used", h("a", { class: "link", href: "/rules", "data-go": "" }, "version " + t.policy_version)]]));
  const gate = card("The twelve rule checks, as stored when the trade was planned", rd.gate_checks ? checksTable(rd.gate_checks) : h("p", { class: "empty" }, "This trade was planned before rule checks were stored in this form."));
  const orders = card("4. Orders and fills (compare with Alpaca)", table([{ t: "Side", f: x => x.side }, { t: "Qty", num: 1, f: x => x.qty }, { t: "Limit", num: 1, f: x => x.limit_price ? money(x.limit_price) : "market" }, { t: "Status", f: x => stateTag(x.status) },
    { t: "Filled", num: 1, f: x => `${x.filled_qty} @ ${x.avg_fill_price ? money(x.avg_fill_price) : "—"}` }, { t: "Client order ID", f: x => h("span", { class: "mono" }, x.client_order_id) }, { t: "Alpaca order ID", f: x => h("span", { class: "mono" }, x.broker_order_id || "not yet assigned") }], t.orders, "No order was placed."));
  const exit = t.exit_rationale ? card("5. Why it was sold", h("p", {}, t.exit_rationale), kv([["Exit reason", t.exit_reason || "—"]])) : null;
  return h("div", { class: "stack" }, pageHead(`${t.ticker}: ${n ? n.headline : "trade"}`, null,
    [h("span", {}, "Trade ", h("b", { class: "mono" }, t.id)), h("span", {}, "State ", h("b", {}, t.state)), h("span", {}, "Rules ", h("b", {}, "version " + t.policy_version))]),
    h("div", { class: "tags" }, stateTag(t.state), t.exit_reason ? tag("Sold: " + t.exit_reason.replace(/_/g, " ")) : null, t.quarantined ? tag("Quarantined: not counted", "bad") : null), bar, h("div", { class: "cols" }, news, reason), measured, gate, orders, exit);
}

async function viewIdeas() {
  const d = await api("/api/decisions");
  const dc = (x) => tag(x, x === "BUY" ? "good" : "warn");
  return h("div", { class: "stack" }, pageHead("Ideas skipped", "Stories the system looked at and did not trade, with the reason. Skipping is a normal, correct outcome: the system never forces a trade."),
    card("Scored ideas", table([{ t: "When", f: x => short(x.at) }, { t: "Ticker", f: x => h("strong", {}, x.ticker) }, { t: "News", f: x => x.source_url ? ext(x.source_url, x.headline || x.source_url) : (x.headline || "—") }, { t: "Decision", f: x => dc(x.decision) },
      { t: "Score", num: 1, f: x => x.score }, { t: "Why", f: x => (x.reasons || []).join("; ") }], d.decisions, "Nothing has been scored yet.")),
    card("Why other stories never reached scoring", h("p", { class: "lead" }, "Counts of stories rejected by the deterministic checks before any trade decision."),
      table([{ t: "Reason", f: x => x.reason }, { t: "Stories", num: 1, f: x => x.count }], d.rejected_news, "No stories rejected yet.")));
}

async function viewRules() {
  const d = await api("/api/rules");
  return h("div", { class: "stack" }, pageHead("Rules", "The limits the system works within. Code enforces them; the AI can only propose.", [h("span", {}, "In force: ", h("b", {}, d.version ? "version " + d.version : "none yet"))]),
    h("div", { class: "cols" }, card("Current rules", d.current.length ? kv(d.current.map(r => [r.label, h("span", {}, typeof r.value === "boolean" ? (r.value ? "Yes" : "No") : String(r.value), r.unit ? h("span", { class: "muted" }, " " + r.unit) : null)])) : h("p", { class: "empty" }, "No rules version stored yet.")),
      card("Fixed limits", h("p", { class: "lead" }, "These cannot be changed by email or by anyone through the dashboard."), h("ul", { class: "steps" }, (d.hard_limits || []).map(x => h("li", {}, x))))),
    card("Rule changes", h("p", { class: "lead" }, "A change only counts when it arrives by authenticated email from the control address, and it applies to later trades only."),
      table([{ t: "Version", num: 1, f: r => r.version }, { t: "Source", f: r => r.source }, { t: "From", f: r => short(r.effective_at) }, { t: "What changed", f: r => Object.entries(r.diff || {}).map(([k, v]) => `${k}: ${v.old} → ${v.new}`).join(", ") || "starting rules" }], d.history, "No versions yet.")));
}

async function viewInbox() {
  const d = await api("/api/inbox");
  return h("div", { class: "stack" }, pageHead("Inbox", "Reports the system sent, and what happened to rule-change emails. Only authenticated mail from the control address can change anything; every other email is ignored.", null),
    card(null, table([{ t: "When", f: m => short(m.at) }, { t: "", f: m => tag(m.direction, m.direction === "sent" ? "violet" : "") }, { t: "Subject", f: m => m.subject }, { t: "Result", f: m => h("span", {}, tag(m.status, m.status === "applied" || m.status === "accepted" ? "good" : "warn"), m.note ? h("div", { class: "muted" }, m.note) : null) }], d.messages, "No messages yet.")),
    h("p", { class: "muted" }, "“Accepted” means the mail provider took the message; inbox delivery is not confirmed. Message bodies and unknown senders are never shown here."));
}

async function viewSources() {
  const d = await api("/api/sources");
  return h("div", { class: "stack" }, pageHead("Sources", "Where the news comes from, and how much each source is trusted. Trust is learned from completed trades and stays neutral until a source has at least 3 observations."),
    card(null, table([{ t: "Source", f: r => r.name }, { t: "Status", f: r => tag(r.status, r.status === "ok" ? "good" : r.status === "unknown" ? "" : "bad") }, { t: "Last success", f: r => r.last_success_at ? short(r.last_success_at) : "never" },
      { t: "Prior", num: 1, f: r => Number(r.prior_reliability).toFixed(2) }, { t: "Learned ×", num: 1, f: r => r.learned ? Number(r.learned.multiplier).toFixed(2) : "1.00" }, { t: "Obs", num: 1, f: r => r.learned ? Number(r.learned.observations).toFixed(1) : "0" },
      { t: "W/L/flat", f: r => r.learned ? `${r.learned.wins}/${r.learned.losses}/${r.learned.inconclusive}` : "—" }, { t: "Last error", f: r => r.last_error || "—" }], d.sources)),
    card("Trust changes", table([{ t: "When", f: r => short(r.at) }, { t: "Source", f: r => r.source }, { t: "Why", f: r => r.reason }], d.history, "No completed trade has taught the system anything yet.")));
}

async function viewStatus() {
  const d = await api("/api/status"), c = d.control;
  return h("div", { class: "stack" }, pageHead("Status", "Whether the machinery is running: jobs, news sources and anything waiting on the broker.", [h("span", {}, "Checked ", h("b", {}, fmtT(d.now)))]),
    card(null, c.close_all ? tag("Paused and closing: all positions are being sold, no new entries", "bad") : c.paused ? tag("Paused: no new entries (exits still run)", "warn") : tag("Running normally", "good"),
      c.since ? h("p", { class: "muted" }, `Last control command: ${c.command || "?"}, ${short(c.since)}. Only an authenticated email from the control address can change this.`) : null,
      h("p", { class: "muted" }, "Account data age: ", d.account_data_age_seconds == null ? "no reading yet (taken while the market is open)" : Math.round(d.account_data_age_seconds / 60) + " min")),
    d.open_incidents.length ? note(d.open_incidents.length + " open incident(s): " + d.open_incidents.map(i => i.kind).join(", "), true) : null,
    d.orders_not_confirmed_by_broker.length ? note(d.orders_not_confirmed_by_broker.length + " order(s) not confirmed by the broker for over 10 minutes: " + d.orders_not_confirmed_by_broker.map(o => o.ticker + " " + o.side).join(", "), true) : null,
    card("Scheduled jobs", table([{ t: "Job", f: r => r.name }, { t: "Last run (UTC)", f: r => r.last_run ? short(r.last_run) : "never" }, { t: "Result", f: r => r.last_status ? tag(r.last_status, r.last_status === "done" ? "good" : "bad") : "—" },
      { t: "Next due (UTC)", f: r => r.next_due ? short(r.next_due) : "none queued" }, { t: "Failures", num: 1, f: r => r.failed_total }, { t: "Last error", f: r => r.last_error || "—" }], d.jobs, "No jobs yet.")),
    card("News sources", table([{ t: "Source", f: r => r.name }, { t: "Status", f: r => tag(r.status, r.status === "ok" ? "good" : r.status === "unknown" ? "" : "bad") }, { t: "Last success", f: r => r.last_success_at ? short(r.last_success_at) : "never" }, { t: "Last error", f: r => r.last_error || "—" }], d.sources)));
}

async function viewVerify() {
  const d = await api("/api/verify");
  return h("div", { class: "stack" }, pageHead("How to verify", "Check this site against the Alpaca paper account yourself. Nothing here has to be taken on trust.", [h("span", {}, "Running version ", h("b", { class: "mono" }, d.running_commit))]),
    card("Steps", h("ol", { class: "steps" }, d.steps.map(x => h("li", {}, x))), h("p", { class: "muted" }, "Each trade's page lists its client order ID and Alpaca order ID, so you can find the exact order in the Alpaca dashboard.")),
    card("Recent orders (newest first)", table([{ t: "Ticker", f: r => h("strong", {}, r.ticker) }, { t: "Side", f: r => r.side }, { t: "Qty", num: 1, f: r => r.qty }, { t: "Filled", num: 1, f: r => r.filled_qty }, { t: "Avg fill", num: 1, f: r => r.avg_fill_price ? money(r.avg_fill_price) : "—" },
      { t: "Status", f: r => stateTag(r.status) }, { t: "Submitted", f: r => r.submitted_at ? short(r.submitted_at) : "—" }, { t: "Alpaca order ID", f: r => h("span", { class: "mono" }, r.broker_order_id || "not yet assigned") }, { t: "Client order ID", f: r => h("span", { class: "mono" }, r.client_order_id) }], d.orders, "No orders placed yet.")));
}

async function viewKarthik() {
  const [o, c, r, gl] = await Promise.all([api("/api/overview"), api("/api/costs"), api("/api/rules"), api("/api/gate-checks").catch(() => ({ checks: [] }))]), p = o.portfolio, rt = o.round_trips;
  return h("div", { class: "stack" }, pageHead("Karthik: full evidence", "Account, rules, open problems and daily running costs in one place.", [h("span", {}, o.pilot.now)]),
    o.simulated ? note("SIMULATED DATA: figures come from a test fixture, not the Alpaca paper account.", true) : null,
    h("div", { class: "tiles" }, tile("Account value", p.available ? money(p.equity) : "—", p.available ? `${pct(p.pnl_pct)} since the start` : p.reason, tone(p.pnl)), tile("Today", p.available ? money(p.day_pnl) : "—", null, tone(p.day_pnl)), tile("Cash", p.available ? money(p.cash) : "—", p.available ? `${p.exposure_pct}% invested` : null),
      tile("Completed trades", `${rt.completed} / ${rt.target}`, `wins ${rt.wins}, losses ${rt.losses}`), tile("Open incidents", o.health.open_incidents.length, o.health.open_incidents.map(i => i.kind).join(", ") || "none")),
    h("div", { class: "cols" }, card("Rules in force" + (r.version ? ` (version ${r.version})` : ""), r.current.length ? kv(r.current.slice(0, 10).map(x => [x.label, h("span", {}, typeof x.value === "boolean" ? (x.value ? "Yes" : "No") : String(x.value), x.unit ? h("span", { class: "muted" }, " " + x.unit) : null)])) : h("p", { class: "empty" }, "None yet."), nav("/rules", "All rules →")),
      card("Daily costs", h("p", { class: "lead" }, "Known or estimated total ", h("strong", {}, money(c.known_total_usd)), c.unknown_items ? ` · ${c.unknown_items} item(s) with unknown cost` : ""), h("p", { class: "muted" }, c.note),
        table([{ t: "Day", f: x => x.day }, { t: "Provider", f: x => x.provider }, { t: "USD", num: 1, f: x => money(x.known_usd, 4) }, { t: "Units", num: 1, f: x => x.units }], c.lines.slice(0, 8), "No costs recorded yet."))),
    card("Recent rule checks", h("p", { class: "lead" }, "Every time a story reached the twelve checks, the result is stored with what was found and what was needed. A dash means an earlier check had already stopped it."),
      gl.checks.length ? h("div", { class: "gatelog" }, gl.checks.map(g => h("details", {}, h("summary", {}, tag(g.passed ? "passed" : "blocked", g.passed ? "good" : "warn"), " ", h("strong", {}, g.ticker || "?"), h("span", { class: "muted" }, " · " + fmtT(g.at) + " · rules v" + g.policy_version + (g.passed ? "" : " · " + (g.reasons || []).join("; ")))), checksTable(g.checks)))) : h("p", { class: "empty" }, "No story has reached the rule checks yet.")),
    card("Plain summary", ...o.summary.sentences.map(x => h("p", {}, x))));
}

async function viewCosts() {
  const d = await api("/api/costs");
  return h("div", { class: "stack" }, pageHead("Daily costs", d.note), h("div", { class: "tiles" }, tile("Known or estimated total", money(d.known_total_usd), null), tile("Items with unknown cost", d.unknown_items, "unknown is never counted as zero")),
    card(null, table([{ t: "Day", f: r => r.day }, { t: "Provider", f: r => r.provider }, { t: "Known USD", num: 1, f: r => money(r.known_usd, 4) }, { t: "Unknown items", num: 1, f: r => r.unknown_items }, { t: "Units", num: 1, f: r => r.units }, { t: "Basis", f: r => r.basis.join(", ") }], d.lines, "No costs recorded yet.")));
}

async function viewSystem() {
  const d = await api("/api/system");
  return h("div", { class: "stack" }, pageHead("System", `Mode ${d.config.trading_mode} · broker ${d.config.broker_host} · data feed ${d.config.market_data_feed} · model ${d.config.llm_model}`),
    card("Open incidents", table([{ t: "Kind", f: r => r.kind }, { t: "Severity", f: r => r.severity }, { t: "Since", f: r => short(r.since) }, { t: "Detail", f: r => JSON.stringify(r.detail) }], d.health.open_incidents, "None.")),
    card("Heartbeats", table([{ t: "Component", f: r => r[0] }, { t: "Age (s)", num: 1, f: r => r[1].age_seconds }, { t: "Detail", f: r => JSON.stringify(r[1].detail) }], Object.entries(d.health.heartbeats), "No heartbeat yet.")),
    card("Scheduled jobs", table([{ t: "Job", f: r => r.name }, { t: "Key", f: r => r.key }, { t: "Status", f: r => r.status }, { t: "Due (UTC)", f: r => short(r.due) }, { t: "Attempts", num: 1, f: r => r.attempts }, { t: "Error", f: r => r.error || "" }], d.jobs)),
    card("Email log", h("p", { class: "lead" }, "“Accepted” means the mail provider took the message; inbox delivery is not confirmed."), table([{ t: "When", f: r => short(r.at) }, { t: "Dir", f: r => r.direction }, { t: "Kind", f: r => r.kind }, { t: "Subject", f: r => r.subject },
      { t: "Status", f: r => r.status }, { t: "Auth", f: r => r.auth || "—" }, { t: "Receipt", f: r => r.provider_receipt || "—" }, { t: "Outcome", f: r => r.outcome && r.outcome.reason ? r.outcome.reason : "" }], d.emails, "No email activity yet (hidden in open-access mode).")));
}

async function viewFamily(route) {
  const d = await api("/api/family");
  if (!state.families && OPEN()) state.families = (await api("/api/families").catch(() => ({ families: [] }))).families;
  const picker = OPEN() && state.families && state.families.length ? h("nav", { class: "sub", "aria-label": "Families" }, state.families.map(f => h("a", { href: "/family/" + f.slug, "data-go": "", "aria-current": ("fam" + (route.n || "01")) === f.id ? "page" : null }, f.name.replace("Family ", "")))) : null;
  const root = h("div", { class: "stack" }, pageHead(d.family ? `${d.family}: your share` : "Your share", "Your proportional share of one pooled paper portfolio. Nobody's real money is invested."), picker);
  if (!d.available) return (root.append(card(null, h("p", { class: "empty" }, d.reason || "Not available yet."))), root);
  if (d.allocation_is_illustrative) root.append(note(d.allocation_note));
  root.append(h("div", { class: "tiles" }, tile("Your share", d.share_pct + "%", "of the portfolio"), tile("Starting amount (pretend)", money(d.initial_capital)), tile("Current value", money(d.equity), "as of " + short(d.as_of)),
    tile("Profit or loss", money(d.pnl), pct(d.pnl_pct), tone(d.pnl)), tile("Today", money(d.day_pnl), null, tone(d.day_pnl))));
  root.append(card("What the system did, and why", d.trades.length ? h("div", { class: "stack" }, d.trades.map(t => h("div", {}, h("p", {}, h("strong", {}, t.ticker), " ", stateTag(t.state), " ", h("span", { class: tone(t.return_pct) }, t.return_pct != null ? pct(t.return_pct) : "open")),
    h("p", { class: "muted" }, t.news_headline || "", " ", t.source_url ? ext(t.source_url, "source") : null), h("p", {}, t.entry_rationale || ""), t.net_pnl_share != null ? h("p", { class: "muted" }, "Your share of the result: ", money(t.net_pnl_share)) : null))) :
    h("p", { class: "empty" }, "No trades yet. The system only trades on specific public news and never forces a trade.")));
  return root;
}

async function viewOwner() {
  const d = await api("/api/owner");
  return h("div", { class: "stack" }, pageHead("How is the pilot going?", "A plain-language summary. No real money is involved."), d.simulated ? note("SIMULATED DATA: this is a test fixture, not the paper account.", true) : null,
    d.summary.stale ? note("The latest account reading is old or missing, so the numbers below may be out of date.") : null, card(null, ...d.summary.sentences.map(x => h("p", { class: "lead" }, x))),
    h("div", { class: "tiles" }, tile("Account value", d.equity ? money(d.equity) : "—", d.pnl_pct != null ? pct(d.pnl_pct) + " since the start" : null, tone(d.pnl)), tile("Completed trades", `${d.round_trips.completed} / ${d.round_trips.target}`, `wins ${d.round_trips.wins}, losses ${d.round_trips.losses}`), tile("Open problems", d.open_incidents, d.open_incidents ? "see Status" : "none")));
}

const VIEWS = { overview: viewOverview, news: viewNews, trades: viewTrades, trade: viewTrade, ideas: viewIdeas, rules: viewRules, inbox: viewInbox, sources: viewSources, status: viewStatus, verify: viewVerify, karthik: viewKarthik, costs: viewCosts, system: viewSystem, family: viewFamily, owner: viewOwner,
  notfound: async () => h("div", { class: "stack" }, pageHead("Page not found", "There is nothing at this address. These pages exist:"), card(null, h("div", { class: "tags" }, [["/", "Overview"], ["/trades", "Trades"], ["/news", "News"], ["/ideas", "Ideas skipped"], ["/rules", "Rules"], ["/inbox", "Inbox"], ["/sources", "Sources"], ["/status", "Status"], ["/verify", "Verify"]].map(([h2, l]) => h("a", { class: "pill", href: h2, "data-go": "" }, l))))) };

function loginForm() {
  const err = h("p", { class: "down", role: "alert" });
  return h("form", { class: "card", style: "max-width:420px;margin:60px auto;display:grid;gap:12px", onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    try { state.user = await api("/api/login", { method: "POST", body: JSON.stringify({ username: $("#u").value, password: $("#p").value }) }); render(); } catch (ex) { err.textContent = ex.message; }
  } }, h("h1", {}, "Sign in"), h("label", { for: "u" }, "Username"), h("input", { id: "u", autocomplete: "username", required: true, class: "viewbar" }),
    h("label", { for: "p" }, "Password"), h("input", { id: "p", type: "password", autocomplete: "current-password", required: true, class: "viewbar" }), err, h("button", { class: "btn primary", type: "submit" }, "Sign in"));
}

/* ---------------------------------------------------------------- render */
let renderToken = 0;
async function render(soft) {
  const token = ++renderToken, root = $("#app");
  const route = matchRoute(location.pathname); state.route = route;
  setPersona(location.pathname);
  if (!state.user) { try { state.user = await api("/api/me"); } catch (e) { state.user = null; } }
  if (token !== renderToken) return;
  if (!state.user) { root.replaceChildren(h("div", { class: "page" }, loginForm())); return; }
  let main = soft ? $("#main") : null;                                  // quiet refresh: keep the page and swap only the content
  if (!main) {
    const page = h("div", { class: "page" }, h("div", { class: "glow" }), header(route), route.view === "overview" ? null : subPills(route), await viewBar(), h("main", { id: "main", tabindex: "-1" }, h("p", { class: "muted", style: "margin-top:26px" }, "Loading…")));
    if (token !== renderToken) return;
    root.replaceChildren(page);
    main = $("#main", page);
  }
  try {
    const body = await VIEWS[route.view](route);
    if (token !== renderToken) return;
    main.replaceChildren(body);
  } catch (e) {
    if (token !== renderToken) return;
    if (soft) return;                                                    // a failed quiet refresh leaves the last good page in place
    if (e.status === 401) { render(); return; }
    main.replaceChildren(h("div", { class: "stack", style: "margin-top:26px" }, card(null, h("p", {}, h("strong", { class: "down" }, e.status === 403 ? "This page is not part of the current view. " : "Could not load this page: "), e.status === 403 ? "Choose another view above, or go back to the overview." : e.message), nav("/", "← Overview"))));
  }
  document.title = ({ overview: "Anchorline Capital — paper-trading pilot", trade: "Trade", family: "Family", notfound: "Page not found" }[route.view] || route.view[0].toUpperCase() + route.view.slice(1)) + (route.view === "overview" ? "" : " · Anchorline Capital");
}
render();
/* Asks for fresh figures once a minute while the tab is visible, and at once when the visitor comes back to it. Never flashes "Loading". */
(function liveRefresh() {
  const LIVE = new Set(["overview", "trades", "news", "karthik", "status", "ideas", "sources", "inbox", "owner", "family"]);
  const go = () => { if (document.visibilityState === "visible" && navigator.onLine && !state.menuOpen && state.route && LIVE.has(state.route.view)) render(true); };
  setInterval(go, 60000);
  document.addEventListener("visibilitychange", go);
})();
