"use strict";
/* Local Order Verification - front end (no framework). */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n, d = 2) => (n == null || n === "" || isNaN(n) ? "–" : Number(n).toLocaleString("en-US", { maximumFractionDigits: d }));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const toDate = (iso) => new Date(iso && iso.length <= 10 ? iso + "T00:00:00" : iso);
const fmtDate = (iso) => { if (!iso) return "–"; const d = toDate(iso); return isNaN(d) ? iso : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }); };
const fmtDateTime = (iso) => { if (!iso) return "–"; const d = toDate(iso); return isNaN(d) ? iso : d.toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }); };
function timeAgo(iso) {
  const s = (Date.now() - toDate(iso)) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  if (s < 86400 * 7) return `${Math.floor(s / 86400)} d ago`;
  return fmtDate(iso);
}

const svg = (p, s = 18) => `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`;
const ICON = {
  sheet: svg('<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M4 9h16M4 15h16M10 3v18"/>'),
  invoice: svg('<path d="M6 2h9l5 5v15H6z"/><path d="M14 2v6h6M9 13h7M9 17h5"/>', 14),
  invoiceL: svg('<path d="M6 2h9l5 5v15H6z"/><path d="M14 2v6h6M9 13h7M9 17h5"/>'),
  truck: svg('<path d="M3 6h11v10H3zM14 10h4l3 3v3h-7"/><circle cx="7" cy="18" r="1.8"/><circle cx="17" cy="18" r="1.8"/>', 14),
  truckL: svg('<path d="M3 6h11v10H3zM14 10h4l3 3v3h-7"/><circle cx="7" cy="18" r="1.8"/><circle cx="17" cy="18" r="1.8"/>'),
  clock: svg('<path d="M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5M12 7v5l3 3"/>'),
  trash: svg('<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>', 16),
  tag: svg('<path d="M3 12V4h8l10 10-8 8z"/><circle cx="7.5" cy="8.5" r="1.5"/>'),
  db: svg('<ellipse cx="12" cy="5.5" rx="8" ry="3"/><path d="M4 5.5v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6M4 11.5v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>', 14),
  dbL: svg('<ellipse cx="12" cy="5.5" rx="8" ry="3"/><path d="M4 5.5v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6M4 11.5v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>'),
};
const RANKS = { pass: 0, info: 1, warn: 2, fail: 3 };
const worstOf = (list) => list.reduce((w, c) => (RANKS[c.status] > RANKS[w] ? c.status : w), "pass");

/* ---------------------------------------------------------------- API */
const api = {
  async req(url, opts = {}) {
    let res;
    try { res = await fetch(url, opts); } catch { throw new Error("Cannot reach the app server. Is the black window still open?"); }
    if (res.status === 401) {
      // Access Portal sign-in ended (idle, signed out elsewhere, or access removed): reloading signs in again
      let j = {}; try { j = await res.clone().json(); } catch { /* not json */ }
      if (j.sign_in) { location.reload(); throw new Error("Your sign-in has ended - signing in again…"); }
    }
    if (!res.ok) {
      let msg = `Server error (${res.status})`;
      try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : (j.detail?.[0]?.msg || msg); } catch { /* not json */ }
      throw new Error(msg);
    }
    return res;
  },
  async get(url) { return (await this.req(url)).json(); },
  async post(url, body) { return this.req(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }); },
  async form(url, fd) { return (await this.req(url, { method: "POST", body: fd })).json(); },
  async del(url) { return (await this.req(url, { method: "DELETE" })).json(); },
};

/* ---------------------------------------------------------------- effects */
function toast(msg, type = "info", ms = 4200) {
  const el = document.createElement("div");
  el.className = `toast glass ${type}`;
  el.innerHTML = `<span class="t-ico">${{ pass: "✓", fail: "✕", warn: "!", info: "i" }[type] || "i"}</span><span>${esc(msg)}</span>`;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 450); }, ms);
}

function countUp(el) {
  const to = parseFloat(el.dataset.count), dec = +(el.dataset.dec || 0), suf = el.dataset.suffix || "";
  const show = (v) => { el.textContent = v.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec }) + suf; };
  if (isNaN(to)) { el.textContent = "–"; return; }
  if (REDUCED) { show(to); return; }
  const dur = 1200, t0 = performance.now();
  const step = (t) => { const p = Math.min(1, (t - t0) / dur); show(to * (1 - Math.pow(1 - p, 4))); if (p < 1) requestAnimationFrame(step); };
  requestAnimationFrame(step);
}

function animateIn(root) {
  $$("[data-count]", root).forEach(countUp);
  requestAnimationFrame(() => requestAnimationFrame(() => {
    $$("[data-w]", root).forEach((el) => { el.style.width = el.dataset.w + "%"; });
    $$("[data-ring]", root).forEach((el) => { el.style.strokeDashoffset = el.dataset.ring; });
  }));
}

function confetti() {
  if (REDUCED) return;
  const cv = $("#fx"), ctx = cv.getContext("2d"), dpr = window.devicePixelRatio || 1;
  cv.width = innerWidth * dpr; cv.height = innerHeight * dpr; ctx.scale(dpr, dpr);
  const light = document.documentElement.dataset.theme === "light";
  const colors = ["#22d3ee", "#8b5cf6", "#f472b6", "#34d399", "#fbbf24", light ? "#1e293b" : "#ffffff"];
  const parts = Array.from({ length: 180 }, (_, i) => {
    const fromLeft = i % 2 === 0;
    return { x: fromLeft ? -10 : innerWidth + 10, y: innerHeight * 0.55, vx: (fromLeft ? 1 : -1) * (Math.random() * 13 + 5), vy: -(Math.random() * 15 + 6),
      w: Math.random() * 8 + 4, h: Math.random() * 5 + 3, c: colors[(Math.random() * colors.length) | 0], rot: Math.random() * 6, vr: (Math.random() - 0.5) * 0.35 };
  });
  let frame = 0;
  (function tick() {
    ctx.clearRect(0, 0, innerWidth, innerHeight);
    frame++;
    for (const p of parts) {
      p.vy += 0.3; p.vx *= 0.985; p.x += p.vx; p.y += p.vy; p.rot += p.vr;
      ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(p.rot);
      ctx.globalAlpha = Math.max(0, 1 - frame / 190); ctx.fillStyle = p.c; ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h);
      ctx.restore();
    }
    if (frame < 190) requestAnimationFrame(tick); else ctx.clearRect(0, 0, innerWidth, innerHeight);
  })();
}

// spotlight that follows the cursor over glass cards
document.addEventListener("pointermove", (e) => {
  const card = e.target.closest?.(".glass");
  if (!card) return;
  const r = card.getBoundingClientRect();
  card.style.setProperty("--mx", `${e.clientX - r.left}px`);
  card.style.setProperty("--my", `${e.clientY - r.top}px`);
}, { passive: true });

/* ---------------------------------------------------------------- AI scan overlay */
const scan = {
  timer: null, t0: 0, stepTimers: [],
  start(title, steps) {
    $("#scan-title").textContent = title;
    $("#scan-steps").innerHTML = steps.map((s, i) => `<li style="--i:${i}"><span class="dot"></span>${esc(s)}</li>`).join("");
    $("#scan").classList.remove("hidden", "closing");
    const lis = $$("#scan-steps li");
    const go = (i) => lis.forEach((li, j) => { li.classList.toggle("done", j < i); li.classList.toggle("active", j === i); });
    go(0);
    const at = [0, 3000, 7500, 12000, 16000, 20000];
    this.stepTimers = lis.slice(1).map((_, k) => setTimeout(() => go(k + 1), at[k + 1] ?? (k + 1) * 4500));
    this.t0 = performance.now();
    this.timer = setInterval(() => { $("#scan-time").textContent = ((performance.now() - this.t0) / 1000).toFixed(1) + "s"; }, 100);
  },
  async stop(ok) {
    this.stepTimers.forEach(clearTimeout);
    clearInterval(this.timer);
    if (ok) { $$("#scan-steps li").forEach((li) => { li.classList.remove("active"); li.classList.add("done"); }); await sleep(550); }
    $("#scan").classList.add("closing");
    await sleep(300);
    $("#scan").classList.add("hidden");
  },
};

/* ---------------------------------------------------------------- shared renderers */
const badge = (s, label) => `<span class="badge ${s}">${esc(label ?? s)}</span>`;
const stat = (label, value, cls = "", i = 0, dec = 0) => `<div class="stat ${cls}" style="--i:${i}"><b data-count="${value ?? 0}" data-dec="${dec}">0</b><span>${esc(label)}</span></div>`;
// Long details (e.g. AI notes) are clamped to 2 lines with a "Show more" toggle
const LONG_DETAIL = 150;
const checksHtml = (list) => `<ul class="checks">${list.map((c) => {
  const long = (c.detail || "").length > LONG_DETAIL;
  const cls = [c.check === "Price history" ? "red-text" : "", long ? "clamp" : ""].join(" ").trim();
  return `<li>${badge(c.status)}<b>${esc(c.check)}</b><span class="detail"><span class="${cls}">${esc(c.detail)}</span>${long ? '<button class="more" type="button" aria-expanded="false">Show more</button>' : ""}</span></li>`;
}).join("")}</ul>`;
document.addEventListener("click", (e) => {
  const btn = e.target.closest(".more");
  if (!btn) return;
  const open = btn.closest("li").classList.toggle("open");
  btn.textContent = open ? "Show less" : "Show more";
  btn.setAttribute("aria-expanded", open);
});

function statusIcon(s) {
  const marks = {
    pass: '<path class="draw d2" d="M25 41 l10 10 l20 -22" style="--len:48"/>',
    info: '<path class="draw d2" d="M40 37 v17 M40 27 v.5" style="--len:30"/>',
    warn: '<path class="draw d2" d="M40 25 v19 M40 54 v.5" style="--len:30"/>',
    fail: '<path class="draw d2" d="M29 29 l22 22 M51 29 l-22 22" style="--len:34"/>',
  };
  return `<div class="status-ico ${s}"><svg viewBox="0 0 80 80" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"><circle class="draw" cx="40" cy="40" r="34" style="--len:214"/>${marks[s] || marks.info}</svg></div>`;
}

