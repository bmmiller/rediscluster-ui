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
    throw new Error(msg || r.statusText);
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
  ${["light", "dark", "system"].map((v) => `<button data-v="${v}" class="${pref === v ? "on" : ""}" title="${v} theme">${{ light: "☀ Light", dark: "☾ Dark", system: "Auto" }[v]}</button>`).join("")}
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
  if (path === "/account") return renderAccount();
  go("/");
}

// ---------------------------------------------------------------- shell
function shell(content, active) {
  const me = S.me;
  const cl = S.clusters.map((c) => {
    const h = c.summary ? c.summary.health : "pending";
    return `<a class="cl-link ${active === "c" + c.id ? "active" : ""}" href="#/cluster/${c.id}" data-cl="${c.id}"><span class="dot ${esc(h)}"></span>${esc(c.name)}</a>`;
  }).join("");
  $("#app").innerHTML = `<div class="shell">
    <aside class="sidebar">
      <div class="brand"><img src="/static/favicon.svg" alt="">Redis Cluster Manager</div>
      <nav class="nav">
        <a href="#/" class="${active === "dash" ? "active" : ""}">▦ Overview</a>
        <div class="navsec">Clusters</div>
        <div id="nav-clusters">${cl || '<div class="muted small" style="padding:4px 10px">None yet</div>'}</div>
        ${can("admin") ? `<div class="navsec">Administration</div>
          <a href="#/users" class="${active === "users" ? "active" : ""}">👥 Users</a>
          <a href="#/audit" class="${active === "audit" ? "active" : ""}">📜 Audit log</a>` : ""}
      </nav>
      <div class="footer">
        ${themeSeg(me.theme || "system")}
        <a class="userchip" href="#/account" title="Account settings"><span class="avatar">${esc(me.username.slice(0, 2))}</span>
          <span class="grow"><b>${esc(me.username)}</b><br><span class="muted small">${esc(me.role)}</span></span></a>
        <button class="ghost sm" id="logout">⎋ Sign out</button>
        <div class="muted small" style="padding:0 8px">v${esc(me.version || "")}</div>
      </div>
    </aside>
    <main id="main">${content}</main></div>`;
  $("#logout").onclick = async () => {
    await api("POST", "/api/auth/logout").catch(() => {});
    S.me = null; go("/login");
  };
}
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

