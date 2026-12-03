// EligiCheck frontend (plain JavaScript). It only talks to our own backend API;
// AI provider keys never reach the browser.
"use strict";

const state = { token: localStorage.getItem("ec_token"), me: null, programs: [], view: null };
const $ = (id) => document.getElementById(id);
const COLORS = ["#818cf8", "#22d3ee", "#ec4899", "#f5b14a"];
const CHIP = ["c1", "c2", "c3"];

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtVal(v) {
  if (v === null || v === undefined) return '<span class="muted">not given</span>';
  if (Array.isArray(v)) return esc(v.join(", "));
  return esc(v);
}
const usd = (n) => "$" + Number(n || 0).toFixed(Number(n) >= 0.01 ? 2 : 4);
const pretty = (s) => { s = String(s || "").replace(/_/g, " "); return s.charAt(0).toUpperCase() + s.slice(1); };
function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.classList.remove("hidden");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), 3500);
}
function uuid() {
  return (crypto.randomUUID && crypto.randomUUID()) || "k" + Date.now() + Math.random().toString(16).slice(2);
}
function labelStacks(root) {  // lets tables become label/value lists on phones
  root.querySelectorAll("table.stack").forEach((t) => {
    const heads = [...(t.rows[0] ? t.rows[0].cells : [])].map((c) => c.textContent);
    [...t.rows].slice(1).forEach((r) => [...r.cells].forEach((c, i) => { c.dataset.l = heads[i] || ""; }));
  });
}

async function api(path, { method = "GET", body } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (state.token) headers.Authorization = "Bearer " + state.token;
  const res = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined });
  let data = {};
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) {
    if (res.status === 401 && path !== "/api/login") logout();
    const err = new Error((data.error && data.error.message) || "Request failed (" + res.status + ")");
    err.status = res.status; err.data = data.error || {};
    throw err;
  }
  return data;
}

// ------------------------------------------------------------------ status wording
const STATUS = {
  ELIGIBLE: ["You're eligible", "Both AI models agreed and every rule passed. The decision is saved.", "ok", "Eligible"],
  APPROVED: ["Approved", "An administrator gave the final approval.", "ok", "Approved"],
  PENDING_APPROVAL: ["Eligible, awaiting approval", "All rules passed. An administrator gives the final approval.", "warn", "Awaiting approval"],
  NEEDS_CLARIFICATION: ["A few details needed", "Nothing was guessed. Answer the questions below to continue.", "warn", "Needs details"],
  NEEDS_REVIEW: ["With a human reviewer", "Something needs a person's eye before any decision is made.", "warn", "Human review"],
  NOT_ELIGIBLE: ["Not eligible", "One or more of the program's rules were not met.", "fail", "Not eligible"],
  REJECTED: ["Rejected", "An administrator rejected this application.", "fail", "Rejected"],
  FAILED: ["Not processed", "Processing stopped safely. Nothing was decided or approved.", "fail", "Not processed"],
  PROCESSING: ["Checking…", "The application is being checked.", "warn", "Processing"],
};
const statusLabel = (s) => (STATUS[s] || [s, "", "warn", s])[3];

// ------------------------------------------------------------------ session + navigation
const NAV = {
  applicant: [["apply", "Apply"], ["mine", "My applications"], ["ask", "Ask AI about my records"]],
  admin: [["overview", "Overview"], ["review", "Review"], ["all", "Applications"], ["programs", "Programs"], ["users", "Users"], ["usage", "Usage"], ["faults", "Simulator"]],
};

async function boot() {
  if (!state.token) return showLogin();
  try { state.me = await api("/api/me"); } catch (_) { return showLogin(); }
  state.programs = (await api("/api/programs")).programs;
  renderTopbar();
  go(state.me.user.role === "admin" ? "overview" : "apply");
}
function showOnly(id) {
  ["loginView", "applyView", "mineView", "askView", "adminView"].forEach((v) => $(v).classList.toggle("hidden", v !== id));
}
function showLogin() {
  state.token = null; state.me = null;
  try { localStorage.removeItem("ec_token"); } catch (_) { /* ignore */ }
  $("nav").innerHTML = ""; $("topRight").innerHTML = "";
  showOnly("loginView");
}
function logout() { showLogin(); }

function go(view) {
  state.view = view;
  document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  if (state.me.user.role === "admin") { showOnly("adminView"); renderAdmin(view); return; }
  if (view === "apply") { showOnly("applyView"); setupApply(); }
  if (view === "mine") { showOnly("mineView"); loadMyApps(); }
  if (view === "ask") { showOnly("askView"); }
}

$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("loginError").textContent = "";
  try {
    const r = await api("/api/login", { method: "POST", body: { username: $("loginUser").value.trim(), password: $("loginPass").value } });
    state.token = r.token;
    try { localStorage.setItem("ec_token", r.token); } catch (_) { /* ignore */ }
    boot();
  } catch (err) { $("loginError").textContent = err.message; }
});

