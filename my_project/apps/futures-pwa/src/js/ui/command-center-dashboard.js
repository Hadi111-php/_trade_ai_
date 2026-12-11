import { CommandCenterClient } from '../services/command-center-client.js';

const $ = selector => document.querySelector(selector);
const esc = value => String(value ?? '—').replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[char]));
const num = (value, digits = 4) => Number.isFinite(Number(value))
  ? Number(value).toLocaleString(undefined, { maximumFractionDigits: digits }) : '—';
const timeText = value => {
  const date = new Date(Number(value));
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString();
};

export class CommandCenterDashboard {
  constructor() {
    this.client = new CommandCenterClient();
    this.status = null;
    this.payload = { signals: [], positions: [], trades: [], feature_names: [] };
    this.patterns = null;
    this.chartData = null;
    this.timers = [];
    this.lastFeedUpdate = 0;
    this.refreshing = false;
    this.chart = null;
    this.candleSeries = null;
    this.markerController = null;
    this.priceLines = [];
    this.chartResizeObserver = null;
    this.chartAvailable = false;
    this.didFitChart = false;
    this._initChart();
  }

  _initChart() {
    const host = $('#ccChart');
    const lib = globalThis.LightweightCharts;
    if (!host || !lib?.createChart) {
      $('#ccChartFallback')?.classList.remove('hidden');
      return;
    }
    try {
      this.chart = lib.createChart(host, {
        autoSize: true,
        layout: { background: { type: lib.ColorType?.Solid || 'solid', color: '#081321' },
          textColor: '#b8c7d9', fontFamily: 'Inter, Tahoma, sans-serif' },
        grid: { vertLines: { color: '#18283b' }, horzLines: { color: '#18283b' } },
        rightPriceScale: { borderColor: '#26384e', scaleMargins: { top: 0.12, bottom: 0.2 } },
        timeScale: { borderColor: '#26384e', timeVisible: true, secondsVisible: false,
          rightOffset: 4, barSpacing: 9 },
        crosshair: { mode: lib.CrosshairMode?.Normal || 0 },
        localization: { locale: document.documentElement.lang || 'en' }
      });
      const seriesOptions = {
        upColor: '#10b981', downColor: '#f43f5e', borderVisible: false,
        wickUpColor: '#10b981', wickDownColor: '#f43f5e',
        priceLineVisible: true, lastValueVisible: true
      };
      this.candleSeries = lib.CandlestickSeries && this.chart.addSeries
        ? this.chart.addSeries(lib.CandlestickSeries, seriesOptions)
        : this.chart.addCandlestickSeries(seriesOptions);
      this.chartAvailable = true;
      this.chartResizeObserver = new ResizeObserver(entries => {
        const width = Math.floor(entries[0]?.contentRect.width || host.clientWidth);
        if (width > 0) this.chart?.applyOptions({ width });
      });
      this.chartResizeObserver.observe(host);
    } catch (error) {
      console.warn('Lightweight Charts unavailable:', error);
      $('#ccChartFallback')?.classList.remove('hidden');
    }
  }

  bind() {
    const baseInput = $('#ccApiBase');
    if (baseInput) baseInput.value = this.client.base;
    $('#ccConnectBtn')?.addEventListener('click', () => {
      try {
        this.client.setBase(baseInput.value);
        this._setError('');
        void this.refreshAll();
      } catch (error) {
        this._setError(error.message);
      }
    });
    $('#ccAutoToggle')?.addEventListener('click', () => void this.toggleAutoTrade());
    $('#ccChartRefresh')?.addEventListener('click', () => void this.refreshChart());
    $('#ccHistoryLimit')?.addEventListener('change', () => void this.refreshHistory());
    $('#patternRun')?.addEventListener('click', () => void this.runPatternAnalysis());
    $('#patternFilterToggle')?.addEventListener('click', () => void this.togglePatternFilter());
    $('#ccManualOrderForm')?.addEventListener('submit', event => void this.submitManualOrder(event));
    $('#ccOrderSymbol')?.addEventListener('change', event => void this.switchSymbol(event.target.value));
    $('#ccChartSymbol')?.addEventListener('change', event => void this.switchSymbol(event.target.value));
    $('#ccTimeframeSelect')?.addEventListener('change', event => void this.switchTimeframe(event.target.value));
    $('#ccManualOrderForm')?.querySelectorAll('[name="tp_pct"], [name="sl_pct"]')
      .forEach(input => input.addEventListener('input', () => this.updatePricePreview()));
    $('#ccManualOrderForm')?.querySelectorAll('[data-mode]')
      .forEach(button => button.addEventListener('click', () => this.setOrderMode(button.dataset.mode)));
    $('#ccCloseAll')?.addEventListener('click', () => void this.closeAllPositions());
    $('#ccOpenRows')?.addEventListener('click', event => void this.onPositionAction(event));
    $('#ccHistoryRows')?.addEventListener('click', event => this.onHistoryClick(event));
    $('#ccModalClose')?.addEventListener('click', () => $('#ccForensicsDialog')?.close());
    $('#ccForensicsDialog')?.addEventListener('click', event => {
      if (event.target === $('#ccForensicsDialog')) $('#ccForensicsDialog').close();
    });
    this.timers.push(setInterval(() => void this.refreshStatus(), 2000));
    this.timers.push(setInterval(() => this.paintHeartbeatAge(), 500));
    this.timers.push(setInterval(() => {
      if (this.isActive()) void this.refreshHistory();
    }, 5000));
    this.timers.push(setInterval(() => {
      if (this.isActive()) void this.refreshChart();
    }, 5000));
    this.timers.push(setInterval(() => {
      if ($('#patterns')?.classList.contains('active')) void this.refreshPatterns();
    }, 30000));
    void this.refreshAll();
  }

