import { TermuxFiles } from '../services/termux-files.js';

const formatBytes = size => {
  if (size == null) return '—';
  if (size < 1024) return `${size} B`;
  if (size < 1024 ** 2) return `${(size / 1024).toFixed(1)} KB`;
  if (size < 1024 ** 3) return `${(size / 1024 ** 2).toFixed(1)} MB`;
  return `${(size / 1024 ** 3).toFixed(2)} GB`;
};

export class TermuxFilesView {
  constructor(root) {
    this.root = root;
    this.api = new TermuxFiles();
    this.roots = [];
    this.panes = {
      left: { root: 'termux', path: '', items: [] },
      right: { root: 'shared', path: '', items: [] }
    };
    this.selection = { pane: null, names: new Set() };
    this.longPressTimer = null;
    this.suppressClick = null;
    this.renderShell();
    this.bind();
  }

  renderShell() {
    this.root.innerHTML = `
      <div class="notice file-access-notice"><b>مدیریت فایل گوشی و Termux</b><br>
        برای دسترسی، پنل را از همین گوشی و با آدرس <code>http://127.0.0.1:8787</code> باز کن و در Termux یک‌بار <code>termux-setup-storage</code> را اجرا کن. فقط ریشه‌های Termux Home و حافظهٔ مشترک/Downloads در دسترس‌اند؛ فایل‌های سیستمی Android خارج از آن‌ها باز نمی‌شوند.
      </div>
      <div class="file-transfer-toolbar">
        <span id="fileSelectionStatus" class="muted">برای انتخاب پوشه لمس طولانی کن؛ لمس کوتاه پوشه را باز می‌کند. روی فایل لمس کن تا انتخاب شود.</span>
        <div class="row wrap">
          <button type="button" data-transfer-mode="copy" class="ghost" disabled>کپی به پنل مقابل</button>
          <button type="button" data-transfer-mode="move" class="warning" disabled>انتقال به پنل مقابل</button>
        </div>
      </div>
      <div id="fileBrowserStatus" class="muted file-browser-status" role="status">در حال بررسی دسترسی محلی...</div>
      <div class="file-panes">
        ${this.paneShell('left', 'مبدأ / پنل اول')}
        ${this.paneShell('right', 'مقصد / پنل دوم')}
      </div>`;
  }

  paneShell(id, title) {
    return `<section class="file-pane" data-pane="${id}">
      <div class="file-pane-heading"><h3>${title}</h3>
        <select class="file-root-select" aria-label="ریشهٔ فایل"></select>
        <button type="button" class="ghost small file-choose-root hidden">انتخاب پوشه</button>
        <button type="button" class="ghost small file-parent" title="رفتن به پوشهٔ والد">⬆️ والد</button>
        <button type="button" class="ghost small file-refresh">بازخوانی</button>
      </div>
      <div class="file-current-path" dir="ltr">/</div>
      <div class="file-list" role="list" aria-label="فایل‌ها"></div>
    </section>`;
  }

  bind() {
    this.root.addEventListener('change', event => {
      if (!event.target.matches('.file-root-select')) return;
      const pane = event.target.closest('[data-pane]').dataset.pane;
      this.panes[pane].root = event.target.value;
      this.panes[pane].path = '';
      if (this.selection.pane === pane) this.clearSelection();
      void this.loadPane(pane);
    });
    this.root.addEventListener('click', event => {
      const paneEl = event.target.closest('[data-pane]');
      if (!paneEl) return;
      const paneId = paneEl.dataset.pane;
      if (event.target.closest('.file-choose-root')) {
        void this.chooseRoot(paneId);
        return;
      }
      if (event.target.closest('.file-parent')) {
        const parent = paneEl.querySelector('.file-parent');
        if (this.panes[paneId].path) {
          this.panes[paneId].path = this.panes[paneId].path.split('/').slice(0, -1).join('/');
          this.clearSelectionIfPane(paneId);
          void this.loadPane(paneId);
        }
        return;
      }
      if (event.target.closest('.file-refresh')) {
        void this.loadPane(paneId);
        return;
      }
      const row = event.target.closest('[data-item-name]');
      if (!row) return;
      if (this.suppressClick === row.dataset.itemName) {
        this.suppressClick = null;
        event.preventDefault();
        return;
      }
      const item = this.panes[paneId].items.find(entry => entry.name === row.dataset.itemName);
      if (!item || item.type === 'link' || item.type === 'other') return;
      if (item.type === 'directory') {
        this.panes[paneId].path = [this.panes[paneId].path, item.name].filter(Boolean).join('/');
        this.clearSelectionIfPane(paneId);
        void this.loadPane(paneId);
      } else {
        this.toggleSelection(paneId, item.name);
      }
    });
    this.root.addEventListener('pointerdown', event => {
      const row = event.target.closest('[data-item-name]');
      if (!row || event.button !== 0) return;
      const paneId = row.closest('[data-pane]').dataset.pane;
      const item = this.panes[paneId].items.find(entry => entry.name === row.dataset.itemName);
      if (!item || item.type === 'link' || item.type === 'other') return;
      const name = row.dataset.itemName;
      this.clearLongPress();
      this.longPressTimer = setTimeout(() => {
        this.suppressClick = name;
        this.toggleSelection(paneId, name);
        this.longPressTimer = null;
      }, 520);
    });
    for (const eventName of ['pointerup', 'pointercancel', 'pointerleave']) {
      this.root.addEventListener(eventName, () => this.clearLongPress());
    }
    this.root.addEventListener('contextmenu', event => {
      const row = event.target.closest('[data-item-name]');
      if (!row) return;
      event.preventDefault();
      const paneId = row.closest('[data-pane]').dataset.pane;
      this.toggleSelection(paneId, row.dataset.itemName);
    });
    this.root.querySelectorAll('[data-transfer-mode]').forEach(button => {
      button.addEventListener('click', () => void this.transfer(button.dataset.transferMode));
    });
    void this.initialize();
  }