function docCard(title, kind, icon, rows, d) {
  return `<div class="glass card reveal" style="--d:${d}"><div class="doc-head"><span class="doc-ico ${kind}">${icon}</span><h3>${esc(title)}</h3></div>
    <dl>${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v ?? "–")}</dd>`).join("")}</dl></div>`;
}

function setReview(sel, view, review, kind) {
  const bar = $(sel);
  $(view).classList.toggle("reviewing", !!review);
  if (!review) { bar.classList.add("hidden"); bar.innerHTML = ""; return; }
  bar.innerHTML = `<span class="rv-ico">⟲</span>
    <div><b>Reviewing saved ${kind} check #${review.id}</b><small>${fmtDateTime(review.created_at)} · ${esc((review.files || []).filter(Boolean).join(", "))}</small></div>
    <span class="grow"></span>
    <button class="btn-ghost sm" data-act="back">← Back to history</button>
    <button class="btn-ghost sm" data-act="new">+ New ${kind} check</button>`;
  bar.classList.remove("hidden");
  $("[data-act=back]", bar).onclick = () => showView("history");
  $("[data-act=new]", bar).onclick = () => resetView(kind);
}

function resetView(kind) {
  if (kind === "invoice") {
    $("#inv-results").innerHTML = ""; $("#pl").classList.add("hidden"); inv.data = null;
    setReview("#inv-review", "#view-invoice", null);
  } else {
    $("#del-results").innerHTML = ""; dl.data = null;
    setReview("#del-review", "#view-delivery", null);
  }
  window.scrollTo({ top: 0, behavior: REDUCED ? "auto" : "smooth" });
}

/* ---------------------------------------------------------------- theme (light / auto / dark) */
const THEME_KEY = "lo-theme";
const mqLight = matchMedia("(prefers-color-scheme: light)");
function themeMode() { try { return localStorage.getItem(THEME_KEY) || "system"; } catch { return "system"; } }
function resolveTheme(mode) { return mode === "system" ? (mqLight.matches ? "light" : "dark") : mode; }
function moveThemeInk() {
  const mode = themeMode();
  $$("#theme-switch button").forEach((b) => { const on = b.dataset.mode === mode; b.classList.toggle("active", on); b.setAttribute("aria-checked", on); });
  const b = $(`#theme-switch button[data-mode="${mode}"]`);
  if (b) $("#theme-switch .t-ink").style.left = b.offsetLeft + "px";
}
function setTheme(mode, origin) {
  try { localStorage.setItem(THEME_KEY, mode); } catch { /* private window: still switch for this visit */ }
  const root = document.documentElement, next = resolveTheme(mode);
  root.dataset.themeMode = mode;
  moveThemeInk();
  if (root.dataset.theme === next) return;
  const apply = () => { root.dataset.theme = next; };
  if (!document.startViewTransition || REDUCED || !origin) { apply(); return; }
  // circular reveal spreading from the clicked button
  const r = origin.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  const radius = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
  document.startViewTransition(apply).ready.then(() => {
    root.animate({ clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
      { duration: 800, easing: "cubic-bezier(.65,0,.35,1)", pseudoElement: "::view-transition-new(root)" });
  }).catch(() => { /* transition skipped */ });
}
$$("#theme-switch button").forEach((b) => b.addEventListener("click", () => setTheme(b.dataset.mode, b)));
mqLight.addEventListener("change", () => { if (themeMode() === "system") setTheme("system", $('#theme-switch button[data-mode="system"]')); });

/* ---------------------------------------------------------------- router */
const VIEWS = ["invoice", "delivery", "history", "master"];
function moveInk() {
  const b = $("#tabs button.active"), ink = $("#tabs .ink");
  if (b) { ink.style.left = b.offsetLeft + "px"; ink.style.width = b.offsetWidth + "px"; }
  const s = $("#po-mode button.active"), sink = $("#po-mode .seg-ink");
  if (s && s.offsetWidth) { sink.style.left = s.offsetLeft + "px"; sink.style.width = s.offsetWidth + "px"; }
  moveThemeInk();
}
function showView(name) {
  if (!VIEWS.includes(name)) name = "invoice";
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
  $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  if (location.hash !== "#" + name) history.replaceState(null, "", "#" + name);
  requestAnimationFrame(moveInk);
  if (name === "history") loadHistory();
  if (name === "delivery") loadPOs();
  if (name === "master") loadMaster();
  window.scrollTo({ top: 0, behavior: REDUCED ? "auto" : "smooth" });
}
$$("#tabs button").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));
addEventListener("resize", moveInk);
addEventListener("hashchange", () => showView(location.hash.slice(1)));

/* ---------------------------------------------------------------- AI status / key */
async function loadStatus() {
  try {
    const s = await api.get("/api/status");
    $("#setup").classList.toggle("hidden", s.api_key_set);
    // On the server the key is set by the admin in the server's .env, never from a browser
    $("#api-key").classList.toggle("hidden", !s.can_set_key);
    $("#btn-key").classList.toggle("hidden", !s.can_set_key);
    if (!s.can_set_key) {
      $("#setup-text").innerHTML = "The AI key is not set on this server yet. Ask the admin to add " +
        "<code>ANTHROPIC_API_KEY</code> to the server's <code>.env</code> file and restart the app.";
    }
    setUser(s.user);
    applyPermissions(s.permissions || []);
    mailState.enabled = !!s.email?.enabled; mailState.from = s.email?.from || "";
    const chip = $("#ai-chip");
    chip.className = "ai-chip " + (s.mock ? "demo" : s.api_key_set ? "on" : "off");
    $("#ai-text").textContent = s.mock ? "Demo mode" : s.api_key_set ? "AI online" : "AI not connected";
    // the text is hidden on narrower screens, so the tooltip says it too
    chip.title = s.mock ? "Demo mode - sample data, no AI calls" : `${$("#ai-text").textContent} · Model: ${s.model}`;
    chip.setAttribute("aria-label", chip.title);
    setMasterChip(s.master);
  } catch { $("#ai-text").textContent = "Server offline"; }
}
// Master data status on the invoice page and the tab badge
function setMasterChip(meta) {
  md.meta = meta || null;
  const chip = $("#md-chip");
  chip.className = "md-chip " + (meta ? "on" : "off");
  chip.innerHTML = meta
    ? `${ICON.db}<span>Master data · <b>${fmt(meta.row_count, 0)}</b> items</span>`
    : `${ICON.db}<span>No master data yet – upload once</span>`;
  $("#md-count").textContent = meta ? fmt(meta.row_count, 0) : "";
}
$("#md-chip").addEventListener("click", () => showView("master"));

// Signed in through the Access Portal (server only): name in the header + Sign out
function setUser(user) {
  $("#profile").classList.toggle("hidden", !user);
  if (!user) return;
  const name = user.name || user.username;
  const initials = name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase();
  $("#user-name").textContent = name;
  $("#user-initials").textContent = $("#pc-initials").textContent = initials;
  $("#pc-name").textContent = name;
  $("#pc-sub").textContent = "Company Access Portal";
  const row = (label, value) => `<div><dt>${label}</dt><dd>${value}</dd></div>`;
  const roles = (user.roles || []).map((r) => `<span class="role-pill">${esc(r)}</span>`).join("");
  $("#pc-info").innerHTML =
    row("Username", esc(user.username || "–")) +
    row("Email", user.email ? esc(user.email) : '<span class="sub">none</span>') +
    (user.employee_no ? row("Employee No.", esc(user.employee_no)) : "") +
    row("Role", roles || '<span class="sub">–</span>');
}
// Profile card: opens on hover (CSS), on click / tap, and with the keyboard; Escape or a click outside closes it
const profile = $("#profile");
function setProfileOpen(open) {
  profile.classList.toggle("open", open);
  $("#profile-btn").setAttribute("aria-expanded", String(open));
}
$("#profile-btn").addEventListener("click", (e) => { e.stopPropagation(); setProfileOpen(!profile.classList.contains("open")); });
document.addEventListener("click", (e) => { if (!profile.contains(e.target)) setProfileOpen(false); });
profile.addEventListener("keydown", (e) => { if (e.key === "Escape") { setProfileOpen(false); $("#profile-btn").focus(); } });
// Hide buttons the user's Access Portal roles don't allow (only a convenience: the server checks every action)
function applyPermissions(perms) {
  ["checks.run", "history.view", "history.delete", "masterdata.view", "masterdata.upload"].forEach((p) =>
    document.body.classList.toggle(`lacks-${p.replace(".", "-")}`, !perms.includes(p)));
}
$("#btn-signout").addEventListener("click", () => {
  // a POST, so another website can't sign people out with a link
  const form = document.createElement("form");
  form.method = "post"; form.action = "/auth/logout";
  document.body.appendChild(form); form.submit();
});
$("#btn-key").addEventListener("click", async () => {
  try {
    await api.post("/api/settings/api-key", { api_key: $("#api-key").value });
    $("#api-key").value = ""; toast("API key saved - Claude is connected", "pass"); loadStatus();
  } catch (e) { toast(e.message, "fail"); }
});

async function refreshHistCount() {
  try { const list = await api.get("/api/history"); $("#hist-count").textContent = list.length || ""; } catch { /* ignore */ }
}

/* ---------------------------------------------------------------- drop zones */
function makeDrop(el, { multiple = false, onChange }) {
  const input = $("input[type=file]", el);
  const pick = (list) => { const files = [...list]; if (files.length) onChange(multiple ? files : files[0]); };
  el.addEventListener("click", (e) => { if (!e.target.closest(".chip-x")) input.click(); });
  el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
  input.addEventListener("click", (e) => e.stopPropagation());
  input.addEventListener("change", () => { pick(input.files); input.value = ""; });
  ["dragenter", "dragover"].forEach((t) => el.addEventListener(t, (e) => { e.preventDefault(); el.classList.add("over"); }));
  el.addEventListener("dragleave", (e) => { if (!el.contains(e.relatedTarget)) el.classList.remove("over"); });
  el.addEventListener("drop", (e) => { e.preventDefault(); el.classList.remove("over"); pick(e.dataTransfer.files); });
}
function setSingleFile(el, file) {
  el.classList.toggle("has", !!file);
  const chip = $(".file-chip", el);
  chip.classList.remove("show");
  chip.innerHTML = file ? `<span class="fc-ico">✓</span><span>${esc(file.name)}</span><small>${Math.max(1, Math.round(file.size / 1024))} KB</small>` : "";
  void chip.offsetWidth;
  if (file) chip.classList.add("show");
}

/* ================================================================ INVOICE CHECK */
const inv = { po: null, invoices: [], data: null };
const MAX_INVOICE_FILES = 10;
makeDrop($("#drop-po"), { onChange: (f) => { inv.po = f; setSingleFile($("#drop-po"), f); updInvBtn(); } });
makeDrop($("#drop-inv"), {
  multiple: true,
  onChange: (files) => {
    files.forEach((f) => { if (!inv.invoices.some((x) => x.name === f.name && x.size === f.size)) inv.invoices.push(f); });
    if (inv.invoices.length > MAX_INVOICE_FILES) {
      toast(`At most ${MAX_INVOICE_FILES} invoice files per check - the extra files were left out`, "warn", 6000);
      inv.invoices.length = MAX_INVOICE_FILES;
    }
    renderInvChips(); updInvBtn();
  },
});
function renderInvChips() {
  $("#inv-chips").innerHTML = inv.invoices.map((f, i) => `<span class="chip pink" style="--i:${i}">${ICON.invoice} ${esc(f.name)}<button class="chip-x" data-i="${i}" aria-label="Remove ${esc(f.name)}">×</button></span>`).join("");
  $("#drop-inv").classList.toggle("has", inv.invoices.length > 0);
  $("#inv-count").textContent = inv.invoices.length ? `· ${inv.invoices.length} file${inv.invoices.length > 1 ? "s" : ""}` : "";
}
$("#inv-chips").addEventListener("click", (e) => {
  const x = e.target.closest(".chip-x");
  if (!x) return;
  e.stopPropagation();
  inv.invoices.splice(+x.dataset.i, 1);
  renderInvChips(); updInvBtn();
});
function updInvBtn() { $("#btn-check").disabled = !(inv.po && inv.invoices.length); }

