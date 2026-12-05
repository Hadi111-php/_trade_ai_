/* فال شفاف — SPA کوچک با hash router. بدون فریم‌ورک، بدون بیلد. */
const API = '/api';
const app = document.getElementById('app');
const ANON_KEY = 'shafaf_anon_id';

const state = { anonId: null, cards: null, engine: null };

/* ---------------- ابزارها ---------------- */
const field = (form, name) => form.querySelector(`[name="${name}"]`);

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function faNum(n) {
  return String(n).replace(/\d/g, (d) => '۰۱۲۳۴۵۶۷۸۹'[d]);
}

function setLoading(text = 'در حال بارگذاری…') {
  app.innerHTML = `<div class="loading">${esc(text)}</div>`;
}

async function api(path, options = {}) {
  const res = await fetch(API + path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!res.ok) {
    let msg = 'خطا در ارتباط با سرور';
    try {
      const body = await res.json();
      msg = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail);
    } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

function getAnonId() {
  let id = localStorage.getItem(ANON_KEY);
  if (!id) {
    id = crypto.getRandomValues(new Uint8Array(8)).reduce((a, b) => a + b.toString(16).padStart(2, '0'), '');
    localStorage.setItem(ANON_KEY, id);
  }
  return id;
}

function setActiveNav(route) {
  document.querySelectorAll('.nav a').forEach((a) => {
    a.classList.toggle('active', a.dataset.route === route);
  });
  document.body.classList.remove('nav-open');
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function errorBox(msg) {
  return `<div class="note danger">⚠️ ${esc(msg)}</div>`;
}

/* ---------------- صفحات ---------------- */
const pages = {};

pages.home = async () => {
  let health = {};
  try { health = await api('/health'); } catch (_) {}
  return `
    <section class="hero">
      <h1>فال، تاروت و طالع‌بینی — شفاف و بی‌ترس</h1>
      <p>
        اینجا هیچ پیش‌بینی قطعی، هیچ ترس‌فروشی و هیچ پرداختی وجود ندارد.
        عددها و موقعیت‌های نجومی واقعی محاسبه می‌شوند، ولی معنایشان فقط <strong>سرگرمی</strong> است.
      </p>
      <a class="btn" href="#/daily" style="text-decoration:none">🎲 فال امروز من</a>
      <a class="btn ghost" href="#/education" style="text-decoration:none;margin-inline-start:8px">🛡️ آموزش ضدکلاهبرداری</a>
    </section>

    <div class="grid" style="margin-top:26px">
      <a class="tile" href="#/daily"><div class="emoji">🌤️</div><h3>فال روزانه</h3><p>یک پیام کوتاه و شاد برای امروز — کاملاً محلی و رایگان.</p></a>
      <a class="tile" href="#/tarot"><div class="emoji">🃏</div><h3>تاروت</h3><p>یک یا سه کارت از دست Rider-Waite-Smith با معنی رو‌به‌رو و برگشته.</p></a>
      <a class="tile" href="#/numerology"><div class="emoji">🔢</div><h3>عددشناسی</h3><p>مسیر زندگی، بیان، روح و شخصیت — فیثاغورثی و کلدانی.</p></a>
      <a class="tile" href="#/abjad"><div class="emoji">✒️</div><h3>ابجد</h3><p>ارزش صغیر و کبیر نام، با پشتیبانی کامل از حروف فارسی.</p></a>
      <a class="tile" href="#/astro"><div class="emoji">🪐</div><h3>طالع‌بینی</h3><p>برج خورشید و ماه، طالع، جنبه‌ها و زودیاک چینی.</p></a>
      <a class="tile" href="#/education"><div class="emoji">🛡️</div><h3>آموزش ضدکلاهبرداری</h3><p>هفت مقاله برای شناختن تلهٔ ترس‌فروشی و مسیر شکایت.</p></a>
    </div>

    <div class="grid-2" style="margin-top:26px">
      <div class="card">
        <h2>چه چیزی <em>هست</em> و چه چیزی <em>نیست</em></h2>
        <p class="muted">این تفکیک، ستون فقرات محصول است.</p>
        <ul>
          <li>✅ سرگرمی شاد، بدون ترس</li>
          <li>✅ محاسبات نجومی و عددی واقعی</li>
          <li>✅ آموزش تشخیص کلاهبرداری</li>
          <li>❌ پیش‌بینی آینده</li>
          <li>❌ درمان، توصیهٔ مالی یا حقوقی</li>
          <li>❌ طلسم، بخت‌گشایی، فال خصوصی</li>
        </ul>
      </div>
      <div class="card">
        <h2>حریم خصوصی</h2>
        <p>برای فال روزانه فقط یک شناسهٔ ناشناس تصادفی در مرورگر تو نگه داشته می‌شود. تاریخ تولد و نام، بعد از محاسبه ذخیره نمی‌شوند.</p>
        <p class="muted">موتور نجومی فعال: <code>${esc(health.astro_engine || '…')}</code> · کارت‌ها: ${faNum(health.tarot_cards || 0)} · مقاله‌ها: ${faNum(health.education_posts || 0)}</p>
        <button class="btn ghost" id="forget">حذف شناسهٔ من</button>
      </div>
    </div>
  `;
};

pages.daily = async () => {
  const anonId = getAnonId();
  let data = null;
  try { data = await api(`/fortune/daily?anon_id=${encodeURIComponent(anonId)}`); } catch (e) {}

  return `
    <section class="hero" style="text-align:start;padding-top:10px">
      <h1 style="font-size:30px">🌤️ فال امروز</h1>
      <p style="margin:0">برای همین شناسهٔ ناشناس، امروز ثابت است — و فردا دوباره تازه می‌شود.</p>
    </section>
    ${data ? dailyView(data) : errorBox('فال الان در دسترس نیست.')}
    <div class="card" style="margin-top:20px">
      <h3>شناسهٔ ناشناس تو</h3>
      <p class="muted"><code>${esc(anonId)}</code> — فقط برای ثابت ماندن فال امروز. هیچ اطلاعات شخصی ذخیره نمی‌شود.</p>
      <button class="btn ghost" id="newAnon">شناسهٔ تازه بساز</button>
    </div>
  `;
};

function dailyView(d) {
  return `
    <div class="card result">
      <div class="chip">${esc(d.theme)}</div>
      <div class="chip">${esc(d.date)}</div>
      <h2 style="margin:10px 0 6px">${esc(d.message)}</h2>
      <div class="grid" style="margin-top:16px">
        <div class="metric"><div class="value">${esc(d.color)}</div><div class="label">رنگ روز</div></div>
        <div class="metric"><div class="value">${esc(d.mood)}</div><div class="label">حال‌وهوا</div></div>
        <div class="metric"><div class="value">${esc(d.element)}</div><div class="label">عنصر</div></div>
        <div class="metric"><div class="value">${d.lucky_numbers.map(faNum).join(' · ')}</div><div class="label">عددهای روز</div></div>
      </div>
      <div style="margin-top:16px">
        <div class="muted" style="display:flex;justify-content:space-between"><span>انرژی روز</span><span>${faNum(d.energy)}٪</span></div>
        <div class="energy-bar"><div style="width:${d.energy}%"></div></div>
      </div>
      <p style="margin-top:16px;color:#d9d3f7">«${esc(d.affirmation)}»</p>
      <div class="note">${esc(d.disclaimer)}</div>
    </div>
  `;
}

pages.tarot = async () => {
  if (!state.cards) {
    try {
      const res = await api('/fortune/tarot/cards?limit=78');
      state.cards = res.cards;
    } catch (_) { state.cards = []; }
  }
  return `
    <section class="hero" style="text-align:start;padding-top:10px">
      <h1 style="font-size:30px">🃏 تاروت</h1>
      <p style="margin:0">کارت‌ها را به‌عنوان آینه ببین، نه پیش‌بینی. انتخاب کاملاً تصادفی و امن است.</p>
    </section>
    <div class="card">
      <form id="tarotForm">
        <div class="row">
          <label class="field">نوع پخش
            <select name="spread">
              <option value="three">سه کارت — گذشته / حال / آینده</option>
              <option value="single">یک کارت — پیام امروز</option>
              <option value="yes_no">یک کارت — بله/خیر سرگرمی</option>
            </select>
          </label>
          <label class="field">(اختیاری) موضوعی که در ذهنت است
            <input name="question" maxlength="300" placeholder="مثلاً: روی چه چیزی تمرکز کنم؟" />
          </label>
        </div>
        <button class="btn" type="submit">کارت بکش ✨</button>
      </form>
      <div id="tarotOut"></div>
    </div>
    <div class="card" style="margin-top:20px">
      <h3>کاتالوگ ۷۸ کارت</h3>
      <p class="muted">دیتاست: Taro's Tarot (CC BY 4.0) · تصاویر: Rider-Waite-Smith 1909، مالکیت عمومی.</p>
      <div class="tarot-cards" id="catalog"></div>
    </div>
  `;
};

function tarotCardsHtml(cards) {
  return `<div class="tarot-cards">${cards.map((c, i) => `
    <article class="tarot-card ${c.orientation === 'reversed' ? 'reversed' : ''}" style="animation-delay:${i * 90}ms">
      <img src="${esc(c.image)}" alt="${esc(c.name)}" loading="lazy" />
      <div class="body">
        <div class="pos">${esc(c.position)} · ${c.orientation === 'reversed' ? 'برگشته' : 'رو‌به‌رو'}</div>
        <h3>${esc(c.name)}</h3>
        <p>${esc(c.meaning)}</p>
        <div class="muted">${c.keywords.slice(0, 4).map((k) => `<span class="chip">${esc(k)}</span>`).join('')}</div>
      </div>
    </article>`).join('')}</div>`;
}

pages.numerology = async () => `
  <section class="hero" style="text-align:start;padding-top:10px">
    <h1 style="font-size:30px">🔢 عددشناسی</h1>
    <p style="margin:0">اعداد اصلی ۱۱، ۲۲ و ۳۳ کاهش داده نمی‌شوند. تاریخ تولد و نام ذخیره نمی‌شوند.</p>
  </section>
  <div class="card">
    <form id="numForm">
      <div class="row">
        <label class="field">تاریخ تولد (میلادی)
          <input type="date" name="birth_date" required min="1900-01-01" />
        </label>
        <label class="field">نام کامل (فارسی یا لاتین)
          <input name="full_name" required maxlength="120" placeholder="مثلاً: علی رضایی" />
        </label>
        <label class="field">سیستم
          <select name="system">
            <option value="pythagorean">فیثاغورثی</option>
            <option value="chaldean">کلدانی</option>
          </select>
        </label>
      </div>
      <button class="btn" type="submit">محاسبه کن 🔎</button>
    </form>
    <div id="numOut"></div>
  </div>
`;

pages.abjad = async () => `
  <section class="hero" style="text-align:start;padding-top:10px">
    <h1 style="font-size:30px">✒️ ابجد</h1>
    <p style="margin:0">حروف پ، چ، ژ، گ در چینش ابجد جایگاه ندارند و ساقط (صفر) شمرده می‌شوند.</p>
  </section>
  <div class="card">
    <form id="abjadForm">
      <label class="field">نام
        <input name="name" required maxlength="120" placeholder="مثلاً: علی رضایی" />
      </label>
      <button class="btn" type="submit">محاسبه کن ✒️</button>
    </form>
    <div id="abjadOut"></div>
  </div>
`;

pages.astro = async () => {
  let engine = {};
  try { engine = await api('/astrology/engine'); } catch (_) {}
  return `
  <section class="hero" style="text-align:start;padding-top:10px">
    <h1 style="font-size:30px">🪐 طالع‌بینی</h1>
    <p style="margin:0">موقعیت سیارات واقعی محاسبه می‌شود؛ تفسیر آن فقط سرگرمی است.</p>
  </section>
  <div class="card">
    <form id="astroForm">
      <div class="row">
        <label class="field">تاریخ تولد (میلادی)
          <input type="date" name="birth_date" required min="1900-01-01" />
        </label>
        <label class="field">ساعت تولد (اختیاری)
          <input type="time" name="birth_time" />
        </label>
        <label class="field">اختلاف با UTC
          <input type="number" name="utc_offset" value="3.5" step="0.5" min="-12" max="14" />
        </label>
        <label class="field">عرض جغرافیایی
          <input type="number" name="lat" value="35.6892" step="0.0001" />
        </label>
        <label class="field">طول جغرافیایی
          <input type="number" name="lon" value="51.389" step="0.0001" />
        </label>
      </div>
      <button class="btn" type="submit">چارت من را بساز 🌌</button>
    </form>
    <div class="note" style="margin-top:14px">
      موتور فعال: <code>${esc(engine.active || '…')}</code> — ${esc(engine.upgrade || '')}
    </div>
    <div id="astroOut"></div>
  </div>
  <div class="card" style="margin-top:20px">
    <h3>زودیاک چینی</h3>
    <form id="chineseForm">
      <div class="row">
        <label class="field">تاریخ تولد
          <input type="date" name="birth_date" required min="1900-01-01" />
        </label>
      </div>
      <button class="btn ghost" type="submit">حیوان من 🐉</button>
    </form>
    <div id="chineseOut"></div>
  </div>
  `;
};

pages.education = async () => {
  let posts = [];
  try { posts = await api('/education/posts'); } catch (_) {}
  return `
    <section class="hero" style="text-align:start;padding-top:10px">
      <h1 style="font-size:30px">🛡️ آموزش ضدکلاهبرداری</h1>
      <p style="margin:0">هفت مقالهٔ کوتاه برای شناختن تلهٔ ترس‌فروشی، حقوق خودت و مسیر شکایت.</p>
    </section>
    <div class="grid">
      ${posts.map((p) => `
        <a class="tile" href="#/education/${encodeURIComponent(p.slug)}">
          <div class="emoji">${p.category === 'scam' ? '🚨' : p.category === 'legal' ? '⚖️' : p.category === 'rights' ? '🔐' : '🧭'}</div>
          <h3>${esc(p.title)}</h3>
          <p>${esc(p.summary)}</p>
        </a>`).join('') || errorBox('مقاله‌ها در دسترس نیستند.')}
    </div>
    <div class="card" style="margin-top:20px">
      <h3>اگر همین حالا در خطر هستی</h3>
      <p>اورژانس اجتماعی <strong>۱۲۳</strong> · پلیس <strong>۱۱۰</strong> · اورژانس <strong>۱۱۵</strong></p>
      <p class="muted">این سایت فقط سرگرمی است و جای کمک تخصصی را نمی‌گیرد.</p>
    </div>
  `;
};

pages.article = async (slug) => {
  let post;
  try { post = await api(`/education/posts/${encodeURIComponent(slug)}`); } catch (e) { return errorBox('مقاله پیدا نشد.'); }
  return `
    <article class="article">
      <a href="#/education">← بازگشت به مقاله‌ها</a>
      <h1>${esc(post.title)}</h1>
      <p class="muted">${esc(post.summary)}</p>
      ${miniMarkdown(post.body)}
      <div class="note warn" style="margin-top:24px">🎲 این مقاله آموزشی است، نه مشاورهٔ حقوقی. برای پروندهٔ واقعی با وکیل مشورت کن.</div>
    </article>
  `;
};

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
    if (line.startsWith('### ')) { closeList(); html += `<h3>${line.slice(4)}</h3>`; continue; }
    if (line.startsWith('> ')) { closeList(); html += `<blockquote>${line.slice(2)}</blockquote>`; continue; }
    const ol = line.match(/^(\d+)\.\s+(.*)$/);
    if (ol) {
      if (!inList || !ordered) { closeList(); html += '<ol>'; inList = true; ordered = true; }
      html += `<li>${ol[2]}</li>`; continue;
    }
    if (line.startsWith('- ')) {
      if (!inList || ordered) { closeList(); html += '<ul>'; inList = true; ordered = false; }
      html += `<li>${line.slice(2)}</li>`; continue;
    }
    closeList();
    html += `<p>${line.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\[(.+?)\]\((https?:\/\/[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')}</p>`;
  }
  closeList();
  return html;
}

