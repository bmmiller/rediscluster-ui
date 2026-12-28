/* Redis Cluster Manager — single-page UI (no framework, no external assets). */
"use strict";

const S = {
  me: null, clusters: [], es: null, charts: [], view: null,
  cluster: null, hist: null, nodeHist: {}, lastUpdate: 0,
};
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const ROLE_RANK = { viewer: 0, operator: 1, admin: 2 };
const can = (role) => S.me && ROLE_RANK[S.me.role] >= ROLE_RANK[role];
const HIST_FIELDS = ["ts", "ops", "used_memory", "clients", "in_kbps", "out_kbps", "cpu_pct", "hit_rate", "keys"];
const PALETTE = ["--c1", "--c2", "--c3", "--c4", "--c5", "#14b8a6", "#e879f9", "#a3a3a3", "#f97316", "#84cc16"];

// ---------------------------------------------------------------- utils
function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const fmt = {
  num(n) { return n == null ? "–" : Number(n).toLocaleString(); },
  short(n) {
    if (n == null) return "–";
    const a = Math.abs(n);
    if (a >= 1e9) return (n / 1e9).toFixed(1) + "B";
    if (a >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (a >= 1e4) return (n / 1e3).toFixed(1) + "k";
    return Number.isInteger(n) ? String(n) : n.toFixed(1);
  },
  bytes(b) {
    if (b == null) return "–";
    const u = ["B", "KiB", "MiB", "GiB", "TiB"]; let i = 0; let v = Number(b);
    while (Math.abs(v) >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return (i ? v.toFixed(v < 10 ? 2 : 1) : v.toFixed(0)) + " " + u[i];
  },
  kbps(k) { return k == null ? "–" : k >= 1024 ? (k / 1024).toFixed(2) + " MB/s" : k.toFixed(1) + " KB/s"; },
  pct(p) { return p == null ? "–" : p.toFixed(p < 10 ? 2 : 1) + "%"; },
  dur(s) {
    if (s == null) return "–";
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m ${Math.floor(s % 60)}s`;
  },
  ago(ts) {
    if (!ts) return "never";
    const s = Math.max(0, Date.now() / 1000 - ts);
    return s < 5 ? "just now" : s < 60 ? `${Math.floor(s)}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : new Date(ts * 1000).toLocaleString();
  },
  date(iso) { return iso ? new Date(iso).toLocaleString() : "–"; },
  // Date only, with the full time on hover: for narrow table columns.
  day(iso) { return iso ? `<span title="${esc(new Date(iso).toLocaleString())}">${esc(new Date(iso).toLocaleDateString())}</span>` : "–"; },
};
const healthBadge = (h) => {
  const label = { ok: "Healthy", warn: "Degraded", error: "Unhealthy", pending: "Connecting" }[h] || h;
  return `<span class="badge ${esc(h || "pending")}"><span class="dot ${esc(h)}"></span>${esc(label)}</span>`;
};

async function api(method, path, body) {
  const opts = { method, headers: { "X-Requested-With": "rcm" }, credentials: "same-origin" };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const r = await fetch(path, opts);
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  if (r.status === 401 && !path.startsWith("/api/auth/")) { S.me = null; go("/login"); throw new Error("Session expired"); }
  if (!r.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map((d) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("\n");
    throw Object.assign(new Error(msg || r.statusText), { status: r.status });
  }
  return data;
}

function toast(msg, kind = "info", ms = 4500) {
  const t = document.createElement("div");
  t.className = `toast ${kind}`;
  t.textContent = msg;
  $("#toasts").append(t);
  setTimeout(() => t.remove(), ms);
}

// ---------------------------------------------------------------- theme
function effectiveTheme(pref) {
  return pref === "dark" || (pref === "system" && matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
}
function applyTheme(pref) {
  localStorage.setItem("rcm-theme", pref);
  document.documentElement.dataset.theme = effectiveTheme(pref);
  S.charts.forEach((c) => c.draw());
  $$(".seg[data-theme-seg] button").forEach((b) => b.classList.toggle("on", b.dataset.v === pref));
}
async function setTheme(pref) {
  applyTheme(pref);
  if (S.me) {
    S.me.theme = pref;
    try { await api("PATCH", "/api/me", { theme: pref }); } catch (e) { toast("Could not save theme: " + e.message, "error"); }
  }
}
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyTheme(localStorage.getItem("rcm-theme") || "system"));
const themeSeg = (pref) => `<div class="seg" data-theme-seg>
  ${["light", "dark", "system"].map((v) => `<button data-v="${v}" class="${pref === v ? "on" : ""}" title="${v} theme">${{ light: "☀ Light", dark: "☾ Dark", system: "◐ Auto" }[v]}</button>`).join("")}
</div>`;
document.addEventListener("click", (e) => {
  const b = e.target.closest(".seg[data-theme-seg] button");
  if (b) setTheme(b.dataset.v);
});

// ---------------------------------------------------------------- modal
function modal({ title, body, foot = "", wide = false, onClose }) {
  const root = $("#modal-root");
  const wrap = document.createElement("div");
  wrap.className = "modal-back";
  wrap.innerHTML = `<div class="modal ${wide ? "wide" : ""}" role="dialog" aria-modal="true">
    <div class="modal-head"><h2 class="grow">${title}</h2><button class="ghost" data-close aria-label="Close">✕</button></div>
    <div class="modal-body">${body}</div>${foot ? `<div class="modal-foot">${foot}</div>` : ""}</div>`;
  const close = () => { wrap.remove(); document.removeEventListener("keydown", onKey); onClose && onClose(); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) close(); });
  wrap.querySelector("[data-close]").onclick = close;
  document.addEventListener("keydown", onKey);
  root.append(wrap);
  const first = wrap.querySelector("input,select,textarea");
  if (first) first.focus();
  return { el: wrap, close };
}
function confirmBox(title, html, okLabel = "Confirm", danger = false) {
  return new Promise((resolve) => {
    let done = false;
    const m = modal({
      title: esc(title), body: `<div class="mt">${html}</div>`,
      foot: `<button data-no>Cancel</button><button class="${danger ? "danger" : "primary"}" data-yes>${esc(okLabel)}</button>`,
      onClose: () => { if (!done) resolve(false); },
    });
    m.el.querySelector("[data-no]").onclick = () => m.close();
    m.el.querySelector("[data-yes]").onclick = () => { done = true; m.close(); resolve(true); };
  });
}

// ---------------------------------------------------------------- routing
function go(path) { if (location.hash !== "#" + path) location.hash = path; else route(); }
window.addEventListener("hashchange", route);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { const s = $(".shell.nav-open"); if (s) s.classList.remove("nav-open"); }
});

// Tables with class "rtable" turn into one card per row on narrow screens; each cell
// shows its column name, taken from the table header.
function labelTables() {
  document.querySelectorAll("table.rtable").forEach((t) => {
    const heads = [...t.querySelectorAll("thead th")].map((th) => th.textContent.trim());
    t.querySelectorAll("tbody td:not([data-label])").forEach((td) => {
      td.dataset.label = td.colSpan > 1 ? "" : heads[td.cellIndex] || "";
    });
  });
}
new MutationObserver(labelTables).observe(document.getElementById("app"), { childList: true, subtree: true });

function cleanupView() {
  if (S.es) { S.es.close(); S.es = null; }
  S.charts.forEach((c) => c.destroy());
  S.charts = [];
  clearInterval(S.staleTimer);
  $("#modal-root").innerHTML = "";
}

async function route() {
  cleanupView();
  const path = location.hash.slice(1) || "/";
  const invite = path.match(/^\/invite\/([\w-]{20,128})$/);
  if (invite) return renderInvite(invite[1]);  // works signed in or out
  if (!S.me && path !== "/login") {
    try { S.me = await api("GET", "/api/me"); applyTheme(S.me.theme || "system"); }
    catch { return go("/login"); }
  }
  if (path === "/login") return renderLogin();
  if (S.me.must_change_password) return renderForcePassword();
  let m;
  if (path === "/") return renderDashboard();
  if ((m = path.match(/^\/cluster\/(\d+)$/))) return renderCluster(+m[1]);
  if (path === "/users" && can("admin")) return renderUsers();
  if (path === "/audit" && can("admin")) return renderAudit();
  if (path === "/certificates" && can("admin")) return renderCertificates();
  if (path === "/email" && can("admin")) return renderEmail();
  if (path === "/settings" && can("admin")) return renderSettings();
  if (path === "/account") return renderAccount();
  go("/");
}

// ---------------------------------------------------------------- shell
function shell(content, active) {
  const me = S.me;
  const cl = S.clusters.map((c) => {
    const h = c.summary ? c.summary.health : "pending";
    return `<a class="cl-link ${envClass(c)} ${active === "c" + c.id ? "active" : ""}" href="#/cluster/${c.id}" data-cl="${c.id}" title="${esc(ENVS[c.environment] || "")}"><span class="dot ${esc(h)}"></span>${esc(c.name)}</a>`;
  }).join("");
  // On a cluster's page, the page background takes the colour of its environment.
  const cur = active && active.startsWith("c") ? S.clusters.find((x) => "c" + x.id === active) : null;
  document.body.dataset.env = (cur && ENVS[cur.environment]) ? cur.environment : "";
  $("#app").innerHTML = `<div class="shell">
    <header class="topbar"><button class="ghost" id="navtoggle" aria-label="Menu" aria-expanded="false">
      <svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg></button>
      <img src="/static/favicon.svg" alt=""><b>Redis Cluster Manager</b></header>
    <div class="scrim" id="scrim"></div>
    <aside class="sidebar" id="sidebar">
      <div class="brand"><img src="/static/favicon.svg" alt="">Redis Cluster Manager</div>
      <div class="app-version" title="Redis Cluster Manager version">v${esc(me.version || "")}</div>
      <nav class="nav">
        <a href="#/" class="${active === "dash" ? "active" : ""}">▦ Overview</a>
        <div class="navsec">Clusters</div>
        <div id="nav-clusters">${cl || '<div class="muted small" style="padding:4px 10px">None yet</div>'}</div>
        ${can("admin") ? `<div class="navsec">Administration</div>
          <div class="navgroup">⚙️ Configuration</div>
          <a href="#/settings" class="sub ${active === "settings" ? "active" : ""}">🎛️ Settings</a>
          <a href="#/certificates" class="sub ${active === "certs" ? "active" : ""}">🔐 Certificates</a>
          <a href="#/email" class="sub ${active === "email" ? "active" : ""}">✉️ Email delivery</a>
          <a href="#/users" class="${active === "users" ? "active" : ""}">👥 Users</a>
          <a href="#/audit" class="${active === "audit" ? "active" : ""}">📜 Audit log</a>` : ""}
      </nav>
      <div class="footer">
        ${themeSeg(me.theme || "system")}
        <div class="userchip ${active === "account" ? "active" : ""}"><span class="avatar">${esc(me.username.slice(0, 2))}</span>
          <span class="grow"><b>${esc(me.username)}</b><br><span class="muted small">${esc(me.role)}</span></span>
          <a class="gear" href="#/account" title="My settings" aria-label="My settings"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M10.3 3.2h3.4l.5 2.4 1.7.9 2.3-.9 1.7 2.9-1.9 1.6v2l1.9 1.6-1.7 2.9-2.3-.9-1.7.9-.5 2.4h-3.4l-.5-2.4-1.7-.9-2.3.9-1.7-2.9 1.9-1.6v-2L4.1 8.5l1.7-2.9 2.3.9 1.7-.9z"/>
            <circle class="hole" cx="12" cy="12" r="2.8"/></svg></a></div>
        <button class="ghost sm signout" id="logout"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M14 3H6.5A1.5 1.5 0 0 0 5 4.5v15A1.5 1.5 0 0 0 6.5 21H14"/><path d="M14 3v18"/><circle cx="11" cy="12.5" r=".9"/>
          <path d="M17 12h5M19.5 9l3 3-3 3"/></svg>Sign out</button>
      </div>
    </aside>
    <main id="main">${content}</main></div>`;
  const shellEl = $(".shell"), setNav = (open) => {
    shellEl.classList.toggle("nav-open", open);
    $("#navtoggle").setAttribute("aria-expanded", String(open));
  };
  $("#navtoggle").onclick = () => setNav(!shellEl.classList.contains("nav-open"));
  $("#scrim").onclick = () => setNav(false);
  $("#sidebar").addEventListener("click", (e) => { if (e.target.closest("a[href^='#']")) setNav(false); });
  $("#logout").onclick = async () => {
    await api("POST", "/api/auth/logout").catch(() => {});
    S.me = null; go("/login");
  };
}
const ENVS = { production: "Production", test: "Test", development: "Development" };
const envClass = (c) => (ENVS[c.environment] ? `env-${c.environment}` : "");
const envBadge = (c) => (ENVS[c.environment] ? `<span class="badge env ${envClass(c)}">${ENVS[c.environment]}</span>` : "");

function updateNavDots() {
  S.clusters.forEach((c) => {
    const d = $(`#nav-clusters [data-cl="${c.id}"] .dot`);
    if (d && c.summary) d.className = `dot ${c.summary.health}`;
  });
}
async function loadClusters() { S.clusters = await api("GET", "/api/clusters"); }

// ---------------------------------------------------------------- login
function renderLogin() {
  $("#app").innerHTML = `<div class="login-wrap"><div class="card login">
    <div class="brand"><img src="/static/favicon.svg" alt="">Redis Cluster Manager</div>
    <p class="muted" style="text-align:center;margin-top:0">Sign in to continue</p>
    <form id="lf">
      <label for="u">Username</label><input id="u" type="text" autocomplete="username" required>
      <label for="p">Password</label><input id="p" type="password" autocomplete="current-password" required>
      <div id="lerr"></div>
      <button class="primary mt" style="width:100%;justify-content:center" type="submit">Sign in</button>
    </form>
    <div class="row mt" style="justify-content:center">${themeSeg(localStorage.getItem("rcm-theme") || "system")}</div>
  </div></div>`;
  $("#u").focus();
  $("#lf").onsubmit = async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button[type=submit]");
    btn.disabled = true;
    try {
      S.me = await api("POST", "/api/auth/login", { username: $("#u").value.trim(), password: $("#p").value });
      // The password was right; check the browser kept the session cookie.
      const check = await fetch("/api/me", { headers: { "X-Requested-With": "rcm" }, credentials: "same-origin" });
      if (check.ok) S.me = await check.json();  // the full profile, with the app version
      if (check.status === 401) {
        S.me = null;
        const http = location.protocol === "http:";
        throw new Error("The password is correct, but your browser didn't keep the sign-in cookie. " + (http
          ? "This page is open over plain http://, so if COOKIE_SECURE is true the browser drops the cookie: set " +
            "COOKIE_SECURE=false, or open the HTTPS address. "
          : "") + "A cookie from another app on this host with the same name can also block it: clear this " +
          "site's cookies and try again.");
      }
      // Server-side preference wins; it follows the user across browsers.
      applyTheme(S.me.theme || "system");
      go("/");
    } catch (err) {
      $("#lerr").innerHTML = `<div class="error-box">${esc(err.message)}</div>`;
      btn.disabled = false;
    }
  };
}

function passwordFields(prefix = "") {
  return `<label>New password</label><input type="password" id="${prefix}np" autocomplete="new-password" required>
    <div class="meter mt" style="margin-top:6px"><div id="${prefix}npm" style="width:0"></div></div>
    <div class="help" id="${prefix}nph">At least 12 characters and 3 of: lowercase, uppercase, digit, symbol.</div>
    <label>Confirm new password</label><input type="password" id="${prefix}np2" autocomplete="new-password" required>`;
}
function wireStrength(prefix = "") {
  const inp = $(`#${prefix}np`), bar = $(`#${prefix}npm`);
  inp.addEventListener("input", () => {
    const v = inp.value;
    const classes = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(v)).length;
    const score = Math.min(100, v.length * 4 + classes * 10);
    bar.style.width = score + "%";
    bar.parentElement.className = "meter " + (score < 60 ? "error" : score < 85 ? "warn" : "");
  });
}
function renderForcePassword() {
  $("#app").innerHTML = `<div class="login-wrap"><div class="card login">
    <h2>Choose a new password</h2>
    <p class="muted">Your password was set by an administrator. Please choose your own before continuing.</p>
    <form id="pf"><label>Current password</label><input type="password" id="cp" autocomplete="current-password" required>
    ${passwordFields()}<div id="perr"></div>
    <button class="primary mt" type="submit">Update password</button></form></div></div>`;
  wireStrength();
  $("#pf").onsubmit = async (e) => {
    e.preventDefault();
    if ($("#np").value !== $("#np2").value) { $("#perr").innerHTML = `<div class="error-box">Passwords do not match</div>`; return; }
    try {
      await api("POST", "/api/me/password", { current_password: $("#cp").value, new_password: $("#np").value });
      S.me.must_change_password = false; toast("Password updated", "ok"); go("/");
    } catch (err) { $("#perr").innerHTML = `<div class="error-box">${esc(err.message)}</div>`; }
  };
}

