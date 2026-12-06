const API = '/api/files';

async function request(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    ...options,
    headers: { ...(options.body ? { 'Content-Type': 'application/json' } : {}), ...(options.headers || {}) }
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
  return body;
}

export class TermuxFiles {
  roots() { return request('/roots'); }
  list(root, path = '') {
    const query = new URLSearchParams({ root, path });
    return request(`/list?${query}`);
  }
  transfer(payload) {
    return request('/transfer', { method: 'POST', body: JSON.stringify(payload) });
  }
}
