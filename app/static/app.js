const $ = (id) => document.getElementById(id);
const LS_POS_KEY = "lp-alpha-radar-positions-v2";
const LS_WATCH = "lp-alpha-radar-watch";

let pools = [];
let selectedPool = null;
let plan = null;
let scanMeta = {};
let activePreset = "best";

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function money(n, d = 2) {
  if (n == null || Number.isNaN(Number(n))) return "—";
  const v = Number(n);
  const sign = v < 0 ? "-" : "";
  return sign + "$" + Math.abs(v).toFixed(d);
}
function pct(n, d = 1) {
  if (n == null || Number.isNaN(Number(n))) return "—";
  return Number(n).toFixed(d) + "%";
}
function showToast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  setTimeout(() => t.classList.add("hidden"), 2800);
}
function watchSet() {
  try { return new Set(JSON.parse(localStorage.getItem(LS_WATCH) || "[]")); }
  catch { return new Set(); }
}
function poolKey(p) { return p.pool_id || `${p.chain}:${p.pool_address || p.name}`; }

async function fetchWithRetry(url, opts = {}, attempts = 8) {
  const banner = $("wakeBanner");
  for (let i = 1; i <= attempts; i++) {
    try {
      const r = await fetch(url, opts);
      if (r.ok) { banner.classList.add("hidden"); return r; }
    } catch { /* retry wake */ }
    banner.classList.remove("hidden");
    banner.textContent = `Waking server… ${i}/${attempts}`;
    await new Promise((res) => setTimeout(res, 2500));
  }
  throw new Error("Server unavailable");
}

function switchTab(name) {
  document.querySelectorAll("main > section").forEach((el) => el.classList.add("hidden"));
  $("tab-" + name).classList.remove("hidden");
  document.querySelectorAll(".nav button").forEach((btn) => btn.classList.toggle("on", btn.dataset.tab === name));
  if (name === "positions") loadPositions();
  if (name === "plan") renderPlanShell();
}

function bestNow(list) {
  return (list || [])
    .filter((p) => !p.trap_risk && (p.tvl_usd || 0) >= 80000 && Number(p.net_apr || p.total_real_apr || 0) >= 6)
    .sort((a, b) => Number(b.net_apr || b.alpha_score || 0) - Number(a.net_apr || a.alpha_score || 0))
    .slice(0, 40);
}

function filteredPools() {
  const q = ($("searchBox").value || "").toLowerCase();
  let rows = pools.filter((p) => {
    if (activePreset === "watch" && !watchSet().has(poolKey(p))) return false;
    if (activePreset === "hedge" && !(p.hedge && p.hedge.hedgeable)) return false;
    if (activePreset === "vfat" && !(p.vfat_supported || String(p.dex || "").toLowerCase().includes("aero"))) return false;
    if ($("fHideTraps").checked && p.trap_risk) return false;
    if ($("fQualityOnly").checked && p.quality_ok === false) return false;
    if (q && !(`${p.name} ${p.dex} ${p.chain}`.toLowerCase().includes(q))) return false;
    return true;
  });
  if (activePreset === "best") return bestNow(rows.length ? rows : pools);
  return rows;
}