// ---------------------------------------------------------------- invitation (public)
async function renderInvite(token) {
  const page = (inner) => ($("#app").innerHTML = `<div class="login-wrap"><div class="card login">
    <div class="brand"><img src="/static/favicon.svg" alt="">Redis Cluster Manager</div>${inner}</div></div>`);
  page(`<div class="muted" style="text-align:center">Checking your invitation…</div>`);
  let inv;
  try { inv = await api("POST", "/api/invites/lookup", { token }); }
  catch (err) {
    page(`<div class="error-box">${esc(err.message)}</div><a class="btn mt" href="#/login">Go to sign in</a>`);
    return;
  }
  page(`<h2 style="text-align:center">${inv.reset ? "Choose a new password" : `Welcome, ${esc(inv.username)}`}</h2>
    <p class="muted" style="text-align:center;margin-top:0">${inv.reset ? "Your old password stops working once you set a new one." : `Choose a password to finish setting up your account (${esc(inv.role)}).`}</p>
    <form id="if"><label>Username</label><input type="text" value="${esc(inv.username)}" autocomplete="username" readonly>
      ${passwordFields("i")}<div id="ierr"></div>
      <button class="primary mt" style="width:100%;justify-content:center" type="submit">Set password and sign in</button></form>
    <p class="small muted" style="text-align:center">This link expires ${fmt.date(inv.expires)}.</p>`);
  wireStrength("i");
  $("#inp").focus();
  $("#if").onsubmit = async (e) => {
    e.preventDefault();
    if ($("#inp").value !== $("#inp2").value) { $("#ierr").innerHTML = `<div class="error-box">Passwords do not match</div>`; return; }
    try {
      S.me = await api("POST", "/api/invites/accept", { token, password: $("#inp").value });
      S.me = await api("GET", "/api/me");
      applyTheme(S.me.theme || "system");
      history.replaceState(null, "", location.pathname + "#/");  // drop the used token from the address bar
      toast("Welcome! Your password is set.", "ok");
      route();
    } catch (err) { $("#ierr").innerHTML = `<div class="error-box">${esc(err.message)}</div>`; }
  };
}

// ---------------------------------------------------------------- dashboard
// Charts comparing the clusters: [title, column in the history rows, value format]
const FLEET_CHARTS = [
  ["Ops / sec", 1, (v) => fmt.short(v)], ["Memory used", 2, (v) => fmt.bytes(v)], ["Connected clients", 3, (v) => fmt.short(v)],
  ["Network in", 4, (v) => fmt.kbps(v)], ["Network out", 5, (v) => fmt.kbps(v)], ["Keys", 8, (v) => fmt.short(v)],
];
const FLEET_COLORS = 8;  // --s1 to --s8

async function renderDashboard() {
  await loadClusters();
  const hist = S.clusters.length ? (await api("GET", "/api/history")).clusters : {};
  shell(`<div class="page-head"><div class="grow"><h1>Clusters</h1>
      <div class="sub">All monitored Redis Clusters, updated live.</div></div>
      <span class="live" id="live"><span class="dot"></span>live</span>
      ${can("operator") ? '<button class="primary" id="add">＋ Add cluster</button>' : ""}</div>
    <div id="totals"></div>
    <div class="cluster-cards mt" id="cards"></div>
    <div id="fleet"></div>`, "dash");
  if ($("#add")) $("#add").onclick = () => clusterForm();
  if (!S.clusters.length) {
    $("#cards").outerHTML = `<div class="card empty" id="cards"><h2>No clusters yet</h2>
      <p>Add a cluster by entering the address of any one of its nodes — the rest of the cluster is discovered automatically.</p>
      ${can("operator") ? '<button class="primary" id="add2">＋ Add your first cluster</button>' : "<p>Ask an operator or admin to add one.</p>"}</div>`;
    if ($("#add2")) $("#add2").onclick = () => clusterForm();
    return;
  }
  // The link covers the card and stays in place while the figures under it are redrawn,
  // so clicks and keyboard focus are never lost to a live update.
  $("#cards").innerHTML = S.clusters.map((c) => `<div class="card cluster-card ${envClass(c)}">
    <a class="cover" href="#/cluster/${c.id}" aria-label="Open ${esc(c.name)}"></a><div class="body" data-id="${c.id}"></div></div>`).join("");
  // A colour belongs to a cluster, in the order they were added. Past the last distinct
  // colour a line could not be told apart, so further clusters are on their cards only.
  const drawn = S.clusters.slice(0, FLEET_COLORS);
  const colors = Object.fromEntries(drawn.map((c) => c.id).sort((x, y) => x - y).map((id, i) => [id, `--s${i + 1}`]));
  $("#fleet").innerHTML = `<div class="fleet-head mt"><h2>Compared over the last few minutes</h2>
      <div class="legend">${drawn.map((c) => `<span><i style="background:var(${colors[c.id]})"></i>${esc(c.name)}</span>`).join("")}</div></div>
    <div class="grid g3">${FLEET_CHARTS.map(([title], i) => `<div class="card chart-card"><h3><span>${title}</span></h3><div class="chart" id="fc-${i}"></div></div>`).join("")}</div>`;
  S.charts = FLEET_CHARTS.map(([, , format], i) => new LineChart($(`#fc-${i}`), { format }));
  const drawCharts = () => FLEET_CHARTS.forEach(([, idx], i) => S.charts[i].setSeries(drawn.map((c) => (
    { label: esc(c.name), color: colors[c.id], data: (hist[c.id] || []).map((r) => [r[0], r[idx]]) }))));
  drawDashboard();
  drawCharts();
  S.es = openStream("/api/stream", (d) => {
    const by = Object.fromEntries(d.clusters.map((s) => [s.id, s]));
    S.clusters.forEach((c) => {
      const s = by[c.id];
      if (!s) return;
      c.summary = s;
      const h = (hist[c.id] ||= []), t = s.totals;
      if (s.status !== "ok" || (h.length && h[h.length - 1][0] >= s.updated - 0.1)) return;  // failed poll, or already there
      h.push([s.updated, t.ops, t.used_memory, t.clients, t.in_kbps, t.out_kbps, null, t.hit_rate, t.keys]);
      if (h.length > 600) h.shift();
    });
    drawDashboard(); drawCharts(); updateNavDots();
  });
}
function drawDashboard() {
  if (!$("#totals")) return;
  const sums = S.clusters.map((c) => c.summary).filter(Boolean);
  const sum = (k) => sums.reduce((a, s) => a + (s[k] || 0), 0);
  const tot = (k) => sums.reduce((a, s) => a + ((s.totals || {})[k] || 0), 0);
  const healthy = sums.filter((s) => s.health === "ok").length;
  const hits = tot("keyspace_hits"), lookups = hits + tot("keyspace_misses");
  $("#totals").innerHTML = `<div class="kpis fill">${[
    kpi("Clusters", `${healthy}/${S.clusters.length}`, "healthy"),
    kpi("Nodes", `${sum("reachable_count")}/${sum("node_count")}`, `${sum("master_count")} masters · ${sum("replica_count")} replicas`),
    kpi("Ops / sec", fmt.short(tot("ops"))),
    kpi("Memory", fmt.bytes(tot("used_memory"))),
    kpi("Keys", fmt.short(tot("keys")), `${fmt.short(tot("expires"))} with TTL`),
    kpi("Clients", fmt.num(tot("clients")), `${fmt.short(tot("rejected_connections"))} rejected`),
    kpi("Hit rate", fmt.pct(lookups ? (hits / lookups) * 100 : null)),
    kpi("Network in", fmt.kbps(tot("in_kbps"))),
    kpi("Network out", fmt.kbps(tot("out_kbps"))),
    kpi("Evicted", fmt.short(tot("evicted_keys")), `${fmt.short(tot("expired_keys"))} expired`),
    kpi("Errors", fmt.short(tot("errors_total")), "since start"),
  ].join("")}</div>`;
  $$("#cards .body").forEach((el) => {
    const c = S.clusters.find((x) => x.id === +el.dataset.id);
    if (c) el.innerHTML = clusterCardHtml(c);
  });
}
function clusterCardHtml(c) {
  const s = c.summary || { health: "pending" };
  const t = s.totals || {}, nodes = s.nodes || [];
  const known = (k) => nodes.map((n) => n[k]).filter((v) => v != null);
  const cpu = known("cpu_pct"), up = known("uptime");
  const issues = s.status === "error" ? [s.error] : s.issues || [];
  const slots = s.slots_covered != null && nodes.length ? (s.slots_covered / 16384) * 100 : null;
  const stat = (label, value, bad = false) => `<div><b${bad ? ' class="bad"' : ""}>${value}</b><span>${label}</span></div>`;
  return `<div class="top"><span class="name grow">${esc(c.name)}</span>${envBadge(c)}${c.tls_enabled ? '<span class="badge neutral">🔒 TLS</span>' : ""}${healthBadge(s.health)}</div>
    <div class="muted small mono">${esc(c.seed)} · ${esc((s.versions || []).join(", ") || "–")}</div>
    <div class="stats">
      ${stat("ops/sec", fmt.short(t.ops))}${stat("memory", fmt.bytes(t.used_memory))}${stat("keys", fmt.short(t.keys))}${stat("clients", fmt.num(t.clients))}
      ${stat("network in", fmt.kbps(t.in_kbps))}${stat("network out", fmt.kbps(t.out_kbps))}${stat("hit rate", fmt.pct(t.hit_rate))}${stat("busiest CPU", cpu.length ? fmt.pct(Math.max(...cpu)) : "–")}
      ${stat("with TTL", fmt.short(t.expires))}${stat("expired", fmt.short(t.expired_keys))}${stat("evicted", fmt.short(t.evicted_keys))}${stat("errors", fmt.short(t.errors_total))}
      ${stat("nodes up", `${s.reachable_count ?? "–"}/${s.node_count ?? "–"}`, s.reachable_count < s.node_count)}${stat("slots covered", slots == null ? "–" : `${slots === 100 ? 100 : (Math.floor(slots * 10) / 10).toFixed(1)}%`, slots != null && slots < 100)}${stat("rejected", fmt.short(t.rejected_connections))}${stat("since restart", up.length ? fmt.dur(Math.min(...up)) : "–")}
    </div>
    ${nodes.length ? `<table class="mini-nodes"><thead><tr><th>Node</th><th>Ops/s</th><th>Memory</th><th>Clients</th><th>CPU</th><th>Slots / lag</th></tr></thead><tbody>
      ${nodes.map((n) => `<tr class="${n.role === "replica" ? "rep" : ""}"><td><span class="dot ${esc(n.health)}"></span><span class="role">${{ master: "M", replica: "R" }[n.role] || "?"}</span><span class="mono">${esc(n.addr)}</span></td>
        ${n.reachable ? `<td>${fmt.short(n.ops)}</td><td>${fmt.bytes(n.used_memory)}</td><td>${fmt.num(n.clients)}</td><td>${fmt.pct(n.cpu_pct)}</td><td>${n.role === "replica" ? fmt.bytes(n.repl_lag_bytes) : fmt.num(n.slot_count)}</td>` : '<td colspan="5" class="bad">unreachable</td>'}</tr>`).join("")}
    </tbody></table>` : ""}
    <div class="issue">${issues.length ? issues.map((i) => `<div>⚠ ${esc(i)}</div>`).join("") : s.health === "ok" ? "✓ No issues" : "Waiting for the first poll…"}</div>`;
}
const kpi = (label, value, hint = "") => `<div class="kpi"><div class="label">${esc(label)}</div><div class="value">${value}</div>${hint ? `<div class="hint">${esc(hint)}</div>` : ""}</div>`;

function openStream(url, onData) {
  const es = new EventSource(url);
  S.lastUpdate = Date.now();
  es.onmessage = (e) => {
    S.lastUpdate = Date.now();
    const live = $("#live"); if (live) live.className = "live";
    onData(JSON.parse(e.data));
  };
  // Clusters may be polled only every few minutes: pings say the stream is still alive.
  es.addEventListener("ping", () => {
    S.lastUpdate = Date.now();
    const live = $("#live"); if (live) live.className = "live";
  });
  es.addEventListener("logout", () => { S.me = null; go("/login"); });
  es.addEventListener("gone", () => { toast("Cluster was removed"); go("/"); });
  es.onerror = () => { const live = $("#live"); if (live) live.className = "live stale"; };
  S.staleTimer = setInterval(() => {
    const live = $("#live");
    if (live && Date.now() - S.lastUpdate > 10000) { live.className = "live stale"; live.lastChild.textContent = "reconnecting…"; }
    else if (live) live.lastChild.textContent = "live";
  }, 2000);
  return es;
}

// ---------------------------------------------------------------- cluster form
function clusterForm(existing) {
  const e = existing || {};
  const m = modal({
    title: existing ? `Edit cluster — ${esc(e.name)}` : "Add Redis Cluster",
    body: `<form id="cf" autocomplete="off">
      <label>Display name</label><input type="text" name="name" required maxlength="128" value="${esc(e.name || "")}" placeholder="production-cache">
      <label>Environment</label>
      <div class="env-pick" role="radiogroup">
        ${[["production", "Production"], ["test", "Test"], ["development", "Development"], ["", "Not set"]].map(([v, l]) =>
          `<label class="envopt ${v ? "env-" + v : ""}"><input type="radio" name="environment" value="${v}" ${(e.environment || "") === v ? "checked" : ""}><span>${l}</span></label>`).join("")}
      </div>
      <label>Seed node (any one node)</label><input type="text" name="seed" required value="${esc(e.seed || "")}" placeholder="10.0.0.11:6379">
      <div class="help">Only one node is needed: all masters and replicas are discovered from <code>CLUSTER NODES</code>.</div>
      <div class="grid g2">
        <div><label>ACL username <span class="muted">(optional)</span></label><input type="text" name="username" value="${esc(e.username || "")}" placeholder="default"></div>
        <div><label>Password</label><input type="password" name="password" ${existing ? 'placeholder="(unchanged)"' : "required"} autocomplete="new-password"></div>
      </div>
      <label class="inline"><input type="checkbox" name="tls_enabled" ${e.tls_enabled ? "checked" : ""}> Use TLS encryption</label>
      <div id="tlsopts" class="${e.tls_enabled ? "" : "hidden"}">
        <label class="inline"><input type="checkbox" name="tls_verify" ${e.tls_verify !== false ? "checked" : ""}> Verify server certificate &amp; hostname</label>
        <label>CA certificate (PEM) <span class="muted">${e.has_ca_cert ? "— stored; paste to replace" : "(optional, uses system CAs if empty)"}</span></label>
        <textarea name="tls_ca_cert" placeholder="-----BEGIN CERTIFICATE-----"></textarea>
        <details class="mt"><summary class="small">Client certificate (mutual TLS)${e.has_client_cert ? " — stored" : ""}</summary>
          <label>Client certificate (PEM)</label><textarea name="tls_client_cert"></textarea>
          <label>Client private key (PEM)</label><textarea name="tls_client_key"></textarea>
          <div class="help">The private key is stored encrypted.</div>
        </details>
      </div>
      <details class="mt" ${e.address_map ? "open" : ""}><summary class="small">Advanced: address mapping (NAT / Docker)</summary>
        <div class="help">If nodes announce addresses this server cannot reach, map them, one per line: <code>announced:port = reachable:port</code></div>
        <textarea name="address_map" placeholder="172.20.0.11:6379 = redis.example.com:7001">${esc(e.address_map || "")}</textarea>
      </details>
      <div id="cres"></div>
    </form>`,
    foot: `<button data-test type="button">Test connection</button><button class="primary" data-save type="button">${existing ? "Save" : "Discover & add"}</button>`,
  });
  const f = $("#cf", m.el);
  f.tls_enabled.onchange = () => $("#tlsopts", m.el).classList.toggle("hidden", !f.tls_enabled.checked);
  const payload = () => ({
    name: f.name.value.trim(), seed: f.seed.value.trim(), username: f.username.value.trim() || null,
    password: f.password.value || null, tls_enabled: f.tls_enabled.checked, tls_verify: f.tls_verify.checked,
    tls_ca_cert: f.tls_ca_cert.value.trim() || null, tls_client_cert: f.tls_client_cert.value.trim() || null,
    tls_client_key: f.tls_client_key.value.trim() || null, address_map: f.address_map.value.trim() || null,
    environment: f.environment.value || null,
  });
  const out = $("#cres", m.el);
  const busy = (b) => $$(".modal-foot button", m.el).forEach((x) => (x.disabled = b));
  const showNodes = (r) => `<div class="ok-box">Discovered ${r.nodes.length} nodes · cluster_state: <b>${esc(r.cluster_state)}</b></div>
    <div class="table-wrap"><table><thead><tr><th>Node</th><th>Role</th><th class="num">Slots</th><th>Version</th><th>Status</th></tr></thead><tbody>
    ${r.nodes.map((n) => `<tr><td class="mono">${esc(n.addr)}</td><td>${esc(n.role)}</td><td class="num">${fmt.num(n.slots)}</td><td>${esc(n.version || "–")}</td>
      <td>${n.reachable ? '<span class="badge ok">reachable</span>' : `<span class="badge error" title="${esc(n.error)}">unreachable</span>`}</td></tr>`).join("")}</tbody></table></div>`;
  $("[data-test]", m.el).onclick = async () => {
    if (!f.reportValidity()) return;
    busy(true); out.innerHTML = `<div class="muted mt">Connecting…</div>`;
    try {
      const body = payload();
      if (existing && !body.password) { out.innerHTML = `<div class="warn-box">Enter the password to test, or just Save to test with the stored one.</div>`; return; }
      out.innerHTML = showNodes(await api("POST", "/api/clusters/test", body));
    } catch (err) { out.innerHTML = `<div class="error-box">${esc(err.message)}</div>`; } finally { busy(false); }
  };
  $("[data-save]", m.el).onclick = async () => {
    if (!f.reportValidity()) return;
    busy(true); out.innerHTML = `<div class="muted mt">Discovering cluster…</div>`;
    try {
      const r = existing ? await api("PUT", `/api/clusters/${existing.id}`, payload()) : await api("POST", "/api/clusters", payload());
      m.close();
      toast(existing ? "Cluster updated" : `Added ${r.name}: ${r.discovered.nodes.length} nodes discovered`, "ok");
      await loadClusters();
      go(`/cluster/${r.id}`);
    } catch (err) { out.innerHTML = `<div class="error-box">${esc(err.message)}</div>`; busy(false); }
  };
}