  clearLongPress() {
    if (this.longPressTimer) clearTimeout(this.longPressTimer);
    this.longPressTimer = null;
  }

  async initialize() {
    const status = this.root.querySelector('#fileBrowserStatus');
    try {
      this.nativeMode = await this.api.isNative();
      if (this.nativeMode) {
        this.panes.left.root = 'phone-left';
        this.panes.right.root = 'phone-right';
        this.root.querySelector('.file-access-notice').innerHTML = '<b>دسترسی فایل Android</b><br>برای هر پنل، پوشه‌ای را با انتخاب‌گر امن Android تعیین کن. دسترسی فقط به پوشه‌هایی است که خودت انتخاب می‌کنی؛ دسترسی خصوصی Termux/Home برنامه‌های دیگر ممکن نیست.';
        this.root.querySelectorAll('.file-choose-root').forEach(button => button.classList.remove('hidden'));
      }
      const result = await this.api.roots();
      this.roots = result.roots || [];
      for (const paneId of ['left', 'right']) {
        const select = this.root.querySelector(`[data-pane="${paneId}"] .file-root-select`);
        const enabled = this.roots.filter(root => root.available);
        select.replaceChildren(...enabled.map(root => {
          const option = document.createElement('option');
          option.value = root.id;
          option.textContent = root.label;
          return option;
        }));
        if (!enabled.some(root => root.id === this.panes[paneId].root)) {
          this.panes[paneId].root = enabled[0]?.id || '';
        }
        select.value = this.panes[paneId].root;
        select.disabled = this.nativeMode;
      }
      const unavailable = this.roots.filter(root => !root.available).map(root => root.label);
      status.textContent = this.nativeMode
        ? 'انتخاب‌گر Android آماده است؛ برای هر سمت یک پوشه انتخاب کن.'
        : unavailable.length
          ? `محلی فعال است؛ این ریشه‌ها در دسترس نیستند: ${unavailable.join('، ')}. مجوز Android Storage و termux-setup-storage را بررسی کن.`
          : 'اتصال محلی امن آماده است.';
      await Promise.all(['left', 'right'].map(id => this.loadPane(id)));
    } catch (error) {
      status.textContent = this.nativeMode
        ? `دسترسی فایل Android آماده نشد: ${error.message}`
        : `به سرور محلی وصل نشد: ${error.message} — PWA را در Termux اجرا کن و http://127.0.0.1:8787 را باز کن.`;
    }
  }

  async chooseRoot(paneId) {
    const status = this.root.querySelector('#fileBrowserStatus');
    try {
      const selected = await this.api.pickRoot(paneId);
      this.panes[paneId].path = '';
      this.selection = { pane: null, names: new Set() };
      const result = await this.api.roots();
      this.roots = result.roots || [];
      const paneRootId = paneId === 'left' ? 'phone-left' : 'phone-right';
      const paneRoot = this.roots.find(root => root.id === paneRootId);
      const select = this.root.querySelector(`[data-pane="${paneId}"] .file-root-select`);
      if (paneRoot && select.options.length) select.options[0].textContent = paneRoot.label;
      status.textContent = `پوشهٔ «${selected.name || paneRoot?.label || 'انتخاب‌شده'}» به پنل ${paneId === 'left' ? 'اول' : 'دوم'} وصل شد.`;
      this.renderSelection();
      await this.loadPane(paneId);
    } catch (error) {
      status.textContent = `انتخاب پوشه انجام نشد: ${error.message}`;
    }
  }