$("#btn-check").addEventListener("click", async () => {
  const fd = new FormData();
  fd.append("po_file", inv.po);
  inv.invoices.forEach((f) => fd.append("invoice_files", f));
  const n = inv.invoices.length;
  $("#btn-check").disabled = true;
  scan.start("AI is checking your documents", [
    "Reading the purchase order",
    `Reading ${n > 1 ? n + " supplier invoice files" : "the supplier invoice"} (OCR)`,
    md.meta ? "Matching products with the master data" : "Matching products to SAP descriptions",
    "Checking prices & quantities",
    "Comparing prices with the last check",
  ]);
  try {
    const data = await api.form("/api/check", fd);
    await scan.stop(true);
    renderInvoice(data);
    toast(`Check #${data.check_id} saved to history`, "pass");
    const unusualNow = mergePriceRows(data.report.price_history).filter((r) => r.unusual).length;
    if (unusualNow) toast(`${unusualNow} unusual price change(s) found`, "fail", 7000);
    refreshHistCount();
  } catch (e) {
    await scan.stop(false);
    toast(e.message, "fail", 8000);
  } finally { updInvBtn(); }
});

const INV_TITLE = { pass: "All checks passed", info: "Passed - see notes", warn: "Passed with warnings", fail: "Discrepancies found" };
const INV_SUB = {
  pass: "The invoice matches the purchase order. The packing list is ready below.",
  info: "The invoice matches the purchase order. Read the notes, then generate the packing list.",
  warn: "Review the highlighted items before generating the packing list.",
  fail: "Resolve the failed items with the supplier, or confirm below to continue anyway.",
};

// Line table: "Actual quantity" and "Price", each showing the purchase order and the supplier invoice.
// Quantity in PCS with cartons in brackets (converted with PcsPerCtn); prices exactly as written in each file.
const ctnWord = (n) => `CTN${Number(n) === 1 ? "" : "S"}`;
const PIECE_UOM = /^(PCS?|PIECES?|EA|EACH|UNITS?|PKTS?|PACKS?|BTLS?|BOTTLES?|CANS?|BAGS?|SACHETS?)$/i;
const CARTON_UOM = /^(CTNS?|CARTONS?|CS|CASES?)$/i;

// Checks saved before the both-units view: rebuild it from the compared quantity and the pack size
function legacyView(raw, q, basis, pack) {
  if (q != null && (basis === "PCS" || basis === "CTN")) {
    return basis === "PCS"
      ? { pcs: q, ctn: pack ? q / pack : null, amount: raw?.amount ?? null, calc: ["ctn"] }
      : { ctn: q, pcs: pack ? q * pack : null, amount: raw?.amount ?? null, calc: ["pcs"] };
  }
  if (!raw) return null;
  const v = { pcs: raw.qty_pcs ?? null, ctn: raw.qty_ctn ?? null, amount: raw.amount ?? null, calc: [] };
  const u = String(raw.uom || "").replace(/[^a-z]/gi, "");
  if (v.pcs == null && v.ctn == null && raw.qty != null) {
    if (PIECE_UOM.test(u)) v.pcs = raw.qty; else if (CARTON_UOM.test(u)) v.ctn = raw.qty; else v.unknown_qty = raw.qty;
  }
  if (pack && v.pcs == null && v.ctn != null) { v.pcs = v.ctn * pack; v.calc.push("pcs"); }
  else if (pack && v.ctn == null && v.pcs != null) { v.ctn = v.pcs / pack; v.calc.push("ctn"); }
  return v;
}

// "74,500 PCS (745 CTNS)" - the number worked out with PcsPerCtn is dotted
function qtyText(v) {
  if (!v) return "–";
  const calc = new Set(v.calc || []);
  const n = (k, val) => (calc.has(k) ? `<span class="calc" title="Worked out with PcsPerCtn">${fmt(val)}</span>` : fmt(val));
  if (v.pcs != null && v.ctn != null) return `${n("pcs", v.pcs)} <span class="unit">PCS</span> <span class="alt">(${n("ctn", v.ctn)} ${ctnWord(v.ctn)})</span>`;
  if (v.pcs != null) return `${fmt(v.pcs)} <span class="unit">PCS</span>`;
  if (v.ctn != null) return `${fmt(v.ctn)} <span class="unit">${ctnWord(v.ctn)}</span>`;
  return v.unknown_qty != null ? `${fmt(v.unknown_qty)} <span class="unit" title="Unit not printed">unit?</span>` : "–";
}

// The price(s) exactly as written in the file, with the line amount underneath
function priceText(raw, v) {
  if (!raw) return "–";
  const out = [];
  if (raw.price_pcs != null) out.push(`${fmt(raw.price_pcs)} <span class="unit">/ PCS</span>`);
  if (raw.price_ctn != null) out.push(`${fmt(raw.price_ctn)} <span class="unit">/ CTN</span>`);
  if (raw.unit_price != null && raw.unit_price !== raw.price_pcs && raw.unit_price !== raw.price_ctn) {
    out.push(`${fmt(raw.unit_price)}${raw.uom ? ` <span class="unit">/ ${esc(raw.uom)}</span>` : ""}`);
  }
  const amt = v?.amount ?? raw.amount, amtCalc = v?.calc?.includes("amount");
  return (out.join("<br>") || "–")
    + (amt != null ? `<small${amtCalc ? ' class="calc" title="Worked out as quantity × price"' : ""}>amount ${fmt(amt)}</small>` : "");
}

const checkCls = (l, name) => { const c = l.checks.find((x) => x.check === name); return c && c.status !== "info" ? "st-" + c.status : ""; };
const cmpCell = (rows) => `<div class="cmp">${rows.map(([k, v, cls]) => `<span class="k">${k}</span><span class="v ${cls || ""}">${v}</span>`).join("")}</div>`;

function lineRow(l, i, multi = false) {
  const it = l.invoice, p = l.po, c = l.compare || {};
  const unusual = l.checks.some((x) => x.check === "Price history");
  const shown = l.checks.filter((x) => x.status !== "pass" || l.status === "pass" || x.check === "Description");
  const packTag = c.pack ? `<div class="pack-tag" title="From ${esc(c.pack_source || "the packing size")}">${fmt(c.pack)} pcs/ctn · ${(c.pack_source || "").startsWith("PcsPerCtn") ? "master data" : "packing size"}</div>` : "";
  const poV = p ? c.po_view || legacyView(p, c.po_qty, c.basis, c.pack) : null;
  const invV = c.inv_view || legacyView(it, c.inv_qty, c.basis, c.pack);
  return `<tr class="${unusual ? "unusual" : ""}" style="--i:${i}">
    <td class="idx">${i + 1}</td>
    <td><div class="strong">${esc(it.description)}</div><div class="sub">${esc(it.packing_size || "")}</div>${multi && l.invoice_label ? `<span class="inv-tag">${esc(l.invoice_label)}</span>` : ""}</td>
    <td>${p ? `<div>${esc(p.description)}</div><div class="sub">${esc(p.sap_code || "")} · ${esc(p.packing_size || "")}</div>${packTag}` : '<span class="red-text">Not on the PO</span>'}</td>
    <td>${cmpCell([["Purchase order", p ? qtyText(poV) : "–"], ["Supplier invoice", qtyText(invV), checkCls(l, "Quantity")]])}</td>
    <td>${cmpCell([["Purchase order", p ? priceText(p, c.po_view) : "–"], ["Supplier invoice", priceText(it, c.inv_view), checkCls(l, "Unit price")]])}</td>
    <td>${badge(l.status)}</td>
    <td>${checksHtml(shown)}</td></tr>`;
}

function trendChip(r) {
  if (r.trend === "new") return '<span class="trend new">NEW</span>';
  if (r.trend === "unit") return '<span class="trend unit">≠ unit</span>';
  if (r.trend === "same") return '<span class="trend same">= 0%</span>';
  const up = r.trend === "up";
  return `<span class="trend ${up ? "up" : "down"} ${r.unusual ? "unusual" : ""}">${up ? "▲" : "▼"} ${r.change_pct > 0 ? "+" : ""}${fmt(r.change_pct, 1)}%</span>`;
}

// Document checks, one block per invoice when several invoices were checked together
function groupedChecks(list) {
  const groups = new Map([["", []]]);
  list.forEach((c) => { const g = c.group || ""; if (!groups.has(g)) groups.set(g, []); groups.get(g).push(c); });
  if (groups.size === 1) return checksHtml(list);
  return [...groups].filter(([, cs]) => cs.length).map(([g, cs]) => `<div class="chk-group">
    <div class="chk-head">${g ? ICON.invoice : ICON.db}<b>${esc(g || "All invoices")}</b>${badge(worstOf(cs))}</div>${checksHtml(cs)}</div>`).join("");
}

function invoicesCard(list, d) {
  return `<div class="glass card reveal" style="--d:${d}"><div class="doc-head"><span class="doc-ico inv">${ICON.invoiceL}</span><h3>Supplier invoices · ${list.length}</h3></div>
    <div class="inv-list">${list.map((v, i) => `<div class="inv-row" style="--i:${i}">
      <div><b>${esc(v.invoice_no || "No invoice no.")}</b><span class="sub">${fmtDate(v.invoice_date)} · PO ref ${esc(v.po_reference || "–")}</span>
        <span class="sub files" title="${esc((v.source_files || []).join(", "))}">${ICON.invoice} ${esc((v.source_files || []).join(", ") || "–")}</span></div>
      <div class="num"><b>${v.total_amount != null ? fmt(v.total_amount) : "–"}</b><span class="sub">${esc(v.currency || "")} · ${v.lines.length} line${v.lines.length === 1 ? "" : "s"}</span></div>
    </div>`).join("")}</div></div>`;
}

