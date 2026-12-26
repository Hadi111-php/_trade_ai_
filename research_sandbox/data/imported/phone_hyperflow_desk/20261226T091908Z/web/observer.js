/* ============================================================
 * BrainScope — داشبورد نظارتی مغزها (observer.js)
 * بارگذاری داده از /api/obs/all و /api/obs/snapshots، رسم نمودارهای
 * مقایسه‌ای مغزها (Lightweight Charts)، جدول‌های تفکیکی و پنل کنترل.
 * همه فراخوانی‌ها same-origin؛ کنترل‌ها با POST ثبت‌شده در لاگ.
 * ============================================================ */
"use strict";

let DATA = null;
const charts = {};

const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[ch]));
const fmt = (value, digits = 2) =>
  (value === null || value === undefined || Number.isNaN(Number(value)))
    ? "—"
    : Number(value).toLocaleString("en-US", { maximumFractionDigits: digits });
const pnlClass = (v) => (Number(v) > 0 ? "pos" : Number(v) < 0 ? "neg" : "muted");
const when = (ts) => (ts ? new Date(Number(ts) * 1000).toLocaleString("fa-IR") : "—");

function toast(message, isError) {
  const box = $("toast");
  box.textContent = message;
  box.style.borderColor = isError ? "#f85149" : "#58a6ff";
  box.style.display = "block";
  setTimeout(() => { box.style.display = "none"; }, 3200);
}

async function controlPost(payload) {
  try {
    const result = await obsFetch("/api/obs/control", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    toast("✅ اعمال شد: " + (payload.action || ""));
    await loadAll({ immediate: true });
  } catch (error) {
    showObserverError(error);
    await loadAll({ immediate: true });
  }
}

async function controlSetting(patch) {
  return controlPost({ action: "set_settings", patch });
}

function setBrainActive(brain, active) {
  return controlPost({ action: "set_brain_active", brain, active });
}
function setSetting(key, value) {
  return controlSetting({ [key]: value });
}
function saveAlerts() {
  return controlSetting({
    alert_min_n: Number($("alertMinN").value),
    alert_min_win_rate_pct: Number($("alertMinWR").value),
    alert_max_drawdown_pct: Number($("alertMaxDD").value),
    alert_max_block_rate_pct: Number($("alertMaxBlock").value),
    alert_min_dir_acc_pct: Number($("alertMinDir").value),
  });
}
function saveFpBlocklist() {
  return controlSetting({ fingerprint_blocklist: $("fpBlocklist").value });
}
function saveFpSplitlist() {
  return controlSetting({ fingerprint_split_list: $("fpSplitlist").value });
}
function blockPattern(patternKey) {
  return controlPost({ action: "block_pattern", pattern_key: patternKey, reason: "BrainScope" });
}
function unblockPattern(patternKey) {
  return controlPost({ action: "unblock_pattern", pattern_key: patternKey });
}
function blockFp(fingerprint) {
  return controlPost({ action: "block_fingerprint", fingerprint });
}
function unblockFp(fingerprint) {
  return controlPost({ action: "unblock_fingerprint", fingerprint });
}
function splitFp(fingerprint) {
  return controlPost({ action: "split_fingerprint", fingerprint });
}
function mergeFp(fingerprint) {
  return controlPost({ action: "merge_fingerprint", fingerprint });
}

function downloadJSON() {
  if (!DATA) return;
  const blob = new Blob([JSON.stringify(DATA, null, 2)], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "hyperflow-observer.json";
  link.click();
  URL.revokeObjectURL(link.href);
}

/* ---------------- نمودارها ---------------- */

function upsertLineChart(key, containerId, seriesSpecs) {
  const container = $(containerId);
  if (!container || typeof LightweightCharts === "undefined") return;
  if (!charts[key]) {
    const cc = chartColors();
    charts[key] = LightweightCharts.createChart(container, {
      layout: { background: { color: cc.bg }, textColor: cc.text },
      grid: { vertLines: { color: cc.grid }, horzLines: { color: cc.grid } },
      rightPriceScale: { borderColor: cc.border },
      timeScale: { borderColor: cc.border, timeVisible: true },
      autoSize: true,
    });
  }
  const chart = charts[key];
  chart._series = chart._series || {};
  for (const spec of seriesSpecs) {
    let series = chart._series[spec.name];
    if (!series) {
      series = chart.addSeries(LightweightCharts.LineSeries, {
        color: spec.color, lineWidth: 2, title: spec.title || spec.name,
      });
      chart._series[spec.name] = series;
    }
    series.setData(spec.data);
  }
}

function renderCharts() {
  const colors = { v1: "#58a6ff", v2: "#bc8cff", ens: "#3fb950", brain_c: "#d29922" };
  const equitySpecs = ["v1", "v2", "ens"].map((brain) => ({
    name: brain, color: colors[brain], title: brain.toUpperCase(),
    data: (DATA.equity[brain] || []).map(([time, value]) => ({ time, value })),
  }));
  upsertLineChart("equity", "equityChart", equitySpecs);

  const rollingSpecs = ["v1", "v2", "ens"].map((brain) => ({
    name: brain, color: colors[brain], title: brain.toUpperCase(),
    data: (DATA.rolling_win_rate[brain] || []).map(([time, value]) => ({ time, value: value * 100 })),
  }));
  upsertLineChart("rolling", "rollingChart", rollingSpecs);

  const calibSpecs = ["v1", "v2", "ens", "brain_c"].map((brain) => ({
    name: brain, color: colors[brain], title: brain.toUpperCase(),
    data: (DATA.calibration[brain] || [])
      .filter((row) => row.raw_rate !== null && row.raw_rate !== undefined)
      .map((row) => ({ time: Math.round(row.mid_score * 1000), value: row.raw_rate * 100 })),
  }));
  upsertLineChart("calib", "calibChart", calibSpecs);
}

/* ---------------- وضعیت اتصال‌ها + چارت قیمت + منشأ معاملات/سیگنال‌ها ---------------- */

function fmtTime(ts) {
  if (!ts) return "—";
  return new Date(Number(ts) * 1000).toLocaleString("fa-IR", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}
function fmtAge(age) {
  if (age === null || age === undefined) return "—";
  return age < 90 ? Number(age).toFixed(0) + " ثانیه" : (Number(age) / 60).toFixed(1) + " دقیقه";
}

/* ==== پوسته سه‌حالته: setTheme در theme-boot.js (CSP-safe) ==== */
function chartColors() {
  // رنگ‌های نمودار از متغیرهای CSS پوسته فعلی خوانده می‌شود
  const cs = getComputedStyle(document.documentElement);
  return {
    bg: cs.getPropertyValue("--panel").trim() || "#161b22",
    text: cs.getPropertyValue("--muted").trim() || "#8b98a9",
    grid: cs.getPropertyValue("--panel2").trim() || "#21262d",
    border: cs.getPropertyValue("--border").trim() || "#2d3748",
  };
}

/* ==== سیم‌کشی رویدادها (CSP: هیچ onclick درون‌خطی مجاز نیست) ==== */
function wireControlEvents() {
  const bind = (id, fn) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("click", fn);
  };
  bind("btnRefreshAll", () => loadAll());
  bind("btnJson", () => downloadJSON());
  bind("btnSaveAlerts", () => saveAlerts());
  bind("btnSaveFpBlock", () => saveFpBlocklist());
  bind("btnSaveFpSplit", () => saveFpSplitlist());
  bind("btnBackup", () => downloadBackup());
  const bindChange = (id, fn) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("change", () => fn(el.checked));
  };
  bindChange("activeV1", (v) => setBrainActive("v1", v));
  bindChange("activeV2", (v) => setBrainActive("v2", v));
  bindChange("activeENS", (v) => setBrainActive("ens", v));
  bindChange("calibEnabled", (v) => setSetting("brain_c_calibration_enabled", v));
  // ==== کنترل‌های کیف مجازی بیت‌یونیکس (تنظیمات bx_*) ====
  bind("btnBxSave", () => {
    const num = (id, key) => {
      const el = document.getElementById(id);
      if (el && el.value !== "") setSetting(key, Number(el.value));
    };
    setSetting("bx_enabled", (document.getElementById("bxEnabled") || {}).checked ? 1 : 0);
    num("bxPosition", "bx_position_usdt");
    num("bxLeverage", "bx_leverage");
    num("bxFee", "bx_taker_fee_pct");
    num("bxTp", "bx_tp_pct");
    num("bxSl", "bx_sl_pct");
    const fillEl = document.getElementById("bxFillModel");
    if (fillEl && fillEl.value) setSetting("bx_fill_model", fillEl.value);
    num("bxSlip", "bx_slippage_pct");
    num("bxMaker", "bx_maker_fee_pct");
    num("bxConfirm", "bx_fill_confirm_bps");
    num("bxB3Hold", "bx_b3_max_hold_sec");
    num("bxHold", "bx_max_hold_sec");
    setSetting("bx_trailing_enabled", (document.getElementById("bxTrailOn") || {}).checked ? 1 : 0);
    num("bxTrailAct", "bx_trail_activate_pct");
    num("bxTrailDist", "bx_trail_distance_pct");
    toast("پارامترهای کیف بیت‌یونیکس ذخیره شد", false);
    loadAll();
  });
  // ==== تب‌های داشبورد (درخواست کاربر: چند تب به‌جای یک صفحهٔ طولانی) ====
  const main = document.getElementById("main");
  if (main) {
    let savedTab = "overview";
    try {
      const v = localStorage.getItem("hf_obs_tab");
      if (v === "overview" || v === "brains" || v === "records" || v === "bx") savedTab = v;
    } catch (e) { /* ignore */ }
    const gotoTab = (name) => {
      main.dataset.view = name;
      try { localStorage.setItem("hf_obs_tab", name); } catch (e) { /* ignore */ }
      document.querySelectorAll("#tabBar [data-goto-tab]").forEach((b) => {
        b.classList.toggle("active", b.getAttribute("data-goto-tab") === name);
      });
    };
    document.querySelectorAll("#tabBar [data-goto-tab]").forEach((b) => {
      b.addEventListener("click", () => gotoTab(b.getAttribute("data-goto-tab")));
    });
    gotoTab(savedTab);
  }
  // دکمه‌های تولیدشده در جدول‌ها: با delegation روی جدول‌های پایدار
  const patternTable = document.querySelector("#patternTable");
  if (patternTable) {
    patternTable.addEventListener("click", (e) => {
      const btn = e.target.closest('button[data-action="blockPattern"]');
      if (btn) blockPattern(btn.getAttribute("data-key"));
    });
  }
  const fpTable = document.querySelector("#fpTable");
  if (fpTable) {
    fpTable.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const fp = btn.getAttribute("data-key");
      const action = btn.getAttribute("data-action");
      if (action === "mergeFp") mergeFp(fp);
      else if (action === "splitFp") splitFp(fp);
      else if (action === "unblockFp") unblockFp(fp);
      else if (action === "blockFp") blockFp(fp);
    });
  }
}
wireControlEvents();