// ---------------------------------------------------------------- cluster page
async function renderCluster(id) {
  await loadClusters();
  const c = S.clusters.find((x) => x.id === id);
  if (!c) { toast("Cluster not found", "error"); return go("/"); }
  S.view = { id, tab: "dashboard", drawn: null };
  shell(`<div class="page-head">
      <div class="grow"><h1>${esc(c.name)} ${envBadge(c)}</h1>
        <div class="sub mono">${esc(c.seed)}${c.username ? " · user " + esc(c.username) : ""}${c.tls_enabled ? " · 🔒 TLS" + (c.tls_verify ? "" : " (no verify)") : ""}</div></div>
      <span id="chealth"></span><span class="live" id="live"><span class="dot"></span>live</span>
      ${can("operator") ? `<button id="edit">Edit</button><button class="danger" id="del">Remove</button>` : ""}
    </div>
    <div id="cerr"></div>
    <div id="cissues"></div>
    <div id="copen"></div>
    <div class="tabs mt" id="ctabs">
      ${["dashboard", "topology", "nodes", "info", "events", "config", ...(S.me.features?.explorer ? ["explorer"] : []), ...(S.me.features?.console ? ["console"] : [])].map((t) => `<button data-t="${t}" class="${t === "dashboard" ? "on" : ""}">${{ dashboard: "Dashboard", topology: "Topology & failover", nodes: "Node metrics", info: "Cluster info & health", events: "Events", config: "Configuration", explorer: "Data explorer", console: "CLI console" }[t]}</button>`).join("")}
    </div>
    <div id="ctab" hidden></div>
    <div id="cdash">
    <div class="kpis mt" id="ckpis"></div>
    <div class="grid g4 mt" id="charts">
      ${["ops", "mem", "clients", "net"].map((k) => `<div class="card chart-card"><h3><span>${{ ops: "Ops / sec", mem: "Memory used", clients: "Connected clients", net: "Network I/O" }[k]}</span><span class="cur" id="cur-${k}"></span></h3><div class="chart" id="ch-${k}"></div></div>`).join("")}
    </div>
    <div class="grid g2 mt">
      <div class="card chart-card"><h3><span>Ops / sec per node</span></h3><div class="chart" id="ch-nodeops"></div><div class="legend" id="lg-nodeops"></div></div>
      <div class="card chart-card"><h3><span>Memory per node</span></h3><div class="chart" id="ch-nodemem"></div><div class="legend" id="lg-nodemem"></div></div>
    </div>
    <div class="card mt"><h2>Hash slot distribution</h2><div id="slots"></div></div>
    </div>`, "c" + id);

  if ($("#edit")) {
    $("#edit").onclick = () => clusterForm(c);
    $("#del").onclick = async () => {
      if (!(await confirmBox("Remove cluster", `Stop monitoring <b>${esc(c.name)}</b> and delete its saved connection details? The Redis cluster itself is not affected.`, "Remove", true))) return;
      try { await api("DELETE", `/api/clusters/${id}`); toast("Cluster removed", "ok"); go("/"); } catch (e) { toast(e.message, "error"); }
    };
  }
  $$("#ctabs button").forEach((b) => (b.onclick = () => {
    S.view.tab = b.dataset.t;
    S.view.drawn = null;
    $$("#ctabs button").forEach((x) => x.classList.toggle("on", x === b));
    drawClusterTab();
  }));

  const fb = (v) => fmt.short(v);
  S.charts = [
    new LineChart($("#ch-ops"), { format: fb }), new LineChart($("#ch-mem"), { format: fmt.bytes }),
    new LineChart($("#ch-clients"), { format: fb }), new LineChart($("#ch-net"), { format: (v) => fmt.kbps(v) }),
    new LineChart($("#ch-nodeops"), { format: fb }), new LineChart($("#ch-nodemem"), { format: fmt.bytes }),
  ];
  const [hist, st] = await Promise.all([api("GET", `/api/clusters/${id}/history`), api("GET", `/api/clusters/${id}/state`)]);
  S.hist = hist.rows;
  S.nodeHist = hist.nodes || {};
  onClusterData(st, false);
  S.es = openStream(`/api/stream?cluster=${id}`, (d) => onClusterData(d, true));
}

function onClusterData(d, append) {
  S.cluster = d.state;
  const st = d.state, sum = d.summary;
  const c = S.clusters.find((x) => x.id === S.view.id);
  if (c) c.summary = sum;
  updateNavDots();
  $("#chealth").innerHTML = healthBadge(sum.health);
  $("#cerr").innerHTML = st.status === "error" ? `<div class="error-box">⚠ ${esc(st.error)}<br><span class="small">Last successful update: ${fmt.ago(S.hist.length ? S.hist[S.hist.length - 1][0] : null)}</span></div>` : "";
  if (append && st.status === "ok") {
    const t = st.totals;
    const last = S.hist[S.hist.length - 1];
    if (!last || last[0] < st.updated) S.hist.push([st.updated, t.ops, t.used_memory, t.clients, t.in_kbps, t.out_kbps, null, t.hit_rate, t.keys]);
    if (S.hist.length > 600) S.hist.shift();
    for (const n of st.nodes) {
      if (!n.metrics) continue;
      const h = (S.nodeHist[n.id] ||= []);
      const m = n.metrics;
      if (!h.length || h[h.length - 1][0] < st.updated) h.push([st.updated, m.ops, m.used_memory, m.clients, m.in_kbps, m.out_kbps, m.cpu_pct, m.hit_rate, m.keys]);
      if (h.length > 600) h.shift();
    }
  }
  drawHealthIssues(st);
  drawOpenSlots(st);
  if (st.status !== "ok" && !st.nodes.length) return;
  drawKpis(st);
  drawCharts(st);
  drawSlots(st);
  drawClusterTab();
}

function drawKpis(st) {
  const t = st.totals || {}, ci = st.cluster_info || {};
  $("#ckpis").innerHTML = [
    kpi("State", `<span style="color:var(--${ci.cluster_state === "ok" ? "ok" : "err"})">${esc(ci.cluster_state || "?")}</span>`, `epoch ${ci.cluster_current_epoch ?? "–"}`),
    kpi("Nodes", `${st.reachable_count}/${st.node_count}`, `${st.master_count} masters · ${st.replica_count} replicas`),
    kpi("Slots", `${((st.slots_covered / 16384) * 100).toFixed(1)}%`, `${fmt.num(ci.cluster_slots_ok)} ok · ${fmt.num(ci.cluster_slots_pfail)} pfail · ${fmt.num(ci.cluster_slots_fail)} fail`),
    kpi("Ops / sec", fmt.short(t.ops)),
    kpi("Memory", fmt.bytes(t.used_memory)),
    kpi("Keys", fmt.short(t.keys), `${fmt.short(t.expires)} with TTL`),
    kpi("Clients", fmt.num(t.clients)),
    kpi("Hit rate", fmt.pct(t.hit_rate)),
    kpi("Net in / out", `<span class="small">${fmt.kbps(t.in_kbps)}<br>${fmt.kbps(t.out_kbps)}</span>`),
    kpi("Evicted / expired", `<span class="small">${fmt.short(t.evicted_keys)} / ${fmt.short(t.expired_keys)}</span>`),
    kpi("Rejected conns", fmt.num(t.rejected_connections)),
    kpi("Errors", fmt.short(t.errors_total), "error replies since start"),
  ].join("");
}

const col = (i) => PALETTE[i % PALETTE.length];
function drawCharts(st) {
  const H = S.hist, f = (i) => H.map((r) => [r[0], r[i]]);
  const [cOps, cMem, cCli, cNet, cNOps, cNMem] = S.charts;
  cOps.setSeries([{ label: "ops/sec", color: "--c1", data: f(1) }]);
  cMem.setSeries([{ label: "memory", color: "--c4", data: f(2) }]);
  cCli.setSeries([{ label: "clients", color: "--c3", data: f(3) }]);
  cNet.setSeries([{ label: "in", color: "--c1", data: f(4) }, { label: "out", color: "--c2", data: f(5) }]);
  const t = st.totals || {};
  $("#cur-ops").textContent = fmt.short(t.ops);
  $("#cur-mem").textContent = fmt.bytes(t.used_memory);
  $("#cur-clients").textContent = fmt.num(t.clients);
  $("#cur-net").textContent = `↓${fmt.kbps(t.in_kbps)} ↑${fmt.kbps(t.out_kbps)}`;
  const nodes = [...st.nodes].sort((a, b) => a.addr.localeCompare(b.addr));
  const ser = (idx) => nodes.map((n, i) => ({ label: n.addr, color: col(i), data: (S.nodeHist[n.id] || []).map((r) => [r[0], r[idx]]) }));
  cNOps.setSeries(ser(1));
  cNMem.setSeries(ser(2));
  const legend = nodes.map((n, i) => `<span><i style="background:${col(i).startsWith("--") ? `var(${col(i)})` : col(i)}"></i>${esc(n.addr)} <span class="muted">(${n.role === "master" ? "M" : "R"})</span></span>`).join("");
  $("#lg-nodeops").innerHTML = legend;
  $("#lg-nodemem").innerHTML = legend;
}

function drawSlots(st) {
  const masters = st.nodes.filter((n) => n.role === "master" && n.slot_count > 0).sort((a, b) => a.slots[0][0] - b.slots[0][0]);
  const segs = [];
  masters.forEach((n, i) => n.slots.forEach(([a, b]) => segs.push({ a, b, n, i })));
  segs.sort((x, y) => x.a - y.a);
  let html = "", pos = 0;
  for (const s of segs) {
    if (s.a > pos) html += `<div style="width:${((s.a - pos) / 16384) * 100}%;background:var(--err)" title="unassigned ${pos}-${s.a - 1}"></div>`;
    const color = s.n.failing ? "var(--err)" : col(s.i).startsWith("--") ? `var(${col(s.i)})` : col(s.i);
    html += `<div style="width:${((s.b - s.a + 1) / 16384) * 100}%;background:${color}" title="${esc(s.n.addr)}: ${s.a}-${s.b}"></div>`;
    pos = s.b + 1;
  }
  if (pos < 16384) html += `<div style="width:${((16384 - pos) / 16384) * 100}%;background:var(--err)" title="unassigned ${pos}-16383"></div>`;
  $("#slots").innerHTML = `<div class="slotbar" style="height:22px">${html}</div>
    <div class="legend">${masters.map((n, i) => `<span><i style="background:${col(i).startsWith("--") ? `var(${col(i)})` : col(i)}"></i><span class="mono">${esc(n.addr)}</span> — ${fmt.num(n.slot_count)} slots (${((n.slot_count / 16384) * 100).toFixed(1)}%) · ${n.slots.map(([a, b]) => (a === b ? a : `${a}-${b}`)).join(", ")}</span>`).join("")}</div>`;
}

function drawClusterTab() {
  const st = S.cluster, el = $("#ctab");
  if (!st || !el) return;
  const tab = S.view.tab;
  // The dashboard (stat tiles, charts, slot bar) is drawn on every update whatever the tab,
  // so it is only shown or hidden here; its charts redraw themselves when they get a size.
  const dash = $("#cdash");
  if (dash) dash.hidden = tab !== "dashboard";
  el.hidden = tab === "dashboard";
  if (tab === "dashboard") return;
  // Console and explorer keep their own state: build them once, never on live updates.
  if (tab === "console" || tab === "explorer" || tab === "config") {
    if (S.view.drawn !== tab) { S.view.drawn = tab; ({ console: consoleTab, explorer: explorerTab, config: configTab })[tab](el, st); }
    else if (tab === "console") refreshConsoleTargets(st);
    return;
  }
  S.view.drawn = tab;
  if (tab === "topology") el.innerHTML = topologyHtml(st);
  else if (tab === "nodes") el.innerHTML = nodesTableHtml(st);
  else if (tab === "info") el.innerHTML = clusterInfoHtml(st);
  else el.innerHTML = eventsHtml(st);
  $$("[data-node]", el).forEach((n) => (n.onclick = (e) => { if (!e.target.closest("button")) nodeModal(n.dataset.node); }));
  $$("[data-failover]", el).forEach((b) => (b.onclick = () => failoverDialog(b.dataset.failover)));
}

function nodeCard(n, st) {
  const m = n.metrics || {};
  const isRep = n.role === "replica";
  const master = isRep ? st.nodes.find((x) => x.id === n.master_id) : null;
  const flags = n.flags.filter((f) => !["myself", "master", "slave"].includes(f));
  return `<div class="node ${esc(n.health)}" data-node="${esc(n.id)}" title="Click for details">
    <div class="row"><span class="addr grow">${esc(n.addr)}</span>
      <span class="badge ${isRep ? "replica" : "master"}">${isRep ? "replica" : "master"}</span>
      ${flags.map((f) => `<span class="badge ${f.startsWith("fail") ? "error" : "neutral"}">${esc(f)}</span>`).join("")}</div>
    <div class="meta">
      ${n.reachable ? `<span><b>${fmt.short(m.ops)}</b> ops/s</span><span><b>${fmt.bytes(m.used_memory)}</b></span><span><b>${fmt.num(m.clients)}</b> clients</span>
      ${isRep ? `<span>link <b>${esc(m.master_link_status || "?")}</b></span><span>lag <b>${fmt.bytes(n.repl_lag_bytes)}</b></span>` : `<span><b>${fmt.short(m.keys)}</b> keys</span><span><b>${fmt.num(n.slot_count)}</b> slots</span>`}
      <span>up <b>${fmt.dur(m.uptime)}</b></span>` : `<span>unreachable</span>`}
      <span class="mono" title="${esc(n.id)}">${esc(n.id.slice(0, 8))}</span>
    </div>
    ${n.issues.length ? `<div class="issues">⚠ ${esc(n.issues.join(" · "))}</div>` : ""}
    ${isRep && can("operator") ? `<div class="actions"><button class="sm promote" data-failover="${esc(n.id)}" title="Promote this replica to master${master ? `, replacing ${esc(master.addr)}` : ""}"><span>⇧ Promote to master</span>${master ? `<span class="small muted mono">replaces ${esc(master.addr)}</span>` : ""}</button></div>` : ""}
  </div>`;
}
function topologyHtml(st) {
  const byId = Object.fromEntries(st.nodes.map((n) => [n.id, n]));
  const shards = st.shards.map((s, i) => {
    const m = byId[s.master];
    return `<div class="shard"><div class="shard-head"><span><b>Shard ${i + 1}</b> · ${fmt.num(s.slot_count)} slots</span><span>${s.replicas.length} replica${s.replicas.length === 1 ? "" : "s"}</span></div>
      ${nodeCard(m, st)}
      ${s.replicas.map((r) => `<div class="replica-arrow">↳ replicates</div>${nodeCard(byId[r], st)}`).join("")}
      ${s.replicas.length ? "" : '<div class="warn-box small">No replica: this shard cannot fail over.</div>'}</div>`;
  }).join("");
  const orphans = st.orphan_replicas.map((id) => nodeCard(byId[id], st)).join("");
  const others = st.nodes.filter((n) => n.role === "unknown").map((n) => nodeCard(n, st)).join("");
  return `<p class="muted small" style="margin-top:0">Each shard shows its master and replicas. ${can("operator") ? "Use <b>Promote to master</b> on a replica to run <code>CLUSTER FAILOVER</code> — the replica takes over the master role and the old master becomes its replica." : "Operators and admins can promote replicas from here."} Click a node for full details.</p>
    <div class="shards">${shards}</div>
    ${orphans || others ? `<h3 class="mt">Other nodes</h3><div class="shards">${orphans}${others}</div>` : ""}`;
}

