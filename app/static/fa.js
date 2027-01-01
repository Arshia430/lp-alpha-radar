/* Persian text, number formats, and translations of the strings the API returns in English. */
"use strict";

const LRI = "\u2066";
const PDI = "\u2069";
const DASH = "—";

const isNum = (n) => n != null && n !== "" && Number.isFinite(Number(n));

/** Keep a sign on the left of its number inside right-to-left text. */
function signed(n, text) {
  return LRI + (n < 0 ? "−" : "") + text + PDI;
}
function num(n, digits = 0) {
  if (!isNum(n)) return DASH;
  const v = Number(n);
  return signed(v, Math.abs(v).toLocaleString("fa-IR", { maximumFractionDigits: digits }));
}
function pct(n, digits = 1) {
  if (!isNum(n)) return DASH;
  const v = Number(n);
  const d = Math.abs(v) >= 20 ? 0 : digits;
  const rounded = Number(v.toFixed(d));
  return signed(rounded, Math.abs(rounded).toLocaleString("fa-IR", { maximumFractionDigits: d }) + "٪");
}
function usd(n) {
  if (!isNum(n)) return DASH;
  const v = Number(n);
  const d = Math.abs(v) >= 100 ? 0 : Math.abs(v) >= 10 ? 1 : 2;
  const rounded = Number(v.toFixed(d));
  return signed(rounded, Math.abs(rounded).toLocaleString("fa-IR", { maximumFractionDigits: d })) + " دلار";
}
function usdShort(n) {
  if (!isNum(n)) return DASH;
  const v = Number(n);
  const f = (x) => x.toLocaleString("fa-IR", { maximumFractionDigits: x >= 100 ? 0 : 1 });
  if (v >= 1e9) return f(v / 1e9) + " میلیارد دلار";
  if (v >= 1e6) return f(v / 1e6) + " میلیون دلار";
  if (v >= 1e3) return f(v / 1e3) + " هزار دلار";
  return f(v) + " دلار";
}
function price(n) {
  if (!isNum(n)) return DASH;
  return signed(Number(n), Math.abs(Number(n)).toLocaleString("fa-IR", { maximumSignificantDigits: 5 }));
}
function ago(iso) {
  const t = Date.parse(iso || "");
  if (Number.isNaN(t)) return "";
  const min = Math.floor((Date.now() - t) / 60000);
  if (min < 1) return "همین الان";
  if (min < 60) return num(min) + " دقیقه پیش";
  if (min < 1440) return num(Math.floor(min / 60)) + " ساعت پیش";
  return num(Math.floor(min / 1440)) + " روز پیش";
}

const CHAINS = {
  eth: "اتریوم", base: "بیس", bsc: "بی‌ان‌بی", arbitrum: "آربیتروم", optimism: "آپتیمیزم", polygon: "پالیگان",
  avax: "آوالانچ", hyperevm: "هایپرلیکویید", solana: "سولانا", sui: "سویی", robinhood: "رابین‌هود", arc: "آرک",
  ink: "اینک", unichain: "یونی‌چین", mantle: "منتل", monad: "موناد", sonic: "سونیک", celo: "سلو", plasma: "پلاسما",
  worldchain: "ورلدچین", katana: "کاتانا", berachain: "براچین", elysium: "الیزیوم", linea: "لینیا", scroll: "اسکرول",
  megaeth: "مگااتر", pulsechain: "پالس‌چین", etherlink: "اترلینک", hemi: "همی", peaq: "پیک", tempo: "تمپو", botchain: "بات‌چین",
};
const chainName = (slug) => CHAINS[slug] || (/^\d+$/.test(slug || "") ? `شبکهٔ ${num(slug)}` : slug || DASH);

const FLAGS = {
  spike: "جهش ناگهانی سود",
  cooling: "سود رو به کاهش",
  unstable: "سهم سود پرنوسان",
  recent_rise: "سود تازه بالا رفته",
  estimated_fees: "کارمزد تخمینی",
  thin: "نقدینگی کم",
  token_risk: "توکن بررسی‌نشده",
  gauge_unverified: "پاداش تأییدنشده",
  stale: "دادهٔ قدیمی",
  new_pool: "استخر تازه",
  wash: "حجم غیرعادی",
  apr_spike: "جهش ناگهانی سود",
  apr_drop: "افت سود",
  thin_liquidity: "نقدینگی کم",
  unverified_gauge: "پاداش تأییدنشده",
};
const flagName = (flag) => FLAGS[flag] || flag;

const RANGE_NAMES = {
  narrow: "محدود", standard: "متوسط", wide: "عریض", open: "باز ±۵۰٪", full: "کامل",
  quoted: "رنج معمول استخر", custom: "رنج دلخواه", selected: "رنج دلخواه",
};
const SHOCKS = { m10: "قیمت ۱۰٪ بیفتد", m20: "قیمت ۲۰٪ بیفتد", p20: "قیمت ۲۰٪ بالا برود", p50: "قیمت ۵۰٪ بالا برود" };

