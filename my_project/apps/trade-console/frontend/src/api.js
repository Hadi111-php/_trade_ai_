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
};
