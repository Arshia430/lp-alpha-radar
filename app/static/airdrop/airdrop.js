/**
 * Isolated airdrop UI. All storage keys start with airdrop_radar_v1_.
 * To add projects, edit app/airdrop/seed.py (see the comment at the top).
 * Live TVL is optional: GET /api/airdrop/projects merges DefiLlama when it responds.
 */
(function () {
  const KEY_RETENTION = "airdrop_radar_v1_retention";
  const KEY_CACHE = "airdrop_radar_v1_cache";
  const root = document.getElementById("airdropRoot");
  const statusEl = document.getElementById("airdropStatus");

  function readJson(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch {
      return fallback;
    }
  }

  function writeJson(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch { /* quota / private mode */ }
  }

  class AirdropBoundary {
    constructor(host) { this.host = host; }
    async run(fn) {
      try {
        await fn();
      } catch (err) {
        this.host.innerHTML = `<div class="border border-red-800 bg-red-950/40 text-red-200 p-3 rounded">Airdrop module error: ${String(err.message || err)}. The DeFi terminal is unaffected. <a class="underline" href="/">Back</a></div>`;
      }
    }
  }

  const boundary = new AirdropBoundary(root);
  let projects = [];
  let filters = { chain: "all", minScore: 0, preToken: false };

  function retentionRows() {
    const rows = readJson(KEY_RETENTION, []);
    return Array.isArray(rows) ? rows : [];
  }

  function saveRetention(rows) {
    writeJson(KEY_RETENTION, rows);
  }

  function daysSince(iso) {
    if (!iso) return 999;
    const t = Date.parse(iso);
    if (Number.isNaN(t)) return 999;
    return (Date.now() - t) / 86400000;
  }

  function paint() {
    const chains = ["all", ...new Set(projects.flatMap(p => p.chains || []))];
    let rows = projects.filter(p => {
      if (filters.chain !== "all" && !(p.chains || []).includes(filters.chain)) return false;
      if ((p.alphaScore || 0) < filters.minScore) return false;
      if (filters.preToken && p.has_token) return false;
      return true;
    });
    const cards = rows.map(p => {
      const flags = (p.flags || []).map(f => `<span class="border border-border px-1 rounded text-slate-400">${f}</span>`).join(" ");
      return `<article class="border border-border rounded p-3 space-y-1">
        <div class="flex justify-between"><b>${esc(p.name)}</b><span class="text-cyan-300">${p.alphaScore}</span></div>
        <div class="text-slate-500">${esc((p.chains || []).join(", "))} · ${p.has_token ? "token live" : "pre-token"}</div>
        <div>Funding $${fmt(p.funding_usd)} · users ${fmt(p.users_est, 0)} · TVL $${fmt(p.tvl_usd)} · 7d ${Number(p.tvl_change_7d_pct || 0).toFixed(1)}%</div>
        <div class="flex flex-wrap gap-1">${flags}</div>
        <a class="text-emerald-400" href="${esc(p.url)}" target="_blank" rel="noopener">Open project ↗</a>
      </article>`;
    }).join("") || `<p class="text-slate-500">No projects match these filters. Lower the minimum score.</p>`;

    const retention = retentionRows().map((row, i) => {
      const age = daysSince(row.last);
      const late = age > (row.windowDays || 7);
      return `<div class="border border-border rounded p-2 flex flex-wrap justify-between gap-2 ${late ? "border-amber-700" : ""}">
        <div><b>${esc(row.label)}</b> <span class="text-slate-500">${esc(row.address)}</span><br/>${esc(row.project)} · last ${esc(row.last || "never")} ${late ? "· overdue" : ""}</div>
        <div class="flex gap-2">
          <button data-i="${i}" class="mark text-emerald-400">Mark interacted today</button>
          <button data-i="${i}" class="drop text-red-400">Remove</button>
        </div>
      </div>`;
    }).join("") || `<p class="text-slate-500">No wallets yet.</p>`;

    root.innerHTML = `
      <section class="flex flex-wrap gap-2 mb-3 text-[11px]">
        <label>Chain <select id="afChain" class="bg-panel border border-border rounded px-2 py-1">${chains.map(c => `<option ${c === filters.chain ? "selected" : ""}>${esc(c)}</option>`).join("")}</select></label>
        <label>Min score <input id="afScore" type="number" min="0" max="100" value="${filters.minScore}" class="bg-panel border border-border rounded px-2 py-1 w-16" /></label>
        <label class="flex items-center gap-1"><input id="afPre" type="checkbox" ${filters.preToken ? "checked" : ""}/> Pre-token only</label>
      </section>
      <div class="grid md:grid-cols-2 gap-2 mb-8">${cards}</div>
      <h2 class="text-accent mb-2">Wallet retention</h2>
      <form id="retForm" class="flex flex-wrap gap-2 mb-3">
        <input name="label" required placeholder="Label" class="bg-panel border border-border rounded px-2 py-1" />
        <input name="address" required placeholder="Address" class="bg-panel border border-border rounded px-2 py-1 flex-1 min-w-[160px]" />
        <input name="project" required placeholder="Project" class="bg-panel border border-border rounded px-2 py-1" />
        <input name="windowDays" type="number" min="1" value="7" class="bg-panel border border-border rounded px-2 py-1 w-16" />
        <button class="border border-cyan-800 text-cyan-300 px-2 py-1 rounded" type="submit">Add wallet</button>
      </form>
      <div class="space-y-2">${retention}</div>`;

    document.getElementById("afChain").onchange = (e) => { filters.chain = e.target.value; paint(); };
    document.getElementById("afScore").onchange = (e) => { filters.minScore = Number(e.target.value) || 0; paint(); };
    document.getElementById("afPre").onchange = (e) => { filters.preToken = e.target.checked; paint(); };
    document.getElementById("retForm").onsubmit = (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const rows = retentionRows();
      rows.push({
        label: String(fd.get("label")),
        address: String(fd.get("address")),
        project: String(fd.get("project")),
        windowDays: Number(fd.get("windowDays")) || 7,
        last: "",
      });
      saveRetention(rows);
      paint();
    };
    root.querySelectorAll(".mark").forEach(btn => btn.onclick = () => {
      const rows = retentionRows();
      const row = rows[Number(btn.dataset.i)];
      if (row) row.last = new Date().toISOString().slice(0, 10);
      saveRetention(rows);
      paint();
    });
    root.querySelectorAll(".drop").forEach(btn => btn.onclick = () => {
      const rows = retentionRows();
      rows.splice(Number(btn.dataset.i), 1);
      saveRetention(rows);
      paint();
    });
  }

  function esc(s) { return String(s ?? "").replace(/[&<>"]/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch])); }
  function fmt(n, d) {
    const v = Number(n) || 0;
    if (Math.abs(v) >= 1e9) return (v / 1e9).toFixed(2) + "B";
    if (Math.abs(v) >= 1e6) return (v / 1e6).toFixed(1) + "M";
    if (Math.abs(v) >= 1e3) return (v / 1e3).toFixed(1) + "K";
    return v.toFixed(d == null ? 0 : d);
  }

  async function load() {
    const cached = readJson(KEY_CACHE, null);
    if (cached && Array.isArray(cached.projects)) {
      projects = cached.projects;
      paint();
      statusEl.textContent = "Showing cached list…";
    }
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 8000);
    try {
      const res = await fetch("/api/airdrop/projects", { signal: ctrl.signal });
      if (!res.ok) throw new Error("HTTP " + res.status);
      const body = await res.json();
      projects = body.projects || [];
      writeJson(KEY_CACHE, { projects, at: Date.now() });
      statusEl.textContent = `${projects.length} projects · ${body.source || "seed"}`;
      paint();
    } catch (err) {
      if (!projects.length) throw err;
      statusEl.textContent = "Live refresh failed. Cached/seed list kept. " + (err.message || "");
    } finally {
      clearTimeout(timer);
    }
  }

  boundary.run(load);
})();
