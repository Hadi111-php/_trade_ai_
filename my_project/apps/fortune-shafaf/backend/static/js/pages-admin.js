/* پنل ادمین: آمار، مدیریت ماژول‌ها (ساخت/ویرایش/فعال‌سازی)، کاربران، گزارش‌ها */
import { api, esc, faNum, state, toast, errorBox, spinner, metric } from './core.js';

const FIELD_TYPES = [
  ['text', 'متن کوتاه'], ['longtext', 'متن بلند'], ['number', 'عدد'], ['range', 'بازه'],
  ['date_jalali', 'تاریخ شمسی'], ['date_gregorian', 'تاریخ میلادی'], ['time', 'ساعت'],
  ['select', 'انتخاب یک‌گزینه‌ای'], ['multiselect', 'چندانتخابی'], ['checkbox', 'تیک'],
];

const FIELD_TEMPLATES = {
  full_name: { key: 'full_name', type: 'text', label: 'نام و نام خانوادگی', required: true },
  birth_date: { key: 'birth_date', type: 'date_jalali', label: 'تاریخ تولد (شمسی)', required: true },
  birth_time: { key: 'birth_time', type: 'time', label: 'ساعت تولد (اختیاری)' },
  name1: { key: 'name1', type: 'text', label: 'نام اول', required: true },
  name2: { key: 'name2', type: 'text', label: 'نام دوم', required: true },
  spread: { key: 'spread', type: 'select', label: 'نوع پخش', default: 'three',
    options: [{ value: 'three', label: 'سه کارت' }, { value: 'single', label: 'یک کارت' }] },
};

function adminGate() {
  if (!state.account) return `<div class="card"><h3>ورود ادمین لازم است</h3><p><a class="btn" href="#/login?next=%23/admin">ورود</a></p></div>`;
  if (!state.account.is_admin) {
    return `<div class="card"><h3>این بخش فقط برای ادمین است</h3>
      <p class="muted">اگر تو ادمین هستی و هنوز فعال نشده، با توکن ادمین می‌توانی خودت را ارتقا بدهی:</p>
      <div class="row"><input id="promoteUser" placeholder="نام کاربری" value="${esc(state.account.username)}" />
      <input id="promoteToken" type="password" placeholder="ADMIN_TOKEN" />
      <button class="btn" id="promoteBtn">ارتقا به ادمین</button></div>
      <div id="promoteOut"></div></div>`;
  }
  return null;
}

