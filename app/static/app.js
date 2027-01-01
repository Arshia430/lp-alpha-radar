"use strict";

const $ = (id) => document.getElementById(id);
const PAGE = 40;
const POLL_MS = 30000;
const POLL_EMPTY_MS = 1500;
const TABS = ["wide", "pools", "plan", "positions", "wallet"];
const KEY = {
  positions: "lp-alpha-radar-positions-v2",
  watch: "lp-alpha-radar-watch",
  wide: "lp-alpha-radar-wide-v1",
  prefs: "lp-alpha-radar-prefs-v1",
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function readStore(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
  catch { return fallback; }
}
function writeStore(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); }
  catch { /* private mode or full storage: the page still works without it */ }
}
function toast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.add("hidden"), 3000);
}

async function api(path, body, method) {
  const opts = { method: method || (body ? "POST" : "GET") };
  if (body) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`);
  return data;
}

/* The free host sleeps when idle, so the first request can fail while it wakes up. */
async function apiWithWake(path, attempts = 8) {
  const banner = $("wakeBanner");
  for (let i = 1; ; i++) {
    try {
      const data = await api(path);
      banner.classList.add("hidden");
      return data;
    } catch (err) {
      if (i >= attempts) throw new Error("Server unavailable");
      banner.textContent = "سرور در حال بیدار شدن است. چند لحظه صبر کنید…";
      banner.classList.remove("hidden");
      await new Promise((r) => setTimeout(r, 2500));
    }
  }
}

const prefs = Object.assign(
  { width: "w50", capital: 1000, tier: "strong", sort: "net", chain: "all", kind: "all", aero: false },
  readStore(KEY.prefs, {}),
);
const savePrefs = () => writeStore(KEY.prefs, prefs);

const watched = new Set(readStore(KEY.watch, []));
function toggleWatch(uid) {
  watched.has(uid) ? watched.delete(uid) : watched.add(uid);
  writeStore(KEY.watch, [...watched]);
}
function starButton(uid) {
  const on = watched.has(uid);
  return `<button class="star ${on ? "on" : ""}" type="button" data-star="${esc(uid)}" aria-pressed="${on}" aria-label="نشان کردن"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 3.5 2.6 5.4 5.9.8-4.3 4.1 1 5.9L12 16.9l-5.2 2.8 1-5.9L3.5 9.7l5.9-.8z"/></svg></button>`;
}

/* ---------- Tabs ---------- */
function showTab(name) {
  const tab = TABS.includes(name) ? name : "wide";
  for (const t of TABS) $("tab-" + t).classList.toggle("hidden", t !== tab);
  document.querySelectorAll(".nav button").forEach((b) => {
    b.classList.toggle("on", b.dataset.tab === tab);
    b.setAttribute("aria-current", b.dataset.tab === tab ? "page" : "false");
  });
  if (tab === "pools" && !pools.rows) loadPools();
  if (tab === "positions") loadPositions();
  if (tab === "plan") renderPlanShell();
  window.scrollTo(0, 0);
}
const go = (name) => {
  if (location.hash.slice(1) === name) showTab(name);
  else location.hash = name;
};
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));

/* ---------- Range bar ---------- */
function rangeBar(lower, upper, move, big) {
  const log = (p) => Math.log(Math.max(0.001, 1 + p / 100));
  const full = lower == null || upper == null;
  const edges = [full ? 1.1 : Math.abs(log(lower)), full ? 1.1 : Math.abs(log(upper))];
  if (move) edges.push(Math.abs(log(-move[0])), log(move[1]));
  const span = Math.max(...edges, 0.02) * (full ? 1 : 1.12);
  const at = (p) => Math.max(0, Math.min(100, 50 + (log(p) / span) * 50));
  const seg = (a, b, cls = "") => `<i class="${cls}" style="left:${a.toFixed(1)}%;width:${Math.max(0.5, b - a).toFixed(1)}%"></i>`;
  return `<div class="bar ${big ? "big" : ""}" aria-hidden="true">
    ${full ? seg(0, 100) : seg(at(lower), at(upper))}
    ${move ? seg(at(-move[0]), at(move[1]), "move") : ""}
    <i class="now" style="left:calc(50% - 1px)"></i></div>`;
}

/* ---------- Wide-range ranking ---------- */
const WIDTHS = { w25: [-25, 25], w50: [-50, 50], full: [null, null] };
const TIERS = [["strong", "بدون هشدار"], ["watch", "با هشدار"], ["loss", "زیان‌ده"]];
const TIER_NOTES = {
  strong: "نقدینگی کافی دارند، هر دو توکن بررسی شده‌اند و سودشان جهش یا افت ناگهانی نداشته.",
  watch: "روی کاغذ سودده‌اند، ولی هرکدام دست‌کم یک هشدار دارد. پیش از ورود دلیلش را بخوانید.",
  loss: "در رنج باز، افت نوسان این استخرها از سودشان بیشتر است.",
};
let wide = null;
let wideShown = PAGE;

/** Yearly and first-month result for this capital, including the deposit's own dilution. */
function estimate(row, width, capital) {
  const w = row.widths[width];
  const poolSide = row.active * row.conc_quoted;
  const mine = capital * w.conc;
  const share = poolSide > 0 ? poolSide / (poolSide + mine) : 0;
  const apr = w.apr * share;
  const net = apr - w.drag;
  const cost = row.gas + capital * ((row.fee || 0.0008) + 0.0005);
  return { apr, net, drag: w.drag, exit: w.exit30, month: (capital * net) / 1200 - cost, cost };
}