  async loadPane(id) {
    const pane = this.panes[id];
    const paneEl = this.root.querySelector(`[data-pane="${id}"]`);
    const list = paneEl.querySelector('.file-list');
    if (!pane.root) {
      list.textContent = 'ریشهٔ فایل در دسترس نیست.';
      return;
    }
    if (this.nativeMode) {
      const rootInfo = this.roots.find(root => root.id === pane.root);
      const select = paneEl.querySelector('.file-root-select');
      if (rootInfo && select.options.length) select.options[0].textContent = rootInfo.label;
    }
    list.textContent = 'در حال خواندن پوشه...';
    try {
      const result = await this.api.list(pane.root, pane.path);
      pane.items = result.items || [];
      pane.path = result.path || '';
      paneEl.querySelector('.file-current-path').textContent = `${this.nativeMode ? result.label : ''}/${pane.path}`;
      paneEl.querySelector('.file-parent').disabled = !pane.path;
      list.replaceChildren();
      if (!pane.items.length) {
        const empty = document.createElement('div');
        empty.className = 'file-empty';
        empty.textContent = 'این پوشه خالی است';
        list.append(empty);
        return;
      }
      for (const item of pane.items) {
        const row = document.createElement('button');
        row.type = 'button';
        row.className = `file-entry ${item.type === 'directory' ? 'is-directory' : ''} ${item.type === 'link' ? 'is-link' : ''}`;
        row.dataset.itemName = item.name;
        row.setAttribute('role', 'listitem');
        row.setAttribute('aria-pressed', String(this.selection.pane === id && this.selection.names.has(item.name)));
        if (this.selection.pane === id && this.selection.names.has(item.name)) row.classList.add('selected');
        const icon = document.createElement('span');
        icon.className = 'file-entry-icon';
        icon.textContent = item.type === 'directory' ? '📁' : item.type === 'link' ? '🔗' : item.type === 'file' ? '📄' : '📦';
        const name = document.createElement('span');
        name.className = 'file-entry-name';
        name.textContent = item.name;
        const size = document.createElement('span');
        size.className = 'file-entry-size';
        size.textContent = item.type === 'directory' ? 'پوشه' : item.type === 'link' ? 'پیوند (فقط نمایش)' : formatBytes(item.size);
        row.append(icon, name, size);
        list.append(row);
      }
    } catch (error) {
      list.textContent = `خطا در خواندن پوشه: ${error.message}`;
    }
  }

  toggleSelection(pane, name) {
    if (this.selection.pane !== pane) this.selection = { pane, names: new Set() };
    if (this.selection.names.has(name)) this.selection.names.delete(name);
    else this.selection.names.add(name);
    if (!this.selection.names.size) this.selection.pane = null;
    this.renderSelection();
  }

  clearSelectionIfPane(pane) {
    if (this.selection.pane === pane) this.clearSelection();
  }

  clearSelection() {
    this.selection = { pane: null, names: new Set() };
    this.renderSelection();
  }

  renderSelection() {
    const active = this.selection.pane;
    const names = this.selection.names;
    this.root.querySelectorAll('[data-pane]').forEach(paneEl => {
      const selectedPane = paneEl.dataset.pane === active;
      paneEl.querySelectorAll('[data-item-name]').forEach(row => {
        const selected = selectedPane && names.has(row.dataset.itemName);
        row.classList.toggle('selected', selected);
        row.setAttribute('aria-pressed', String(selected));
      });
    });
    const status = this.root.querySelector('#fileSelectionStatus');
    const buttons = this.root.querySelectorAll('[data-transfer-mode]');
    buttons.forEach(button => { button.disabled = !active || !names.size; });
    if (!active || !names.size) {
      status.textContent = 'برای انتخاب پوشه لمس طولانی کن؛ لمس کوتاه پوشه را باز می‌کند. روی فایل لمس کن تا انتخاب شود.';
      return;
    }
    const from = active === 'left' ? 'Termux' : 'گوشی';
    const to = active === 'left' ? 'گوشی' : 'Termux';
    status.textContent = `${names.size} مورد از ${from} انتخاب شده؛ کپی یا انتقال به ${to}.`;
  }

  async transfer(mode) {
    const sourcePaneId = this.selection.pane;
    if (!sourcePaneId || !this.selection.names.size) return;
    const destinationPaneId = sourcePaneId === 'left' ? 'right' : 'left';
    const source = this.panes[sourcePaneId];
    const destination = this.panes[destinationPaneId];
    const label = mode === 'move' ? 'انتقال' : 'کپی';
    if (mode === 'move' && !confirm(`تعداد ${this.selection.names.size} مورد از ${source.root} حذف و به پنل مقابل منتقل شوند؟`)) return;
    const status = this.root.querySelector('#fileBrowserStatus');
    status.textContent = `${label} در حال انجام است...`;
    try {
      const result = await this.api.transfer({
        sourceRoot: source.root, sourcePath: source.path,
        destinationRoot: destination.root, destinationPath: destination.path,
        items: [...this.selection.names], mode
      });
      status.textContent = `${result.completed.length} مورد ${mode === 'move' ? 'منتقل' : 'کپی'} شد.`;
      this.clearSelection();
      await Promise.all([this.loadPane(sourcePaneId), this.loadPane(destinationPaneId)]);
    } catch (error) {
      status.textContent = `${label} انجام نشد: ${error.message}`;
    }
  }
}