// The same item at the same price on several invoice lines is one row ("on 2 invoice lines").
// The server already merges them; this also merges checks saved before that rule.
function mergePriceRows(rows) {
  const out = [], byKey = new Map();
  for (const r of rows || []) {
    const k = [r.sap_code || r.description, r.unit, r.current_price].join("|");
    const nos = r.invoice_nos?.length ? r.invoice_nos : r.invoice_no ? [r.invoice_no] : [];
    const m = byKey.get(k);
    if (m) {
      m.lines += r.lines || 1;
      nos.forEach((n) => { if (!m.invoice_nos.includes(n)) m.invoice_nos.push(n); });
      continue;
    }
    const row = { ...r, lines: r.lines || 1, invoice_nos: [...nos] };
    byKey.set(k, row); out.push(row);
  }
  return out;
}
function priceHistoryCard(rows, pct, d) {
  rows = mergePriceRows(rows);
  if (!rows.length) return "";
  const unusual = rows.filter((r) => r.unusual).length;
  const multiInv = new Set(rows.flatMap((r) => r.invoice_nos)).size > 1;
  return `<div class="glass card reveal ${unusual ? "alarm-card" : ""}" style="--d:${d}">
    <h3 class="sec"><span class="doc-ico hist">${ICON.tag}</span>Price vs last check <small>flagged when the change is ${fmt(pct)}% or more</small>
      ${unusual ? `<span class="grow"></span><span class="badge fail pulse">${unusual} unusual</span>` : ""}</h3>
    <div class="tbl-wrap"><table class="tbl prices"><thead><tr><th>Item</th><th class="num">Last checked</th><th class="num">Current</th><th>Change</th><th>Remark</th></tr></thead><tbody>
    ${rows.map((r, i) => `<tr class="${r.unusual ? "unusual" : ""}" style="--i:${i}">
      <td><div class="strong">${esc(r.description)}</div><div class="sub">${esc(r.sap_code || "")}${multiInv && r.invoice_nos.length ? " · " + esc(r.invoice_nos.join(", ")) : ""}${r.lines > 1 ? ` · <span class="pill lines-pill" title="The same item at the same price is on ${r.lines} invoice lines - shown once">on ${r.lines} invoice lines</span>` : ""}</div></td>
      <td class="num">${r.last ? `${fmt(r.last.price)} <span class="unit">/${esc(r.last.unit || "")}</span><div class="sub">${fmtDate(r.last.date)}${r.last.invoice_no ? " · " + esc(r.last.invoice_no) : ""}</div>` : '<span class="sub">no earlier check</span>'}</td>
      <td class="num strong">${fmt(r.current_price)} <span class="unit">/${esc(r.unit || "")}</span></td>
      <td>${trendChip(r)}</td>
      <td class="remark ${r.unusual ? "red" : ""}">${esc(r.remark)}</td></tr>`).join("")}
    </tbody></table></div></div>`;
}

function renderInvoice(data, review = null) {
  inv.data = data;
  const { po, report } = data;
  const invoices = data.invoices?.length ? data.invoices : data.invoice ? [data.invoice] : [];
  const invoice = invoices[0] || { lines: [] }, multi = invoices.length > 1;
  const c = report.counts;
  setReview("#inv-review", "#view-invoice", review, "invoice");
  const unusual = report.price_history ? mergePriceRows(report.price_history).filter((r) => r.unusual).length
    : report.unusual_prices || 0;
  let d = 0;
  const outstanding = report.not_delivered?.length
    ? `<div class="glass card reveal" style="--d:${5}"><h3 class="sec">PO items not on this invoice <small>still outstanding</small></h3>
        <ul class="checks">${report.not_delivered.map((x) => `<li>${badge("info", "open")}<b>${esc(x.po.sap_code || "")}</b><span>${esc(x.po.description)}: ${fmt(x.po.qty)} ${esc(x.po.uom || "")}</span></li>`).join("")}</ul></div>` : "";
  const box = $("#inv-results");
  box.innerHTML = `
    <div class="glass card hero-card reveal ${report.overall}" style="--d:${d++}">
      <div class="hero">${statusIcon(report.overall)}
        <div><div class="eyebrow">Invoice check #${data.check_id ?? "–"} · ${fmtDateTime(data.created_at)}${multi ? ` · ${invoices.length} invoices` : ""}</div>
          <h2>${INV_TITLE[report.overall]}</h2><p class="muted">${multi ? INV_SUB[report.overall].replace("The invoice matches", "The invoices match") : INV_SUB[report.overall]}</p></div></div>
      <div class="stats">
        ${stat("Invoice lines", report.lines.length, "", 0)}${stat("Passed", c.pass + c.info, "pass", 1)}${stat("Warnings", c.warn, "warn", 2)}${stat("Failed", c.fail, "fail", 3)}${stat("Unusual prices", unusual, unusual ? "fail glow" : "", 4)}
      </div>
    </div>
    <div class="two">
      ${docCard("Purchase order", "po", ICON.sheet, [["Supplier", po.supplier_name], ["PO No.", po.po_no], ["SAP PO No.", po.sap_po_no], ["PO date", po.po_date], ["Items", po.lines.length]], d++)}
      ${multi ? invoicesCard(invoices, d++) : docCard("Supplier invoice", "inv", ICON.invoiceL, [["Supplier", invoice.supplier_name], ["Invoice No.", invoice.invoice_no], ["Invoice date", invoice.invoice_date], ["PO reference", invoice.po_reference], ["Total", invoice.total_amount != null ? `${fmt(invoice.total_amount)} ${invoice.currency || ""}` : null]].concat((invoice.source_files || []).length > 1 ? [["Files", invoice.source_files.join(", ")]] : []), d++)}
    </div>
    <div class="glass card reveal" style="--d:${d++}"><h3 class="sec">Document checks</h3>${groupedChecks(report.header_checks)}</div>
    ${priceHistoryCard(report.price_history, report.unusual_price_pct ?? 10, d++)}
    <div class="glass card reveal" style="--d:${d++}"><h3 class="sec">Line validation <small>${report.lines.length} invoice items${multi ? ` from ${invoices.length} invoices` : ""}</small>
        <span class="grow"></span><span class="legend"><i class="lg-calc"></i>worked out with PcsPerCtn</span></h3>
      <div class="tbl-wrap"><table class="tbl lines"><thead><tr><th>#</th><th>Invoice item</th><th>Matched PO item</th><th>Actual quantity</th><th>Price</th><th>Status</th><th>Checks</th></tr></thead>
      <tbody>${report.lines.map((l, i) => lineRow(l, i, multi)).join("")}</tbody></table></div></div>
    ${outstanding}`;
  animateIn(box);
  fillPackingList(data);
  if (!review) {
    if (report.overall === "pass") confetti();
    setTimeout(() => box.firstElementChild?.scrollIntoView({ behavior: REDUCED ? "auto" : "smooth", block: "start" }), 120);
  }
}

/* ---------- packing list editor ---------- */
function pcsPerCtn(pack) {
  if (!pack) return null;
  const nums = pack.split(/\s*[xX×*]\s*/).map((t) => t.trim().toLowerCase().match(/^(\d+)\s*(pcs?|pkts?|btls?|ea)?$/)).filter(Boolean).map((m) => +m[1]);
  return nums.length ? nums.reduce((a, b) => a * b, 1) : null;
}
// Packing list rule: Qty (Ctn) = whole cartons, Qty (Pcs) = only the loose pieces of a part carton.
// 6.3 ctn at 30/ctn -> [6, 9]; 110 ctn -> [110, null]. Checks saved before this rule stored the SAME quantity
// in both columns (110 ctn and 6600 pcs) - that pair is read as one quantity, otherwise ctn + loose pcs are added.
function cartonsAndLoose(ctn, pcs, per, savedRow = false) {
  if (!per || (ctn == null && pcs == null)) return [ctn, pcs];
  const samePair = savedRow && ctn != null && pcs != null && Math.abs(ctn * per - pcs) < 0.01;
  const total = samePair ? pcs : (ctn || 0) * per + (pcs || 0);
  const t = Math.round(total * 1e4) / 1e4;
  const whole = Math.floor(t / per + 1e-9), left = Math.round((t - whole * per) * 100) / 100;
  return [whole, left || null];
}

function fillPackingList(data) {
  const pl = data.packing_list || data.report.packing_list_draft;
  const h = pl.header;
  $("#h-supplier").value = h.supplier_name || "";
  $("#h-po").value = h.po_no || "";
  $("#h-sappo").value = h.sap_po_no || "";
  $("#h-remark").value = h.remark || "";
  $("#h-deli").value = h.deli_date || new Date().toISOString().slice(0, 10);
  const temp = h.storage_temperature || "Dry", tSel = $("#h-temp");
  if (![...tSel.options].some((o) => o.value === temp)) tSel.add(new Option(temp, temp));  // e.g. from master data
  tSel.value = temp;
  $("#pl-rows").innerHTML = "";
  pl.lines.forEach(addRow);
  totals();
  resetDeliNoteState();
  $("#override-wrap").classList.toggle("hidden", data.report.overall !== "fail");
  $("#override").checked = false;
  $("#pl-saved").textContent = data.packing_list_at ? `last generated ${fmtDateTime(data.packing_list_at)}` : "";
  const pl$ = $("#pl");
  pl$.classList.remove("hidden", "reveal"); void pl$.offsetWidth; pl$.classList.add("reveal"); pl$.style.setProperty("--d", 6);
}
function addRow(l = {}) {
  const tr = document.createElement("tr");
  tr.style.setProperty("--i", $("#pl-rows").children.length);
  const v = (x) => esc(x ?? "");
  tr.innerHTML = `
    <td><input data-k="sap_code" value="${v(l.sap_code)}"></td>
    <td><input data-k="description" value="${v(l.description)}"></td>
    <td><input data-k="packing_size" value="${v(l.packing_size)}"></td>
    <td><input data-k="mfg_date" type="date" value="${v(l.mfg_date)}"></td>
    <td><input data-k="exp_date" type="date" value="${v(l.exp_date)}"></td>
    <td><input data-k="qty_ctn" type="number" step="any" min="0" value="${v(l.qty_ctn)}" style="text-align:right"></td>
    <td><input data-k="qty_pcs" type="number" step="any" min="0" value="${v(l.qty_pcs)}" style="text-align:right"></td>
    <td><input data-k="remarks" value="${v(l.remarks)}"></td>
    <td><button class="icon-btn" title="Remove row" aria-label="Remove row">${ICON.trash}</button></td>`;
  tr.querySelector("button").addEventListener("click", () => { tr.style.transition = "opacity .3s, transform .3s"; tr.style.opacity = 0; tr.style.transform = "translateX(30px)"; setTimeout(() => { tr.remove(); totals(); }, 300); });
  const get = (k) => tr.querySelector(`[data-k="${k}"]`);
  // Pieces per carton: master data PcsPerCtn from the check, else the packing size typed in the row
  tr.dataset.pack = l.pcs_per_ctn ?? "";
  const per = () => +tr.dataset.pack || pcsPerCtn(get("packing_size").value);
  const hint = () => { const p = per(); get("qty_pcs").title = p ? `Loose pieces of a part carton only (${p} pcs per carton)` : "Loose pieces"; };
  // Qty (Ctn) = whole cartons, Qty (Pcs) = loose pieces only: 6.3 ctn at 30/ctn -> 6 ctn + 9 pcs, 75 pcs -> 2 ctn + 15 pcs
  const split = () => {
    const p = per(), cIn = get("qty_ctn").value.trim(), pIn = get("qty_pcs").value.trim();
    if (p && (cIn !== "" || pIn !== "")) {
      const c = parseFloat(cIn) || 0, q = parseFloat(pIn) || 0;
      const [w, lft] = cartonsAndLoose(c, q, p);  // typed loose pcs are added to the cartons
      if (w !== c || (lft || 0) !== q || cIn === "") {
        get("qty_ctn").value = w;
        get("qty_pcs").value = lft ?? "";
        tr.classList.remove("flash"); void tr.offsetWidth; tr.classList.add("flash");
      }
    }
    totals();
  };
  ["qty_ctn", "qty_pcs"].forEach((k) => { get(k).addEventListener("input", totals); get(k).addEventListener("change", split); });
  get("packing_size").addEventListener("change", hint);
  hint();
  // Rows from checks saved before the whole-carton rule: convert on load
  const p0 = per();
  if (p0 && (l.qty_ctn != null || l.qty_pcs != null)) {
    const [w, lft] = cartonsAndLoose(l.qty_ctn, l.qty_pcs, p0, true);
    get("qty_ctn").value = w ?? "";
    get("qty_pcs").value = lft ?? "";
  }
  $("#pl-rows").appendChild(tr);
}
function readRows() {
  return $$("#pl-rows tr").map((tr) => {
    const o = {};
    tr.querySelectorAll("input").forEach((i) => {
      const k = i.dataset.k, val = i.value.trim();
      o[k] = k === "qty_ctn" || k === "qty_pcs" ? (val === "" ? null : Number(val)) : k.endsWith("_date") ? val || null : val;
    });
    o.pcs_per_ctn = +tr.dataset.pack || null;
    return o;
  });
}
function totals() {
  const rows = readRows();
  $("#tot-ctn").textContent = fmt(rows.reduce((s, r) => s + (r.qty_ctn || 0), 0));
  $("#tot-pcs").textContent = fmt(rows.reduce((s, r) => s + (r.qty_pcs || 0), 0));
}
$("#btn-add").addEventListener("click", () => addRow());

