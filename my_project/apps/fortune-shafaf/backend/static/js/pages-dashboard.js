/* داشبورد کاربر: آمار، تاریخچه، جزئیات گزارش، علاقه‌مندی، حذف، نسخهٔ تازه */
import { api, esc, faNum, state, toast, errorBox, spinner, metric, styleChip } from './core.js';

/** «21 بهمن 1368» → «۲۱ بهمن ۱۳۶۸» (هم‌خوان با بقیهٔ رابط فارسی) */
const faDate = (s) => faNum(String(s ?? ''));

const STYLE_LABEL = { poetic: 'شاعرانه', warm: 'گرم', playful: 'بازیگوش', concise: 'کوتاه', story: 'روایت', practical: 'کاربردی' };

function requireAuth() {
  if (!state.account) {
    return `<div class="card"><h3>برای دیدن داشبورد باید وارد شوی</h3>
      <p><a class="btn" href="#/login?next=%23/dashboard">ورود</a>
      <a class="btn ghost" href="#/register">ثبت‌نام</a></p></div>`;
  }
  return null;
}

export async function dashboardPage() {
  const gate = requireAuth();
  if (gate) return gate;

  let summary = null;
  let reports = { items: [] };
  try {
    [summary, reports] = await Promise.all([api('/dashboard/summary'), api('/dashboard/reports?limit=12')]);
  } catch (e) {
    return errorBox(e.message);
  }

  const maxActivity = Math.max(1, ...summary.activity.map((a) => a.count));
  const a = state.account;

  return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:30px">📊 داشبورد ${esc(a.first_name)}</h1>
    <p style="margin:0">همهٔ گزارش‌ها، اطلاعات و فعالیت‌های تو یک‌جا — کاملاً زیر نظر خودت.</p>
  </section>

  <div class="grid stats">
    ${metric(faNum(summary.total_reports), 'گزارش کل')}
    ${metric(faNum(summary.this_week), '۷ روز اخیر')}
    ${metric(faNum(summary.favorites), 'علاقه‌مندی')}
    ${metric(faNum(summary.modules_used), 'ماژول استفاده‌شده')}
  </div>

  <div class="grid-2" style="margin-top:16px">
    <div class="card">
      <h3>فعالیت ۷ روز اخیر</h3>
      <div class="bars">
        ${summary.activity.map((d) => `
          <div class="bar-wrap" title="${esc(d.date)}">
            <div class="bar" style="height:${Math.max(4, (d.count / maxActivity) * 100)}%"></div>
            <span class="bar-label">${esc(d.jalali)}</span>
            <span class="bar-count">${faNum(d.count)}</span>
          </div>`).join('')}
      </div>
    </div>
    <div class="card">
      <h3>کارت پروفایل</h3>
      <ul class="clean">
        <li>👤 ${esc(a.first_name)} ${esc(a.last_name)}</li>
        <li>🎂 ${esc(faDate(a.birth_jalali_text))} — ${esc(a.weekday)}</li>
        <li>🧮 سن: ${faNum(a.age)} سال</li>
        <li>🎨 سبک متن: ${esc(STYLE_LABEL[a.style_pref] || 'خودکار')}</li>
        <li>🔑 نام کاربری: <code>${esc(a.username)}</code></li>
      </ul>
      <p><a href="#/profile" class="btn ghost small">ویرایش پروفایل</a></p>
    </div>
  </div>

  <div class="card" style="margin-top:16px">
    <div class="card-head">
      <h3>تاریخچهٔ گزارش‌ها</h3>
      <div class="filters">
        <input type="search" id="reportSearch" placeholder="جستجو در گزارش‌ها…" />
        <select id="reportModule"><option value="">همهٔ ماژول‌ها</option>
          ${(summary.top_modules || []).map((m) => `<option value="${esc(m.key)}">${esc(m.title)}</option>`).join('')}
        </select>
        <label class="check inline"><input type="checkbox" id="onlyFav" /> فقط علاقه‌مندی</label>
      </div>
    </div>
    <div id="reportsList">${reportsListHtml(reports.items)}</div>
    <p class="muted" id="reportsCount">${faNum(reports.total)} گزارش</p>
  </div>

  <div id="reportModal" class="modal" hidden></div>`;
}

function reportsListHtml(items) {
  if (!items.length) {
    return `<div class="empty">هنوز گزارشی نساخته‌ای. <a href="#/modules">یک ماژول انتخاب کن</a> و شروع کن.</div>`;
  }
  return `<div class="report-list">${items.map((r) => `
    <article class="report-row" data-id="${r.id}">
      <div class="rr-main">
        <div class="rr-title">
          ${r.is_favorite ? '⭐ ' : ''}<strong>${esc(r.title)}</strong>
          ${styleChip(r.variant)}
        </div>
        <p class="rr-excerpt">${esc(r.excerpt)}…</p>
        <div class="rr-meta">
          <span class="chip">${esc(r.module_key)}</span>
          <span class="muted small">#${faNum(r.id)}</span>
        </div>
      </div>
      <div class="rr-actions">
        <button class="btn small" data-act="open">باز کن</button>
        <button class="btn ghost small" data-act="again">متن تازه</button>
        <button class="btn ghost small" data-act="fav" title="ستاره">${r.is_favorite ? '⭐' : '☆'}</button>
        <button class="btn ghost small danger-text" data-act="del" title="حذف">🗑️</button>
      </div>
    </article>`).join('')}</div>`;
}

export function bindDashboard(root) {
  if (!state.account) return;

  const list = root.querySelector('#reportsList');
  const countEl = root.querySelector('#reportsCount');
  let current = { items: [] };

  const load = async () => {
    const params = new URLSearchParams({ limit: '12' });
    const q = root.querySelector('#reportSearch').value.trim();
    const mod = root.querySelector('#reportModule').value;
    if (q) params.set('q', q);
    if (mod) params.set('module_key', mod);
    if (root.querySelector('#onlyFav').checked) params.set('favorites_only', 'true');
    list.innerHTML = spinner('در حال بارگذاری تاریخچه…');
    try {
      const data = await api(`/dashboard/reports?${params}`);
      current = data;
      list.innerHTML = reportsListHtml(data.items);
      countEl.textContent = `${faNum(data.total)} گزارش`;
      bindActions();
    } catch (e) { list.innerHTML = errorBox(e.message); }
  };

  const bindActions = () => {
    list.querySelectorAll('.report-row').forEach((row) => {
      const id = row.dataset.id;
      row.querySelectorAll('[data-act]').forEach((btn) => {
        btn.onclick = async () => {
          const act = btn.dataset.act;
          try {
            if (act === 'open') return openReport(id);
            if (act === 'again') {
              btn.disabled = true;
              const res = await api(`/dashboard/reports/${id}/regenerate`, { method: 'POST' });
              toast('نسخهٔ تازه ساخته شد ✨', 'ok');
              await load();
              return openReport(res.id);
            }
            if (act === 'fav') {
              const isFav = btn.textContent.includes('⭐');
              await api(`/dashboard/reports/${id}`, {
                method: 'PATCH', body: JSON.stringify({ is_favorite: !isFav }),
              });
              toast(isFav ? 'از علاقه‌مندی برداشته شد' : 'به علاقه‌مندی اضافه شد ⭐', 'ok');
              return load();
            }
            if (act === 'del') {
              if (!confirm('این گزارش حذف شود؟')) return;
              await api(`/dashboard/reports/${id}`, { method: 'DELETE' });
              toast('گزارش حذف شد 🗑️', 'ok');
              return load();
            }
          } catch (e) { toast(e.message, 'error'); }
        };
      });
    });
  };

  const modal = root.querySelector('#reportModal');
  async function openReport(id) {
    modal.hidden = false;
    modal.innerHTML = `<div class="modal-card">${spinner('در حال باز کردن…')}</div>`;
    try {
      const r = await api(`/dashboard/reports/${id}`);
      modal.innerHTML = `
      <div class="modal-card">
        <button class="modal-close" aria-label="بستن">✕</button>
        <h3>${esc(r.title)}</h3>
        <div class="chips-row">${styleChip(r.variant)}<span class="chip">#${faNum(r.id)}</span>
          <span class="muted small">${esc(String(r.created_at).slice(0, 16).replace('T', ' '))}</span></div>
        <p class="report-text">${esc(r.text)}</p>
        ${r.facts && r.facts.length ? `<div class="facts"><div class="facts-title">اعداد گزارش</div>
          <ul class="clean">${r.facts.map((f) => `<li>• ${esc(f)}</li>`).join('')}</ul></div>` : ''}
        ${r.data && r.data.birth ? `<div class="chips-row"><span class="chip">${esc(faDate(r.data.birth.jalali_text))}</span>
          <span class="chip">${esc(r.data.birth.weekday)}</span></div>` : ''}
        ${r.data && r.data.cards ? `<div class="tarot-cards">${r.data.cards.map((c) => `
          <article class="tarot-card ${c.orientation === 'reversed' ? 'reversed' : ''}">
            <img src="${esc(c.image)}" alt="${esc(c.name)}" loading="lazy" />
            <div class="body"><div class="pos">${esc(c.position)}</div><h3>${esc(c.name)}</h3><p>${esc(c.meaning)}</p></div>
          </article>`).join('')}</div>` : ''}
        <div class="actions">
          <a class="btn small" href="/api/dashboard/reports/${r.id}/export" target="_blank">⬇️ خروجی JSON</a>
          <button class="btn ghost small" id="modalAgain">✨ متن تازه</button>
          <button class="btn ghost small danger-text" id="modalDel">🗑️ حذف</button>
        </div>
        <div class="note warn">${esc(r.disclaimer)}</div>
      </div>`;
      modal.querySelector('.modal-close').onclick = () => { modal.hidden = true; };
      modal.onclick = (ev) => { if (ev.target === modal) modal.hidden = true; };
      modal.querySelector('#modalAgain').onclick = async () => {
        const res = await api(`/dashboard/reports/${id}/regenerate`, { method: 'POST' });
        await load();
        openReport(res.id);
      };
      modal.querySelector('#modalDel').onclick = async () => {
        if (!confirm('این گزارش حذف شود؟')) return;
        await api(`/dashboard/reports/${id}`, { method: 'DELETE' });
        modal.hidden = true;
        toast('حذف شد', 'ok');
        load();
      };
    } catch (e) {
      modal.innerHTML = `<div class="modal-card">${errorBox(e.message)}</div>`;
    }
  }

  root.querySelector('#reportSearch').oninput = debounce(load, 350);
  root.querySelector('#reportModule').onchange = load;
  root.querySelector('#onlyFav').onchange = load;
  bindActions();
}

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

/* ------------------------------ خط زمان ------------------------------ */
export async function timelinePage() {
  const gate = requireAuth();
  if (gate) return gate;
  let data = { events: [] };
  try { data = await api('/dashboard/timeline?limit=60'); } catch (_) {}

  return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:28px">🕰️ خط زمان فعالیت‌های من</h1>
    <p style="margin:0">هر کاری که در سیستم انجام داده‌ای، با تاریخ شمسی.</p>
  </section>
  <div class="card">
    ${data.events.length ? `<ul class="timeline">${data.events.map((e) => `
      <li>
        <span class="tl-icon">${esc(e.icon)}</span>
        <div class="tl-body">
          <div class="tl-title"><a href="#/dashboard">${esc(e.module_title)}</a> <span class="muted small">${esc(e.jalali)}</span></div>
          <p class="muted">${esc(e.excerpt)}…</p>
        </div>
      </li>`).join('')}</ul>` : '<div class="empty">فعالیتی ثبت نشده است.</div>'}
  </div>`;
}
