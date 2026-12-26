/* HyperFlow Desk — کیف پول بیت‌یونیکس: چارت زندهٔ واقعی + تست دادهٔ نمونه.
 *
 * حالت «📈 دادهٔ زنده»: مظنه‌های واقعی بیت‌یونیکس (/api/bx/quotes) + معاملات واقعی
 * کیف‌ها (/api/bx/trades) + سیگنال‌های واقعی مغز ۳ (/api/bx/signals) — برای ترید واقعی.
 * حالت «🧪 دادهٔ نمونه»: تست کیف پول روی دیتابیس موقت سرور (/api/bx/wallet-demo) — ذخیره نمی‌شود.
 * چارت: TradingView Lightweight Charts — زوم اسکرول/پینچ/دکمه + نشانگرهای BUY/SELL.
 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  let mode = "live"; // 'live' | 'demo'
  let payload = null;
  let symbol = "BTC";
  let chart = null;
  let priceSeries = null;
  let seriesMarkers = null;
  let equityChart = null;
  const equitySeries = {};
  const LIVE_SYMBOLS = ["BTC", "ETH", "SOL", "DOGE"];

  /* ================= چارت قیمت ================= */
  function ensureChart() {
    const library = window.LightweightCharts;
    const host = $("demoChart");
    if (!library || !host) return false;
    const rect = host.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    if (chart) return true;
    chart = library.createChart(host, {
      width: Math.floor(rect.width),
      height: Math.floor(rect.height),
      layout: {
        background: { type: library.ColorType.Solid, color: "#0d1522" },
        textColor: "#778ba2",
        fontFamily: "Vazirmatn, Tahoma, sans-serif",
        fontSize: 11,
        attributionLogo: true,
      },
      grid: {
        vertLines: { color: "rgba(145,166,190,.05)" },
        horzLines: { color: "rgba(145,166,190,.09)" },
      },
      rightPriceScale: { borderColor: "rgba(157,180,209,.12)" },
      timeScale: {
        borderColor: "rgba(157,180,209,.12)",
        timeVisible: true,
        secondsVisible: true,
        rightOffset: 3,
      },
      crosshair: { mode: library.CrosshairMode.Normal },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
    });
    priceSeries = chart.addSeries(library.LineSeries, {
      color: "#55e0d3",
      lineWidth: 2,
      priceLineVisible: true,
      lastValueVisible: true,
      crosshairMarkerVisible: true,
    });
    seriesMarkers = library.createSeriesMarkers(priceSeries, []);
    if (typeof ResizeObserver !== "undefined") {
      new ResizeObserver((entries) => {
        const box = entries[0] && entries[0].contentRect;
        if (box && box.width > 0 && chart) {
          chart.applyOptions({ width: Math.floor(box.width) });
        }
      }).observe(host);
    }
    return true;
  }

  function renderPriceChart(fit) {
    if (!payload || !ensureChart()) return;
    const rows = ((payload.series || {})[symbol] || []).slice()
      .sort((a, b) => a.time - b.time);
    const byTime = new Map();
    for (const row of rows) byTime.set(row.time, { time: row.time, value: row.value });
    const data = Array.from(byTime.values());
    priceSeries.setData(data);

    const valid = new Set(data.map((p) => p.time));
    const markers = (payload.markers || [])
      .filter((m) => m.symbol === symbol && valid.has(m.time))
      .map((m) => ({
        time: m.time,
        position: m.position,
        color: m.color,
        shape: m.shape,
        text: m.text,
        size: 1,
      }));
    seriesMarkers.setMarkers(markers);
    if (fit !== false) chart.timeScale().fitContent();
  }

  /* ================= چارت موجودی ================= */
  function ensureEquityChart() {
    const library = window.LightweightCharts;
    const host = $("equityChart");
    if (!library || !host) return false;
    const rect = host.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    if (equityChart) return true;
    equityChart = library.createChart(host, {
      width: Math.floor(rect.width),
      height: Math.floor(rect.height),
      layout: {
        background: { type: library.ColorType.Solid, color: "#0d1522" },
        textColor: "#778ba2",
        fontSize: 10,
        attributionLogo: true,
      },
      grid: { horzLines: { color: "rgba(145,166,190,.08)" }, vertLines: { color: "rgba(145,166,190,.04)" } },
      rightPriceScale: { borderColor: "rgba(157,180,209,.12)" },
      timeScale: { borderColor: "rgba(157,180,209,.12)", timeVisible: true, secondsVisible: false },
      handleScroll: { mouseWheel: true, pressedMouseMove: true },
      handleScale: { mouseWheel: true, pinch: true },
    });
    equitySeries.B3 = equityChart.addSeries(library.LineSeries, {
      color: "#55e0d3", lineWidth: 2, title: "کیف B3",
    });
    equitySeries.ENS = equityChart.addSeries(library.LineSeries, {
      color: "#8fa8ff", lineWidth: 2, title: "کیف ENS",
    });
    return true;
  }

  function renderEquityChart() {
    if (!payload || !ensureEquityChart()) return;
    const wallets = payload.wallets || [];
    const trades = (payload.trades || [])
      .filter((t) => t.status === "CLOSED" && t.exit_ts != null)
      .sort((a, b) => a.exit_ts - b.exit_ts);
    for (const walletId of ["B3", "ENS"]) {
      const wallet = wallets.find((w) => w.wallet_id === walletId) || {};
      const start = Number(wallet.initial_balance_usdt || 1000);
      const byTime = new Map();
      const firstTs = trades.length ? Math.floor(Number((trades[0] || {}).exit_ts) || 0) - 60 : 0;
      byTime.set(firstTs, { time: firstTs, value: start });
      let balance = start;
      for (const trade of trades) {
        if (String(trade.wallet_id || "").toUpperCase() !== walletId) continue;
        balance += Number(trade.net_pnl || 0);
        const t = Math.floor(Number(trade.exit_ts));
        byTime.set(t, { time: t, value: Math.round(balance * 100) / 100 });
      }
      equitySeries[walletId].setData(Array.from(byTime.values()).sort((a, b) => a.time - b.time));
    }
    equityChart.timeScale().fitContent();
  }

  /* ================= کارت‌ها و جداول ================= */
  function renderCards() {
    const wallets = payload.wallets || [];
    const trades = payload.trades || [];
    const closed = trades.filter((t) => t.status === "CLOSED");
    const netTotal = closed.reduce((sum, t) => sum + Number(t.net_pnl || 0), 0);
    const fees = trades.reduce((sum, t) => sum + Number(t.fee || 0), 0);
    const wins = closed.filter((t) => t.outcome === "WIN").length;
    const losses = closed.filter((t) => t.outcome === "LOSS").length;
    const cards = [];
    for (const w of wallets) {
      const net = (Number(w.balance_usdt || 0) - Number(w.initial_balance_usdt || 0));
      cards.push({
        label: `موجودی کیف ${w.wallet_id} (شروع ${Number(w.initial_balance_usdt || 0).toFixed(0)})`,
        value: `${Number(w.balance_usdt || 0).toFixed(2)} USDT`,
        cls: net > 0 ? "pos" : net < 0 ? "neg" : "",
      });
    }
    cards.push({
      label: "سود/زیان خالص (پس از کارمزد)",
      value: `${netTotal.toFixed(3)} USDT`,
      cls: netTotal >= 0 ? "pos" : "neg",
    });
    cards.push({
      label: "معاملات (باز / بسته · برد / باخت)",
      value: `${trades.length} (${trades.filter((t) => t.status === "OPEN").length}/${closed.length} · ${wins}/${losses})`,
      cls: "",
    });
    cards.push({
      label: "سیگنال‌های مغز ۳" + (mode === "demo" ? " · تیک‌های نمونه" : ""),
      value: mode === "demo"
        ? `${(payload.counters || {}).signals_fired || 0} · ${(payload.counters || {}).ticks_fed || 0}`
        : `${(payload.signals || []).length}`,
      cls: "",
    });
    cards.push({ label: "مجموع کارمزد", value: `${fees.toFixed(3)} USDT`, cls: "" });
    $("demoCards").innerHTML = cards.map((card) => `
      <div class="demo-card"><span>${card.label}</span><b class="${card.cls}">${card.value}</b></div>
    `).join("");
  }

  function renderTradesTable() {
    const rows = (payload.trades || []).slice().reverse();
    $("tradesTable").innerHTML = `
      <thead><tr>
        <th>نماد</th><th>سمت</th><th>کیف</th><th>الگو/مغز</th>
        <th>ورود</th><th>خروج</th><th>دلیل خروج</th><th>نتیجه</th>
        <th>سود خالص</th><th>کارمزد</th>
      </tr></thead>
      <tbody>${rows.map((t) => {
        const side = String(t.side || "").toUpperCase();
        const chip = side === "LONG" ? "long" : "short";
        const reason = String(t.exit_reason || (t.status === "OPEN" ? "باز" : t.status === "SKIPPED" ? "SKIP: " + (t.skip_reason || "") : "—"));
        const rChip = (reason === "EXIT_TP" || reason === "TP" || reason === "EXIT_TRAILING_STOP" || reason === "TRAILING_STOP")
          ? "tp"
          : (reason === "EXIT_SL" || reason === "SL" || reason === "EXIT_PATTERN_FAIL" || reason === "PATTERN_FAIL")
            ? "sl"
            : "hold";
        return `<tr>
          <td>${t.symbol || "—"}</td>
          <td><span class="chip ${chip}">${side || "—"}</span></td>
          <td>${t.wallet_id || "—"}</td>
          <td>${t.pattern_key || t.brain_id || "—"}</td>
          <td>${t.entry_price != null ? Number(t.entry_price).toFixed(4) : "—"}</td>
          <td>${t.exit_price != null ? Number(t.exit_price).toFixed(4) : "—"}</td>
          <td><span class="chip ${rChip}">${reason}</span></td>
          <td>${t.outcome || t.status || "—"}</td>
          <td style="color:${Number(t.net_pnl || 0) >= 0 ? "var(--green)" : "var(--red)"}">${t.net_pnl != null ? Number(t.net_pnl).toFixed(4) : "—"}</td>
          <td>${t.fee != null ? Number(t.fee).toFixed(4) : "—"}</td>
        </tr>`;
      }).join("")}</tbody>`;
  }

  function renderSignalsTable() {
    const sigs = (payload.signals || []).slice(0, 12);
    const weights = payload.pattern_weights || [];
    const log = (payload.weight_log || []).slice(0, 8);
    $("signalsTable").innerHTML = `
      <thead><tr><th>سیگنال</th><th>الگو</th><th>سمت</th><th>قیمت</th><th>امتیاز</th><th>وزن</th></tr></thead>
      <tbody>${sigs.map((s) => `<tr>
        <td>${String(s.signal_uid || s.id || "").slice(0, 26)}</td>
        <td>${s.pattern_id || "—"}</td>
        <td>${s.side || "—"}</td>
        <td>${s.price != null ? Number(s.price).toFixed(4) : "—"}</td>
        <td>${s.score != null ? Number(s.score).toFixed(2) : "—"}</td>
        <td>${s.weight != null ? Number(s.weight).toFixed(3) : "—"}</td>
      </tr>`).join("") || `<tr><td colspan="6">سیگنالی ثبت نشد</td></tr>`}</tbody>
      <thead><tr><th>الگو</th><th>وزن فعلی</th><th>تعداد معامله</th><th>برد</th><th>سود خالص</th><th></th></tr></thead>
      <tbody>${weights.map((w) => `<tr>
        <td>${w.pattern_id || "—"}</td>
        <td>${w.weight != null ? Number(w.weight).toFixed(3) : "1.000"}</td>
        <td>${w.n_trades != null ? w.n_trades : 0}</td>
        <td>${w.n_wins != null ? w.n_wins : 0}</td>
        <td>${w.net_pnl != null ? Number(w.net_pnl).toFixed(4) : "0"}</td>
        <td></td>
      </tr>`).join("")}</tbody>
      <thead><tr><th>گزارش تغییر وزن (یادگیری)</th><th>قدیم</th><th>جدید</th><th>دلیل</th><th></th><th></th></tr></thead>
      <tbody>${log.map((w) => `<tr>
        <td>${w.pattern_id || "—"}</td>
        <td>${w.old_value != null ? Number(w.old_value).toFixed(3) : "—"}</td>
        <td>${w.new_value != null ? Number(w.new_value).toFixed(3) : "—"}</td>
        <td>${String(w.reason || "").slice(0, 40)}</td>
        <td></td><td></td>
      </tr>`).join("") || `<tr><td colspan="6">هنوز تغییر وزنی ثبت نشده (نیازمند ≥۳ معاملهٔ بسته به‌ازای هر الگو)</td></tr>`}</tbody>`;
  }

  function renderTabs() {
    const syms = Object.keys((payload && payload.series) || {});
    $("symTabs").innerHTML = syms.map((s) =>
      `<button class="sym-tab ${s === symbol ? "active" : ""}" data-sym="${s}">${s}</button>`
    ).join("");
    $("symTabs").querySelectorAll("[data-sym]").forEach((btn) => {
      btn.addEventListener("click", () => {
        symbol = btn.getAttribute("data-sym");
        renderTabs();
        renderPriceChart(true);
      });
    });
  }

  function renderAll(fit) {
    const syms = Object.keys((payload && payload.series) || {});
    if (syms.length && !syms.includes(symbol)) symbol = syms[0];
    renderTabs();
    renderCards();
    renderPriceChart(fit);
    renderEquityChart();
    renderTradesTable();
    renderSignalsTable();
    $("chartModeNote").textContent = mode === "live"
      ? "دادهٔ واقعی بیت‌یونیکس + معاملات واقعی کیف‌ها (PAPER) — بروزرسانی خودکار هر ۳۰ ثانیه"
      : "دادهٔ نمونهٔ آزمایشی — روی دیتابیس موقت اجرا شد و ذخیره نشد";
    $("liveModeBtn").classList.toggle("active", mode === "live");
    $("demoModeBtn").classList.toggle("active", mode === "demo");
  }

  /* ================= نوار دادهٔ زنده ================= */
  async function refreshLiveStrip() {
    const strip = $("liveStrip");
    try {
      const response = await fetch("/api/state?symbol=BTC");
      const state = await response.json();
      const snap = ((state.snapshots || {}).BTC) || {};
      const price = Number(snap.mark_price || 0);
      const ts = Number(snap.ts || 0);
      const age = ts ? Math.max(0, Math.round(Date.now() / 1000 - ts)) : null;
      const stale = age == null || age > 120;
      strip.innerHTML = `
        <span><span class="live-dot ${stale ? "stale" : ""}"></span>
          <b>دادهٔ زندهٔ سیستم (واقعی):</b>
          BTC ${price ? price.toLocaleString("en-US", { maximumFractionDigits: 1 }) : "—"} ·
          آخرین داده ${age != null ? age + " ثانیه پیش" : "نامشخص"}
          ${stale ? "· ⚠️ داده‌ای در حال دریافت نیست" : "· ✅ جریان داده فعال است"}
        </span>`;
    } catch (err) {
      strip.innerHTML = `<span><span class="live-dot stale"></span><b>دادهٔ زنده:</b> خطا در دریافت وضعیت از سرور</span>`;
    }
  }

  /* ================= بارگذاری داده ================= */
  function markersFromTrades(trades, signals, seriesKeys) {
    const markers = [];
    const timesBySym = {};
    for (const sym of seriesKeys) {
      timesBySym[sym] = new Set(((payload.series || {})[sym] || []).map((p) => p.time));
    }
    for (const trade of trades || []) {
      const side = String(trade.side || "").toUpperCase();
      const isLong = side === "LONG";
      const sym = String(trade.symbol || "");
      const symTimes = timesBySym[sym] || new Set();
      const inSeries = (t) => t != null && symTimes.has(Math.floor(Number(t)));
      if (inSeries(trade.entry_ts)) {
        markers.push({
          symbol: sym, time: Math.floor(Number(trade.entry_ts)),
          position: isLong ? "belowBar" : "aboveBar",
          color: isLong ? "#43d49d" : "#ff687e",
          shape: isLong ? "arrowUp" : "arrowDown",
          text: (isLong ? "BUY" : "SELL") + ` ${trade.wallet_id || ""}`,
        });
      }
      if (trade.status === "CLOSED" && inSeries(trade.exit_ts)) {
        markers.push({
          symbol: sym, time: Math.floor(Number(trade.exit_ts)),
          position: isLong ? "aboveBar" : "belowBar",
          color: "#e2b66f", shape: "circle",
          text: `${trade.exit_reason || "EXIT"} · ${trade.outcome || ""}`,
        });
      }
    }
    for (const sig of signals || []) {
      const side = String(sig.side || "").toUpperCase();
      const isLong = side === "LONG";
      const sym = String(sig.symbol || "");
      const symTimes = timesBySym[sym] || new Set();
      const t = Math.floor(Number(sig.ts_generated || sig.ts || 0));
      if ((side === "LONG" || side === "SHORT") && symTimes.has(t)) {
        markers.push({
          symbol: sym, time: t,
          position: isLong ? "belowBar" : "aboveBar",
          color: "#8fa8ff", shape: isLong ? "arrowUp" : "arrowDown",
          text: `B3 ${sig.pattern_id || ""}`.slice(0, 18),
        });
      }
    }
    return markers.sort((a, b) => a.time - b.time);
  }

  async function loadLive(fit) {
    const syms = Array.from(new Set(LIVE_SYMBOLS));
    const [overviewRes, tradesRes, signalsRes, ...quoteRes] = await Promise.all([
      fetch("/api/bx/overview").then((r) => r.json()),
      fetch("/api/bx/trades").then((r) => r.json()),
      fetch("/api/bx/signals").then((r) => r.json()),
      ...syms.map((s) => fetch(`/api/bx/quotes?symbol=${s}&limit=700`).then((r) => r.json())),
    ]);
    const series = {};
    quoteRes.forEach((q, i) => {
      const rows = (q.quotes || []).map((p) => ({
        time: Math.floor(Number(p.time)), value: Number(p.value),
      })).filter((p) => Number.isFinite(p.time) && Number.isFinite(p.value));
      if (rows.length) series[syms[i]] = rows;
    });
    // نمادهایی که معامله دارند ولی هنوز مظنه‌ای در حافظه نیست — از معامله بساز
    payload = {
      series,
      trades: tradesRes.trades || [],
      wallets: overviewRes.wallets || [],
      signals: signalsRes.signals || [],
      pattern_weights: signalsRes.pattern_weights || [],
      weight_log: signalsRes.weight_log || [],
    };
    payload.markers = markersFromTrades(payload.trades, payload.signals, Object.keys(series));
    renderAll(fit);
  }

  async function loadDemo() {
    const btn = $("runDemoBtn");
    btn.disabled = true;
    btn.textContent = "⏳ در حال اجرای تست…";
    try {
      const response = await fetch("/api/bx/wallet-demo");
      payload = await response.json();
      const syms = Object.keys(payload.series || {});
      if (syms.length) symbol = syms[0];
      renderAll(true);
    } catch (err) {
      alert("خطا در اجرای تست: " + err);
    } finally {
      btn.disabled = false;
      btn.textContent = "▶ اجرای تست کیف پول";
    }
  }

  /* ================= اتصال ================= */
  function wire() {
    $("liveModeBtn").addEventListener("click", () => { mode = "live"; loadLive(true); });
    $("demoModeBtn").addEventListener("click", () => { mode = "demo"; loadDemo(); });
    $("runDemoBtn").addEventListener("click", () => { mode = "demo"; loadDemo(); });
    $("zoomInBtn").addEventListener("click", () => chart && chart.timeScale().zoomIn());
    $("zoomOutBtn").addEventListener("click", () => chart && chart.timeScale().zoomOut());
    $("fitBtn").addEventListener("click", () => chart && chart.timeScale().fitContent());
    refreshLiveStrip();
    setInterval(refreshLiveStrip, 15000);
    loadLive(true).catch(() => { mode = "demo"; loadDemo(); });
    setInterval(() => { if (mode === "live") loadLive(false).catch(() => {}); }, 30000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})();
