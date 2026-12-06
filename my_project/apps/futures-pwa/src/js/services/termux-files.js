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
  constructor() {
    this.nativePluginPromise = null;
  }

  async nativePlugin() {
    if (!globalThis.Capacitor?.isNativePlatform?.()) return null;
    if (!this.nativePluginPromise) {
      this.nativePluginPromise = import('@capacitor/core')
        .then(({ registerPlugin }) => registerPlugin('PhoneFiles'));
    }
    return this.nativePluginPromise;
  }

  async roots() {
    const plugin = await this.nativePlugin();
    return plugin ? plugin.getRoots() : request('/roots');
  }

  async list(root, path = '') {
    const plugin = await this.nativePlugin();
    if (plugin) return plugin.list({ root, path });
    const query = new URLSearchParams({ root, path });
    return request(`/list?${query}`);
  }

  async transfer(payload) {
    const plugin = await this.nativePlugin();
    return plugin ? plugin.transfer(payload) : request('/transfer', { method: 'POST', body: JSON.stringify(payload) });
  }

  async pickRoot(pane) {
    const plugin = await this.nativePlugin();
    if (!plugin) throw new Error('Android folder picker only works in the installed app');
    return plugin.pickRoot({ pane });
  }

  async isNative() {
    return Boolean(await this.nativePlugin());
  }
}