  isActive() { return $('#commandCenter')?.classList.contains('active'); }

  onTabChange(tabName) {
    if (tabName === 'commandCenter') void this.refreshAll();
    if (tabName === 'patterns') void this.refreshPatterns();
  }

  async refreshAll() {
    await Promise.allSettled([this.refreshStatus(), this.refreshHistory(), this.refreshChart(),
      this.refreshPatterns()]);
  }

  async refreshPatterns() {
    try {
      this.patterns = await this.client.patterns();
      this._renderPatterns();
      $('#patternMinerError')?.classList.add('hidden');
    } catch (error) {
      const box = $('#patternMinerError');
      if (box) { box.textContent = `دریافت تحلیل الگوها ناموفق بود: ${error.message}`; box.classList.remove('hidden'); }
    }
  }

  async runPatternAnalysis() {
    const button = $('#patternRun');
    const csvPath = $('#patternCsvPath')?.value.trim() || '';
    if (button) button.disabled = true;
    try {
      this.patterns = await this.client.runPatternAnalysis(csvPath);
      this._renderPatterns();
      $('#patternMinerError')?.classList.add('hidden');
    } catch (error) {
      const box = $('#patternMinerError');
      if (box) { box.textContent = `تحلیل اجرا نشد: ${error.message}`; box.classList.remove('hidden'); }
    } finally { if (button) button.disabled = false; }
  }

  async togglePatternFilter() {
    const enabled = Boolean(this.patterns?.filter_enabled);
    if (!enabled && !confirm('الگوهای زیان‌ده با حداقل نمونهٔ کافی، فقط برای سیگنال خودکار Adaptive ML مسدود شوند؟ این کار سفارش دستی یا پوزیشن باز را تغییر نمی‌دهد.')) return;
    const button = $('#patternFilterToggle');
    if (button) button.disabled = true;
    try {
      await this.client.setPatternFilter(!enabled);
      this.patterns = await this.client.patterns();
      this._renderPatterns();
      const error = $('#patternMinerError');
      if (error) { error.textContent = enabled ? 'فیلتر هوشمند غیرفعال شد.' : 'فیلتر الگوهای زیان‌ده برای سیگنال‌های جدید Adaptive ML فعال شد.'; error.classList.remove('hidden'); }
    } catch (error) {
      const box = $('#patternMinerError');
      if (box) { box.textContent = `اعمال فیلتر انجام نشد: ${error.message}`; box.classList.remove('hidden'); }
    } finally { if (button) button.disabled = false; }
  }