function wideRows() {
  const q = $("wideSearch").value.trim().toLowerCase();
  const onlyWatched = $("wideWatch").checked;
  const capital = Math.max(1, Number(prefs.capital) || 1000);
  const out = [];
  for (const row of wide?.rows || []) {
    if (prefs.chain !== "all" && row.chain !== prefs.chain) continue;
    if (prefs.kind !== "all" && row.kind !== prefs.kind) continue;
    if (prefs.aero && !["aero", "aerodrome", "velodrome"].includes(row.protocol)) continue;
    if (onlyWatched && !watched.has(row.id)) continue;
    if (q && !`${row.pair} ${row.dex} ${row.chain} ${chainName(row.chain)}`.toLowerCase().includes(q)) continue;
    const est = estimate(row, prefs.width, capital);
    out.push({ row, est, tier: est.net <= 0 ? "loss" : row.tier });
  }
  const by = {
    net: (a, b) => b.est.net - a.est.net,
    exit: (a, b) => a.est.exit - b.est.exit || b.est.net - a.est.net,
    tvl: (a, b) => b.row.tvl - a.row.tvl,
  }[prefs.sort];
  return out.sort(by);
}

function wideItem({ row, est }) {
  const [lo, hi] = row.full_range ? [null, null] : prefs.width === "band" ? row.band : WIDTHS[prefs.width];
  const move = row.move7 && isNum(row.move7[0]) && isNum(row.move7[1]) ? row.move7 : null;
  const route = row.route === "gauge" ? "استیک برای پاداش" : "کارمزد";
  const month = est.month >= 0
    ? `ماه اول حدود ${usd(est.month)}`
    : `ماه اول هزینه‌اش را درنمی‌آورد`;
  const range = row.full_range
    ? "ذاتاً رنج کامل"
    : prefs.width === "band" ? `رنج ${pct(lo)} تا ${pct(hi)}` : "";
  return `<article class="item">
    <div class="who">${starButton(row.id)}<button class="open" type="button" data-wide="${esc(row.id)}"><bdi dir="ltr">${esc(row.pair)}</bdi></button>
      <div class="meta"><bdi>${esc(row.dex)}</bdi>، ${esc(chainName(row.chain))}، ${route}</div>
      ${range ? `<div class="meta">${range}</div>` : ""}</div>
    <div class="net"><b class="${est.net > 0 ? "pos" : "neg"}">${pct(est.net)}</b><span>سود خالص سالانه</span></div>
    ${rangeBar(lo, hi, move)}
    <div class="facts">
      <span>درآمد <b>${pct(est.apr)}</b></span>
      <span>افت نوسان <b>${pct(est.drag)}</b></span>
      <span>خروج از رنج در ۳۰ روز <b>${row.full_range || prefs.width === "full" ? "ندارد" : pct(est.exit * 100, 0)}</b></span>
      <span>نقدینگی <b>${usdShort(row.tvl)}</b></span>
      <span><b>${month}</b></span>
    </div>
    ${row.flags.length ? `<div class="warns">${row.flags.map((f) => `<span class="warn">${esc(flagName(f))}</span>`).join("")}</div>` : ""}
  </article>`;
}

function renderWide() {
  document.querySelectorAll("#widthSeg button").forEach((b) => {
    b.classList.toggle("on", b.dataset.width === prefs.width);
    b.setAttribute("aria-pressed", b.dataset.width === prefs.width);
  });
  const list = $("wideList");
  if (!wide?.updated_at) {
    list.innerHTML = '<div class="skeleton"></div>'.repeat(5);
    return;
  }
  const rows = wideRows();
  const counts = { strong: 0, watch: 0, loss: 0 };
  for (const r of rows) counts[r.tier]++;
  $("wideSummary").textContent =
    `از ${num(wide.scanned)} استخر در ${num(wide.chains.length)} شبکه. سود خالص یعنی درآمد منهای زیان نوسان قیمت.`;
  const active = [$("wideSearch").value.trim(), prefs.chain !== "all", prefs.kind !== "all", prefs.sort !== "net"].filter(Boolean).length;
  $("btnWideFilters").textContent = "جستجو و فیلتر" + (active ? ` (${num(active)})` : "");
  $("tierSeg").innerHTML = TIERS.map(([id, label]) =>
    `<button type="button" data-tier="${id}" class="${id === prefs.tier ? "on" : ""}" aria-pressed="${id === prefs.tier}">${label} (${num(counts[id])})</button>`).join("");
  $("tierNote").textContent = TIER_NOTES[prefs.tier] +
    (prefs.tier === "strong" && wide.watched_minutes < 60
      ? " سرور تازه روشن شده و هنوز نوسان سهم سود را نسنجیده؛ یک ساعت دیگر دوباره نگاه کنید." : "");
  const shown = rows.filter((r) => r.tier === prefs.tier);
  $("wideMore").classList.toggle("hidden", shown.length <= wideShown);
  if (!shown.length) {
    const other = TIERS.find(([id]) => id !== prefs.tier && counts[id]);
    list.innerHTML = `<div class="empty"><p>با این فیلترها استخری در این دسته نیست.</p>${other ? `<button class="btn" type="button" data-tier="${other[0]}">دیدن ${num(counts[other[0]])} استخر ${other[1]}</button>` : ""}</div>`;
    return;
  }
  list.innerHTML = shown.slice(0, wideShown).map(wideItem).join("");
}

function fillChains(select, slugs, current) {
  const sorted = [...slugs].sort((a, b) => chainName(a).localeCompare(chainName(b), "fa"));
  select.innerHTML = '<option value="all">همهٔ شبکه‌ها</option>' +
    sorted.map((c) => `<option value="${esc(c)}">${esc(chainName(c))}</option>`).join("");
  select.value = sorted.includes(current) ? current : "all";
}

function applyWide(data) {
  wide = data;
  fillChains($("wideChain"), data.chains, prefs.chain);
  prefs.chain = $("wideChain").value;
  renderWide();
  renderFreshness();
}