export async function adminPage() {
  const gate = adminGate();
  if (gate) return gate;

  let stats = {};
  let modules = [];
  let users = [];
  let engines = { engines: [] };
  try {
    [stats, modules, users, engines] = await Promise.all([
      api('/admin/stats'), api('/admin/modules'), api('/admin/users?limit=20'), api('/admin/engines'),
    ]);
  } catch (e) { return errorBox(e.message); }

  state.adminModules = modules;
  state.adminEngines = engines;

  return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:30px">🛠️ پنل ادمین</h1>
    <p style="margin:0">ماژول بساز، گزینه‌ها را عوض کن، کاربران را مدیریت کن.</p>
  </section>

  <div class="grid stats">
    ${metric(faNum(stats.accounts), 'کاربر')}
    ${metric(faNum(stats.reports), 'گزارش')}
    ${metric(faNum(stats.reports_7d), 'گزارش ۷ روز')}
    ${metric(faNum(stats.modules_enabled) + '/' + faNum(stats.modules_total), 'ماژول فعال')}
  </div>

  <div class="tabs" role="tablist">
    <button class="tab active" data-tab="modules">📦 ماژول‌ها</button>
    <button class="tab" data-tab="newmodule">➕ ماژول جدید</button>
    <button class="tab" data-tab="users">👥 کاربران</button>
    <button class="tab" data-tab="reports">📄 گزارش‌ها</button>
  </div>

  <section class="tab-panel" data-panel="modules">
    <div class="card">
      <div class="card-head"><h3>ماژول‌های سیستم</h3>
        <button class="btn ghost small" id="reseedBtn">بازگرداندن پیش‌فرض‌ها</button></div>
      <div class="table-wrap"><table class="table">
        <thead><tr><th>کلید</th><th>عنوان</th><th>موتور</th><th>فیلدها</th><th>وضعیت</th><th>عملیات</th></tr></thead>
        <tbody>
        ${modules.map((m) => `<tr data-key="${esc(m.key)}">
          <td><code>${esc(m.key)}</code>${m.is_system ? ' <span class="chip tiny">سیستمی</span>' : ''}</td>
          <td>${esc(m.icon)} ${esc(m.title)}</td>
          <td><code>${esc(m.engine)}</code></td>
          <td>${faNum(m.fields.length)}</td>
          <td>${m.enabled ? '<span class="badge on">فعال</span>' : '<span class="badge off">خاموش</span>'}</td>
          <td class="row-actions">
            <button class="btn ghost small" data-a="edit">ویرایش</button>
            <button class="btn ghost small" data-a="preview">پیش‌نمایش</button>
            <button class="btn ghost small" data-a="toggle">${m.enabled ? 'خاموش' : 'روشن'}</button>
            ${m.is_system ? '' : '<button class="btn ghost small danger-text" data-a="delete">حذف</button>'}
          </td>
        </tr>`).join('')}
        </tbody></table></div>
    </div>
    <div id="adminModuleOut"></div>
  </section>

  <section class="tab-panel" data-panel="newmodule" hidden>
    ${moduleEditorHtml(null, engines.engines, engines.field_types)}
  </section>

  <section class="tab-panel" data-panel="users" hidden>
    <div class="card">
      <div class="card-head"><h3>کاربران</h3><span class="muted">${faNum(users.total)} کاربر</span></div>
      <div class="table-wrap"><table class="table">
        <thead><tr><th>#</th><th>نام کاربری</th><th>نام</th><th>تولد</th><th>گزارش</th><th>وضعیت</th><th>عملیات</th></tr></thead>
        <tbody>${users.items.map((u) => `<tr data-uid="${u.id}">
          <td>${faNum(u.id)}</td><td><code>${esc(u.username)}</code>${u.is_admin ? ' <span class="chip tiny">ادمین</span>' : ''}</td>
          <td>${esc(u.name)}</td><td>${esc(u.birth_jalali)}</td><td>${faNum(u.reports)}</td>
          <td>${u.is_active ? '<span class="badge on">فعال</span>' : '<span class="badge off">غیرفعال</span>'}</td>
          <td class="row-actions">
            <button class="btn ghost small" data-a="toggleActive">${u.is_active ? 'غیرفعال' : 'فعال'}</button>
            <button class="btn ghost small" data-a="toggleAdmin">${u.is_admin ? 'حذف ادمینی' : 'ادمین کن'}</button>
          </td></tr>`).join('')}</tbody></table></div>
    </div>
  </section>

  <section class="tab-panel" data-panel="reports" hidden>
    <div class="card"><h3>آخرین گزارش‌های سیستم</h3><div id="adminReports">${spinner()}</div></div>
  </section>`;
}

function moduleEditorHtml(m, engines, fieldTypes) {
  const isNew = !m;
  const engineOptions = (engines || []).map((e) => `<option value="${e.key}" ${m && m.engine === e.key ? 'selected' : ''}>${esc(e.label)}</option>`).join('');
  return `
  <div class="card">
    <h3>${isNew ? 'ساخت ماژول تازه' : `ویرایش ماژول «${esc(m.title)}»`}</h3>
    <form id="moduleEditor" class="stack">
      <input type="hidden" name="__isNew" value="${isNew ? '1' : '0'}" />
      <div class="row">
        <label class="field">کلید (انگلیسی، یکتا)
          <input name="key" required pattern="[a-z][a-z0-9_]{2,47}" value="${m ? esc(m.key) : ''}" ${m ? 'readonly' : ''} placeholder="my_new_module" />
        </label>
        <label class="field">عنوان
          <input name="title" required maxlength="120" value="${m ? esc(m.title) : ''}" placeholder="مثلاً: فال رنگ‌ها" />
        </label>
      </div>
      <div class="row">
        <label class="field">آیکون (ایموجی)
          <input name="icon" maxlength="4" value="${m ? esc(m.icon) : '✨'}" />
        </label>
        <label class="field">دسته
          <input name="category" maxlength="32" value="${m ? esc(m.category) : 'general'}" placeholder="daily / astro / fun" />
        </label>
        <label class="field">ترتیب نمایش
          <input name="sort_order" type="number" value="${m ? m.sort_order : 100}" />
        </label>
      </div>
      <label class="field">توضیح کوتاه
        <input name="description" maxlength="600" value="${m ? esc(m.description) : ''}" />
      </label>
      <label class="field">موتور محاسباتی
        <select name="engine">${engineOptions}</select>
        <span class="help">هر موتور، فیلدهای پیشنهادی خودش را دارد؛ با دکمهٔ «افزودن فیلد پیشنهادی» اضافه می‌شوند.</span>
      </label>
      <label class="check"><input type="checkbox" name="enabled" ${!m || m.enabled ? 'checked' : ''} /> فعال باشد</label>
      <label class="check"><input type="checkbox" name="guest_allowed" ${!m || m.guest_allowed ? 'checked' : ''} /> مهمان هم بتواند استفاده کند</label>

      <h4 class="sub-title">فیلدهای فرم (پارامتریک)</h4>
      <div id="fieldsList" class="fields-list"></div>
      <div class="actions">
        <button type="button" class="btn ghost small" id="addField">➕ افزودن فیلد</button>
        <button type="button" class="btn ghost small" id="addSuggested">✨ افزودن فیلد پیشنهادی موتور</button>
      </div>

      <div class="actions">
        <button class="btn" type="submit">${isNew ? 'ساخت ماژول' : 'ذخیرهٔ تغییرات'}</button>
        <button class="btn ghost" type="button" id="validateBtn">بررسی صحت</button>
      </div>
    </form>
    <div id="editorOut"></div>
  </div>`;
}

export function bindAdmin(root) {
  if (!state.account || !state.account.is_admin) {
    const btn = root.querySelector('#promoteBtn');
    if (btn) {
      btn.onclick = async () => {
        const out = root.querySelector('#promoteOut');
        try {
          await api(`/admin/promote-me?username=${encodeURIComponent(root.querySelector('#promoteUser').value)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Admin-Token': root.querySelector('#promoteToken').value },
          });
          toast('حالا ادمینی! صفحه را تازه کن.', 'ok');
          location.reload();
        } catch (e) { out.innerHTML = errorBox(e.message); }
      };
    }
    return;
  }

  // تب‌ها
  root.querySelectorAll('.tab').forEach((tab) => {
    tab.onclick = () => {
      root.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === tab));
      root.querySelectorAll('.tab-panel').forEach((p) => { p.hidden = p.dataset.panel !== tab.dataset.tab; });
      if (tab.dataset.tab === 'reports') loadAdminReports(root);
    };
  });

  root.querySelector('#reseedBtn').onclick = async () => {
    try {
      const r = await api('/admin/modules/reseed', { method: 'POST' });
      toast(r.message, 'ok');
      location.reload();
    } catch (e) { toast(e.message, 'error'); }
  };

  // عملیات ماژول‌ها
  root.querySelectorAll('tr[data-key] [data-a]').forEach((btn) => {
    btn.onclick = async () => {
      const key = btn.closest('tr').dataset.key;
      const act = btn.dataset.a;
      const out = root.querySelector('#adminModuleOut');
      try {
        if (act === 'toggle') {
          const r = await api(`/admin/modules/${key}/toggle`, { method: 'POST' });
          toast(r.enabled ? 'ماژول روشن شد' : 'ماژول خاموش شد', 'ok');
          return location.reload();
        }
        if (act === 'delete') {
          if (!confirm(`ماژول «${key}» حذف شود؟`)) return;
          await api(`/admin/modules/${key}`, { method: 'DELETE' });
          toast('حذف شد', 'ok');
          return location.reload();
        }
        if (act === 'edit') {
          const modules = state.adminModules || [];
          const m = modules.find((x) => x.key === key);
          switchTab(root, 'newmodule');
          root.querySelector('[data-panel="newmodule"]').innerHTML =
            moduleEditorHtml(m, (state.adminEngines || {}).engines, null);
          bindEditor(root, m);
          return;
        }
        if (act === 'preview') {
          out.innerHTML = spinner('در حال اجرای پیش‌نمایش…');
          const r = await api(`/modules/${key}/preview`, { method: 'POST' });
          out.innerHTML = `<div class="card"><h3>پیش‌نمایش: ${esc(r.module.title)}</h3>
            <div class="chips-row">${Object.entries(r.sample_inputs).map(([k, v]) => `<span class="chip">${esc(k)}: ${esc(v)}</span>`).join('')}</div>
            <p class="report-text">${esc(r.text)}</p>
            ${r.facts.length ? `<div class="facts"><ul class="clean">${r.facts.map((f) => `<li>• ${esc(f)}</li>`).join('')}</ul></div>` : ''}
            <p class="muted">این پیش‌نمایش با ورودی نمونه ساخته شد و ذخیره نمی‌شود.</p></div>`;
        }
      } catch (e) { out.innerHTML = errorBox(e.message); }
    };
  });

  // کاربران
  root.querySelectorAll('tr[data-uid] [data-a]').forEach((btn) => {
    btn.onclick = async () => {
      const uid = btn.closest('tr').dataset.uid;
      const act = btn.dataset.a;
      try {
        if (act === 'toggleActive') {
          const text = btn.textContent.trim();
          await api(`/admin/users/${uid}`, { method: 'PATCH', body: JSON.stringify({ is_active: text === 'فعال' }) });
        } else {
          const text = btn.textContent.trim();
          await api(`/admin/users/${uid}`, { method: 'PATCH', body: JSON.stringify({ is_admin: text === 'ادمین کن' }) });
        }
        toast('به‌روزرسانی شد', 'ok');
        location.reload();
      } catch (e) { toast(e.message, 'error'); }
    };
  });

  // ویرایشگر ماژول (تب جدید)
  bindEditor(root, null);

  // افزودن فیلد پیش‌فرض در تب «جدید»
  const addBtn = root.querySelector('[data-panel="newmodule"] #addField');
  if (addBtn) addBtn.onclick = () => addFieldRow(root.querySelector('[data-panel="newmodule"]'), null);
}