function renderPools() {
  const cards = $("poolCards");
  const body = $("poolBody");
  cards.innerHTML = "";
  body.innerHTML = "";
  const rows = filteredPools();
  $("deskWrap").classList.toggle("hidden", window.innerWidth < 860);
  if (!rows.length) {
    cards.innerHTML = '<div class="card muted">No pools in this filter.</div>';
    return;
  }
  for (const p of rows) {
    const btn = document.createElement("button");
    btn.className = "pool";
    btn.type = "button";
    btn.innerHTML = `<b>${esc(p.name)}</b>
      <span class="muted">${esc(p.chain)} · ${esc(p.dex)}</span>
      <span>Net ${pct(p.net_apr ?? p.total_real_apr)} · TVL ${money(p.tvl_usd, 0)}</span>
      <span class="muted">${esc((p.quality_labels || []).join(" ") || "Tap to plan this pool")}</span>`;
    btn.onclick = () => openPlan(p);
    cards.appendChild(btn);
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${esc(p.name)}<div class="muted">${esc(p.dex)}</div></td><td>${esc(p.chain)}</td><td>${pct(p.net_apr ?? p.total_real_apr)}</td><td>${money(p.tvl_usd, 0)}</td><td><button class="btn" type="button">Plan</button></td>`;
    tr.querySelector("button").onclick = () => openPlan(p);
    body.appendChild(tr);
  }
}

function updateChains() {
  const sel = $("chainFilter");
  const cur = sel.value || "all";
  const chains = [...new Set(pools.map((p) => p.chain).filter(Boolean))].sort();
  sel.innerHTML = '<option value="all">All chains</option>' + chains.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
  sel.value = chains.includes(cur) || cur === "all" ? cur : "all";
}

async function loadScanner() {
  const chain = $("chainFilter").value || "all";
  try {
    const r = await fetchWithRetry(`/api/scanner/pools?chain=${encodeURIComponent(chain)}`);
    const j = await r.json();
    pools = j.pools || [];
    scanMeta = j;
    updateChains();
    const stale = Object.entries(j.source_status || {})
      .filter(([, row]) => String(row.error || "").toLowerCase().includes("stale") || String(row.error || "").includes("429"))
      .map(([name]) => name);
    $("scanStatus").textContent = `${pools.length} pools · updated ${j.last_updated_utc || "—"}${stale.length ? " · stale/partial: " + stale.join(", ") : ""}`;
    renderPools();
  } catch (e) {
    $("scanStatus").textContent = "Scan failed: " + e.message;
  }
}

function poolSpot(p) {
  const px0 = Number(p.token0_price_usd || 0);
  const px1 = Number(p.token1_price_usd || 0);
  if (px0 > 0 && px1 > 0) return px0 / px1;
  return null;
}

function poolRouteAprs(pool) {
  if (!pool) return { fee: 0, reward: 0 };
  const fee = Number(pool.real_fee_apr ?? pool.direct_fee_apr ?? pool.fee_apr ?? 0);
  const reward = Number(pool.gauge_reward_apr ?? pool.reward_apr ?? 0);
  const exclusive = !!pool.routes_exclusive;
  const route = String(pool.yield_route || "");
  if (exclusive && route === "gauge") return { fee: 0, reward: reward > 0 ? reward : 0 };
  if (exclusive) return { fee: fee > 0 ? fee : 0, reward: 0 };
  return { fee: fee > 0 ? fee : 0, reward: reward > 0 ? reward : 0 };
}

function poolFeeApr(position) {
  return poolRouteAprs(poolMatch(position)).fee;
}

function quotedBound(position, pool, side) {
  if (!pool || pool.apr_band_min_pct == null || pool.apr_band_max_pct == null || !(position.mark_px > 0)) return null;
  const pct = side === "min" ? Number(pool.apr_band_min_pct) : Number(pool.apr_band_max_pct);
  return position.mark_px * (1 + pct / 100);
}

function poolMatch(position) {
  return pools.find((p) =>
    (position.pool_address && p.pool_address && p.pool_address.toLowerCase() === String(position.pool_address).toLowerCase())
    || (p.name === position.name && p.chain === position.chain)
  );
}

function quoteLabel(p, price) {
  const t0 = p.token0_symbol || p.token0 || "token0";
  const t1 = p.token1_symbol || p.token1 || "token1";
  if (price == null || Number.isNaN(Number(price))) return `${t1} per ${t0}`;
  return `${Number(price).toPrecision(6)} ${t1} per ${t0}`;
}

function openPlan(p) {
  selectedPool = p;
  plan = null;
  switchTab("plan");
  renderPlanShell();
  runPlan();
}

function renderPlanShell() {
  if (!selectedPool) {
    $("planEmpty").classList.remove("hidden");
    $("planBody").classList.add("hidden");
    return;
  }
  $("planEmpty").classList.add("hidden");
  $("planBody").classList.remove("hidden");
  $("planPool").innerHTML = `<b>${esc(selectedPool.name)}</b><div class="muted">${esc(selectedPool.chain)} · ${esc(selectedPool.dex)}</div><div id="planQuote">${esc(quoteLabel(selectedPool, poolSpot(selectedPool)))}</div>`;
}

function rangeVisual(pNow, lower, upper) {
  const span = Math.max(upper - lower, pNow * 0.02);
  const pad = span * 0.35;
  const min = lower - pad;
  const max = upper + pad;
  const left = ((lower - min) / (max - min)) * 100;
  const width = ((upper - lower) / (max - min)) * 100;
  const now = Math.max(0, Math.min(100, ((pNow - min) / (max - min)) * 100));
  return `<div class="range-visual">
    <div class="range-track">
      <div class="range-fill" style="left:${left}%;width:${width}%"></div>
      <div class="range-now" style="left:calc(${now}% - 2px)"></div>
    </div>
    <div class="range-labels"><span>Lower ${Number(lower).toPrecision(6)}</span><span>Now ${Number(pNow).toPrecision(6)}</span><span>Upper ${Number(upper).toPrecision(6)}</span></div>
  </div>`;
}

function profitCard(profit) {
  if (!profit) return "";
  if (profit.available === false) {
    return `<div class="card">
      <div class="muted">${esc(profit.period_label || "Last 30 days")}</div>
      <div class="profit">Unavailable</div>
      <p>${esc(profit.reason || "Historical result unavailable.")}</p>
      <p class="muted">No estimate is shown as actual profit.</p>
    </div>`;
  }
  const net = profit.net_profit_usd;
  const cls = net == null ? "" : net >= 0 ? "pos" : "neg";
  const flags = [];
  if (!profit.verified) flags.push('<span class="kind missing">Unverified</span>');
  return `<div class="card">
    <div class="row"><span class="kind ${esc(profit.kind === "historical" ? "historical" : "estimate")}">${esc(profit.kind_label)}</span>${flags.join("")}</div>
    <div class="profit ${cls}">${money(net)}</div>
    <div><b>${esc(profit.period_label || "Last 30 days")}</b> · ${esc(profit.headline_note || profit.kind_label)}</div>
    <div class="muted">${pct(profit.net_profit_pct)} of ${money(profit.capital_usd, 0)} · LP result for this range</div>
    <div class="break" style="margin-top:10px">
      <span>Fees</span><span>${money(profit.fees_usd)}</span>
      <span>Rewards</span><span>${money(profit.rewards_usd)}</span>
      <span>Price change / IL</span><span>${money(profit.price_change_usd)}</span>
      <span>Gas, entry and exit (est.)</span><span>${money(profit.gas_usd)}</span>
      <span>Swap costs, entry and exit (est.)</span><span>${money(profit.swap_usd)}</span>
      <span>LP end value</span><span>${money(profit.lp_end_usd)}</span>
      <span>Holding end value</span><span>${money(profit.hodl_end_usd)}</span>
      <span>Holding profit, same 30 days</span><span>${money(profit.hodl_profit_usd)}</span>
      <span>LP versus holding, same 30 days</span><span>${money(profit.vs_hodl_usd)}</span>
    </div>
    <p class="muted">${esc((profit.notes || []).filter(Boolean).join(" "))}</p>
  </div>`;
}

function scenarioCard(scenarios) {
  if (!scenarios) return "";
  return `<div class="card">
    <b>${esc(scenarios.label || "Price-shock scenarios")}</b>
    <p class="muted">${esc(scenarios.note || "")}</p>
    ${(scenarios.rows || []).map((row) => `<div class="break" style="margin-top:8px">
      <span>${esc(row.label)} · LP</span><span>${money(row.lp_profit_usd)}</span>
      <span>${esc(row.label)} · holding</span><span>${money(row.hodl_profit_usd)}</span>
      <span>${esc(row.label)} · LP vs holding</span><span>${money(row.vs_hodl_usd)}</span>
    </div>`).join("")}
  </div>`;
}

async function runPlan() {
  if (!selectedPool) return;
  const amount = Number($("planAmount").value || 0);
  $("planResult").innerHTML = '<div class="card muted">Loading the last 30 days for this range…</div>';
  try {
    const payload = { pool: selectedPool, capital_usd: amount };
    if (plan?.selected_range) {
      payload.p_lower = plan.selected_range.p_lower;
      payload.p_upper = plan.selected_range.p_upper;
    }
    const r = await fetch("/api/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || "plan failed");
    const selected = plan?.selected_range || null;
    plan = j;
    if (selected) plan.selected_range = selected;
    if ($("planQuote") && j.quote?.display) $("planQuote").textContent = j.quote.display;
    const rec = j.recommended;
    $("calcPa").value = rec.p_lower;
    $("calcPb").value = rec.p_upper;
    $("calcSpot").value = j.p_now;
    $("calcLp").value = amount;
    $("planResult").innerHTML = `
      <div class="card">
        <div class="muted">Recommended range</div>
        <div class="profit">${Number(rec.p_lower).toPrecision(6)} – ${Number(rec.p_upper).toPrecision(6)}</div>
        <div>${pct(rec.lower_pct)} to ${pct(rec.upper_pct)} from the current price</div>
        <div class="muted">${esc(j.quote?.display || quoteLabel(selectedPool, j.p_now))}</div>
        ${rangeVisual(j.p_now, rec.p_lower, rec.p_upper)}
        <div class="muted">30-day realized volatility ${pct(j.realized_vol_pct)} · ${esc(j.vol_source)}</div>
      </div>
      ${profitCard(j.profit)}
      ${scenarioCard(j.scenarios)}
      <div class="card">
        <b>Other ranges</b>
        ${(j.suggestions || []).map((s) => `<button class="btn" style="width:100%;margin-top:8px" data-id="${esc(s.id)}" type="button">${esc(s.label)} · ${Number(s.p_lower).toPrecision(6)} – ${Number(s.p_upper).toPrecision(6)} (${pct(s.lower_pct)} / ${pct(s.upper_pct)})</button>`).join("")}
      </div>
      <div class="card">
        <button id="btnCompare" class="btn primary" type="button" style="width:100%">Compare 30 and 90 day history</button>
        <div id="compareBox" class="muted" style="margin-top:8px">Historical checks use VFAT when it can finish. Busy pools fall back to a labeled daily estimate.</div>
      </div>
      <div class="card">
        <button id="btnHedgeReplay" class="btn" type="button" style="width:100%">Replay LP + short hedge</button>
        <div id="hedgeBox" class="muted" style="margin-top:8px">Uses Hyperliquid or Lighter history when available. Missing history is labeled, never invented.</div>
      </div>`;
    $("planResult").querySelectorAll("button[data-id]").forEach((btn) => {
      btn.onclick = () => {
        const s = (j.suggestions || []).find((x) => x.id === btn.dataset.id);
        if (!s) return;
        plan.recommended = s;
        plan.selected_range = s;
        $("calcPa").value = s.p_lower;
        $("calcPb").value = s.p_upper;
        runPlan();
      };
    });
    $("btnCompare").onclick = compareHistory;
    $("btnHedgeReplay").onclick = runHedgeReplay;
  } catch (e) {
    $("planResult").innerHTML = `<div class="card">${esc(e.message)}</div>`;
  }
}

function runPlanWithRange(s) {
  if (plan) plan.selected_range = s;
  runPlan();
}

async function compareHistory() {
  $("compareBox").textContent = "Running 30 and 90 day comparisons. This can take a minute…";
  const r = await fetch("/api/ranges/compare", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pool: selectedPool, capital_usd: Number($("planAmount").value || 1000), p_now: plan?.p_now, suggestions: plan?.suggestions || [] }),
  });
  const j = await r.json();
  $("compareBox").innerHTML = (j.comparisons || []).map((row) => {
    const w30 = row.windows?.["30"] || {};
    const w90 = row.windows?.["90"] || {};
    const line = (w) => `${esc(w.kind || w.status || "missing")} · net ${money(w.pnl_usd)} · fees ${money(w.fees_usd)} · rewards ${money(w.rewards_usd ?? w.emissions_usd)} · gas ${money(w.gas_usd)} · swap ${money(w.swap_usd)} · inventory ${money(w.price_change_usd)} · in range ${pct(w.time_in_range_pct)} · ${w.verified ? "verified" : "unverified"}`;
    return `<div style="margin-top:8px"><b>${esc(row.label)}</b><div>30d: ${line(w30)}</div><div>90d: ${line(w90)}</div><div class="muted">${esc(w30.reason || w90.reason || "Inventory includes token USD price moves, not only impermanent loss.")}</div></div>`;
  }).join("") || "No comparison returned.";
}

async function runHedgeReplay() {
  const rec = plan?.recommended;
  if (!rec || !selectedPool) return;
  $("hedgeBox").textContent = "Loading hedge history…";
  const venue = (selectedPool.hedge?.venue || "Hyperliquid").toLowerCase().includes("lighter") ? "lighter" : "hyperliquid";
  const r = await fetch("/api/replay/hedge", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      chain: selectedPool.chain,
      token0_address: selectedPool.token0_address,
      token1_address: selectedPool.token1_address,
      p_lower: rec.p_lower,
      p_upper: rec.p_upper,
      capital_usd: Number($("planAmount").value || 1000),
      fee_apr: selectedPool.real_fee_apr || selectedPool.fee_apr || 0,
      reward_apr: selectedPool.reward_apr || 0,
      days: 30,
      venue,
      ticker: selectedPool.hedge?.ticker || selectedPool.token0_symbol || "ETH",
      volatile_is_token0: selectedPool.volatile_token0 !== false,
      apr_already_concentrated: !!selectedPool.apr_already_concentrated,
      pool: selectedPool,
    }),
  });
  const j = await r.json();
  const h = j.hedge || {};
  $("hedgeBox").innerHTML = `<div><span class="kind ${esc(j.kind || "estimate")}">${esc(j.kind || "estimate")}</span> ${j.verified ? "verified" : "unverified"}</div>
    <div>Combined PnL ${money(j.combined_pnl_usd)}</div>
    <div>LP fees ${money(j.lp?.fees_usd)} · LP price change ${money(j.lp?.price_change_usd)}</div>
    <div>Hedge trading ${money(h.hedge_trading_usd)} · funding ${money(h.hedge_funding_usd)} · fees ${money(h.trading_fees_usd)}</div>
    <div>Liquidation price ${h.liquidation_price ? Number(h.liquidation_price).toPrecision(6) : "—"} · liquidated ${h.liquidated ? "yes" : "no"}</div>
    <div class="muted">${esc((j.notes || []).join(" "))}</div>`;
}

async function runCalc() {
  if (!selectedPool) return;
  const body = {
    pool: selectedPool,
    lp_capital_usd: Number($("planAmount").value || $("calcLp").value),
    p_now: Number($("calcSpot").value || poolSpot(selectedPool)),
    p_a: Number($("calcPa").value),
    p_b: Number($("calcPb").value),
    mode: $("calcMode").value,
    exempt_token: $("calcExempt").value,
    portfolio_total_usd: Number($("calcPort").value),
    free_cash_usd: Number($("calcFree").value),
    open_position_count: Number($("calcOpen").value),
    volatile_is_token0: selectedPool.volatile_token0 !== false,
  };
  const r = await fetch("/api/calculator/go-no-go", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json();
  $("goBanner").textContent = j.verdict === "GO" ? "GO" : "NO-GO: " + (j.violations || []).join("; ");
  $("calcWarnings").textContent = (j.warnings || []).join(" · ");
  const snap = j.snapshot || {};
  $("calcMetrics").innerHTML = `Short ${Number(snap.short_units || 0).toFixed(4)} · liq ${Number(snap.liquidation_price || 0).toPrecision(6)} · ${esc(snap.range_status || "")}`;
  window._lastCalc = { body, j };
}

async function savePosition() {
  if (!selectedPool) return;
  if (!window._lastCalc) await runCalc();
  const body = window._lastCalc.body;
  const j = window._lastCalc.j;
  const payload = {
    name: selectedPool.name,
    pair: selectedPool.name,
    chain: selectedPool.chain,
    dex: selectedPool.dex,
    mode: body.mode,
    exempt_token: body.exempt_token,
    lp_capital_usd: body.lp_capital_usd,
    p_lower: body.p_a,
    p_upper: body.p_b,
    volatile_is_token0: body.volatile_is_token0,
    current_short_units: j.snapshot?.short_units || 0,
    hedge_ticker: j.hedge?.ticker || "",
    base_ticker: j.hedge?.ticker || "",
    quote_ticker: `${selectedPool.token1_symbol || selectedPool.token1 || "TOKEN1"}/${selectedPool.token0_symbol || selectedPool.token0 || "TOKEN0"}`,
    hedge_venue: j.hedge?.venue || "",
    leverage: 10,
    entry_price: Number(selectedPool.hedge?.mark_px || body.p_now),
    portfolio_total_usd: body.portfolio_total_usd,
    pool_address: selectedPool.pool_address || "",
    token0_address: selectedPool.token0_address || "",
    token1_address: selectedPool.token1_address || "",
  };
  await fetch("/api/positions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  showToast("Saved to positions");
  switchTab("positions");
}

async function loadPositions() {
  $("posStatus").textContent = "Loading…";
  const status = await (await fetch("/api/alerts/status")).json();
  $("alertStatus").textContent = status.enabled
    ? "Phone alerts are on. Duplicate alerts wait for the cooldown."
    : "Phone alerts are off. Set NTFY_ENABLED and NTFY_TOPIC to send ntfy notifications. " + (status.ephemeral_note || "");
  const r = await fetchWithRetry("/api/positions");
  const j = await r.json();
  let list = j.positions || [];
  const cached = localStorage.getItem(LS_POS_KEY);
  if (!list.length && cached) {
    try { list = JSON.parse(cached); } catch { /* ignore */ }
  } else {
    localStorage.setItem(LS_POS_KEY, JSON.stringify(list));
  }
  $("posStatus").textContent = `${list.length} position(s)`;
  const wrap = $("posCards");
  wrap.innerHTML = "";
  for (const p of list) {
    const el = document.createElement("div");
    el.className = "card";
    el.innerHTML = `<b>${esc(p.name)}</b>
      <div class="${p.range_status === "OUT OF RANGE" ? "profit neg" : ""}" style="font-size:20px">${esc(p.range_status || "")}</div>
      ${rangeVisual(p.mark_px || 0, p.p_lower, p.p_upper)}
      <div class="muted">Mark ${Number(p.mark_px || 0).toPrecision(6)} · drift ${pct(p.delta_drift_pct)} · funding ${pct(p.funding_apr)}</div>
      ${(p.alerts || []).map((a) => `<div class="flag" style="margin-top:6px;padding:6px;border-radius:8px">${esc(a)}</div>`).join("")}
      <div id="advice-${p.id}" class="muted" style="margin-top:8px"></div>
      <div class="row" style="margin-top:8px">
        <button class="btn" data-edit="${p.id}" type="button">Edit</button>
        <button class="btn" data-del="${p.id}" type="button">Delete</button>
      </div>`;
    wrap.appendChild(el);
    if (p.range_status === "OUT OF RANGE" || String(p.range_status || "").startsWith("NEAR")) {
      fetch("/api/rebalance/advice", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          p_now: p.mark_px,
          p_lower: p.p_lower,
          p_upper: p.p_upper,
          capital_usd: p.lp_capital_usd,
          fee_apr: poolRouteAprs(poolMatch(p)).fee,
          reward_apr: poolRouteAprs(poolMatch(p)).reward,
          routes_exclusive: !!poolMatch(p)?.routes_exclusive,
          yield_route: poolMatch(p)?.yield_route || "",
          concentrated_liquidity: !!(poolMatch(p)?.apr_already_concentrated || String(poolMatch(p)?.category || "").startsWith("CLMM") || poolMatch(p)?.tick_spacing),
          chain: p.chain,
          apr_already_concentrated: !!poolMatch(p)?.apr_already_concentrated,
          quoted_lower: quotedBound(p, poolMatch(p), "min"),
          quoted_upper: quotedBound(p, poolMatch(p), "max"),
        }),
      }).then((res) => res.json()).then((adv) => {
        const box = $("advice-" + p.id);
        if (box) box.innerHTML = `<b>${esc(adv.action_label)}</b><div>${esc(adv.explanation)}</div><div class="muted">Move cost estimate ${money(adv.move_cost?.total_usd)} · ${esc(adv.kind)}</div>`;
      }).catch(() => {});
    }
    el.querySelector("[data-del]").onclick = async () => {
      await fetch(`/api/positions/${p.id}`, { method: "DELETE" });
      loadPositions();
    };
    el.querySelector("[data-edit]").onclick = async () => {
      const cap = prompt("LP capital USD", p.lp_capital_usd); if (cap == null) return;
      const pl = prompt("Lower price", p.p_lower); if (pl == null) return;
      const pu = prompt("Upper price", p.p_upper); if (pu == null) return;
      await fetch(`/api/positions/${p.id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lp_capital_usd: +cap, p_lower: +pl, p_upper: +pu }) });
      loadPositions();
    };
  }
}

