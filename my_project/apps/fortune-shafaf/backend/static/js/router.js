/* روتر SPA — hash router با پارامتر کوئری */
import { api, esc, faNum, state, spinner, errorBox, mountNav, setActiveNav, loadSession, loadModules, jalaliToday, metric, toast } from './core.js';
import { registerPage, bindRegister, loginPage, bindLogin, profilePage, bindProfile } from './pages-auth.js';
import { modulesPage, modulePage, bindModulePage } from './pages-modules.js';
import { dashboardPage, bindDashboard, timelinePage } from './pages-dashboard.js';
import { adminPage, bindAdmin } from './pages-admin.js';

const app = document.getElementById('app');

/* ------------------------------ خانه ------------------------------ */
async function homePage() {
  const t = jalaliToday();
  const a = state.account;
  const mods = state.modules.slice(0, 6);
  return `
  <section class="hero">
    <div class="hero-badge">${esc(t.text)}</div>
    <h1>فال، تاروت و طالع‌بینی — شفاف و بی‌ترس</h1>
    <p>اینجا هیچ پیش‌بینی قطعی، ترس‌فروشی یا پرداختی نیست.
       حساب بساز، ماژول‌ها را انتخاب کن و گزارش‌هایت را در داشبورد خودت ببین.</p>
    <div class="hero-actions">
      ${a
        ? `<a class="btn" href="#/modules">شروع یک گزارش ✨</a>
           <a class="btn ghost" href="#/dashboard">داشبورد من</a>`
        : `<a class="btn" href="#/register">ساخت حساب (رایگان)</a>
           <a class="btn ghost" href="#/modules">امتحان بدون ثبت‌نام</a>`}
    </div>
  </section>

  <div class="grid" style="margin-top:26px">
    ${mods.map((m) => `
      <a class="tile module-tile" href="#/m/${encodeURIComponent(m.key)}">
        <div class="emoji">${esc(m.icon)}</div><h3>${esc(m.title)}</h3><p>${esc(m.description)}</p>
      </a>`).join('')}
    <a class="tile module-tile all" href="#/modules"><div class="emoji">🧩</div>
      <h3>همهٔ ماژول‌ها</h3><p>هر امکانی که ادمین تعریف کرده، همین‌جاست.</p></a>
  </div>

  <div class="grid-2" style="margin-top:22px">
    <div class="card">
      <h2>چه چیزی <em>هست</em> و چه چیزی <em>نیست</em></h2>
      <ul class="clean two-col">
        <li>✅ سرگرمی شاد، بدون ترس</li>
        <li>✅ محاسبات نجومی و عددی واقعی</li>
        <li>✅ آموزش تشخیص کلاهبرداری</li>
        <li>✅ داشبورد کامل گزارش‌ها</li>
        <li>❌ پیش‌بینی آینده</li>
        <li>❌ درمان/توصیهٔ مالی/حقوقی</li>
        <li>❌ طلسم و بخت‌گشایی</li>
        <li>❌ هیچ پرداختی</li>
      </ul>
    </div>
    <div class="card">
      <h2>گزارش‌ها یکسان نیستند</h2>
      <p>برای هر نفر یک <code>seed</code> از نام، تاریخ تولد و ماژول ساخته می‌شود؛
         هر بار هم یک «سبک» تازه (شاعرانه، گرم، بازیگوش، روایت…) انتخاب می‌شود.
         نتیجه: هیچ دو گزارشی شبیه هم نیستند.</p>
      <div class="chips-row">
        <span class="chip">۶ سبک متن</span><span class="chip">۵ بانک جمله</span>
        <span class="chip">۸ مضمون</span><span class="chip">seed اختصاصی هر نفر</span>
      </div>
      ${a ? '' : '<p class="note warn">برای ذخیرهٔ تاریخچه، حساب بساز. بدون حساب هم می‌توانی گزارش بگیری.</p>'}
    </div>
  </div>`;
}