function switchTab(root, name) {
  root.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
  root.querySelectorAll('.tab-panel').forEach((p) => { p.hidden = p.dataset.panel !== name; });
}

function addFieldRow(scope, field) {
  const list = scope.querySelector('#fieldsList');
  const id = `f${Date.now()}${Math.floor(Math.random() * 999)}`;
  const f = field || { key: '', type: 'text', label: '', required: false, options: [] };
  const el = document.createElement('div');
  el.className = 'field-row';
  el.dataset.id = id;
  el.innerHTML = `
    <div class="fr-grid">
      <input name="key" placeholder="key" value="${esc(f.key)}" pattern="[a-z][a-z0-9_]{1,31}" />
      <input name="label" placeholder="برچسب فارسی" value="${esc(f.label)}" />
      <select name="type">${FIELD_TYPES.map(([v, l]) => `<option value="${v}" ${f.type === v ? 'selected' : ''}>${l}</option>`).join('')}</select>
      <label class="check inline"><input type="checkbox" name="required" ${f.required ? 'checked' : ''} /> اجباری</label>
      <input name="default" placeholder="پیش‌فرض" value="${f.default !== undefined && f.default !== null ? esc(f.default) : ''}" />
      <input name="options" placeholder="گزینه‌ها با کاما: a,b,c" value="${(f.options || []).map((o) => (typeof o === 'string' ? o : o.value)).join(',')}" />
      <button type="button" class="btn ghost small danger-text" data-remove>✕</button>
    </div>`;
  el.querySelector('[data-remove]').onclick = () => el.remove();
  list.appendChild(el);
}