function renderLiveHealthBanner() {
  const el = $("liveHealthContent");
  const wrap = $("liveHealthBanner");
  if (!el || !wrap) return;
  const c = DATA.connections || {};
  const hl = c.hyperliquid || {};
  const bx = c.bitunix || {};
  const hlFresh = hl.age_sec !== null && hl.age_sec !== undefined && hl.age_sec < 120;
  const bxFresh = bx.age_sec !== null && bx.age_sec !== undefined && bx.age_sec < 120;
  const rows = DATA.all_brains_status || [];
  const bcRow = rows.find((r) => r.id === "BRAIN_C") || {};
  const shadowOn = rows.filter((r) => ["C", "D", "2F", "B1_L2_BTC", "B1_L2_ETH", "B1_L2_SOL"].includes(r.id) && r.active).length;
  const lastBx = ((DATA.bx || {}).recent_trades || [])[0] || {};
  const bxWarn = lastBx.status === "SKIPPED" && String(lastBx.skip_reason || "").includes("NO_BITUNIX_QUOTE");
  const overallOk = hlFresh && bxFresh && !bxWarn;
  const badgeColor = overallOk ? "#10b981" : (hlFresh || bxFresh ? "#f59e0b" : "#ef4444");
  wrap.style.borderColor = badgeColor;
  const hlTxt = hlFresh ? `🟢 HL زنده (${fmtAge(hl.age_sec)})` : (hl.age_sec != null ? `🟡 HL کهنه (${fmtAge(hl.age_sec)})` : "🔴 HL قطع");
  const bxTxt = bxFresh ? `🟢 Bitunix زنده (${fmtAge(bx.age_sec)} · ${esc(bcRow.status_text || "")})` : (bx.brain_c_running ? `🟡 Bitunix منتظر داده (${fmtAge(bx.age_sec)})` : "🔴 Bitunix خاموش");
  const wTxt = bxWarn ? `⚠️ آخرین کیف Bitunix: SKIPPED (NO_BITUNIX_QUOTE)` : (lastBx.status ? `🟢 آخرین کیف Bitunix: ${esc(lastBx.status)}${lastBx.symbol ? " " + esc(lastBx.symbol) : ""}` : "🟡 کیف Bitunix: منتظر اولین سیگنال");
  const shTxt = `${shadowOn > 0 ? "🟢" : "🟡"} ورکرهای Paper جدید: ${shadowOn}/6 فعال`;
  el.innerHTML = `<div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;font-size:13px">
    <b style="color:${badgeColor}">${overallOk ? "✅ سیستم متصل و سالم (PAPER)" : "❌ اتصال برقرار نیست یا داده زنده دریافت نشده (PAPER)"}</b>
    <span>${hlTxt}</span>
    <span>${bxTxt}</span>
    <span>${wTxt}</span>
    <span>${shTxt}</span>
    <span class="muted" style="font-size:11px">· چارت زنده HL + Bitunix در تب «نمای کلی» · applied_to_live=false</span>
  </div>`;
}

function renderConnections() {
  const box = $("connectionsBox");
  if (!box) return;
  const c = DATA.connections || {};
  const main = c.dashboard_main || {};
  const obs = c.dashboard_observer || {};
  const hl = c.hyperliquid || {};
  const bx = c.bitunix || {};
  const b3 = c.brain3 || {};
  const hlFresh = hl.age_sec !== null && hl.age_sec !== undefined && hl.age_sec < 120;
  const bxFresh = bx.age_sec !== null && bx.age_sec !== undefined && bx.age_sec < 120;
  const items = [
    ["داشبورد ۱ (اصلی)", main.online ? "🟢 ONLINE" : "🔴 OFFLINE", main.port ? "پورت " + main.port : "—"],
    ["داشبورد ۲ (همین صفحه)", "🟢 ONLINE", obs.port ? "پورت " + obs.port : "—"],
    ["فید هایپرلیکوئید", hlFresh ? "🟢 دریافت داده" : (hl.age_sec !== null && hl.age_sec !== undefined ? "🟡 داده کهنه" : "🔴 اتصال برقرار نیست"),
      "آخرین تیک: " + fmtAge(hl.age_sec) + (hl.detail ? " · " + hl.detail : (hlFresh ? "" : " · دیتایی دریافت نشده"))],
    ["فید بیت‌یونیکس", bxFresh ? "🟢 دریافت داده" : (bx.brain_c_running ? "🟡 اجرا، منتظر داده تازه" : "🔴 اتصال برقرار نیست"),
      "آخرین مظنه: " + fmtAge(bx.age_sec) + (bx.symbols && bx.symbols.length ? " · " + bx.symbols.join(" / ") : (bxFresh ? "" : " · دیتایی دریافت نشده"))],
    ["مغز سوم (sessionها)", b3.enabled ? "🟢 فعال" : "🔴 خاموش", (b3.open_sessions ?? 0) + " session باز"],
  ];
  box.innerHTML = items.map(([title, state, detail]) =>
    `<div style="border:1px solid #2d3748;border-radius:8px;padding:10px">
       <div style="font-size:12px;color:#8b98a9">${title}</div>
       <div style="font-size:15px;margin:4px 0">${state}</div>
       <div style="font-size:11px;color:#8b98a9">${detail || ""}</div>
     </div>`).join("");
}

