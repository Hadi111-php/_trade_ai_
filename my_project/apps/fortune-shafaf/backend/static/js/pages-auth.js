/* ثبت‌نام، ورود و پروفایل */
import { api, esc, faNum, field, state, toast, errorBox, styleChip, jalaliToday, mountNav } from './core.js';
import { jalaliInput, bindJalali, readJalali } from './jalali-input.js';

export async function registerPage() {
  const t = jalaliToday();
  return `
  <section class="hero auth-hero">
    <h1>ثبت‌نام</h1>
    <p>نام، فامیل، نام مادر و تاریخ تولد شمسی. تاریخ به‌طور خودکار به میلادی تبدیل می‌شود.
       همهٔ گزارش‌ها بعداً در داشبورد خودت قابل مشاهده‌اند.</p>
  </section>
  <div class="grid-2">
    <div class="card">
      <form id="registerForm" class="stack" autocomplete="on">
        <div class="row">
          <label class="field">نام <span class="req">*</span>
            <input name="first_name" required maxlength="64" placeholder="مثلاً علی" />
          </label>
          <label class="field">نام خانوادگی <span class="req">*</span>
            <input name="last_name" required maxlength="64" placeholder="مثلاً رضایی" />
          </label>
        </div>
        <label class="field">نام مادر <span class="req">*</span>
          <input name="mother_name" required maxlength="64" placeholder="مثلاً فاطمه" />
          <span class="help">نام مادر فقط برای شخصی‌سازی گزارش‌ها استفاده می‌شود و در داشبورد خودت دیده می‌شود.</span>
        </label>
        ${jalaliInput('birth_date_jalali', { label: 'تاریخ تولد (شمسی)', required: true, default: { jy: 1370, jm: 1, jd: 1 } })}
        <div class="row">
          <label class="field">نام کاربری <span class="req">*</span>
            <input name="username" required minlength="3" maxlength="32" placeholder="ali.rezaei" />
            <span class="help">حروف انگلیسی، عدد، _ یا . — با حرف شروع شود.</span>
          </label>
          <label class="field">رمز عبور <span class="req">*</span>
            <input name="password" type="password" required minlength="8" placeholder="حداقل ۸ کاراکتر" autocomplete="new-password" />
          </label>
        </div>
        <label class="check"><input type="checkbox" name="confirm" required /> می‌دانم این سایت فقط سرگرمی است و مشاورهٔ تخصصی نیست.</label>
        <button class="btn" type="submit">ساخت حساب ✨</button>
      </form>
      <div id="registerOut"></div>
    </div>
    <div class="card soft">
      <h3>حریم خصوصی تو</h3>
      <ul class="clean">
        <li>🔐 رمز عبور با scrypt هش می‌شود — هرگز به‌صورت متن ذخیره نمی‌شود.</li>
        <li>🕵️ نام و تاریخ تولد فقط برای ساخت گزارش‌هاست و فقط خودت می‌بینی.</li>
        <li>🗑️ با «حذف حساب» همهٔ گزارش‌ها و اطلاعات پاک می‌شوند.</li>
        <li>🚫 هیچ پرداختی، طلسم یا فال خصوصی وجود ندارد.</li>
      </ul>
      <p class="muted">امروز: ${esc(t.text)}</p>
      <p>حساب داری؟ <a href="#/login">وارد شو</a></p>
    </div>
  </div>`;
}

export function bindRegister(root) {
  bindJalali(root);
  const form = root.querySelector('#registerForm');
  const out = root.querySelector('#registerOut');
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const btn = form.querySelector('button');
    btn.disabled = true;
    out.innerHTML = '';
    try {
      const payload = {
        first_name: field(form, 'first_name').value.trim(),
        last_name: field(form, 'last_name').value.trim(),
        mother_name: field(form, 'mother_name').value.trim(),
        birth_date_jalali: readJalali(form, 'birth_date_jalali'),
        username: field(form, 'username').value.trim(),
        password: field(form, 'password').value,
      };
      const account = await api('/auth/register', { method: 'POST', body: JSON.stringify(payload) });
      state.account = account;
      mountNav();
      toast(`خوش آمدی ${account.first_name}! 🎉`, 'ok');
      location.hash = '#/dashboard';
    } catch (e) {
      out.innerHTML = errorBox(e.message);
      btn.disabled = false;
    }
  };
}

export async function loginPage(query = {}) {
  const next = query.next ? decodeURIComponent(query.next) : '#/dashboard';
  return `
  <section class="hero auth-hero"><h1>ورود</h1><p>خوش برگشتی — گزارش‌هایت همان‌جا منتظرت هستند.</p></section>
  <div class="grid-2">
    <div class="card">
      <form id="loginForm" class="stack">
        <label class="field">نام کاربری
          <input name="username" required autocomplete="username" placeholder="ali.rezaei" />
        </label>
        <label class="field">رمز عبور
          <input name="password" type="password" required autocomplete="current-password" />
        </label>
        <input type="hidden" name="next" value="${esc(next)}" />
        <button class="btn" type="submit">ورود</button>
      </form>
      <div id="loginOut"></div>
      <p class="muted" style="margin-top:14px">حساب نداری؟ <a href="#/register">ثبت‌نام کن</a></p>
    </div>
    <div class="card soft">
      <h3>یادآوری</h3>
      <p>این سایت فقط <strong>سرگرمی</strong> است. هیچ‌کدام از گزارش‌ها پیش‌بینی، درمان یا توصیهٔ مالی/حقوقی نیست.</p>
      <p class="muted">اگر با ترس‌فروشی روبه‌رو شدی، بخش <a href="#/education">آموزش ضدکلاهبرداری</a> را ببین.</p>
    </div>
  </div>`;
}

