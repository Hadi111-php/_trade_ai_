/* هستهٔ مشترک: API، وضعیت، ابزارهای UI */
export const API = '/api';

export const state = {
  account: null,
  modules: [],
  jalaliToday: null,
};

/* ---------------------------- ابزارهای پایه ---------------------------- */
export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export const faNum = (n) => String(n ?? '').replace(/\d/g, (d) => '۰۱۲۳۴۵۶۷۸۹'[d]);

export const field = (form, name) => form.querySelector(`[name="${name}"]`);

export const PERSIAN_MONTHS = ['فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور',
  'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند'];

export function jStr(n) { return faNum(String(n).padStart(2, '0')); }

export function toast(msg, kind = 'info') {
  const el = document.createElement('div');
  el.className = `toast toast-${kind}`;
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.classList.add('show'), 10);
  setTimeout(() => { el.classList.remove('show'); setTimeout(() => el.remove(), 300); }, 2800);
}

export function errorBox(msg) {
  return `<div class="note danger">⚠️ ${esc(msg)}</div>`;
}

export function spinner(text = 'در حال بارگذاری…') {
  return `<div class="loading"><span class="dot"></span> ${esc(text)}</div>`;
}

/* ---------------------------- API ---------------------------- */
export async function api(path, options = {}) {
  const res = await fetch(API + path, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (res.status === 204) return null;
  const text = await res.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch (_) { body = text; }

  if (!res.ok) {
    let msg = 'خطا در ارتباط با سرور';
    const detail = body && body.detail;
    if (typeof detail === 'string') msg = detail;
    else if (Array.isArray(detail) && detail.length) {
      msg = detail.map((d) => {
        const where = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : '';
        return `${where ? where + ': ' : ''}${d.msg}`;
      }).join(' · ');
    }
    const err = new Error(msg);
    err.status = res.status;
    err.body = body;
    throw err;
  }
  return body;
}

/* ---------------------------- تاریخ شمسی در مرورگر ---------------------------- */
/* تبدیل میلادی→شمسی برای نمایش سریع (همان الگوریتم سمت سرور، فقط برای UI) */
export function toJalali(dateObj) {
  let gy = dateObj.getFullYear();
  let gm = dateObj.getMonth() + 1;
  let gd = dateObj.getDate();
  const g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
  let jy = gy <= 1600 ? 0 : 979;
  gy -= gy <= 1600 ? 621 : 1600;
  const gy2 = gm > 2 ? gy + 1 : gy;
  let days = 365 * gy + Math.floor((gy2 + 3) / 4) - Math.floor((gy2 + 99) / 100)
    + Math.floor((gy2 + 399) / 400) - 80 + gd + g_d_m[gm - 1];
  jy += 33 * Math.floor(days / 12053);
  days %= 12053;
  jy += 4 * Math.floor(days / 1461);
  days %= 1461;
  if (days > 365) { jy += Math.floor((days - 1) / 365); days = (days - 1) % 365; }
  const jm = days < 186 ? 1 + Math.floor(days / 31) : 7 + Math.floor((days - 186) / 30);
  const jd = 1 + (days < 186 ? days % 31 : (days - 186) % 30);
  return { jy, jm, jd };
}

export function jalaliToday() {
  const { jy, jm, jd } = toJalali(new Date());
  return { jy, jm, jd, text: `${jd} ${PERSIAN_MONTHS[jm - 1]} ${jy}` };
}

/* ---------------------------- جلسه ---------------------------- */
export async function loadSession() {
  try {
    const data = await api('/auth/session');
    state.account = data.authenticated ? data.account : null;
  } catch (_) {
    state.account = null;
  }
  return state.account;
}

export async function loadModules() {
  try {
    state.modules = await api('/modules');
  } catch (_) {
    state.modules = [];
  }
  return state.modules;
}

export function requireLogin(nextHash) {
  location.hash = `#/login?next=${encodeURIComponent(nextHash || location.hash)}`;
}

/* ---------------------------- اجزای UI ---------------------------- */
export function metric(value, label, sub = '') {
  return `<div class="metric"><div class="value">${value}</div><div class="label">${label}</div>${sub ? `<div class="sub">${sub}</div>` : ''}</div>`;
}

export function card(inner, extraClass = '') {
  return `<div class="card ${extraClass}">${inner}</div>`;
}

export function styleChip(style) {
  const labels = { poetic: 'شاعرانه', warm: 'گرم', playful: 'بازیگوش', concise: 'کوتاه', story: 'روایت', practical: 'کاربردی', auto: 'خودکار' };
  return `<span class="chip chip-style">${esc(labels[style] || style || 'خودکار')}</span>`;
}

/* ---------------------------- نوار ناوبری ---------------------------- */
export function navHtml() {
  const a = state.account;
  return `
  <nav class="nav" aria-label="منوی اصلی">
    <a href="#/home" data-route="home">خانه</a>
    <a href="#/modules" data-route="modules">ماژول‌ها</a>
    ${a ? `<a href="#/dashboard" data-route="dashboard">داشبورد من</a>` : ''}
    <a href="#/education" data-route="education">آموزش</a>
    <a href="#/report" data-route="report">گزارش</a>
    ${a && a.is_admin ? `<a href="#/admin" data-route="admin">پنل ادمین</a>` : ''}
  </nav>
  <div class="userbox">
    ${a
      ? `<a class="user-chip" href="#/profile" title="پروفایل"><span class="avatar">${esc((a.first_name || '؟')[0])}</span><span>${esc(a.first_name)}</span></a>
         <button class="btn ghost small" id="logoutBtn">خروج</button>`
      : `<a class="btn small" href="#/login">ورود</a><a class="btn ghost small" href="#/register">ثبت‌نام</a>`}
  </div>`;
}

export function mountNav() {
  const host = document.getElementById('topbar');
  if (!host) return;
  host.innerHTML = `
    <a class="brand" href="#/home"><span class="brand-mark">✦</span><span>فال شفاف</span></a>
    ${navHtml()}
    <button class="menu-btn" aria-label="منو" id="menuBtn">☰</button>`;
  document.getElementById('menuBtn').onclick = () => document.body.classList.toggle('nav-open');
  const logout = document.getElementById('logoutBtn');
  if (logout) logout.onclick = async () => {
    await api('/auth/logout', { method: 'POST' }).catch(() => {});
    state.account = null;
    toast('خارج شدی. به امید دیدار 🌙', 'ok');
    location.hash = '#/home';
    mountNav();
  };
}

export function setActiveNav(route) {
  document.querySelectorAll('.nav a').forEach((a) => a.classList.toggle('active', a.dataset.route === route));
  document.body.classList.remove('nav-open');
}
