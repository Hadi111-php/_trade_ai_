/* HyperFlow Desk UI — vanilla JavaScript; chart library is vendored locally. */
(() => {
  "use strict";

  const $ = (selector) => document.querySelector(selector);
  const $$ = (selector) => Array.from(document.querySelectorAll(selector));
  const state = {
    symbol: "BTC", data: null, ticks: [], settings: null, executionPrices: {},
    executionPriceErrors: {}, patterns: [], watchlistSignature: "", busy: false,
    serverStopping: false, serverOffline: false, toastTimer: null, lastOfflineMessage: "",
  };
  let chartInstance = null;
  let priceSeries = null;
  let seriesMarkers = null;
  let chartResizeObserver = null;
  let priceLines = [];
  let lastChartSymbol = null;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[ch]);
  }

  function numeric(value) {
    const result = Number(value);
    return Number.isFinite(result) ? result : null;
  }

  function fmtPrice(value) {
    const number = numeric(value);
    if (number == null || number <= 0) return "—";
    const decimals = number >= 1000 ? 2 : number >= 10 ? 3 : number >= 1 ? 4 : 6;
    return number.toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
  }

  function fmtMoney(value, digits = 2) {
    const number = numeric(value);
    if (number == null) return "—";
    return number.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  function fmtPct(value, digits = 2) {
    const number = numeric(value);
    if (number == null) return "—";
    const prefix = number > 0 ? "+" : "";
    return `${prefix}${number.toFixed(digits)}%`;
  }

  function fmtTime(value) {
    const number = numeric(value);
    if (number == null) return "—";
    return new Date(number * 1000).toLocaleString(undefined, {
      month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    });
  }

  async function api(url, options = {}) {
    const { timeoutMs = 8000, headers: optionHeaders, ...fetchOptions } = options;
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
        headers: { "Content-Type": "application/json", ...(optionHeaders || {}) },
        signal: controller.signal,
      });
      let payload = null;
      try { payload = await response.json(); } catch (_) { payload = null; }
      if (!response.ok) {
        const error = new Error((payload && payload.error) || `HTTP ${response.status}`);
        error.code = (payload && payload.error_code) || "HTTP_ERROR";
        error.stage = (payload && payload.error_stage) || "server";
        error.type = (payload && payload.error_type) || "";
        error.detail = (payload && payload.error_detail) || "";
        error.nextStep = (payload && payload.error_next_step) || "";
        error.source = (payload && payload.error_source) || "";
        error.location = (payload && payload.error_location) || "";
        throw error;
      }
      if (!payload || typeof payload !== "object") {
        const error = new Error("Server returned an invalid JSON response");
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

  function toast(message, isError = false) {
    const node = $("#toast");
    node.textContent = message;
    node.classList.toggle("error", Boolean(isError));
    node.classList.add("visible");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => node.classList.remove("visible"), 3200);
  }

  function setText(selector, value) {
    const node = $(selector);
    if (node) node.textContent = value == null ? "—" : String(value);
  }

  function setServerOffline(offline, message) {
    const visible = Boolean(offline || state.serverStopping);
    state.serverOffline = visible;
    document.body.classList.toggle("server-offline", visible);
    const shell = $(".app-shell");
    if (shell) shell.inert = visible;
    const banner = $("#serverOfflineBanner");
    if (banner) {
      banner.classList.toggle("hidden", !visible);
      banner.textContent = state.serverStopping
        ? "سرور در حال خاموش‌شدن یا خاموش است؛ کنترل‌های داشبورد متوقف شده‌اند. برای شروع مجدد، فرمان ترمینال را اجرا کنید."
        : (message || "اتصال برقرار نیست؛ اطلاعات نمایش‌داده‌شده ممکن است قدیمی باشد. کنترل‌ها غیرفعال‌اند؛ برای شروع مجدد، فرمان ترمینال را اجرا کنید.");
    }
  }

  function reportPollingError(source, error) {
    const stage = error.stage || (error instanceof TypeError ? "network" : "server");
    const code = error.code || "POLLING_CONNECTION_ERROR";
    const detail = String(error.detail || error.message || "").slice(0, 300);
    const prefix = stage === "database"
      ? "اتصال برقرار نیست؛ خطای خواندن دیتابیس"
      : stage === "request"
        ? "درخواست نامعتبر"
        : stage === "exchange" || stage === "network" || stage === "server" || stage === "io"
          ? "اتصال برقرار نیست یا سرور/API در دسترس نیست"
          : "خطای سرور/API";
    const location = error.location ? ` · ${error.source || "API"} ${error.location}` : "";
    const nextStep = error.nextStep || "logs/server.log را بررسی کنید";
    const fullMessage = `${prefix} (${code})؛ ${source} دریافت نشد${detail ? ` · ${detail}` : ""}${location} · ${nextStep}`;
    setText("#connectionLabel", fullMessage);
    if (state.lastOfflineMessage !== fullMessage) {
      state.lastOfflineMessage = fullMessage;
      toast(fullMessage, true);
    }
    console.error(`HyperFlow ${source} polling failed [stage=${stage}, code=${code}]:`, error);
  }

  function toggleClass(node, classes) {
    node.classList.remove("positive", "negative", "long", "short", "profit-positive", "profit-negative");
    if (classes) node.classList.add(classes);
  }

  async function refresh() {
    if (state.busy) return;
    state.busy = true;
    try {
      const [nextState, history] = await Promise.all([
        api(`/api/state?symbol=${encodeURIComponent(state.symbol)}`),
        api(`/api/history?symbol=${encodeURIComponent(state.symbol)}&limit=240`),
      ]);
      if (state.serverStopping) {
        setServerOffline(true);
        return;
      }
      setServerOffline(false);
      state.lastOfflineMessage = "";
      state.data = nextState;
      state.ticks = history.ticks || [];
      const executionVenue = String(
        $("#settingsExecutionVenue")?.value
          || (state.settings && state.settings.execution_venue)
          || (nextState.execution_status && nextState.execution_status.venue)
          || "paper"
      ).toLowerCase();
      const quoteKey = `${executionVenue}:${state.symbol}`;
      if (executionVenue === "bitunix" || executionVenue === "lbank") {
        try {
          const quote = await api(
            `/api/market-price?venue=${encodeURIComponent(executionVenue)}&symbol=${encodeURIComponent(state.symbol)}`
          );
          state.executionPrices[quoteKey] = quote;
          delete state.executionPriceErrors[quoteKey];
        } catch (error) {
          state.executionPriceErrors[quoteKey] = error.message;
        }
      } else {
        delete state.executionPrices[quoteKey];
        delete state.executionPriceErrors[quoteKey];
      }
      render();
    } catch (error) {
      const stage = error.stage || (error instanceof TypeError ? "network" : "server");
      const code = error.code || "SERVER_CONNECTION_ERROR";
      let message;
      if (stage === "database") {
        message = `اتصال برقرار نیست؛ خطای خواندن دیتابیس (${code})؛ دیتا خوانده نشد`;
      } else if (stage === "exchange" || stage === "network") {
        message = `اتصال برقرار نیست (${code})؛ دیتای زنده دریافت نشد`;
      } else if (stage === "request") {
        message = `درخواست نامعتبر (${code})؛ سرور پاسخ را نپذیرفت`;
      } else if (stage === "live_guard") {
        message = `دسترسی LIVE مسدود است (${code})؛ هیچ سفارش واقعی ارسال نشد`;
      } else if (stage === "trade_engine") {
        message = `خطای موتور معامله (${code})؛ عملیات انجام نشد`;
      } else {
        message = `اتصال برقرار نیست یا سرور/API در دسترس نیست (${code})`;
      }
      const detail = String(error.detail || error.message || "").slice(0, 300);
      const location = error.location ? ` · ${error.source || "API"} ${error.location}` : "";
      const nextStep = error.nextStep ? ` · ${error.nextStep}` : " · logs/server.log را بررسی کنید";
      const fullMessage = `${detail ? `${message} · ${detail}` : message}${location}${nextStep}`;
      setServerOffline(true, fullMessage);
      const dot = $("#liveDot");
      dot.className = "live-dot offline";
      setText("#connectionLabel", state.serverStopping
        ? "سرور خاموش است · برای شروع فرمان ترمینال را اجرا کنید"
        : message);
      if (state.lastOfflineMessage !== fullMessage) {
        state.lastOfflineMessage = fullMessage;
        toast(fullMessage, true);
      }
      console.error(`HyperFlow refresh failed [stage=${stage}, code=${code}]:`, error);
    } finally {
      state.busy = false;
    }
  }

  function render() {
    if (!state.data) return;
    const data = state.data;
    const snapshots = data.snapshots || {};
    const snapshot = snapshots[state.symbol] || null;
    const account = data.account || {};
    const trades = data.open_trades || [];
    const selectedPrediction = (data.predictions || {})[state.symbol] || (snapshot && snapshot.prediction) || null;

    syncWatchlist(data.symbols || []);
    renderConnection(data.connection || {});
    renderAccount(account, data.instance_mode || data.mode);
    renderTickers(snapshots, data.connection || {}, data.symbols || []);
    renderMarket(snapshot, selectedPrediction);
    renderExecution(data);
    if (state.settings && data.risk) {
      renderSettingsStatus({
        ...state.settings, ...data.risk,
        instance_mode: data.instance_mode || data.mode,
        live_daily_loss_limit_usdt: data.risk.max_daily_loss_usdt,
      });
    }
    renderPositions(trades);
    renderBrainArena(data);
    renderBrainC(data);
    renderChart(state.ticks, trades, data.recent_signals || [], state.symbol, snapshot);
    setText("#trainedSamples", data.brain ? data.brain.trained_samples : 0);
    setText("#learningHorizon", `${Math.round((data.brain && data.brain.horizon_seconds) || 300)}s`);
    setText("#forensicCount", String(trades.length));
    setAutoState(Boolean(data.auto_enabled));
    renderLiveAuto(data);
    if (data.risk && data.risk.kill_switch_active) {
      setText("#autoDescription", "Kill-Switch فعال · ورودهای جدید تا روز UTC بعد مسدود است");
    }
    updatePreview();
  }

  function renderConnection(connection) {
    const status = String(connection.state || "CONNECTING").toUpperCase();
    const online = Boolean(connection.online);
    const detail = String((connection.error && connection.error.detail) || connection.detail || "").trim();
    const dot = $("#liveDot");
    dot.className = `live-dot ${online ? "online" : status === "OFFLINE" || status === "DEGRADED" ? "offline" : ""}`;
    let label;
    if (online) {
      label = "اتصال زنده Hyperliquid";
    } else if (status === "CONNECTING" && !connection.last_update) {
      label = "در حال تلاش برای اتصال؛ هنوز دیتایی دریافت نشده";
    } else {
      label = `اتصال برقرار نیست${detail ? ` · ${detail.slice(0, 120)}` : ""}`;
    }
    setText("#connectionLabel", label);
    if (connection.last_update) {
      const age = Math.max(0, (Date.now() / 1000) - Number(connection.last_update));
      setText("#heartbeatAge", age < 10 ? `${age.toFixed(1)}s` : `${Math.floor(age)}s`);
    } else {
      setText("#heartbeatAge", "—");
    }
    const apiLed = $(".api-led");
    if (apiLed) apiLed.style.background = online ? "var(--green)" : "var(--blue)";
  }

  function renderExecution(data) {
    const mode = String(data.instance_mode || data.mode || "PAPER").toUpperCase();
    const isLive = mode === "LIVE";
    const settings = state.settings || {};
    const status = data.execution_status || settings.execution_status || {};
    const venueSelect = $("#settingsExecutionVenue");
    const venue = String(
      (venueSelect && venueSelect.value)
        || settings.execution_venue
        || status.venue
        || "paper"
    ).toLowerCase();
    const venueLabel = venue === "bitunix" ? "BITUNIX FUTURES" : venue === "lbank" ? "LBANK · READ ONLY" : "PAPER";
    const quote = state.executionPrices[`${venue}:${state.symbol}`]
      || (venue === "bitunix" ? (data.execution_prices || {})[state.symbol] : null)
      || null;
    const quoteAge = quote ? (Date.now() / 1000) - Number(quote.ts || 0) : Infinity;
    const quoteFresh = Boolean(quote && quoteAge >= 0 && quoteAge <= 10 && numeric(quote.price) > 0);

    setText("#instanceModeText", isLive ? "LIVE · SEPARATE INSTALL" : "PAPER · ISOLATED INSTANCE");
    setText("#autoPanelTitle", isLive ? "PAPER AUTO · در نصب LIVE موجود نیست" : "اتوترید کاغذی");
    setText("#autoModeLabel", isLive ? "LIVE · کنترل در تب اتوترید" : `PAPER · ${numeric(settings.leverage) || 3}×`);
    setText("#positionExecutionNote", isLive
      ? "Bitunix LIVE · برآورد P&L بر پایه قیمت صرافی؛ TP/SL بومی باید تأیید شود."
      : "حساب شبیه‌سازی‌شده؛ کارمزد برآوردی 0.035% برای هر سمت.");
    setText("#executionFooterNote", isLive
      ? "LIVE سفارش واقعی MARKET است؛ ریسک لغزش و gap وجود دارد و هیچ سقفی زیان را تضمین نمی‌کند."
      : "PAPER شبیه‌سازی است؛ LIVE فقط در نصب جدا، دستی و پشت گاردهای صریح در دسترس است.");
    setText("#executionInstanceStatus", mode);
    setText("#executionVenueStatus", venueLabel);
    setText("#executionReconciliationStatus", status.reconciliation_required ? "REVIEW REQUIRED" : "CLEAR");
    const reconciliationNode = $("#executionReconciliationStatus");
    reconciliationNode.classList.toggle("negative", Boolean(status.reconciliation_required));
    reconciliationNode.classList.toggle("positive", !status.reconciliation_required);

    if (status.balance_verified && status.balance) {
      setText("#executionBalanceStatus", `Fresh · ${fmtMoney(status.balance.available)} USDT`);
    } else if (status.credentials_configured === false && isLive && venue === "bitunix") {
      setText("#executionBalanceStatus", "API credentials missing");
    } else {
      setText("#executionBalanceStatus", "Balance test required");
    }

    const killSwitchActive = Boolean(data.risk && data.risk.kill_switch_active);
    const armed = Boolean(status.armed && isLive && venue === "bitunix");
    const armBadge = $("#liveArmBadge");
    armBadge.textContent = armed ? "ARMED · AUTO NEEDS OPT-IN" : "DISARMED";
    armBadge.classList.toggle("locked-badge", !armed);
    armBadge.classList.toggle("settings-badge", true);
    const balanceButton = $("#balanceTestButton");
    balanceButton.disabled = !isLive || venue !== "bitunix" || !status.credentials_configured;
    const armButton = $("#armLiveButton");
    armButton.textContent = armed ? "قطع تسلیح LIVE" : "تطبیق و تسلیح LIVE دستی";
    armButton.disabled = !isLive || venue !== "bitunix" || !status.credentials_configured
      || !status.live_unlocked || killSwitchActive || (!armed && !status.balance_verified);

    const priceButton = $("#refreshExecutionPriceButton");
    priceButton.disabled = venue === "paper";
    if (venue === "paper") {
      setText("#executionPrice", isLive ? "—" : fmtPrice((data.snapshots || {})[state.symbol]?.mark_price));
      setText("#executionQuoteStatus", isLive
        ? "LIVE requires Bitunix Futures as the execution venue."
        : "PAPER uses the Hyperliquid market feed; no exchange order is sent.");
    } else if (quoteFresh) {
      setText("#executionPrice", fmtPrice(quote.price));
      setText("#executionQuoteStatus", `${venueLabel} public mark · ${quoteAge.toFixed(1)}s old · preview only`);
    } else {
      setText("#executionPrice", "—");
      setText("#executionQuoteStatus", state.executionPriceErrors[`${venue}:${state.symbol}`] || "Fetching public venue price…");
    }

    const liveManualVenue = isLive && venue === "bitunix";
    const confirmRow = $("#liveConfirmRow");
    confirmRow.classList.toggle("hidden", !liveManualVenue);
    if (!liveManualVenue) $("#confirmLive").checked = false;
    const orderMargin = $("#orderMargin");
    const orderLeverage = $("#orderLeverage");
    if (isLive) {
      const marginCap = Math.min(20, numeric(settings.live_max_margin_usdt) || 20);
      orderMargin.max = String(marginCap);
      orderLeverage.max = String(Math.min(5, numeric(settings.live_max_leverage) || 5));
      orderLeverage.step = "1";
    } else {
      orderMargin.max = "1000000";
      orderLeverage.max = "50";
      orderLeverage.step = "0.01";
    }

    setText("#manualOrderKicker", isLive ? "LIVE MANUAL · BITUNIX FUTURES" : "MANUAL ORDER · PAPER");
    setText("#manualOrderTitle", isLive ? "ورود دستی LIVE" : "سفارش دستی کاغذی");
    setText("#manualModeBadge", isLive ? venueLabel : "PAPER");
    setText("#manualSubmitLabel", isLive ? "ارسال سفارش واقعی Bitunix" : "ثبت سفارش کاغذی");
    setText("#manualOrderDisclaimer", isLive
      ? "فقط MARKET · نیازمند balance تازه، arm و تأیید دوباره"
      : "حجم بر مبنای مارجین × اهرم؛ PAPER ارسال صرافی ندارد.");
    const liveReady = liveManualVenue && armed && status.live_unlocked
      && status.credentials_configured && status.balance_verified
      && !status.reconciliation_required && !killSwitchActive && quoteFresh;
    const paperReady = !isLive && !killSwitchActive;
    $("#manualSubmitButton").disabled = !(paperReady || liveReady);
    if (!isLive && killSwitchActive) {
      setText("#manualOrderDisclaimer", "Kill-Switch فعال · ورود جدید تا روز UTC بعد مسدود است.");
    }
    $("#executionSafetyNote").innerHTML = isLive
      ? '<span>▣</span> LIVE AUTO فقط در تب اتوترید و پس از unlock محیطی، balance test، reconciliation، arm، حداقل نمونه‌های مدل و تأیید صریح فعال می‌شود.'
      : '<span>▣</span> PAPER در DB جدا ذخیره می‌شود؛ LIVE AUTO فقط در نصب LIVE جدا و پس از گاردهای صریح امکان‌پذیر است.';

    const autoToggle = $("#autoToggle");
    autoToggle.disabled = isLive;
    $("#settingsAutoEnabled").disabled = isLive;

    const liveState = $("#settingsLiveState");
    let stateLabel = "PAPER · LIVE در این نصب غیرفعال";
    if (isLive) {
      if (venue === "lbank") stateLabel = "LBank فقط خواندنی است";
      else if (venue !== "bitunix") stateLabel = "Bitunix را انتخاب کنید";
      else if (!status.live_unlocked) stateLabel = "قفل محیطی · نیازمند unlock";
      else if (status.reconciliation_required) stateLabel = "نیازمند تطبیق مجدد";
      else if (killSwitchActive) stateLabel = "Kill-Switch · ورود جدید مسدود";
      else if (armed) stateLabel = "ARMED · ورود دستی / opt-in اتوترید";
      else if (!status.balance_verified) stateLabel = "تست موجودی لازم است";
      else stateLabel = "DISARMED · arm لازم است";
    }
    setText("#settingsLiveState", stateLabel);
    liveState.classList.toggle("settings-locked", !armed);
    liveState.classList.toggle("positive", armed);
    $("#settingsLiveStateCard").classList.toggle("active-risk", Boolean(status.reconciliation_required));
  }

  function renderAccount(account, mode) {
    const isLive = String(mode || "PAPER").toUpperCase() === "LIVE";
    setText("#accountLabel", isLive ? "موجودی Bitunix (آخرین تست)" : "موجودی کاغذی");
    setText("#accountBalance", fmtMoney(account.balance));
    setText("#accountEquity", fmtMoney(account.equity));
    const pnl = numeric(account.total_pnl) || 0;
    const pnlNode = $("#accountPnl");
    pnlNode.textContent = `${pnl > 0 ? "+" : ""}${fmtMoney(pnl)} (${fmtPct(account.pnl_pct, 2)})`;
    toggleClass(pnlNode, pnl > 0 ? "pnl-positive" : pnl < 0 ? "pnl-negative" : "pnl-flat");
    setText("#freeMargin", `${isLive ? "Bitunix available" : "Free margin"} ${fmtMoney(account.free_margin)} USDT`);
  }

  function syncWatchlist(symbols) {
    const normalized = [...new Set((symbols || []).map((item) => String(item).toUpperCase()))];
    if (!normalized.length) return;
    const signature = normalized.join("|");
    if (signature !== state.watchlistSignature) {
      const container = $("#marketTabs");
      const spacer = container && container.querySelector(".market-tab-spacer");
      if (container && spacer) {
        container.querySelectorAll(".market-tab").forEach((node) => node.remove());
        for (const symbol of normalized) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "market-tab";
          button.dataset.symbol = symbol;
          button.setAttribute("role", "tab");
          button.innerHTML = `<span>${esc(symbol)}</span><small>PERP</small>`;
          container.insertBefore(button, spacer);
        }
      }
      const orderSelect = $("#orderSymbol");
      if (orderSelect) {
        const selected = normalized.includes(state.symbol) ? state.symbol : normalized[0];
        orderSelect.replaceChildren(...normalized.map((symbol) => {
          const option = document.createElement("option");
          option.value = symbol;
          option.textContent = symbol;
          return option;
        }));
        orderSelect.value = selected;
      }
      state.watchlistSignature = signature;
    }
    if (!normalized.includes(state.symbol)) state.symbol = normalized[0];
    $$("#marketTabs .market-tab").forEach((button) => {
      button.classList.toggle("active", button.dataset.symbol === state.symbol);
      button.setAttribute("aria-selected", String(button.dataset.symbol === state.symbol));
    });
    const orderSelect = $("#orderSymbol");
    if (orderSelect) orderSelect.value = state.symbol;
  }

  function renderTickers(snapshots, connection, symbols) {
    const container = $("#tickerItems");
    if (!container) return;
    container.innerHTML = (symbols || []).map((symbol) => {
      const snapshot = snapshots[symbol];
      const age = snapshot ? (Date.now() / 1000) - Number(snapshot.ts || 0) : Infinity;
      const online = Boolean(connection.online && age >= 0 && age <= 15);
      return `<div class="ticker-item"><span class="ticker-symbol">${esc(symbol)}</span><span class="ticker-price">${snapshot ? fmtPrice(snapshot.mark_price || snapshot.mid) : "—"}</span><span class="ticker-state ${online ? "online" : ""}">●</span></div>`;
    }).join("");
  }

  function renderMarket(snapshot, prediction) {
    setText("#chartMarketName", `${state.symbol} / USDC · PERPETUAL`);
    if (!snapshot) {
      setText("#currentPrice", "—");
      setText("#priceChange", "—");
      const emptyNode = $("#chartEmpty");
      const connection = (state.data && state.data.connection) || {};
      emptyNode.textContent = connection.online
        ? (state.ticks.length ? "داده‌ای برای این بازه ثبت نشده" : "در حال دریافت اولین تیک بازار…")
        : "اتصال برقرار نیست؛ دیتایی دریافت نشد";
      emptyNode.classList.remove("hidden");
      renderOrderflow(null, null);
      return;
    }
    const price = snapshot.mark_price || snapshot.mid;
    setText("#currentPrice", fmtPrice(price));
    const validPrices = state.ticks.map((tick) => numeric(tick.mark_price || tick.mid)).filter((v) => v != null && v > 0);
    const delta = validPrices.length > 1 ? (validPrices[validPrices.length - 1] / validPrices[0] - 1) * 100 : null;
    const changeNode = $("#priceChange");
    changeNode.textContent = delta == null ? "window —" : `${delta > 0 ? "+" : ""}${delta.toFixed(2)}% window`;
    toggleClass(changeNode, delta > 0 ? "positive" : delta < 0 ? "negative" : "");
    $("#chartEmpty").classList.toggle("hidden", validPrices.length > 0);

    const i5 = numeric(snapshot.imbalance_5) || 0;
    const i20 = numeric(snapshot.imbalance_20) || 0;
    const pressureBid = Math.max(0, Math.min(100, ((i5 + 1) / 2) * 100));
    const bidSize = Math.max(0, numeric(snapshot.bid_size_5) || 0);
    const askSize = Math.max(0, numeric(snapshot.ask_size_5) || 0);
    const totalSize = bidSize + askSize;
    const bidPercent = totalSize ? bidSize / totalSize * 100 : pressureBid;
    const askPercent = 100 - bidPercent;
    setText("#bidPressureLabel", `BID ${bidPercent.toFixed(1)}%`);
    setText("#askPressureLabel", `ASK ${askPercent.toFixed(1)}%`);
    $("#bidPressureBar").style.width = `${bidPercent}%`;
    const bidBar = $("#bidPressureBar");
    const askBar = $("#askPressureBar");
    if (askBar) askBar.style.width = `${askPercent}%`;
    // The ask segment flexes to the remaining width; bid is the explicit share.
    bidBar.style.width = `${bidPercent}%`;
    setImbalance("#imbalance5", i5);
    setImbalance("#imbalance20", i20);

    const funding = numeric(snapshot.funding_rate);
    setText("#fundingRate", funding == null ? "—" : `${(funding * 100).toFixed(5)}%`);
    const derivativesAge = numeric(snapshot.derivatives_context_age_seconds);
    const derivativesHint = snapshot.derivatives_context_cached
      ? `کش مشتقات · ${Math.round(derivativesAge || 0)} ثانیه`
      : snapshot.derivatives_context_expired
        ? "کش funding/OI منقضی · AUTO مسدود"
        : snapshot.derivatives_context_available === false
          ? "متادیتای مشتقات ناموجود · AUTO مسدود"
          : "نرخ پریمیوم زنده";
    setText("#fundingHint", derivativesHint);
    const oi = numeric(snapshot.open_interest);
    setText("#openInterest", oi == null ? "—" : `${fmtMoney(oi, oi >= 1000 ? 1 : 3)} ${state.symbol}`);
    setText("#openInterestUsd", snapshot.open_interest_usd == null ? "USD value —" : `≈ ${fmtMoney(snapshot.open_interest_usd)} USDT`);
    setDualChange("#oiChange1m", snapshot.oi_change_1m);
    setDualChange("#oiChange5m", snapshot.oi_change_5m);
    const spread = numeric(snapshot.spread_pct);
    setText("#spreadValue", spread == null ? "—" : `${spread.toFixed(4)}%`);
    setText("#bestBidAsk", `Bid ${fmtPrice(snapshot.best_bid)} · Ask ${fmtPrice(snapshot.best_ask)}`);
    renderWalls(snapshot.walls || [], snapshot.wall_events || []);
    renderPrediction(prediction);
  }

  function setImbalance(selector, value) {
    const node = $(selector);
    node.textContent = `${value > 0 ? "+" : ""}${(value * 100).toFixed(1)}%`;
    toggleClass(node, value > 0.02 ? "positive" : value < -0.02 ? "negative" : "");
  }

  function setDualChange(selector, value) {
    const node = $(selector);
    const number = numeric(value);
    node.textContent = number == null ? "—" : fmtPct(number, 3);
    node.classList.remove("positive", "negative");
    if (number != null) node.classList.add(number > 0 ? "positive" : number < 0 ? "negative" : "");
  }

  function renderPrediction(prediction) {
    const side = prediction ? String(prediction.side || "NEUTRAL") : "NEUTRAL";
    const probability = prediction ? numeric(prediction.prob_up) : null;
    const sideNode = $("#signalSide");
    sideNode.textContent = side;
    sideNode.classList.remove("long", "short");
    if (side === "LONG") sideNode.classList.add("long");
    if (side === "SHORT") sideNode.classList.add("short");
    setText("#signalProbability", probability == null ? "50.0%" : `${(probability * 100).toFixed(1)}%`);
    setText("#signalConfidence", prediction ? `CONF ${(Number(prediction.confidence || 0) * 100).toFixed(1)}%` : "MODEL WARMUP");
    setText("#signalPattern", prediction ? prediction.pattern_key : "در انتظار بلوغ نمونه‌های آموزشی");
    const riskFlags = new Set(prediction && Array.isArray(prediction.risk_flags) ? prediction.risk_flags : []);
    const brainStatus = prediction && prediction.block_reason === "STOP_HUNT"
      ? "STOP_HUNT · ورود جدید مسدود است"
      : prediction && prediction.block_reason === "SYMBOL_COOLDOWN"
        ? `COOLDOWN · ${Number(prediction.cooldown_seconds_remaining || 0).toFixed(0)}s`
        : riskFlags.has("SPOOF_TRAP")
          ? "SPOOF_TRAP · امتیاز مدل کاهش یافت"
          : prediction && prediction.trained_samples
            ? `${prediction.trained_samples} نمونه · فعال`
            : "در حال گرم‌شدن مدل";
    setText("#brainState", brainStatus);
  }

  function renderWalls(walls, events) {
    const list = $("#wallList");
    const rows = [];
    for (const wall of walls.slice(0, 5)) {
      const side = String(wall.side || "").toUpperCase();
      const status = wall.status === "REAL" ? "real" : "";
      const label = wall.status === "REAL" ? "PERSISTENT" : "WATCH";
      rows.push(`<div class="wall-row"><span class="wall-side ${side === "BID" ? "bid" : "ask"}">${esc(side)}</span><span class="wall-price">${fmtPrice(wall.price)}</span><span class="wall-meta">${fmtMoney(wall.notional, 0)} USD · ${Number(wall.age_seconds || 0).toFixed(0)}s</span><span class="wall-status ${status}">${label}</span></div>`);
    }
    for (const event of events.slice(-2).reverse()) {
      const side = String(event.side || "").toUpperCase();
      const spoof = event.status === "SPOOF_TRAP";
      rows.push(`<div class="wall-row"><span class="wall-side ${side === "BID" ? "bid" : "ask"}">${esc(side)}</span><span class="wall-price">${fmtPrice(event.price)}</span><span class="wall-meta">${Number(event.lifetime_seconds || 0).toFixed(1)}s lifetime</span><span class="wall-status ${spoof ? "spoof" : ""}">${spoof ? "SPOOF_TRAP" : "PULLED"}</span></div>`);
    }
    list.innerHTML = rows.length ? rows.join("") : '<div class="empty-inline">دیوار شاخصی در ۲۰ لایه اول دیده نشد.</div>';
  }

  function renderPositions(trades) {
    const body = $("#positionsBody");
    setText("#positionCount", String(trades.length));
    $("#closeAllButton").disabled = trades.length === 0;
    if (!trades.length) {
      body.innerHTML = '<tr><td colspan="8" class="table-empty">هنوز پوزیشن بازی وجود ندارد.</td></tr>';
      return;
    }
    body.innerHTML = trades.map((trade) => {
      const isLong = trade.side === "LONG";
      const pnl = Number(trade.unrealized_pnl || 0);
      const pnlClass = pnl > 0 ? "profit-positive" : pnl < 0 ? "profit-negative" : "";
      const tpLabel = trade.tp_enabled === false ? "بدون سقف" : fmtPrice(trade.tp_price);
      const stopMark = trade.break_even ? '<span class="be-mark">BE/TRAIL</span>' : trade.loss_reduced ? '<span class="be-mark">SL −40%</span>' : "";
      return `<tr>
        <td><span class="position-symbol">${esc(trade.symbol)}</span><span class="side-chip ${isLong ? "long" : "short"}">${esc(trade.side)}</span><span class="position-mode">${esc(trade.mode)}</span>${trade.brain_id && trade.brain_id !== "v1" ? `<span class="brain-chip ${esc(trade.brain_id)}">${esc(String(trade.brain_id).toUpperCase())}</span>` : ""}</td>
        <td>${fmtPrice(trade.entry_price)}</td><td>${fmtPrice(trade.current_price)}</td><td class="profit-positive">${tpLabel}</td>
        <td>${fmtPrice(trade.sl_price)}${stopMark}</td><td>${Number(trade.leverage).toFixed(0)}×</td>
        <td class="${pnlClass}">${pnl > 0 ? "+" : ""}${fmtMoney(pnl)}</td><td><button class="close-one" type="button" data-close-trade="${Number(trade.id)}">بستن</button></td>
      </tr>`;
    }).join("");
  }

  function ensureChart() {
    const library = window.LightweightCharts;
    const container = $("#priceChart");
    if (!library || !container) return false;
    const rect = container.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    if (chartInstance) return true;

    chartInstance = library.createChart(container, {
      width: Math.floor(rect.width),
      height: Math.floor(rect.height),
      layout: {
        background: { type: library.ColorType.Solid, color: "#0d1522" },
        textColor: "#778ba2",
        fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif",
        fontSize: 10,
        attributionLogo: true,
      },
      grid: {
        vertLines: { color: "rgba(145, 166, 190, .045)" },
        horzLines: { color: "rgba(145, 166, 190, .09)" },
      },
      rightPriceScale: {
        borderColor: "rgba(157,180,209,.12)",
        scaleMargins: { top: 0.13, bottom: 0.12 },
      },
      timeScale: {
        borderColor: "rgba(157,180,209,.12)",
        timeVisible: true,
        secondsVisible: true,
        rightOffset: 3,
        fixLeftEdge: true,
      },
      crosshair: {
        mode: library.CrosshairMode.Normal,
        vertLine: { color: "rgba(125,155,190,.38)", labelBackgroundColor: "#26364a" },
        horzLine: { color: "rgba(125,155,190,.38)", labelBackgroundColor: "#26364a" },
      },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
    });
    priceSeries = chartInstance.addSeries(library.LineSeries, {
      color: "#55e0d3",
      lineWidth: 2,
      priceLineVisible: true,
      lastValueVisible: true,
      crosshairMarkerVisible: true,
      crosshairMarkerRadius: 3,
      crosshairMarkerBorderColor: "#d7fff8",
      crosshairMarkerBackgroundColor: "#28b5a8",
    });
    seriesMarkers = library.createSeriesMarkers(priceSeries, []);
    if (typeof ResizeObserver !== "undefined") {
      chartResizeObserver = new ResizeObserver((entries) => {
        const size = entries[0] && entries[0].contentRect;
        if (size && size.width > 0 && size.height > 0 && chartInstance) {
          chartInstance.applyOptions({ width: Math.floor(size.width), height: Math.floor(size.height) });
        }
      });
      chartResizeObserver.observe(container);
    }
    return true;
  }

  function renderBrainArena(data) {
    const body = $("#brainArenaBody");
    if (!body) return;
    const arena = data.brain_arena || {};
    const stats = arena.brain_stats || {};
    const v2States = arena.v2_states || {};
    const v1Prediction = (data.predictions || {})[state.symbol] || null;
    const v2Prediction = arena.v2_last_prediction || null;
    const sideLabel = (side) => (side === "LONG" || side === "SHORT" ? side : "NEUTRAL");
    const confOf = (prediction) => (prediction && prediction.prob_up != null
      ? `${(Math.abs(Number(prediction.prob_up) - 0.5) * 200).toFixed(0)}%`
      : "—");
    const v2State = v2States[state.symbol] || {};
    const rows = [
      {
        key: "v1", title: "Brain_V1 · جریان سفارشات",
        state: "همیشه فعال",
        side: v1Prediction ? sideLabel(v1Prediction.side) : "NEUTRAL",
        conf: confOf(v1Prediction),
      },
      {
        key: "v2", title: "Brain_V2 · شکار برگشت",
        state: v2State.state || (arena.v2_enabled === false ? "خاموش" : "IDLE"),
        side: v2Prediction ? sideLabel(v2Prediction.side) : (v2State.candidate_side || "—"),
        conf: confOf(v2Prediction),
      },
      {
        key: "ens", title: "Ensemble · ترکیب",
        state: String(arena.ensemble_mode || "off"),
        side: "—", conf: "—",
      },
    ];
    body.innerHTML = rows.map((row) => {
      const s = stats[row.key] || {};
      const net = Number(s.net_pnl_usdt || 0);
      return `<tr>
        <td><span class="brain-chip ${row.key}">${row.key.toUpperCase()}</span> ${esc(row.title)}</td>
        <td>${esc(String(row.state))} · <span class="side-chip ${row.side === "LONG" ? "long" : row.side === "SHORT" ? "short" : ""}">${esc(String(row.side))}</span></td>
        <td>${esc(row.conf)}</td>
        <td>${Number(s.open_trades || 0)}</td>
        <td>${Number(s.wins || 0)} برد / ${Number(s.losses || 0)} باخت</td>
        <td class="${net > 0 ? "profit-positive" : net < 0 ? "profit-negative" : ""}">${net > 0 ? "+" : ""}${fmtMoney(net)}</td>
      </tr>`;
    }).join("");
    const v1Side = v1Prediction ? sideLabel(v1Prediction.side) : "NEUTRAL";
    const v2Side = v2Prediction ? sideLabel(v2Prediction.side) : "NEUTRAL";
    const agreement = (v1Side === "NEUTRAL" || v2Side === "NEUTRAL")
      ? "وضعیت توافق: —"
      : v1Side === v2Side
        ? `وضعیت توافق: موافق (${v1Side})`
        : `وضعیت توافق: مخالف (${v1Side} / ${v2Side})`;
    setText("#brainArenaAgreement", agreement);
    setText("#brainArenaEnsemble", `Ensemble: ${arena.ensemble_mode || "off"}${arena.whale_tracking ? " · نهنگ روشن" : ""}`);
  }

  function renderBrainC(data) {
    const body = $("#brainCBody");
    if (!body) return;
    const intel = data.brain_c || {};
    const latest = intel.latest || {};
    const symbols = Object.keys(latest);
    if (!intel.enabled || !symbols.length) {
      body.innerHTML = `<tr><td colspan="7" class="table-empty">${intel.enabled ? "در انتظار اولین چرخه رصد…" : "Brain_C خاموش است (brain_c_enabled)."}</td></tr>`;
    } else {
      body.innerHTML = symbols.map((symbol) => {
        const row = latest[symbol] || {};
        const basis = row.basis_pct;
        const spoof = row.spoof_like_score;
        return `<tr>
          <td>${esc(symbol)}</td>
          <td>${esc(String(row.market_regime || "—"))}</td>
          <td>${esc(String(row.data_quality || "—"))}</td>
          <td>${basis == null ? "—" : Number(basis).toFixed(4)}</td>
          <td>${spoof == null ? "—" : Number(spoof).toFixed(2)} <small>(احتمال، نه حکم)</small></td>
          <td>${esc(String(row.confirmation || "NOT_TESTED"))}</td>
          <td><span class="risk-note">OBSERVE</span></td>
        </tr>`;
      }).join("");
    }
    const counts = intel.counts || {};
    const total = Object.values(counts).reduce((sum, value) => sum + Number(value || 0), 0);
    setText("#brainCMode", intel.enabled ? "OBSERVE_ONLY · فعال (بدون سفارش)" : "OBSERVE_ONLY · خاموش");
    setText("#brainCCounts", `رکوردهای ذخیره‌شده: ${total}`);
  }

  function renderChart(ticks, trades, signals, symbol, snapshot) {
    const container = $("#priceChart");
    const rect = container.getBoundingClientRect();
    if (!rect.width || !rect.height || !ensureChart()) return;
    const library = window.LightweightCharts;
    chartInstance.applyOptions({ width: Math.floor(rect.width), height: Math.floor(rect.height) });

    // Lightweight Charts expects unique, ascending timestamps. If two polls land
    // in the same second, keep the newest mark for that second.
    const byTime = new Map();
    for (const tick of ticks || []) {
      const timestamp = Math.floor(Number(tick.ts));
      const price = numeric(tick.mark_price || tick.mid);
      if (Number.isFinite(timestamp) && price != null && price > 0) {
        byTime.set(timestamp, { time: timestamp, value: price });
      }
    }
    const chartData = Array.from(byTime.values()).sort((a, b) => a.time - b.time);
    $("#chartEmpty").classList.toggle("hidden", chartData.length > 0);
    priceSeries.setData(chartData);
    if (!chartData.length) {
      seriesMarkers.setMarkers([]);
      return;
    }
    if (lastChartSymbol !== symbol) {
      chartInstance.timeScale().fitContent();
      lastChartSymbol = symbol;
    }

    const validTimes = new Set(chartData.map((point) => point.time));
    const markers = [];
    const seen = new Set();
    for (const signal of (signals || []).filter((item) => item.symbol === symbol).slice(0, 80)) {
      const time = Math.floor(Number(signal.ts));
      const side = String(signal.side || "").toUpperCase();
      const markerKey = `${time}:${side}`;
      if (!validTimes.has(time) || seen.has(markerKey) || (side !== "LONG" && side !== "SHORT")) continue;
      seen.add(markerKey);
      const isLong = side === "LONG";
      markers.push({
        time,
        position: isLong ? "belowBar" : "aboveBar",
        color: isLong ? "#43d49d" : "#ff687e",
        shape: isLong ? "arrowUp" : "arrowDown",
        text: isLong ? "BUY" : "SELL",
        size: 1,
      });
    }
    for (const trade of (trades || []).filter((item) => item.symbol === symbol)) {
      const time = Math.floor(Number(trade.opened_at || trade.ts));
      const side = String(trade.side || "").toUpperCase();
      const markerKey = `${time}:${side}`;
      if (!validTimes.has(time) || seen.has(markerKey) || (side !== "LONG" && side !== "SHORT")) continue;
      seen.add(markerKey);
      const isLong = side === "LONG";
      markers.push({
        time,
        position: isLong ? "belowBar" : "aboveBar",
        color: isLong ? "#43d49d" : "#ff687e",
        shape: isLong ? "arrowUp" : "arrowDown",
        text: isLong ? "BUY" : "SELL",
        size: 1,
      });
    }
    markers.sort((a, b) => a.time - b.time);
    seriesMarkers.setMarkers(markers);

    for (const line of priceLines) priceSeries.removePriceLine(line);
    priceLines = [];
    const lineStyle = library.LineStyle.Dashed;
    for (const trade of (trades || []).filter((item) => item.symbol === symbol)) {
      const specs = [
        [trade.entry_price, "#83a8d0", `${trade.side} ENTRY`],
        [trade.tp_price, "#43d49d", "TP"],
        [trade.sl_price, "#ff687e", trade.break_even ? "SL / TRAIL" : "INITIAL SL"],
      ];
      for (const [rawPrice, color, title] of specs) {
        const price = numeric(rawPrice);
        if (price == null || price <= 0) continue;
        priceLines.push(priceSeries.createPriceLine({
          price,
          color,
          lineWidth: 1,
          lineStyle,
          axisLabelVisible: true,
          title,
        }));
      }
    }
    for (const wall of ((snapshot && snapshot.walls) || []).slice(0, 3)) {
      const price = numeric(wall.price);
      const side = String(wall.side || "").toUpperCase();
      if (price == null || price <= 0 || (side !== "BID" && side !== "ASK")) continue;
      const color = side === "BID" ? "#388f78" : "#b35a6b";
      priceLines.push(priceSeries.createPriceLine({
        price,
        color,
        lineWidth: 1,
        lineStyle: library.LineStyle.Dotted,
        axisLabelVisible: true,
        title: `WALL ${side} ${Number(wall.ratio || 0).toFixed(1)}x`,
      }));
    }
  }

  function setAutoState(enabled) {
    const mode = state.data && (state.data.instance_mode || state.data.mode)
      || state.settings && (state.settings.instance_mode || state.settings.mode) || "PAPER";
    const isLive = String(mode).toUpperCase() === "LIVE";
    for (const toggle of [$("#autoToggle"), $("#paperAutoTabToggle")]) {
      if (!toggle) continue;
      toggle.setAttribute("aria-pressed", String(isLive ? false : enabled));
      toggle.disabled = isLive;
    }
    const title = isLive ? "PAPER AUTO · UNAVAILABLE IN LIVE INSTALL"
      : enabled ? "AUTO-PAPER-TRADE · ON" : "AUTO-PAPER-TRADE";
    const description = isLive
      ? "این نصب LIVE است؛ PAPER از دیتابیس/پروسس جدا استفاده می‌کند"
      : enabled ? "روشن · سیگنال‌های واجدشرایط را خودکار شبیه‌سازی می‌کند" : "خاموش · هیچ پوزیشنی خودکار باز نمی‌شود";
    setText("#autoTitle", title);
    setText("#autoDescription", description);
    setText("#paperAutoTabTitle", title);
    setText("#paperAutoTabDescription", description);
  }

  function renderLiveAuto(data) {
    const mode = data && (data.instance_mode || data.mode)
      || state.settings && (state.settings.instance_mode || state.settings.mode) || "PAPER";
    const isLive = String(mode).toUpperCase() === "LIVE";
    const auto = (data && data.live_auto) || (state.settings && state.settings.live_auto) || {};
    const samples = Number((data && data.brain && data.brain.trained_samples) ?? auto.trained_samples ?? 0);
    const minimum = Number(auto.minimum_trained_samples || 30);
    setText("#liveAutoSamples", String(samples));
    setText("#liveAutoMinSamples", String(minimum));
    const horizon = (data && data.brain && data.brain.horizon_seconds)
      || (state.settings && state.settings.horizon_seconds) || 300;
    setText("#liveAutoHorizon", `${Math.round(Number(horizon))}s`);
    const enabled = Boolean(auto.enabled ?? (data && data.live_auto_enabled));
    const canEnable = Boolean(auto.can_enable);
    const reason = auto.reason || "ابتدا گاردهای LIVE را تکمیل کنید.";
    setText("#liveAutoReadiness", !isLive ? "نصب LIVE جدا لازم است"
      : enabled && auto.order_inflight ? "سفارش جاری · بررسی fill/protection"
        : enabled && !canEnable ? "گارد توقف کرده · خاموش می‌شود"
          : enabled ? "روشن · ارسال خودکار Bitunix"
            : canEnable ? "آماده · خاموش تا opt-in" : reason);
    const readinessCard = $("#liveAutoReadinessCard");
    if (readinessCard) {
      readinessCard.classList.toggle("clear-risk", canEnable && !enabled);
      readinessCard.classList.toggle("active-risk", !canEnable || enabled);
    }
    const settings = auto.auto_order_settings || {};
    setText("#liveAutoSizing", `برای هر ورود: ${fmtMoney(settings.margin_usdt)} USDT مارجین · ${Number(settings.leverage || 1)}× · TP ${Number(settings.tp_pct || 0) === 0 ? "خاموش" : `${Number(settings.tp_pct).toFixed(2)}%`} · SL ${Number(settings.sl_pct || 0).toFixed(2)}% · حداکثر ${Number(settings.max_open_positions || 1)} پوزیشن؛ زیان روزانه حداکثر ${fmtMoney(settings.max_daily_loss_hard_cap_usdt)} USDT.`);
    const toggle = $("#liveAutoToggle");
    if (toggle) {
      toggle.setAttribute("aria-pressed", String(enabled));
      toggle.disabled = !isLive || (!enabled && !canEnable);
    }
    setText("#liveAutoTitle", enabled ? "LIVE AUTO · ON" : "LIVE AUTO · OFF");
    setText("#liveAutoDescription", enabled
      ? auto.order_inflight ? "سفارش جاری در Bitunix در حال تطبیق است؛ تا پایان این مسیر سفارش بعدی ارسال نمی‌شود."
        : "روشن · سیگنال واجدشرایط بعدی می‌تواند سفارش واقعی MARKET ایجاد کند؛ برای توقف همین کلید را بزنید."
      : isLive ? (canEnable ? "آماده است؛ برای شروع تأیید صریح و تایپ عبارت لازم است." : reason)
        : "این کنترل فقط در نصب جداگانه LIVE فعال می‌شود.");
    setText("#liveAutoBadge", !isLive ? "فقط نصب LIVE"
      : enabled && auto.order_inflight ? "سفارش جاری"
        : enabled ? "روشن · فقط این نشست" : canEnable ? "آماده · خاموش" : "خاموش · گارد ناقص");
    const panel = $("#liveAutoPanel");
    if (panel) panel.classList.toggle("live-auto-enabled", enabled);
  }

  function renderSettingsStatus(settings) {
    const dailyPnl = Number(settings.daily_pnl_usdt) || 0;
    const pnlNode = $("#settingsDailyPnl");
    pnlNode.textContent = `${dailyPnl > 0 ? "+" : ""}${fmtMoney(dailyPnl)} USDT`;
    pnlNode.classList.toggle("profit-positive", dailyPnl > 0);
    pnlNode.classList.toggle("profit-negative", dailyPnl < 0);
    const lossLimit = String(settings.instance_mode || settings.mode || "PAPER").toUpperCase() === "LIVE"
      ? settings.live_daily_loss_limit_usdt
      : settings.max_daily_loss_usdt;
    setText("#settingsDailyLimit", `${fmtMoney(lossLimit)} USDT`);
    const active = Boolean(settings.kill_switch_active);
    const card = $("#killSwitchCard");
    card.classList.toggle("active-risk", active);
    card.classList.toggle("clear-risk", !active);
    setText("#settingsKillSwitch", active ? "فعال · ورود جدید مسدود" : "غیرفعال · عادی");
  }

  function renderWatchlist(symbols) {
    const list = Array.isArray(symbols) ? symbols : [];
    const openSymbols = new Set(((state.data && state.data.open_trades) || [])
      .map((trade) => String(trade.symbol || "").toUpperCase()));
    const container = $("#watchlistList");
    if (container) {
      container.innerHTML = list.length
        ? list.map((symbol) => {
          const hasOpenPosition = openSymbols.has(String(symbol).toUpperCase());
          const disabled = list.length <= 1 || hasOpenPosition;
          const title = list.length <= 1
            ? "حداقل یک نماد باید در فهرست بماند"
            : hasOpenPosition ? "نماد پوزیشن باز دارد و قابل حذف نیست" : "حذف از فهرست";
          return `<span class="watchlist-chip"><span>${esc(symbol)}</span><small>PERP</small><button class="watchlist-remove" type="button" data-remove-symbol="${esc(symbol)}" aria-label="حذف ${esc(symbol)}" title="${title}"${disabled ? " disabled" : ""}>×</button></span>`;
        }).join("")
        : '<span class="empty-inline">فهرست نمادی ندارد.</span>';
    }
    setText("#watchlistCount", `${list.length} / 30`);
    const input = $("#addSymbolInput");
    const button = $("#addSymbolButton");
    if (input) input.disabled = list.length >= 30;
    if (button) button.disabled = list.length >= 30;
  }

  function applyOrderDefaults(settings) {
    const isLive = String(settings.instance_mode || settings.mode || "PAPER").toUpperCase() === "LIVE";
    const margin = isLive
      ? Math.min(Number(settings.margin_usdt) || 1, Number(settings.live_max_margin_usdt) || 20, 20)
      : settings.margin_usdt;
    const leverageCap = Math.min(5, Number(settings.live_max_leverage) || 5);
    const leverage = isLive
      ? Math.max(1, Math.min(leverageCap, Math.floor(Number(settings.leverage) || 1)))
      : settings.leverage;
    $("#orderMargin").value = margin;
    $("#orderLeverage").value = leverage;
    $("#orderTp").value = settings.tp_pct;
    $("#orderSl").value = settings.sl_pct;
    updatePreview();
  }

  function fillSettingsForm(settings) {
    const fields = [
      ["settingsMargin", "margin_usdt"], ["settingsLeverage", "leverage"],
      ["settingsTp", "tp_pct"], ["settingsSl", "sl_pct"],
      ["settingsTrailStart", "trail_start_pct"],
      ["settingsExitMode", "exit_mode"],
      ["settingsTrailDistance", "trail_distance_pct"],
      ["settingsBreakEvenLock", "break_even_lock_net_pct"],
      ["settingsLossReductionSec", "loss_reduction_sec"],
      ["settingsLossReductionFactor", "loss_reduction_factor"],
      ["settingsCooldown", "cooldown_sec"],
      ["settingsMinSignalConfidence", "min_signal_confidence_pct"],
      ["settingsDailyLoss", "max_daily_loss_usdt"],
      ["settingsMaxPositions", "max_open_positions"],
      ["settingsMaxHoldMinutes", "max_hold_minutes"],
      ["settingsEntryOrderType", "entry_order_type"],
      ["settingsEntryMakerFee", "entry_maker_fee_pct"],
      ["settingsMinPatternSamples", "min_pattern_samples"],
      ["settingsMinPatternNetReturn", "min_pattern_net_return"],
      ["settingsPatternWinRate", "min_pattern_recent_win_rate_pct"],
      ["settingsPatternWindow", "pattern_recent_window"],
      ["settingsFlowRevI5", "flow_reversal_imbalance_5_threshold"],
      ["settingsFlowRevI20", "flow_reversal_imbalance_20_threshold"],
      ["settingsSpoofBoost", "spoof_trap_confidence_boost_pct"],
      ["settingsSpoofFloodCount", "spoof_trap_event_block_count"],
      ["settingsSpoofFloodWindow", "spoof_trap_event_window_sec"],
      ["settingsPatternBlocklist", "pattern_blocklist"],
      ["settingsVenue", "venue"], ["settingsExecutionVenue", "execution_venue"],
      ["settingsMarginMode", "margin_mode"],
      ["settingsBitunixForceOneWay", "bitunix_force_one_way"],
      ["settingsHlLiveEnabled", "hl_live_enabled"],
      ["settingsHlWsEnabled", "hl_ws_enabled"],
      ["settingsHlWhaleMinNotional", "hl_whale_min_notional"],
      ["settingsB4PaperFree", "b4_paper_free_learning"],
      ["settingsAlertBitunix", "alert_sound_bitunix"],
      ["settingsAlertHyperliquid", "alert_sound_hyperliquid"],
      ["settingsLiveMargin", "live_max_margin_usdt"],
      ["settingsLiveLeverage", "live_max_leverage"],
      ["settingsLiveDailyLoss", "live_max_daily_loss_usdt"],
      ["settingsV2Enabled", "v2_enabled"], ["settingsV2MinConf", "v2_min_confidence_pct"],
      ["settingsV2Cooldown", "v2_cooldown_sec"], ["settingsV2MaxDaily", "v2_max_daily_trades"],
      ["settingsV2MaxOpen", "v2_max_open_positions"],
      ["settingsV2ArmedCriteria", "v2_armed_min_criteria"],
      ["settingsV2Slope", "v2_imbalance_slope_min"], ["settingsV2Oi", "v2_oi_abs_pct_min"],
      ["settingsV2ArmedWindow", "v2_armed_window_sec"],
      ["settingsV2ConfirmWindow", "v2_confirm_window_sec"],
      ["settingsV2RR", "v2_rr_ratio"],
      ["settingsV2WhaleEnabled", "v2_whale_enabled"],
      ["settingsV2WhaleAddresses", "v2_whale_addresses"],
      ["settingsEnsembleMode", "ensemble_mode"],
      ["settingsEnsW1", "ensemble_v1_weight"], ["settingsEnsW2", "ensemble_v2_weight"],
      ["settingsEnsMinConf", "ensemble_min_confidence_pct"],
      ["settingsEnsCooldown", "ensemble_cooldown_sec"],
      ["settingsBrainCEnabled", "brain_c_enabled"], ["settingsBrainCSymbols", "brain_c_symbols"],
      ["settingsBrainCPoll", "brain_c_poll_sec"], ["settingsBrainCStale", "brain_c_stale_sec"],
      ["settingsBrainCSync", "brain_c_sync_window_sec"], ["settingsBrainCConfirmWindow", "brain_c_confirm_window_sec"],
      ["settingsBrainCConfirmScore", "brain_c_confirm_min_score"], ["settingsBrainCPartialScore", "brain_c_partial_min_score"],
      ["settingsBrainCWallRatio", "brain_c_wall_ratio"], ["settingsBrainCWS", "brain_c_ws_enabled"],
      ["settingsStopHuntMove", "stop_hunt_fast_move_pct"], ["settingsSpoofPenalty", "spoof_score_penalty"],
      ["settingsWallMinAge", "wall_min_age_sec"],
      ["settingsBCWPrice", "brain_c_w_price_move"], ["settingsBCWVolume", "brain_c_w_volume"],
      ["settingsBCWImbalance", "brain_c_w_imbalance"], ["settingsBCWMarkMid", "brain_c_w_mark_mid"],
      ["settingsBCWBasis", "brain_c_w_basis"], ["settingsBCWFunding", "brain_c_w_funding"],
      ["settingsBCWOI", "brain_c_w_oi"], ["settingsBCGroupCap", "brain_c_group_cap"],
      ["settingsBCPriceFull", "brain_c_price_move_full_pct"], ["settingsBCMarkMidSanity", "brain_c_mark_mid_sanity_pct"],
      ["settingsBCBasisSanity", "brain_c_basis_sanity_pct"], ["settingsBCAdxTrend", "brain_c_regime_adx_trend"],
      ["settingsBCAtrVol", "brain_c_regime_atr_vol_pct"], ["settingsBCBbVol", "brain_c_regime_bb_vol_pct"],
      ["settingsBCSpreadThin", "brain_c_regime_spread_thin_pct"],
    ];
    for (const [id, key] of fields) {
      const input = $(`#${id}`);
      if (input && settings[key] != null) input.value = settings[key];
    }
    $("#settingsAutoEnabled").checked = Boolean(settings.auto_enabled_persist);
    const rulesInput = $("#settingsSymbolRules");
    if (rulesInput) {
      const rules = settings.symbol_rules;
      rulesInput.value = (rules && Object.keys(rules).length)
        ? JSON.stringify(rules, null, 2)
        : "{}";
    }
    renderWatchlist(settings.watchlist || []);
    renderSettingsStatus(settings);
    setAutoState(Boolean(settings.auto_enabled));
    renderLiveAuto(settings);
    if (state.data) renderExecution(state.data);
  }

  async function loadSettings(applyDefaults = false) {
    try {
      const settings = await api("/api/settings");
      state.settings = settings;
      fillSettingsForm(settings);
      if (applyDefaults) applyOrderDefaults(settings);
      setText("#settingsSaveStatus", settings.kill_switch_active
        ? "Kill-Switch فعال است؛ AUTO و ورودهای جدید تا بازنشانی روزانه متوقف‌اند."
        : "تنظیمات از SQLite بارگذاری شدند.");
      return settings;
    } catch (error) {
      toast(`خطا در بارگذاری تنظیمات: ${error.message}`, true);
      return null;
    }
  }

  function updatePreview() {
    const symbol = $("#orderSymbol").value;
    const snapshot = state.data && state.data.snapshots ? state.data.snapshots[symbol] : null;
    const isLive = String(state.data && (state.data.instance_mode || state.data.mode) || "PAPER").toUpperCase() === "LIVE";
    const venue = String($("#settingsExecutionVenue")?.value || (state.settings && state.settings.execution_venue) || "paper").toLowerCase();
    const executionQuote = state.executionPrices[`${venue}:${symbol}`] || null;
    const quoteAge = executionQuote ? Date.now() / 1000 - Number(executionQuote.ts || 0) : Infinity;
    const executionPrice = executionQuote && quoteAge >= 0 && quoteAge <= 10
      ? numeric(executionQuote.price)
      : null;
    const price = isLive
      ? (venue === "bitunix" ? executionPrice : null)
      : snapshot ? numeric(snapshot.mark_price || snapshot.mid) : null;
    const side = $("#orderSide").value;
    const tpPct = numeric($("#orderTp").value) || 0;
    const slPct = numeric($("#orderSl").value) || 0;
    const margin = numeric($("#orderMargin").value) || 0;
    const leverage = numeric($("#orderLeverage").value) || 1;
    setText("#previewEntry", price == null ? "—" : fmtPrice(price));
    if (price == null) {
      setText("#previewTp", "—"); setText("#previewSl", "—");
    } else {
      const isLong = side === "LONG";
      setText("#previewTp", tpPct === 0 ? "بدون سقف" : fmtPrice(price * (isLong ? 1 + tpPct / 100 : 1 - tpPct / 100)));
      setText("#previewSl", fmtPrice(price * (isLong ? 1 - slPct / 100 : 1 + slPct / 100)));
    }
    setText("#previewNotional", `${fmtMoney(margin * leverage)} USDT`);
  }

  async function loadForensics() {
    try {
      const response = await api("/api/forensics?limit=100");
      const trades = response.trades || [];
      setText("#forensicCount", String(trades.filter((trade) => trade.status === "OPEN").length));
      const list = $("#forensicList");
      if (!trades.length) {
        list.innerHTML = '<div class="empty-panel">هنوز معامله‌ای برای بررسی ثبت نشده است.</div>';
        return;
      }
      list.innerHTML = trades.map((trade) => {
        const isOpen = trade.status === "OPEN";
        const pnl = Number(isOpen ? trade.unrealized_pnl : trade.realized_pnl) || 0;
        const flowExitPct = trade.flow_exit_pnl_pct == null ? null : numeric(trade.flow_exit_pnl_pct);
        const realizedReturnPct = trade.realized_pnl_pct == null ? null : numeric(trade.realized_pnl_pct);
        const snapshot = trade.snapshot || {};
        const prediction = snapshot.prediction || {};
        const entryBook = snapshot.book_levels || {};
        const statusClass = isOpen ? "" : "closed";
        return `<article class="forensic-card">
          <div class="forensic-card-head"><div class="forensic-title"><strong>#${Number(trade.id)} · ${esc(trade.symbol)} <span class="side-chip ${trade.side === "LONG" ? "long" : "short"}">${esc(trade.side)}</span></strong><small>${fmtTime(trade.opened_at)} · ${esc(trade.mode)}</small></div><span class="trade-status ${statusClass}">${isOpen ? "OPEN" : esc(trade.close_reason || "CLOSED")}</span></div>
          <div class="forensic-stats">
            <div><span>ENTRY</span><b>${fmtPrice(trade.entry_price)}</b></div><div><span>${isOpen ? "LAST" : "REALIZED EXIT"}</span><b>${fmtPrice(isOpen || trade.realized_price == null ? trade.current_price : trade.realized_price)}</b></div><div><span>TP / SL</span><b>${trade.tp_enabled === false ? "بدون سقف" : fmtPrice(trade.tp_price)} / ${fmtPrice(trade.sl_price)}</b></div><div><span>MARGIN · LEV</span><b>${fmtMoney(trade.margin_usdt)} · ${Number(trade.leverage).toFixed(0)}×</b></div><div><span>${isOpen ? "UNREALIZED" : "REALIZED"} P&amp;L</span><b class="${pnl > 0 ? "profit-positive" : pnl < 0 ? "profit-negative" : ""}">${pnl > 0 ? "+" : ""}${fmtMoney(pnl)} USDT</b></div><div><span>FLOW SHADOW EXIT</span><b>${flowExitPct == null ? (trade.trail_activated_at == null ? "پس از فعال‌شدن trailing" : "در انتظار چرخش جریان") : `${fmtPct(flowExitPct, 3)} · ${fmtPrice(trade.flow_exit_price)}`}</b></div><div><span>REALIZED NET RETURN</span><b>${realizedReturnPct == null ? "—" : fmtPct(realizedReturnPct, 3)}</b></div><div><span>MODEL / PATTERN</span><b>${prediction.prob_up == null ? esc(trade.pattern_key || "MANUAL") : `${(Number(prediction.prob_up) * 100).toFixed(1)}% · ${esc(trade.pattern_key || "")}`}</b></div>
          </div>
          <details><summary>مشاهده Snapshot کامل ورود · ${Object.keys(entryBook).length ? `${(entryBook.bids || []).length} bid / ${(entryBook.asks || []).length} ask levels` : "book unavailable"}</summary><pre>${esc(JSON.stringify(snapshot, null, 2))}</pre></details>
        </article>`;
      }).join("");
    } catch (error) { toast(`خطا در بارگذاری فورنزیک: ${error.message}`, true); }
  }

  function renderPatterns(patterns) {
    const blockedCount = patterns.filter((pattern) => pattern.is_blocked).length;
    setText("#patternCount", String(patterns.length));
    setText("#blockedCount", String(blockedCount));
    const body = $("#patternsBody");
    if (!patterns.length) {
      body.innerHTML = '<tr><td colspan="11" class="table-empty">هنوز الگویی از مدل ثبت نشده است؛ پس از صدور و ارزیابی سیگنال‌ها نمایش داده می‌شود.</td></tr>';
      return;
    }
    const sortMode = $("#patternSort")?.value || "samples_seen_desc";
    const [sortKey, directionName] = sortMode === "pattern_key_asc"
      ? ["pattern_key", "asc"]
      : sortMode.split(/_(?=[^_]+$)/);
    const direction = directionName === "asc" ? 1 : -1;
    const sorted = patterns.slice().sort((left, right) => {
      if (sortKey === "pattern_key") return String(left.pattern_key || "").localeCompare(String(right.pattern_key || "")) * direction;
      const leftValue = left[sortKey] == null ? null : numeric(left[sortKey]);
      const rightValue = right[sortKey] == null ? null : numeric(right[sortKey]);
      if (leftValue == null) return rightValue == null ? 0 : 1;
      if (rightValue == null) return -1;
      return (leftValue - rightValue) * direction;
    });
    body.innerHTML = sorted.map((pattern) => {
      const rate = pattern.win_rate == null ? null : Number(pattern.win_rate);
      const rateClass = rate == null ? "" : rate < 0.5 ? "low" : "";
      const netReturn = pattern.net_return_mean == null ? null : numeric(pattern.net_return_mean);
      const netClass = netReturn == null ? "" : netReturn > 0 ? "profit-positive" : netReturn < 0 ? "profit-negative" : "";
      const flowExitMean = pattern.flow_exit_mean == null ? null : numeric(pattern.flow_exit_mean);
      const flowExitClass = flowExitMean == null ? "" : flowExitMean > 0 ? "profit-positive" : flowExitMean < 0 ? "profit-negative" : "";
      const lastSide = pattern.last_side || "—";
      return `<tr>
        <td><span class="pattern-key">${esc(pattern.pattern_key)}</span></td>
        <td><span class="side-chip ${lastSide === "LONG" ? "long" : lastSide === "SHORT" ? "short" : ""}">${esc(lastSide)}</span></td>
        <td>${Number(pattern.occurrences || 0)}</td>
        <td>${Number(pattern.samples_seen || 0)}</td>
        <td>${Number(pattern.wins || 0)} برد / ${Number(pattern.losses || 0)} باخت</td>
        <td class="win-rate ${rateClass}">${rate == null ? "در انتظار" : `${(rate * 100).toFixed(2)}%`}</td>
        <td class="${netClass}">${netReturn == null ? "در انتظار" : fmtPct(netReturn, 3)}</td>
        <td>${Number(pattern.flow_exit_samples || 0)}</td>
        <td class="${flowExitClass}">${flowExitMean == null ? "در انتظار برگشت" : fmtPct(flowExitMean, 3)}</td>
        <td>${fmtTime(pattern.last_seen)}</td>
        <td><button class="block-pattern ${pattern.is_blocked ? "blocked" : ""}" type="button" data-pattern="${esc(pattern.pattern_key)}" data-blocked="${pattern.is_blocked ? "true" : "false"}">${pattern.is_blocked ? "رفع مسدودی" : "مسدودکردن"}</button></td>
      </tr>`;
    }).join("");
  }

  async function loadPatterns() {
    try {
      const response = await api("/api/patterns");
      state.patterns = response.patterns || [];
      renderPatterns(state.patterns);
    } catch (error) { toast(`خطا در بارگذاری الگوها: ${error.message}`, true); }
  }

  function activateView(viewId) {
    $$(".view").forEach((view) => view.classList.toggle("hidden", view.id !== viewId));
    $$(".nav-button").forEach((button) => button.classList.toggle("active", button.dataset.view === viewId));
    if (viewId === "forensicsView") loadForensics();
    if (viewId === "patternsView") loadPatterns();
    if (viewId === "settingsView") loadSettings(false);
    if (viewId === "autoView") renderLiveAuto(state.data || state.settings || {});
    if (viewId === "overviewView") renderChart(state.ticks, (state.data && state.data.open_trades) || [], (state.data && state.data.recent_signals) || [], state.symbol, state.data && state.data.snapshots ? state.data.snapshots[state.symbol] : null);
  }

  function bindEvents() {
    $("#marketTabs").addEventListener("click", (event) => {
      const button = event.target.closest(".market-tab");
      if (!button) return;
      state.symbol = button.dataset.symbol;
      syncWatchlist(state.data && state.data.symbols ? state.data.symbols : [state.symbol]);
      updatePreview();
      refresh();
    });

    $$(".nav-button").forEach((button) => button.addEventListener("click", () => activateView(button.dataset.view)));
    $$("[data-refresh]").forEach((button) => button.addEventListener("click", () => {
      if (button.dataset.refresh === "forensics") loadForensics(); else loadPatterns();
    }));

    $("#refreshButton").addEventListener("click", refresh);
    $("#reloadSettingsButton").addEventListener("click", () => loadSettings(false));
    $("#settingsExecutionVenue").addEventListener("change", () => {
      if (state.data) renderExecution(state.data);
      updatePreview();
      refresh();
    });
    $("#refreshExecutionPriceButton").addEventListener("click", async () => {
      const venue = $("#settingsExecutionVenue").value;
      if (venue === "paper") return;
      try {
        const quote = await api(
          `/api/market-price?venue=${encodeURIComponent(venue)}&symbol=${encodeURIComponent(state.symbol)}`
        );
        state.executionPrices[`${venue}:${state.symbol}`] = quote;
        delete state.executionPriceErrors[`${venue}:${state.symbol}`];
        if (state.data) renderExecution(state.data);
        updatePreview();
        toast(`${venue.toUpperCase()} public price refreshed.`);
      } catch (error) {
        state.executionPriceErrors[`${venue}:${state.symbol}`] = error.message;
        if (state.data) renderExecution(state.data);
        updatePreview();
        toast(error.message, true);
      }
    });
    $("#balanceTestButton").addEventListener("click", async () => {
      const venue = $("#settingsExecutionVenue").value;
      try {
        const result = await api("/api/exchange/test", {
          method: "POST", body: JSON.stringify({ venue }),
        });
        toast(`Read-only ${result.venue.toUpperCase()} balance check succeeded.`);
        const latest = await loadSettings(false);
        if (latest && state.data) state.data.execution_status = latest.execution_status;
        await refresh();
      } catch (error) { toast(error.message, true); }
    });
    $("#armLiveButton").addEventListener("click", async () => {
      const venue = $("#settingsExecutionVenue").value;
      const status = (state.data && state.data.execution_status)
        || (state.settings && state.settings.execution_status) || {};
      const enabled = !Boolean(status.armed);
      if (enabled && !window.confirm(
        "Arm manual Bitunix LIVE only? This does not open a position. It will reconcile open positions and pending orders and may synchronize native TP/SL."
      )) return;
      try {
        await api("/api/live/arm", {
          method: "POST", body: JSON.stringify({ venue, enabled }),
        });
        toast(enabled ? "Bitunix LIVE is armed for explicit manual entries only." : "Bitunix LIVE disarmed.");
        const latest = await loadSettings(false);
        if (latest && state.data) state.data.execution_status = latest.execution_status;
        await refresh();
      } catch (error) { toast(error.message, true); }
    });
    $("#watchlistList").addEventListener("click", async (event) => {
      const button = event.target.closest("[data-remove-symbol]");
      if (!button || button.disabled) return;
      const symbol = String(button.dataset.removeSymbol || "").toUpperCase();
      if (!window.confirm(
        `نماد ${symbol} از فهرست بازار حذف شود؟ تاریخچه و معاملات بسته‌شده پاک نمی‌شوند.`
      )) return;
      button.disabled = true;
      try {
        const result = await api("/api/watchlist/remove", {
          method: "POST", body: JSON.stringify({ symbol }),
        });
        const symbols = result.symbols || [];
        state.symbol = symbols.includes(state.symbol) ? state.symbol : symbols[0];
        if (state.data) state.data.symbols = symbols;
        renderWatchlist(symbols);
        toast(`${symbol} از فهرست بازار حذف شد؛ تاریخچه حفظ شد.`);
        await loadSettings(false);
        await refresh();
      } catch (error) {
        toast(`حذف ${symbol} ناموفق بود: ${error.message}`, true);
      } finally {
        button.disabled = false;
      }
    });
    $("#addSymbolButton").addEventListener("click", async () => {
      const input = $("#addSymbolInput");
      const button = $("#addSymbolButton");
      const symbol = String(input.value || "").trim().toUpperCase();
      if (!/^[A-Z0-9:_-]{1,32}$/.test(symbol)) {
        toast("نماد معتبر وارد کنید؛ مانند DOGE.", true);
        return;
      }
      button.disabled = true;
      try {
        const result = await api("/api/watchlist", {
          method: "POST", body: JSON.stringify({ symbol }),
        });
        state.symbol = symbol;
        input.value = "";
        renderWatchlist(result.symbols || []);
        toast(`${symbol} به فهرست Hyperliquid اضافه شد.`);
        await loadSettings(false);
        await refresh();
      } catch (error) {
        toast(`افزودن ${symbol} ناموفق بود: ${error.message}`, true);
      } finally {
        const watchlist = (state.settings && state.settings.watchlist) || [];
        button.disabled = watchlist.length >= 30;
      }
    });

    // ==== محافظ نهایی خطای 0.08 (درخواست کاربر) ====
    // حتی اگر HTML کش‌شدهٔ قدیمی step="0.005" داشته باشد، اینجا همه گام‌ها آزاد می‌شوند؛
    // اعتبارسنجی واقعی با بازه‌ها سمت سرور انجام می‌شود (0.001 تا 1.0 برای شیب imbalance).
    document.querySelectorAll('input[type="number"]').forEach((input) => {
      input.step = "any";
      input.setCustomValidity("");
    });

    $("#settingsForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("#saveSettingsButton");
      button.disabled = true;
      setText("#settingsSaveStatus", "در حال اعتبارسنجی و ذخیره در SQLite…");
      let symbolRules;
      try {
        symbolRules = JSON.parse($("#settingsSymbolRules").value.trim() || "{}");
      } catch (error) {
        setText("#settingsSaveStatus", "");
        toast("قوانین نمادها باید JSON معتبر باشد؛ مثال را از فیلد راهنما کپی کنید.", true);
        button.disabled = false;
        return;
      }
      const settings = {
        margin_usdt: Number($("#settingsMargin").value),
        leverage: Number($("#settingsLeverage").value),
        tp_pct: Number($("#settingsTp").value),
        sl_pct: Number($("#settingsSl").value),
        trail_start_pct: Number($("#settingsTrailStart").value),
        exit_mode: $("#settingsExitMode").value,
        trail_distance_pct: Number($("#settingsTrailDistance").value),
        break_even_lock_net_pct: Number($("#settingsBreakEvenLock").value),
        loss_reduction_sec: Number($("#settingsLossReductionSec").value),
        loss_reduction_factor: Number($("#settingsLossReductionFactor").value),
        cooldown_sec: Number($("#settingsCooldown").value),
        min_signal_confidence_pct: Number($("#settingsMinSignalConfidence").value),
        max_daily_loss_usdt: Number($("#settingsDailyLoss").value),
        max_open_positions: Number($("#settingsMaxPositions").value),
        max_hold_minutes: Number($("#settingsMaxHoldMinutes").value),
        entry_order_type: $("#settingsEntryOrderType").value,
        entry_maker_fee_pct: Number($("#settingsEntryMakerFee").value),
        min_pattern_samples: Number($("#settingsMinPatternSamples").value),
        min_pattern_net_return: Number($("#settingsMinPatternNetReturn").value),
        min_pattern_recent_win_rate_pct: Number($("#settingsPatternWinRate").value),
        pattern_recent_window: Number($("#settingsPatternWindow").value),
        flow_reversal_imbalance_5_threshold: Number($("#settingsFlowRevI5").value),
        flow_reversal_imbalance_20_threshold: Number($("#settingsFlowRevI20").value),
        spoof_trap_confidence_boost_pct: Number($("#settingsSpoofBoost").value),
        spoof_trap_event_block_count: Number($("#settingsSpoofFloodCount").value),
        spoof_trap_event_window_sec: Number($("#settingsSpoofFloodWindow").value),
        pattern_blocklist: $("#settingsPatternBlocklist").value.trim(),
        symbol_rules: symbolRules,
        venue: $("#settingsVenue").value,
        execution_venue: $("#settingsExecutionVenue").value,
        margin_mode: $("#settingsMarginMode").value,
        bitunix_force_one_way: Number($("#settingsBitunixForceOneWay")?.value ?? 1),
        hl_live_enabled: Number($("#settingsHlLiveEnabled")?.value ?? 0),
        hl_ws_enabled: Number($("#settingsHlWsEnabled")?.value ?? 1),
        hl_whale_min_notional: Number($("#settingsHlWhaleMinNotional")?.value ?? 50000),
        b4_paper_free_learning: Number($("#settingsB4PaperFree")?.value ?? 1),
        alert_sound_bitunix: Number($("#settingsAlertBitunix")?.value ?? 0),
        alert_sound_hyperliquid: Number($("#settingsAlertHyperliquid")?.value ?? 0),
        live_max_margin_usdt: Number($("#settingsLiveMargin").value),
        live_max_leverage: Number($("#settingsLiveLeverage").value),
        live_max_daily_loss_usdt: Number($("#settingsLiveDailyLoss").value),
        auto_enabled_persist: $("#settingsAutoEnabled").checked,
        v2_enabled: Number($("#settingsV2Enabled").value),
        v2_min_confidence_pct: Number($("#settingsV2MinConf").value),
        v2_cooldown_sec: Number($("#settingsV2Cooldown").value),
        v2_max_daily_trades: Number($("#settingsV2MaxDaily").value),
        v2_max_open_positions: Number($("#settingsV2MaxOpen").value),
        v2_armed_min_criteria: Number($("#settingsV2ArmedCriteria").value),
        v2_imbalance_slope_min: Number($("#settingsV2Slope").value),
        v2_oi_abs_pct_min: Number($("#settingsV2Oi").value),
        v2_armed_window_sec: Number($("#settingsV2ArmedWindow").value),
        v2_confirm_window_sec: Number($("#settingsV2ConfirmWindow").value),
        v2_rr_ratio: Number($("#settingsV2RR").value),
        v2_whale_enabled: Number($("#settingsV2WhaleEnabled").value),
        v2_whale_addresses: $("#settingsV2WhaleAddresses").value.trim() || "[]",
        ensemble_mode: $("#settingsEnsembleMode").value,
        ensemble_v1_weight: Number($("#settingsEnsW1").value),
        ensemble_v2_weight: Number($("#settingsEnsW2").value),
        ensemble_min_confidence_pct: Number($("#settingsEnsMinConf").value),
        ensemble_cooldown_sec: Number($("#settingsEnsCooldown").value),
        brain_c_enabled: Number($("#settingsBrainCEnabled").value),
        brain_c_symbols: $("#settingsBrainCSymbols").value.trim() || "BTC,ETH,SOL",
        brain_c_poll_sec: Number($("#settingsBrainCPoll").value),
        brain_c_stale_sec: Number($("#settingsBrainCStale").value),
        brain_c_sync_window_sec: Number($("#settingsBrainCSync").value),
        brain_c_confirm_window_sec: Number($("#settingsBrainCConfirmWindow").value),
        brain_c_confirm_min_score: Number($("#settingsBrainCConfirmScore").value),
        brain_c_partial_min_score: Number($("#settingsBrainCPartialScore").value),
        brain_c_wall_ratio: Number($("#settingsBrainCWallRatio").value),
        brain_c_ws_enabled: Number($("#settingsBrainCWS").value),
        stop_hunt_fast_move_pct: Number($("#settingsStopHuntMove").value),
        spoof_score_penalty: Number($("#settingsSpoofPenalty").value),
        wall_min_age_sec: Number($("#settingsWallMinAge").value),
        brain_c_w_price_move: Number($("#settingsBCWPrice").value),
        brain_c_w_volume: Number($("#settingsBCWVolume").value),
        brain_c_w_imbalance: Number($("#settingsBCWImbalance").value),
        brain_c_w_mark_mid: Number($("#settingsBCWMarkMid").value),
        brain_c_w_basis: Number($("#settingsBCWBasis").value),
        brain_c_w_funding: Number($("#settingsBCWFunding").value),
        brain_c_w_oi: Number($("#settingsBCWOI").value),
        brain_c_group_cap: Number($("#settingsBCGroupCap").value),
        brain_c_price_move_full_pct: Number($("#settingsBCPriceFull").value),
        brain_c_mark_mid_sanity_pct: Number($("#settingsBCMarkMidSanity").value),
        brain_c_basis_sanity_pct: Number($("#settingsBCBasisSanity").value),
        brain_c_regime_adx_trend: Number($("#settingsBCAdxTrend").value),
        brain_c_regime_atr_vol_pct: Number($("#settingsBCAtrVol").value),
        brain_c_regime_bb_vol_pct: Number($("#settingsBCBbVol").value),
        brain_c_regime_spread_thin_pct: Number($("#settingsBCSpreadThin").value),
      };
      try {
        const result = await api("/api/settings", { method: "POST", body: JSON.stringify(settings) });
        state.settings = result.settings;
        fillSettingsForm(result.settings);
        if (state.data) state.data.execution_status = result.settings.execution_status;
        applyOrderDefaults(result.settings);
        const isLiveInstall = String(result.settings.instance_mode || result.settings.mode || "PAPER").toUpperCase() === "LIVE";
        setText("#settingsSaveStatus", isLiveInstall
          ? "ذخیره شد؛ در صورت تغییر تنظیمات LIVE، balance test و تسلیح دوباره لازم است."
          : "ذخیره شد؛ تنظیمات PAPER بلافاصله اعمال شدند.");
        toast(isLiveInstall
          ? "تنظیمات ذخیره شدند؛ وضعیت LIVE را دوباره بررسی و در صورت نیاز re-arm کنید."
          : "تنظیمات ذخیره و اعمال شدند.");
        await refresh();
      } catch (error) {
        setText("#settingsSaveStatus", error.message);
        toast(error.message, true);
      } finally { button.disabled = false; }
    });

    const togglePaperAuto = async (button) => {
      const enabled = button.getAttribute("aria-pressed") !== "true";
      try {
        await api("/api/auto", { method: "POST", body: JSON.stringify({ enabled }) });
        setAutoState(enabled);
        if (state.settings) {
          state.settings.auto_enabled = enabled;
          state.settings.auto_enabled_persist = enabled;
          $("#settingsAutoEnabled").checked = enabled;
        }
        if (state.data) state.data.auto_enabled = enabled;
        toast(enabled ? "اتوترید کاغذی روشن شد." : "اتوترید کاغذی خاموش شد.");
        refresh();
      } catch (error) { toast(error.message, true); }
    };
    $("#autoToggle").addEventListener("click", (event) => togglePaperAuto(event.currentTarget));
    $("#paperAutoTabToggle").addEventListener("click", (event) => togglePaperAuto(event.currentTarget));

    $("#liveAutoToggle").addEventListener("click", async () => {
      const enabled = $("#liveAutoToggle").getAttribute("aria-pressed") !== "true";
      let confirmation = null;
      if (enabled) {
        const sizing = (state.data && state.data.live_auto && state.data.live_auto.auto_order_settings)
          || (state.settings && state.settings.live_auto && state.settings.live_auto.auto_order_settings) || {};
        if (!window.confirm(
          `This enables REAL automatic Bitunix Futures market orders with no per-order confirmation.\n\n` +
          `Per order: ${fmtMoney(sizing.margin_usdt)} USDT margin × ${Number(sizing.leverage || 1)}x. ` +
          `Daily loss cap: ${fmtMoney(sizing.max_daily_loss_hard_cap_usdt)} USDT.\n` +
          `Open positions will not be closed when AUTO is switched off.\n\nContinue only if you understand the live financial risk.`
        )) return;
        confirmation = window.prompt('Type exactly ENABLE LIVE AUTO to confirm:');
        if (confirmation !== "ENABLE LIVE AUTO") {
          toast("فعال‌سازی لغو شد؛ عبارت تأیید با مقدار لازم یکسان نبود.", true);
          return;
        }
      }
      const button = $("#liveAutoToggle");
      button.disabled = true;
      try {
        const result = await api("/api/live/auto", {
          method: "POST", body: JSON.stringify({ enabled, confirmation }),
        });
        if (state.data) {
          state.data.live_auto = result.live_auto;
          state.data.live_auto_enabled = result.live_auto.enabled;
        }
        renderLiveAuto(state.data || { live_auto: result.live_auto, mode: "LIVE" });
        toast(enabled
          ? "LIVE AUTO روشن شد؛ واجدشرایط‌شدن سیگنال بعدی می‌تواند سفارش واقعی بفرستد."
          : "LIVE AUTO خاموش شد؛ پوزیشن‌های باز خودکار بسته نشدند.");
        await refresh();
      } catch (error) {
        toast(error.message, true);
        await loadSettings(false);
        await refresh();
      } finally {
        if (state.data) renderLiveAuto(state.data);
      }
    });

    $$(".side-button").forEach((button) => button.addEventListener("click", () => {
      const side = button.dataset.side;
      $("#orderSide").value = side;
      $$(".side-button").forEach((item) => {
        item.classList.remove("selected-long", "selected-short");
        if (item === button) item.classList.add(side === "LONG" ? "selected-long" : "selected-short");
      });
      updatePreview();
    }));

    ["#orderSymbol", "#orderMargin", "#orderLeverage", "#orderTp", "#orderSl"].forEach((selector) => {
      $(selector).addEventListener("input", updatePreview);
      $(selector).addEventListener("change", updatePreview);
    });

    $("#manualForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const isLive = String(state.data && (state.data.instance_mode || state.data.mode) || "PAPER").toUpperCase() === "LIVE";
      const venue = String($("#settingsExecutionVenue").value).toLowerCase();
      const mode = isLive ? "LIVE" : "PAPER";
      if (isLive && venue !== "bitunix") {
        toast("LIVE entry is available only on Bitunix Futures; LBank is read-only.", true);
        return;
      }
      if (isLive && !$("#confirmLive").checked) {
        toast("برای سفارش واقعی، checkbox تأیید دستی را علامت بزنید.", true);
        return;
      }
      const order = {
        symbol: $("#orderSymbol").value,
        side: $("#orderSide").value,
        margin_usdt: Number($("#orderMargin").value),
        leverage: Number($("#orderLeverage").value),
        tp_pct: Number($("#orderTp").value),
        sl_pct: Number($("#orderSl").value),
        mode,
      };
      if (isLive) {
        const confirmation = [
          "SEND A REAL BITUNIX FUTURES MARKET ORDER?",
          `${order.symbol} ${order.side}`,
          `Margin: ${fmtMoney(order.margin_usdt)} USDT · Leverage: ${order.leverage}x`,
          `Notional: ${fmtMoney(order.margin_usdt * order.leverage)} USDT`,
          `TP: ${order.tp_pct === 0 ? "off" : `${order.tp_pct}%`} · SL: ${order.sl_pct}%`,
          "The exchange can fill immediately; slippage or gaps can exceed the estimated stop risk.",
        ].join("\n");
        if (!window.confirm(confirmation)) return;
        order.confirm_live = true;
      }
      const button = $("#manualSubmitButton");
      button.disabled = true;
      try {
        const result = await api("/api/trades", { method: "POST", body: JSON.stringify(order) });
        toast(isLive
          ? `Bitunix LIVE order #${result.trade.id} filled · ${result.trade.symbol} ${result.trade.side}`
          : `سفارش کاغذی #${result.trade.id} باز شد · ${result.trade.symbol} ${result.trade.side}`);
        $("#confirmLive").checked = false;
        if (isLive) {
          const freshSettings = await loadSettings(false);
          if (freshSettings && state.data) state.data.execution_status = freshSettings.execution_status;
        }
        await refresh();
      } catch (error) { toast(error.message, true); }
      finally {
        if (state.data) renderExecution(state.data);
        else button.disabled = false;
      }
    });

    $("#positionsBody").addEventListener("click", async (event) => {
      const button = event.target.closest("[data-close-trade]");
      if (!button) return;
      try {
        const result = await api(`/api/trades/${Number(button.dataset.closeTrade)}/close`, { method: "POST", body: "{}" });
        toast(`پوزیشن بسته شد · P&L ${fmtMoney(result.trade.realized_pnl)} USDT`);
        await refresh();
      } catch (error) { toast(error.message, true); }
    });

    $("#closeAllButton").addEventListener("click", async () => {
      if (!state.data || !(state.data.open_trades || []).length) return;
      const isLive = String(state.data.instance_mode || state.data.mode || "PAPER").toUpperCase() === "LIVE";
      const message = isLive
        ? "Close all tracked Bitunix LIVE positions? Each close uses its exact stored positionId."
        : "تمام پوزیشن‌های کاغذی باز بسته شوند؟";
      if (!window.confirm(message)) return;
      try {
        const result = await api("/api/close-all", { method: "POST", body: "{}" });
        toast(`${(result.closed || []).length} پوزیشن بسته شد.`);
        await refresh();
      } catch (error) { toast(error.message, true); }
    });

    $("#patternSort").addEventListener("change", () => renderPatterns(state.patterns || []));
    $("#shutdownProjectButton").addEventListener("click", async () => {
      if (!window.confirm(
        "Stop the entire HyperFlow server, market polling, local LIVE monitor, and dashboard? The browser tab will remain open but will no longer receive updates."
      )) return;
      const isLive = String(state.data && (state.data.instance_mode || state.data.mode) || "PAPER").toUpperCase() === "LIVE";
      const liveOpen = isLive && ((state.data && state.data.open_trades) || []).some(
        (trade) => String(trade.mode || "").toUpperCase() === "LIVE" && trade.status === "OPEN"
      );
      const executionStatus = (state.data && state.data.execution_status) || {};
      const needsLiveReview = isLive && (liveOpen || executionStatus.reconciliation_required);
      let confirmLivePositions = false;
      if (needsLiveReview) {
        confirmLivePositions = window.confirm(
          "A LIVE position or unresolved exchange reconciliation exists. The app will not close it; local monitoring stops. Inspect Bitunix and verify native TP/SL before confirming full shutdown."
        );
        if (!confirmLivePositions) return;
      }
      const button = $("#shutdownProjectButton");
      button.disabled = true;
      state.serverStopping = true;
      setServerOffline(true);
      setText("#connectionLabel", "سرور در حال خاموش‌شدن است…");
      try {
        await api("/api/shutdown", {
          method: "POST",
          body: JSON.stringify({
            confirm_shutdown: true,
            confirm_live_positions: confirmLivePositions,
          }),
        });
        setServerOffline(true);
        setText("#connectionLabel", "سرور خاموش شد · برای شروع فرمان ترمینال را اجرا کنید");
        toast("سرور و داشبورد خاموش شدند. برای اجرای دوباره فرمان ترمینال را وارد کنید.");
      } catch (error) {
        state.serverStopping = false;
        setServerOffline(false);
        button.disabled = false;
        toast(error.message, true);
        refresh();
      }
    });

    $("#patternsBody").addEventListener("click", async (event) => {
      const button = event.target.closest("[data-pattern]");
      if (!button) return;
      const nextBlocked = button.dataset.blocked !== "true";
      try {
        await api("/api/patterns/block", { method: "POST", body: JSON.stringify({ pattern_key: button.dataset.pattern, blocked: nextBlocked, reason: nextBlocked ? "Manually blocked from dashboard" : "" }) });
        toast(nextBlocked ? "الگو برای اتوترید مسدود شد." : "مسدودی الگو برداشته شد.");
        await loadPatterns();
      } catch (error) { toast(error.message, true); }
    });

    window.addEventListener("resize", () => {
      if (state.data) renderChart(state.ticks, state.data.open_trades || [], state.data.recent_signals || [], state.symbol, state.data.snapshots ? state.data.snapshots[state.symbol] : null);
    });
  }

  // Brains JSON export: the count field decides how many recent trades the
  // downloaded review file includes.
  const brainsCountInput = $("#brainsExportCount");
  const brainsExportLink = $("#brainsExportLink");
  if (brainsCountInput && brainsExportLink) {
    const syncBrainsExportLink = () => {
      const count = Math.max(1, Math.min(5000, Number(brainsCountInput.value) || 100));
      brainsExportLink.href = `/api/brains/export?count=${count}`;
    };
    brainsCountInput.addEventListener("input", syncBrainsExportLink);
    syncBrainsExportLink();
  }

  // ---- Web Audio API Beep + Per-Venue Alerts + HL Standby Status ----
  let _lastAlertId = 0;
  function playAlertBeep(venue) {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      const ctx = new AudioCtx();
      const now = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      if (venue === "hyperliquid") {
        osc.frequency.setValueAtTime(660, now);
        osc.frequency.exponentialRampToValueAtTime(990, now + 0.18);
      } else {
        osc.frequency.setValueAtTime(880, now);
        osc.frequency.setValueAtTime(880, now + 0.12);
      }
      gain.gain.setValueAtTime(0.001, now);
      gain.gain.exponentialRampToValueAtTime(0.18, now + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.28);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + 0.3);
    } catch (_e) { /* browser may block audio before user gesture */ }
  }

  function showBrowserNotification(ev) {
    try {
      if (typeof Notification !== "undefined" && Notification.permission === "granted") {
        new Notification(`[${String(ev.venue || "").toUpperCase()}] ${ev.title || ""}`, {
          body: ev.message || "",
        });
      }
    } catch (_e) { /* ignore */ }
  }

  async function pollAlerts() {
    try {
      const data = await api(`/api/alerts?since=${_lastAlertId}`);
      const tgBadge = $("#telegramStatusBadge");
      if (tgBadge) tgBadge.textContent = data.telegram_configured ? "Telegram: READY" : "Telegram: env";
      const rows = Array.isArray(data.alerts) ? data.alerts : [];
      for (const ev of rows) {
        if (ev.id > _lastAlertId) _lastAlertId = ev.id;
        playAlertBeep(ev.venue);
        showBrowserNotification(ev);
        if (typeof showToast === "function") showToast(`${ev.title || ""} — ${ev.message || ""}`);
      }
    } catch (error) {
      reportPollingError("alerts", error);
    }
  }

  async function refreshHlStatus() {
    try {
      const data = await api("/api/hl/status");
      const live = data.hl_live || {};
      const ws = data.hl_ws || {};
      const badge = $("#hlLiveBadge");
      if (badge) {
        badge.textContent = live.ready_for_live
          ? "READY"
          : live.ui_enabled ? "ON · ENV/SIGNER PENDING" : "OFF · STANDBY";
      }
      if ($("#hlWalletStatus")) $("#hlWalletStatus").textContent = live.wallet_configured ? (live.wallet_masked || "CONFIGURED") : "NOT SET";
      if ($("#hlKeyStatus")) $("#hlKeyStatus").textContent = live.private_key_configured ? "CONFIGURED" : "NOT SET";
      if ($("#hlSignerStatus")) $("#hlSignerStatus").textContent = live.signer_available ? "Available" : "eth_account missing";
      if ($("#hlWsStatus")) $("#hlWsStatus").textContent = ws.connected ? `ONLINE (${ws.messages_received || 0})` : (ws.last_error ? "RETRYING" : "OFFLINE");
    } catch (error) {
      reportPollingError("Hyperliquid status", error);
    }
  }

  async function triggerTestAlert(venue) {
    playAlertBeep(venue);
    if (typeof Notification !== "undefined" && Notification.permission === "default") {
      try { await Notification.requestPermission(); } catch (_e) { /* ignore */ }
    }
    try {
      await api("/api/alerts/test", {
        method: "POST",
        body: JSON.stringify({ venue }),
      });
    } catch (error) {
      reportPollingError(`test alert ${venue}`, error);
    }
  }

  const testBxBtn = $("#testBitunixAlertBtn");
  if (testBxBtn) testBxBtn.addEventListener("click", () => triggerTestAlert("bitunix"));
  const testHlBtn = $("#testHlAlertBtn");
  if (testHlBtn) testHlBtn.addEventListener("click", () => triggerTestAlert("hyperliquid"));

  bindEvents();
  refresh();
  loadSettings(true);
  refreshHlStatus();
  pollAlerts();
  setInterval(refresh, 2500);
  setInterval(pollAlerts, 2500);
  setInterval(refreshHlStatus, 5000);
  setInterval(() => {
    if (state.data && state.data.connection) renderConnection(state.data.connection);
  }, 500);
})();

/* پوسته سه‌حالته (سیاه/شیری/خاکستری): setTheme در theme-boot.js — CSP-safe */