  _renderPatterns() {
    const data = this.patterns;
    if (!data) return;
    const rowsMarkup = (rows, label) => !rows?.length
      ? `<tr><td colspan="5" class="cc-empty">${esc(label)}</td></tr>`
      : rows.map(row => `<tr><td class="pattern-key">${esc(row.pattern || row.key)}</td><td>${num(row.samples, 0)}</td><td>${num((Number(row.win_rate) || 0) * 100, 1)}%</td><td class="${Number(row.avg_net_bps) >= 0 ? 'pnl-positive' : 'pnl-negative'}">${num(row.avg_net_bps, 2)}</td><td>${row.profit_factor == null ? (Number(row.avg_net_bps) > 0 ? '∞' : '—') : num(row.profit_factor, 2)}</td></tr>`).join('');
    $('#patternWinnerRows').innerHTML = rowsMarkup(data.winners, 'هنوز الگوی سودده با حداقل نمونه پیدا نشده است.');
    $('#patternTrapRows').innerHTML = rowsMarkup(data.traps, 'هنوز تلهٔ زیان‌ده با حداقل نمونه پیدا نشده است.');
    const compareMarkup = (rows, key) => !rows?.length
      ? '<tr><td colspan="5" class="cc-empty">دادهٔ بسته‌شده کافی نیست.</td></tr>'
      : rows.map(row => `<tr><td>${esc(row[key])}</td><td>${num(row.samples, 0)}</td><td>${num((Number(row.win_rate) || 0) * 100, 1)}%</td><td>${num(row.avg_net_bps, 2)}</td><td>${row.profit_factor == null ? (Number(row.avg_net_bps) > 0 ? '∞' : '—') : num(row.profit_factor, 2)}</td></tr>`).join('');
    $('#patternTimeframeRows').innerHTML = compareMarkup(data.timeframe_comparison, 'timeframe');
    $('#patternSourceRows').innerHTML = compareMarkup(data.source_comparison, 'source');
    $('#patternClosedCount').textContent = num(data.closed_trades || data.proxy_samples || 0, 0) + (data.mining_source === 'csv_proxy' ? ' · CSV proxy' : '');
    const risk = data.risk_recommendation || {};
    $('#patternMedianAtr').textContent = risk.median_atr_pct == null ? '—' : `${num(risk.median_atr_pct, 3)}%`;
    $('#patternTpRange').textContent = risk.tp_pct_range ? `${num(risk.tp_pct_range[0], 3)}–${num(risk.tp_pct_range[1], 3)}%` : '—';
    $('#patternSlRange').textContent = risk.sl_pct_range ? `${num(risk.sl_pct_range[0], 3)}–${num(risk.sl_pct_range[1], 3)}%` : '—';
    $('#patternMinerMeta').textContent = `${data.mining_source === 'csv_proxy' ? `CSV proxy · ${data.csv_file || ''}` : 'SQLite معاملات بسته‌شده'} · حداقل ${num(data.minimum_samples, 0)} نمونه · ${timeText(data.generated_at_ms)}`;
    $('#patternMinerNotice').textContent = data.notice || 'نتایج پژوهشی هستند و تنظیمات ریسک را خودکار تغییر نمی‌دهند.';
    const filterButton = $('#patternFilterToggle');
    filterButton.textContent = data.filter_enabled
      ? `غیرفعال‌کردن فیلتر (${data.blocked_patterns?.length || 0})`
      : 'اعمال فیلتر هوشمند';
    filterButton.disabled = data.mining_source === 'csv_proxy' && !data.filter_enabled;
  }

  async refreshStatus() {
    try {
      this.status = await this.client.status();
      const update = Number(this.status.feed_last_update_ms);
      this.lastFeedUpdate = Number.isFinite(update) && update > 0 ? update : 0;
      this._renderStatus();
      this.paintHeartbeatAge();
      this._setError('');
      $('#ccPanelUpdated').textContent = `آخرین پاسخ موتور: ${new Date().toLocaleTimeString()}`;
    } catch (error) {
      this._setError(`اتصال به Command Center ناموفق است: ${error.message}`);
      this.paintHeartbeatAge();
    }
  }