async function importWallet() {
  const address = $("walletAddr").value.trim();
  $("walletResult").innerHTML = '<div class="card muted">Looking up public LP positions…</div>';
  const r = await fetch("/api/wallet/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ address }),
  });
  const j = await r.json();
  if (!j.ok) {
    $("walletResult").innerHTML = `<div class="card">${esc(j.error || "Import failed")}</div>`;
    return;
  }
  const open = (j.open_positions || []).map((p) => `<div class="card">
      <div class="row"><b>${esc(p.pair)}</b><span class="kind snapshot historical">${esc(p.kind)}</span>${p.verified ? "" : '<span class="kind missing">Unverified</span>'}</div>
      <div class="muted">${esc(p.chain)} · ${esc(p.protocol)} · ${esc(p.status)}</div>
      <div>Current value ${money(p.current_value_usd)}</div>
      <div>Unclaimed fees ${money(p.unclaimed_fees_usd)} · rewards ${money(p.rewards_usd)}</div>
      <div>Provider PnL ${money(p.provider_pnl_usd)} · realized ${money(p.realized_profit_usd)}</div>
      ${p.full_range ? '<div class="muted">Full range</div>' : (p.p_lower && p.p_upper ? `<div class="muted">Range ${Number(p.p_lower).toPrecision(6)} – ${Number(p.p_upper).toPrecision(6)}</div>` : "")}
      <div class="muted">${esc(p.realized_note || "")}</div>
      ${(p.missing || []).length ? `<div class="muted">Missing: ${esc(p.missing.join(", "))}</div>` : ""}
    </div>`).join("");
  const closed = (j.closed_positions || []).map((p) => `<div class="card">
      <b>${esc(p.pair)}</b> · closed
      <div>Reported profit ${money(p.realized_profit_usd ?? p.provider_pnl_usd)}</div>
      <div class="muted">${esc(p.realized_note || "")}</div>
    </div>`).join("");
  $("walletResult").innerHTML = `<div class="card muted">${esc(j.privacy)} ${esc(j.coverage_note)}</div>
    <div class="card">${j.open_count} open · ${j.closed_count} closed ${(j.issues || []).length ? "· " + esc(j.issues.join("; ")) : ""}</div>
    ${open || '<div class="card muted">No open LP positions found on the scanned chains.</div>'}
    ${closed}`;
}