function renderPriceChart() {
  const container = $("priceChart");
  if (!container || typeof LightweightCharts === "undefined") return;
  const byTime = new Map();
  for (const row of (DATA.price_series || [])) {
    const [t, v] = row || [];
    if (v === null || v === undefined) continue;
    const time = Math.round(Number(t));
    const value = Number(v);
    if (!Number.isFinite(time) || !Number.isFinite(value) || value <= 0) continue;
    byTime.set(time, { time, value });
  }
  const seriesData = [...byTime.values()].sort((a, b) => a.time - b.time);
  if (!charts["price"]) {
    const cc = chartColors();
    const chart = LightweightCharts.createChart(container, {
      layout: { background: { color: cc.bg }, textColor: cc.text },
      grid: { vertLines: { color: cc.grid }, horzLines: { color: cc.grid } },
      rightPriceScale: { borderColor: cc.border },
      timeScale: { borderColor: cc.border, timeVisible: true },
      autoSize: true,
    });
    const series = chart.addSeries(LightweightCharts.LineSeries, {
      color: "#58a6ff", lineWidth: 2, title: "قیمت",
    });
    chart._priceSeries = series;
    try {
      chart._markersPlugin = LightweightCharts.createSeriesMarkers(series, []);
    } catch (e) { chart._markersPlugin = null; }
    charts["price"] = chart;
  }
  const chart = charts["price"];
  chart._priceSeries.setData(seriesData);
  // سری دوم: قیمت واقعی بیت‌یونیکس (از بایگانی tickهای جمع‌آوری‌شده) — مقایسهٔ مبنا با Hyperliquid
  const bxMap = new Map();
  for (const row of (DATA.bitunix_series || [])) {
    const [t, v] = row || [];
    if (v === null || v === undefined) continue;
    const time = Math.round(Number(t));
    const value = Number(v);
    if (!Number.isFinite(time) || !Number.isFinite(value) || value <= 0) continue;
    bxMap.set(time, { time, value });
  }
  const bxData = [...bxMap.values()].sort((a, b) => a.time - b.time);
  if (!chart._bxSeries && bxData.length) {
    try {
      chart._bxSeries = chart.addSeries(LightweightCharts.LineSeries, {
        color: "#fbbf24", lineWidth: 2, title: "Bitunix",
      });
    } catch (e) { chart._bxSeries = null; }
  }
  if (chart._bxSeries) chart._bxSeries.setData(bxData);
  const markers = (DATA.price_markers || [])
    .filter((m) => m && m.time && m.side)
    .map((m) => {
      const side = String(m.side).toUpperCase();
      return {
        time: Math.round(Number(m.time)),
        position: side === "LONG" ? "belowBar" : "aboveBar",
        color: side === "LONG" ? "#3fb950" : "#f85149",
        shape: side === "LONG" ? "arrowUp" : "arrowDown",
        text: (m.brain_id ? String(m.brain_id).toUpperCase() : "?") + (m.pattern_key ? " " + m.pattern_key : ""),
      };
    })
    .filter((m) => Number.isFinite(m.time))
    .sort((a, b) => a.time - b.time);
  if (chart._markersPlugin) {
    try { chart._markersPlugin.setMarkers(markers); } catch (e) { /* نشانگرها اختیاری‌اند */ }
  }
}

function _sidePill(side) {
  const s = String(side || "").toUpperCase();
  if (s === "LONG") return '<span class="pill long">LONG</span>';
  if (s === "SHORT") return '<span class="pill short">SHORT</span>';
  return esc(s || "—");
}

function _statusPill(status, reason) {
  const txt = [status || "—", reason || ""].filter(Boolean).join(" · ");
  const u = txt.toUpperCase();
  let cls = "info";
  if (u.includes("TAKE_PROFIT") || u.includes("WIN")) cls = "win";
  else if (u.includes("SL") || u.includes("LOSS")) cls = "loss";
  else if (u.includes("TIMEOUT") || u.includes("OPEN")) cls = "warn";
  return `<span class="pill ${cls}">${esc(txt)}</span>`;
}

function renderRecentTrades() {
  const box = $("recentTradesBox");
  if (!box) return;
  const trades = DATA.recent_trades || [];
  if (!trades.length) { box.innerHTML = '<span class="muted">هنوز معامله‌ای ثبت نشده</span>'; return; }
  box.innerHTML = `<div class="table-wrap"><table><thead><tr>
      <th>#</th><th>مغز</th><th>نماد / جهت</th><th>وضعیت</th><th>P&amp;L</th>
      <th>ورود</th><th>الگو</th><th>سیگنال</th><th>منبع</th><th>زمان</th></tr></thead><tbody>` +
    trades.map((t) => {
      const hasPnl = t.realized_pnl !== null && t.realized_pnl !== undefined;
      const pv = hasPnl ? Number(t.realized_pnl) : 0;
      const pnlHtml = hasPnl
        ? `<span class="pnl-num ${pv >= 0 ? "pos" : "neg"}">${pv >= 0 ? "+" : ""}${pv.toFixed(4)}</span>`
        : '<span class="muted">—</span>';
      return `<tr>
      <td class="muted">${t.id ?? "—"}</td>
      <td><span class="pill brain">${esc((t.brain_id || "—").toUpperCase())}${t.mode ? " · " + esc(t.mode) : ""}</span></td>
      <td><b>${esc(t.symbol || "—")}</b> ${_sidePill(t.side)}</td>
      <td>${_statusPill(t.status, t.close_reason)}</td>
      <td>${pnlHtml}</td>
      <td dir="ltr">${t.entry_price !== null && t.entry_price !== undefined ? fmt(t.entry_price, 2) : "—"}</td>
      <td dir="ltr" class="muted">${esc(t.pattern_key || "—")}</td>
      <td class="muted">${t.signal_id ?? "—"}</td>
      <td class="muted">${esc(t.source || "—")}${t.quality && t.quality !== "OK" ? " (" + esc(t.quality) + ")" : ""}</td>
      <td class="muted">${fmtTime(t.opened_at)}</td></tr>`;
    }).join("") +
    `</tbody></table></div>`;
}

function renderRecentSignals() {
  const box = $("recentSignalsBox");
  if (!box) return;
  const signals = DATA.recent_signals || [];
  if (!signals.length) { box.innerHTML = '<span class="muted">هنوز سیگنالی ثبت نشده</span>'; return; }
  // قیمت سیگنال + قیمت فعلی + Δ%: عملکرد هر سیگنال را در همان نگاه می‌بینی
  box.innerHTML = `<div class="table-wrap"><table><thead><tr>
      <th>#</th><th>مغز</th><th>جهت</th><th>احتمال</th><th>قیمت سیگنال</th>
      <th>قیمت فعلی</th><th>Δ%</th><th>الگو</th><th>زمان دقیق</th><th>منبع</th></tr></thead><tbody>` +
    signals.map((s) => {
      const sp = s.signal_price;
      const cp = s.current_price;
      const d = s.delta_pct;
      const detail = s.signal_bid || s.signal_ask
        ? `<br><small class="muted" dir="ltr">B:${fmt(s.signal_bid, 1)} / A:${fmt(s.signal_ask, 1)}</small>` : "";
      const dCls = (d === null || d === undefined) ? "muted" : (Number(d) >= 0 ? "pos" : "neg");
      return `<tr>
      <td class="muted">${s.id ?? "—"}</td>
      <td><span class="pill brain">${esc((s.brain_id || "—").toUpperCase())}</span></td>
      <td>${_sidePill(s.side)}</td>
      <td dir="ltr"><b>${s.probability !== null && s.probability !== undefined ? (Number(s.probability) * 100).toFixed(1) + "%" : "—"}</b></td>
      <td dir="ltr">${sp ? fmt(sp, 1) : "—"}${detail}</td>
      <td dir="ltr">${cp ? fmt(cp, 1) : "—"}</td>
      <td class="${dCls} pnl-num">${(d === null || d === undefined) ? "—" : (Number(d) >= 0 ? "+" : "") + Number(d).toFixed(2) + "%"}</td>
      <td dir="ltr" class="muted">${esc(s.pattern_key || "—")}</td>
      <td class="muted">${fmtTime(s.ts)}</td>
      <td class="muted">${esc(s.source || "—")}${s.quality && s.quality !== "OK" ? " (" + esc(s.quality) + ")" : ""}</td></tr>`;
    }).join("") +
    `</tbody></table></div>`;
}