  _renderStatus() {
    if (!this.status) return;
    $('#ccHeaderBalance').textContent = `${num(this.status.balance, 2)} USDT`;
    const pnl = Number(this.status.pnl_open) || 0;
    const pnlEl = $('#ccHeaderPnl');
    pnlEl.textContent = `${pnl > 0 ? '+' : ''}${num(pnl, 3)} USDT`;
    pnlEl.classList.toggle('pnl-positive', pnl > 0);
    pnlEl.classList.toggle('pnl-negative', pnl < 0);
    $('#ccHeaderFunding').textContent = num(this.status.funding_rate, 7);
    $('#ccHeaderImbalance').textContent = num(this.status.ob_imbalance_10, 4);
    $('#ccHeaderTicks').textContent = num(this.status.ticks, 0);
    const auto = $('#ccAutoToggle');
    auto.disabled = false;
    auto.dataset.enabled = String(Boolean(this.status.auto_trade));
    auto.textContent = `AUTO-TRADE: ${this.status.auto_trade ? 'ON' : 'OFF'}`;
    auto.classList.toggle('is-on', Boolean(this.status.auto_trade));
    auto.classList.toggle('is-off', !this.status.auto_trade);
    for (const selector of ['#ccOrderSymbol', '#ccChartSymbol']) {
      const symbolSelect = $(selector);
      if (symbolSelect && document.activeElement !== symbolSelect) {
        symbolSelect.value = this.status.symbol || 'BTCUSDT';
      }
    }
    const timeframeSelect = $('#ccTimeframeSelect');
    if (timeframeSelect && document.activeElement !== timeframeSelect) {
      timeframeSelect.value = this.status.timeframe || '15m';
    }
    const liveButtons = document.querySelectorAll('.cc-mode-button[data-mode="LIVE"]');
    liveButtons.forEach(button => {
      button.disabled = !this.status.live_trading_unlocked;
      button.textContent = this.status.live_trading_unlocked ? 'LIVE (واقعی)' : 'LIVE (واقعی · قفل)';
    });
    $('#ccLiveLockLabel').textContent = this.status.live_trading_unlocked
      ? 'LIVE adapter فعال' : '🔒 LIVE قفل است';
    this.updatePricePreview();
    this._renderModelsOverview(this.status.models_overview);
  }

  _renderModelsOverview(overview = {}) {
    const rows = overview.models || [];
    const voteClass = vote => vote === 'LONG' ? 'is-long' : vote === 'SHORT' ? 'is-short' : 'is-neutral';
    $('#ccModelVoteRows').innerHTML = rows.length ? rows.map(model =>
      `<tr><td>${esc(model.name || model.id)}</td><td><span class="cc-model-vote ${voteClass(model.vote)}">${esc(model.vote)}</span></td><td>${num(model.confidence_pct, 1)}%</td><td>${esc(model.reason || '—')}</td></tr>`
    ).join('') : '<tr><td colspan="4" class="cc-empty">هنوز کندل کافی برای رأی‌گیری دریافت نشده است.</td></tr>';
    $('#ccModelsRegime').textContent = `رژیم: ${overview.regime || '—'}`;
    $('#ccModelsMeta').textContent = overview.bar_ts
      ? `${overview.timeframe || this.status?.timeframe || '—'} · آخرین کندل بسته: ${timeText(overview.bar_ts)}`
      : 'منتظر آخرین کندل بسته‌شده…';
    const weights = overview.top_weights || [];
    $('#ccTopWeights').innerHTML = weights.length ? weights.map(row =>
      `<li><span>${esc(row.feature)}</span><b class="${row.weight >= 0 ? 'is-long' : 'is-short'}">${row.weight > 0 ? '+' : ''}${num(row.weight, 4)}</b><small>${esc(row.impact)}</small></li>`
    ).join('') : '<li class="cc-empty">وزن‌های معنادار در این رژیم هنوز آموزش‌ندیده‌اند.</li>';
  }

  paintHeartbeatAge() {
    const section = $('#commandHeartbeat');
    if (!section) return;
    const age = this.lastFeedUpdate ? Math.max(0, Date.now() - this.lastFeedUpdate) : Infinity;
    const healthy = Boolean(this.status?.feed_connected) && age <= 5000;
    section.classList.toggle('is-live', healthy);
    section.classList.toggle('is-stale', !healthy);
    $('#ccHeartbeatLabel').textContent = healthy ? 'LIVE / RUNNING' : 'STALE / OFFLINE';
    const ageText = Number.isFinite(age) ? `${(age / 1000).toFixed(1)}s از آخرین تیک` : 'هنوز تیکی از موتور دریافت نشده';
    const feedError = !healthy && this.status?.feed_error ? ` • ${this.status.feed_error}` : '';
    $('#ccHeartbeatAge').textContent = healthy ? ageText : `${ageText} • هشدار: بیش از ۵ ثانیه${feedError}`;
    $('#ccHeartbeatDot').classList.toggle('is-pulsing', healthy);
  }

  async toggleAutoTrade() {
    const button = $('#ccAutoToggle');
    if (!this.status) return;
    button.disabled = true;
    try {
      await this.client.setAutoTrade(!this.status.auto_trade);
      await this.refreshStatus();
      $('#ccOrderFeedback').textContent = `AUTO-TRADE اکنون ${this.status?.auto_trade ? 'روشن' : 'خاموش'} است.`;
    } catch (error) {
      this._setError(`تغییر AUTO-TRADE انجام نشد: ${error.message}`);
    } finally {
      button.disabled = false;
    }
  }

