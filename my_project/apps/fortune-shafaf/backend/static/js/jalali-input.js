/* ورودی تاریخ شمسی — سه انتخاب (سال/ماه/روز) + نمایش میلادیِ معادل، بدون کتابخانهٔ خارجی */
import { esc, faNum, PERSIAN_MONTHS, jStr } from './core.js';

// همان الگوریتم jalaali-js (برای تبدیل زنده در فرم)
const breaks = [-61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210, 1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178];
const div = (a, b) => ~~(a / b);
const mod = (a, b) => a - ~~(a / b) * b;

function jalCal(jy) {
  const bl = breaks.length;
  const gy = jy + 621;
  let leapJ = -14;
  let jp = breaks[0];
  let jump = 0;
  for (let i = 1; i < bl; i += 1) {
    const jm = breaks[i];
    jump = jm - jp;
    if (jy < jm) break;
    leapJ += div(jump, 33) * 8 + div(mod(jump, 33), 4);
    jp = jm;
  }
  let n = jy - jp;
  leapJ += div(n, 33) * 8 + div(mod(n, 33) + 3, 4);
  if (mod(jump, 33) === 4 && jump - n === 4) leapJ += 1;
  const leapG = div(gy, 4) - div((div(gy, 100) + 1) * 3, 4) - 150;
  const march = 20 + leapJ - leapG;
  if (jump - n < 6) n = n - jump + div(jump + 4, 33) * 33;
  let leap = mod(mod(n + 1, 33) - 1, 4);
  if (leap === -1) leap = 4;
  return { leap, gy, march };
}

function g2d(gy, gm, gd) {
  let d = div((gy + div(gm - 8, 6) + 100100) * 1461, 4) + div(153 * mod(gm + 9, 12) + 2, 5) + gd - 34840408;
  d = d - div(div(gy + 100100 + div(gm - 8, 6), 100) * 3, 4) + 752;
  return d;
}

function d2g(jdn) {
  let j = 4 * jdn + 139361631;
  j += div(div(4 * jdn + 183187720, 146097) * 3, 4) * 4 - 3908;
  const i = div(mod(j, 1461), 4) * 5 + 308;
  const gd = div(mod(i, 153), 5) + 1;
  const gm = mod(div(i, 153), 12) + 1;
  const gy = div(j, 1461) - 100100 + div(8 - gm, 6);
  return { gy, gm, gd };
}

export function jalaliToGregorian(jy, jm, jd) {
  const r = jalCal(jy);
  const jdn = g2d(r.gy, 3, r.march) + (jm - 1) * 31 - div(jm, 7) * (jm - 7) + jd - 1;
  return d2g(jdn);
}

export function isLeapJalali(jy) { return jalCal(jy).leap === 0; }
export function monthLength(jy, jm) {
  if (jm <= 6) return 31;
  if (jm <= 11) return 30;
  return isLeapJalali(jy) ? 30 : 29;
}

const pad = (n) => String(n).padStart(2, '0');

/**
 * ساخت ورودی تاریخ شمسی.
 * @param {string} name نام فیلد (value به صورت ۱۳۷۰/۰۱/۰۱ فرستاده می‌شود)
 * @param {object} opts {label, required, default: {jy,jm,jd}, preview: true}
 */
export function jalaliInput(name, opts = {}) {
  const now = new Date();
  const todayJ = window.__todayJalali || { jy: now.getFullYear() - 621, jm: 1, jd: 1 };
  const def = opts.default || { jy: 1370, jm: 1, jd: 1 };
  const years = [];
  for (let y = todayJ.jy; y >= 1300; y -= 1) years.push(y);

  const jm = def.jm;
  const days = monthLength(def.jy, jm);
  const dayOpts = Array.from({ length: days }, (_, i) => i + 1);

  return `
  <div class="field jfield" data-jalali="${esc(name)}">
    <label>${esc(opts.label || 'تاریخ تولد (شمسی)')}${opts.required ? ' <span class="req">*</span>' : ''}</label>
    <div class="jrow">
      <select name="${esc(name)}_jy" aria-label="سال شمسی">
        ${years.map((y) => `<option value="${y}" ${y === def.jy ? 'selected' : ''}>${faNum(y)}</option>`).join('')}
      </select>
      <select name="${esc(name)}_jm" aria-label="ماه شمسی">
        ${PERSIAN_MONTHS.map((m, i) => `<option value="${i + 1}" ${i + 1 === jm ? 'selected' : ''}>${m}</option>`).join('')}
      </select>
      <select name="${esc(name)}_jd" aria-label="روز">
        ${dayOpts.map((d) => `<option value="${d}" ${d === def.jd ? 'selected' : ''}>${faNum(d)}</option>`).join('')}
      </select>
    </div>
    <input type="hidden" name="${esc(name)}" value="" />
    <div class="jpreview" data-preview="${esc(name)}"></div>
    ${opts.help ? `<div class="help">${esc(opts.help)}</div>` : ''}
  </div>`;
}

/** اتصال رفتار زنده به همهٔ ورودی‌های تاریخ شمسی داخل یک ریشه */
export function bindJalali(root) {
  root.querySelectorAll('[data-jalali]').forEach((box) => {
    const name = box.dataset.jalali;
    const ySel = box.querySelector(`[name="${name}_jy"]`);
    const mSel = box.querySelector(`[name="${name}_jm"]`);
    const dSel = box.querySelector(`[name="${name}_jd"]`);
    const hidden = box.querySelector(`[name="${name}"]`);
    const preview = box.querySelector(`[data-preview="${name}"]`);

    const refresh = () => {
      const jy = parseInt(ySel.value, 10);
      const jm = parseInt(mSel.value, 10);
      const maxDay = monthLength(jy, jm);
      const current = parseInt(dSel.value, 10) || 1;

      if (dSel.options.length !== maxDay) {
        dSel.innerHTML = Array.from({ length: maxDay }, (_, i) => i + 1)
          .map((d) => `<option value="${d}" ${d === Math.min(current, maxDay) ? 'selected' : ''}>${faNum(d)}</option>`).join('');
      }
      const jd = parseInt(dSel.value, 10);
      const value = `${jy}/${pad(jm)}/${pad(jd)}`;
      hidden.value = value;

      const g = jalaliToGregorian(jy, jm, jd);
      const gText = `${g.gy}-${pad(g.gm)}-${pad(g.gd)}`;
      const leap = isLeapJalali(jy) ? ' · سال کبیسه' : '';
      preview.innerHTML = `<span class="ok">✓ ${faNum(jd)} ${PERSIAN_MONTHS[jm - 1]} ${faNum(jy)}</span>
        <span class="muted">= ${faNum(gText)} میلادی${leap}</span>`;
      hidden.dataset.gregorian = gText;
    };

    [ySel, mSel, dSel].forEach((el) => el.addEventListener('change', refresh));
    refresh();
  });
}

/** خواندن مقدار شمسی از فرم */
export function readJalali(form, name) {
  const hidden = form.querySelector(`[name="${name}"]`);
  return hidden ? hidden.value : '';
}