/* ==== کیف مجازی مستقل بیت‌یونیکس ==== */
function renderBx() {
  const bx = DATA.bx || {};
  const ov = bx.overview || {};
  const setBox = (id, html) => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = html;
  };
  const kpi = (label, value, cls) =>
    `<div class="kpi"><div class="muted">${label}</div><div class="big ${cls || ""}">${value}</div></div>`;

  // ==== دو کیف مستقل — B3 (مغز سوم) و ENS (چندمغز) ====
  const walletNames = { B3: "🧠 کیف مغز سوم (B3)", ENS: "🤝 کیف چندمغز/انسایل (ENS)" };
  const wallets = ov.wallets || [];
  setBox("bxWalletBox", wallets.length ? wallets.map((w) => `
    <div class="kpi">
      <div class="muted">${walletNames[w.wallet_id] || w.wallet_id}</div>
      <div class="big">${fmt(w.balance_usdt, 2)} <small>USDT</small></div>
      <div class="muted">سود/زیان خالص: <b class="${pnlClass(w.realized_pnl_usdt)}" dir="ltr">${fmt(w.realized_pnl_usdt, 3)}</b>
        · کارمزد: <span dir="ltr">${fmt(w.fees_paid_usdt, 3)}</span></div>
      <div class="muted">برد/باخت/مساوی: ${w.wins ?? 0}/${w.losses ?? 0}/${w.flats ?? 0}
        · اولیه: <span dir="ltr">${fmt(w.initial_balance_usdt, 0)}</span></div>
    </div>`).join("") : '<span class="muted">هنوز کیفی ساخته نشده</span>');

  // کنترل‌ها: مقداردهی اولیه (فقط وقتی خالی‌اند)
  const fill = (id, val) => {
    const el = document.getElementById(id);
    if (el && el.value === "" && val !== null && val !== undefined) el.value = val;
  };
  const en = document.getElementById("bxEnabled");
  if (en && !en.dataset.touched) en.checked = !!ov.enabled;
  const pp = ov.params || {};
  fill("bxPosition", pp.position_usdt); fill("bxLeverage", pp.leverage);
  fill("bxFee", pp.taker_fee_pct); fill("bxTp", pp.tp_pct); fill("bxSl", pp.sl_pct);
  fill("bxSlip", pp.slippage_pct); fill("bxMaker", pp.maker_fee_pct);
  fill("bxConfirm", pp.fill_confirm_bps); fill("bxB3Hold", pp.b3_max_hold_sec);
  fill("bxHold", pp.max_hold_sec);
  fill("bxTrailAct", pp.trail_activate_pct); fill("bxTrailDist", pp.trail_distance_pct);
  const trailEl = document.getElementById("bxTrailOn");
  if (trailEl && !trailEl.dataset.touched) trailEl.checked = pp.trailing_enabled !== 0 && pp.trailing_enabled != null;
  const fillSel = document.getElementById("bxFillModel");
  if (fillSel && pp.fill_model) fillSel.value = pp.fill_model;

  // ==== عملکرد هر مغز روی هر کیف ====
  const perBrain = ov.per_brain || [];
  setBox("bxBrainPerfBox", perBrain.length ? `<table><thead><tr>
      <th>کیف</th><th>مغز</th><th>تعداد</th><th>برد</th><th>باخت</th><th>پرش</th><th>چندمغز</th>
      <th>ناخالص</th><th>کارمزد</th><th>خالص</th></tr></thead><tbody>` +
    perBrain.map((r) => `<tr>
      <td>${r.wallet_id || "—"}</td>
      <td>${(r.brain_id || "—").toUpperCase()}</td>
      <td>${r.n ?? 0}</td><td>${r.wins ?? 0}</td><td>${r.losses ?? 0}</td><td>${r.skipped ?? 0}</td>
      <td>${r.multi_brain_n ?? 0}</td>
      <td class="${pnlClass(r.gross_pnl)}" dir="ltr">${fmt(r.gross_pnl, 3)}</td>
      <td dir="ltr">${fmt(r.fees, 3)}</td>
      <td class="${pnlClass(r.net_pnl)}" dir="ltr">${fmt(r.net_pnl, 3)}</td>
    </tr>`).join("") + "</tbody></table>"
    : '<span class="muted">هنوز معامله‌ای در کیف‌ها ثبت نشده</span>');

  // ==== قبل/بعد کالیبراسیون ====
  const ba = bx.before_after || {};
  const seg = (title, g) => `<div class="kpi"><div class="muted">${title}</div>
    <div class="big">${g && g.n ? `${g.n} معامله · برد ${g.win_rate_pct ?? "—"}٪ · خالص ${fmt(g.net_pnl, 3)}` : "—"}</div></div>`;
  setBox("bxBeforeAfterBox", seg("قبل از کالیبراسیون", ba.before) + seg("بعد از کالیبراسیون", ba.after) +
    `<div class="kpi"><div class="muted">نخستین اصلاح وزن</div><div class="big">${ba.first_change_ts ? fmtTime(ba.first_change_ts) : "هنوز رخ نداده"}</div></div>`);

  // ==== معاملات اخیر — با برچسب کامل (کیف/مغز/الگو/توافق) ====
  const trades = bx.recent_trades || [];
  const agreementLabel = (t) => {
    const multi = Number(t.is_multi_brain || 0) === 1;
    const brains = (() => { try { return JSON.parse(t.brain_ids || "[]"); } catch (e) { return []; } })();
    if (multi) return `<span class="tag green">🤝 ${brains.map((b) => String(b).toUpperCase()).join("+")}</span>`;
    const a = String(t.agreement_type || "single");
    if (a === "conflict" || a === "veto") return `<span class="tag red">${a}</span>`;
    return `<span class="tag blue">تک‌مغز</span>`;
  };
  setBox("bxTradesBox", trades.length ? `<table><thead><tr>
      <th>کیف</th><th>سیگنال</th><th>مغز/توافق</th><th>الگو</th><th>نماد</th><th>جهت</th><th>وضعیت</th>
      <th>ورود</th><th>خروج</th><th>دلیل</th><th>خالص</th><th>نتیجه</th><th>مدل</th></tr></thead><tbody>` +
    trades.map((t) => `<tr>
      <td>${t.wallet_id || "ENS"}</td>
      <td>${t.signal_id ?? "—"}</td>
      <td>${agreementLabel(t)}</td>
      <td dir="ltr">${t.pattern_key || "—"}</td>
      <td dir="ltr">${t.symbol || "—"}</td><td>${t.side || "—"}</td>
      <td>${t.status === "SKIPPED" ? '<span class="tag yellow">پرش</span>' : (t.status === "OPEN" ? '<span class="tag blue">باز</span>' : '<span class="tag green">بسته</span>')}</td>
      <td dir="ltr">${t.entry_price ? fmt(t.entry_price, 1) : "—"}</td>
      <td dir="ltr">${t.exit_price ? fmt(t.exit_price, 1) : "—"}</td>
      <td>${t.exit_reason || t.skip_reason || "—"}</td>
      <td class="${pnlClass(t.net_pnl)}" dir="ltr">${t.net_pnl != null ? fmt(t.net_pnl, 3) : "—"}</td>
      <td>${t.outcome || "—"}</td>
      <td dir="ltr">${t.fill_model || "—"}</td></tr>`).join("") + "</tbody></table>"
    : '<span class="muted">هنوز معامله‌ای ثبت نشده — منتظر سیگنال + مظنهٔ تازهٔ بیت‌یونیکس</span>');

  // ==== سیگنال‌های مستقل مغز ۳ + وزن الگوها ====
  const b3s = bx.b3_signals || [];
  setBox("bxB3SignalsBox", b3s.length ? `<table><thead><tr>
      <th>شناسه</th><th>الگو</th><th>نماد</th><th>جهت</th><th>قیمت</th><th>امتیاز</th>
      <th>وزن</th><th>توصیهٔ مغز ۴</th><th>نسخهٔ وزن</th><th>زمان تولید</th></tr></thead><tbody>` +
    b3s.map((r) => `<tr>
      <td dir="ltr">${String(r.signal_uid || "—").slice(0, 18)}…</td>
      <td dir="ltr">${r.pattern_id || "—"}</td>
      <td dir="ltr">${r.symbol || "—"}</td><td>${r.side || "—"}</td>
      <td dir="ltr">${fmt(r.price, 1)}</td><td dir="ltr">${fmt(r.score, 2)}</td>
      <td dir="ltr">${fmt(r.weight, 3)}</td>
      <td>${r.recommendation_id ? `#${r.recommendation_id}` : "—"}</td>
      <td>${r.weight_version ?? 0}</td>
      <td>${fmtTime(r.ts_generated)}</td></tr>`).join("") + "</tbody></table>"
    : '<span class="muted">هنوز سیگنالی تولید نشده — مغز ۳ با اولین الگوی بومی بیت‌یونیکس فعال می‌شود</span>');
  const b3w = bx.b3_pattern_weights || [];
  setBox("bxB3WeightsBox", b3w.length ? `<table><thead><tr>
      <th>الگو</th><th>وزن</th><th>معاملات</th><th>برد</th><th>سود/زیان</th><th>به‌روزرسانی</th></tr></thead><tbody>` +
    b3w.map((r) => `<tr>
      <td dir="ltr">${r.pattern_id || "—"}</td>
      <td class="pos" dir="ltr">${fmt(r.weight, 3)}</td>
      <td>${r.n_trades ?? 0}</td><td>${r.n_wins ?? 0}</td>
      <td class="${pnlClass(r.net_pnl)}" dir="ltr">${fmt(r.net_pnl, 3)}</td>
      <td>${r.updated_ts ? fmtTime(r.updated_ts) : "—"}</td></tr>`).join("") + "</tbody></table>"
    : '<span class="muted">وزن‌ها با نتایجِ معاملاتِ خودِ مغز ۳ اصلاح می‌شوند</span>');

  // ==== مغز ۴: توصیه‌ها + مشاهدات ====
  const recs = bx.b4_recommendations || [];
  setBox("bxB4RecsBox", recs.length ? `<table><thead><tr>
      <th>شناسه</th><th>جهت</th><th>خانوادهٔ الگو</th><th>شرط</th><th>نمونه</th>
      <th>از توالی</th><th>نسخهٔ مدل</th><th>شواهد</th></tr></thead><tbody>` +
    recs.map((r) => `<tr>
      <td dir="ltr">${String(r.rec_uid || "—").slice(0, 20)}…</td>
      <td>${r.direction === "BOOST" ? '<span class="tag green">تقویت</span>' : '<span class="tag red">سرکوب</span>'}</td>
      <td dir="ltr">${r.target_pattern || "*"}</td>
      <td dir="ltr">${r.condition || "*"}</td>
      <td>${r.sample_n ?? 0}</td>
      <td>${r.applies_from_seq ?? 0}</td>
      <td dir="ltr">${r.model_version || "—"}</td>
      <td class="muted" title="${(r.evidence_json || "").replace(/"/g, "&quot;")}">${String(r.evidence_json || "—").slice(0, 40)}…</td></tr>`).join("") + "</tbody></table>"
    : '<span class="muted">هنوز توصیه‌ای نیست — مغز ۴ بعد از نتایج کافی V1/V2 روی بیت‌یونیکس یاد می‌گیرد</span>');
  const obs = bx.b4_observations || [];
  setBox("bxB4ObsBox", obs.length ? `<table><thead><tr>
      <th>سیگنال مغز ۳</th><th>الگو</th><th>وضعیت اسنپ‌شات HL</th><th>نسخهٔ وزن</th><th>زمان</th></tr></thead><tbody>` +
    obs.map((o) => `<tr>
      <td dir="ltr">${String(o.b3_signal_uid || "—").slice(0, 18)}…</td>
      <td>${o.hl_snapshot_status === "MISSING" ? '<span class="tag yellow">MISSING (صادقانه)</span>' : '<span class="tag green">هم‌زمان</span>'}</td>
      <td dir="ltr">${o.hl_snapshot_status || "—"}</td>
      <td>${o.b3_weight_version ?? 0}</td>
      <td>${fmtTime(o.ts)}</td></tr>`).join("") + "</tbody></table>"
    : '<span class="muted">مشاهدات مغز ۴ از سیگنال‌های مغز ۳ — اسنپ‌شات هایپرلیکوئیدِ همان لحظه یا MISSING</span>');

  // ==== تاریخچهٔ وزن — با شواهدِ معاملاتِ همان دسته ====
  const log = bx.weight_log || [];
  setBox("bxWeightLogBox", log.length ? `<table><thead><tr>
      <th>زمان</th><th>معیار</th><th>قبل</th><th>بعد</th><th>نمونه</th><th>منبع</th><th>علت</th><th>شواهد</th></tr></thead><tbody>` +
    log.map((c) => {
      let ev = "";
      try {
        const e = JSON.parse(c.evidence || "{}");
        ev = e.trade_ids ? `#${e.n_win || 0} برد / ${e.n_loss || 0} باخت · معاملات ${String(e.trade_ids.slice(0, 6).join(","))}${e.trade_ids.length > 6 ? "…" : ""}` : "—";
      } catch (err) { ev = c.evidence ? "…" : "—"; }
      return `<tr>
      <td>${fmtTime(c.ts)}</td>
      <td dir="ltr">${c.criterion || "—"}</td>
      <td dir="ltr">${fmt(c.old_value, 4)}</td>
      <td class="pos" dir="ltr">${fmt(c.new_value, 4)}</td>
      <td>${c.sample_n ?? "—"}</td>
      <td dir="ltr">${c.source || "—"}</td>
      <td class="muted">${c.reason || "—"}</td>
      <td class="muted" title="${(c.evidence || "").replace(/"/g, "&quot;")}">${ev}</td></tr>`;
    }).join("") + "</tbody></table>"
    : '<span class="muted">هنوز تغییری ثبت نشده — وزن‌ها فقط با حداقل نمونهٔ آماری و شواهدِ معاملات اصلاح می‌شوند</span>');
}