  async switchSymbol(symbol) {
    const selects = [$('#ccOrderSymbol'), $('#ccChartSymbol')].filter(Boolean);
    selects.forEach(select => { select.disabled = true; });
    try {
      await this.client.setSymbol(symbol);
      this.status = null;
      this.lastFeedUpdate = 0;
      $('#ccOrderFeedback').textContent = `نماد موتور به ${symbol} تغییر کرد؛ منتظر اولین تیک زنده…`;
      await this.refreshAll();
    } catch (error) {
      this._setError(`تغییر نماد انجام نشد: ${error.message}`);
      if (this.status?.symbol) selects.forEach(select => { select.value = this.status.symbol; });
    } finally {
      selects.forEach(select => { select.disabled = false; });
    }
  }

  async switchTimeframe(timeframe) {
    const select = $('#ccTimeframeSelect');
    if (!select) return;
    select.disabled = true;
    try {
      const result = await this.client.setTimeframe(timeframe);
      if (this.status) this.status.timeframe = result.timeframe;
      this.lastFeedUpdate = 0;
      $('#ccChartMeta').textContent = `${this.status?.symbol || 'BTCUSDT'} · ${timeframe} · در انتظار کندل بسته‌شده…`;
      $('#ccOrderFeedback').textContent = `تایم‌فریم موتور به ${timeframe} تغییر کرد و در تنظیمات محلی ذخیره شد.`;
      await this.refreshAll();
    } catch (error) {
      this._setError(`تغییر تایم‌فریم انجام نشد: ${error.message}`);
      select.value = this.status?.timeframe || '15m';
    } finally {
      select.disabled = false;
    }
  }

  setOrderMode(mode) {
    const hidden = $('#ccManualOrderForm [name="mode"]');
    if (mode === 'LIVE' && !this.status?.live_trading_unlocked) {
      $('#ccLiveLockLabel').textContent = '🔒 LIVE قفل است؛ سفارش ارسال نشد';
      return;
    }
    hidden.value = mode;
    document.querySelectorAll('.cc-mode-button').forEach(button =>
      button.classList.toggle('active', button.dataset.mode === mode));
  }

  updatePricePreview() {
    const price = Number(this.status?.price);
    const form = $('#ccManualOrderForm');
    const tpPct = Number(form?.elements.tp_pct?.value) || 0;
    const slPct = Number(form?.elements.sl_pct?.value) || 0;
    $('#ccPreviewMark').textContent = Number.isFinite(price) ? num(price, 8) : 'منتظر تیک…';
    $('#ccPreviewTp').textContent = Number.isFinite(price) ? num(price * (1 + tpPct / 100), 8) : '—';
    $('#ccPreviewSl').textContent = Number.isFinite(price) ? num(price * (1 - slPct / 100), 8) : '—';
    $('#ccPreviewTpShort').textContent = Number.isFinite(price) ? num(price * (1 - tpPct / 100), 8) : '—';
    $('#ccPreviewSlShort').textContent = Number.isFinite(price) ? num(price * (1 + slPct / 100), 8) : '—';
  }

  async closeAllPositions() {
    if (!confirm('تمام پوزیشن‌های باز PAPER با قیمت مارک فعلی بسته شوند؟')) return;
    const button = $('#ccCloseAll');
    button.disabled = true;
    try {
      const result = await this.client.closeAll();
      $('#ccOrderFeedback').textContent = `${result.count} پوزیشن بسته شد.`;
      await this.refreshAll();
    } catch (error) {
      this._setError(`CLOSE ALL انجام نشد: ${error.message}`);
    } finally {
      button.disabled = false;
    }
  }

  async submitManualOrder(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const orderSide = event.submitter?.dataset.side || form.elements.side.value;
    this.updatePricePreview();
    const formData = new FormData(form);
    const order = Object.fromEntries(formData.entries());
    order.side = orderSide;
    for (const key of ['size_usdt', 'leverage', 'tp_pct', 'sl_pct']) order[key] = Number(order[key]);
    const feedback = $('#ccOrderFeedback');
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    feedback.textContent = 'در حال ارسال سفارش Paper…';
    try {
      const result = await this.client.manualOrder(order);
      feedback.textContent = `سفارش ${result.position.side} با شناسه ${result.position.signal_id} ثبت شد.`;
      await this.refreshAll();
    } catch (error) {
      feedback.textContent = `سفارش ثبت نشد: ${error.message}`;
    } finally {
      submit.disabled = false;
    }
  }