function meter(p) {
  if (p == null) return "–";
  const cls = p >= 95 ? "error" : p >= 85 ? "warn" : "";
  return `<div class="row"><div class="meter ${cls} grow"><div style="width:${Math.min(100, p)}%"></div></div><span class="small">${p}%</span></div>`;
}
function nodesTableHtml(st) {
  const rows = [...st.nodes].sort((a, b) => a.addr.localeCompare(b.addr)).map((n) => {
    const m = n.metrics || {};
    return `<tr class="clickable" data-node="${esc(n.id)}">
      <td><span class="dot ${esc(n.health)}"></span></td><td class="mono nowrap">${esc(n.addr)}</td>
      <td><span class="badge ${n.role === "replica" ? "replica" : "master"}">${esc(n.role)}</span></td>
      <td>${esc(m.version || "–")}</td><td class="num">${fmt.dur(m.uptime)}</td>
      <td class="num">${fmt.short(m.ops)}</td><td class="num">${m.cpu_pct == null ? "–" : m.cpu_pct + "%"}</td>
      <td class="num">${fmt.bytes(m.used_memory)}</td><td class="num">${fmt.bytes(m.used_memory_rss)}</td>
      <td>${m.maxmemory ? meter(m.mem_pct) : '<span class="muted small">no limit</span>'}</td>
      <td class="num">${m.frag_ratio ?? "–"}</td><td class="num">${fmt.num(m.clients)}</td>
      <td class="num">${fmt.short(m.keys)}</td><td class="num">${fmt.pct(m.hit_rate)}</td>
      <td class="num nowrap">${fmt.kbps(m.in_kbps)} / ${fmt.kbps(m.out_kbps)}</td>
      <td class="num">${n.role === "replica" ? fmt.bytes(n.repl_lag_bytes) : "–"}</td>
      <td class="nowrap">${m.rdb_last_bgsave_status ? `RDB ${esc(m.rdb_last_bgsave_status)}` : "–"}${m.aof_enabled ? ` · AOF ${esc(m.aof_last_write_status)}` : ""}</td>
    </tr>`;
  }).join("");
  return `<div class="card"><div class="table-wrap"><table><thead><tr><th></th><th>Node</th><th>Role</th><th>Version</th><th class="num">Uptime</th>
    <th class="num">Ops/s</th><th class="num">CPU</th><th class="num">Memory</th><th class="num">RSS</th><th>Of maxmemory</th><th class="num">Frag</th>
    <th class="num">Clients</th><th class="num">Keys</th><th class="num">Hit rate</th><th class="num">Net in / out</th><th class="num">Repl lag</th><th>Persistence</th></tr></thead>
    <tbody>${rows}</tbody></table></div></div>`;
}
function clusterInfoHtml(st) {
  const ci = st.cluster_info || {};
  return `<div class="grid g2">
    <div class="card"><h2>Health checks</h2>
      ${st.issues.length ? `<ul class="issues-list">${st.issues.map((i) => `<li><span class="dot warn" style="margin-top:6px"></span>${esc(i)}</li>`).join("")}</ul>` : '<div class="ok-box">✓ All checks passed</div>'}
      <h3 class="mt">What is checked</h3>
      <div class="small muted">cluster_state, full slot coverage, a healthy replica per master, node reachability, FAIL/PFAIL flags, cluster-bus links, replication link status &amp; lag, full syncs, memory vs maxmemory, fragmentation, RDB/AOF write errors, client connection limits, mixed versions.</div>
      <h3 class="mt">Polled via</h3><div class="mono small">${esc(st.via)} · updated ${fmt.ago(st.updated)}</div>
    </div>
    <div class="card"><h2>CLUSTER INFO</h2><table class="kv"><tbody>
      ${Object.entries(ci).map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td class="mono">${esc(v)}</td></tr>`).join("")}</tbody></table></div>
  </div>`;
}
function eventsHtml(st) {
  if (!st.events.length) return `<div class="card empty">No topology events since monitoring started.</div>`;
  return `<div class="card"><table class="rtable"><thead><tr><th>Time</th><th>Node</th><th>Event</th></tr></thead><tbody>
    ${st.events.map((e) => `<tr><td class="nowrap">${new Date(e.ts * 1000).toLocaleString()}</td><td class="mono">${esc(e.node)}</td><td>${esc(e.msg)}</td></tr>`).join("")}</tbody></table></div>`;
}

// ---------------------------------------------------------------- failover
// ---------------------------------------------------------------- health reasons
// Why the cluster isn't Healthy, at the top of the page. Stuck slots have their own panel
// (drawOpenSlots), so their issues are left out here.
const STUCK_SLOT_ISSUE = /^slot \d+ is stuck /;
function drawHealthIssues(st) {
  const el = $("#cissues");
  if (!el) return;
  const issues = st.status === "ok" && st.health !== "ok" ? (st.issues || []).filter((i) => !STUCK_SLOT_ISSUE.test(i)) : [];
  const label = st.health === "error" ? "Unhealthy" : "Degraded";
  const html = issues.length ? `<div class="${st.health === "error" ? "error-box" : "warn-box"} health-issues">
      <b>⚠ ${label}: ${issues.length === 1 ? "1 problem" : `${issues.length} problems`}</b>
      <ul>${issues.map((i) => `<li>${esc(i)}</li>`).join("")}</ul>
    </div>` : "";
  if (el.dataset.html === html) return;
  el.dataset.html = html;
  el.innerHTML = html;
}

// ---------------------------------------------------------------- stuck slots
// A slot left "importing" or "migrating" by an interrupted slot migration. Redis shows it only
// in the marked node's own CLUSTER NODES line; it makes nodes disagree and tools flag the cluster.
function drawOpenSlots(st) {
  const el = $("#copen");
  if (!el) return;
  const open = st.open_slots || [];
  const html = open.length ? `<div class="warn-box open-slots">
      <div class="row"><b class="grow">⚠ ${open.length === 1 ? "1 slot mark" : `${open.length} slot marks`} left by an interrupted slot migration</b>
        ${can("operator") ? `<button class="sm" id="open-fix">Review and clear…</button>` : ""}</div>
      <ul>${open.map((o) => `<li><span class="mono">${esc(o.addr)}</span>: slot <b>${o.slot}</b> ${o.state === "importing" ? "importing from" : "migrating to"} <span class="mono">${esc(o.peer_addr)}</span></li>`).join("")}</ul>
    </div>` : "";
  if (el.dataset.html === html) return;  // redrawn every poll: keep the button stable
  el.dataset.html = html;
  el.innerHTML = html;
  const b = $("#open-fix", el);
  if (b) b.onclick = openSlotsDialog;
}

async function openSlotsDialog() {
  const m = modal({ title: "Clear stuck slots", body: `<div class="muted">Checking where each slot's keys are…</div>`, wide: true,
                    foot: `<button data-no>Cancel</button>` });
  $("[data-no]", m.el).onclick = () => m.close();
  const body = $(".modal-body", m.el);
  let plan;
  try { plan = (await api("GET", `/api/clusters/${S.view.id}/open-slots`)).slots; }
  catch (e) { body.innerHTML = `<div class="error-box">${esc(e.message)}</div>`; return; }
  if (!plan.length) { body.innerHTML = `<div class="ok-box">No stuck slots any more.</div>`; return; }
  const safe = plan.filter((p) => p.safe);
  const strayCount = safe.reduce((n, p) => n + p.strays.length, 0);
  const copyLine = (c) => `<div class="copy"><span class="mono">${esc(c.addr)}</span>${c.owner ? ` <span class="badge">owner</span>` : ""}
      <span class="small muted">${esc(c.type)}${c.ttl_ms ? ` · expires in ${fmt.dur(c.ttl_ms / 1000)}` : ""} · ${esc(c.digest)}</span>
      ${c.preview != null ? `<div class="mono small val">${esc(c.preview)}</div>` : ""}</div>`;
  const strayRows = (p) => p.strays.map((s) => {
    const others = s.copies.filter((c) => !c.owner).map((c) => c.addr).join(", ");
    let action;
    if (s.status === "duplicate") action = `Same value as the owner's: delete the copy on ${esc(others)}.`;
    else if (s.status === "missing") action = `Only on ${esc(others)}: move it to the owner, <span class="mono">${esc(p.owner)}</span>.`;
    else action = `<div>The copies differ. Keep:</div>` + s.copies.map((c) => `<label class="keep"><input type="radio" name="keep-${p.slot}-${esc(s.key_b64)}"
        data-slot="${p.slot}" data-key="${esc(s.key_b64)}" value="${esc(c.addr)}" ${c.addr === s.default ? "checked" : ""}>
        <span class="mono">${esc(c.addr)}</span>${c.owner ? " (owner; what clients read now)" : ""}</label>`).join("");
    return `<tr><td class="mono">${esc(s.key)}</td><td>${s.copies.map(copyLine).join("")}</td>
      <td><span class="badge ${s.status === "conflict" ? "warn" : ""}">${{ duplicate: "duplicate", missing: "not on owner", conflict: "differs" }[s.status]}</span></td>
      <td class="small">${action}</td></tr>`;
  }).join("");
  body.innerHTML = `<p>Each slot below is marked as <i>importing</i> or <i>migrating</i> on some nodes. Clearing runs
      <code>CLUSTER SETSLOT &lt;slot&gt; STABLE</code> on each marked node, so the slot stays with its owner.</p>
    ${strayCount ? `<p>Some slots also have <b>stray keys</b>: copies on a node that doesn't own the slot. Clients never
      read those. This usually means a master loaded an old snapshot when it restarted, and Redis then marks the slot
      importing again on every restart. Each stray key is resolved first: a copy identical to the owner's is deleted,
      a key the owner doesn't have is moved to it, and where the copies differ you choose which to keep.
      Turning on <code>appendonly yes</code> stops old snapshots bringing keys back.</p>` : ""}
    <div class="table-wrap"><table class="rtable"><thead><tr><th>Slot</th><th>Owner</th><th>Marks</th><th>Keys in slot</th><th>Action</th></tr></thead><tbody>
    ${plan.map((p) => `<tr><td><b>${p.slot}</b></td><td class="mono">${esc(p.owner || "none")}</td>
      <td>${p.marks.map((k) => `<div class="small"><span class="mono">${esc(k.addr)}</span> ${k.state === "importing" ? "importing from" : "migrating to"} <span class="mono">${esc(k.peer_addr)}</span></div>`).join("")}</td>
      <td class="small">${Object.entries(p.keys).map(([a, k]) => `<div class="nowrap"><span class="mono">${esc(a)}</span> <b>${k === null ? "?" : fmt.num(k)}</b></div>`).join("")}</td>
      <td>${p.safe ? `<span class="badge ok">${p.strays.length ? `resolve ${p.strays.length} key${p.strays.length === 1 ? "" : "s"}, then clear` : "clear"}</span>
                       <div class="small mono muted">${p.commands.map(esc).join("<br>")}</div>`
                   : `<span class="badge warn">skip</span><div class="small">${esc(p.reason)}</div>`}</td></tr>`).join("")}
    </tbody></table></div>
    ${safe.filter((p) => p.strays.length).map((p) => `<h3 class="mt">Stray keys in slot ${p.slot}</h3>
      <div class="table-wrap"><table class="rtable strays"><thead><tr><th>Key</th><th>Copies</th><th>Status</th><th>What happens</th></tr></thead>
      <tbody>${strayRows(p)}</tbody></table></div>`).join("")}
    ${safe.length < plan.length ? `<div class="warn-box">${plan.length - safe.length} slot(s) can't be handled here. Run <code>redis-cli --cluster fix &lt;any node&gt;</code> for those.</div>` : ""}
    <div id="ores"></div>`;
  $(".modal-foot", m.el).innerHTML = `<button data-no>Cancel</button>
    <button class="primary" data-go ${safe.length ? "" : "disabled"}>${strayCount ? `Resolve ${strayCount} key${strayCount === 1 ? "" : "s"} and clear` : "Clear"} ${safe.length} slot${safe.length === 1 ? "" : "s"}</button>`;
  $("[data-no]", m.el).onclick = () => m.close();
  $("[data-go]", m.el).onclick = async (e) => {
    e.target.disabled = true;
    const keep = $$("input[type=radio][data-key]:checked", m.el).map((r) => ({ slot: +r.dataset.slot, key_b64: r.dataset.key, addr: r.value }));
    try {
      const r = await api("POST", `/api/clusters/${S.view.id}/open-slots/fix`, { slots: safe.map((p) => p.slot), keep });
      const failed = r.results.filter((x) => !x.ok);
      const keys = r.results.reduce((n, x) => n + x.keys.length, 0);
      if (!failed.length) {
        m.close();
        toast(`Cleared ${r.results.length} stuck slot${r.results.length === 1 ? "" : "s"}` + (keys ? `, resolved ${keys} stray key${keys === 1 ? "" : "s"}` : "")
          + (r.remaining ? `; ${r.remaining} mark(s) remain` : ""), "ok", 7000);
      } else {
        $("#ores", m.el).innerHTML = `<div class="error-box">${failed.map((x) => `Slot ${x.slot}: ${esc(x.message)}`).join("<br>")}</div>`;
      }
    } catch (err) { $("#ores", m.el).innerHTML = `<div class="error-box">${esc(err.message)}</div>`; e.target.disabled = false; }
  };
}

function failoverDialog(nodeId) {
  const st = S.cluster, n = st.nodes.find((x) => x.id === nodeId);
  if (!n) return;
  const master = st.nodes.find((x) => x.id === n.master_id);
  const masterDown = !master || master.failing || !master.reachable;
  const m = modal({
    title: "Promote replica to master",
    body: `<p>Promote <b class="mono">${esc(n.addr)}</b> to master${master ? ` in place of <b class="mono">${esc(master.addr)}</b>` : ""}.
      ${master ? `It will take over ${fmt.num(master.slot_count)} hash slots; the old master becomes a replica of it.` : ""}</p>
      ${masterDown ? `<div class="warn-box">The current master appears to be down — a graceful failover needs its cooperation. Use <b>FORCE</b> (or <b>TAKEOVER</b> if most masters are unreachable).</div>` : ""}
      ${n.repl_lag_bytes > 0 ? `<div class="warn-box">This replica is ${fmt.bytes(n.repl_lag_bytes)} behind its master.</div>` : ""}
      <label>Failover mode</label>
      <select id="fmode">
        <option value="" ${masterDown ? "" : "selected"}>Graceful (default) — master stops writes, replica catches up, then swap. No data loss.</option>
        <option value="force" ${masterDown ? "selected" : ""}>FORCE — don't wait for the master; still needs a majority of masters to agree.</option>
        <option value="takeover">TAKEOVER — no cluster consensus. Last resort; can cause conflicting configs.</option>
      </select>
      <div id="fres"></div>`,
    foot: `<button data-no>Cancel</button><button class="primary" data-go>Promote to master</button>`,
  });
  m.el.querySelector("[data-no]").onclick = () => m.close();
  m.el.querySelector("[data-go]").onclick = async (e) => {
    e.target.disabled = true;
    $("#fres", m.el).innerHTML = `<div class="muted mt">Running CLUSTER FAILOVER and waiting for promotion…</div>`;
    try {
      const r = await api("POST", `/api/clusters/${S.view.id}/nodes/${nodeId}/failover`, { mode: $("#fmode", m.el).value });
      if (r.ok) { m.close(); toast(r.message, "ok", 7000); }
      else { $("#fres", m.el).innerHTML = `<div class="warn-box">${esc(r.message)}</div>`; e.target.disabled = false; }
    } catch (err) { $("#fres", m.el).innerHTML = `<div class="error-box">${esc(err.message)}</div>`; e.target.disabled = false; }
  };
}

// ---------------------------------------------------------------- node details modal
async function nodeModal(nodeId) {
  const n0 = S.cluster.nodes.find((x) => x.id === nodeId);
  const m = modal({ title: `Node <span class="mono">${esc(n0.addr)}</span> ${healthBadge(n0.health)}`, body: `<div class="muted mt">Loading…</div>`, wide: true });
  let d;
  try { d = await api("GET", `/api/clusters/${S.view.id}/nodes/${nodeId}`); }
  catch (e) { $(".modal-body", m.el).innerHTML = `<div class="error-box">${esc(e.message)}</div>`; return; }
  const tabs = ["overview", "charts", "slowlog", "clients", "latency", "config", "info"];
  const names = { overview: "Overview", charts: "Charts", slowlog: "Slow log", clients: "Clients", latency: "Latency", config: "Config", info: "Raw INFO" };
  const body = $(".modal-body", m.el);
  body.innerHTML = `<div class="tabs">${tabs.map((t, i) => `<button data-t="${t}" class="${i ? "" : "on"}">${names[t]}</button>`).join("")}</div><div id="ntab"></div>`;
  const charts = [];
  const show = (t) => {
    charts.splice(0).forEach((c) => c.destroy());
    $$(".tabs button", body).forEach((b) => b.classList.toggle("on", b.dataset.t === t));
    const el = $("#ntab", body);
    const n = S.cluster.nodes.find((x) => x.id === nodeId) || d.node;
    const err = (x) => x && x.error ? `<div class="error-box">${esc(x.error)}</div>` : null;
    if (t === "overview") el.innerHTML = nodeOverview(n);
    else if (t === "charts") {
      el.innerHTML = `<div class="grid g2">${[["ops", "Ops / sec"], ["mem", "Memory"], ["cpu", "CPU %"], ["cli", "Clients"], ["net", "Network"], ["hit", "Hit rate %"]].map(([k, l]) => `<div class="card chart-card"><h3>${l}</h3><div class="chart" id="nc-${k}"></div></div>`).join("")}</div>`;
      const H = S.nodeHist[nodeId] || [], f = (i) => H.map((r) => [r[0], r[i]]);
      const mk = (id, o, s) => { const c = new LineChart($(id, el), o); c.setSeries(s); charts.push(c); };
      mk("#nc-ops", { format: fmt.short }, [{ label: "ops/s", color: "--c1", data: f(1) }]);
      mk("#nc-mem", { format: fmt.bytes }, [{ label: "memory", color: "--c4", data: f(2) }]);
      mk("#nc-cpu", { format: (v) => v.toFixed(1) + "%" }, [{ label: "cpu", color: "--c5", data: f(6) }]);
      mk("#nc-cli", { format: fmt.short }, [{ label: "clients", color: "--c3", data: f(3) }]);
      mk("#nc-net", { format: fmt.kbps }, [{ label: "in", color: "--c1", data: f(4) }, { label: "out", color: "--c2", data: f(5) }]);
      mk("#nc-hit", { format: (v) => v.toFixed(1) + "%", max: 100 }, [{ label: "hit rate", color: "--c3", data: f(7) }]);
    } else if (t === "slowlog") {
      el.innerHTML = err(d.slowlog) || (d.slowlog.length ? `<div class="table-wrap"><table class="rtable"><thead><tr><th>ID</th><th>Time</th><th class="num">Duration</th><th>Command</th><th>Client</th></tr></thead><tbody>
        ${d.slowlog.map((s) => `<tr><td>${s.id}</td><td class="nowrap">${new Date(s.start_time * 1000).toLocaleString()}</td><td class="num">${fmt.num(s.duration)} µs</td>
          <td class="mono">${esc(String(s.command).slice(0, 300))}</td><td class="mono small">${esc(s.client_address || "")} ${esc(s.client_name || "")}</td></tr>`).join("")}</tbody></table></div>` : `<div class="empty">Slow log is empty.</div>`);
    } else if (t === "clients") {
      el.innerHTML = err(d.clients) || `<p class="muted small">${fmt.num(d.client_count)} connections${d.client_count > 200 ? " (first 200 shown)" : ""}</p><div class="table-wrap"><table><thead><tr><th>ID</th><th>Address</th><th>Name</th><th>User</th><th class="num">Age</th><th class="num">Idle</th><th>DB</th><th>Last cmd</th><th>Flags</th></tr></thead><tbody>
        ${d.clients.map((c) => `<tr><td>${esc(c.id)}</td><td class="mono">${esc(c.addr)}</td><td>${esc(c.name)}</td><td>${esc(c.user)}</td><td class="num">${fmt.dur(+c.age)}</td><td class="num">${fmt.dur(+c.idle)}</td><td>${esc(c.db)}</td><td class="mono">${esc(c.cmd)}</td><td>${esc(c.flags)}</td></tr>`).join("")}</tbody></table></div>`;
    } else if (t === "latency") {
      el.innerHTML = err(d.latency) || (d.latency && d.latency.length ? `<table class="rtable"><thead><tr><th>Event</th><th>Last occurred</th><th class="num">Latest (ms)</th><th class="num">Max (ms)</th></tr></thead><tbody>
        ${d.latency.map((r) => `<tr><td>${esc(r[0])}</td><td>${new Date(r[1] * 1000).toLocaleString()}</td><td class="num">${esc(r[2])}</td><td class="num">${esc(r[3])}</td></tr>`).join("")}</tbody></table>`
        : `<div class="empty">No latency spikes recorded.<br><span class="small">Enable with <code>CONFIG SET latency-monitor-threshold 100</code>.</span></div>`);
    } else if (t === "config") {
      el.innerHTML = err(d.config) || `<div class="row mb"><input type="text" id="cfgq" placeholder="Filter config…" class="grow" style="width:auto"><button class="sm" id="cfg-open">Open in Configuration tab ›</button></div><div class="table-wrap" style="max-height:60vh"><table class="kv"><tbody id="cfgb">
        ${Object.entries(d.config).map(([k, v]) => `<tr data-k="${esc(k)}"><td class="mono">${esc(k)}</td><td class="mono">${esc(v)}</td></tr>`).join("")}</tbody></table></div>`;
      const q = $("#cfgq", el);
      if (q) q.oninput = () => $$("#cfgb tr", el).forEach((r) => r.classList.toggle("hidden", !r.dataset.k.includes(q.value.toLowerCase())));
      if ($("#cfg-open", el)) $("#cfg-open", el).onclick = () => { (S.view.cfg ||= {}).node = nodeId; S.view.cfg.editing = null; m.close(); selectClusterTab("config"); };
    } else {
      el.innerHTML = err(d.info_raw) || `<pre class="raw">${esc(d.info_raw)}</pre>`;
    }
  };
  $$(".tabs button", body).forEach((b) => (b.onclick = () => show(b.dataset.t)));
  show("overview");
}
function nodeOverview(n) {
  const m = n.metrics || {};
  const kv = (rows) => `<table class="kv"><tbody>${rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${v}</td></tr>`).join("")}</tbody></table>`;
  const ks = Object.entries(m.keyspace || {}).map(([db, v]) => `${db}: ${fmt.num(v.keys)} keys, ${fmt.num(v.expires)} expiring`).join("<br>") || "empty";
  return `${n.issues.length ? `<div class="${n.health === "error" ? "error-box" : "warn-box"}">⚠ ${esc(n.issues.join(" · "))}</div>` : ""}
  <div class="grid g3">
    <div class="card"><h3>Node</h3>${kv([
      ["Node ID", `<span class="mono small">${esc(n.id)}</span>`], ["Address", `<span class="mono">${esc(n.addr)}</span>${n.addr_host !== n.host || n.addr_port !== n.port ? ` → <span class="mono">${esc(n.addr_host)}:${n.addr_port}</span>` : ""}`],
      ["Hostname", esc(n.hostname || "–")], ["Role", esc(n.role)], ["Flags", esc(n.flags.join(", "))], ["Config epoch", n.config_epoch],
      ["Bus link", esc(n.link_state)], ["Slots", `${fmt.num(n.slot_count)}`], ["Version", esc(m.version || "–")], ["OS", esc(m.os || "–")], ["Uptime", fmt.dur(m.uptime)]])}</div>
    <div class="card"><h3>Memory & CPU</h3>${kv([
      ["Used", fmt.bytes(m.used_memory)], ["RSS", fmt.bytes(m.used_memory_rss)], ["Peak", fmt.bytes(m.used_memory_peak)],
      ["maxmemory", m.maxmemory ? fmt.bytes(m.maxmemory) : "no limit"], ["Usage", m.maxmemory ? meter(m.mem_pct) : "–"], ["Policy", esc(m.maxmemory_policy || "–")],
      ["Fragmentation", m.frag_ratio ?? "–"], ["Lazy-free pending", fmt.num(m.lazyfree_pending)], ["CPU", m.cpu_pct == null ? "–" : m.cpu_pct + "%"],
      ["CPU sys / user (s)", `${(m.cpu_sys || 0).toFixed(1)} / ${(m.cpu_user || 0).toFixed(1)}`]])}</div>
    <div class="card"><h3>Traffic</h3>${kv([
      ["Ops/sec", fmt.num(m.ops)], ["Commands/sec (calc)", fmt.num(m.commands_per_sec)], ["Total commands", fmt.num(m.total_commands)],
      ["Clients", `${fmt.num(m.clients)} / ${fmt.num(m.maxclients)}`], ["Blocked clients", fmt.num(m.blocked_clients)],
      ["Connections received", fmt.num(m.total_connections)], ["Rejected connections", fmt.num(m.rejected_connections)],
      ["Net in / out", `${fmt.kbps(m.in_kbps)} / ${fmt.kbps(m.out_kbps)}`], ["Total net in / out", `${fmt.bytes(m.net_in_total)} / ${fmt.bytes(m.net_out_total)}`],
      ["Error replies", fmt.num(m.errors_total)]])}</div>
    <div class="card"><h3>Keyspace</h3>${kv([
      ["Keys", fmt.num(m.keys)], ["With TTL", fmt.num(m.expires)], ["Hits / misses", `${fmt.num(m.keyspace_hits)} / ${fmt.num(m.keyspace_misses)}`],
      ["Hit rate", fmt.pct(m.hit_rate)], ["Expired", fmt.num(m.expired_keys)], ["Evicted", fmt.num(m.evicted_keys)], ["Databases", ks]])}</div>
    <div class="card"><h3>Replication</h3>${kv([
      ["Role", esc(m.role || "–")], ...(n.role === "replica" ? [["Master link", esc(m.master_link_status)], ["Last IO", `${esc(m.master_last_io_seconds_ago)}s ago`],
        ["Sync in progress", m.master_sync_in_progress ? "yes" : "no"], ["Replica offset", fmt.num(m.slave_repl_offset)], ["Lag", fmt.bytes(n.repl_lag_bytes)]]
        : [["Connected replicas", fmt.num(m.connected_slaves)], ["Repl offset", fmt.num(m.master_repl_offset)],
          ...(m.replicas || []).map((r) => [`↳ ${r.ip}:${r.port}`, `${esc(r.state)}, offset ${fmt.num(r.offset)}, lag ${esc(r.lag)}s`])])])}</div>
    <div class="card"><h3>Persistence</h3>${kv([
      ["Last RDB save", m.rdb_last_save_time ? new Date(m.rdb_last_save_time * 1000).toLocaleString() : "–"], ["RDB status", esc(m.rdb_last_bgsave_status || "–")],
      ["Changes since save", fmt.num(m.rdb_changes_since_last_save)], ["BGSAVE running", m.rdb_bgsave_in_progress ? "yes" : "no"],
      ["AOF", m.aof_enabled ? "enabled" : "disabled"], ["AOF write status", esc(m.aof_last_write_status || "–")],
      ["AOF rewrite running", m.aof_rewrite_in_progress ? "yes" : "no"], ["Loading", m.loading ? "yes" : "no"]])}</div>
  </div>`;
}