pages.report = async () => `
  <section class="hero" style="text-align:start;padding-top:10px">
    <h1 style="font-size:30px">🕊️ گزارش ناشناس</h1>
    <p style="margin:0">اگر با ترس‌فروشی، فال‌بازی کلاهبردارانه یا آزار روبه‌رو شدی، اینجا بدون هیچ شناسه‌ای گزارش بده.</p>
  </section>
  <div class="grid-2">
    <div class="card">
      <h3>چه چیزی ذخیره می‌شود؟</h3>
      <ul>
        <li>دستهٔ گزارش و متن تو</li>
        <li>تاریخ ثبت</li>
      </ul>
      <h3>چه چیزی ذخیره <em>نمی‌شود</em>؟</h3>
      <ul>
        <li>نام، ایمیل، شماره تلفن، IP</li>
        <li>شناسهٔ کاربری یا کوکی ردیابی</li>
      </ul>
      <div class="note">ایمیل، شماره تلفن، شماره کارت و لینک‌ها به‌صورت خودکار از متن حذف می‌شوند.</div>
    </div>
    <div class="card">
      <form id="reportForm">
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
          <textarea name="description" required minlength="10" maxlength="3000" placeholder="چه اتفاقی افتاد؟ لطفاً نام و اطلاعات شخصی دیگران را ننویس."></textarea>
        </label>
        <button class="btn" type="submit">ثبت ناشناس 🕊️</button>
      </form>
      <div id="reportOut"></div>
    </div>
  </div>
`;