function renderB3Sessions() {
  const box = $("b3SessionsBox");
  if (!box) return;
  const sessions = DATA.b3_sessions || [];
  if (!sessions.length) { box.innerHTML = '<span class="muted">هنوز sessionی باز نشده — منتظر سیگنال/رویداد</span>'; return; }
  box.innerHTML = `<div class="table-wrap"><table><thead><tr>
      <th>#</th><th>منشأ</th><th>نماد</th><th>وضعیت</th><th>نتیجه</th>
      <th>قیمت بیت‌یونیکس ورود</th><th>شناسهٔ مبدأ</th><th>الگو</th><th>زمان کشف</th></tr></thead><tbody>` +
    sessions.map((s) => `<tr>
      <td class="muted">${s.id ?? "—"}</td>
      <td><span class="pill brain">${esc((s.origin_brain_id || "—").toUpperCase())}</span> <span class="muted">${esc(s.origin_kind || "—")}</span></td>
      <td><b>${esc(s.symbol || "—")}</b></td>
      <td>${_statusPill(s.status, "")}</td>
      <td>${s.outcome_class ? `<span class="pill info">${esc(s.outcome_class)}</span>` : '<span class="muted">در انتظار</span>'}</td>
      <td dir="ltr">${s.bitunix_price_at_open ?? '<span class="muted">NULL (بدون داده)</span>'}</td>
      <td dir="ltr" class="muted">${s.origin_signal_id !== null && s.origin_signal_id !== undefined ? "sig:" + s.origin_signal_id : (s.origin_event_id ? "evt:" + s.origin_event_id : "—")}</td>
      <td dir="ltr" class="muted">${esc(s.pattern_key || "—")}</td>
      <td class="muted">${fmtTime(s.opened_ts)}</td></tr>`).join("") +
    `</tbody></table></div>`;
}

function downloadBackup() {
  const mainPort = (DATA.connections && DATA.connections.dashboard_main && DATA.connections.dashboard_main.port) || 8080;
  const link = document.createElement("a");
  link.href = "http://" + location.hostname + ":" + mainPort + "/api/backup";
  link.download = "hyperflow-backup.zip";
  link.click();
}

/* ---------------- رندر بخش‌ها ---------------- */