// ---------------------------------------------------------------- node configuration
function selectClusterTab(t) {
  const b = $(`#ctabs button[data-t="${t}"]`);
  if (b) { b.click(); b.scrollIntoView({ block: "nearest" }); }
}

function configTab(el, st) {
  const C = (S.view.cfg ||= { node: null, category: "", q: "", differs: false, data: null, editing: null });
  const nodes = [...st.nodes].sort((a, b) => (a.role === b.role ? a.addr.localeCompare(b.addr) : a.role === "master" ? -1 : 1));
  if (!C.node || !nodes.some((n) => n.id === C.node)) C.node = (nodes.find((n) => n.role === "master" && n.reachable) || nodes[0])?.id;
  const canEdit = !!S.me.features?.config_edit;
  el.innerHTML = `<div class="card cfg">
    <div class="row cfg-bar">
      <select id="cfg-node" style="width:auto">${nodes.map((n) => `<option value="${esc(n.id)}" ${n.id === C.node ? "selected" : ""} ${n.reachable ? "" : "disabled"}>${esc(n.addr)} (${n.role}${n.reachable ? "" : ", unreachable"})</option>`).join("")}</select>
      <select id="cfg-cat" style="width:auto"><option value="">All categories</option></select>
      <input type="text" id="cfg-q" placeholder="Search settings…" value="${esc(C.q)}" style="width:220px">
      <label class="row small" style="gap:6px"><input type="checkbox" id="cfg-diff" ${C.differs ? "checked" : ""}> Only settings that differ</label>
      <span class="grow"></span>
      <button class="sm" id="cfg-refresh">↻ Refresh</button>
      ${canEdit ? `<button class="sm" id="cfg-rewrite" title="Save the running configuration to redis.conf (CONFIG REWRITE)">💾 Rewrite config file</button>` : ""}
    </div>
    <div class="small muted" id="cfg-note"></div>
    <div id="cfg-body" class="mt"><div class="muted">Loading…</div></div>
  </div>`;
  const load = async () => {
    $("#cfg-body").innerHTML = `<div class="muted">Loading…</div>`;
    try { C.data = await api("GET", `/api/clusters/${S.view.id}/config?node=${encodeURIComponent(C.node)}`); }
    catch (err) { $("#cfg-body").innerHTML = `<div class="error-box">${esc(err.message)}</div>`; return; }
    const cat = $("#cfg-cat");
    cat.innerHTML = `<option value="">All categories</option>` + C.data.categories.map((c) => `<option ${c === C.category ? "selected" : ""}>${esc(c)}</option>`).join("");
    const nd = C.data.items.filter((i) => i.differs).length;
    $("#cfg-note").innerHTML = `${fmt.num(C.data.items.length)} settings on <span class="mono">${esc(C.data.node.addr)}</span> (${esc(C.data.node.role)}).
      Settings marked <b class="cfg-star">*</b> differ across cluster nodes (${nd} compared with ${C.data.compared_with} other node${C.data.compared_with === 1 ? "" : "s"})${C.data.unreachable.length ? `; not compared: ${esc(C.data.unreachable.join(", "))}` : ""}.
      ${canEdit ? "" : " Changing settings requires the " + esc(S.me.config_edit_role || "admin") + " role."}`;
    draw();
  };
  const draw = () => {
    if (!C.data) return;
    const q = C.q.toLowerCase();
    const items = C.data.items.filter((i) => (!C.category || i.category === C.category) && (!C.differs || i.differs) &&
      (!q || i.name.includes(q) || i.value.toLowerCase().includes(q) || i.help.toLowerCase().includes(q)));
    const groups = C.data.categories.filter((c) => !C.category || c === C.category)
      .map((c) => [c, items.filter((i) => i.category === c)]).filter(([, l]) => l.length);
    $("#cfg-body").innerHTML = groups.length ? `<table class="cfg-table"><tbody>${groups.map(([c, list]) => `
      <tr class="cfg-cat"><th colspan="3">${esc(c)} <span class="muted small">${list.length}</span></th></tr>
      ${list.map((i) => cfgRow(i, canEdit, C.editing === i.name)).join("")}`).join("")}</tbody></table>`
      : `<div class="muted">No settings match.</div>`;
    $$("[data-edit]", el).forEach((b) => (b.onclick = () => { C.editing = b.dataset.edit; draw(); const inp = $("#cfg-val"); if (inp) { inp.focus(); inp.select(); } }));
    $$("[data-cancel]", el).forEach((b) => (b.onclick = () => { C.editing = null; draw(); }));
    $$("[data-diff]", el).forEach((b) => (b.onclick = () => b.closest("tr").querySelector(".cfg-values").classList.toggle("hidden")));
    const form = $("#cfg-form");
    if (form) {
      $("#cfg-val").addEventListener("keydown", (e) => { if (e.key === "Escape") { C.editing = null; draw(); } });
      form.onsubmit = async (e) => {
        e.preventDefault();
        const item = C.data.items.find((i) => i.name === C.editing);
        const value = $("#cfg-val").value, scope = $("#cfg-scope").value;
        const where = scope === C.node ? `node <span class="mono">${esc(C.data.node.addr)}</span>` : scope === "masters" ? "<b>all masters</b>" : "<b>every node</b>";
        if (value === item.value && scope === C.node) { C.editing = null; return draw(); }
        if (item.risky && !(await confirmBox("Change setting", `<p>Set <b class="mono">${esc(item.name)}</b> to <b class="mono">${esc(value || '""')}</b> on ${where}?</p>
            <p class="small muted">${esc(item.help)}</p><div class="warn-box">This setting can affect availability or connectivity. It takes effect immediately.</div>`, "Apply", true))) return;
        try {
          const r = await api("POST", `/api/clusters/${S.view.id}/config`, { node: scope, name: item.name, value });
          const bad = r.results.filter((x) => !x.ok);
          if (bad.length) toast(`${item.name}: failed on ${bad.map((x) => `${x.node} (${x.error})`).join("; ")}`, "error", 9000);
          if (r.results.some((x) => x.ok)) toast(`${item.name} updated on ${r.results.filter((x) => x.ok).length} node${r.results.filter((x) => x.ok).length === 1 ? "" : "s"}. Use “Rewrite config file” to keep it after a restart.`, "ok", 7000);
          C.editing = null;
          await load();
        } catch (err) { toast(err.message, "error", 8000); }
      };
    }
  };
  $("#cfg-node").onchange = (e) => { C.node = e.target.value; C.editing = null; load(); };
  $("#cfg-cat").onchange = (e) => { C.category = e.target.value; draw(); };
  $("#cfg-q").oninput = (e) => { C.q = e.target.value; draw(); };
  $("#cfg-diff").onchange = (e) => { C.differs = e.target.checked; draw(); };
  $("#cfg-refresh").onclick = load;
  if ($("#cfg-rewrite")) $("#cfg-rewrite").onclick = async () => {
    const addr = C.data?.node.addr || "";
    const m = modal({
      title: "Rewrite configuration file",
      body: `<p>Save the running configuration (including changes made here) to the configuration file so it survives a restart.</p>
        <label class="small muted">Nodes</label><select id="rw-scope"><option value="${esc(C.node)}">This node (${esc(addr)})</option><option value="all">All nodes</option></select>`,
      foot: `<button data-close2>Cancel</button><button class="primary" id="rw-go">Rewrite</button>`,
    });
    m.el.querySelector("[data-close2]").onclick = m.close;
    $("#rw-go", m.el).onclick = async () => {
      try {
        const r = await api("POST", `/api/clusters/${S.view.id}/config/rewrite`, { node: $("#rw-scope", m.el).value });
        m.close();
        const bad = r.results.filter((x) => !x.ok);
        if (bad.length) toast(`Rewrite failed on ${bad.map((x) => `${x.node}: ${x.error}`).join("; ")}`, "error", 9000);
        else toast(`Configuration file rewritten on ${r.results.length} node${r.results.length === 1 ? "" : "s"}`, "ok");
      } catch (err) { toast(err.message, "error"); }
    };
  };
  load();
}

