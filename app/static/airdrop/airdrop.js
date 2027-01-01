/**
 * Isolated airdrop UI. All storage keys start with airdrop_radar_v1_.
 * To add projects, edit app/airdrop/seed.py (see the comment at the top).
 * Live TVL is optional: GET /api/airdrop/projects merges DefiLlama when it responds.
 */
(function () {
  const KEY_RETENTION = "airdrop_radar_v1_retention";
  const KEY_CACHE = "airdrop_radar_v1_cache";
  const BAD_FLAGS = { SATURATED: "شلوغ", TVL_DOWN: "نقدینگی رو به کاهش", TOKEN_LIVE: "توکن منتشر شده" };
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
        this.host.innerHTML = `<p class="neg">${tr(err.message || err)}</p>`;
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
    const cards = rows.map(p => `<article class="item">
        <div class="who"><b><bdi>${esc(p.name)}</bdi></b>
          <div class="meta">${esc((p.chains || []).map(chainName).join("، "))}، ${p.has_token ? "توکن دارد" : "هنوز توکن ندارد"}</div></div>
        <div class="net"><b>${num(p.alphaScore)}</b><span>امتیاز از ${num(100)}</span></div>
        <div class="facts">
          <span>سرمایهٔ جذب‌شده <b>${p.funding_usd ? usdShort(p.funding_usd) : "نامشخص"}</b></span>
          <span>کاربران <b>${num(p.users_est)}</b></span>
          <span>نقدینگی <b>${p.tvl_usd ? usdShort(p.tvl_usd) : "نامشخص"}</b></span>
          <span>تغییر ۷ روز <b>${pct(p.tvl_change_7d_pct)}</b></span>
          <a href="${esc(p.url)}" target="_blank" rel="noopener">سایت پروژه</a>
        </div>
        <div class="warns">${(p.flags || []).filter(f => BAD_FLAGS[f]).map(f => `<span class="warn">${BAD_FLAGS[f]}</span>`).join("")}</div>
      </article>`).join("") || `<div class="empty"><p>با این فیلترها پروژه‌ای نیست. حداقل امتیاز را کمتر کنید.</p></div>`;

    const retention = retentionRows().map((row, i) => {
      const late = daysSince(row.last) > (row.windowDays || 7);
      return `<div class="panel"><b>${esc(row.label)}</b> <bdi dir="ltr" class="muted small">${esc(row.address)}</bdi>
        <div class="muted">${esc(row.project)}، آخرین فعالیت: ${row.last ? new Date(row.last).toLocaleDateString("fa-IR") : "ثبت نشده"}${late ? ' <span class="warn">عقب افتاده</span>' : ""}</div>
        <div class="row" style="margin-top:8px">
          <button data-i="${i}" class="btn mark" type="button">امروز فعالیت کردم</button>
          <button data-i="${i}" class="btn quiet drop" type="button">حذف</button>
        </div></div>`;
    }).join("") || `<p class="muted">هنوز کیف پولی اضافه نکرده‌اید.</p>`;

    root.innerHTML = `
      <div class="controls">
        <label class="field"><span class="label">شبکه</span><select id="afChain">${chains.map(c => `<option value="${esc(c)}" ${c === filters.chain ? "selected" : ""}>${c === "all" ? "همهٔ شبکه‌ها" : esc(chainName(c))}</option>`).join("")}</select></label>
        <label class="field"><span class="label">حداقل امتیاز</span><input id="afScore" type="number" min="0" max="100" value="${filters.minScore}" /></label>
        <label class="check"><input id="afPre" type="checkbox" ${filters.preToken ? "checked" : ""}/> فقط بدون توکن</label>
      </div>
      <div class="list">${cards}</div>
      <h1>یادآور فعالیت کیف پول‌ها</h1>
      <p class="muted">فقط در همین مرورگر ذخیره می‌شود.</p>
      <form id="retForm" class="controls">
        <label class="field"><span class="label">نام</span><input name="label" required /></label>
        <label class="field"><span class="label">آدرس عمومی</span><input name="address" required dir="ltr" /></label>
        <label class="field"><span class="label">پروژه</span><input name="project" required /></label>
        <label class="field"><span class="label">هر چند روز؟</span><input name="windowDays" type="number" min="1" value="7" /></label>
        <button class="btn primary" type="submit">افزودن کیف پول</button>
      </form>
      ${retention}`;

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

  async function load() {
    const cached = readJson(KEY_CACHE, null);
    if (cached && Array.isArray(cached.projects)) {
      projects = cached.projects;
      paint();
      statusEl.textContent = "فهرست ذخیره‌شده نمایش داده می‌شود…";
    }
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 8000);
    try {
      const res = await fetch("/api/airdrop/projects", { signal: ctrl.signal });
      if (!res.ok) throw new Error("HTTP " + res.status);
      const body = await res.json();
      projects = body.projects || [];
      writeJson(KEY_CACHE, { projects, at: Date.now() });
      statusEl.textContent = `${num(projects.length)} پروژه`;
      paint();
    } catch (err) {
      if (!projects.length) throw err;
      statusEl.textContent = "دادهٔ تازه نرسید و فهرست قبلی نمایش داده می‌شود.";
    } finally {
      clearTimeout(timer);
    }
  }

  boundary.run(load);
})();