/* ---------------------------------------------------------------- Packing list: MFG/EXP dates from deli notes */
// Upload one or more deli notes (PDF, photo or Excel/CSV). Each item on them gets one row per MFG/EXP batch with
// that batch's quantity; items not on the deli notes keep their rows; remarks typed earlier are kept. Undo restores.
let plUndo = null;
const DN_FILES = /\.(pdf|png|jpe?g|webp|xlsx|xlsm|csv)$/i;
function resetDeliNoteState() { plUndo = null; $("#pl-dn-undo").classList.add("hidden"); $("#pl-dn-status").textContent = ""; }
function setPackingRows(rows) { $("#pl-rows").innerHTML = ""; rows.forEach(addRow); totals(); }
$("#btn-pl-dn").addEventListener("click", () => {
  if (!inv.data?.po) { toast("Run or open an invoice check first", "warn"); return; }
  $("#pl-dn-file").click();
});
$("#pl-dn-file").addEventListener("change", async (e) => {
  const files = [...e.target.files];
  e.target.value = "";
  if (!files.length) return;
  const bad = files.filter((f) => !DN_FILES.test(f.name));
  if (bad.length) { toast(`Not a PDF, photo or Excel/CSV file: ${bad.map((f) => f.name).join(", ")}`, "fail", 7000); return; }
  const fd = new FormData();
  files.forEach((f) => fd.append("do_files", f));
  fd.append("po_json", JSON.stringify(inv.data.po));
  const btn = $("#btn-pl-dn");
  btn.disabled = true; btn.classList.add("busy");
  $("#pl-dn-text").textContent = `AI is reading ${files.length} deli note${files.length > 1 ? "s" : ""}…`;
  try { applyDeliNoteRows(await api.form("/api/packing-list/deli-notes", fd)); }
  catch (err) { toast(err.message, "fail", 8000); }
  finally { btn.disabled = false; btn.classList.remove("busy"); $("#pl-dn-text").textContent = "Add deli note"; }
});
function applyDeliNoteRows(r) {
  const notes = r.deli_notes.filter((d) => !d.skipped).map((d) => d.do_no).join(", ");
  const twice = r.deli_notes.filter((d) => d.skipped);
  if (twice.length) toast(`${twice.map((d) => d.file || d.do_no).join(", ")}: same deli note number as another file - counted once`, "info", 8000);
  const dated = new Set(r.items.filter((i) => i.dated).map((i) => i.po_index));
  const newRows = r.rows.filter((x) => dated.has(x.po_index));
  if (r.unmatched.length) toast(`${r.unmatched.length} deli note line(s) not on this PO: ${r.unmatched.map((u) => u.description).join(", ")}`, "warn", 9000);
  if (!newRows.length) {
    toast(r.rows.length ? `No MFG/EXP dates found on ${notes} - rows not changed` : `None of the PO items were found on ${notes}`, "warn", 8000);
    return;
  }
  const keyOf = (x) => (x.sap_code || x.description || "").trim().toLowerCase();
  const byKey = new Map();
  newRows.forEach((x) => { const k = keyOf(x); if (!byKey.has(k)) byKey.set(k, []); byKey.get(k).push(x); });
  const before = readRows(), out = [], done = new Set();
  for (const row of before) {                                  // keep the table's order
    const k = keyOf(row);
    if (!byKey.has(k)) { out.push(row); continue; }
    if (done.has(k)) continue;                                 // the item's other old rows are replaced too
    done.add(k);
    const remarks = [...new Set(before.filter((o) => keyOf(o) === k && o.remarks).map((o) => o.remarks))].join("; ");
    byKey.get(k).forEach((x, i) => out.push({ ...x, remarks: i === 0 ? remarks : "" }));
  }
  for (const [k, list] of byKey) if (!done.has(k)) out.push(...list);   // items only on the deli notes
  plUndo = before;
  setPackingRows(out);
  $("#pl-dn-status").textContent = `Dates from ${notes}`;
  $("#pl-dn-undo").classList.remove("hidden");
  const several = [...byKey.values()].filter((l) => l.length > 1).length;
  const noDates = r.items.filter((i) => !i.dated).map((i) => i.description);
  toast(`MFG/EXP dates filled for ${byKey.size} item${byKey.size > 1 ? "s" : ""} from ${notes}` +
        (several ? ` · ${several} in several batches (one row each)` : ""), "pass", 8000);
  if (noDates.length) toast(`No dates on the deli note for: ${noDates.join(", ")} - those rows were kept`, "warn", 9000);
}
$("#pl-dn-undo").addEventListener("click", () => {
  if (!plUndo) return;
  setPackingRows(plUndo);
  resetDeliNoteState();
  toast("Packing list rows put back as they were", "info");
});
// The packing list as on screen (header + rows), after the same warnings for Generate and Send email;
// null when the user stops at a warning. `verb` completes "... to generate anyway" / "Generate anyway?".
function packingListRequest(verb) {
  if (inv.data && inv.data.report.overall === "fail" && !$("#override").checked) {
    toast(`Validation failed. Fix the discrepancies, or tick the confirmation box to ${verb} anyway.`, "warn", 6000);
    $("#override-wrap").animate([{ transform: "translateX(0)" }, { transform: "translateX(-8px)" }, { transform: "translateX(8px)" }, { transform: "translateX(0)" }], { duration: 400 });
    return null;
  }
  const lines = readRows().filter((r) => r.description || r.sap_code);
  if (!lines.length) { toast("The packing list has no rows yet.", "warn"); return null; }
  const missing = lines.filter((r) => !r.mfg_date || !r.exp_date || (r.qty_ctn == null && r.qty_pcs == null)).length;
  const Verb = verb[0].toUpperCase() + verb.slice(1);
  if (missing && !confirm(`${missing} row(s) are missing MFG/EXP date or quantity. ${Verb} anyway?`)) return null;
  return {
    header: { supplier_name: $("#h-supplier").value, po_no: $("#h-po").value, sap_po_no: $("#h-sappo").value, remark: $("#h-remark").value, deli_date: $("#h-deli").value, storage_temperature: $("#h-temp").value },
    lines, check_id: inv.data?.check_id ?? null,
  };
}
$("#btn-gen").addEventListener("click", async () => {
  const body = packingListRequest("generate");
  if (!body) return;
  const lines = body.lines;
  const btn = $("#btn-gen");
  btn.disabled = true;
  try {
    const res = await api.post("/api/packing-list", body);
    const blob = await res.blob();
    const name = (res.headers.get("Content-Disposition") || "").match(/filename="(.+)"/)?.[1] || "Packing List.xlsx";
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    toast(`${name} downloaded${body.check_id ? " and saved to history" : ""}`, "pass");
    if (body.check_id) { $("#pl-saved").textContent = `last generated ${fmtDateTime(new Date().toISOString())}`; inv.data.packing_list = { header: body.header, lines }; }
  } catch (e) { toast(e.message, "fail"); } finally { btn.disabled = false; }
});