function cfgRow(i, canEdit, editing) {
  const name = `<td class="cfg-name"><span class="mono">${esc(i.name)}</span>${i.differs ? `<button class="ghost cfg-star" data-diff title="Differs across nodes: show values">*</button>` : ""}
      ${i.help ? `<div class="cfg-desc">${esc(i.help)}</div>` : ""}</td>`;
  const roleOf = (a) => S.cluster?.nodes.find((n) => n.addr === a)?.role?.[0]?.toUpperCase() || "";
  const diffs = i.values ? `<div class="cfg-values hidden">${Object.entries(i.values).sort(([a], [b]) => a.localeCompare(b)).map(([a, v]) => `<div><span class="mono muted">${esc(a)}</span><span class="small muted">${roleOf(a)}</span><span class="mono">${esc(v === "" ? '""' : v)}</span></div>`).join("")}</div>` : "";
  if (editing) {
    return `<tr class="cfg-row editing">${name}<td colspan="2"><form id="cfg-form" class="row" autocomplete="off">
      <input type="text" id="cfg-val" class="mono grow" style="width:auto;min-width:160px" value="${esc(i.value)}" spellcheck="false">
      <select id="cfg-scope" style="width:auto" title="Where to apply"><option value="${esc(S.view.cfg.node)}">This node</option><option value="masters">All masters</option><option value="all">All nodes</option></select>
      <button class="primary sm" type="submit">Save</button><button class="sm" type="button" data-cancel>Cancel</button></form>${diffs}</td></tr>`;
  }
  const val = i.secret ? `<span class="muted">${esc(i.value)} · hidden</span>` : i.value === "" ? `<span class="muted">—</span>` : `<span class="mono">${esc(i.value)}</span>`;
  const action = canEdit && i.editable ? `<button class="ghost sm" data-edit="${esc(i.name)}" title="Edit">✎</button>`
    : `<span class="muted small" title="${i.secret ? "Secrets can't be viewed or changed here" : "Can't be changed while Redis is running"}">${i.secret ? "🔒" : canEdit ? "read-only" : ""}</span>`;
  return `<tr class="cfg-row ${i.editable ? "" : "ro"}">${name}<td class="cfg-value">${val}${diffs}</td><td class="cfg-act">${action}</td></tr>`;
}

// ---------------------------------------------------------------- CLI console
const CON = { history: JSON.parse(sessionStorage.getItem("rcm-con-hist") || "[]"), pos: -1, target: "auto", out: [] };

function consoleTargetOptions(st) {
  const nodes = [...st.nodes].sort((a, b) => (a.role === b.role ? a.addr.localeCompare(b.addr) : a.role === "master" ? -1 : 1));
  return `<option value="auto">Auto (route by key)</option><option value="masters">All masters</option><option value="all">All nodes</option>
    <optgroup label="Single node">${nodes.map((n) => `<option value="${esc(n.id)}">${esc(n.addr)} (${n.role})</option>`).join("")}</optgroup>`;
}
function refreshConsoleTargets(st) {
  const sel = $("#con-target");
  if (!sel || sel.dataset.n === String(st.nodes.map((n) => n.id + n.role).join())) return;
  sel.dataset.n = st.nodes.map((n) => n.id + n.role).join();
  sel.innerHTML = consoleTargetOptions(st);
  sel.value = [...sel.options].some((o) => o.value === CON.target) ? CON.target : "auto";
}

function consoleTab(el, st) {
  el.innerHTML = `<div class="card console">
    <div class="row mb">
      <label class="small muted" for="con-target">Run on</label>
      <select id="con-target" style="width:auto"></select>
      <span class="grow"></span>
      <button class="sm ghost" id="con-help">Help</button>
      <button class="sm ghost" id="con-clear">Clear</button>
    </div>
    <pre class="con-out" id="con-out" tabindex="0"></pre>
    <form class="con-in" id="con-form" autocomplete="off">
      <span class="mono prompt">${esc(S.clusters.find((c) => c.id === S.view.id)?.name || "redis")}&gt;</span>
      <input type="text" id="con-cmd" class="mono" spellcheck="false" placeholder="e.g. GET user:1 · CLUSTER INFO · DBSIZE" maxlength="65536">
      <button class="primary sm" type="submit">Run</button>
    </form>
    <div class="small muted mt">Commands run with the cluster's stored credentials. Keyed commands go to the master that owns the key's slot.
      Blocking and streaming commands (MONITOR, SUBSCRIBE, BLPOP…) are not available${can("admin") ? "; destructive ones ask for confirmation" : "; destructive ones (FLUSHALL, CONFIG SET, KEYS…) need an administrator"}. Every command is recorded in the audit log (name and key only).</div>
  </div>`;
  refreshConsoleTargets(st);
  const out = $("#con-out"), input = $("#con-cmd"), sel = $("#con-target");
  const print = (html) => { CON.out.push(html); if (CON.out.length > 400) CON.out.shift(); out.insertAdjacentHTML("beforeend", html); out.scrollTop = out.scrollHeight; };
  out.innerHTML = CON.out.join("") || `<span class="muted">Connected to ${esc(S.clusters.find((c) => c.id === S.view.id)?.name)} — type HELP for tips.\n</span>`;
  out.scrollTop = out.scrollHeight;
  sel.value = CON.target;
  sel.onchange = () => (CON.target = sel.value);
  $("#con-clear").onclick = () => { CON.out = []; out.innerHTML = ""; input.focus(); };
  const help = () => print(`<span class="muted">Tips:
  • Type any Redis command: GET key, HGETALL key, TTL key, SCAN 0 MATCH user:* COUNT 100, INFO memory
  • Quote arguments with spaces: SET greeting "hello world"   (\\n, \\t and \\xNN escapes work inside "…")
  • "Run on" sends a command to all masters (e.g. DBSIZE, SCAN) or to one node (e.g. INFO replication)
  • ↑ / ↓ recall earlier commands; Ctrl+L clears the screen
</span>`);
  $("#con-help").onclick = help;
  out.onclick = () => { if (!getSelection().toString()) input.focus(); };
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      if (!CON.history.length) return;
      e.preventDefault();
      CON.pos = Math.max(-1, Math.min(CON.history.length - 1, CON.pos + (e.key === "ArrowUp" ? 1 : -1)));
      input.value = CON.pos < 0 ? "" : CON.history[CON.history.length - 1 - CON.pos];
    } else if (e.key === "l" && e.ctrlKey) { e.preventDefault(); $("#con-clear").click(); }
  });
  $("#con-form").onsubmit = async (e) => {
    e.preventDefault();
    const cmd = input.value.trim();
    if (!cmd) return;
    if (CON.history[CON.history.length - 1] !== cmd) { CON.history.push(cmd); if (CON.history.length > 200) CON.history.shift(); }
    sessionStorage.setItem("rcm-con-hist", JSON.stringify(CON.history));
    CON.pos = -1; input.value = "";
    print(`<span class="con-cmd">${esc(sel.selectedOptions[0]?.text.replace(/ \(.*/, "") || "")}&gt; ${esc(cmd)}</span>\n`);
    if (/^(help|\?)$/i.test(cmd)) return help();
    if (/^(clear|cls)$/i.test(cmd)) return $("#con-clear").click();
    input.disabled = true;
    const send = (confirm) => api("POST", `/api/clusters/${S.view.id}/console`, { command: cmd, target: sel.value, confirm });
    try {
      let r;
      try { r = await send(false); }
      catch (err) {
        if (err.status !== 409) throw err;
        const ok = await confirmBox("Confirm command", `<p>${esc(err.message)}</p><pre class="raw">${esc(cmd)}</pre><p class="small muted">Target: ${esc(sel.selectedOptions[0]?.text || sel.value)}</p>`, "Run command", true);
        if (!ok) { print(`<span class="muted">(cancelled)</span>\n`); return; }
        r = await send(true);
      }
      const multi = r.results.length > 1;
      for (const x of r.results) {
        if (multi) print(`<span class="con-node">── ${esc(x.node)} (${esc(x.role || "?")}) · ${x.ms} ms</span>\n`);
        print(`<span class="${x.error ? "con-err" : ""}">${esc(x.output)}</span>\n`);
      }
      if (!multi && r.results[0]) print(`<span class="con-meta">${esc(r.results[0].node)} · ${r.results[0].ms} ms</span>\n`);
    } catch (err) {
      print(`<span class="con-err">(error) ${esc(err.message)}</span>\n`);
    } finally {
      input.disabled = false; input.focus();
    }
  };
  input.focus();
}

// ---------------------------------------------------------------- data explorer
const TYPE_COLORS = { string: "info", hash: "ok", list: "warn", set: "master", zset: "error", stream: "neutral" };
const typeBadge = (t) => `<span class="badge ${TYPE_COLORS[t] || "neutral"} ktype">${esc(t)}</span>`;
const ttlText = (ms) => (ms == null ? "" : ms < 0 ? (ms === -1 ? "no expiry" : "–") : fmt.dur(ms / 1000));
const kval = (v) => `<span class="${v.binary ? "bin" : ""}">${esc(v.text)}</span>`;

function explorerTab(el) {
  const X = (S.view.ex ||= { pattern: "*", type: "", keys: [], cursor: null, selected: null, scanned: false });
  el.innerHTML = `<div class="explorer">
    <div class="card ex-list">
      <form class="row" id="ex-form">
        <input type="text" id="ex-pattern" class="mono grow" style="width:auto" placeholder="Pattern, e.g. user:*  (or an exact key)" value="${esc(X.pattern)}">
        <select id="ex-type" style="width:auto"><option value="">All types</option>${["string", "hash", "list", "set", "zset", "stream"].map((t) => `<option ${X.type === t ? "selected" : ""}>${t}</option>`).join("")}</select>
        <button class="primary sm" type="submit">Scan</button>
      </form>
      <div class="small muted" id="ex-count"></div>
      <div class="ex-keys" id="ex-keys"></div>
      <div class="row"><button class="sm" id="ex-more" hidden>Load more</button><span class="small muted grow right" id="ex-status"></span></div>
    </div>
    <div class="card ex-detail" id="ex-detail"><div class="muted">Select a key to view its value.</div></div>
  </div>`;
  const keysEl = $("#ex-keys");
  const drawKeys = () => {
    $("#ex-count").textContent = X.scanned ? `${fmt.num(X.keys.length)} key${X.keys.length === 1 ? "" : "s"} loaded${X.cursor ? " (more available)" : ""}` : "";
    keysEl.innerHTML = X.keys.length ? X.keys.map((k) => `<button class="ex-key ${X.selected === k.k ? "on" : ""}" data-k="${esc(k.k)}">${typeBadge(k.type)}<span class="mono kname">${kval(k.key)}</span><span class="small muted nowrap">${esc(ttlText(k.ttl_ms))}</span></button>`).join("")
      : X.scanned ? `<div class="muted small" style="padding:12px 4px">No matching keys.</div>` : "";
    $("#ex-more").hidden = !X.cursor;
    $$(".ex-key", keysEl).forEach((b) => (b.onclick = () => { X.selected = b.dataset.k; $$(".ex-key", keysEl).forEach((x) => x.classList.toggle("on", x === b)); showKey(b.dataset.k); }));
  };
  const scan = async (more) => {
    X.pattern = $("#ex-pattern").value.trim() || "*";
    X.type = $("#ex-type").value;
    if (!more) { X.keys = []; X.cursor = null; }
    $("#ex-status").textContent = "Scanning…";
    try {
      const q = new URLSearchParams({ pattern: X.pattern, count: "200", ...(X.type ? { type: X.type } : {}), ...(more && X.cursor ? { cursor: X.cursor } : {}) });
      const r = await api("GET", `/api/clusters/${S.view.id}/keys?${q}`);
      const seen = new Set(X.keys.map((k) => k.k));
      X.keys.push(...r.keys.filter((k) => !seen.has(k.k)));
      X.cursor = r.cursor; X.scanned = true;
      $("#ex-status").textContent = r.exact ? "exact key lookup" : `scanned ${r.scanned_nodes} master${r.scanned_nodes === 1 ? "" : "s"}`;
      drawKeys();
    } catch (err) { $("#ex-status").textContent = ""; toast(err.message, "error"); }
  };
  $("#ex-form").onsubmit = (e) => { e.preventDefault(); scan(false); };
  $("#ex-more").onclick = () => scan(true);
  drawKeys();
  if (X.selected) showKey(X.selected); else if (!X.scanned) scan(false);
}

function prettyValue(v) {
  if (!v.binary) {
    const t = v.text.trim();
    if ((t.startsWith("{") && t.endsWith("}")) || (t.startsWith("[") && t.endsWith("]"))) {
      try { return { html: esc(JSON.stringify(JSON.parse(t), null, 2)), json: true }; } catch { /* not JSON */ }
    }
  }
  return { html: kval(v), json: false };
}