function renderAlerts() {
  const box = $("alertsBox");
  const alerts = DATA.alerts || [];
  if (!alerts.length) {
    box.innerHTML = '<span class="pos">✅ هشداری فعال نیست — همه شاخص‌ها در محدوده‌اند</span>';
    return;
  }
  box.innerHTML = alerts.map((a) =>
    `<div class="alert ${esc(a.level)}"><b>${esc(a.kind)}</b> — مغز ${esc(a.brain)}: ${esc(a.detail)}</div>`
  ).join("");
}

function renderKpis() {
  const brains = ["v1", "v2", "ens"];
  const labels = { v1: "مغز اول (V1)", v2: "مغز دوم (V2)", ens: "ترکیبی (ENS)" };
  $("brainKpis").innerHTML = brains.map((brain) => {
    const info = DATA.overview[brain] || {};
    const dd = DATA.max_drawdown[brain] || {};
    return `<div class="kpi">
      <b>${labels[brain]} ${info.active ? '<span class="tag green">فعال</span>' : '<span class="tag red">متوقف</span>'}</b>
      <div class="big ${pnlClass(info.net_pnl)}">${fmt(info.net_pnl)} USDT</div>
      <div class="muted">سیگنال: ${fmt(info.signals, 0)} · معامله: ${fmt(info.trades, 0)} (باز: ${fmt(info.open_trades, 0)})</div>
      <div class="muted">نرخ برد: <b class="${info.win_rate_pct >= 50 ? "pos" : "neg"}">${fmt(info.win_rate_pct)}٪</b>
        (${fmt(info.wins, 0)} برد / ${fmt(info.losses, 0)} باخت) · PF: ${fmt(info.profit_factor)}</div>
      <div class="muted">میانگین برد: <span class="pos">${fmt(info.avg_win)}</span> ·
        میانگین باخت: <span class="neg">${fmt(info.avg_loss)}</span></div>
      <div class="muted">بیشینه افت سرمایه: ${fmt(dd.max_drawdown_pct)}٪ · میانگین نگهداری: ${fmt(info.avg_hold_min, 1)} دقیقه</div>
    </div>`;
  }).join("");
}

function renderAllBrains() {
  const el = $("allBrainsGrid");
  if (!el) return;
  const rows = DATA.all_brains_status || [];
  if (!rows.length) {
    el.innerHTML = '<span class="muted">داده‌ای ثبت نشده</span>';
    return;
  }
  el.innerHTML = rows.map((b) => {
    const tagCls = b.active ? "green" : "yellow";
    const hasTrades = Number(b.closed || 0) > 0;
    const wr = b.wr_pct != null ? `${fmt(b.wr_pct, 1)}٪` : "—";
    const pf = b.pf != null ? fmt(b.pf, 2) : "—";
    return `<div class="kpi">
      <b>${esc(b.title)} <span class="tag ${tagCls}">${esc(b.status_text || (b.active ? "فعال" : "منتظر"))}</span></b>
      <div class="muted" style="font-size:11px;margin:4px 0">${esc(b.role || "")}</div>
      <div class="big ${pnlClass(b.net_usdt)}">${fmt(b.net_usdt)} USDT</div>
      <div class="muted">بسته: ${fmt(b.closed, 0)} · باز: ${fmt(b.open, 0)} · سیگنال/رصد: ${fmt(b.signals, 0)}</div>
      <div class="muted">نرخ برد: ${hasTrades ? wr : "—"} (${fmt(b.wins, 0)}/${fmt(b.losses, 0)}) · PF: ${hasTrades ? pf : "—"}</div>
    </div>`;
  }).join("");
}

function renderFunnel() {
  $("funnelBox").innerHTML = ["v1", "v2", "ens"].map((brain) => {
    const f = DATA.funnel[brain] || {};
    const reasons = Object.entries(f.blocked_reasons || {});
    const maxCount = Math.max(1, ...reasons.map(([, n]) => n));
    return `<div style="margin-bottom:14px">
      <b>${brain.toUpperCase()}</b> — سیگنال‌ها: ${fmt(f.signals, 0)} · مسدود: ${fmt(f.blocked_at_signal, 0)}
      · ورود: ${fmt(f.opened, 0)} · برد: ${fmt(f.won, 0)} · باخت: ${fmt(f.lost, 0)}
      ${reasons.map(([reason, n]) => `
        <div class="bar"><span class="muted" style="width:190px">${esc(reason)}</span>
          <div class="fill" style="width:${Math.round(n / maxCount * 100)}%"></div><span>${n}</span></div>`).join("")}
    </div>`;
  }).join("");
}

function renderDisagreement() {
  const d = DATA.disagreement || {};
  $("disagreeBox").innerHTML = `
    <div class="grid3">
      <div class="kpi"><div class="muted">جفت‌های مخالف</div><div class="big">${fmt(d.pairs, 0)}</div></div>
      <div class="kpi"><div class="muted">V1 درست</div><div class="big pos">${fmt(d.v1_won, 0)}</div></div>
      <div class="kpi"><div class="muted">V2 درست</div><div class="big pos">${fmt(d.v2_won, 0)}</div></div>
    </div>
    <div class="muted" style="margin-top:8px">هر دو باخت: ${fmt(d.both_lost, 0)} · نامشخص: ${fmt(d.unknown, 0)}</div>
    ${(d.recent || []).map((r) => `
      <div class="bar"><span class="muted" style="width:70px">${esc(r.symbol)}</span>
        <span>${esc(r.side_v1)}:</span><span class="${pnlClass(r.pnl_v1)}">${fmt(r.pnl_v1)}</span>
        <span class="muted">vs</span><span class="${pnlClass(r.pnl_v2)}">${fmt(r.pnl_v2)}</span>
        <span class="muted">${when(r.ts)}</span></div>`).join("")}`;
}

function renderPatterns() {
  const body = document.querySelector("#patternTable tbody");
  body.innerHTML = (DATA.patterns || []).map((row) => `
    <tr>
      <td dir="ltr">${esc(row.pattern_key)}</td>
      <td><span class="tag blue">${esc(row.brain)}</span></td>
      <td>${fmt(row.n, 0)}</td>
      <td>${fmt(row.wins, 0)}</td>
      <td class="${row.win_rate_pct >= 50 ? "pos" : "neg"}">${fmt(row.win_rate_pct)}</td>
      <td class="${pnlClass(row.net_pnl)}">${fmt(row.net_pnl)}</td>
      <td><button class="danger" data-action="blockPattern" data-key="${esc(row.pattern_key)}">مسدود</button></td>
    </tr>`).join("") || '<tr><td colspan="7" class="muted">داده‌ای نیست</td></tr>';
}

function renderFingerprints() {
  const body = document.querySelector("#fpTable tbody");
  body.innerHTML = (DATA.fingerprints || []).map((row) => {
    const parts = Object.entries(row.parts || {})
      .map(([k, v]) => `${esc(k)}:${esc(v)}`).join(" · ") || "—";
    const tags = [
      row.divergent ? '<span class="tag red">DIVERGENT — واگرا</span>' : "",
      row.split ? '<span class="tag yellow">تفکیک‌شده</span>' : "",
      row.blocked ? '<span class="tag red">مسدود</span>' : "",
    ].join("");
    return `<tr>
      <td dir="ltr">${esc(row.fingerprint)}</td>
      <td class="muted" dir="ltr">${parts}</td>
      <td>${fmt(row.n, 0)}</td>
      <td class="${row.win_rate_pct >= 50 ? "pos" : "neg"}">${fmt(row.win_rate_pct)}</td>
      <td class="${pnlClass(row.mean_return)}">${fmt(row.mean_return, 4)}</td>
      <td class="${pnlClass(row.parent_mean_return)}">${fmt(row.parent_mean_return, 4)} (${fmt(row.parent_n, 0)})</td>
      <td>${tags}</td>
      <td>
        ${row.split
          ? `<button data-action="mergeFp" data-key="${esc(row.fingerprint)}">ادغام با والد</button>`
          : `<button data-action="splitFp" data-key="${esc(row.fingerprint)}">تفکیک</button>`}
        ${row.blocked
          ? `<button data-action="unblockFp" data-key="${esc(row.fingerprint)}">آزاد</button>`
          : `<button class="danger" data-action="blockFp" data-key="${esc(row.fingerprint)}">مسدود</button>`}
      </td>
    </tr>`;
  }).join("") || '<tr><td colspan="8" class="muted">هنوز fingerprint ثبت نشده — پس از نخستین معاملات ظاهر می‌شود</td></tr>';
}