/* ------------------------------ آموزش و گزارش ------------------------------ */
async function educationPage() {
  let posts = [];
  try { posts = await api('/education/posts'); } catch (_) {}
  return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:30px">🛡️ آموزش ضدکلاهبرداری</h1>
    <p style="margin:0">هفت مقالهٔ کوتاه برای شناختن تلهٔ ترس‌فروشی، حقوق خودت و مسیر شکایت.</p>
  </section>
  <div class="grid">
    ${posts.map((p) => `<a class="tile" href="#/education/${encodeURIComponent(p.slug)}">
      <div class="emoji">${p.category === 'scam' ? '🚨' : p.category === 'legal' ? '⚖️' : p.category === 'rights' ? '🔐' : '🧭'}</div>
      <h3>${esc(p.title)}</h3><p>${esc(p.summary)}</p></a>`).join('')}
  </div>
  <div class="card" style="margin-top:20px">
    <h3>اگر همین حالا در خطر هستی</h3>
    <p>اورژانس اجتماعی <strong>۱۲۳</strong> · پلیس <strong>۱۱۰</strong> · اورژانس <strong>۱۱۵</strong></p>
  </div>`;
}

async function articlePage(slug) {
  let post;
  try { post = await api(`/education/posts/${encodeURIComponent(slug)}`); } catch (e) { return errorBox(e.message); }
  return `<article class="article"><a href="#/education">← بازگشت</a>
    <h1>${esc(post.title)}</h1><p class="muted">${esc(post.summary)}</p>
    ${miniMarkdown(post.body)}
    <div class="note warn" style="margin-top:24px">🎲 این مقاله آموزشی است، نه مشاورهٔ حقوقی.</div></article>`;
}

function miniMarkdown(md) {
  const lines = esc(md).split('\n');
  let html = '';
  let inList = false;
  let ordered = false;
  const closeList = () => { if (inList) { html += ordered ? '</ol>' : '</ul>'; inList = false; } };
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) { closeList(); continue; }
    if (line.startsWith('## ')) { closeList(); html += `<h2>${line.slice(3)}</h2>`; continue; }
    if (line.startsWith('> ')) { closeList(); html += `<blockquote>${line.slice(2)}</blockquote>`; continue; }
    const ol = line.match(/^(\d+)\.\s+(.*)$/);
    if (ol) { if (!inList || !ordered) { closeList(); html += '<ol>'; inList = true; ordered = true; } html += `<li>${ol[2]}</li>`; continue; }
    if (line.startsWith('- ')) { if (!inList || ordered) { closeList(); html += '<ul>'; inList = true; ordered = false; } html += `<li>${line.slice(2)}</li>`; continue; }
    closeList();
    html += `<p>${line.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\[(.+?)\]\((https?:\/\/[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')}</p>`;
  }
  closeList();
  return html;
}

async function reportPage() {
  return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:30px">🕊️ گزارش ناشناس</h1>
    <p style="margin:0">اگر با ترس‌فروشی یا آزار روبه‌رو شدی، بدون هیچ شناسه‌ای گزارش بده.</p>
  </section>
  <div class="grid-2">
    <div class="card">
      <h3>چه چیزی ذخیره می‌شود؟</h3>
      <ul class="clean"><li>دستهٔ گزارش و متن تو</li><li>تاریخ ثبت</li></ul>
      <h3>چه چیزی ذخیره <em>نمی‌شود</em>؟</h3>
      <ul class="clean"><li>نام، ایمیل، شماره تلفن، IP</li><li>شناسهٔ کاربری</li></ul>
      <div class="note">ایمیل/شماره/کارت/لینک خودکار حذف می‌شوند.</div>
    </div>
    <div class="card">
      <form id="reportForm" class="stack">
        <label class="field">دسته
          <select name="category">
            <option value="fear_selling">ترس‌فروشی</option>
            <option value="fake_astrology">فال/طالع‌بینی فریبنده</option>
            <option value="harassment">آزار یا تهدید</option>
            <option value="fraud">کلاهبرداری مالی</option>
            <option value="other">دیگر</option>
          </select>
        </label>
        <label class="field">توضیح (حداقل ۱۰ کاراکتر)
          <textarea name="description" required minlength="10" maxlength="3000"></textarea>
        </label>
        <button class="btn" type="submit">ثبت ناشناس 🕊️</button>
      </form>
      <div id="reportOut"></div>
    </div>
  </div>`;
}

function bindReport(root) {
  const form = root.querySelector('#reportForm');
  const out = root.querySelector('#reportOut');
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const btn = form.querySelector('button');
    btn.disabled = true;
    try {
      const data = await api('/report', {
        method: 'POST',
        body: JSON.stringify({ category: form.querySelector('[name=category]').value, description: form.querySelector('[name=description]').value }),
      });
      out.innerHTML = `<div class="note">✅ ${esc(data.message)}</div>`;
      form.reset();
    } catch (e) { out.innerHTML = errorBox(e.message); }
    finally { btn.disabled = false; }
  };
}

/* ------------------------------ روتر ------------------------------ */
const routes = [
  [/^\/?$/, () => homePage()],
  [/^\/home$/, () => homePage()],
  [/^\/register$/, () => registerPage()],
  [/^\/login$/, (m, q) => loginPage(q)],
  [/^\/profile$/, () => profilePage()],
  [/^\/modules$/, () => modulesPage()],
  [/^\/m\/([^/]+)$/, (m) => modulePage(decodeURIComponent(m[1]))],
  [/^\/dashboard$/, () => dashboardPage()],
  [/^\/timeline$/, () => timelinePage()],
  [/^\/admin$/, () => adminPage()],
  [/^\/education$/, () => educationPage()],
  [/^\/education\/([^/]+)$/, (m) => articlePage(decodeURIComponent(m[1]))],
  [/^\/report$/, () => reportPage()],
];

const binders = {
  '/register': bindRegister,
  '/login': bindLogin,
  '/profile': bindProfile,
  '/dashboard': bindDashboard,
  '/admin': bindAdmin,
};

async function render() {
  const raw = location.hash.replace(/^#/, '') || '/';
  const [path, queryStr] = raw.split('?');
  const query = Object.fromEntries(new URLSearchParams(queryStr || ''));
  const routeName = path.split('/')[1] || 'home';
  setActiveNav(routeName === 'm' ? 'modules' : routeName);
  app.innerHTML = spinner();

  const match = routes.find(([re]) => re.test(path));
  if (!match) {
    app.innerHTML = `<div class="note warn">صفحه پیدا نشد. <a href="#/home">خانه</a></div>`;
    return;
  }
  try {
    app.innerHTML = await match[1](path.match(match[0]), query);
    if (path.startsWith('/m/')) bindModulePage(app);
    else if (path.includes('/education/')) { /* فقط نمایش */ }
    else if (binders[path]) binders[path](app);
    if (path === '/report') bindReport(app);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  } catch (e) {
    app.innerHTML = errorBox(e.message || 'خطای نامشخص');
  }
}

async function boot() {
  window.__todayJalali = jalaliToday();
  mountNav();
  await loadSession();
  await loadModules();
  mountNav();
  await render();
  window.addEventListener('hashchange', render);
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }
}

window.addEventListener('DOMContentLoaded', boot);