document.querySelectorAll(".nav button").forEach((btn) => btn.onclick = () => switchTab(btn.dataset.tab));
document.querySelectorAll("[data-preset]").forEach((btn) => btn.onclick = () => {
  activePreset = btn.dataset.preset;
  document.querySelectorAll("[data-preset]").forEach((b) => b.classList.toggle("on", b === btn));
  renderPools();
});
$("searchBox").oninput = renderPools;
$("chainFilter").onchange = loadScanner;
$("fHideTraps").onchange = renderPools;
$("fQualityOnly").onchange = renderPools;
$("btnPlan").onclick = runPlan;
$("planAmount").onchange = runPlan;
$("btnCalc").onclick = runCalc;
$("btnSave").onclick = savePosition;
$("btnPosRefresh").onclick = loadPositions;
$("btnWallet").onclick = importWallet;
$("btnExport").onclick = () => {
  const blob = new Blob([localStorage.getItem(LS_POS_KEY) || "[]"], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "lp-alpha-positions.json";
  a.click();
};
$("btnImport").onclick = () => $("importFile").click();
$("importFile").onchange = async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const arr = JSON.parse(await f.text());
  localStorage.setItem(LS_POS_KEY, JSON.stringify(arr));
  for (const row of arr) {
    if (!row.id) await fetch("/api/positions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(row) });
  }
  loadPositions();
};
$("btnForceRefresh").onclick = async () => {
  await fetch("/api/scanner/refresh", { method: "POST" });
  showToast("Scan started");
  setTimeout(loadScanner, 2500);
};
async function checkHealth() {
  try {
    const j = await (await fetch("/api/health")).json();
    $("health").textContent = j.status === "ok" ? "Online" : "API issue";
  } catch {
    $("health").textContent = "Offline";
  }
}
setInterval(() => {
  const sec = scanMeta.next_refresh_in_seconds;
  $("refreshCountdown").textContent = sec == null ? "" : `Next refresh ${Math.max(0, Math.floor(sec))}s`;
}, 1000);
checkHealth();
loadScanner();