let pollTimer;
async function pollWide(first) {
  clearTimeout(pollTimer);
  let wait = POLL_MS;
  try {
    const data = first ? await apiWithWake("/api/wide") : await api("/api/wide");
    if (!data.updated_at) wait = POLL_EMPTY_MS;
    else if (data.updated_at !== wide?.updated_at) {
      applyWide(data);
      writeStore(KEY.wide, data);
      if (pools.rows) loadPools();
    }
  } catch (err) {
    if (!wide?.updated_at) $("wideSummary").textContent = tr(err.message);
  }
  pollTimer = setTimeout(() => (document.hidden ? null : pollWide()), wait);
}
$("btnWideFilters").addEventListener("click", (e) => {
  const open = $("wideControls").classList.toggle("open");
  e.currentTarget.setAttribute("aria-expanded", open);
});

document.addEventListener("visibilitychange", () => { if (!document.hidden) pollWide(); });

function renderFreshness() {
  $("freshness").textContent = wide?.updated_at ? "به‌روزرسانی: " + ago(wide.updated_at) : "";
}

/* ---------- All pools ---------- */
const pools = { rows: null, updated: null, degraded: [], shown: PAGE, preset: "best" };

async function loadPools() {
  if (!pools.rows) $("poolList").innerHTML = '<div class="skeleton"></div>'.repeat(5);
  try {
    const data = await apiWithWake("/api/pools");
    Object.assign(pools, { rows: data.rows, updated: data.updated_at, degraded: data.degraded });
    fillChains($("chainFilter"), new Set(data.rows.map((p) => p.chain).filter(Boolean)), $("chainFilter").value);
    renderPools();
    if (!data.rows.length) setTimeout(loadPools, POLL_EMPTY_MS);
  } catch (err) {
    $("scanStatus").textContent = tr(err.message);
  }
}

function poolRows() {
  const q = $("searchBox").value.trim().toLowerCase();
  const chain = $("chainFilter").value || "all";
  const rows = pools.rows.filter((p) => {
    if (chain !== "all" && p.chain !== chain) return false;
    if (pools.preset === "watch" && !watched.has(p.uid)) return false;
    if (pools.preset === "hedge" && !p.hedgeable) return false;
    if (pools.preset === "best" && (p.trap_risk || (p.tvl_usd || 0) < 80000 || (p.net_apr || 0) < 6)) return false;
    if ($("fHideTraps").checked && p.trap_risk) return false;
    if ($("fQualityOnly").checked && p.quality_ok === false) return false;
    return !q || `${p.name} ${p.dex} ${p.chain} ${chainName(p.chain)}`.toLowerCase().includes(q);
  });
  return rows.sort((a, b) => (b.net_apr || 0) - (a.net_apr || 0));
}

function poolItem(p) {
  const warns = (p.quality_flags || []).map((f) => `<span class="warn">${esc(flagName(f))}</span>`);
  if (p.trap_risk) warns.unshift('<span class="warn bad">پرریسک</span>');
  const band = isNum(p.apr_band_min_pct) && isNum(p.apr_band_max_pct)
    ? `<span>رنج <b>${pct(p.apr_band_min_pct)} تا ${pct(p.apr_band_max_pct)}</b></span>` : "";
  return `<article class="item">
    <div class="who">${starButton(p.uid)}<button class="open" type="button" data-pool="${esc(p.uid)}"><bdi dir="ltr">${esc(p.name)}</bdi></button>
      <div class="meta"><bdi>${esc(p.dex)}</bdi>، ${esc(chainName(p.chain))}</div></div>
    <div class="net"><b>${pct(p.net_apr)}</b><span>سود اعلام‌شده</span></div>
    <div class="facts">
      <span>نقدینگی <b>${usdShort(p.tvl_usd)}</b></span>
      <span>حجم روزانه <b>${usdShort(p.vol_24h_usd)}</b></span>
      ${isNum(p.prior_week_apr) ? `<span>هفتهٔ پیش <b>${pct(p.prior_week_apr)}</b></span>` : ""}
      ${band}
    </div>
    ${warns.length ? `<div class="warns">${warns.join("")}</div>` : ""}
  </article>`;
}

function renderPools() {
  document.querySelectorAll("#presetSeg button").forEach((b) => {
    b.classList.toggle("on", b.dataset.preset === pools.preset);
    b.setAttribute("aria-pressed", b.dataset.preset === pools.preset);
  });
  if (!pools.rows?.length) return;
  const rows = poolRows();
  const partial = pools.degraded.length ? ` دادهٔ ${pools.degraded.join("، ")} کامل نرسیده است.` : "";
  $("scanStatus").textContent = `${num(rows.length)} استخر از ${num(pools.rows.length)}.${partial}`;
  $("poolMore").classList.toggle("hidden", rows.length <= pools.shown);
  $("poolList").innerHTML = rows.length
    ? rows.slice(0, pools.shown).map(poolItem).join("")
    : '<div class="empty"><p>با این فیلترها استخری پیدا نشد.</p></div>';
}

/* ---------- Plan ---------- */
const plan = { uid: null, title: null, pool: null, range: {}, result: null, token: 0 };

function openPlan(uid, title, range) {
  Object.assign(plan, { uid, title, pool: null, result: null, range });
  $("planRanges").innerHTML = "";
  $("goBanner").innerHTML = $("hedgeBox").innerHTML = "";
  $("planAmount").value = prefs.capital;
  $("planWidth").value = range.width_pct || "";
  go("plan");
  runPlan();
}