// ---------------------------------------------------------------- dashboard
async function renderDashboard() {
  await loadClusters();
  shell(`<div class="page-head"><div class="grow"><h1>Clusters</h1>
      <div class="sub">All monitored Redis Clusters, updated live.</div></div>
      <span class="live" id="live"><span class="dot"></span>live</span>
      ${can("operator") ? '<button class="primary" id="add">＋ Add cluster</button>' : ""}</div>
    <div id="totals"></div>
    <div class="grid cards mt" id="cards"></div>`, "dash");
  if ($("#add")) $("#add").onclick = () => clusterForm();
  drawDashboard();
  S.es = openStream("/api/stream", (d) => {
    const by = Object.fromEntries(d.clusters.map((s) => [s.id, s]));
    S.clusters.forEach((c) => { if (by[c.id]) c.summary = by[c.id]; });
    drawDashboard(); updateNavDots();
  });
}
function drawDashboard() {
  const cards = $("#cards");
  if (!cards) return;
  if (!S.clusters.length) {
    cards.outerHTML = `<div class="card empty" id="cards"><h2>No clusters yet</h2>
      <p>Add a cluster by entering the address of any one of its nodes — the rest of the cluster is discovered automatically.</p>
      ${can("operator") ? '<button class="primary" id="add2">＋ Add your first cluster</button>' : "<p>Ask an operator or admin to add one.</p>"}</div>`;
    if ($("#add2")) $("#add2").onclick = () => clusterForm();
    return;
  }
  const sums = S.clusters.map((c) => c.summary).filter(Boolean);
  const tot = (k) => sums.reduce((a, s) => a + ((s.totals || {})[k] || 0), 0);
  const healthy = sums.filter((s) => s.health === "ok").length;
  $("#totals").innerHTML = `<div class="kpis">
    ${kpi("Clusters", `${healthy}/${S.clusters.length}`, "healthy")}
    ${kpi("Nodes", fmt.num(sums.reduce((a, s) => a + s.node_count, 0)), `${sums.reduce((a, s) => a + s.reachable_count, 0)} reachable`)}
    ${kpi("Ops / sec", fmt.short(tot("ops")))}
    ${kpi("Memory", fmt.bytes(tot("used_memory")))}
    ${kpi("Keys", fmt.short(tot("keys")))}
    ${kpi("Clients", fmt.num(tot("clients")))}</div>`;
  cards.innerHTML = S.clusters.map((c) => {
    const s = c.summary || { health: "pending", totals: {}, issues: [] };
    const t = s.totals || {};
    const issue = s.status === "error" ? s.error : (s.issues || [])[0];
    return `<div class="card cluster-card" data-id="${c.id}" tabindex="0">
      <div class="top"><span class="name grow">${esc(c.name)}</span>${c.tls_enabled ? '<span class="badge neutral" title="TLS enabled">🔒 TLS</span>' : ""}${healthBadge(s.health)}</div>
      <div class="muted small mono">${esc(c.seed)} · ${esc((s.versions || []).join(", ") || "–")}</div>
      <div class="stats">
        <div><b>${s.master_count ?? "–"} / ${s.replica_count ?? "–"}</b><span>masters / replicas</span></div>
        <div><b>${fmt.short(t.ops)}</b><span>ops/sec</span></div>
        <div><b>${fmt.bytes(t.used_memory)}</b><span>memory</span></div>
        <div><b>${fmt.short(t.keys)}</b><span>keys</span></div>
        <div><b>${fmt.num(t.clients)}</b><span>clients</span></div>
        <div><b>${s.slots_covered != null ? ((s.slots_covered / 16384) * 100).toFixed(0) + "%" : "–"}</b><span>slots covered</span></div>
      </div>
      ${slotBarFromSummary(s)}
      <div class="issue mt">${issue ? "⚠ " + esc(issue) : `<span class="muted">✓ No issues · ${s.reachable_count}/${s.node_count} nodes reachable</span>`}</div>
    </div>`;
  }).join("");
  $$(".cluster-card", cards).forEach((el) => {
    el.onclick = () => go("/cluster/" + el.dataset.id);
    el.onkeydown = (e) => { if (e.key === "Enter") go("/cluster/" + el.dataset.id); };
  });
}
function slotBarFromSummary(s) {
  const pct = ((s.slots_covered || 0) / 16384) * 100;
  return `<div class="slotbar" title="${fmt.num(s.slots_covered)} / 16384 slots covered"><div style="width:${pct}%;background:var(--ok)"></div></div>`;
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
  S.view = { id, tab: "topology" };
  shell(`<div class="page-head">
      <div class="grow"><h1>${esc(c.name)}</h1>
        <div class="sub mono">${esc(c.seed)}${c.username ? " · user " + esc(c.username) : ""}${c.tls_enabled ? " · 🔒 TLS" + (c.tls_verify ? "" : " (no verify)") : ""}</div></div>
      <span id="chealth"></span><span class="live" id="live"><span class="dot"></span>live</span>
      ${can("operator") ? `<button id="edit">Edit</button><button class="danger" id="del">Remove</button>` : ""}
    </div>
    <div id="cerr"></div>
    <div class="kpis" id="ckpis"></div>
    <div class="grid g4 mt" id="charts">
      ${["ops", "mem", "clients", "net"].map((k) => `<div class="card chart-card"><h3><span>${{ ops: "Ops / sec", mem: "Memory used", clients: "Connected clients", net: "Network I/O" }[k]}</span><span class="cur" id="cur-${k}"></span></h3><div class="chart" id="ch-${k}"></div></div>`).join("")}
    </div>
    <div class="grid g2 mt">
      <div class="card chart-card"><h3><span>Ops / sec per node</span></h3><div class="chart" id="ch-nodeops"></div><div class="legend" id="lg-nodeops"></div></div>
      <div class="card chart-card"><h3><span>Memory per node</span></h3><div class="chart" id="ch-nodemem"></div><div class="legend" id="lg-nodemem"></div></div>
    </div>
    <div class="card mt"><h2>Hash slot distribution</h2><div id="slots"></div></div>
    <div class="tabs mt" id="ctabs">
      ${["topology", "nodes", "info", "events"].map((t) => `<button data-t="${t}" class="${t === "topology" ? "on" : ""}">${{ topology: "Topology & failover", nodes: "Node metrics", info: "Cluster info & health", events: "Events" }[t]}</button>`).join("")}
    </div>
    <div id="ctab"></div>`, "c" + id);

  if ($("#edit")) {
    $("#edit").onclick = () => clusterForm(c);
    $("#del").onclick = async () => {
      if (!(await confirmBox("Remove cluster", `Stop monitoring <b>${esc(c.name)}</b> and delete its saved connection details? The Redis cluster itself is not affected.`, "Remove", true))) return;
      try { await api("DELETE", `/api/clusters/${id}`); toast("Cluster removed", "ok"); go("/"); } catch (e) { toast(e.message, "error"); }
    };
  }
  $$("#ctabs button").forEach((b) => (b.onclick = () => {
    S.view.tab = b.dataset.t;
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
    ${isRep && can("operator") ? `<div class="actions"><button class="sm" data-failover="${esc(n.id)}" title="Promote this replica to master">⇧ Promote to master${master ? ` (replace ${esc(master.addr)})` : ""}</button></div>` : ""}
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
  return `<div class="card"><table><thead><tr><th>Time</th><th>Node</th><th>Event</th></tr></thead><tbody>
    ${st.events.map((e) => `<tr><td class="nowrap">${new Date(e.ts * 1000).toLocaleString()}</td><td class="mono">${esc(e.node)}</td><td>${esc(e.msg)}</td></tr>`).join("")}</tbody></table></div>`;
}

// ---------------------------------------------------------------- failover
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
      el.innerHTML = err(d.slowlog) || (d.slowlog.length ? `<div class="table-wrap"><table><thead><tr><th>ID</th><th>Time</th><th class="num">Duration</th><th>Command</th><th>Client</th></tr></thead><tbody>
        ${d.slowlog.map((s) => `<tr><td>${s.id}</td><td class="nowrap">${new Date(s.start_time * 1000).toLocaleString()}</td><td class="num">${fmt.num(s.duration)} µs</td>
          <td class="mono">${esc(String(s.command).slice(0, 300))}</td><td class="mono small">${esc(s.client_address || "")} ${esc(s.client_name || "")}</td></tr>`).join("")}</tbody></table></div>` : `<div class="empty">Slow log is empty.</div>`);
    } else if (t === "clients") {
      el.innerHTML = err(d.clients) || `<p class="muted small">${fmt.num(d.client_count)} connections${d.client_count > 200 ? " (first 200 shown)" : ""}</p><div class="table-wrap"><table><thead><tr><th>ID</th><th>Address</th><th>Name</th><th>User</th><th class="num">Age</th><th class="num">Idle</th><th>DB</th><th>Last cmd</th><th>Flags</th></tr></thead><tbody>
        ${d.clients.map((c) => `<tr><td>${esc(c.id)}</td><td class="mono">${esc(c.addr)}</td><td>${esc(c.name)}</td><td>${esc(c.user)}</td><td class="num">${fmt.dur(+c.age)}</td><td class="num">${fmt.dur(+c.idle)}</td><td>${esc(c.db)}</td><td class="mono">${esc(c.cmd)}</td><td>${esc(c.flags)}</td></tr>`).join("")}</tbody></table></div>`;
    } else if (t === "latency") {
      el.innerHTML = err(d.latency) || (d.latency && d.latency.length ? `<table><thead><tr><th>Event</th><th>Last occurred</th><th class="num">Latest (ms)</th><th class="num">Max (ms)</th></tr></thead><tbody>
        ${d.latency.map((r) => `<tr><td>${esc(r[0])}</td><td>${new Date(r[1] * 1000).toLocaleString()}</td><td class="num">${esc(r[2])}</td><td class="num">${esc(r[3])}</td></tr>`).join("")}</tbody></table>`
        : `<div class="empty">No latency spikes recorded.<br><span class="small">Enable with <code>CONFIG SET latency-monitor-threshold 100</code>.</span></div>`);
    } else if (t === "config") {
      el.innerHTML = err(d.config) || `<input type="text" id="cfgq" placeholder="Filter config…" class="mb"><div class="table-wrap" style="max-height:60vh"><table class="kv"><tbody id="cfgb">
        ${Object.entries(d.config).map(([k, v]) => `<tr data-k="${esc(k)}"><td class="mono">${esc(k)}</td><td class="mono">${esc(v)}</td></tr>`).join("")}</tbody></table></div>`;
      const q = $("#cfgq", el);
      if (q) q.oninput = () => $$("#cfgb tr", el).forEach((r) => r.classList.toggle("hidden", !r.dataset.k.includes(q.value.toLowerCase())));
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
  $("#ulist").innerHTML = `<table><thead><tr><th>User</th><th>Role</th><th>Status</th><th>Theme</th><th>Created</th><th>Last login</th><th></th></tr></thead><tbody>
    ${users.map((u) => `<tr data-id="${u.id}">
      <td><b>${esc(u.username)}</b>${u.id === S.me.id ? ' <span class="badge info">you</span>' : ""}${u.must_change_password ? ' <span class="badge warn" title="Must change password at next login">pw change</span>' : ""}</td>
      <td><select data-role ${u.id === S.me.id ? "disabled" : ""}>${["viewer", "operator", "admin"].map((r) => `<option ${r === u.role ? "selected" : ""}>${r}</option>`).join("")}</select></td>
      <td>${u.is_active ? '<span class="badge ok">active</span>' : '<span class="badge neutral">disabled</span>'}</td>
      <td>${esc(u.theme)}</td><td class="nowrap">${fmt.date(u.created_at)}</td><td class="nowrap">${fmt.date(u.last_login)}</td>
      <td class="right nowrap">
        <button class="sm" data-reset>Reset password</button>
        ${u.id === S.me.id ? "" : `<button class="sm" data-toggle>${u.is_active ? "Disable" : "Enable"}</button><button class="sm danger" data-del>Delete</button>`}
      </td></tr>`).join("")}</tbody></table>`;
  $$("#ulist tr[data-id]").forEach((tr) => {
    const id = +tr.dataset.id, u = users.find((x) => x.id === id);
    const act = async (body, msg) => { try { await api("PATCH", `/api/users/${id}`, body); toast(msg, "ok"); } catch (e) { toast(e.message, "error"); } drawUsers(); };
    const sel = $("[data-role]", tr);
    sel.onchange = () => act({ role: sel.value }, `${u.username} is now ${sel.value}`);
    const tg = $("[data-toggle]", tr);
    if (tg) tg.onclick = () => act({ is_active: !u.is_active }, `${u.username} ${u.is_active ? "disabled" : "enabled"}`);
    $("[data-reset]", tr).onclick = () => userForm(u);
    const del = $("[data-del]", tr);
    if (del) del.onclick = async () => {
      if (!(await confirmBox("Delete user", `Permanently delete <b>${esc(u.username)}</b>?`, "Delete", true))) return;
      try { await api("DELETE", `/api/users/${id}`); toast("User deleted", "ok"); } catch (e) { toast(e.message, "error"); }
      drawUsers();
    };
  });
}
function userForm(u) {
  const m = modal({
    title: u ? `Reset password — ${esc(u.username)}` : "Add user",
    body: `<form id="uf">${u ? "" : `<label>Username</label><input type="text" id="un" required pattern="[A-Za-z0-9_.@\\-]+" maxlength="64" autocomplete="off">
      <label>Role</label><select id="ur"><option>viewer</option><option>operator</option><option>admin</option></select>`}
      ${passwordFields("u")}
      <label class="inline"><input type="checkbox" id="umc" checked> Require password change at next login</label>
      <div id="uerr"></div></form>`,
    foot: `<button data-no>Cancel</button><button class="primary" data-ok>${u ? "Reset password" : "Create user"}</button>`,
  });
  wireStrength("u");
  m.el.querySelector("[data-no]").onclick = () => m.close();
  m.el.querySelector("[data-ok]").onclick = async () => {
    const f = $("#uf", m.el);
    if (!f.reportValidity()) return;
    if ($("#unp", m.el).value !== $("#unp2", m.el).value) { $("#uerr", m.el).innerHTML = `<div class="error-box">Passwords do not match</div>`; return; }
    try {
      if (u) await api("PATCH", `/api/users/${u.id}`, { password: $("#unp", m.el).value, must_change_password: $("#umc", m.el).checked });
      else await api("POST", "/api/users", { username: $("#un", m.el).value.trim(), role: $("#ur", m.el).value, password: $("#unp", m.el).value, must_change_password: $("#umc", m.el).checked });
      m.close(); toast(u ? "Password reset" : "User created", "ok"); drawUsers();
    } catch (e) { $("#uerr", m.el).innerHTML = `<div class="error-box">${esc(e.message)}</div>`; }
  };
}

// ---------------------------------------------------------------- audit
async function renderAudit() {
  await loadClusters();
  shell(`<div class="page-head"><div class="grow"><h1>Audit log</h1><div class="sub">Sign-ins, user changes, cluster changes and failovers.</div></div></div>
    <div class="card"><div class="table-wrap" id="alist">Loading…</div></div>`, "audit");
  const rows = await api("GET", "/api/audit?limit=500");
  $("#alist").innerHTML = `<table><thead><tr><th>Time</th><th>User</th><th>Action</th><th>Detail</th><th>IP</th></tr></thead><tbody>
    ${rows.map((r) => `<tr><td class="nowrap">${fmt.date(r.ts)}</td><td>${esc(r.username)}</td>
      <td><span class="badge ${r.action.includes("fail") ? "error" : r.action === "failover" ? "warn" : "neutral"}">${esc(r.action)}</span></td>
      <td>${esc(r.detail)}</td><td class="mono small">${esc(r.ip)}</td></tr>`).join("")}</tbody></table>`;
}

// ---------------------------------------------------------------- account
async function renderAccount() {
  await loadClusters();
  shell(`<div class="page-head"><div class="grow"><h1>Account</h1><div class="sub">Signed in as <b>${esc(S.me.username)}</b> (${esc(S.me.role)}) · database: ${esc(S.me.db_backend || "")}</div></div></div>
    <div class="grid g2">
      <div class="card"><h2>Appearance</h2><p class="muted">Your theme is saved to your account and follows you to any browser.</p>${themeSeg(S.me.theme || "system")}</div>
      <div class="card"><h2>Change password</h2><form id="pf"><label>Current password</label><input type="password" id="cp" autocomplete="current-password" required>
        ${passwordFields()}<div id="perr"></div><button class="primary mt" type="submit">Update password</button>
        <div class="help">Changing your password signs out your other sessions.</div></form></div>
    </div>`, "account");
  wireStrength();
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
