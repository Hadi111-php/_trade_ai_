/* صفحهٔ ماژول‌ها + رندر داینامیک فرم بر اساس تعریف پارامتریک ادمین */
import { api, esc, faNum, field, state, toast, errorBox, spinner, metric, styleChip, jalaliToday } from './core.js';
import { jalaliInput, bindJalali, readJalali } from './jalali-input.js';

const CATEGORY_LABEL = {
  daily: 'روزانه', profile: 'پرونده', numerology: 'عدد و حرف', tarot: 'تاروت',
  astro: 'نجوم', fun: 'سرگرمی', general: 'عمومی',
};

export async function modulesPage() {
  const mods = state.modules.length ? state.modules : await (async () => {
    const r = await api('/modules');
    state.modules = r;
    return r;
  })();

  const groups = {};
  mods.forEach((m) => {
    groups[m.category] = groups[m.category] || [];
    groups[m.category].push(m);
  });

  return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:30px">🧩 ماژول‌ها</h1>
    <p style="margin:0">هر کارت یک ماژول است. ادمین می‌تواند ماژول تازه اضافه یا گزینه‌هایش را عوض کند؛
       تو فقط فیلدهای همان ماژول را پر می‌کنی و گزارش می‌گیری.</p>
  </section>
  ${Object.entries(groups).map(([cat, items]) => `
    <h3 class="group-title">${esc(CATEGORY_LABEL[cat] || cat)}</h3>
    <div class="grid">
      ${items.map((m) => `
        <a class="tile module-tile" href="#/m/${encodeURIComponent(m.key)}">
          <div class="emoji">${esc(m.icon)}</div>
          <h3>${esc(m.title)}</h3>
          <p>${esc(m.description)}</p>
          <div class="tile-meta">
            <span class="chip">${faNum(m.fields.length)} فیلد</span>
            ${m.guest_allowed ? '' : '<span class="chip chip-lock">نیازمند ورود</span>'}
          </div>
        </a>`).join('')}
    </div>`).join('')}
  ${mods.length ? '' : errorBox('هنوز ماژولی تعریف نشده است.')}`;
}

/* --------------------------- رندر فیلد --------------------------- */
export function renderField(f) {
  const req = f.required ? ' <span class="req">*</span>' : '';
  const help = f.help ? `<span class="help">${esc(f.help)}</span>` : '';
  const label = `<label class="field-label">${esc(f.label)}${req}</label>`;

  switch (f.type) {
    case 'date_jalali':
      return jalaliInput(f.key, {
        label: f.label, required: f.required,
        default: f.default ? parseDefaultJalali(f.default) : { jy: 1370, jm: 1, jd: 1 },
        help: f.help,
      });

    case 'date_gregorian':
      return `<label class="field">${esc(f.label)}${req}
        <input type="date" name="${esc(f.key)}" ${f.required ? 'required' : ''} />
        ${help}</label>`;

    case 'time':
      return `<label class="field">${esc(f.label)}${req}
        <input type="time" name="${esc(f.key)}" ${f.required ? 'required' : ''} />
        ${help}</label>`;

    case 'number':
      return `<label class="field">${esc(f.label)}${req}
        <input type="number" name="${esc(f.key)}" step="any"
          ${f.min !== null && f.min !== undefined ? `min="${f.min}"` : ''}
          ${f.max !== null && f.max !== undefined ? `max="${f.max}"` : ''}
          value="${f.default ?? ''}" ${f.required ? 'required' : ''} />
        ${help}</label>`;

    case 'range':
      return `<label class="field">${esc(f.label)}${req}
        <input type="range" name="${esc(f.key)}" min="${f.min}" max="${f.max}" step="${f.step}"
          value="${f.default ?? f.min}" oninput="this.nextElementSibling.textContent=this.value" />
        <output class="range-out">${f.default ?? f.min}</output>
        ${help}</label>`;

    case 'longtext':
      return `<label class="field">${esc(f.label)}${req}
        <textarea name="${esc(f.key)}" ${f.required ? 'required' : ''}
          placeholder="${esc(f.placeholder)}">${esc(f.default ?? '')}</textarea>${help}</label>`;

    case 'select':
      return `<label class="field">${esc(f.label)}${req}
        <select name="${esc(f.key)}" ${f.required ? 'required' : ''}>
          ${(f.options || []).map((o) => `<option value="${esc(o.value)}" ${String(f.default) === String(o.value) ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}
        </select>${help}</label>`;

    case 'multiselect':
      return `<div class="field">${label}
        <div class="chips-check">
          ${(f.options || []).map((o) => `<label class="check inline">
            <input type="checkbox" name="${esc(f.key)}" value="${esc(o.value)}" /> ${esc(o.label)}</label>`).join('')}
        </div>${help}</div>`;

    case 'checkbox':
      return `<label class="check"><input type="checkbox" name="${esc(f.key)}" ${f.default ? 'checked' : ''} /> ${esc(f.label)}</label>`;

    default:
      return `<label class="field">${esc(f.label)}${req}
        <input name="${esc(f.key)}" maxlength="200" placeholder="${esc(f.placeholder || '')}"
          value="${esc(f.default ?? '')}" ${f.required ? 'required' : ''} />
        ${help}</label>`;
  }
}

function parseDefaultJalali(value) {
  if (value && typeof value === 'object' && value.jy) return value;
  const parts = String(value).split('/').map(Number);
  if (parts.length === 3 && parts.every((n) => !Number.isNaN(n))) return { jy: parts[0], jm: parts[1], jd: parts[2] };
  return { jy: 1370, jm: 1, jd: 1 };
}

/* --------------------------- صفحهٔ یک ماژول --------------------------- */
export async function modulePage(key) {
  let module;
  try {
    module = await api(`/modules/${encodeURIComponent(key)}`);
  } catch (e) {
    return errorBox(e.message);
  }
  const a = state.account;
  const t = jalaliToday();

  return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <a href="#/modules" class="back">← همهٔ ماژول‌ها</a>
    <h1 style="font-size:30px">${esc(module.icon)} ${esc(module.title)}</h1>
    <p style="margin:0">${esc(module.description)}</p>
  </section>
  <div class="grid-2">
    <div class="card">
      ${a ? `<div class="note ok-note">اطلاعات پروفایل تو (نام و تاریخ تولد) به‌طور خودکار پر شده است؛ می‌توانی تغییرشان بدهی.</div>` : ''}
      <form id="moduleForm" class="stack" data-module="${esc(module.key)}">
        ${module.fields.map(renderField).join('')}
        <label class="field">سبک متن
          <select name="__style">
            <option value="">خودکار (هر بار متفاوت)</option>
            <option value="warm">گرم و دوستانه</option>
            <option value="poetic">شاعرانه</option>
            <option value="playful">بازیگوش</option>
            <option value="story">روایت‌گونه</option>
            <option value="practical">کاربردی</option>
            <option value="concise">کوتاه و روشن</option>
          </select>
        </label>
        <div class="actions">
          <button class="btn" type="submit">محاسبه کن و گزارش بده ✨</button>
          ${a ? '<button class="btn ghost" type="button" id="againBtn">یک نسخهٔ متنی دیگر</button>' : ''}
        </div>
      </form>
      <div id="moduleOut"></div>
    </div>
    <div class="card soft">
      <h3>چطور کار می‌کند؟</h3>
      <ol class="clean">
        <li>فیلدهای این ماژول را پر می‌کنی (تاریخ شمسی خودکار به میلادی تبدیل می‌شود).</li>
        <li>سیستم محاسبهٔ عددی/نجومی را انجام می‌دهد.</li>
        <li>یک گزارش با <strong>متن تازه</strong> ساخته می‌شود — برای هر نفر متفاوت.</li>
        <li>گزارش در <a href="#/dashboard">داشبورد تو</a> ذخیره می‌شود.</li>
      </ol>
      <p class="muted">امروز: ${esc(t.text)}</p>
      ${a ? '' : '<p class="note warn">مهمان هستی: گزارش ذخیره نمی‌شود. <a href="#/register">ثبت‌نام کن</a> تا تاریخچه داشته باشی.</p>'}
      ${(module.config && module.config.warning) ? `<p class="note warn">${esc(module.config.warning)}</p>` : ''}
      <p class="note">🎲 همهٔ این‌ها فقط سرگرمی است؛ نه پیش‌بینی، نه مشاورهٔ تخصصی.</p>
    </div>
  </div>`;
}

export function bindModulePage(root) {
  bindJalali(root);
  const form = root.querySelector('#moduleForm');
  const out = root.querySelector('#moduleOut');
  const moduleKey = form.dataset.module;

  // پیش‌پر کردن از پروفایل
  const a = state.account;
  if (a) {
    const names = ['full_name', 'name'];
    names.forEach((n) => {
      const el = field(form, n);
      if (el && !el.value) el.value = `${a.first_name} ${a.last_name}`;
    });
    const bd = a.birth_jalali;
    if (bd) {
      const box = form.querySelector('[data-jalali="birth_date"]');
      if (box) {
        const [jy, jm, jd] = bd.split('/').map(Number);
        const ySel = box.querySelector('[name="birth_date_jy"]');
        const mSel = box.querySelector('[name="birth_date_jm"]');
        const dSel = box.querySelector('[name="birth_date_jd"]');
        if (ySel) ySel.value = jy;
        if (mSel) mSel.value = jm;
        if (mSel) mSel.dispatchEvent(new Event('change'));
        if (dSel) dSel.value = jd;
        if (dSel) dSel.dispatchEvent(new Event('change'));
      }
    }
  }

  const collect = () => {
    const inputs = {};
    form.querySelectorAll('[name]').forEach((el) => {
      const name = el.name;
      if (!name || name.startsWith('__')) return;
      if (name.endsWith('_jy') || name.endsWith('_jm') || name.endsWith('_jd')) return;
      if (el.type === 'checkbox' && !el.checked) return;
      if (el.type === 'checkbox' && el.value) {
        inputs[name] = inputs[name] || [];
        if (el.checked) inputs[name].push(el.value);
        return;
      }
      if (name.includes('birth_date') && el.type === 'hidden') {
        inputs[name] = el.value;
        return;
      }
      if (el.value !== '') inputs[name] = el.type === 'checkbox' ? true : el.value;
    });
    // تاریخ شمسی از hidden خوانده می‌شود
    form.querySelectorAll('[data-jalali]').forEach((box) => {
      const name = box.dataset.jalali;
      const val = readJalali(form, name);
      if (val) inputs[name] = val;
    });
    return inputs;
  };

  const call = async (label) => {
    const btn = form.querySelector('button[type=submit]');
    btn.disabled = true;
    out.innerHTML = spinner('در حال محاسبه و نوشتن گزارش…');
    try {
      const payload = { inputs: collect(), style: field(form, '__style').value || null, save: true };
      const data = await api(`/modules/${encodeURIComponent(moduleKey)}/run`, {
        method: 'POST', body: JSON.stringify(payload),
      });
      out.innerHTML = reportHtml(data);
      bindReportActions(out, data, call);
      if (data.report_id) toast('گزارش در داشبورد ذخیره شد ✅', 'ok');
    } catch (e) {
      out.innerHTML = errorBox(e.message);
    } finally {
      btn.disabled = false;
    }
  };

  form.onsubmit = (ev) => { ev.preventDefault(); call(); };
  const again = root.querySelector('#againBtn');
  if (again) again.onclick = () => call();
}

export function reportHtml(data) {
  return `
  <div class="result report">
    <div class="report-head">
      <span class="chip">${esc(data.module_title)}</span>
      ${styleChip(data.style)}
      <span class="muted small">${data.report_id ? `#${faNum(data.report_id)}` : 'مهمان (ذخیره نشد)'}</span>
    </div>
    <p class="report-text">${esc(data.text)}</p>
    ${data.facts && data.facts.length ? `
      <div class="facts">
        <div class="facts-title">اعداد و نشانه‌های این گزارش</div>
        <ul class="clean">${data.facts.map((f) => `<li>• ${esc(f)}</li>`).join('')}</ul>
      </div>` : ''}
    ${data.data && data.data.cards ? tarotCards(data.data.cards) : ''}
    ${data.data && data.data.planets ? planetsTable(data.data) : ''}
    ${data.data && data.data.birth ? birthLine(data.data.birth) : ''}
    <div class="note warn">${esc(data.disclaimer)}</div>
  </div>`;
}

function birthLine(birth) {
  if (!birth) return '';
  return `<div class="chips-row">
    <span class="chip">${esc(faNum(birth.jalali_text))}</span>
    <span class="chip">${esc(birth.weekday)}</span>
    <span class="chip">${faNum(birth.age)} سال</span>
    <span class="chip muted">${esc(birth.gregorian)} میلادی</span>
  </div>`;
}

function tarotCards(cards) {
  return `<div class="tarot-cards">${cards.map((c, i) => `
    <article class="tarot-card ${c.orientation === 'reversed' ? 'reversed' : ''}" style="animation-delay:${i * 80}ms">
      <img src="${esc(c.image)}" alt="${esc(c.name)}" loading="lazy" />
      <div class="body">
        <div class="pos">${esc(c.position)} · ${c.orientation === 'reversed' ? 'برگشته' : 'رو‌به‌رو'}</div>
        <h3>${esc(c.name)}</h3>
        <p>${esc(c.meaning)}</p>
      </div>
    </article>`).join('')}</div>`;
}

function planetsTable(chart) {
  return `<h4 class="sub-title">موقعیت سیارات</h4>
  <div class="grid">
    ${Object.values(chart.planets).map((p) => `
      <div class="metric compact"><div class="value" style="font-size:16px">${esc(p.name_fa)} ${esc(p.glyph)}</div>
      <div class="label">${esc(p.sign_fa)} · ${faNum(p.degree)}°</div></div>`).join('')}
  </div>`;
}

function bindReportActions(out, data, call) {
  const saveBtn = out.querySelector('#favBtn');
  if (saveBtn) {
    saveBtn.onclick = async () => {
      try {
        await api(`/dashboard/reports/${data.report_id}`, {
          method: 'PATCH', body: JSON.stringify({ is_favorite: true }),
        });
        saveBtn.textContent = '⭐ ذخیره شد';
        saveBtn.disabled = true;
        toast('در علاقه‌مندی‌ها ذخیره شد ⭐', 'ok');
      } catch (e) { toast(e.message, 'error'); }
    };
  }
}