/* ---------------- روتر ---------------- */
const routes = [
  [/^\/?$/, () => pages.home()],
  [/^\/home$/, () => pages.home()],
  [/^\/daily$/, () => pages.daily()],
  [/^\/tarot$/, () => pages.tarot()],
  [/^\/numerology$/, () => pages.numerology()],
  [/^\/abjad$/, () => pages.abjad()],
  [/^\/astro$/, () => pages.astro()],
  [/^\/education$/, () => pages.education()],
  [/^\/education\/(.+)$/, (m) => pages.article(decodeURIComponent(m[1]))],
  [/^\/report$/, () => pages.report()],
];

async function render() {
  const hash = location.hash.replace(/^#/, '') || '/';
  const routeName = hash.split('/')[1] || 'home';
  setActiveNav(routeName);
  setLoading();

  const match = routes.find(([re]) => re.test(hash));
  try {
    app.innerHTML = match ? await match[1](hash.match(match[0])) : `<div class="note warn">صفحه پیدا نشد. <a href="#/home">خانه</a></div>`;
    bindPage(routeName);
  } catch (e) {
    app.innerHTML = errorBox(e.message);
  }
}

/* ---------------- اتصال رویدادها ---------------- */
function bindPage(route) {
  const forget = document.getElementById('forget');
  if (forget) forget.onclick = () => { localStorage.removeItem(ANON_KEY); toast('شناسهٔ ناشناس پاک شد.'); };

  const newAnon = document.getElementById('newAnon');
  if (newAnon) newAnon.onclick = () => { localStorage.removeItem(ANON_KEY); render(); };

  const tarotForm = document.getElementById('tarotForm');
  if (tarotForm) {
    const catalog = document.getElementById('catalog');
    if (catalog && state.cards?.length) {
      catalog.innerHTML = state.cards.slice(0, 22).map((c) => `
        <article class="tarot-card">
          <img src="${esc(c.image)}" alt="${esc(c.name)}" loading="lazy" />
          <div class="body"><h3>${esc(c.name)}</h3><p class="muted">${esc(c.keywords.slice(0, 3).join(' · '))}</p></div>
        </article>`).join('');
    }
    tarotForm.onsubmit = async (ev) => {
      ev.preventDefault();
      const out = document.getElementById('tarotOut');
      const btn = tarotForm.querySelector('button');
      btn.disabled = true; out.innerHTML = '<div class="loading">کارت‌ها در حال چرخیدن…</div>';
      try {
        const data = await api('/fortune/tarot', {
          method: 'POST',
          body: JSON.stringify({ spread: field(tarotForm, 'spread').value, question: field(tarotForm, 'question').value || null }),
        });
        out.innerHTML = `<div class="result">${tarotCardsHtml(data.cards)}
          <div class="note" style="margin-top:16px">${esc(data.interpretation)}</div>
          <div class="note warn">${esc(data.disclaimer)}</div></div>`;
      } catch (e) {
        out.innerHTML = errorBox(e.message);
      } finally { btn.disabled = false; }
    };
  }

  const numForm = document.getElementById('numForm');
  if (numForm) {
    numForm.onsubmit = async (ev) => {
      ev.preventDefault();
      const out = document.getElementById('numOut');
      const btn = numForm.querySelector('button');
      btn.disabled = true; out.innerHTML = '<div class="loading">در حال محاسبه…</div>';
      try {
        const data = await api('/fortune/numerology', {
          method: 'POST',
          body: JSON.stringify({
            birth_date: field(numForm, 'birth_date').value,
            full_name: field(numForm, 'full_name').value,
            system: field(numForm, 'system').value,
          }),
        });
        const r = data.result;
        out.innerHTML = `<div class="result">
          <div class="grid">
            ${[['مسیر زندگی', r.life_path], ['بیان', r.expression], ['روح', r.soul_urge], ['شخصیت', r.personality], ['نگرش', r.attitude], ['بلوغ', r.maturity]]
              .map(([label, v]) => `<div class="metric"><div class="value">${faNum(v)}</div><div class="label">${label}</div></div>`).join('')}
          </div>
          <p style="margin-top:16px">${esc(data.interpretation)}</p>
          <div class="note">${esc(r.note)}</div>
          <div class="note warn">${esc(data.disclaimer)}</div>
        </div>`;
      } catch (e) { out.innerHTML = errorBox(e.message); }
      finally { btn.disabled = false; }
    };
  }

  const abjadForm = document.getElementById('abjadForm');
  if (abjadForm) {
    abjadForm.onsubmit = async (ev) => {
      ev.preventDefault();
      const out = document.getElementById('abjadOut');
      const btn = abjadForm.querySelector('button');
      btn.disabled = true; out.innerHTML = '<div class="loading">در حال محاسبه…</div>';
      try {
        const data = await api('/fortune/abjad', { method: 'POST', body: JSON.stringify({ name: field(abjadForm, 'name').value }) });
        const r = data.result;
        out.innerHTML = `<div class="result">
          <div class="row">
            <div class="metric"><div class="value">${faNum(r.kabir.total)}</div><div class="label">ابجد کبیر</div></div>
            <div class="metric"><div class="value">${faNum(r.kabir.reduced)}</div><div class="label">کبیر (کاهش‌یافته)</div></div>
            <div class="metric"><div class="value">${faNum(r.saghir.total)}</div><div class="label">ابجد صغیر</div></div>
            <div class="metric"><div class="value">${faNum(r.saghir.reduced)}</div><div class="label">صغیر (کاهش‌یافته)</div></div>
          </div>
          <div style="margin-top:14px">${r.letters.map((l) => `<span class="chip">${esc(l.letter)} = ${faNum(l.kabir)}/${faNum(l.saghir)}</span>`).join('')}</div>
          <p style="margin-top:14px">${esc(data.interpretation)}</p>
          ${r.saghit_letters_found.length ? `<div class="note warn">این حروف ساقط‌اند: ${r.saghit_letters_found.map(esc).join('، ')}</div>` : ''}
          <div class="note warn">${esc(data.disclaimer)}</div>
        </div>`;
      } catch (e) { out.innerHTML = errorBox(e.message); }
      finally { btn.disabled = false; }
    };
  }

  const astroForm = document.getElementById('astroForm');
  if (astroForm) {
    astroForm.onsubmit = async (ev) => {
      ev.preventDefault();
      const out = document.getElementById('astroOut');
      const btn = astroForm.querySelector('button');
      btn.disabled = true; out.innerHTML = '<div class="loading">در حال محاسبهٔ آسمان…</div>';
      try {
        const data = await api('/astrology/chart', {
          method: 'POST',
          body: JSON.stringify({
            birth_date: field(astroForm, 'birth_date').value,
            birth_time: field(astroForm, 'birth_time').value || null,
            utc_offset: parseFloat(field(astroForm, 'utc_offset').value),
            lat: parseFloat(field(astroForm, 'lat').value),
            lon: parseFloat(field(astroForm, 'lon').value),
          }),
        });
        const c = data.chart;
        out.innerHTML = `<div class="result">
          <div class="grid">
            <div class="metric"><div class="value">${esc(c.sun_sign)}</div><div class="label">برج خورشید</div></div>
            <div class="metric"><div class="value">${esc(c.moon_sign)}</div><div class="label">برج ماه</div></div>
            <div class="metric"><div class="value">${esc(c.ascendant_sign)}</div><div class="label">طالع</div></div>
            <div class="metric"><div class="value">${faNum(c.aspects.length)}</div><div class="label">جنبهٔ اصلی</div></div>
          </div>
          <h3 style="margin-top:20px">موقعیت سیارات</h3>
          <div class="grid">
            ${Object.values(c.planets).map((p) => `
              <div class="metric"><div class="value" style="font-size:18px">${esc(p.name_fa)} ${esc(p.glyph)}</div>
              <div class="label">${esc(p.sign_fa)} · ${faNum(p.degree)}°</div></div>`).join('')}
          </div>
          <h3 style="margin-top:20px">جنبه‌ها</h3>
          <div>${c.aspects.slice(0, 12).map((a) => `<span class="chip">${esc(a.between[0])} ${esc(a.aspect_fa)} ${esc(a.between[1])} (${faNum(a.orb)}°)</span>`).join('') || '<span class="muted">جنبه‌ای با این orb پیدا نشد.</span>'}</div>
          <p style="margin-top:16px">${esc(data.interpretation)}</p>
          ${c.assumed_time ? '<div class="note warn">ساعت تولد وارد نشده؛ طالع تقریبی است.</div>' : ''}
          <div class="note">${esc(c.note)}</div>
          <div class="note warn">${esc(data.disclaimer)}</div>
        </div>`;
      } catch (e) { out.innerHTML = errorBox(e.message); }
      finally { btn.disabled = false; }
    };

    const chineseForm = document.getElementById('chineseForm');
    chineseForm.onsubmit = async (ev) => {
      ev.preventDefault();
      const out = document.getElementById('chineseOut');
      try {
        const data = await api('/astrology/chinese-zodiac', {
          method: 'POST',
          body: JSON.stringify({ birth_date: field(chineseForm, 'birth_date').value }),
        });
        const r = data.result;
        out.innerHTML = `<div class="result">
          <div class="grid">
            <div class="metric"><div class="value">${esc(r.emoji)}</div><div class="label">${esc(r.animal_fa)} (${esc(r.animal_en)})</div></div>
            <div class="metric"><div class="value">${esc(r.element_fa)}</div><div class="label">عنصر</div></div>
            <div class="metric"><div class="value">${esc(r.ganzhi)}</div><div class="label">گان‌ژی</div></div>
          </div>
          <p style="margin-top:14px">${esc(data.interpretation)}</p>
          <div class="note">${esc(r.note)}</div>
        </div>`;
      } catch (e) { out.innerHTML = errorBox(e.message); }
    };
  }

  const reportForm = document.getElementById('reportForm');
  if (reportForm) {
    reportForm.onsubmit = async (ev) => {
      ev.preventDefault();
      const out = document.getElementById('reportOut');
      const btn = reportForm.querySelector('button');
      btn.disabled = true; out.innerHTML = '<div class="loading">در حال ثبت…</div>';
      try {
        const data = await api('/report', {
          method: 'POST',
          body: JSON.stringify({ category: field(reportForm, 'category').value, description: field(reportForm, 'description').value }),
        });
        out.innerHTML = `<div class="note" style="margin-top:16px">✅ ${esc(data.message)}<br />
          <span class="muted">فیلدهای ذخیره‌شده: ${data.stored_fields.map(esc).join('، ')}</span></div>`;
        reportForm.reset();
      } catch (e) { out.innerHTML = errorBox(e.message); }
      finally { btn.disabled = false; }
    };
  }
}

function toast(msg) {
  const el = document.createElement('div');
  el.className = 'note';
  el.style.cssText = 'position:fixed;bottom:22px;left:50%;transform:translateX(-50%);z-index:99';
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 2600);
}

window.addEventListener('hashchange', render);
window.addEventListener('DOMContentLoaded', render);
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(() => {}));
}