function renderRegimes() {
  const body = document.querySelector("#regimeTable tbody");
  body.innerHTML = (DATA.regimes || []).map((row) => `
    <tr>
      <td>${esc(row.regime)}</td>
      <td><span class="tag blue">${esc(row.brain)}</span></td>
      <td>${fmt(row.n, 0)}</td>
      <td class="${row.win_rate_pct >= 50 ? "pos" : "neg"}">${fmt(row.win_rate_pct)}</td>
      <td class="${pnlClass(row.net_pnl)}">${fmt(row.net_pnl)}</td>
    </tr>`).join("") || '<tr><td colspan="5" class="muted">داده‌ای نیست</td></tr>';
}

function renderBrainC() {
  const latest = (DATA.brain_c || {}).latest || {};
  const calib = (DATA.brain_c || {}).calibration || {};
  const rows = Object.entries(latest).map(([symbol, info]) => `
    <div class="kpi">
      <b>${esc(symbol)}</b>
      <div>${info.status ? `<span class="tag ${info.status === "CONFIRMED" ? "green" : info.status === "REJECTED" ? "red" : "yellow"}">${esc(info.status)}</span>` : '<span class="muted">بدون تأیید</span>'}</div>
      <div class="muted">امتیاز: ${fmt(info.score, 3)} · رژیم: ${esc(info.market_regime || "—")}</div>
      <div class="muted">basis: ${fmt(info.basis_pct, 3)}٪ · spoof: ${fmt(info.spoof_like_score, 3)} · کیفیت: ${esc(info.data_quality || "—")}</div>
    </div>`).join("");
  $("brainCBox").innerHTML = `
    <div class="kpi" style="margin-bottom:10px">
      <b>صحت ادعاهای مغز سوم (کالیبراسیون)</b>
      <div class="muted">نمونه‌ها: ${fmt(calib.samples, 0)} · برد واقعی هنگام تأیید: ${fmt(calib.accuracy_pct)}٪</div>
      <div class="muted">یعنی: «اگر با همان قیمت بیت‌یونیکس سیگنال می‌زد…» — آموخته‌شده از پیامد معاملات</div>
    </div>
    ${rows || '<span class="muted">مغز سوم فعال نیست (تنظیمات ← BRAIN_C ← Bitunix adapter)</span>'}`;
  $("brainCBrief").innerHTML = `
    <div class="kpi"><div class="muted">دقت کالیبراسیون مغز سوم</div>
      <div class="big">${fmt(calib.accuracy_pct)}٪</div>
      <div class="muted">${fmt(calib.samples, 0)} نمونه از پیامد واقعی</div></div>
    <div class="kpi"><div class="muted">کالیبراسیون مغز اول</div>
      <div class="big">${fmt(sumAccuracy("v1"))}٪</div><div class="muted">از ${fmt(sumSamples("v1"), 0)} معامله</div></div>
    <div class="kpi"><div class="muted">کالیبراسیون مغز دوم</div>
      <div class="big">${fmt(sumAccuracy("v2"))}٪</div><div class="muted">از ${fmt(sumSamples("v2"), 0)} معامله</div></div>`;
}

function sumSamples(brain) {
  return ((DATA.calibration || {})[brain] || []).reduce((a, r) => a + Number(r.samples || 0), 0);
}
function sumWins(brain) {
  return ((DATA.calibration || {})[brain] || []).reduce((a, r) => a + Number(r.wins || 0), 0);
}
function sumAccuracy(brain) {
  const n = sumSamples(brain);
  return n ? (sumWins(brain) / n * 100) : null;
}

function renderSnapshots(snapshots) {
  const body = document.querySelector("#snapTable tbody");
  body.innerHTML = (snapshots || []).map((snap) => {
    const f = snap.features || {};
    const bc = f.brain_c || {};
    return `<tr>
      <td>${when(snap.ts)}</td>
      <td>${esc(snap.symbol)}</td>
      <td><span class="tag blue">${esc(snap.brain_id)}</span></td>
      <td>${fmt(f.price)}</td>
      <td>${fmt(f.spread_pct, 4)}</td>
      <td>${fmt(f.price_change_1m_pct, 3)}</td>
      <td dir="ltr">${esc(snap.pattern_key)}</td>
      <td>${esc(bc.market_regime || "—")}</td>
      <td>${bc.status ? esc(bc.status) + " (" + fmt(bc.calibrated_conf ?? bc.score, 2) + ")" : "—"}</td>
      <td><span class="tag ${snap.quality === "REALTIME" ? "green" : "yellow"}">${esc(snap.quality)}</span></td>
    </tr>`;
  }).join("") || '<tr><td colspan="10" class="muted">هنوز snapshot ثبت نشده</td></tr>';
}

function renderControls() {
  const s = DATA.settings || {};
  $("activeV1").checked = !!s.brain_active_v1;
  $("activeV2").checked = !!s.brain_active_v2;
  $("activeENS").checked = !!s.brain_active_ens;
  $("calibEnabled").checked = !!s.brain_c_calibration_enabled;
  $("alertMinN").value = s.alert_min_n;
  $("alertMinWR").value = s.alert_min_win_rate_pct;
  $("alertMaxDD").value = s.alert_max_drawdown_pct;
  $("alertMaxBlock").value = s.alert_max_block_rate_pct;
  $("alertMinDir").value = s.alert_min_dir_acc_pct;
  $("fpBlocklist").value = s.fingerprint_blocklist || "";
  $("fpSplitlist").value = s.fingerprint_split_list || "";
  $("streamBadge").textContent = "جریان داده: " + (DATA.stream?.state || "—");
  $("streamBadge").className = "badge " + (DATA.stream?.state || "");
  $("generatedBadge").textContent = "آخرین بروزرسانی: " + when(DATA.generated_at);
}

let _obsReqSeq = 0;
let _obsActiveRequest = null;
let _obsRetryTimer = null;
let _obsRetryDelay = 2000;
let _obsLastSnapAt = 0;
let _obsLastSnapSym = null;