/* ---------------------------------------------------------------- Send the packing list by email */
// The server makes the Excel from the table on screen and attaches it, so nobody has to generate it first.
const mailState = { enabled: false, from: "", body: null };
const MAIL_KEY = "lo-mail-recipients";                       // last To / CC, remembered in this browser only
const MAIL_RE = /^[^\s@<>(),;:"]+@[^\s@<>(),;:"]+\.[A-Za-z]{2,}$/;
const splitEmails = (s) => s.split(/[,;\n]+/).map((x) => x.trim()).filter(Boolean);
const badEmails = (list) => list.filter((a) => !MAIL_RE.test(a.replace(/^.*<(.+)>\s*$/, "$1")));
function plFileName(h) {
  const po = (h.po_no || h.sap_po_no || "PO").replace(/[^A-Za-z0-9_-]/g, "") || "PO";
  const d = new Date(), p = (n) => String(n).padStart(2, "0");
  return `Packing List_${po}_${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}.xlsx`;
}
function mailError(msg) { $("#mail-err").textContent = msg; $("#mail-err").classList.toggle("hidden", !msg); }
$("#btn-mail").addEventListener("click", () => {
  const body = packingListRequest("email it");
  if (!body) return;
  mailState.body = body;
  const h = body.header, po = h.po_no || h.sap_po_no;
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(MAIL_KEY) || "{}"); } catch { /* storage blocked */ }
  if (!$("#mail-to").value) $("#mail-to").value = saved.to || "";
  if (!$("#mail-cc").value) $("#mail-cc").value = saved.cc || "";
  $("#mail-subject").value = ["Packing List", po ? `PO ${po}` : "", h.supplier_name].filter(Boolean).join(" - ");
  $("#mail-msg").value = `Dear team,\n\nPlease find attached the packing list${po ? ` for PO ${po}` : ""}${h.supplier_name ? ` (${h.supplier_name})` : ""}.\n\nThank you.`;
  $("#mail-file").textContent = plFileName(h);
  const ctn = body.lines.reduce((s, r) => s + (r.qty_ctn || 0), 0);
  $("#mail-lines").textContent = `${body.lines.length} item${body.lines.length === 1 ? "" : "s"} · ${fmt(ctn)} ctn`;
  $("#mail-from").textContent = mailState.from ? `From: ${mailState.from}` : "";
  $("#mail-off").classList.toggle("hidden", mailState.enabled);
  $("#mail-send").disabled = !mailState.enabled;
  mailError("");
  $("#mail-dlg").showModal();
  $("#mail-to").focus();
});
const closeMail = () => $("#mail-dlg").close();
$("#mail-close").addEventListener("click", closeMail);
$("#mail-cancel").addEventListener("click", closeMail);
$("#mail-dlg").addEventListener("click", (e) => { if (e.target === e.currentTarget) closeMail(); });   // click outside
$("#mail-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const to = splitEmails($("#mail-to").value), cc = splitEmails($("#mail-cc").value);
  if (!to.length) { mailError("Enter at least one email address to send to."); $("#mail-to").focus(); return; }
  const bad = badEmails([...to, ...cc]);
  if (bad.length) { mailError(`Not an email address: ${bad.join(", ")}`); return; }
  mailError("");
  const btn = $("#mail-send");
  btn.disabled = true; btn.classList.add("sending"); $("#mail-send-text").textContent = "Sending…";
  try {
    const r = await (await api.post("/api/packing-list/email", {
      to, cc, subject: $("#mail-subject").value, message: $("#mail-msg").value, packing_list: mailState.body,
    })).json();
    try { localStorage.setItem(MAIL_KEY, JSON.stringify({ to: $("#mail-to").value, cc: $("#mail-cc").value })); } catch { /* storage blocked */ }
    closeMail();
    toast(`Packing list sent to ${r.to.join(", ")}${r.cc.length ? ` · cc ${r.cc.join(", ")}` : ""}`, "pass", 7000);
    const b = mailState.body;
    if (b.check_id && inv.data) { $("#pl-saved").textContent = `last emailed ${fmtDateTime(new Date().toISOString())}`; inv.data.packing_list = { header: b.header, lines: b.lines }; }
  } catch (err) { mailError(err.message); }
  finally { btn.disabled = !mailState.enabled; btn.classList.remove("sending"); $("#mail-send-text").textContent = "Send"; }
});

/* ================================================================ DELIVERY CHECK */
// Step 1: supplier invoice vs deli note, item by item. Step 2: the delivered (deli note) quantities are deducted
// from the PO, also when the invoice differs (partial delivery). Step 3: the next delivery continues from the
// remaining balance until the PO reaches 100%.
const dl = { mode: "upload", po: null, dos: [], invoices: [], data: null };
$$("#po-mode button").forEach((b) => b.addEventListener("click", () => setPoMode(b.dataset.mode)));
function setPoMode(m) {
  dl.mode = m;
  $$("#po-mode button").forEach((b) => b.classList.toggle("active", b.dataset.mode === m));
  $("#po-upload-wrap").classList.toggle("hidden", m !== "upload");
  $("#po-history-wrap").classList.toggle("hidden", m !== "history");
  moveInk(); updDelBtn();
  if (m === "history") loadPoStatus();
}
makeDrop($("#drop-dpo"), { onChange: (f) => { dl.po = f; setSingleFile($("#drop-dpo"), f); updDelBtn(); } });
// A drop zone that takes several files, shown as removable chips
function fileDrop(key, dropSel, chipsSel, countSel, icon, cls = "") {
  const render = () => {
    const files = dl[key];
    $(chipsSel).innerHTML = files.map((f, i) => `<span class="chip ${cls}" style="--i:${i}">${icon} ${esc(f.name)}<button class="chip-x" data-i="${i}" aria-label="Remove ${esc(f.name)}">×</button></span>`).join("");
    $(dropSel).classList.toggle("has", files.length > 0);
    $(countSel).textContent = files.length > 1 ? `· ${files.length} files` : "";
  };
  makeDrop($(dropSel), {
    multiple: true,
    onChange: (files) => {
      files.forEach((f) => { if (!dl[key].some((x) => x.name === f.name && x.size === f.size)) dl[key].push(f); });
      render(); updDelBtn();
    },
  });
  $(chipsSel).addEventListener("click", (e) => {
    const x = e.target.closest(".chip-x");
    if (!x) return;
    e.stopPropagation();
    dl[key].splice(+x.dataset.i, 1);
    render(); updDelBtn();
  });
  return render;
}
const renderDinvChips = fileDrop("invoices", "#drop-dinv", "#dinv-chips", "#dinv-count", ICON.invoice, "pink");
const renderDoChips = fileDrop("dos", "#drop-do", "#do-chips", "#do-count", ICON.truck);
$("#po-select").addEventListener("change", () => { updDelBtn(); loadPoStatus(); });
function updDelBtn() {
  $("#btn-track").disabled = !(dl.invoices.length && dl.dos.length && (dl.mode === "upload" ? dl.po : $("#po-select").value));
}

async function loadPOs() {
  try {
    const list = await api.get("/api/pos");
    const sel = $("#po-select"), cur = sel.value;
    sel.innerHTML = list.length
      ? list.map((p) => `<option value="${p.id}">${esc(p.po_no || p.sap_po_no)}${p.supplier ? " · " + esc(p.supplier) : ""} · ${fmtDate(p.created_at)}</option>`).join("")
      : '<option value="">No saved POs yet - upload one first</option>';
    if (cur && list.some((p) => String(p.id) === cur)) sel.value = cur;
    updDelBtn();
    if (dl.mode === "history") loadPoStatus();
  } catch { /* ignore */ }
}

// How much of the selected PO is delivered so far - shown before the next delivery is checked
async function loadPoStatus() {
  const box = $("#po-status"), id = $("#po-select").value;
  if (!id) { box.innerHTML = ""; return; }
  try {
    const s = await api.get(`/api/po-status/${id}`);
    if ($("#po-select").value !== id) return;  // the selection changed meanwhile
    const p = Math.min(s.progress || 0, 100), done = (s.progress || 0) >= 100;
    box.innerHTML = `<div class="bar ${done ? "complete" : ""}"><i data-w="${p}"></i></div>
      <div class="ps-text"><b>${fmt(s.progress, 1)}%</b> delivered · ${s.deliveries} deli note${s.deliveries === 1 ? "" : "s"} so far${s.totals ? ` · <b>${fmt(s.totals.remaining_pcs)}</b> pcs to go` : ""}</div>
      ${done ? '<div class="ps-done">✓ Fully delivered - another delivery would be an over-delivery</div>' : ""}`;
    animateIn(box);
  } catch { box.innerHTML = ""; }
}

$("#btn-track").addEventListener("click", async () => {
  const fd = new FormData();
  dl.invoices.forEach((f) => fd.append("invoice_files", f));
  dl.dos.forEach((f) => fd.append("do_files", f));
  if (dl.mode === "upload") fd.append("po_file", dl.po); else fd.append("po_check_id", $("#po-select").value);
  fd.append("include_history", $("#inc-hist").checked ? "true" : "false");
  $("#btn-track").disabled = true;
  scan.start("AI is checking the delivery", [
    dl.mode === "upload" ? "Reading the purchase order" : "Loading the saved purchase order",
    `Reading the supplier invoice${dl.invoices.length > 1 ? "s" : ""}`,
    `Reading the deli note${dl.dos.length > 1 ? "s" : ""}`,
    "Step 1: invoice vs deli note, item by item",
    "Step 2: deducting the delivered quantities from the PO",
  ]);
  try {
    const data = await api.form("/api/delivery-check", fd);
    await scan.stop(true);
    renderDelivery(data);
    toast(`Delivery check #${data.check_id} saved to history`, "pass");
    const differ = data.report.reconcile_summary?.differ;
    if (differ) toast(`${differ} item(s): invoice and deli note differ - delivered quantities deducted, check the invoice`, "warn", 8000);
    if (data.report.states.over) toast(`${data.report.states.over} item(s) over-delivered`, "fail", 7000);
    refreshHistCount();
  } catch (e) {
    await scan.stop(false);
    toast(e.message, "fail", 8000);
  } finally { updDelBtn(); }
});

const STATE_LABEL = { complete: "Complete", partial: "In progress", open: "Not delivered", over: "Over-delivered", unknown: "Check PO" };
function itemRow(it, i) {
  const alt = (a) => (a ? `<div class="sub">≈ ${fmt(a.qty)} ${a.unit}</div>` : "");
  const w = Math.min(it.progress ?? 0, 100);
  const remCls = it.remaining == null ? "" : it.remaining > 0 ? "warn-text" : it.remaining < 0 ? "red-text" : "ok-text";
  return `<tr class="${it.state === "over" ? "unusual" : ""}" style="--i:${i}">
    <td><div class="strong">${esc(it.description)}</div><div class="sub">${esc(it.sap_code || "")}${it.packing_size ? " · " + esc(it.packing_size) : ""}</div></td>
    <td class="num">${fmt(it.ordered)} <span class="unit">${esc(it.unit)}</span>${alt(it.ordered_alt)}</td>
    <td><div class="dchips">${it.deliveries.length ? it.deliveries.map((d) => `<span class="dchip ${d.source}" title="${d.source === "history" ? "Saved earlier" : "This delivery"}${d.do_date ? " · " + fmtDate(d.do_date) : ""}">${d.source === "history" ? "⟲ " : ""}${esc(d.do_no)}: <b>${fmt(d.qty)}</b></span>`).join("") : '<span class="sub">none yet</span>'}</div></td>
    <td class="num strong">${fmt(it.delivered)} <span class="unit">${esc(it.unit)}</span>${alt(it.delivered_alt)}</td>
    <td class="num ${remCls}">${fmt(it.remaining)} <span class="unit">${esc(it.unit)}</span>${alt(it.remaining_alt)}</td>
    <td><div class="bar ${it.state === "complete" ? "complete" : it.state === "over" ? "over" : ""}"><i data-w="${w}"></i></div>
      <div class="bar-label"><span>${fmt(it.progress, 1)}%</span><span class="sub ${it.state === "over" ? "red-text" : ""}">${esc(it.remark)}</span></div></td>
    <td>${badge(it.status, STATE_LABEL[it.state])}</td></tr>`;
}

