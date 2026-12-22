// همه‌ی درخواست‌ها نسبی‌اند (/api). خطا همیشه نمایش داده می‌شود؛ داده‌ی جایگزین ساخته نمی‌شود.
async function call(url, opts = {}) {
  const r = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...opts });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof body.detail === 'string' ? body.detail : r.statusText);
  return body;
}

export const api = {
  dashboard: () => call('/api/dashboard'),
  settings: () => call('/api/settings'),
  saveSettings: (patch) => call('/api/settings', { method: 'PUT', body: JSON.stringify(patch) }),
  datasets: () => call('/api/datasets'),
  candles: (q) => call('/api/candles?' + new URLSearchParams(q)),
  trades: (brain) => call(`/api/paper-trades/${brain}`),
  brains: () => call('/api/brains'),
  liveStatus: () => call('/api/live/status'),
  preview: (body) => call('/api/orders/preview', { method: 'POST', body: JSON.stringify(body) }),
  paperOrder: (body) => call('/api/orders/paper', { method: 'POST', body: JSON.stringify(body) }),
  paperOrders: () => call('/api/orders/paper'),
  liveOrder: (body) => call('/api/orders/live', { method: 'POST', body: JSON.stringify(body) }),
  killSwitch: () => call('/api/kill-switch', { method: 'POST' }),
  audit: () => call('/api/audit?limit=50'),
};