async function showKey(k) {
  const el = $("#ex-detail");
  if (!el) return;
  el.innerHTML = `<div class="muted">Loading…</div>`;
  let d;
  try { d = await api("GET", `/api/clusters/${S.view.id}/keys/${encodeURIComponent(k)}`); }
  catch (err) { el.innerHTML = `<div class="error-box">${esc(err.message)}</div>`; return; }
  if (S.view.ex?.selected !== k) return;
  if (!d.exists) { el.innerHTML = `<div class="mono">${kval(d.key)}</div><div class="muted mt">This key no longer exists (deleted or expired).</div>`; return; }
  const more = d.truncated ? `<div class="small muted mt">Showing ${fmt.num(Array.isArray(d.value) ? d.value.length : 65536)}${Array.isArray(d.value) ? "" : " bytes"} of ${fmt.num(d.length)}. Use the CLI console for the rest.</div>` : "";
  const tbl = (head, rows) => `<div class="table-wrap ex-val"><table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
  let body = "";
  if (d.type === "string") { const p = prettyValue(d.value); body = `<pre class="raw ex-str">${p.html}</pre>${p.json ? `<div class="small muted">Formatted as JSON</div>` : ""}`; }
  else if (d.type === "hash") body = tbl(["Field", "Value"], d.value.map((r) => `<tr><td class="mono">${kval(r.field)}</td><td class="mono">${kval(r.value)}</td></tr>`));
  else if (d.type === "list") body = tbl(["#", "Element"], d.value.map((v, i) => `<tr><td class="muted">${i}</td><td class="mono">${kval(v)}</td></tr>`));
  else if (d.type === "set") body = tbl(["Member"], d.value.map((v) => `<tr><td class="mono">${kval(v)}</td></tr>`));
  else if (d.type === "zset") body = tbl(["Score", "Member"], d.value.map((r) => `<tr><td class="mono right">${esc(r.score)}</td><td class="mono">${kval(r.member)}</td></tr>`));
  else if (d.type === "stream") body = tbl(["Entry ID", "Fields"], d.value.map((e) => `<tr><td class="mono nowrap">${esc(e.id)}</td><td class="mono">${e.fields.map((f) => `<b>${kval(f.field)}</b>: ${kval(f.value)}`).join("<br>")}</td></tr>`));
  else body = d.value ? `<pre class="raw">${kval(d.value)}</pre>` : `<div class="muted">No viewer for type ${esc(d.type)}. Use the CLI console.</div>`;
  el.innerHTML = `<div class="row ex-head">${typeBadge(d.type)}<h2 class="mono grow kname" style="margin:0">${kval(d.key)}</h2>
      <button class="sm" id="ex-refresh">Refresh</button>${can("operator") ? `<button class="sm danger" id="ex-del">Delete</button>` : ""}</div>
    <div class="ex-meta small">
      <span><b>TTL</b> ${esc(ttlText(d.ttl_ms) || "–")}</span>
      ${d.length != null ? `<span><b>${d.type === "string" ? "Length" : "Items"}</b> ${fmt.num(d.length)}</span>` : ""}
      <span><b>Memory</b> ${fmt.bytes(d.memory)}</span>
      <span><b>Encoding</b> ${esc(d.encoding || "–")}</span>
      <span><b>Slot</b> ${d.slot}</span>
      <span><b>Node</b> <span class="mono">${esc(d.node)}</span></span>
    </div>
    ${body}${more}`;
  $("#ex-refresh").onclick = () => showKey(k);
  if ($("#ex-del")) $("#ex-del").onclick = async () => {
    if (!(await confirmBox("Delete key", `Permanently delete <b class="mono">${kval(d.key)}</b> from the cluster? This cannot be undone.`, "Delete key", true))) return;
    try {
      await api("DELETE", `/api/clusters/${S.view.id}/keys/${encodeURIComponent(k)}`);
      toast("Key deleted", "ok");
      const X = S.view.ex; X.keys = X.keys.filter((x) => x.k !== k); X.selected = null;
      $$(`.ex-key`).forEach((b) => { if (b.dataset.k === k) b.remove(); });
      el.innerHTML = `<div class="muted">Key deleted.</div>`;
    } catch (err) { toast(err.message, "error"); }
  };
}

// ---------------------------------------------------------------- users
async function renderUsers() {
  await loadClusters();
  shell(`<div class="page-head"><div class="grow"><h1>Users</h1><div class="sub">Passwords are hashed with Argon2id. Roles: <b>viewer</b> (read-only), <b>operator</b> (add clusters, failover), <b>admin</b> (everything incl. users).</div></div>
    <button class="primary" id="addu">＋ Add user</button></div><div class="card"><div id="ulist" class="table-wrap"></div></div>`, "users");
  $("#addu").onclick = () => userForm();
  drawUsers();
}
async function drawUsers() {
  const users = await api("GET", "/api/users");
  const status = (u) => !u.is_active ? '<span class="badge neutral">disabled</span>'
    : u.invite_expired ? '<span class="badge error" title="The invitation link expired">invite expired</span>'
    : u.invite_pending ? `<span class="badge warn" title="Expires ${esc(fmt.date(u.invite_expires))}">invited</span>`
    : '<span class="badge ok">active</span>';
  $("#ulist").innerHTML = `<table class="rtable"><thead><tr><th>User</th><th>Email</th><th>Role</th><th>Status</th><th>Created</th><th>Last login</th><th></th></tr></thead><tbody>
    ${users.map((u) => `<tr data-id="${u.id}">
      <td><b>${esc(u.username)}</b>${u.id === S.me.id ? ' <span class="badge info">you</span>' : ""}${u.must_change_password ? ' <span class="badge warn" title="Must change password at next login">pw change</span>' : ""}</td>
      <td>${u.email ? `<span class="small">${esc(u.email)}</span>` : '<span class="muted small">—</span>'}</td>
      <td><select data-role ${u.id === S.me.id ? "disabled" : ""}>${["viewer", "operator", "admin"].map((r) => `<option ${r === u.role ? "selected" : ""}>${r}</option>`).join("")}</select></td>
      <td>${status(u)}</td>
      <td class="nowrap">${fmt.day(u.created_at)}</td><td class="nowrap">${fmt.day(u.last_login)}</td>
      <td class="right"><div class="actions">
        ${u.invite_pending && u.last_login == null && u.email && u.is_active ? `<button class="sm" data-invite>Resend invite</button>` : ""}
        <button class="sm" data-edit>Edit</button>
        <button class="sm" data-reset>Reset password</button>
        ${u.id === S.me.id ? "" : `<button class="sm" data-toggle>${u.is_active ? "Disable" : "Enable"}</button><button class="sm danger" data-del>Delete</button>`}
      </div></td></tr>`).join("")}</tbody></table>`;
  $$("#ulist tr[data-id]").forEach((tr) => {
    const id = +tr.dataset.id, u = users.find((x) => x.id === id);
    const act = async (body, msg) => { try { await api("PATCH", `/api/users/${id}`, body); toast(msg, "ok"); } catch (e) { toast(e.message, "error"); } drawUsers(); };
    const sel = $("[data-role]", tr);
    sel.onchange = () => act({ role: sel.value }, `${u.username} is now ${sel.value}`);
    const tg = $("[data-toggle]", tr);
    if (tg) tg.onclick = () => act({ is_active: !u.is_active }, `${u.username} ${u.is_active ? "disabled" : "enabled"}`);
    $("[data-reset]", tr).onclick = () => resetPasswordForm(u);
    $("[data-edit]", tr).onclick = () => editUserForm(u);
    const inv = $("[data-invite]", tr);
    if (inv) inv.onclick = async () => {
      if (!(await confirmBox("Resend invitation", `Send a new invitation to <b>${esc(u.email)}</b>? The previous link stops working.`, "Send"))) return;
      inv.disabled = true;
      try { await api("POST", `/api/users/${id}/invite`); toast(`Email sent to ${u.email}`, "ok"); } catch (e) { toast(e.message, "error", 9000); }
      drawUsers();
    };
    const del = $("[data-del]", tr);
    if (del) del.onclick = async () => {
      if (!(await confirmBox("Delete user", `Permanently delete <b>${esc(u.username)}</b>?`, "Delete", true))) return;
      try { await api("DELETE", `/api/users/${id}`); toast("User deleted", "ok"); } catch (e) { toast(e.message, "error"); }
      drawUsers();
    };
  });
}
function editUserForm(u) {
  const m = modal({
    title: `Edit user — ${esc(u.username)}`,
    body: `<form id="ef"><label>Username</label><input type="text" id="eu" value="${esc(u.username)}" required pattern="[A-Za-z0-9_.@\\-]+" minlength="2" maxlength="64" autocomplete="off">
      <div class="help">Used to sign in. Audit log entries keep the old name.</div>
      <label>Email</label><input type="email" id="em" value="${esc(u.email || "")}" maxlength="254" placeholder="name@example.com">
      <div class="help">Where invitations and password reset links are sent.</div><div id="eerr"></div>
      <button type="submit" hidden></button></form>`,
    foot: `<button data-no>Cancel</button><button class="primary" data-ok>Save</button>`,
  });
  m.el.querySelector("[data-no]").onclick = () => m.close();
  const save = async () => {
    if (!$("#ef", m.el).reportValidity()) return;
    const body = {}, name = $("#eu", m.el).value.trim(), email = $("#em", m.el).value.trim();
    if (name !== u.username) body.username = name;
    if (email !== (u.email || "")) body.email = email;
    if (!Object.keys(body).length) return m.close();
    try {
      await api("PATCH", `/api/users/${u.id}`, body);
      m.close(); toast("User updated", "ok");
      if (u.id === S.me.id) { S.me = await api("GET", "/api/me"); return renderUsers(); }
      drawUsers();
    } catch (e) { $("#eerr", m.el).innerHTML = `<div class="error-box">${esc(e.message)}</div>`; }
  };
  m.el.querySelector("[data-ok]").onclick = save;
  $("#ef", m.el).onsubmit = (e) => { e.preventDefault(); save(); };
}

async function resetPasswordForm(u) {
  let mail = { configured: false };
  try { mail = await api("GET", "/api/admin/email"); } catch { /* not fatal */ }
  const canEmail = mail.configured && u.email && u.is_active;
  const why = !mail.configured ? `Set up <a href="#/email">email delivery</a> to send reset links.`
    : !u.email ? "Add an email address (Edit) to send a reset link." : !u.is_active ? "Enable the user first." : "";
  const m = modal({
    title: `Reset password — ${esc(u.username)}`,
    body: `<div class="seg" id="rmode"><button type="button" data-m="email" ${canEmail ? "" : "disabled"}>✉️ Email a reset link</button><button type="button" data-m="set">🔑 Set a temporary password</button></div>
      ${why ? `<div class="help">${why}</div>` : ""}
      <div id="remail" class="info-box mt">A link to choose a new password is sent to <b>${esc(u.email || "")}</b>. It works once and expires after ${esc(mail.invite_hours || 72)} hours. The current password keeps working until the link is used.</div>
      <form id="rf" class="hidden">${passwordFields("u")}
      <label class="inline"><input type="checkbox" id="umc" checked> Require password change at next login</label>
      <div class="help">Setting a password signs ${esc(u.username)} out everywhere.</div></form>
      <div id="uerr"></div>`,
    foot: `<button data-no>Cancel</button><button class="primary" data-ok></button>`,
  });
  wireStrength("u");
  let mode;
  const setMode = (md) => {
    mode = md;
    $$("#rmode button", m.el).forEach((b) => b.classList.toggle("on", b.dataset.m === md));
    $("#remail", m.el).classList.toggle("hidden", md !== "email");
    $("#rf", m.el).classList.toggle("hidden", md !== "set");
    m.el.querySelector("[data-ok]").textContent = md === "email" ? "Send reset link" : "Set password";
  };
  $$("#rmode button", m.el).forEach((b) => (b.onclick = () => { if (!b.disabled) setMode(b.dataset.m); }));
  setMode(canEmail ? "email" : "set");
  m.el.querySelector("[data-no]").onclick = () => m.close();
  m.el.querySelector("[data-ok]").onclick = async () => {
    const btn = m.el.querySelector("[data-ok]");
    if (mode === "set") {
      if (!$("#rf", m.el).reportValidity()) return;
      if ($("#unp", m.el).value !== $("#unp2", m.el).value) { $("#uerr", m.el).innerHTML = `<div class="error-box">Passwords do not match</div>`; return; }
    }
    btn.disabled = true;
    try {
      if (mode === "email") await api("POST", `/api/users/${u.id}/invite`);
      else await api("PATCH", `/api/users/${u.id}`, { password: $("#unp", m.el).value, must_change_password: $("#umc", m.el).checked });
      m.close(); toast(mode === "email" ? `Reset link sent to ${u.email}` : "Password set", "ok"); drawUsers();
    } catch (e) { $("#uerr", m.el).innerHTML = `<div class="error-box">${esc(e.message)}</div>`; btn.disabled = false; }
  };
}

async function userForm(u) {
  let mail = { configured: false };
  if (!u) { try { mail = await api("GET", "/api/admin/email"); } catch { /* not fatal */ } }
  const m = modal({
    title: u ? `Set password — ${esc(u.username)}` : "Add user",
    body: `<form id="uf">${u ? "" : `<label>Username</label><input type="text" id="un" required pattern="[A-Za-z0-9_.@\\-]+" maxlength="64" autocomplete="off">
      <label>Email</label><input type="email" id="ue" maxlength="254" placeholder="name@example.com" autocomplete="off">
      <label>Role</label><select id="ur"><option>viewer</option><option>operator</option><option>admin</option></select>
      <div class="seg mt" id="umode"><button type="button" data-m="invite" class="${mail.configured ? "on" : ""}" ${mail.configured ? "" : "disabled"}>✉️ Email an invitation</button><button type="button" data-m="password" class="${mail.configured ? "" : "on"}">🔑 Set a password now</button></div>
      <div class="help">${mail.configured ? "" : `Invitations need <a href="#/email">email delivery</a> to be set up first.`}</div>`}
      <div id="upw">${passwordFields("u")}
      <label class="inline"><input type="checkbox" id="umc" checked> Require password change at next login</label></div>
      <div id="uinv" class="info-box hidden">The user gets an email with a link to choose their own password. The link works once and expires after ${esc(mail.invite_hours || 72)} hours.</div>
      <div id="uerr"></div></form>`,
    foot: `<button data-no>Cancel</button><button class="primary" data-ok>${u ? "Set password" : "Create user"}</button>`,
  });
  wireStrength("u");
  let mode = u || !mail.configured ? "password" : "invite";
  const setMode = (md) => {
    mode = md;
    $$("#umode button", m.el).forEach((b) => b.classList.toggle("on", b.dataset.m === md));
    $("#upw", m.el).classList.toggle("hidden", md === "invite");
    $("#uinv", m.el).classList.toggle("hidden", md !== "invite");
    $$("#upw input[type=password]", m.el).forEach((i) => (i.required = md !== "invite"));
    if ($("#ue", m.el)) $("#ue", m.el).required = md === "invite";
    m.el.querySelector("[data-ok]").textContent = u ? "Set password" : md === "invite" ? "Create and send invitation" : "Create user";
  };
  $$("#umode button", m.el).forEach((b) => (b.onclick = () => { if (!b.disabled) setMode(b.dataset.m); }));
  setMode(mode);
  m.el.querySelector("[data-no]").onclick = () => m.close();
  m.el.querySelector("[data-ok]").onclick = async () => {
    const f = $("#uf", m.el);
    if (!f.reportValidity()) return;
    if (mode === "password" && $("#unp", m.el).value !== $("#unp2", m.el).value) { $("#uerr", m.el).innerHTML = `<div class="error-box">Passwords do not match</div>`; return; }
    const btn = m.el.querySelector("[data-ok]"); btn.disabled = true;
    try {
      if (u) await api("PATCH", `/api/users/${u.id}`, { password: $("#unp", m.el).value, must_change_password: $("#umc", m.el).checked });
      else await api("POST", "/api/users", { username: $("#un", m.el).value.trim(), email: $("#ue", m.el).value.trim() || null, role: $("#ur", m.el).value,
        ...(mode === "invite" ? { send_invite: true } : { password: $("#unp", m.el).value, must_change_password: $("#umc", m.el).checked }) });
      m.close(); toast(u ? "Password set" : mode === "invite" ? `Invitation sent to ${$("#ue", m.el).value.trim()}` : "User created", "ok"); drawUsers();
    } catch (e) { $("#uerr", m.el).innerHTML = `<div class="error-box">${esc(e.message)}</div>`; btn.disabled = false; }
  };
}

// ---------------------------------------------------------------- audit
async function renderAudit() {
  await loadClusters();
  shell(`<div class="page-head"><div class="grow"><h1>Audit log</h1><div class="sub">Sign-ins, user changes, cluster changes and failovers.</div></div></div>
    <div class="card"><div class="table-wrap" id="alist">Loading…</div></div>`, "audit");
  const rows = await api("GET", "/api/audit?limit=500");
  $("#alist").innerHTML = `<table class="rtable"><thead><tr><th>Time</th><th>User</th><th>Action</th><th>Detail</th><th>IP</th></tr></thead><tbody>
    ${rows.map((r) => `<tr><td class="nowrap">${fmt.date(r.ts)}</td><td>${esc(r.username)}</td>
      <td><span class="badge ${r.action.includes("fail") ? "error" : r.action === "failover" ? "warn" : "neutral"}">${esc(r.action)}</span></td>
      <td>${esc(r.detail)}</td><td class="mono small">${esc(r.ip)}</td></tr>`).join("")}</tbody></table>`;
}

// ---------------------------------------------------------------- certificates (HTTPS for this UI)
function readFileAs(file, how) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(how === "b64" ? String(r.result).split(",")[1] : r.result);
    r.onerror = () => reject(new Error("Could not read the file"));
    how === "b64" ? r.readAsDataURL(file) : r.readAsText(file);
  });
}
function downloadText(name, text) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "application/x-pem-file" }));
  a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function certDetails(info) {
  const days = info.days_left;
  const exp = days < 0 ? `<span class="badge error">expired</span>` : days <= 14 ? `<span class="badge error">${days} days left</span>`
    : days <= 30 ? `<span class="badge warn">${days} days left</span>` : `<span class="badge ok">${days} days left</span>`;
  const rows = [
    ["Subject", `<span class="mono">${esc(info.subject)}</span>`],
    ["Host names", info.names.length ? info.names.map((n) => `<span class="badge neutral mono">${esc(n)}</span>`).join(" ") : `<span class="muted">none (browsers will reject it)</span>`],
    ["Issuer", `<span class="mono">${esc(info.issuer)}</span>${info.self_signed ? ` <span class="badge warn">self-signed</span>` : ""}`],
    ["Valid", `${fmt.date(info.not_before)} → ${fmt.date(info.not_after)} ${exp}`],
    ["Key", esc(info.key)],
    ["Chain", info.chain.length ? info.chain.map((c) => `<div class="mono small">↳ ${esc(c.subject)}</div>`).join("") : `<span class="muted">leaf only</span>`],
    ["SHA-256", `<span class="mono small" style="overflow-wrap:anywhere">${esc(info.sha256.match(/../g).join(":").toUpperCase())}</span>`],
  ];
  return `<table class="kv cert-kv"><tbody>${rows.map(([k, v]) => `<tr><td>${k}</td><td>${v}</td></tr>`).join("")}</tbody></table>`;
}

async function renderCertificates() {
  await loadClusters();
  shell(`<div class="page-head"><div class="grow"><h1>Certificates</h1>
      <div class="sub">The TLS certificate this web UI uses for HTTPS. Changes take effect immediately, without a restart.</div></div></div>
    <div class="grid g2" style="align-items:start">
      <div class="card" id="cert-status">Loading…</div>
      <div class="card" id="cert-install"></div>
    </div>`, "certs");
  const st = await api("GET", "/api/admin/certificate");
  drawCertStatus(st);
  drawCertInstall(st);
}

function drawCertStatus(st) {
  const rt = st.runtime, el = $("#cert-status");
  const httpsUrl = `https://${location.hostname}${rt.https_public_port === 443 ? "" : ":" + (rt.https_public_port || 8443)}/`;
  const onHttps = location.protocol === "https:";
  let banner;
  if (!rt.managed) banner = `<div class="warn-box">This server was started without its HTTPS launcher (<span class="mono">python -m app.serve</span>), so certificates are stored but not served. The Docker image uses the launcher.</div>`;
  else if (rt.https_running) banner = `<div class="ok-box">🔒 HTTPS is on: <a href="${esc(httpsUrl)}">${esc(httpsUrl)}</a> (container port ${rt.https_port})${onHttps ? " — you are using it now." : ""}</div>`;
  else banner = `<div class="info-box">HTTPS is off. Install a certificate to serve this UI over HTTPS on port ${rt.https_public_port || 8443}.</div>`;
  el.innerHTML = `<h2>Current certificate</h2>${banner}
    ${st.installed ? `${certDetails(st.info)}
      <div class="small muted mt">Installed from: ${esc(st.source || "–")}</div>
      <div class="cert-redirect mt">
        <label class="row" style="gap:8px"><input type="checkbox" id="cert-redir" ${st.redirect_http ? "checked" : ""} ${!rt.https_running || (!onHttps && !st.redirect_http) ? "disabled" : ""}>
          <b>Redirect HTTP to HTTPS</b></label>
        <div class="small muted">${onHttps || st.redirect_http ? "Visitors using the plain HTTP address are sent to HTTPS. The container health check (<span class=\"mono\">/healthz</span>) stays on HTTP."
          : `To turn this on, first open this page over HTTPS (<a href="${esc(httpsUrl)}#/certificates">${esc(httpsUrl)}</a>) so you know it works for you.`}</div>
      </div>
      <div class="row mt"><button id="cert-dl">⬇ Download certificate</button><span class="grow"></span><button class="danger" id="cert-del">Remove</button></div>`
    : `<div class="muted">No certificate installed.</div>`}`;
  if (!st.installed) return;
  $("#cert-dl").onclick = () => downloadText(`${(st.info.common_name || "rcm").replace(/[^\w.-]+/g, "_")}.crt`, st.cert_pem);
  $("#cert-del").onclick = async () => {
    if (!(await confirmBox("Remove certificate", `Stop serving HTTPS and delete the stored certificate and private key?${location.protocol === "https:" ? "<br><br><b>You are connected over HTTPS: this page will stop working. Reconnect over HTTP.</b>" : ""}`, "Remove", true))) return;
    try { const r = await api("DELETE", "/api/admin/certificate"); toast("Certificate removed; HTTPS is off", "ok"); drawCertStatus(r); drawCertInstall(r); }
    catch (e) { toast(e.message, "error"); }
  };
  const redir = $("#cert-redir");
  redir.onchange = async () => {
    try { const r = await api("PATCH", "/api/admin/certificate", { redirect_http: redir.checked }); toast(redir.checked ? "HTTP now redirects to HTTPS" : "HTTP redirect turned off", "ok"); drawCertStatus(r); }
    catch (e) { redir.checked = !redir.checked; toast(e.message, "error", 8000); }
  };
}