  async refreshHistory() {
    if (this.refreshing) return;
    this.refreshing = true;
    try {
      const limit = Number($('#ccHistoryLimit')?.value) || 100;
      this.payload = await this.client.signals(limit);
      this._renderPositions();
      this._renderHistory();
    } catch (error) {
      if (this.isActive()) this._setError(`دریافت تاریخچه ناموفق بود: ${error.message}`);
    } finally {
      this.refreshing = false;
    }
  }

  _renderPositions() {
    const tbody = $('#ccOpenRows');
    const positions = this.payload.positions || [];
    if (!positions.length) {
      tbody.innerHTML = '<tr><td colspan="9" class="cc-empty">پوزیشن بازی وجود ندارد.</td></tr>';
      return;
    }
    tbody.innerHTML = positions.map(position => {
      const pnl = Number(position.pnl_unrealized) || 0;
      return `<tr class="cc-clickable-row" data-open-forensic="${esc(position.signal_id)}">
        <td>${esc(position.symbol)}</td><td>${esc(position.source)} / ${esc(position.mode)}</td>
        <td><span class="cc-side ${position.side === 'LONG' ? 'long' : 'short'}">${esc(position.side)}</span></td>
        <td>${num(position.entry_price)} / ${num(position.mark_price)}</td><td>${num(position.tp_price)}</td>
        <td>${num(position.stop_price)}${position.trailing_stop ? ' <small>(trail)</small>' : ''}</td>
        <td>${position.trailing_stop ? 'ON' : '—'}</td>
        <td class="${pnl >= 0 ? 'pnl-positive' : 'pnl-negative'}">${pnl > 0 ? '+' : ''}${num(pnl, 4)}</td>
        <td><button class="danger small cc-close-position" data-close-id="${esc(position.signal_id)}" type="button">Close</button></td>
      </tr>`;
    }).join('');
  }

  _renderHistory() {
    const tbody = $('#ccHistoryRows');
    const events = [];
    (this.payload.signals || []).forEach(signal => events.push({ kind: 'SIGNAL', row: signal }));
    (this.payload.trades || []).forEach(trade => events.push({ kind: 'TRADE', row: trade }));
    events.sort((a, b) => Number(b.row.ts || b.row.updated_ts || 0) - Number(a.row.ts || a.row.updated_ts || 0));
    this.payload._eventCache = new Map();
    if (!events.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="cc-empty">هنوز سیگنال یا معامله‌ای ثبت نشده است.</td></tr>';
      return;
    }
    tbody.innerHTML = events.map((event, index) => {
      const row = event.row;
      const forensic = event.kind === 'TRADE' ? row.forensics : row;
      const context = forensic?.market_context || {};
      const regime = forensic?.regime || context.regime || forensic?.indicators?.regime || '—';
      const pattern = forensic?.pattern || context.pattern || '—';
      const pnl = Number(row.pnl_realized);
      const state = event.kind === 'SIGNAL' ? row.status : `${row.status} · ${Number.isFinite(pnl) ? num(pnl, 4) + ' USDT' : ''}`;
      const time = event.kind === 'SIGNAL' ? row.ts : (row.updated_ts || row.ts);
      const side = event.kind === 'SIGNAL' ? row.side : row.side;
      this.payload._eventCache.set(String(index), { kind: event.kind, row, forensic });
      return `<tr class="cc-clickable-row" data-event-index="${index}" tabindex="0" role="button" aria-label="نمایش جزئیات ${esc(event.kind)} ${esc(row.symbol)}">
        <td>${esc(timeText(time))}</td><td><span class="cc-kind ${event.kind.toLowerCase()}">${event.kind === 'SIGNAL' ? 'سیگنال' : 'معامله'}</span></td>
        <td>${esc(row.symbol)}</td><td>${esc(row.source)}</td>
        <td><span class="cc-side ${side === 'LONG' ? 'long' : 'short'}">${esc(side)}</span></td>
        <td>${num(event.kind === 'SIGNAL' ? row.price : row.entry_price)}</td>
        <td>${esc(regime)} / ${esc(pattern)}</td><td>${esc(state)}</td>
      </tr>`;
    }).join('');
  }

  async onPositionAction(event) {
    const closeButton = event.target.closest('[data-close-id]');
    if (closeButton) {
      event.stopPropagation();
      const signalId = closeButton.dataset.closeId;
      if (!confirm(`پوزیشن ${signalId} در قیمت جاری بسته شود؟`)) return;
      closeButton.disabled = true;
      try {
        await this.client.closePosition(signalId);
        await this.refreshAll();
      } catch (error) {
        this._setError(`بستن پوزیشن ناموفق بود: ${error.message}`);
        closeButton.disabled = false;
      }
      return;
    }
    const row = event.target.closest('[data-open-forensic]');
    if (row) this._openPositionDetails(row.dataset.openForensic);
  }