function renderPlanShell() {
  $("planEmpty").classList.toggle("hidden", !!plan.uid);
  $("planBody").classList.toggle("hidden", !plan.uid);
  if (!plan.uid) return;
  const p = plan.pool;
  const links = p ? [
    [p.vfat_url, "باز کردن صرافی"],
    [p.explorer_url, "قرارداد"],
    [p.dexscreener_url, "نمودار قیمت"],
  ].filter(([url]) => /^https:\/\//.test(url || "")) : [];
  $("planPool").innerHTML = `<h1><bdi dir="ltr">${esc(plan.title.name)}</bdi></h1>
    <p class="muted"><bdi>${esc(plan.title.dex)}</bdi>، ${esc(chainName(plan.title.chain))}</p>
    ${links.length ? `<p class="row">${links.map(([url, label]) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${label}</a>`).join("")}</p>` : ""}`;
}

async function runPlan() {
  if (!plan.uid) return;
  const capital = Number($("planAmount").value);
  const box = $("planResult");
  if (!(capital > 0)) {
    box.innerHTML = `<p class="neg">${tr("Enter an amount greater than 0")}</p>`;
    return;
  }
  prefs.capital = capital;
  $("wideCapital").value = capital;
  savePrefs();
  const token = ++plan.token;
  box.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div>';
  try {
    const result = await api("/api/plan", { pool_uid: plan.uid, capital_usd: capital, ...plan.range });
    if (token !== plan.token) return;
    plan.result = result;
    plan.pool = result.pool;
    renderPlanShell();
    renderPlan();
  } catch (err) {
    if (token === plan.token) box.innerHTML = `<p class="neg">${esc(tr(err.message))}</p>`;
  }
}

function renderPlan() {
  const j = plan.result;
  const rec = j.recommended;
  const full = !!rec.full_range;
  const sim = j.scenarios?.simulation || {};
  $("calcPa").value = rec.p_lower;
  $("calcPb").value = rec.p_upper;
  $("calcMode").value = plan.pool.pair_type === "volatile_volatile" ? "volatile_volatile" : "volatile_stable";
  const only = j.suggestions.length === 1;
  $("customField").classList.toggle("hidden", only);
  $("planRanges").innerHTML = only ? "" : j.suggestions.map((s) =>
    `<button class="btn ${s.id === rec.id ? "on" : ""}" type="button" data-range="${esc(s.id)}" aria-pressed="${s.id === rec.id}">${esc(RANGE_NAMES[s.id] || s.label)}</button>`).join("");
  const conservative = plan.pool.apr_basis === "min_now_week" ? " کمترین مقدار بین امروز و هفتهٔ پیش ملاک بوده است." : "";
  $("planResult").innerHTML = `<div class="split"><div>
    <div class="panel">
      <h2>${only ? "این استخر ذاتاً رنج کامل است" : `رنج ${esc(RANGE_NAMES[rec.id] || rec.label)}`}</h2>
      ${full
        ? "<p>همهٔ قیمت‌ها را پوشش می‌دهد و هیچ‌وقت از رنج خارج نمی‌شوید.</p>"
        : `<div class="headline mid"><bdi>${price(rec.p_lower)}</bdi> تا <bdi>${price(rec.p_upper)}</bdi></div>
           <div class="muted">${pct(rec.lower_pct)} تا ${pct(rec.upper_pct)} نسبت به قیمت الان</div>`}
      ${rangeBar(full ? null : rec.lower_pct, full ? null : rec.upper_pct, null, true)}
      <p class="muted small">قیمت الان <bdi>${price(j.p_now)}</bdi> <bdi dir="ltr">${esc(j.quote?.token1 || "")}</bdi> برای هر <bdi dir="ltr">${esc(j.quote?.token0 || "")}</bdi></p>
      <dl class="pairs">
        <dt>درآمد سالانه در این رنج</dt><dd>${pct(sim.concentrated_apr)}</dd>
        <dt>درآمد روزانه</dt><dd>${usd(sim.daily_yield_usd)}</dd>
        <dt>درآمد ۳۰ روز</dt><dd>${usd((sim.daily_yield_usd || 0) * 30)}</dd>
        <dt>نوسان سالانهٔ قیمت</dt><dd>${pct(j.realized_vol_pct)}</dd>
      </dl>
      <p class="muted small" style="margin-top:10px">درآمد پیش از زیان جابه‌جایی قیمت است.${conservative}</p>
    </div>
    ${only ? "" : `<div class="panel"><h2>مقایسهٔ رنج‌ها</h2><div id="compareBox"><button id="btnCompare" class="btn" type="button">مقایسه در ۳۰ و ۹۰ روز گذشته</button></div></div>`}
  </div><div>${profitPanel(j.profit)}${shockPanel(j.scenarios)}</div></div>`;
  if ($("btnCompare")) $("btnCompare").onclick = compareHistory;
}

function profitPanel(p) {
  if (!p) return "";
  if (p.available === false) {
    return `<div class="panel"><h2>نتیجهٔ ۳۰ روز گذشته</h2><p class="muted">${esc(tr(p.reason))}</p></div>`;
  }
  return `<div class="panel"><h2>اگر ۳۰ روز پیش وارد می‌شدید</h2>
    <div class="headline ${p.net_profit_usd >= 0 ? "pos" : "neg"}">${usd(p.net_profit_usd)}</div>
    <div class="muted">${pct(p.net_profit_pct)} از ${usd(p.capital_usd)}، پس از هزینهٔ ورود و خروج</div>
    <dl class="pairs">
      <dt>نسبت به نگه‌داشتن توکن‌ها</dt><dd class="${p.vs_hodl_usd >= 0 ? "pos" : "neg"}">${usd(p.vs_hodl_usd)}</dd>
      <dt>سود نگه‌داشتن توکن‌ها</dt><dd>${usd(p.hodl_profit_usd)}</dd>
      <dt>کارمزد</dt><dd>${usd(p.fees_usd)}</dd>
      <dt>پاداش</dt><dd>${usd(p.rewards_usd)}</dd>
      <dt>تغییر ارزش توکن‌ها</dt><dd>${usd(p.price_change_usd)}</dd>
      <dt>گس ورود و خروج</dt><dd>${usd(p.gas_usd)}</dd>
      <dt>هزینهٔ تبدیل</dt><dd>${usd(p.swap_usd)}</dd>
      ${isNum(p.time_in_range_pct) ? `<dt>زمان داخل رنج</dt><dd>${pct(p.time_in_range_pct, 0)}</dd>` : ""}
    </dl>
    <p class="muted small" style="margin-top:10px">${p.verified ? "نتیجهٔ واقعی بر پایهٔ معامله‌های ثبت‌شده." : "برآورد با قیمت‌های روزانه و سود فعلی استخر است، نه سود واقعی."}</p></div>`;
}

function shockPanel(s) {
  const rows = (s?.rows || []).filter((r) => isNum(r.lp_profit_usd));
  if (!rows.length) return "";
  return `<div class="panel"><h2>اگر ظرف یک ماه قیمت تکان بخورد</h2><div class="scroll"><table>
    <thead><tr><th></th><th>سود ال‌پی</th><th>نسبت به نگه‌داشتن</th></tr></thead>
    <tbody>${rows.map((r) => `<tr><td>${esc(SHOCKS[r.id] || r.label)}</td>
      <td class="${r.lp_profit_usd >= 0 ? "pos" : "neg"}">${usd(r.lp_profit_usd)}</td>
      <td class="${r.vs_hodl_usd >= 0 ? "pos" : "neg"}">${usd(r.vs_hodl_usd)}</td></tr>`).join("")}</tbody></table></div></div>`;
}

async function compareHistory() {
  const box = $("compareBox");
  box.innerHTML = '<p class="muted">در حال محاسبه…</p>';
  try {
    const j = await api("/api/ranges/compare", {
      pool: plan.pool, capital_usd: Number($("planAmount").value), p_now: plan.result.p_now, suggestions: plan.result.suggestions,
    });
    const cell = (w) => isNum(w?.pnl_vs_hodl_usd)
      ? `<td class="${w.pnl_vs_hodl_usd >= 0 ? "pos" : "neg"}">${usd(w.pnl_vs_hodl_usd)}</td><td>${pct(w.time_in_range_pct, 0)}</td>`
      : "<td>—</td><td>—</td>";
    box.innerHTML = `<p class="muted small">سود نسبت به نگه‌داشتن توکن‌ها و درصد زمان داخل رنج. برآورد با قیمت‌های روزانه.</p>
      <div class="scroll"><table><thead><tr><th>رنج</th><th>۳۰ روز</th><th>داخل رنج</th><th>۹۰ روز</th><th>داخل رنج</th></tr></thead>
      <tbody>${(j.comparisons || []).map((r) => `<tr><td>${esc(RANGE_NAMES[r.id] || r.label)}</td>${cell(r.windows?.["30"])}${cell(r.windows?.["90"])}</tr>`).join("")}</tbody></table></div>`;
  } catch (err) {
    box.innerHTML = `<p class="neg">${esc(tr(err.message))}</p>`;
  }
}

async function runCalc() {
  if (!plan.pool) return null;
  const body = {
    pool: plan.pool,
    lp_capital_usd: Number($("planAmount").value),
    p_now: plan.result.p_now,
    p_a: Number($("calcPa").value),
    p_b: Number($("calcPb").value),
    mode: $("calcMode").value,
    exempt_token: $("calcExempt").value,
    portfolio_total_usd: Number($("calcPort").value),
    free_cash_usd: Number($("calcFree").value),
    open_position_count: Number($("calcOpen").value),
    volatile_is_token0: plan.pool.volatile_token0 !== false,
  };
  try {
    const j = await api("/api/calculator/go-no-go", body);
    const snap = j.snapshot || {};
    const notes = [...(j.violations || []), ...(j.warnings || [])].map((v) => `<li>${esc(tr(v))}</li>`).join("");
    $("goBanner").innerHTML = `<p style="margin-top:12px"><b class="${j.verdict === "GO" ? "pos" : "neg"}">${j.verdict === "GO" ? "با قواعد ریسک جور است" : "با قواعد ریسک جور نیست"}</b></p>
      ${notes ? `<ul>${notes}</ul>` : ""}
      <dl class="pairs"><dt>اندازهٔ شورت</dt><dd>${num(snap.short_units, 4)}</dd>
      <dt>ارزش شورت</dt><dd>${usd(snap.short_usd)}</dd>
      <dt>قیمت لیکویید شورت</dt><dd>${price(snap.liquidation_price)}</dd></dl>
      <button id="btnSave" class="btn primary" type="button" style="margin-top:12px">ذخیره در موقعیت‌ها</button>`;
    $("btnSave").onclick = () => savePosition(body, j);
  } catch (err) {
    $("goBanner").innerHTML = `<p class="neg">${esc(tr(err.message))}</p>`;
  }
}

async function runHedgeReplay() {
  if (!plan.pool) return;
  const pool = plan.pool;
  const rec = plan.result.recommended;
  $("hedgeBox").innerHTML = '<p class="muted">در حال محاسبه…</p>';
  try {
    const j = await api("/api/replay/hedge", {
      chain: pool.chain,
      token0_address: pool.token0_address || "",
      token1_address: pool.token1_address || "",
      p_lower: rec.p_lower,
      p_upper: rec.p_upper,
      capital_usd: Number($("planAmount").value),
      days: 30,
      venue: String(pool.hedge?.venue || "").toLowerCase().includes("lighter") ? "lighter" : "hyperliquid",
      ticker: pool.hedge?.ticker || pool.token0_symbol || "ETH",
      volatile_is_token0: pool.volatile_token0 !== false,
      pool,
    });
    if (j.status === "failed") throw new Error(j.reason);
    const h = j.hedge || {};
    $("hedgeBox").innerHTML = `<dl class="pairs" style="margin-top:12px">
      <dt>سود ال‌پی و شورت با هم، ۳۰ روز</dt><dd class="${j.combined_pnl_usd >= 0 ? "pos" : "neg"}">${usd(j.combined_pnl_usd)}</dd>
      <dt>سود شورت از قیمت</dt><dd>${usd(h.hedge_trading_usd)}</dd>
      <dt>فاندینگ</dt><dd>${usd(h.hedge_funding_usd)}</dd>
      <dt>کارمزد معاملهٔ شورت</dt><dd>${usd(h.trading_fees_usd)}</dd>
      <dt>شورت لیکویید می‌شد؟</dt><dd>${h.liquidated ? "بله" : "نه"}</dd></dl>
      <p class="muted small" style="margin-top:10px">برآورد است، نه سود واقعی.</p>`;
  } catch (err) {
    $("hedgeBox").innerHTML = `<p class="neg">${esc(tr(err.message))}</p>`;
  }
}

async function savePosition(calc, j) {
  const p = plan.pool;
  try {
    await api("/api/positions", {
      name: p.name,
      pair: p.name,
      chain: p.chain,
      dex: p.dex,
      mode: calc.mode,
      exempt_token: calc.exempt_token,
      lp_capital_usd: calc.lp_capital_usd,
      p_lower: calc.p_a,
      p_upper: calc.p_b,
      volatile_is_token0: calc.volatile_is_token0,
      current_short_units: j.snapshot?.short_units || 0,
      hedge_ticker: j.hedge?.ticker || "",
      base_ticker: j.hedge?.ticker || "",
      quote_ticker: `${p.token1_symbol || "TOKEN1"}/${p.token0_symbol || "TOKEN0"}`,
      hedge_venue: j.hedge?.venue || "",
      leverage: 10,
      entry_price: Number(p.hedge?.mark_px || calc.p_now),
      portfolio_total_usd: calc.portfolio_total_usd,
      pool_address: p.pool_address || "",
    });
    toast("در موقعیت‌ها ذخیره شد");
    go("positions");
  } catch (err) {
    toast(tr(err.message));
  }
}

/* ---------- Positions ---------- */
const ADVICE = {
  wait: "فعلاً دست نزنید",
  change_range: "رنج را عوض کنید",
  exit: "خارج شوید",
};
const STATUS = {
  "IN RANGE": ["داخل رنج", "pos"],
  "OUT OF RANGE": ["خارج از رنج", "neg"],
  "NEAR BOUND < 1.5%": ["نزدیک لبهٔ رنج", ""],
};

async function loadPositions() {
  $("posStatus").textContent = "در حال خواندن…";
  api("/api/alerts/status").then((s) => {
    $("alertStatus").textContent = s.enabled ? "هشدار گوشی روشن است." : "هشدار گوشی خاموش است.";
  }).catch(() => {});
  let list;
  try {
    list = (await apiWithWake("/api/positions")).positions || [];
  } catch (err) {
    $("posStatus").textContent = tr(err.message);
    return;
  }
  // A free host can lose its database on restart. The browser copy is the backup.
  if (list.length) writeStore(KEY.positions, list);
  else list = readStore(KEY.positions, []);
  $("posStatus").textContent = list.length ? `${num(list.length)} موقعیت` : "";
  $("posCards").innerHTML = list.length
    ? list.map(positionPanel).join("")
    : '<div class="empty"><p>موقعیتی ذخیره نشده است. در «برنامه»، بخش «هج و بررسی ریسک»، می‌توانید یکی را ذخیره کنید.</p></div>';
  list.filter((p) => p.range_status && p.range_status !== "IN RANGE").forEach(showAdvice);
}

function positionPanel(p) {
  const [label, cls] = STATUS[p.range_status] || [p.range_status || DASH, ""];
  const lower = p.mark_px ? (p.p_lower / p.mark_px - 1) * 100 : null;
  const upper = p.mark_px ? (p.p_upper / p.mark_px - 1) * 100 : null;
  return `<div class="panel">
    <h2><bdi dir="ltr">${esc(p.name)}</bdi> <span class="muted small">${esc(chainName(p.chain))}</span></h2>
    <div class="headline mid ${cls}">${esc(label)}</div>
    ${lower != null ? rangeBar(lower, upper, null, true) : ""}
    <div class="ends"><span>${price(p.p_lower)}</span><span>${price(p.p_upper)}</span></div>
    <dl class="pairs"><dt>سرمایه</dt><dd>${usd(p.lp_capital_usd)}</dd><dt>قیمت الان</dt><dd>${price(p.mark_px)}</dd><dt>فاندینگ سالانه</dt><dd>${pct(p.funding_apr)}</dd></dl>
    ${(p.alerts || []).map((a) => `<p class="warn" style="margin-top:8px">${esc(tr(a))}</p>`).join("")}
    <div data-advice="${esc(p.id)}"></div>
    <div class="row" style="margin-top:12px">
      <button class="btn" data-edit="${esc(p.id)}" type="button">ویرایش</button>
      <button class="btn" data-del="${esc(p.id)}" type="button">حذف</button>
    </div>
    <form class="hidden" data-form="${esc(p.id)}" style="margin-top:12px">
      <div class="controls">
        <label class="field"><span class="label">سرمایه (دلار)</span><input name="lp_capital_usd" type="number" step="any" min="1" required value="${esc(p.lp_capital_usd)}" /></label>
        <label class="field"><span class="label">حد پایین</span><input name="p_lower" type="number" step="any" required value="${esc(p.p_lower)}" /></label>
        <label class="field"><span class="label">حد بالا</span><input name="p_upper" type="number" step="any" required value="${esc(p.p_upper)}" /></label>
      </div>
      <button class="btn primary" type="submit">ذخیرهٔ تغییرات</button>
    </form></div>`;
}

async function showAdvice(p) {
  const pool = p.pool_address ? await api(`/api/pool?address=${encodeURIComponent(p.pool_address)}`).catch(() => null) : null;
  const bound = (side) => (pool && isNum(pool[side]) && p.mark_px > 0 ? p.mark_px * (1 + pool[side] / 100) : null);
  try {
    const a = await api("/api/rebalance/advice", {
      p_now: p.mark_px,
      p_lower: p.p_lower,
      p_upper: p.p_upper,
      capital_usd: p.lp_capital_usd,
      fee_apr: Number(pool?.real_fee_apr) || 0,
      reward_apr: Number(pool?.gauge_reward_apr) || 0,
      routes_exclusive: !!pool?.routes_exclusive,
      yield_route: pool?.yield_route || "",
      concentrated_liquidity: pool?.concentrated_liquidity === true,
      chain: p.chain,
      // Offer the same open range that the rest of the site recommends.
      new_lower: p.mark_px * 0.5,
      new_upper: p.mark_px * 1.5,
      apr_already_concentrated: !!pool?.apr_already_concentrated,
      quoted_lower: bound("apr_band_min_pct"),
      quoted_upper: bound("apr_band_max_pct"),
    });
    const box = document.querySelector(`[data-advice="${CSS.escape(String(p.id))}"]`);
    if (!box) return;
    const why = a.range_status === "OUT OF RANGE"
      ? `رنج تازهٔ ±۵۰٪ در ${num(a.horizon_days)} روز حدود ${usd(a.expected_income_usd)} درآمد دارد و جابه‌جایی حدود ${usd(a.move_cost?.total_usd)} هزینه.`
      : "قیمت هنوز داخل رنج است و جابه‌جایی فقط هزینه دارد.";
    box.innerHTML = `<p style="margin-top:12px"><b>${esc(ADVICE[a.action] || a.action_label)}</b><br><span class="muted">${why}</span></p>`;
  } catch { /* advice is optional; the position itself is already shown */ }
}

/* ---------- Wallet ---------- */
async function importWallet() {
  const box = $("walletResult");
  $("btnWallet").disabled = true;
  box.innerHTML = '<div class="skeleton"></div>';
  try {
    const j = await api("/api/wallet/import", { address: $("walletAddr").value.trim() });
    if (!j.ok) throw new Error(j.error);
    const issues = (j.issues || []).map((i) => `<li>${esc(tr(i))}</li>`).join("");
    const missing = j.monthly_fee_missing ? ` برای ${num(j.monthly_fee_missing)} موقعیت نرخ کارمزد پیدا نشد و در این جمع نیست.` : "";
    box.innerHTML = `<div class="panel"><div class="muted">درآمد ماهانه از کارمزد</div>
        <div class="headline mid">${j.monthly_fee_usd == null ? "نامشخص" : usd(j.monthly_fee_usd)}</div>
        <p class="muted small">برآورد از نرخ کارمزد اخیر هر استخر، برای رنج همین موقعیت. کارمزد برنداشته جداست.${missing}</p></div>
      <p>${num(j.open_count)} موقعیت باز و ${num(j.closed_count)} موقعیت بسته پیدا شد.</p>
      ${issues ? `<ul class="muted small">${issues}</ul>` : ""}
      ${(j.open_positions || []).map(walletPanel).join("")}
      ${(j.closed_positions || []).map((p) => `<div class="panel"><h2><bdi dir="ltr">${esc(p.pair)}</bdi> <span class="muted small">بسته‌شده</span></h2>
        <dl class="pairs"><dt>سود گزارش‌شده</dt><dd>${usd(p.realized_profit_usd ?? p.provider_pnl_usd)}</dd></dl>
        <p class="muted small" style="margin-top:8px">${esc(tr(p.realized_note))}</p></div>`).join("")}`;
  } catch (err) {
    box.innerHTML = `<p class="neg">${esc(tr(err.message))}</p>`;
  } finally {
    $("btnWallet").disabled = false;
  }
}

function feeMonth(p) {
  if (p.fee_month_note === "staked") return "صفر، چون استیک شده و کارمزد نمی‌گیرد";
  if (p.fee_month_note === "out_of_range") return "صفر، چون قیمت بیرون رنج است";
  if (p.monthly_fee_usd == null) return "نامشخص";
  return usd(p.monthly_fee_usd);
}

function walletPanel(p) {
  return `<div class="panel"><h2><bdi dir="ltr">${esc(p.pair)}</bdi></h2>
    <div class="muted"><bdi>${esc(p.protocol)}</bdi>، ${esc(chainName(p.chain))}</div>
    <dl class="pairs"><dt>درآمد ماهانه از کارمزد</dt><dd>${feeMonth(p)}</dd>
      <dt>ارزش الان</dt><dd>${usd(p.current_value_usd)}</dd>
      <dt>کارمزد برداشت‌نشده</dt><dd>${usd(p.unclaimed_fees_usd)}</dd>
      <dt>پاداش</dt><dd>${usd(p.rewards_usd)}</dd>
      <dt>سود و زیان از نگاه VFAT</dt><dd>${usd(p.provider_pnl_usd)}</dd>
      <dt>رنج</dt><dd>${p.full_range ? "کامل" : p.p_lower && p.p_upper ? `${price(p.p_lower)} تا ${price(p.p_upper)}` : DASH}</dd></dl>
    <p class="muted small" style="margin-top:8px">${esc(tr(p.realized_note))}</p></div>`;
}

/* ---------- Events ---------- */
document.addEventListener("click", async (e) => {
  const el = e.target.closest("button");
  if (!el) return;
  const d = el.dataset;
  if (d.tab) go(d.tab);
  else if (d.goto) go(d.goto);
  else if (d.star) {
    toggleWatch(d.star);
    const on = watched.has(d.star);
    el.classList.toggle("on", on);
    el.setAttribute("aria-pressed", on);
  } else if (d.width) {
    prefs.width = d.width;
    savePrefs();
    renderWide();
  } else if (d.tier) {
    prefs.tier = d.tier;
    wideShown = PAGE;
    savePrefs();
    renderWide();
  } else if (d.preset) {
    pools.preset = d.preset;
    pools.shown = PAGE;
    renderPools();
  } else if (d.wide) {
    const row = wide.rows.find((r) => r.id === d.wide);
    const range = { w25: { width_pct: 25 }, w50: { range_id: "open" }, full: { range_id: "full" }, band: { range_id: "quoted" } }[prefs.width];
    openPlan(row.id, { name: row.pair, dex: row.dex, chain: row.chain }, range);
  } else if (d.pool) {
    const p = pools.rows.find((r) => r.uid === d.pool);
    openPlan(p.uid, p, p.pair_type === "stable_stable" ? {} : { range_id: "open" });
  } else if (d.range) {
    plan.range = { range_id: d.range };
    $("planWidth").value = "";
    runPlan();
  } else if (d.edit) {
    document.querySelector(`[data-form="${CSS.escape(d.edit)}"]`).classList.toggle("hidden");
  } else if (d.del && confirm("این موقعیت حذف شود؟")) {
    try {
      await api(`/api/positions/${d.del}`, null, "DELETE");
      writeStore(KEY.positions, readStore(KEY.positions, []).filter((p) => String(p.id) !== d.del));
    } catch (err) { toast(tr(err.message)); }
    loadPositions();
  }
});

document.addEventListener("submit", async (e) => {
  const id = e.target.dataset.form;
  if (!id) return;
  e.preventDefault();
  const body = Object.fromEntries([...new FormData(e.target)].map(([k, v]) => [k, Number(v)]));
  if (!(body.p_upper > body.p_lower && body.p_lower > 0)) {
    toast("حد بالا باید از حد پایین بیشتر باشد");
    return;
  }
  try { await api(`/api/positions/${id}`, body, "PUT"); }
  catch (err) { toast(tr(err.message)); }
  loadPositions();
});

function bind(id, event, fn) { $(id).addEventListener(event, fn); }
bind("wideSearch", "input", () => { wideShown = PAGE; renderWide(); });
bind("wideWatch", "change", renderWide);
bind("wideCapital", "input", (e) => { if (Number(e.target.value) > 0) { prefs.capital = Number(e.target.value); savePrefs(); renderWide(); } });
bind("wideAero", "change", (e) => { prefs.aero = e.target.checked; savePrefs(); renderWide(); });
for (const [id, key] of [["wideChain", "chain"], ["wideKind", "kind"], ["wideSort", "sort"]]) {
  bind(id, "change", (e) => { prefs[key] = e.target.value; wideShown = PAGE; savePrefs(); renderWide(); });
}
bind("wideMore", "click", () => { wideShown += PAGE; renderWide(); });
bind("poolMore", "click", () => { pools.shown += PAGE; renderPools(); });
bind("searchBox", "input", () => { pools.shown = PAGE; renderPools(); });
for (const id of ["chainFilter", "fHideTraps", "fQualityOnly"]) bind(id, "change", renderPools);
bind("planAmount", "change", runPlan);
bind("planWidth", "change", (e) => {
  const width = Number(e.target.value);
  if (width > 0 && width < 100) { plan.range = { width_pct: width }; runPlan(); }
});
bind("btnCalc", "click", runCalc);
bind("btnHedgeReplay", "click", runHedgeReplay);
bind("btnWallet", "click", importWallet);
bind("walletAddr", "keydown", (e) => { if (e.key === "Enter") importWallet(); });
bind("btnExport", "click", () => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(readStore(KEY.positions, []))], { type: "application/json" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: "lp-radar-positions.json" });
  a.click();
  URL.revokeObjectURL(url);
});
bind("btnImport", "click", () => $("importFile").click());
bind("importFile", "change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  try {
    const rows = JSON.parse(await file.text());
    if (!Array.isArray(rows)) throw new Error("bad file");
    const same = (p) => [p.name, p.chain, p.p_lower, p.p_upper, p.lp_capital_usd].join("|");
    const existing = new Set(((await api("/api/positions")).positions || []).map(same));
    const fresh = rows.filter((row) => !existing.has(same(row)));
    for (const { id, ...row } of fresh) await api("/api/positions", row);
    toast(fresh.length ? `${num(fresh.length)} موقعیت وارد شد` : "همهٔ این موقعیت‌ها از قبل هستند");
  } catch {
    toast("این فایل خوانده نشد. فایل خروجی همین سایت را انتخاب کنید.");
  }
  loadPositions();
});
bind("btnForceRefresh", "click", async (e) => {
  e.target.disabled = true;
  const before = wide?.updated_at;
  try {
    await api("/api/scanner/refresh", {});
    for (let i = 0; i < 40 && wide?.updated_at === before; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      await pollWide();
    }
    toast(wide?.updated_at === before ? "دادهٔ تازه‌ای نرسید. کمی بعد دوباره امتحان کنید." : "فهرست به‌روز شد");
  } catch (err) {
    toast(tr(err.message));
  }
  e.target.disabled = false;
});

/* ---------- Start ---------- */
$("wideCapital").value = prefs.capital;
$("wideAero").checked = prefs.aero;
$("wideKind").value = prefs.kind;
$("wideSort").value = prefs.sort;
fillChains($("wideChain"), [], "all");
fillChains($("chainFilter"), [], "all");
const remembered = readStore(KEY.wide, null);
if (remembered?.rows) applyWide(remembered);
else renderWide();
showTab(location.hash.slice(1));
setInterval(renderFreshness, 15000);
pollWide(true);