const EXACT = {
  "Pool is no longer in the list": "این استخر دیگر در فهرست نیست. فهرست را به‌روزرسانی کنید.",
  "Enter an amount greater than 0": "مبلغی بیشتر از صفر وارد کنید.",
  "Pair price unavailable": "قیمت این جفت در دسترس نیست.",
  "Token USD prices are missing, so the pair quote cannot be shown.": "قیمت دلاری توکن‌ها در دسترس نیست.",
  "Range must have upper > lower, and capital > 0": "حد بالا باید از حد پایین بیشتر باشد و سرمایه بالای صفر.",
  "No 30-day history for this range.": "تاریخچهٔ ۳۰ روزه‌ای برای این رنج پیدا نشد.",
  "Incomplete USD coverage": "تاریخچهٔ قیمت این توکن‌ها کامل نیست.",
  "Daily price timestamps incomplete": "تاریخچهٔ قیمت این توکن‌ها کامل نیست.",
  "USD history unsupported for this pool": "تاریخچهٔ قیمت برای این استخر در دسترس نیست.",
  "Need at least 3 daily prices and a valid range": "تاریخچهٔ قیمت برای محاسبه کافی نیست.",
  "This product is not a concentrated or V2 pool, so a historical profit is not estimated": "برای این نوع استخر نتیجهٔ گذشته حساب نمی‌شود.",
  "Hedge replay is only estimated for concentrated or V2 pools": "برای این نوع استخر نتیجهٔ هج حساب نمی‌شود.",
  "Daily token prices unavailable": "قیمت روزانهٔ توکن‌ها در دسترس نیست.",
  "Need daily LP prices": "قیمت روزانه در دسترس نیست.",
  "Enter a public 0x wallet address": "آدرس عمومی درست نیست. باید با 0x شروع شود و ۴۲ نویسه داشته باشد.",
  "VFAT portfolio unavailable": "فهرست موقعیت‌های VFAT در دسترس نبود.",
  "Cost basis is missing until VFAT performance or a complete mint-to-now history is available.": "قیمت خرید ثبت نشده، پس سود و زیان این موقعیت معلوم نیست.",
  "VFAT reported PnL. Gas is subtracted only when a matching receipt can be verified.": "سود و زیان را VFAT گزارش کرده و هزینهٔ گس از آن کم نشده است.",
  "Closed NFT found in the recent block window. Full mint-to-burn profit needs archive history and receipts.": "این موقعیت تازه بسته شده و سود کاملش در دسترس نیست.",
  "Provider-reported closed PnL. Transaction-receipt gas is not verified.": "سود و زیان را VFAT گزارش کرده و هزینهٔ گس در آن بررسی نشده است.",
  "DELTA BALANCED ✓": "هج متعادل است.",
  "OUT OF RANGE — rebalance LP or hedge": "قیمت از رنج بیرون رفته و کارمزدی نمی‌گیرید.",
  "Server unavailable": "سرور پاسخ نمی‌دهد. کمی بعد دوباره امتحان کنید.",
  "Failed to fetch": "اتصال برقرار نشد. اینترنت را بررسی و دوباره امتحان کنید.",
};

const PATTERNS = [
  [/^NEAR RANGE BOUND — ([\d.]+)%/, (m) => `قیمت ${pct(m[1])} با لبهٔ رنج فاصله دارد.`],
  [/^Delta drift ([\d.]+)%/, (m) => `هج ${pct(m[1])} از حالت متعادل فاصله گرفته است.`],
  [/^Funding (-?[\d.]+)% APR/, (m) => `فاندینگ ${pct(m[1])} سالانه است و شورت هزینهٔ زیادی می‌دهد.`],
  [/^Severe negative funding: (-?[\d.]+)%/, (m) => `فاندینگ خیلی منفی است: ${pct(m[1])} سالانه.`],
  [/^\[FREEZE RISK\] (.+)/, (m) => `صادرکنندهٔ ${m[1]} می‌تواند دارایی را مسدود کند.`],
  [/^LP allocation ([\d.]+)% > ([\d.]+)%/, (m) => `سهم ال‌پی ${pct(m[1])} است؛ سقف ${pct(m[2])}.`],
  [/^Max risk per trade ([\d.]+)% > ([\d.]+)%/, (m) => `ریسک این معامله ${pct(m[1])} است؛ سقف ${pct(m[2])}.`],
  [/^Portfolio heat ([\d.]+)% > ([\d.]+)%/, (m) => `ریسک کل سبد ${pct(m[1])} است؛ سقف ${pct(m[2])}.`],
  [/^Open positions (\d+) >= max (\d+)/, (m) => `${num(m[1])} موقعیت باز دارید؛ سقف ${num(m[2])}.`],
  [/^Free cash ratio after deploy (-?[\d.]+)% < ([\d.]+)%/, (m) => `نقد آزاد بعد از ورود ${pct(m[1])} می‌شود؛ حداقل ${pct(m[2])}.`],
  [/^Short liq ([\d.]+) must be > P_b\*1\.15 \(([\d.]+)\)/, (m) => `قیمت لیکویید شورت ${price(m[1])} است و باید بالاتر از ${price(m[2])} باشد.`],
  [/^VFAT performance unavailable on chain (\d+)/, (m) => `سابقهٔ عملکرد شبکهٔ ${num(m[1])} در دسترس نبود.`],
  [/^Closed-position scan incomplete on (\S+)/, (m) => `جستجوی موقعیت‌های بستهٔ ${chainName(m[1])} کامل نشد.`],
  [/HTTP 429|cooldown/, () => "سرویس داده موقتاً محدود کرده است. کمی بعد دوباره امتحان کنید."],
  [/HTTP \d+|Timeout|Error/, () => "سرویس داده پاسخ نداد. کمی بعد دوباره امتحان کنید."],
];

/** Translate a server string. Unknown text is returned unchanged so nothing is hidden. */
function tr(text) {
  const s = String(text ?? "").trim();
  if (EXACT[s]) return EXACT[s];
  for (const [re, build] of PATTERNS) {
    const m = s.match(re);
    if (m) return build(m);
  }
  return s;
}