// Step 1 table: what the supplier invoice says vs what the deli note says, per PO item
const RECON_LABEL = { match: "Agree", mismatch: "Qty differs", no_invoice: "Not on invoice", no_deli: "Not on deli note", unknown: "Check" };
function reconSide(descs, q, alt, unit, docs, written) {
  if (!descs.length) return '<span class="red-text">Missing</span>';
  return `<div class="rs-desc">${descs.map(esc).join("<br>")}</div>
    <div class="rs-qty">${q == null ? "–" : fmt(q)} <span class="unit">${esc(unit)}</span>${alt ? ` <span class="sub">≈ ${fmt(alt.qty)} ${alt.unit}</span>` : ""}</div>
    ${written ? `<div class="sub rs-written" title="The quantity as written on the document">written: ${esc(written)}</div>` : ""}
    <div class="sub">${docs.map(esc).join(", ")}</div>`;
}
function reconcileCard(r, d) {
  if (!r.invoice_check) {
    return r.header_checks?.length ? `<div class="glass card reveal" style="--d:${d}"><h3 class="sec">Checks</h3>${checksHtml(r.header_checks)}</div>` : "";
  }
  const s = r.reconcile_summary;
  return `<div class="glass card reveal ${s.differ ? "alarm-card" : ""}" style="--d:${d}">
    <h3 class="sec"><span class="step-no">1</span>Supplier invoice <span class="vs">⇄</span> Deli note <small>${s.match} of ${s.items} items agree</small>
      <span class="grow"></span>${s.differ ? `<span class="badge warn pulse">${s.differ} differ</span>` : badge("pass", "all agree")}</h3>
    ${r.header_checks?.length ? checksHtml(r.header_checks) : ""}
    <div class="tbl-wrap"><table class="tbl recon"><thead><tr><th>PO item</th><th>Supplier invoice</th><th>Deli note</th><th>Description</th><th>Quantity</th><th>PO balance</th></tr></thead><tbody>
    ${r.reconcile.map((x, i) => `<tr class="${x.status === "fail" ? "unusual" : ""}" style="--i:${i}">
      <td><div class="strong">${esc(x.description)}</div><div class="sub">${esc(x.sap_code || "")}${x.pack ? ` · ${fmt(x.pack)} pcs/ctn` : ""}</div></td>
      <td>${reconSide(x.invoice_desc, x.invoice_qty, x.invoice_alt, x.unit, x.invoices, x.invoice_written)}</td>
      <td>${reconSide(x.deli_desc, x.deli_qty, x.deli_alt, x.unit, x.deli_notes, x.deli_written)}</td>
      <td>${x.desc_state ? badge(x.desc_status, x.desc_state) : '<span class="sub">–</span>'}</td>
      <td>${badge(x.status, RECON_LABEL[x.state])}<div class="sub recon-note">${esc(x.note)}</div></td>
      <td>${x.counted ? `<span class="ded yes">✓ Deducted</span>${x.deli_qty != null ? `<div class="sub">${fmt(x.deli_qty)} ${esc(x.unit)} delivered</div>` : ""}` : '<span class="ded no">✕ Not deducted</span>'}</td></tr>`).join("")}
    </tbody></table></div></div>`;
}

// Horizontal document rows: identity on the left, checks on the right
function doCard(d, i) {
  const all = d.lines && d.matched === d.lines;
  return `<div class="glass card do-card ${d.skipped ? "skipped" : ""}" style="--i:${i}">
    <div class="do-meta">
      <span class="doc-ico do">${ICON.truckL}</span>
      <div class="do-id"><b>${esc(d.do_no)}</b><span class="sub">Deli note · ${fmtDate(d.do_date)}</span></div>
      <div class="do-tags">${badge(d.status)}<span class="pill ${all ? "ok" : "partial"}">${d.matched}/${d.lines} lines on PO</span>${d.counted != null && !d.skipped ? `<span class="pill ${d.counted === d.matched ? "ok" : "partial"}">${d.counted} deducted</span>` : ""}</div>
      ${d.file ? `<div class="do-file" title="${esc(d.file)}">${ICON.invoice}<span>${esc(d.file)}</span></div>` : ""}
    </div>
    <div class="do-body">${checksHtml(d.checks)}</div>
  </div>`;
}
function invCard(v, i) {
  const files = (v.files || []).join(", ");
  return `<div class="glass card do-card inv" style="--i:${i}">
    <div class="do-meta">
      <span class="doc-ico inv">${ICON.invoiceL}</span>
      <div class="do-id"><b>${esc(v.invoice_no)}</b><span class="sub">Invoice · ${fmtDate(v.invoice_date)}${v.total != null ? ` · ${fmt(v.total)} ${esc(v.currency || "")}` : ""}</span></div>
      <div class="do-tags">${badge(v.status)}<span class="pill ${v.matched === v.lines ? "ok" : "partial"}">${v.matched}/${v.lines} lines on PO</span></div>
      ${files ? `<div class="do-file" title="${esc(files)}">${ICON.invoice}<span>${esc(files)}</span></div>` : ""}
    </div>
    <div class="do-body">${checksHtml(v.checks)}</div>
  </div>`;
}
function prevDoCard(d, i) {
  return `<div class="glass card do-card prev" style="--i:${i}">
    <div class="do-meta">
      <span class="doc-ico hist">${ICON.clock}</span>
      <div class="do-id"><b>${esc(d.do_no)}</b><span class="sub">${fmtDate(d.do_date)}</span></div>
      <div class="do-tags">${badge("info", "earlier delivery")}</div>
    </div>
    <div class="do-body"><p class="muted" style="margin:0">Checked on ${fmtDate(d.saved_at)} in delivery check #${d.check_id}. Its quantities are already deducted from the PO.</p></div>
  </div>`;
}

// Step 3: carry on with the next delivery for the same PO until it reaches 100%
function nextCard(r, d) {
  const done = r.progress >= 100 && !r.states.over;
  const left = r.totals ? `${fmt(r.totals.remaining_pcs)} pcs` : `${r.items.filter((it) => it.state !== "complete").length} item(s)`;
  return `<div class="glass card next-card reveal ${done ? "done" : ""}" style="--d:${d}">
    <span class="step-no big">${done ? "✓" : "3"}</span>
    <div class="grow">${done
      ? "<h3>PO fully delivered</h3><p class=\"muted\">Every item reached 100%. No more deliveries are expected for this PO.</p>"
      : `<h3>Next delivery</h3><p class="muted">${left} still to be delivered (${fmt(r.progress, 1)}% done). When the supplier delivers again, check that invoice and deli note - they are deducted from this balance.</p>`}</div>
    ${done ? "" : '<button class="btn-primary" data-act="next-delivery">+ Add next delivery</button>'}
  </div>`;
}
$("#del-results").addEventListener("click", (e) => { if (e.target.closest("[data-act=next-delivery]")) nextDelivery(); });
async function nextDelivery() {
  const checkId = dl.data?.check_id, po = dl.data?.po || {};
  const poNo = po.po_no || po.sap_po_no || "";
  dl.invoices = []; dl.dos = [];
  renderDinvChips(); renderDoChips();
  resetView("delivery");
  setPoMode("history");
  await loadPOs();
  const sel = $("#po-select"), opts = [...sel.options];
  const opt = opts.find((o) => o.value === String(checkId)) || opts.find((o) => poNo && o.textContent.startsWith(poNo));
  if (opt) sel.value = opt.value;
  updDelBtn(); loadPoStatus();
  toast(`Upload the next supplier invoice and deli note for PO ${poNo}`, "info", 6000);
}

function renderDelivery(data, review = null) {
  dl.data = data;
  const { po, report: r } = data;
  setReview("#del-review", "#view-delivery", review, "delivery");
  const p = r.progress ?? 0, C = 2 * Math.PI * 64, st = r.states;
  const nDo = r.dos.filter((x) => !x.skipped).length, nInv = (r.invoices || []).length;
  const docs = `${nInv ? `${nInv} invoice${nInv === 1 ? "" : "s"} + ` : ""}${nDo} deli note${nDo === 1 ? "" : "s"} checked`;
  const box = $("#del-results");
  box.innerHTML = `
    <div class="glass card hero-card reveal ${r.overall}">
      <div class="hero">
        <div class="ring"><svg viewBox="0 0 160 160"><defs><linearGradient id="rg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#22d3ee"/><stop offset=".5" stop-color="#8b5cf6"/><stop offset="1" stop-color="#f472b6"/></linearGradient></defs>
          <circle class="track" cx="80" cy="80" r="64"/><circle class="val" cx="80" cy="80" r="64" stroke-dasharray="${C}" stroke-dashoffset="${C}" data-ring="${C * (1 - Math.min(p, 100) / 100)}"/></svg>
          <div class="center"><div><b data-count="${p}" data-dec="1" data-suffix="%">0%</b><span>delivered</span></div></div></div>
        <div><div class="eyebrow">Delivery check #${data.check_id ?? "–"} · ${fmtDateTime(data.created_at)}</div>
          <h2>${esc(r.headline)}</h2>
          <p class="muted">PO <b>${esc(po.po_no || po.sap_po_no || "–")}</b>${po.supplier_name ? " · " + esc(po.supplier_name) : ""} · ${docs}${r.previous_dos.length ? ` + ${r.previous_dos.length} earlier deli note${r.previous_dos.length === 1 ? "" : "s"}` : ""}</p>
          ${r.totals ? `<div class="totals"><span>Ordered <b>${fmt(r.totals.ordered_pcs)}</b> pcs</span><span>Delivered <b>${fmt(r.totals.delivered_pcs)}</b> pcs</span><span>Remaining <b>${fmt(r.totals.remaining_pcs)}</b> pcs</span></div>` : ""}
        </div>
      </div>
      <div class="stats">${stat("PO items", r.items.length, "", 0)}${stat("Completed", st.complete, "pass", 1)}${stat("In progress", st.partial, "info", 2)}${stat("Not delivered", st.open, "", 3)}${r.invoice_check ? stat("Invoice ≠ deli note", r.reconcile_summary.differ, r.reconcile_summary.differ ? "warn" : "", 4) : stat("Over-delivered", st.over, st.over ? "fail glow" : "", 4)}</div>
    </div>
    ${reconcileCard(r, 1)}
    <div class="glass card reveal" style="--d:2"><h3 class="sec">${r.invoice_check ? '<span class="step-no">2</span>' : ""}Purchase order balance <small>delivered quantities deducted, including earlier deliveries</small></h3>
      <div class="tbl-wrap"><table class="tbl prog"><thead><tr><th>Item</th><th class="num">Ordered</th><th>Deliveries</th><th class="num">Delivered</th><th class="num">Remaining</th><th style="min-width:210px">Progress</th><th>Status</th></tr></thead>
      <tbody>${r.items.map(itemRow).join("")}</tbody></table></div></div>
    ${nextCard(r, 3)}
    <h3 class="sec reveal" style="--d:4;margin-top:6px">Documents</h3>
    <div class="do-grid">${(r.invoices || []).map(invCard).join("")}${r.dos.map((x, i) => doCard(x, i + nInv)).join("")}${r.previous_dos.map((x, i) => prevDoCard(x, i + nInv + r.dos.length)).join("")}</div>
    ${r.unmatched.length ? `<div class="glass card reveal alarm-card" style="--d:5"><h3 class="sec">Items not on the PO</h3>
      <ul class="checks">${r.unmatched.map((u) => `<li>${badge("fail")}<b>${esc(u.source ? u.source + " " : "")}${esc(u.do_no)}</b><span>${esc(u.description)}: ${fmt(u.qty)} ${esc(u.uom || "")} (${esc(u.reason)})</span></li>`).join("")}</ul></div>` : ""}`;
  animateIn(box);
  if (!review) {
    if (r.items.length && st.complete === r.items.length) confetti();
    setTimeout(() => box.firstElementChild?.scrollIntoView({ behavior: REDUCED ? "auto" : "smooth", block: "start" }), 120);
  }
}