function drawCertInstall(st) {
  const el = $("#cert-install");
  const mode = (S.certMode ||= "pem");
  el.innerHTML = `<h2>${st.installed ? "Replace certificate" : "Install a certificate"}</h2>
    <div class="seg mb" id="cert-mode">${[["pem", "Paste or upload PEM"], ["pfx", "PKCS#12 (.pfx / .p12)"], ["self", "Generate self-signed"]]
      .map(([k, l]) => `<button data-m="${k}" class="${mode === k ? "on" : ""}">${l}</button>`).join("")}</div>
    <form id="cert-form" autocomplete="off">
    ${mode === "pem" ? `
      <label>Certificate <span class="muted small">— server certificate first, then any intermediate certificates</span></label>
      <textarea id="c-cert" class="mono" rows="7" spellcheck="false" placeholder="-----BEGIN CERTIFICATE-----&#10;…&#10;-----END CERTIFICATE-----"></textarea>
      <div class="row small mb"><label class="filebtn">Load file…<input type="file" id="c-cert-f" accept=".pem,.crt,.cer,.txt" hidden></label></div>
      <label>Private key</label>
      <textarea id="c-key" class="mono" rows="5" spellcheck="false" placeholder="-----BEGIN PRIVATE KEY-----&#10;…&#10;-----END PRIVATE KEY-----"></textarea>
      <div class="row small mb"><label class="filebtn">Load file…<input type="file" id="c-key-f" accept=".pem,.key,.txt" hidden></label></div>
      <label>Key passphrase <span class="muted small">(only if the key is encrypted)</span></label>
      <input type="password" id="c-pass" autocomplete="new-password">`
    : mode === "pfx" ? `
      <label>PKCS#12 file</label><input type="file" id="c-pfx" accept=".pfx,.p12">
      <label class="mt">File password</label><input type="password" id="c-pass" autocomplete="new-password">`
    : `
      <label>Host names and IP addresses <span class="muted small">— one per line; the first becomes the common name</span></label>
      <textarea id="c-names" class="mono" rows="4" spellcheck="false">${esc([location.hostname, "localhost"].filter((v, i, a) => a.indexOf(v) === i).join("\n"))}</textarea>
      <label class="mt">Valid for (days)</label><input type="number" id="c-days" value="365" min="1" max="825">
      <div class="warn-box">Browsers show a warning for self-signed certificates until you trust them. Use a certificate from your CA for production.</div>`}
    <div id="cert-check"></div>
    <div class="row mt">${mode === "self" ? "" : `<button type="button" id="cert-validate">Check</button>`}<span class="grow"></span>
      <button class="primary" type="submit">${mode === "self" ? "Generate and install" : st.installed ? "Replace certificate" : "Install certificate"}</button></div>
    <div class="small muted mt">The private key is stored encrypted in the database and is never shown again.</div>
    </form>`;
  $$("#cert-mode button").forEach((b) => (b.onclick = () => { S.certMode = b.dataset.m; drawCertInstall(st); }));
  const loadInto = (input, target) => { if (input) input.onchange = async () => { if (input.files[0]) $(target).value = await readFileAs(input.files[0], "text"); }; };
  loadInto($("#c-cert-f"), "#c-cert");
  loadInto($("#c-key-f"), "#c-key");
  const payload = async (checkOnly) => {
    if (mode === "pfx") {
      const f = $("#c-pfx").files[0];
      if (!f) throw new Error("Choose a .pfx or .p12 file");
      return { pkcs12_b64: await readFileAs(f, "b64"), passphrase: $("#c-pass").value || null, check_only: checkOnly };
    }
    return { cert_pem: $("#c-cert").value, key_pem: $("#c-key").value, passphrase: $("#c-pass").value || null, check_only: checkOnly };
  };
  if ($("#cert-validate")) $("#cert-validate").onclick = async () => {
    try { const r = await api("PUT", "/api/admin/certificate", await payload(true)); $("#cert-check").innerHTML = `<div class="ok-box">✓ Certificate and key are valid and match.</div>${certDetails(r.info)}`; }
    catch (e) { $("#cert-check").innerHTML = `<div class="error-box">${esc(e.message)}</div>`; }
  };
  $("#cert-form").onsubmit = async (e) => {
    e.preventDefault();
    const btn = $("#cert-form button[type=submit]"); btn.disabled = true;
    try {
      const r = mode === "self"
        ? await api("POST", "/api/admin/certificate/self-signed", { names: $("#c-names").value.split(/[\s,]+/).filter(Boolean), days: +$("#c-days").value })
        : await api("PUT", "/api/admin/certificate", await payload(false));
      toast(r.runtime.https_running ? "Certificate installed: HTTPS is on" : "Certificate saved", "ok");
      drawCertStatus(r); drawCertInstall(r);
    } catch (err) { $("#cert-check").innerHTML = `<div class="error-box">${esc(err.message)}</div>`; }
    finally { btn.disabled = false; }
  };
}

// ---------------------------------------------------------------- email delivery (SMTP)
// ---------------------------------------------------------------- settings
async function renderSettings() {
  await loadClusters();
  shell(`<div class="page-head"><div class="grow"><h1>Settings</h1>
      <div class="sub">Settings that apply to the whole Redis Cluster Manager.</div></div></div>
    <div class="card settings-card" id="poll"><div class="muted">Loading…</div></div>`, "settings");
  const { poll } = await api("GET", "/api/admin/settings");
  const el = $("#poll");
  el.innerHTML = `<h2>Polling</h2>
    <p class="muted small">How often each cluster's nodes are asked for their health and statistics.
      Every ${poll.min}–${poll.max} seconds; the default is ${poll.default} s. Polling less often puts less load on the
      nodes, but problems show up later and the charts have fewer points.</p>
    ${poll.clusters.length ? `<table class="poll-table"><tbody>${poll.clusters.map((c) => `<tr data-id="${c.id}">
        <td class="name"><span class="dot ${esc((S.clusters.find((x) => x.id === c.id)?.summary || {}).health || "pending")}"></span>
          <a href="#/cluster/${c.id}">${esc(c.name)}</a> ${envBadge(c)}</td>
        <td><div class="stepper">
          <button type="button" class="sm" data-d="-1" aria-label="Poll ${esc(c.name)} more often">−</button>
          <input type="number" min="${poll.min}" max="${poll.max}" step="1" value="${c.seconds}" aria-label="Seconds between polls of ${esc(c.name)}">
          <span class="unit">s</span>
          <button type="button" class="sm" data-d="1" aria-label="Poll ${esc(c.name)} less often">+</button></div></td>
        <td class="state small muted">${c.custom ? "" : "default"}</td></tr>`).join("")}</tbody></table>`
      : `<div class="muted">No clusters yet.</div>`}`;
  const clamp = (v) => Math.min(poll.max, Math.max(poll.min, Math.round(v) || poll.min));
  for (const row of el.querySelectorAll("tr[data-id]")) {
    const id = +row.dataset.id, input = $("input", row), state = $(".state", row);
    const name = poll.clusters.find((c) => c.id === id).name;
    let saved = +input.value, timer = null, hold = null;
    const save = async () => {
      const seconds = clamp(input.value);
      input.value = seconds;
      if (seconds === saved) return;
      try {
        const r = await api("PUT", `/api/admin/settings/poll/${id}`, { seconds });
        saved = r.seconds;
        state.textContent = r.custom ? "saved" : "default";
        toast(`${name}: polled every ${r.seconds} s`);
      } catch (e) { toast(e.message, "error"); input.value = saved; }
    };
    const later = () => { clearTimeout(timer); timer = setTimeout(save, 600); };
    const step = (d) => { input.value = clamp(+input.value + d); state.textContent = ""; later(); };
    for (const b of row.querySelectorAll("button[data-d]")) {
      const d = +b.dataset.d;
      // Click steps once; holding the button down keeps stepping, faster after a moment.
      b.addEventListener("click", (e) => { if (e.detail === 0) step(d); });  // keyboard
      b.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        step(d);
        let n = 0;
        const again = () => { step(d * (n++ > 15 ? 5 : 1)); hold = setTimeout(again, n > 15 ? 60 : 110); };
        hold = setTimeout(again, 450);
      });
      for (const ev of ["pointerup", "pointerleave", "pointercancel"]) b.addEventListener(ev, () => clearTimeout(hold));
    }
    input.addEventListener("change", save);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); });
  }
}

async function renderEmail() {
  await loadClusters();
  shell(`<div class="page-head"><div class="grow"><h1>Email delivery</h1>
      <div class="sub">The SMTP server used to send user invitations and password links.</div></div><span id="mstate"></span></div>
    <div class="grid g2" style="align-items:start">
      <div class="card"><form id="mf" autocomplete="off"></form></div>
      <div class="card" id="mtest"></div>
    </div>`, "email");
  const cfg = await api("GET", "/api/admin/email");
  drawEmail(cfg);
}

function drawEmail(cfg) {
  $("#mstate").innerHTML = cfg.configured ? '<span class="badge ok">Enabled</span>' : cfg.enabled ? '<span class="badge warn">Incomplete</span>' : '<span class="badge neutral">Off</span>';
  const PORTS = { starttls: 587, tls: 465, none: 25 };
  $("#mf").innerHTML = `<h2>SMTP server</h2>
    <label class="inline"><input type="checkbox" id="m-en" ${cfg.enabled ? "checked" : ""}> <b>Send email from this server</b></label>
    <div class="grid" style="grid-template-columns:minmax(0,1fr) 110px;gap:10px">
      <div><label>Server</label><input type="text" id="m-host" value="${esc(cfg.host)}" placeholder="smtp.example.com"></div>
      <div><label>Port</label><input type="number" id="m-port" value="${esc(cfg.port)}" min="1" max="65535"></div>
    </div>
    <label>Connection security</label>
    <select id="m-sec"><option value="starttls">STARTTLS (usually port 587)</option><option value="tls">TLS / SSL (usually port 465)</option><option value="none">None (not recommended)</option></select>
    <label class="inline"><input type="checkbox" id="m-ver" ${cfg.verify_tls ? "checked" : ""}> Verify the server's certificate</label>
    <h3 class="mt">Sign-in <span class="muted small">(leave empty if the server does not need it)</span></h3>
    <label>Username</label><input type="text" id="m-user" value="${esc(cfg.username)}" autocomplete="off">
    <label>Password</label><input type="password" id="m-pass" autocomplete="new-password" placeholder="${cfg.password_set ? "•••••••• stored — leave empty to keep" : ""}">
    ${cfg.password_set ? `<label class="inline small"><input type="checkbox" id="m-clear"> Remove the stored password</label>` : ""}
    <h3 class="mt">Messages</h3>
    <div class="grid g2" style="gap:10px">
      <div><label>From address</label><input type="email" id="m-from" value="${esc(cfg.from_address)}" placeholder="redis-admin@example.com"></div>
      <div><label>From name</label><input type="text" id="m-name" value="${esc(cfg.from_name)}"></div>
    </div>
    <label>Web UI address used in links</label><input type="text" id="m-base" value="${esc(cfg.base_url)}" placeholder="${esc(location.origin)}">
    <div class="help">How people reach this UI, e.g. <span class="mono">https://redis-admin.example.com</span>. Empty: the address you are using when you send the email.</div>
    <label>Invitation links expire after (hours)</label><input type="number" id="m-hours" value="${esc(cfg.invite_hours)}" min="1" max="720" style="width:120px">
    <div id="merr"></div>
    <div class="row mt"><span class="grow"></span><button class="primary" type="submit">Save</button></div>`;
  $("#m-sec").value = cfg.security;
  $("#m-sec").onchange = () => { const p = $("#m-port"); if (Object.values(PORTS).includes(+p.value)) p.value = PORTS[$("#m-sec").value]; };
  $("#mf").onsubmit = async (e) => {
    e.preventDefault();
    const pass = $("#m-pass").value;
    const body = { enabled: $("#m-en").checked, host: $("#m-host").value.trim(), port: +$("#m-port").value, security: $("#m-sec").value,
      verify_tls: $("#m-ver").checked, username: $("#m-user").value.trim(), from_address: $("#m-from").value.trim(), from_name: $("#m-name").value.trim(),
      base_url: $("#m-base").value.trim(), invite_hours: +$("#m-hours").value,
      password: $("#m-clear")?.checked ? "" : pass ? pass : null };
    try { const r = await api("PUT", "/api/admin/email", body); toast("Email settings saved", "ok"); drawEmail(r); }
    catch (err) { $("#merr").innerHTML = `<div class="error-box">${esc(err.message)}</div>`; }
  };
  $("#mtest").innerHTML = `<h2>Send a test email</h2>
    <p class="muted small">Save your settings first. The test uses the saved settings.</p>
    <form id="mt"><label>Send to</label><input type="email" id="mt-to" value="${esc(S.me.email || "")}" required placeholder="you@example.com">
    <div id="mterr"></div>
    <div class="row mt"><span class="grow"></span><button type="submit" ${cfg.configured ? "" : "disabled"}>Send test email</button></div></form>
    ${cfg.configured ? "" : `<div class="help">Turn on email delivery and enter a server and sender address to send a test.</div>`}`;
  $("#mt").onsubmit = async (e) => {
    e.preventDefault();
    const btn = $("#mt button"); btn.disabled = true; $("#mterr").innerHTML = `<div class="muted small mt">Sending…</div>`;
    try { await api("POST", "/api/admin/email/test", { to: $("#mt-to").value.trim() }); $("#mterr").innerHTML = `<div class="ok-box">✓ Sent. Check the inbox of ${esc($("#mt-to").value.trim())}.</div>`; }
    catch (err) { $("#mterr").innerHTML = `<div class="error-box">${esc(err.message)}</div>`; }
    finally { btn.disabled = false; }
  };
}

// ---------------------------------------------------------------- account
async function renderAccount() {
  await loadClusters();
  shell(`<div class="page-head"><div class="grow"><h1>My settings</h1><div class="sub">Signed in as <b>${esc(S.me.username)}</b> (${esc(S.me.role)}) · database: ${esc(S.me.db_backend || "")}</div></div></div>
    <div class="grid g2" style="align-items:start">
      <div class="stack">
      <div class="card"><h2>Profile</h2><form id="mef"><label>Username</label><input type="text" value="${esc(S.me.username)}" readonly>
        <div class="help">${can("admin") ? "Rename accounts, yours included, from Users." : "Ask an administrator to change your username."}</div>
        <label>Email</label><input type="email" id="me-email" value="${esc(S.me.email || "")}" maxlength="254" placeholder="name@example.com">
        <div class="help">Used for password reset links.</div><div id="meerr"></div>
        <div class="row mt"><span class="grow"></span><button class="primary" type="submit">Save</button></div></form></div>
      <div class="card"><h2>Appearance</h2><p class="muted">Your theme is saved to your account and follows you to any browser.</p>${themeSeg(S.me.theme || "system")}</div>
      </div>
      <div class="card"><h2>Change password</h2><form id="pf"><label>Current password</label><input type="password" id="cp" autocomplete="current-password" required>
        ${passwordFields()}<div id="perr"></div><button class="primary mt" type="submit">Update password</button>
        <div class="help">Changing your password signs out your other sessions.</div></form></div>
    </div>`, "account");
  wireStrength();
  $("#mef").onsubmit = async (e) => {
    e.preventDefault();
    try {
      S.me = { ...S.me, ...(await api("PATCH", "/api/me", { email: $("#me-email").value.trim() })) };
      $("#meerr").innerHTML = `<div class="ok-box">Saved.</div>`;
    } catch (err) { $("#meerr").innerHTML = `<div class="error-box">${esc(err.message)}</div>`; }
  };
  $("#pf").onsubmit = async (e) => {
    e.preventDefault();
    if ($("#np").value !== $("#np2").value) { $("#perr").innerHTML = `<div class="error-box">Passwords do not match</div>`; return; }
    try {
      await api("POST", "/api/me/password", { current_password: $("#cp").value, new_password: $("#np").value });
      e.target.reset(); $("#perr").innerHTML = `<div class="ok-box">Password updated.</div>`;
    } catch (err) { $("#perr").innerHTML = `<div class="error-box">${esc(err.message)}</div>`; }
  };
}

route();