function renderTopbar() {
  const me = state.me, u = me.user, b = me.budget;
  $("nav").innerHTML = NAV[u.role].map(([v, t]) => `<button data-view="${v}">${esc(t)}</button>`).join("");
  $("nav").querySelectorAll("button").forEach((btn) => btn.onclick = () => go(btn.dataset.view));
  const used = b.user_budget_usd > 0 ? Math.min(100, (b.user_spent_usd / b.user_budget_usd) * 100) : 100;
  const initials = (u.full_name || u.username).split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase();
  $("topRight").innerHTML = `
    <span title="live uses real AI providers, mock uses offline test models"><span class="dot ${me.ai_mode === "live" ? "" : "mock"}"></span>${me.ai_mode === "live" ? "Live AI models" : "Mock AI mode"}</span>
    ${u.role === "applicant" ? `<span class="meter" title="AI budget used">AI budget <span class="meter-bar"><span style="width:${used}%"></span></span>${usd(b.user_spent_usd)} of ${usd(b.user_budget_usd)}</span>` : ""}
    <span class="avatar" title="${esc(u.full_name || u.username)}">${esc(initials)}</span>
    <button class="btn small" id="logoutBtn">Sign out</button>`;
  $("logoutBtn").onclick = logout;
}
async function refreshMe() { state.me = await api("/api/me"); renderTopbar(); document.querySelectorAll("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === state.view)); }

// ------------------------------------------------------------------ applicant: apply
const ruleText = (r) => r.message || `${r.field} ${r.op} ${JSON.stringify(r.value)}`;

function setupApply() {
  const sel = $("programSelect");
  if (!sel.options.length) {
    sel.innerHTML = state.programs.filter((p) => p.is_open).map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join("");
    sel.onchange = renderProgramInfo;
  }
  renderProgramInfo();
  if (!$("resultPanel").innerHTML) $("resultPanel").innerHTML = emptyResult();
}
function emptyResult() {
  return `<div class="glass empty-state">${ring(0, "", "", "warn")}<div><h2>Your result appears here</h2>
    <p class="muted" style="margin:6px 0 0">Pick a program, describe your details on the left and press Check with AI.</p></div></div>`;
}
function renderProgramInfo() {
  const p = state.programs.find((x) => String(x.id) === $("programSelect").value);
  if (!p) { $("programInfo").innerHTML = '<p class="muted">No programs are open right now.</p>'; return; }
  $("programInfo").innerHTML = `<p class="muted small" style="margin-bottom:8px">${esc(p.description)}</p>
    <div class="chips">${p.fields.map((f, i) => `<span class="chip ${CHIP[i % 3]}">${esc(pretty(f.label || f.name))}</span>`).join("")}</div>
    <div class="chips">${p.rules.map((r) => `<span class="chip c2">${esc(ruleText(r))}</span>`).join("")}
      ${p.requires_admin_approval ? '<span class="chip c3">Final approval by admin</span>' : ""}${p.max_approvals ? `<span class="chip c3">${p.max_approvals} seats</span>` : ""}</div>`;
}

$("fileInput").addEventListener("change", (e) => {
  const file = e.target.files[0];
  if (!file) return;
  if (file.size > 400000) { toast("That file is too large. The limit is 400 KB."); return; }
  const reader = new FileReader();
  reader.onload = () => {
    const box = $("appText");
    box.value = (box.value ? box.value + "\n\n" : "") + reader.result;
    $("fileInfo").textContent = `Added ${file.name} (${Math.round(file.size / 1024)} KB)`;
  };
  reader.readAsText(file);
});

$("submitBtn").addEventListener("click", async () => {
  const text = $("appText").value.trim();
  if (!text) { toast("Write your details first."); return; }
  const btn = $("submitBtn"); btn.disabled = true; $("submitInfo").textContent = "Two AI models are reading your application…";
  const key = uuid(); // one key per click: a repeated request is processed only once
  try {
    const app = await api("/api/applications", { method: "POST", body: { program_id: Number($("programSelect").value), text, idempotency_key: key } });
    showResult(app);
    if (app.duplicate_request) toast("Same request detected. Showing the existing application.");
  } catch (err) {
    if (err.data && err.data.application) showResult(err.data.application, err.message); else showError(err);
  } finally {
    btn.disabled = false; $("submitInfo").textContent = "";
    refreshMe();
  }
});

function showError(err) {
  $("resultPanel").innerHTML = `<div class="glass hero">${ring(0, "!", "stopped", "fail")}
    <div class="hero-text"><span class="pill s-fail">${esc(err.data.code || "Error")}</span>
    <div class="status-word">Not submitted</div><p class="status-sub">${esc(err.message)}</p></div></div>`;
}

function ring(pct, big, small, tone) {
  const r = 56, c = 2 * Math.PI * r, off = c * (1 - Math.max(0, Math.min(1, pct)));
  const grad = tone === "fail" ? ["#ec4899", "#f472b6"] : tone === "warn" ? ["#818cf8", "#a5b4fc"] : ["#818cf8", "#22d3ee"];
  const id = "rg" + Math.random().toString(36).slice(2, 7);
  return `<svg class="ring" width="132" height="132" viewBox="0 0 132 132" role="img" aria-label="${esc(big + " " + small)}">
    <defs><linearGradient id="${id}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="${grad[0]}"/><stop offset="1" stop-color="${grad[1]}"/></linearGradient></defs>
    <circle cx="66" cy="66" r="${r}" fill="none" stroke="rgba(255,255,255,.08)" stroke-width="12"/>
    <circle class="arc" cx="66" cy="66" r="${r}" fill="none" stroke="url(#${id})" stroke-width="12" stroke-linecap="round" stroke-dasharray="${c}" stroke-dashoffset="${off}" transform="rotate(-90 66 66)"/>
    <text x="66" y="64" text-anchor="middle" fill="#fff" font-family="Outfit, sans-serif" font-size="26" font-weight="600">${esc(big)}</text>
    <text x="66" y="84" text-anchor="middle" fill="#9aa3c7" font-family="Outfit, sans-serif" font-size="12">${esc(small)}</text></svg>`;
}

function fieldIcon(name, label, i) {
  const n = name.toLowerCase();
  const ch = /income|amount|salary|fee/.test(n) ? "₹" : /roll|id|number/.test(n) ? "#" : (label || name).trim().charAt(0).toUpperCase();
  const bg = ["rgba(129,140,248,.2)", "rgba(34,211,238,.18)", "rgba(236,72,153,.18)"][i % 3];
  const fg = ["#c7cbff", "#a5f0ff", "#ffc2e3"][i % 3];
  return `<div class="field-icon" style="background:${bg};color:${fg}" aria-hidden="true">${esc(ch)}</div>`;
}

function renderApp(app, { admin = false } = {}) {
  const [word, sub, tone] = STATUS[app.status] || [app.status, "", "warn"];
  const rules = (app.rule_results && app.rule_results.results) || [];
  const stages = app.stages || [];
  const ver = app.verification || {};
  const cmp = Object.fromEntries((ver.comparison || []).map((c) => [c.field, c]));
  const flags = app.flags || {};
  const program = state.programs.find((p) => p.id === app.program_id);
  const labels = Object.fromEntries((program ? program.fields : []).map((f) => [f.name, f.label || f.name]));

  let pct, big, small;
  if (rules.length) { const n = rules.filter((r) => r.passed).length; pct = n / rules.length; big = `${n}/${rules.length}`; small = "rules passed"; }
  else { const n = stages.filter((s) => s.status === "ok" || s.status === "skipped").length; pct = stages.length ? n / stages.length : 0; big = `${Math.round(pct * 100)}%`; small = "steps done"; }

  let h = `<div class="glass"><div class="hero">${ring(pct, big, small, tone)}
    <div class="hero-text"><span class="pill st-${esc(app.status)}">Application #${app.id}${admin ? " by " + esc(app.username) : ""}, ${esc(app.program)}</span>
      <div class="status-word">${esc(word)}</div><p class="status-sub">${esc(sub)}</p></div>
    <div class="hero-stats"><div class="well">AI cost<b>${usd(app.total_cost_usd)}</b></div>
      <div class="well">Checked by<b>${esc(ver.verifier_model ? "2 models" : (app.model_selection && app.model_selection.selected) ? "1 model" : "none")}</b></div></div></div>`;
  if (app.error) h += `<div class="note fail"><b>What stopped it:</b> ${esc(app.error)}</div>`;
  if (flags.injection_detected) h += `<div class="note warn">Your text contained instructions aimed at the AI (${esc((flags.injection_patterns || []).join(", ") || "found by the model")}). They were treated as plain text and ignored.${app.status === "NEEDS_REVIEW" ? " For safety, a person checks applications like this." : ""}</div>`;
  if ((flags.hallucinations_blocked || []).length) h += `<div class="note warn">Removed ${flags.hallucinations_blocked.length} value(s) the AI could not back up with a quote from your text: ${esc(flags.hallucinations_blocked.map((b) => pretty(labels[b.field] || b.field)).join(", "))}.</div>`;
  if (app.status === "NEEDS_CLARIFICATION" && app.clarification_questions) {
    h += `<div class="note info"><b>Please answer:</b><ul>${app.clarification_questions.map((q) => `<li>${esc(q.question)}</li>`).join("")}</ul>
      ${admin ? "" : `<textarea id="clarifyText" rows="3" placeholder="Type your answer here" aria-label="Your answer"></textarea>
      <div class="row" style="margin-top:10px"><button class="btn primary" id="clarifyBtn">Send answer</button></div>`}</div>`;
  }
  if (app.decision_note) h += `<div class="note info">Reviewer note: ${esc(app.decision_note)}</div>`;
  h += `</div>`;

  // left: what the AI understood + rules
  let left = "";
  const fields = Object.entries(app.fields || {});
  if (fields.length) {
    left += `<div class="glass"><h3>What the AI understood</h3>${fields.map(([name, f], i) => {
      const c = cmp[name];
      const badge = !c ? "" : c.agree ? '<span class="agree">2 models agree</span>' : `<span class="differ">Model 2 read ${fmtVal(c.verifier)}</span>`;
      return `<div class="field-row">${fieldIcon(name, labels[name], i)}<div class="grow"><div class="lbl">${esc(pretty(labels[name] || name))}</div>
        <div class="val">${fmtVal(f.value)}</div>${f.evidence ? `<div class="quote">“${esc(f.evidence)}”</div>` : ""}</div>${badge}</div>`;
    }).join("")}</div>`;
  }
  if (rules.length) {
    left += `<div class="glass"><h3>Rule checks, decided by code</h3>${rules.map((r) => `<div class="rule-row"><span class="pill ${r.passed ? "s-ok" : "s-fail"}">${r.passed ? "Pass" : "Fail"}</span>
      <div><div style="font-weight:600">${esc(r.rule)}</div><div class="muted small">${esc(r.message)}</div></div></div>`).join("")}
      ${app.rule_results.ai_recommendation_overridden ? '<div class="note warn">The AI said eligible, but the rules said no. The rules win.</div>' : ""}
      ${app.ai_recommendation ? `<p class="muted small" style="margin:12px 0 0">AI advice (not the decision): ${esc(pretty(app.ai_recommendation.decision))}. ${esc(app.ai_recommendation.reason)}</p>` : ""}</div>`;
  }
  // right: pipeline
  let right = "";
  if (stages.length) {
    const main = stages.slice(0, 7), rest = stages.slice(7);
    const li = (s) => `<li><span class="pdot ${esc(s.status)}"></span><div><span class="pname">${esc(pretty(s.stage))}</span><div class="pdetail">${esc(s.detail)}</div></div></li>`;
    right = `<div class="glass"><h3>AI pipeline</h3><ul class="pipeline">${main.map(li).join("")}</ul>
      ${rest.length ? `<details class="more" open><summary>Steps ${main.length + 1} to ${stages.length}</summary><ul class="pipeline" style="margin-top:10px">${rest.map(li).join("")}</ul></details>` : ""}</div>`;
  }
  if (left || right) h += `<div class="two"><div class="result-col">${left}</div><div class="result-col">${right}</div></div>`;
  return h;
}

function showResult(app, errMsg) {
  if (state.view !== "apply") go("apply");
  $("resultPanel").innerHTML = (errMsg && !app.error ? `<div class="note fail" style="margin:0">${esc(errMsg)}</div>` : "") + renderApp(app);
  const btn = $("clarifyBtn");
  if (btn) btn.onclick = () => sendClarification(app.id);
  $("resultPanel").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function sendClarification(id) {
  const text = $("clarifyText").value.trim();
  if (!text) { toast("Type your answer first."); return; }
  $("clarifyBtn").disabled = true;
  try { showResult(await api(`/api/applications/${id}/clarify`, { method: "POST", body: { text } })); }
  catch (err) { if (err.data && err.data.application) showResult(err.data.application, err.message); else showError(err); }
  finally { refreshMe(); }
}

// ------------------------------------------------------------------ applicant: list + ask
async function loadMyApps() {
  const r = await api("/api/applications/mine");
  if (!r.applications.length) { $("myApps").innerHTML = '<p class="muted">No applications yet. Go to Apply, pick a program and describe your details.</p>'; return; }
  $("myApps").innerHTML = `<div class="scroll"><table class="data stack"><tr><th>No.</th><th>Program</th><th>Status</th><th>Updated</th></tr>
    ${r.applications.map((a) => `<tr class="clickable" data-id="${a.id}" tabindex="0"><td>${a.id}</td><td>${esc(a.program)}</td>
    <td><span class="pill st-${esc(a.status)}">${esc(statusLabel(a.status))}</span></td><td class="muted">${esc(String(a.updated_at).replace("T", " ").slice(0, 16))}</td></tr>`).join("")}</table></div>`;
  labelStacks($("myApps"));
  $("myApps").querySelectorAll("tr[data-id]").forEach((tr) => {
    tr.onclick = async () => showResult(await api(`/api/applications/${tr.dataset.id}`));
    tr.onkeydown = (e) => { if (e.key === "Enter") tr.onclick(); };
  });
}

$("askBtn").addEventListener("click", async () => {
  const q = $("askInput").value.trim();
  if (!q) return;
  $("askBtn").disabled = true;
  try {
    const a = await api("/api/ask", { method: "POST", body: { question: q } });
    $("askAnswer").innerHTML = `<div class="note ${a.found ? "ok" : "warn"}">${esc(a.answer)}
      <div class="muted small" style="margin-top:4px">${a.found ? "Source: " + esc(a.source_fields.join(", ")) : "Not on record, so nothing was made up."}
      ${a.blocked_unsupported_answer ? " An unsupported answer was blocked." : ""} Answered by ${esc(a.model)}.</div></div>`;
  } catch (err) { $("askAnswer").innerHTML = `<div class="note fail">${esc(err.message)}</div>`; }
  finally { $("askBtn").disabled = false; refreshMe(); }
});
$("askInput").addEventListener("keydown", (e) => { if (e.key === "Enter") $("askBtn").click(); });

// ------------------------------------------------------------------ admin
async function renderAdmin(tab) {
  const panel = $("adminPanel");
  panel.innerHTML = '<div class="glass muted">Loading…</div>';
  try {
    if (tab === "overview") await renderOverview(panel);
    else if (tab === "review") await renderAppList(panel, [["/api/admin/applications?status=NEEDS_REVIEW", "Needs a human reviewer", "Models disagreed, verification was unavailable, or the text tried to instruct the AI."],
      ["/api/admin/applications?status=PENDING_APPROVAL", "Waiting for final approval", "Rules passed; the program needs an admin's approval."]]);
    else if (tab === "all") await renderAppList(panel, [["/api/admin/applications", "All applications", "The latest 200, newest first."]]);
    else if (tab === "programs") await renderPrograms(panel);
    else if (tab === "users") await renderUsers(panel);
    else if (tab === "usage") await renderUsage(panel);
    else if (tab === "faults") await renderFaults(panel);
    labelStacks(panel);
  } catch (err) { panel.innerHTML = `<div class="note fail">${esc(err.message)}</div>`; }
}

function appTable(apps) {
  if (!apps.length) return '<p class="muted">Nothing waiting here.</p>';
  return `<div class="scroll"><table class="data stack"><tr><th>No.</th><th>Applicant</th><th>Program</th><th>Status</th><th class="num">AI cost</th><th>Updated</th></tr>
    ${apps.map((a) => `<tr class="clickable" data-id="${a.id}" tabindex="0"><td>${a.id}</td><td>${esc(a.username)}</td><td>${esc(a.program)}</td>
    <td><span class="pill st-${esc(a.status)}">${esc(statusLabel(a.status))}</span></td><td class="num">${usd(a.total_cost_usd)}</td>
    <td class="muted">${esc(String(a.updated_at).replace("T", " ").slice(0, 16))}</td></tr>`).join("")}</table></div>`;
}
function bindRows(root) {
  root.querySelectorAll("tr[data-id]").forEach((tr) => {
    tr.onclick = () => openAdminApp(tr.dataset.id);
    tr.onkeydown = (e) => { if (e.key === "Enter") tr.onclick(); };
  });
}

async function renderAppList(panel, lists) {
  let h = "";
  for (const [url, title, note] of lists) {
    const r = await api(url);
    h += `<section class="glass" style="margin-bottom:18px"><h2>${esc(title)}</h2><p class="muted">${esc(note)}</p>${appTable(r.applications)}</section>`;
  }
  panel.innerHTML = h; bindRows(panel);
}

async function renderOverview(panel) {
  const o = await api("/api/admin/overview");
  const s = o.status_counts;
  const total = Object.values(s).reduce((a, b) => a + b, 0);
  const eligible = (s.ELIGIBLE || 0) + (s.APPROVED || 0);
  const waiting = (s.NEEDS_REVIEW || 0) + (s.PENDING_APPROVAL || 0);
  const stat = (icon, bg, fg, k, v) => `<div class="glass stat"><div class="stat-icon" style="background:${bg};color:${fg}">${icon}</div><div><div class="k">${k}</div><div class="v">${v}</div></div></div>`;
  const svg = (d) => `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">${d}</svg>`;

  // stacked bars: applications per day per program
  const maxDay = Math.max(1, ...o.per_day.map((d) => d.total));
  const bars = o.per_day.map((d) => `<div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:6px;height:100%">
      <div style="flex:1;width:100%;max-width:46px;display:flex;flex-direction:column-reverse;gap:2px" title="${esc(d.day)}: ${d.total}">
        ${o.programs.map((p, i) => d.counts[p.id] ? `<div style="height:${(d.counts[p.id] / maxDay) * 100}%;background:${COLORS[i % 4]};border-radius:6px"></div>` : "").join("")}
      </div><span class="muted small">${esc(d.label)}</span></div>`).join("");

  // donut of decisions
  const groups = [["Eligible or approved", (s.ELIGIBLE || 0) + (s.APPROVED || 0), "#22d3ee"], ["Not eligible or rejected", (s.NOT_ELIGIBLE || 0) + (s.REJECTED || 0), "#ec4899"],
    ["Needs details", s.NEEDS_CLARIFICATION || 0, "#818cf8"], ["Waiting for a person", waiting, "#f5b14a"], ["Failed safely", s.FAILED || 0, "#6b7396"]];
  let acc = 0;
  const arcs = groups.filter((g) => g[1] > 0).map((g) => { const len = (g[1] / Math.max(1, total)) * 100; const el = `<circle cx="21" cy="21" r="15.915" fill="none" stroke="${g[2]}" stroke-width="6" stroke-dasharray="${len} ${100 - len}" stroke-dashoffset="${25 - acc}"/>`; acc += len; return el; }).join("");

  const maxCalls = Math.max(1, ...o.providers.map((p) => p.calls));
  panel.innerHTML = `
    <div class="page-head"><div><h1 style="font-size:30px">Overview</h1><p class="muted" style="margin:4px 0 0">All programs, last 7 days of applications.</p></div>
      <span class="pill ${o.provider_errors ? "s-warn" : "s-ok"}">${o.providers.length} AI provider(s) used${o.provider_errors ? `, ${o.provider_errors} error(s) recovered or reported` : ""}</span></div>
    <div class="stats">
      ${stat(svg('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/>'), "rgba(129,140,248,.2)", "#c7cbff", "Applications", total)}
      ${stat(svg('<path d="M5 12.5l4.5 4.5L19 7.5"/>'), "rgba(34,211,238,.18)", "#a5f0ff", "Eligible or approved", eligible)}
      ${stat(svg('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'), "rgba(245,177,74,.18)", "#ffd28a", "Waiting for a person", waiting)}
      ${stat("$", "rgba(236,72,153,.18)", "#ffc2e3", "AI spend", `${usd(o.spend.spent_usd)} <span class="muted" style="font-size:13px;font-weight:400">of ${usd(o.spend.budget_usd)}</span>`)}
    </div>
    <div class="dash">
      <section class="glass"><div class="page-head" style="margin-bottom:10px"><h3 style="margin:0">Applications per day</h3>
        <div class="legend">${o.programs.map((p, i) => `<span><span class="sw" style="background:${COLORS[i % 4]}"></span>${esc(p.name)}</span>`).join("")}</div></div>
        <div style="display:flex;gap:10px;height:200px;align-items:stretch">${bars}</div></section>
      <section class="glass"><h3>Decisions</h3><div class="donut-wrap">
        <svg width="150" height="150" viewBox="0 0 42 42" role="img" aria-label="Decisions donut chart"><circle cx="21" cy="21" r="15.915" fill="none" stroke="rgba(255,255,255,.08)" stroke-width="6"/>${arcs}
          <text x="21" y="22.5" text-anchor="middle" fill="#fff" font-family="Outfit, sans-serif" font-size="7" font-weight="600">${total}</text><text x="21" y="27.5" text-anchor="middle" fill="#9aa3c7" font-family="Outfit, sans-serif" font-size="3">total</text></svg>
        <div class="legend" style="flex-direction:column">${groups.map((g) => `<span><span class="sw" style="background:${g[2]}"></span>${esc(g[0])} <b>${g[1]}</b></span>`).join("")}</div></div></section>
    </div>
    <div class="dash">
      <section class="glass"><h3>Recent applications</h3>${appTable(o.recent)}</section>
      <section class="glass"><h3>AI calls by provider</h3>
        ${o.providers.length ? o.providers.map((p, i) => `<div class="hbar"><div class="top"><span>${esc(p.label)}</span><b>${p.calls}</b></div>
          <div class="track"><div class="fill" style="width:${(p.calls / maxCalls) * 100}%;background:${COLORS[i % 4]}"></div></div>
          <div class="muted small" style="margin-top:4px">${p.errors} error(s), ${usd(p.cost_usd)} spent</div></div>`).join("") : '<p class="muted">No AI calls yet.</p>'}
      </section>
    </div>`;
  bindRows(panel);
}

async function openAdminApp(id) {
  const app = await api(`/api/applications/${id}`);
  let h = renderApp(app, { admin: true });
  if (["NEEDS_REVIEW", "PENDING_APPROVAL", "ELIGIBLE"].includes(app.status)) {
    const prog = state.programs.find((p) => p.id === app.program_id);
    h += `<div class="glass" style="margin-top:22px"><h3>Human decision</h3>
      <p class="muted small">Optional: correct a value after reading the original text (for example when the two models disagree). The rules are checked again before approval.</p>
      <div class="two" style="gap:0 18px">${(prog ? prog.fields : []).map((f) => `<label>${esc(pretty(f.label || f.name))} <input data-field="${esc(f.name)}" data-type="${esc(f.type)}" placeholder="${esc(JSON.stringify(app.fields[f.name] ? app.fields[f.name].value : null))}"></label>`).join("")}</div>
      <label>Note <input id="decisionNote" placeholder="Reason for the decision"></label>
      <div class="row">${app.status !== "ELIGIBLE" ? '<button class="btn ok" id="approveBtn">Approve</button>' : ""}<button class="btn danger" id="rejectBtn">Reject</button></div>
      <div id="decisionMsg"></div></div>`;
  }
  h += `<div class="glass" style="margin-top:22px"><h3>Original text</h3><pre class="code">${esc(app.input_text)}</pre>
    ${(app.clarifications || []).length ? `<h3 style="margin-top:16px">Clarifications</h3>${app.clarifications.map((c) => `<pre class="code">${esc(c)}</pre>`).join("")}` : ""}
    ${app.model_selection ? `<h3 style="margin-top:16px">Model selection</h3><pre class="code">${esc(JSON.stringify(app.model_selection, null, 2))}</pre>` : ""}</div>`;
  h += `<div class="glass" style="margin-top:22px"><h3>AI calls (${app.llm_calls.length})</h3><div class="scroll"><table class="data stack"><tr><th>Stage</th><th>Model</th><th>Try</th><th>Result</th><th class="num">Tokens in/out</th><th class="num">Cost</th><th class="num">ms</th></tr>
    ${app.llm_calls.map((c) => `<tr><td>${esc(c.stage)}</td><td>${esc(c.model_id)}</td><td>${c.attempt}</td><td><span class="pill ${c.status === "ok" ? "s-ok" : c.status === "cached" ? "s-skipped" : "s-fail"}">${esc(c.status)}</span> ${esc(c.error_type || "")}<div class="muted small">${esc(c.error_message || "")}</div></td>
    <td class="num">${c.input_tokens || 0} / ${c.output_tokens || 0}</td><td class="num">${usd(c.cost_usd)}</td><td class="num">${c.latency_ms ?? ""}</td></tr>`).join("")}</table></div></div>`;
  h += `<div class="glass" style="margin-top:22px"><h3>Audit log</h3><div class="scroll"><table class="data stack"><tr><th>Time</th><th>Stage</th><th>Status</th><th>Event</th></tr>
    ${app.audit.map((a) => `<tr><td class="muted small">${esc(a.ts)}</td><td>${esc(a.stage)}</td><td><span class="pill s-${esc(a.status)}">${esc(a.status)}</span></td><td>${esc(a.event)}</td></tr>`).join("")}</table></div></div>`;
  $("modalBody").innerHTML = h;
  labelStacks($("modalBody"));
  $("modal").classList.remove("hidden");
  const decide = async (decision) => {
    const overrides = {};
    for (const inp of $("modalBody").querySelectorAll("input[data-field]")) {
      const raw = inp.value.trim();
      if (!raw) continue;
      const t = inp.dataset.type;
      overrides[inp.dataset.field] = t === "number" ? Number(raw) : t === "integer" ? parseInt(raw, 10)
        : t === "list" ? raw.split(",").map((x) => x.trim()).filter(Boolean) : t === "boolean" ? raw.toLowerCase() === "true" : raw;
    }
    try {
      await api(`/api/admin/applications/${app.id}/decision`, { method: "POST", body: { decision, note: $("decisionNote").value, overrides } });
      toast(decision === "approve" ? `Application #${app.id} approved.` : `Application #${app.id} rejected.`);
      $("modal").classList.add("hidden"); renderAdmin(state.view);
    } catch (err) { $("decisionMsg").innerHTML = `<div class="note fail">${esc(err.message)}</div>`; }
  };
  if ($("approveBtn")) $("approveBtn").onclick = () => decide("approve");
  if ($("rejectBtn")) $("rejectBtn").onclick = () => decide("reject");
}
$("modalClose").onclick = () => $("modal").classList.add("hidden");
$("modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("modal").classList.add("hidden"); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("modal").classList.add("hidden"); });

const PROGRAM_TEMPLATE = {
  name: "Library Assistant Job",
  description: "Part-time job in the central library.",
  identity_field: "roll_number",
  requires_admin_approval: true,
  max_approvals: 3,
  deadline: "",
  fields: [
    { name: "roll_number", label: "roll number", type: "string", pattern: "^[0-9]{5,10}$", aliases: ["roll number", "roll no"], description: "University roll number", required: true },
    { name: "hours_per_week", label: "hours per week", type: "number", min: 0, max: 60, aliases: ["hours per week", "hours"], description: "Hours available per week", required: true },
  ],
  rules: [{ field: "hours_per_week", op: ">=", value: 10, message: "Must be available at least 10 hours per week" }],
};

async function renderPrograms(panel) {
  const r = await api("/api/programs");
  state.programs = r.programs;
  panel.innerHTML = `<section class="glass" style="margin-bottom:18px"><h2>Programs</h2><p class="muted">The same AI workflow works for any program. You only choose which details to collect and which rules decide.</p>
    <div class="scroll"><table class="data stack"><tr><th>No.</th><th>Program</th><th>Details collected</th><th>Rules</th><th>Approval</th><th>Status</th></tr>
    ${r.programs.map((p) => `<tr><td>${p.id}</td><td><b>${esc(p.name)}</b><div class="muted small">${esc(p.description)}</div></td>
      <td>${p.fields.map((f) => esc(pretty(f.label || f.name))).join(", ")}</td><td>${p.rules.map((x) => esc(ruleText(x))).join("<br>")}</td>
      <td>${p.requires_admin_approval ? "Admin" : "Automatic"}${p.max_approvals ? `, ${p.max_approvals} seats` : ""}</td>
      <td><button class="btn small" data-toggle="${p.id}" data-open="${p.is_open ? 0 : 1}">${p.is_open ? "Open, click to close" : "Closed, click to open"}</button></td></tr>`).join("")}</table></div></section>
    <section class="glass"><h2>Create a program</h2><p class="muted small">Detail types: number, integer, string, enum, list, boolean. Rule operators: &gt;=, &lt;=, &gt;, &lt;, ==, !=, in, not_in, contains, contains_all, contains_any.</p>
    <textarea id="programJson" rows="16" style="font-family:ui-monospace,Consolas,monospace;font-size:13px">${esc(JSON.stringify(PROGRAM_TEMPLATE, null, 2))}</textarea>
    <div class="row" style="margin-top:12px"><button class="btn primary" id="createProgramBtn">Create program</button><span id="programMsg"></span></div></section>`;
  panel.querySelectorAll("[data-toggle]").forEach((b) => b.onclick = async () => {
    await api(`/api/admin/programs/${b.dataset.toggle}/open`, { method: "POST", body: { is_open: b.dataset.open === "1" } }); renderAdmin("programs");
  });
  $("createProgramBtn").onclick = async () => {
    let body;
    try { body = JSON.parse($("programJson").value); } catch (_) { $("programMsg").innerHTML = '<span class="error-text">That is not valid JSON.</span>'; return; }
    try { await api("/api/admin/programs", { method: "POST", body }); toast("Program created."); renderAdmin("programs"); }
    catch (err) { $("programMsg").innerHTML = `<span class="error-text">${esc(err.message)}</span>`; }
  };
}

async function renderUsers(panel) {
  const r = await api("/api/admin/users");
  panel.innerHTML = `<section class="glass" style="margin-bottom:18px"><h2>Users and AI budgets</h2><p class="muted">Each user's AI spending stops at their budget.</p>
    <div class="scroll"><table class="data stack"><tr><th>No.</th><th>User</th><th>Role</th><th>Roll or staff ID</th><th class="num">Spent</th><th>Budget (USD)</th></tr>
    ${r.users.map((u) => `<tr><td>${u.id}</td><td>${esc(u.username)}<div class="muted small">${esc(u.full_name)}</div></td><td>${esc(u.role)}</td><td>${esc(u.external_id || "")}</td>
    <td class="num">${usd(u.spent_usd)}</td><td><div class="row"><input value="${u.budget_usd}" data-budget="${u.id}" style="width:120px" aria-label="Budget for ${esc(u.username)}"><button class="btn small" data-save="${u.id}">Save</button></div></td></tr>`).join("")}</table></div></section>
    <section class="glass"><h2>Add a user</h2><div class="row" style="margin-top:12px"><input id="nuName" placeholder="Username" aria-label="Username"><input id="nuPass" placeholder="Password (6+ characters)" aria-label="Password">
    <input id="nuFull" placeholder="Full name" aria-label="Full name"><input id="nuExt" placeholder="Roll or staff ID" aria-label="Roll or staff ID">
    <select id="nuRole" style="width:150px" aria-label="Role"><option>applicant</option><option>admin</option></select><button class="btn primary" id="nuBtn">Add user</button></div></section>`;
  panel.querySelectorAll("[data-save]").forEach((b) => b.onclick = async () => {
    const v = panel.querySelector(`[data-budget="${b.dataset.save}"]`).value;
    try { await api(`/api/admin/users/${b.dataset.save}/budget`, { method: "POST", body: { budget_usd: Number(v) } }); toast("Budget saved."); }
    catch (err) { toast(err.message); }
  });
  $("nuBtn").onclick = async () => {
    try {
      await api("/api/admin/users", { method: "POST", body: { username: $("nuName").value, password: $("nuPass").value, full_name: $("nuFull").value, external_id: $("nuExt").value, role: $("nuRole").value } });
      toast("User added."); renderAdmin("users");
    } catch (err) { toast(err.message); }
  };
}

async function renderUsage(panel) {
  const [u, a, h] = await Promise.all([api("/api/admin/usage"), api("/api/admin/audit"), api("/api/health")]);
  panel.innerHTML = `<section class="glass" style="margin-bottom:18px"><h2>AI models</h2><div class="scroll"><table class="data stack"><tr><th>ID</th><th>Provider</th><th>Model</th><th>Role</th><th>Open-weight</th><th class="num">Price in / out per 1M tokens</th></tr>
    ${h.models.map((m) => `<tr><td>${esc(m.id)}</td><td>${esc(m.provider)}</td><td>${esc(m.model)}</td><td>${esc(m.tier)}</td><td>${m.open_weight ? "Yes" : "No"}</td><td class="num">$${m.price_in} / $${m.price_out}</td></tr>`).join("")}</table></div></section>
    <section class="glass" style="margin-bottom:18px"><h2>Usage by model</h2><p class="muted">Project spend: <b style="color:#fff">${usd(u.project.spent_usd)}</b> of ${usd(u.project.budget_usd)}</p>
    <div class="scroll"><table class="data stack"><tr><th>Model</th><th class="num">Calls</th><th class="num">OK</th><th class="num">Errors</th><th class="num">Cached</th><th class="num">Tokens in / out</th><th class="num">Cost</th><th class="num">Avg ms</th></tr>
    ${u.by_model.map((m) => `<tr><td>${esc(m.model_id)}</td><td class="num">${m.calls}</td><td class="num">${m.ok}</td><td class="num">${m.errors}</td><td class="num">${m.cached}</td><td class="num">${m.input_tokens || 0} / ${m.output_tokens || 0}</td><td class="num">${usd(m.cost_usd)}</td><td class="num">${m.avg_latency_ms ?? ""}</td></tr>`).join("")}</table></div></section>
    <section class="glass" style="margin-bottom:18px"><h2>Recent provider errors</h2>${u.recent_errors.length ? `<div class="scroll"><table class="data stack"><tr><th>Time</th><th>Model</th><th>Type</th><th>Message</th><th>App</th></tr>
    ${u.recent_errors.map((e) => `<tr><td class="muted small">${esc(e.ts)}</td><td>${esc(e.model_id)}</td><td>${esc(e.error_type)}</td><td>${esc(e.error_message)}</td><td>${e.application_id ?? ""}</td></tr>`).join("")}</table></div>` : '<p class="muted">No provider errors.</p>'}</section>
    <section class="glass"><h2>Audit log</h2><p class="muted">Latest 200 events.</p><div class="scroll"><table class="data stack"><tr><th>Time</th><th>App</th><th>Stage</th><th>Status</th><th>Event</th></tr>
    ${a.audit.map((x) => `<tr><td class="muted small">${esc(x.ts)}</td><td>${x.application_id ?? ""}</td><td>${esc(x.stage)}</td><td><span class="pill s-${esc(x.status)}">${esc(x.status)}</span></td><td>${esc(x.event)}</td></tr>`).join("")}</table></div></section>`;
}

async function renderFaults(panel) {
  const r = await api("/api/admin/settings");
  const s = r.settings;
  const down = new Set(s.fault_provider_down.split(",").filter(Boolean));
  const badKey = new Set(s.fault_invalid_key.split(",").filter(Boolean));
  const health = await api("/api/health");
  const modelOpts = [["", "Automatic (router decides)"], ...health.models.map((m) => [m.id, `${m.id} (${m.provider} · ${m.model})`])]
    .map(([v, label]) => `<option value="${esc(v)}" ${s.preferred_model === v ? "selected" : ""}>${esc(label)}</option>`).join("");
  const boxes = (attr, set) => ["groq", "openai", "gemini"].map((p) => `<label><input type="checkbox" data-${attr}="${p}" ${set.has(p) ? "checked" : ""}> ${p}</label>`).join("");
  panel.innerHTML = `<div class="page-head"><div><h1 style="font-size:30px">Failure simulator</h1><p class="muted" style="margin:4px 0 0">Simulates failures for the evaluation tasks. Every simulated failure is written to the audit log.</p></div>
      ${r.fault_injection_enabled ? "" : '<span class="pill s-fail">Disabled on this server</span>'}</div>
    <div class="glass" style="margin-bottom:18px"><h3>Model switch</h3>
      <label>Model that reads the application <select id="fModel">${modelOpts}</select></label>
      <p class="muted small">The chosen model does the extraction. A model from a different provider verifies it. Other models stay as fallbacks.</p>
      <button class="btn primary" id="saveModel">Switch model</button></div>
    <div class="fault-grid">
      <div class="glass"><h3>Provider outage (task 7)</h3><div class="checks">${boxes("down", down)}</div></div>
      <div class="glass"><h3>Wrong API key (task 7)</h3><div class="checks">${boxes("badkey", badKey)}</div></div>
      <div class="glass"><h3>Broken JSON (task 4)</h3><label>Corrupt the next N AI outputs <input id="fJson" type="number" min="0" value="${esc(s.fault_invalid_json)}"></label><p class="muted small">1 or 2 are repaired by retry. 3 or more end in a safe failure.</p></div>
      <div class="glass"><h3>Model disagreement (task 6)</h3><label>Change the next N verifier results <input id="fDis" type="number" min="0" value="${esc(s.fault_disagree)}"></label></div>
      <div class="glass"><h3>Invented value (task 3)</h3><label>Add a made-up value to the next N outputs <input id="fHal" type="number" min="0" value="${esc(s.fault_hallucinate)}"></label></div>
      <div class="glass"><h3>Project AI budget (task 9)</h3><label>USD <input id="fBudget" value="${esc(s.project_budget_usd)}"></label><p class="muted small">Per-user budgets are under Users and budgets.</p></div>
    </div>
    <div class="row" style="margin-top:18px"><button class="btn primary" id="saveFaults">Save settings</button><button class="btn" id="clearFaults">Clear all failures</button></div>`;
  const collect = (attr) => [...panel.querySelectorAll(`[data-${attr}]`)].filter((c) => c.checked).map((c) => c.getAttribute(`data-${attr}`)).join(",");
  $("saveFaults").onclick = async () => {
    try {
      await api("/api/admin/settings", { method: "POST", body: {
        fault_provider_down: collect("down"), fault_invalid_key: collect("badkey"),
        fault_invalid_json: String($("fJson").value || 0), fault_disagree: String($("fDis").value || 0),
        fault_hallucinate: String($("fHal").value || 0), project_budget_usd: String($("fBudget").value),
        preferred_model: $("fModel").value } });
      toast("Settings saved."); renderAdmin("faults");
    } catch (err) { toast(err.message); }
  };
  $("saveModel").onclick = async () => {
    try {
      await api("/api/admin/settings", { method: "POST", body: { preferred_model: $("fModel").value } });
      toast($("fModel").value ? `Switched to ${$("fModel").value}.` : "Automatic model selection is back on.");
      renderAdmin("faults");
    } catch (err) { toast(err.message); }
  };
  $("clearFaults").onclick = async () => {
    await api("/api/admin/settings", { method: "POST", body: { fault_provider_down: "", fault_invalid_key: "", fault_invalid_json: "0", fault_disagree: "0", fault_hallucinate: "0" } });
    toast("All failures cleared."); renderAdmin("faults");
  };
}

boot();
