const DEFAULT_BASE = 'http://127.0.0.1:8788';
const BASE_KEY = 'scalp.lab.command-center.base.v1';

export class CommandCenterClient {
  constructor() {
    this.base = localStorage.getItem(BASE_KEY) || DEFAULT_BASE;
  }

  setBase(value) {
    const url = new URL(String(value || DEFAULT_BASE).trim());
    if (!['http:', 'https:'].includes(url.protocol) ||
        !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
      throw new Error('برای امنیت، آدرس موتور باید روی localhost یا 127.0.0.1 باشد.');
    }
    this.base = url.origin;
    localStorage.setItem(BASE_KEY, this.base);
    return this.base;
  }

  async request(path, options = {}) {
    const response = await fetch(`${this.base}${path}`, {
      cache: 'no-store', credentials: 'omit', ...options,
      headers: { Accept: 'application/json', ...(options.headers || {}) }
    });
    let data;
    try { data = await response.json(); } catch { data = {}; }
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    return data;
  }

  status() { return this.request('/api/status'); }
  signals(limit = 100) { return this.request(`/api/signals?limit=${encodeURIComponent(limit)}`); }
  patterns() { return this.request('/api/patterns'); }
  runPatternAnalysis(csvPath = '') {
    const body = csvPath ? { csv_path: csvPath } : {};
    return this.request('/api/patterns/run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
  }
  setPatternFilter(enabled) {
    return this.request('/api/patterns/filter', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: Boolean(enabled) })
    });
  }
  chart(symbol, limit = 300, timeframe = null) {
    const tf = timeframe ? `&timeframe=${encodeURIComponent(timeframe)}` : '';
    return this.request(`/api/chart_data?symbol=${encodeURIComponent(symbol)}&limit=${encodeURIComponent(limit)}${tf}`);
  }
  setSymbol(symbol) {
    return this.request('/api/symbol', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ symbol })
    });
  }
  setTimeframe(timeframe) {
    return this.request('/api/timeframe', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ timeframe })
    });
  }
  closeAll() {
    return this.request('/api/close_all', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
  }
  setAutoTrade(enabled) {
    return this.request('/api/auto_trade', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: Boolean(enabled) })
    });
  }
  manualOrder(order) {
    return this.request('/api/manual_order', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(order)
    });
  }
  closePosition(signalId) {
    return this.request('/api/close_position', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ signal_id: signalId })
    });
  }
}