function readFields(scope) {
  const fields = [];
  scope.querySelectorAll('.field-row').forEach((row) => {
    const type = row.querySelector('[name=type]').value;
    const f = {
      key: row.querySelector('[name=key]').value.trim(),
      label: row.querySelector('[name=label]').value.trim(),
      type,
      required: row.querySelector('[name=required]').checked,
    };
    const def = row.querySelector('[name=default]').value.trim();
    if (def) f.default = def;
    const opts = row.querySelector('[name=options]').value.trim();
    if (opts && ['select', 'multiselect'].includes(type)) {
      f.options = opts.split(',').map((s) => s.trim()).filter(Boolean).map((s) => {
        const [value, label] = s.split(':').map((x) => x.trim());
        return { value, label: label || value };
      });
    }
    if (f.key) fields.push(f);
  });
  return fields;
}

function bindEditor(root, existing) {
  const scope = root.querySelector(existing ? '[data-panel="newmodule"]' : '[data-panel="newmodule"]');
  if (!scope) return;
  const form = scope.querySelector('#moduleEditor');
  if (!form) return;

  // اگر ویرایش است، فیلدهای موجود را پر کن
  if (existing && existing.fields && !form.dataset.filled) {
    form.dataset.filled = '1';
    existing.fields.forEach((f) => addFieldRow(scope, f));
  }

  scope.querySelector('#addField').onclick = () => addFieldRow(scope, null);
  scope.querySelector('#addSuggested').onclick = () => {
    const engineKey = form.querySelector('[name=engine]').value;
    const meta = ((state.adminEngines || {}).engines || []).find((e) => e.key === engineKey);
    if (!meta) return;
    meta.suggested_fields.forEach((key) => {
      const tpl = FIELD_TEMPLATES[key];
      if (tpl) addFieldRow(scope, tpl);
    });
    toast('فیلدهای پیشنهادی اضافه شدند', 'ok');
  };

  scope.querySelector('#validateBtn').onclick = async () => {
    const out = scope.querySelector('#editorOut');
    try {
      const r = await api('/modules/validate-schema', { method: 'POST', body: JSON.stringify({ fields: readFields(scope) }) });
      out.innerHTML = r.ok
        ? `<div class="note">✅ تعریف فیلدها درست است (${faNum(r.fields.length)} فیلد).</div>`
        : errorBox(r.error);
    } catch (e) { out.innerHTML = errorBox(e.message); }
  };

  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const out = scope.querySelector('#editorOut');
    const isNew = form.querySelector('[name=__isNew]').value === '1';
    const payload = {
      key: form.querySelector('[name=key]').value.trim(),
      title: form.querySelector('[name=title]').value.trim(),
      description: form.querySelector('[name=description]').value.trim(),
      icon: form.querySelector('[name=icon]').value.trim() || '✨',
      category: form.querySelector('[name=category]').value.trim() || 'general',
      engine: form.querySelector('[name=engine]').value,
      sort_order: parseInt(form.querySelector('[name=sort_order]').value, 10) || 100,
      enabled: form.querySelector('[name=enabled]').checked,
      guest_allowed: form.querySelector('[name=guest_allowed]').checked,
      fields: readFields(scope),
    };
    try {
      if (isNew) await api('/admin/modules', { method: 'POST', body: JSON.stringify(payload) });
      else {
        const { key, ...rest } = payload;
        await api(`/admin/modules/${key}`, { method: 'PATCH', body: JSON.stringify(rest) });
      }
      out.innerHTML = '<div class="note">✅ ذخیره شد.</div>';
      toast('ماژول ذخیره شد ✅', 'ok');
      setTimeout(() => location.reload(), 800);
    } catch (e) { out.innerHTML = errorBox(e.message); }
  };
}

async function loadAdminReports(root) {
  const host = root.querySelector('#adminReports');
  try {
    const data = await api('/admin/reports?limit=40');
    host.innerHTML = `<div class="table-wrap"><table class="table">
      <thead><tr><th>#</th><th>کاربر</th><th>ماژول</th><th>عنوان</th><th>سبک</th><th>خلاصه</th></tr></thead>
      <tbody>${data.items.map((r) => `<tr>
        <td>${faNum(r.id)}</td><td><code>${esc(r.user)}</code></td><td>${esc(r.module)}</td>
        <td>${esc(r.title)}</td><td><span class="chip tiny">${esc(r.variant)}</span></td>
        <td class="muted small">${esc(r.excerpt)}…</td></tr>`).join('')}</tbody></table></div>`;
  } catch (e) { host.innerHTML = errorBox(e.message); }
}