// Fetch with a real timeout and preserve the server's structured error.  An
// aborted browser request must never become a silent, endless loading state.
async function obsFetch(url, options = {}) {
  const { timeoutMs = 8000, ...fetchOptions } = options;
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    try { controller.abort(); } catch (_) {}
  }, timeoutMs);
  try {
    const response = await fetch(url, {
      cache: "no-store",
      ...fetchOptions,
      signal: controller.signal,
    });
    let payload = null;
    try { payload = await response.json(); } catch (_) { payload = null; }
    if (!response.ok || (payload && payload.ok === false)) {
      const error = new Error((payload && (payload.error || payload.message)) || `HTTP ${response.status}`);
      error.code = (payload && payload.error_code) || `HTTP_${response.status}`;
      error.stage = (payload && payload.error_stage) || "server";
      error.detail = (payload && payload.error_detail) || "";
      error.nextStep = (payload && payload.error_next_step) || "";
      error.source = (payload && payload.error_source) || "";
      error.location = (payload && payload.error_location) || "";
      error.httpStatus = response.status;
      throw error;
    }
    if (payload === null) {
      const error = new Error("Server returned a non-JSON response");
      error.code = "INVALID_RESPONSE";
      error.stage = "server";
      error.detail = `${url} · HTTP ${response.status}`;
      throw error;
    }
    return payload;
  } catch (error) {
    if (timedOut || (error && error.name === "AbortError")) {
      const timeoutError = new Error(`Request timed out after ${timeoutMs} ms`);
      timeoutError.code = "REQUEST_TIMEOUT";
      timeoutError.stage = "network";
      timeoutError.detail = `${url} · no response within ${timeoutMs} ms; check logs/server.log`;
      throw timeoutError;
    }
    if (error instanceof TypeError) {
      const networkError = new Error("Network connection failed");
      networkError.code = "NETWORK_ERROR";
      networkError.stage = "network";
      networkError.detail = String(error.message || error).slice(0, 300);
      throw networkError;
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

function showObserverError(error) {
  const stage = error.stage || "server";
  const code = error.code || "OBSERVER_CONNECTION_ERROR";
  const detail = String(error.detail || error.message || "").slice(0, 300);
  const message = stage === "database"
    ? `اتصال برقرار نیست؛ خطای خواندن دیتابیس (${code})؛ دیتا خوانده نشد`
    : stage === "request"
      ? `خطای درخواست (${code})؛ سرور پاسخ را نپذیرفت`
      : `اتصال برقرار نیست (${code})؛ دیتای زنده دریافت نشد`;
  const location = error.location ? ` · ${error.source || "API"} ${error.location}` : "";
  const nextStep = error.nextStep || (stage === "database"
    ? "دیتابیس و logs/server.log را بررسی کنید"
    : "logs/server.log و وضعیت پورت را بررسی کنید");
  const fullMessage = `${message}${detail ? ` · ${detail}` : ""}${location} · ${nextStep}`;
  const el = $("liveHealthContent");
  if (el) el.textContent = `❌ ${fullMessage}`;
  const badge = $("streamBadge");
  if (badge) {
    badge.textContent = `جریان داده: خطا (${code})`;
    badge.className = "badge OFFLINE";
  }
  toast(`❌ ${fullMessage}`, true);
  return fullMessage;
}

function scheduleObserverRetry() {
  if (_obsRetryTimer) return;
  const delay = _obsRetryDelay;
  _obsRetryTimer = setTimeout(() => {
    _obsRetryTimer = null;
    loadAll({ immediate: true });
  }, delay);
  _obsRetryDelay = Math.min(30000, delay * 2);
}

async function loadAll(opts = {}) {
  const forceSnap = !!opts.forceSnap;
  if (!forceSnap && !opts.immediate && document.visibilityState === "hidden") return;
  // A browser poll must not start another full scan while one is in flight.
  // The active request's timeout/error path remains visible to the user.
  if (_obsActiveRequest) return;
  const request = {};
  _obsActiveRequest = request;
  const seq = ++_obsReqSeq;
  const days = Number($("daysFilter").value) || 30;
  const symbol = $("symbolFilter").value;
  const params = new URLSearchParams({ days: String(days) });
  if (symbol) params.set("symbol", symbol);

  try {
    try {
      // The server waits at most 15s for a single builder and returns a
      // structured 504.  Give that response time to arrive before aborting.
      const nextData = await obsFetch("/api/obs/all?" + params.toString(), { timeoutMs: 16000 });
      if (_obsActiveRequest !== request || seq !== _obsReqSeq) return;
      DATA = nextData;
      renderControls();
      renderAlerts();
      renderKpis();
      renderAllBrains();
      renderCharts();
      renderFunnel();
      renderDisagreement();
      renderPatterns();
      renderFingerprints();
      renderRegimes();
      renderBrainC();
      renderConnections();
      renderLiveHealthBanner();
      renderPriceChart();
      renderRecentTrades();
      renderRecentSignals();
      renderB3Sessions();
      renderBx();
      renderWhs();
      if (_obsRetryTimer) { clearTimeout(_obsRetryTimer); _obsRetryTimer = null; }
      _obsRetryDelay = 2000;
    } catch (error) {
      if (_obsActiveRequest !== request || seq !== _obsReqSeq) return;
      showObserverError(error);
      scheduleObserverRetry();
      return;
    }

    // Throttle the secondary snapshots request; it has its own visible error.
    const nowMs = Date.now();
    if (forceSnap || symbol !== _obsLastSnapSym || (nowMs - _obsLastSnapAt) >= 30000) {
      _obsLastSnapAt = nowMs;
      _obsLastSnapSym = symbol;
      try {
        const snapData = await obsFetch(
          "/api/obs/snapshots?limit=100" + (symbol ? "&symbol=" + encodeURIComponent(symbol) : "")
        );
        if (_obsActiveRequest !== request || seq !== _obsReqSeq) return;
        renderSnapshots(snapData.snapshots || []);
      } catch (error) {
        if (_obsActiveRequest === request && seq === _obsReqSeq) {
          renderSnapshots([]);
          showObserverError(error);
          scheduleObserverRetry();
        }
      }
    }
  } finally {
    if (_obsActiveRequest === request) _obsActiveRequest = null;
  }
}

function renderWhs() {
  const el = $("whsPanel");
  if (!el) return;
  const whs = DATA.whs;
  if (!whs) {
    el.innerHTML = `<span class="muted">WALL HUNTER SHADOW فعال نیست</span>`;
    return;
  }
  const lat = (whs.latency_stats || {}).e2e_total_us || {};
  const recLat = (whs.latency_stats || {}).model_retrieval_us || {};
  const live = Object.values(whs.live_symbols || {});
  const summary = `<div class="muted" style="margin-bottom:8px;font-size:12px">
    الگوها: <b>${whs.pattern_count || 0}</b> · تأییدشده: <b>${whs.approved_count || 0}</b> ·
    ضررده حفظ‌شده: <b>${whs.unprofitable_preserved_count || 0}</b> ·
    INVERSE: <b>${whs.inverse_candidate_count || 0}</b> ·
    Shadow Learning: <b>${whs.shadow_learning_active ? "فعال" : "آماده‌باش"}</b> ·
    E2E (µs) med/p95/p99: <b>${lat.median ?? 0} / ${lat.p95 ?? 0} / ${lat.p99 ?? 0}</b> ·
    Recall (µs) med/p95/p99: <b>${recLat.median ?? 0} / ${recLat.p95 ?? 0} / ${recLat.p99 ?? 0}</b>
  </div>`;
  if (!live.length) {
    el.innerHTML = summary + `<span class="muted">هنوز اسنپ‌شات زندهٔ Bitunix L2 ثبت نشده است.</span>`;
    return;
  }
  const rows = live.map((s) => {
    const alts = (s.alternatives || []).slice(0, 3).map((a) => `${esc(a.pattern_id)}(${Number(a.confidence || 0).toFixed(2)})`).join(", ") || "—";
    const rel = s.historical_reliability || {};
    const inf = (s.inferred_whale_behavior || {}).label || "—";
    return `<tr>
      <td><b>${esc(s.symbol)}</b></td>
      <td>${esc(s.recognized_pattern || s.shadow_candidate_id || "UNKNOWN")}</td>
      <td>${alts}</td>
      <td>${Number(s.recognition_confidence || 0).toFixed(3)}</td>
      <td>${esc(rel.validation_status || "UNCONFIRMED")} (n=${rel.n || 0}, wL=${Number(rel.wilson_low || 0).toFixed(2)})</td>
      <td>${esc(s.retrieved_model_version || "—")}</td>
      <td>${Number(s.recall_latency_us || 0).toFixed(1)} / ${Number(s.e2e_latency_us || 0).toFixed(1)} µs</td>
      <td>${esc(s.market_regime || "UNKNOWN")}</td>
      <td>${esc(s.orderbook_behavior || "—")} · ${esc(s.large_order_behavior || "—")} <small class="muted">[inferred: ${esc(inf)}]</small></td>
      <td>${s.new_behavior_detected ? "⚠️ بله" : "خیر"}</td>
      <td>${s.shadow_learning_started ? "فعال" : "خیر"}</td>
    </tr>`;
  }).join("");
  el.innerHTML = summary + `<div style="overflow-x:auto"><table class="tbl">
    <thead><tr>
      <th>نماد</th><th>الگوی فعال</th><th>جایگزین‌ها</th><th>اطمینان</th>
      <th>پایداری تاریخی</th><th>نسخه مدل</th><th>Recall/E2E</th>
      <th>رژیم</th><th>رفتار دفتر سفارش (مشاهده / استنباط)</th><th>رفتار جدید؟</th><th>Shadow؟</th>
    </tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

window.addEventListener("DOMContentLoaded", () => {
  loadAll({ immediate: true, forceSnap: true });
  setInterval(() => loadAll(), 10000);
  // Instant refresh when returning to the tab — no manual reload needed to turn orange back to green
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") loadAll({ immediate: true });
  });
  window.addEventListener("focus", () => loadAll({ immediate: true }));
});