  onHistoryClick(event) {
    const row = event.target.closest('[data-event-index]');
    if (!row) return;
    this._showDetails(this.payload._eventCache?.get(row.dataset.eventIndex));
  }

  _openPositionDetails(signalId) {
    const position = (this.payload.positions || []).find(item => item.signal_id === signalId);
    if (position) this._showDetails({ kind: 'POSITION', row: position, forensic: position.forensics });
  }

  _showDetails(event) {
    if (!event) return;
    const { kind, row } = event;
    const forensic = event.forensic || row.forensics || row;
    const market = forensic.market_context || {};
    const indicators = forensic.indicators || {};
    const book = forensic.orderbook || {};
    const weights = forensic.model_weights || {};
    const details = forensic.details || {};
    const featureNames = this.payload.feature_names || [];
    const featureRows = Object.entries(weights).flatMap(([regime, vector]) => {
      if (!Array.isArray(vector)) return [[regime, JSON.stringify(vector)]];
      return vector.map((value, index) => [`${regime} · ${featureNames[index] || `feature_${index}`}`, value]);
    });
    $('#ccModalTitle').textContent = `${kind === 'TRADE' ? 'معامله' : kind === 'POSITION' ? 'پوزیشن باز' : 'سیگنال'} · ${row.symbol || forensic.symbol || ''}`;
    const sections = [
      ['مشخصات رخداد', [
        ['شناسه', forensic.signal_id || row.signal_id], ['زمان', timeText(forensic.ts || row.ts)],
        ['نماد', forensic.symbol || row.symbol], ['منبع / حالت', `${forensic.source || row.source || '—'} / ${row.mode || '—'}`],
        ['جهت', forensic.side || row.side], ['قیمت snapshot', forensic.price ?? row.entry_price],
        ['دلیل', forensic.reason || details.reason], ['وضعیت', row.status || forensic.status],
        ['PnL نهایی', row.pnl_realized], ['قیمت خروج / دلیل', `${row.exit_price ?? '—'} / ${row.exit_reason || '—'}`]
      ]],
      ['رژیم و الگوی بازار', [
        ['رژیم بازار', forensic.regime || market.regime || indicators.regime],
        ['الگوی ثبت‌شده', forensic.pattern || market.pattern],
        ['زمان رکورد بازار', market.ts], ['قیمت کندل', market.close],
        ['Imbalance', book.ob_imbalance_5 ?? market.imbalance, book.ob_imbalance_10 ?? market.imbalance],
        ['Funding rate', book.funding_rate ?? market.funding], ['OI change %', book.oi_change_pct ?? market.oi_change]
      ]],
      ['وضعیت Orderbook در لحظه سیگنال', Object.entries(book)],
      ['تمام اندیکاتورها', Object.entries(indicators)],
      ['وزن‌های Adaptive ML بر اساس رژیم / فیچر', featureRows],
      ['جزئیات تکمیلی', Object.entries(details)],
      ['Snapshot خام بازار ذخیره‌شده', Object.entries(market).filter(([key]) => key !== 'indicators_json')]
    ];
    $('#ccModalBody').innerHTML = sections.map(([title, rows]) => {
      const validRows = rows.filter(row => Array.isArray(row) && row.length >= 2);
      if (!validRows.length) return '';
      return `<section class="cc-detail-section"><h3>${esc(title)}</h3><dl>${validRows.map(([key, value, extra]) =>
        `<div><dt>${esc(key)}</dt><dd>${esc(Array.isArray(value) || (value && typeof value === 'object') ? JSON.stringify(value) : value)}${extra !== undefined ? ` <span class="muted">/ ${esc(extra)}</span>` : ''}</dd></div>`
      ).join('')}</dl></section>`;
    }).join('') + `<details class="cc-raw-json"><summary>نمایش JSON کامل رخداد</summary><pre>${esc(JSON.stringify({ event: row, forensic }, null, 2))}</pre></details>`;
    const dialog = $('#ccForensicsDialog');
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
  }