export function bindLogin(root) {
  const form = root.querySelector('#loginForm');
  const out = root.querySelector('#loginOut');
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const btn = form.querySelector('button');
    btn.disabled = true;
    out.innerHTML = '';
    try {
      const account = await api('/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username: field(form, 'username').value.trim(), password: field(form, 'password').value }),
      });
      state.account = account;
      mountNav();
      toast(`سلام ${account.first_name}! 🌸`, 'ok');
      location.hash = field(form, 'next').value || '#/dashboard';
    } catch (e) {
      out.innerHTML = errorBox(e.message);
      btn.disabled = false;
    }
  };
}

export async function profilePage() {
  const a = state.account;
  if (!a) return `<div class="note warn">برای دیدن پروفایل <a href="#/login?next=%23/profile">وارد شو</a>.</div>`;
  return `
  <section class="hero auth-hero"><h1>پروفایل من</h1><p>اطلاعاتت را ویرایش کن؛ همه‌چیز زیر نظر خودت است.</p></section>
  <div class="grid-2">
    <div class="card">
      <h3>اطلاعات شخصی</h3>
      <form id="profileForm" class="stack">
        <div class="row">
          <label class="field">نام <input name="first_name" value="${esc(a.first_name)}" maxlength="64" /></label>
          <label class="field">نام خانوادگی <input name="last_name" value="${esc(a.last_name)}" maxlength="64" /></label>
        </div>
        <label class="field">نام مادر <input name="mother_name" value="${esc(a.mother_name)}" maxlength="64" /></label>
        ${jalaliInput('birth_date_jalali', {
          label: 'تاریخ تولد (شمسی)', required: true,
          default: (() => { const [y, m, d] = a.birth_jalali.split('/').map(Number); return { jy: y, jm: m, jd: d }; })(),
        })}
        <label class="field">سبک متن گزارش‌ها
          <select name="style_pref">
            ${[['auto', 'خودکار (هر بار متفاوت)'], ['warm', 'گرم و دوستانه'], ['poetic', 'شاعرانه'],
               ['playful', 'بازیگوش'], ['concise', 'کوتاه'], ['story', 'روایت‌گونه'], ['practical', 'کاربردی']]
              .map(([v, l]) => `<option value="${v}" ${a.style_pref === v ? 'selected' : ''}>${l}</option>`).join('')}
          </select>
        </label>
        <button class="btn" type="submit">ذخیرهٔ تغییرات</button>
      </form>
      <div id="profileOut"></div>
    </div>
    <div class="card">
      <h3>امنیت</h3>
      <form id="passwordForm" class="stack">
        <label class="field">رمز فعلی <input name="current_password" type="password" required /></label>
        <label class="field">رمز تازه (حداقل ۸ کاراکتر) <input name="new_password" type="password" required minlength="8" /></label>
        <button class="btn ghost" type="submit">تغییر رمز</button>
      </form>
      <div id="passwordOut"></div>
      <hr class="sep" />
      <h3>داده‌های من</h3>
      <p class="muted">حساب و همهٔ گزارش‌ها برای همیشه پاک می‌شوند. این کار برگشت‌پذیر نیست.</p>
      <button class="btn danger" id="deleteAccount">حذف کامل حساب</button>
    </div>
  </div>`;
}

export function bindProfile(root) {
  bindJalali(root);
  const form = root.querySelector('#profileForm');
  const out = root.querySelector('#profileOut');
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    try {
      const account = await api('/auth/me', {
        method: 'PATCH',
        body: JSON.stringify({
          first_name: field(form, 'first_name').value.trim(),
          last_name: field(form, 'last_name').value.trim(),
          mother_name: field(form, 'mother_name').value.trim(),
          birth_date_jalali: readJalali(form, 'birth_date_jalali'),
          style_pref: field(form, 'style_pref').value,
        }),
      });
      state.account = account;
      toast('پروفایل ذخیره شد ✅', 'ok');
      out.innerHTML = `<div class="note">تغییرات ذخیره شد. تاریخ تولد: ${esc(faNum(account.birth_jalali_text))} (${esc(account.weekday)})</div>`;
    } catch (e) { out.innerHTML = errorBox(e.message); }
  };

  const pwdForm = root.querySelector('#passwordForm');
  const pwdOut = root.querySelector('#passwordOut');
  pwdForm.onsubmit = async (ev) => {
    ev.preventDefault();
    try {
      await api('/auth/password', {
        method: 'POST',
        body: JSON.stringify({
          current_password: field(pwdForm, 'current_password').value,
          new_password: field(pwdForm, 'new_password').value,
        }),
      });
      pwdOut.innerHTML = '<div class="note">رمز عوض شد و نشست‌های قبلی بسته شدند.</div>';
      pwdForm.reset();
    } catch (e) { pwdOut.innerHTML = errorBox(e.message); }
  };

  root.querySelector('#deleteAccount').onclick = async () => {
    if (!confirm('مطمئنی؟ حساب و همهٔ گزارش‌ها پاک می‌شوند.')) return;
    try {
      await api('/auth/me', { method: 'DELETE' });
      state.account = null;
      mountNav();
      toast('حساب حذف شد. مراقب خودت باش 💚', 'ok');
      location.hash = '#/home';
    } catch (e) { toast(e.message, 'error'); }
  };
}

export { styleChip, faNum };