/* ================================================================ HISTORY */
const hist = { kind: "", q: "", list: [], loaded: false };
let qTimer = null;
$("#hist-q").addEventListener("input", (e) => { clearTimeout(qTimer); qTimer = setTimeout(() => { hist.q = e.target.value; loadHistory(); }, 250); });
$$("#hist-filter .fchip").forEach((b) => b.addEventListener("click", () => {
  $$("#hist-filter .fchip").forEach((x) => x.classList.toggle("active", x === b));
  hist.kind = b.dataset.kind; loadHistory();
}));

async function loadHistory() {
  const grid = $("#hgrid");
  if (!hist.loaded) grid.innerHTML = Array.from({ length: 6 }, () => '<div class="skeleton"></div>').join("");
  try {
    hist.list = await api.get(`/api/history?kind=${hist.kind}&q=${encodeURIComponent(hist.q)}`);
    hist.loaded = true;
    renderHistory();
  } catch (e) { toast(e.message, "fail"); }
}

function histCard(h, i) {
  const s = h.summary || {}, isInv = h.kind === "invoice";
  const body = isInv
    ? `<div class="hc-stats"><span><b>${s.lines ?? "–"}</b>lines</span><span class="ok-text"><b>${(s.pass || 0) + (s.info || 0)}</b>ok</span><span class="warn-text"><b>${s.warn || 0}</b>warn</span><span class="red-text"><b>${s.fail || 0}</b>fail</span></div>
       ${s.unusual ? `<div class="hc-alert">⚠ ${s.unusual} unusual price change${s.unusual > 1 ? "s" : ""}</div>` : ""}`
    : `<div class="hc-prog"><div class="bar ${s.progress >= 100 ? "complete" : ""}"><i data-w="${Math.min(s.progress || 0, 100)}"></i></div>
         <span><b>${fmt(s.progress, 1)}%</b> delivered · ${s.items ?? 0} items · ${s.complete || 0} complete</span></div>
       ${s.over ? `<div class="hc-alert">⚠ ${s.over} item${s.over > 1 ? "s" : ""} over-delivered</div>` : ""}
       ${s.differ ? `<div class="hc-alert">⚠ ${s.differ} item${s.differ > 1 ? "s" : ""}: invoice ≠ deli note</div>` : ""}`;
  return `<article class="hcard glass" style="--i:${i}" data-id="${h.id}" tabindex="0" aria-label="Open check ${h.id}">
    <div class="hc-top"><span class="kind ${h.kind}">${isInv ? ICON.invoice + " Invoice check" : ICON.truck + " Delivery check"}</span>${badge(h.overall || "info")}</div>
    <h3>${esc(h.po_no || h.sap_po_no || "No PO number")}</h3>
    <p class="sub">${esc(h.supplier || "Unknown supplier")}</p>
    <p class="hc-doc" title="${esc(h.doc_no || "")}">${esc(h.doc_no || "–")}</p>
    ${body}
    <div class="hc-foot"><time title="${fmtDateTime(h.created_at)}">#${h.id} · ${timeAgo(h.created_at)}</time>${h.packing_list_at ? '<span class="pl-flag">✓ Packing list</span>' : ""}<span class="grow"></span>
      <button class="icon-btn" data-del="${h.id}" title="Delete from history" aria-label="Delete check ${h.id}">${ICON.trash}</button></div>
  </article>`;
}

function renderHistory() {
  const grid = $("#hgrid");
  $("#hist-total").textContent = `${hist.list.length} record${hist.list.length === 1 ? "" : "s"}`;
  if (!hist.list.length) {
    grid.innerHTML = `<div class="empty glass reveal"><div class="empty-ico">🗂️</div><h3>${hist.q || hist.kind ? "Nothing matches" : "No checks yet"}</h3>
      <p class="muted">${hist.q || hist.kind ? "Try another search or filter." : "Every invoice check and delivery check is saved here automatically."}</p></div>`;
    return;
  }
  grid.innerHTML = hist.list.map(histCard).join("");
  animateIn(grid);
}

$("#hgrid").addEventListener("click", async (e) => {
  const del = e.target.closest("[data-del]");
  if (del) {
    e.stopPropagation();
    const id = +del.dataset.del;
    if (!confirm(`Delete check #${id} from history?\nIts saved prices and deliveries are removed too. This cannot be undone.`)) return;
    try {
      await api.del(`/api/history/${id}`);
      del.closest(".hcard").classList.add("leaving");
      setTimeout(() => { hist.list = hist.list.filter((h) => h.id !== id); renderHistory(); refreshHistCount(); }, 380);
      toast(`Check #${id} deleted`, "info");
    } catch (err) { toast(err.message, "fail"); }
    return;
  }
  const card = e.target.closest(".hcard");
  if (card) openHistory(+card.dataset.id);
});
$("#hgrid").addEventListener("keydown", (e) => { const card = e.target.closest(".hcard"); if (card && e.key === "Enter") openHistory(+card.dataset.id); });

async function openHistory(id) {
  try {
    const h = await api.get(`/api/history/${id}`);
    const review = { id: h.id, created_at: h.created_at, files: h.files };
    if (h.kind === "invoice") {
      showView("invoice");
      renderInvoice({ check_id: h.id, created_at: h.created_at, po: h.po, invoice: h.docs[0], invoices: h.docs, report: h.report, packing_list: h.packing_list, packing_list_at: h.packing_list_at }, review);
    } else {
      showView("delivery");
      renderDelivery({ check_id: h.id, created_at: h.created_at, po: h.po, dos: h.docs, report: h.report }, review);
    }
  } catch (e) { toast(e.message, "fail"); }
}

/* ================================================================ MASTER DATA (shared by all users) */
const md = { items: [], meta: null, q: "" };
makeDrop($("#drop-master"), { onChange: uploadMaster });
let mdTimer = null;
$("#md-q").addEventListener("input", (e) => { clearTimeout(mdTimer); mdTimer = setTimeout(() => { md.q = e.target.value; renderMasterRows(); }, 150); });

async function loadMaster() {
  try {
    const r = await api.get("/api/master");
    md.items = r.items;
    setMasterChip(r.meta);
    renderMaster();
  } catch (e) { toast(e.message, "fail"); }
}

async function uploadMaster(file) {
  if (md.meta && !confirm(`Replace the current master data (${md.meta.row_count} items from "${md.meta.filename}") with "${file.name}"?\n\nEveryone using this system will use the new file from now on.`)) return;
  const drop = $("#drop-master");
  setSingleFile(drop, file);
  drop.classList.add("busy");
  const fd = new FormData();
  fd.append("file", file);
  try {
    const r = await api.form("/api/master", fd);
    toast(`Master data saved: ${fmt(r.meta.row_count, 0)} items, shared with every user`, "pass", 6000);
    (r.notes || []).forEach((n) => toast(n, "info", 8000));
    await loadMaster();
    confetti();
  } catch (e) {
    toast(e.message, "fail", 9000);
    setSingleFile(drop, null);
  } finally { drop.classList.remove("busy"); }
}

function renderMaster() {
  const m = md.meta, box = $("#md-status");
  $("#md-drop-title").textContent = m ? "Replace master data" : "Upload master data";
  if (!m) {
    box.innerHTML = `<div class="md-empty"><div class="empty-ico">🗂️</div><h3>No master data yet</h3>
      <p class="muted">Upload the master data Excel once. It is saved on this server, and every user and every check uses it automatically.</p></div>`;
    $("#md-table-card").classList.add("hidden");
    return;
  }
  box.innerHTML = `
    <div class="md-head"><span class="doc-ico md">${ICON.dbL}</span>
      <div class="grow"><h3>Master data is active</h3><p class="sub">Shared with everyone who uses this system. Upload again only when items change.</p></div>${badge("pass", "in use")}</div>
    <div class="stats">${stat("Items", m.row_count, "", 0)}${stat("Suppliers", m.suppliers, "info", 1)}${stat("Brands", m.brands, "pass", 2)}</div>
    <dl class="md-meta"><dt>File</dt><dd>${esc(m.filename)}</dd>
      <dt>Uploaded</dt><dd>${fmtDateTime(m.uploaded_at)} <span class="sub">· ${timeAgo(m.uploaded_at)}</span></dd>
      <dt>Columns used</dt><dd><div class="md-cols">${(m.columns || []).map((c) => `<span class="pill ok">${esc(c)}</span>`).join("")}</div></dd></dl>`;
  animateIn(box);
  $("#md-table-card").classList.remove("hidden");
  renderMasterRows();
}

const tempCls = (t) => (/frozen/i.test(t) ? "frozen" : /dry|ambient/i.test(t) ? "dry" : "cool");
function renderMasterRows() {
  const q = md.q.trim().toLowerCase();
  const hit = q ? md.items.filter((r) => [r.sap_code, r.sap_description, r.supplier_description, r.supplier_code, r.supplier, r.brand]
    .some((v) => (v || "").toLowerCase().includes(q))) : md.items;
  const shown = hit.slice(0, 300);
  $("#md-shown").textContent = `${fmt(hit.length, 0)} of ${fmt(md.items.length, 0)}${hit.length > shown.length ? " · first 300 shown, search to narrow" : ""}`;
  $("#md-rows").innerHTML = shown.length ? shown.map((r, i) => `<tr style="--i:${Math.min(i, 12)}">
      <td class="mono">${esc(r.sap_code || "–")}</td>
      <td><div class="strong">${esc(r.sap_description || "–")}</div></td>
      <td><div>${esc(r.supplier_description || "–")}</div>${r.supplier_code ? `<div class="sub">code ${esc(r.supplier_code)}</div>` : ""}</td>
      <td class="num">${r.pcs_per_ctn ? esc(r.pcs_per_ctn) : '<span class="sub" title="Blank - the packing size is used">–</span>'}</td>
      <td><div>${esc(r.supplier || "–")}</div><div class="sub">${esc(r.brand || "")}</div></td>
      <td>${r.storage_temperature ? `<span class="temp ${tempCls(r.storage_temperature)}">${esc(r.storage_temperature)}</span>` : "–"}</td>
      <td class="nowrap">${esc(r.po_uom || "–")} <span class="sub">→</span> ${esc(r.invoice_uom || "–")}</td></tr>`).join("")
    : `<tr><td colspan="7" class="sub" style="text-align:center">Nothing matches "${esc(md.q)}"</td></tr>`;
}

/* ---------------------------------------------------------------- boot */
loadStatus();
refreshHistCount();
showView(location.hash.slice(1) || "invoice");
if (document.fonts) document.fonts.ready.then(moveInk);