  async refreshChart() {
    if (!this.chartAvailable || !this.isActive()) return;
    const symbol = this.status?.symbol || $('#ccOrderSymbol')?.value || 'BTCUSDT';
    try {
      const timeframe = this.status?.timeframe || $('#ccTimeframeSelect')?.value || '15m';
      const data = await this.client.chart(symbol, 500, timeframe);
      this.chartData = data;
      this._renderChart();
      $('#ccChartMeta').textContent = `${symbol} · ${data.timeframe || this.status?.timeframe || '15m'} · ${data.candles?.length || 0} کندل · feed ${this.status?.feed_connected ? 'متصل' : 'قطع'}`;
    } catch (error) {
      if (this.isActive()) this._setError(`دریافت کندل‌ها ناموفق بود: ${error.message}`);
    }
  }

  _renderChart() {
    const data = this.chartData;
    if (!this.candleSeries || !data) return;
    const candles = (data.candles || []).map(candle => ({
      time: Math.floor(Number(candle.ts) / 1000),
      open: Number(candle.open), high: Number(candle.high),
      low: Number(candle.low), close: Number(candle.close)
    })).filter(candle => Number.isFinite(candle.time) &&
      [candle.open, candle.high, candle.low, candle.close].every(Number.isFinite))
      .sort((a, b) => a.time - b.time);
    const unique = candles.filter((candle, index) => index === 0 || candle.time > candles[index - 1].time);
    this.candleSeries.setData(unique);
    for (const line of this.priceLines) this.candleSeries.removePriceLine(line);
    this.priceLines = [];
    const openPositions = (data.positions || []).filter(position => position.status === 'OPEN');
    for (const position of openPositions) {
      if (position.symbol !== data.symbol) continue;
      this._priceLine(position.entry_price, '#60a5fa', `ENTRY ${position.side}`);
      this._priceLine(position.tp_price, '#22c55e', 'TAKE PROFIT');
      this._priceLine(position.stop_price, '#ef4444', position.trailing_stop ? 'TRAILING SL' : 'STOP LOSS');
    }
    const markers = [];
    const timeAt = timestamp => {
      const target = Math.floor(Number(timestamp) / 1000);
      let match = unique[0]?.time;
      for (const candle of unique) {
        if (candle.time > target) break;
        match = candle.time;
      }
      return match;
    };
    for (const signal of data.signals || []) {
      const time = timeAt(signal.ts);
      if (time === undefined) continue;
      const long = signal.side === 'LONG';
      const label = long ? 'BUY' : 'SELL';
      const source = signal.source === 'AUTO' ? 'AI' : 'MAN';
      markers.push({ time, position: long ? 'belowBar' : 'aboveBar',
        color: long ? '#22c55e' : '#ef4444', shape: long ? 'arrowUp' : 'arrowDown',
        text: `${label} ${source}` });
    }
    for (const trade of data.trades || []) {
      const time = timeAt(trade.updated_ts || trade.ts);
      if (time === undefined || !Number.isFinite(Number(trade.exit_price))) continue;
      const reason = String(trade.exit_reason || '').toUpperCase();
      const label = reason.includes('TAKE_PROFIT') ? 'TP'
        : reason.includes('TRAIL') ? 'TRAIL'
          : reason.includes('STOP_LOSS') ? 'SL' : 'CLOSE';
      const source = trade.source === 'AUTO' ? 'AI' : 'MAN';
      const takeProfit = label === 'TP';
      markers.push({ time, position: trade.side === 'LONG' ? 'aboveBar' : 'belowBar',
        color: takeProfit ? '#fbbf24' : '#38bdf8', shape: takeProfit ? 'circle' : 'square',
        text: `EXIT ${label} ${source}` });
    }
    markers.sort((a, b) => a.time - b.time);
    const lib = globalThis.LightweightCharts;
    try {
      if (lib?.createSeriesMarkers) {
        if (!this.markerController) this.markerController = lib.createSeriesMarkers(this.candleSeries, markers);
        else this.markerController.setMarkers(markers);
      } else if (this.candleSeries.setMarkers) this.candleSeries.setMarkers(markers);
    } catch (error) { console.debug('Chart markers unsupported:', error); }
    if (unique.length && !this.didFitChart) {
      this.chart.timeScale().fitContent();
      this.didFitChart = true;
    }
  }

  _priceLine(price, color, title) {
    const value = Number(price);
    if (!Number.isFinite(value) || !value) return;
    this.priceLines.push(this.candleSeries.createPriceLine({ price: value, color,
      lineWidth: 2, lineStyle: globalThis.LightweightCharts?.LineStyle?.Dashed ?? 2,
      axisLabelVisible: true, title }));
  }

  _setError(message) {
    const node = $('#ccError');
    if (!node) return;
    node.textContent = message;
    node.classList.toggle('hidden', !message);
  }
}
