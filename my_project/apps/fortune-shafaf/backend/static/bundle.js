(() => {
  // js/core.js
  var API = "/api";
  var state = {
    account: null,
    modules: [],
    jalaliToday: null
  };
  var esc = (s) => String(s != null ? s : "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  var faNum = (n) => String(n != null ? n : "").replace(/\d/g, (d) => "\u06F0\u06F1\u06F2\u06F3\u06F4\u06F5\u06F6\u06F7\u06F8\u06F9"[d]);
  var field = (form, name) => form.querySelector(`[name="${name}"]`);
  var PERSIAN_MONTHS = [
    "\u0641\u0631\u0648\u0631\u062F\u06CC\u0646",
    "\u0627\u0631\u062F\u06CC\u0628\u0647\u0634\u062A",
    "\u062E\u0631\u062F\u0627\u062F",
    "\u062A\u06CC\u0631",
    "\u0645\u0631\u062F\u0627\u062F",
    "\u0634\u0647\u0631\u06CC\u0648\u0631",
    "\u0645\u0647\u0631",
    "\u0622\u0628\u0627\u0646",
    "\u0622\u0630\u0631",
    "\u062F\u06CC",
    "\u0628\u0647\u0645\u0646",
    "\u0627\u0633\u0641\u0646\u062F"
  ];
  function toast(msg, kind = "info") {
    const el = document.createElement("div");
    el.className = `toast toast-${kind}`;
    el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(() => el.classList.add("show"), 10);
    setTimeout(() => {
      el.classList.remove("show");
      setTimeout(() => el.remove(), 300);
    }, 2800);
  }
  function errorBox(msg) {
    return `<div class="note danger">\u26A0\uFE0F ${esc(msg)}</div>`;
  }
  function spinner(text = "\u062F\u0631 \u062D\u0627\u0644 \u0628\u0627\u0631\u06AF\u0630\u0627\u0631\u06CC\u2026") {
    return `<div class="loading"><span class="dot"></span> ${esc(text)}</div>`;
  }
  async function api(path, options = {}) {
    const res = await fetch(API + path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      ...options
    });
    if (res.status === 204) return null;
    const text = await res.text();
    let body = null;
    try {
      body = text ? JSON.parse(text) : null;
    } catch (_) {
      body = text;
    }
    if (!res.ok) {
      let msg = "\u062E\u0637\u0627 \u062F\u0631 \u0627\u0631\u062A\u0628\u0627\u0637 \u0628\u0627 \u0633\u0631\u0648\u0631";
      const detail = body && body.detail;
      if (typeof detail === "string") msg = detail;
      else if (Array.isArray(detail) && detail.length) {
        msg = detail.map((d) => {
          const where = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : "";
          return `${where ? where + ": " : ""}${d.msg}`;
        }).join(" \xB7 ");
      }
      const err = new Error(msg);
      err.status = res.status;
      err.body = body;
      throw err;
    }
    return body;
  }
  function toJalali(dateObj) {
    let gy = dateObj.getFullYear();
    let gm = dateObj.getMonth() + 1;
    let gd = dateObj.getDate();
    const g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
    let jy = gy <= 1600 ? 0 : 979;
    gy -= gy <= 1600 ? 621 : 1600;
    const gy2 = gm > 2 ? gy + 1 : gy;
    let days = 365 * gy + Math.floor((gy2 + 3) / 4) - Math.floor((gy2 + 99) / 100) + Math.floor((gy2 + 399) / 400) - 80 + gd + g_d_m[gm - 1];
    jy += 33 * Math.floor(days / 12053);
    days %= 12053;
    jy += 4 * Math.floor(days / 1461);
    days %= 1461;
    if (days > 365) {
      jy += Math.floor((days - 1) / 365);
      days = (days - 1) % 365;
    }
    const jm = days < 186 ? 1 + Math.floor(days / 31) : 7 + Math.floor((days - 186) / 30);
    const jd = 1 + (days < 186 ? days % 31 : (days - 186) % 30);
    return { jy, jm, jd };
  }
  function jalaliToday() {
    const { jy, jm, jd } = toJalali(/* @__PURE__ */ new Date());
    return { jy, jm, jd, text: `${jd} ${PERSIAN_MONTHS[jm - 1]} ${jy}` };
  }
  async function loadSession() {
    try {
      const data = await api("/auth/session");
      state.account = data.authenticated ? data.account : null;
    } catch (_) {
      state.account = null;
    }
    return state.account;
  }
  async function loadModules() {
    try {
      state.modules = await api("/modules");
    } catch (_) {
      state.modules = [];
    }
    return state.modules;
  }
  function metric(value, label, sub = "") {
    return `<div class="metric"><div class="value">${value}</div><div class="label">${label}</div>${sub ? `<div class="sub">${sub}</div>` : ""}</div>`;
  }
  function styleChip(style) {
    const labels = { poetic: "\u0634\u0627\u0639\u0631\u0627\u0646\u0647", warm: "\u06AF\u0631\u0645", playful: "\u0628\u0627\u0632\u06CC\u06AF\u0648\u0634", concise: "\u06A9\u0648\u062A\u0627\u0647", story: "\u0631\u0648\u0627\u06CC\u062A", practical: "\u06A9\u0627\u0631\u0628\u0631\u062F\u06CC", auto: "\u062E\u0648\u062F\u06A9\u0627\u0631" };
    return `<span class="chip chip-style">${esc(labels[style] || style || "\u062E\u0648\u062F\u06A9\u0627\u0631")}</span>`;
  }
  function navHtml() {
    const a = state.account;
    return `
  <nav class="nav" aria-label="\u0645\u0646\u0648\u06CC \u0627\u0635\u0644\u06CC">
    <a href="#/home" data-route="home">\u062E\u0627\u0646\u0647</a>
    <a href="#/modules" data-route="modules">\u0645\u0627\u0698\u0648\u0644\u200C\u0647\u0627</a>
    ${a ? `<a href="#/dashboard" data-route="dashboard">\u062F\u0627\u0634\u0628\u0648\u0631\u062F \u0645\u0646</a>` : ""}
    <a href="#/education" data-route="education">\u0622\u0645\u0648\u0632\u0634</a>
    <a href="#/report" data-route="report">\u06AF\u0632\u0627\u0631\u0634</a>
    ${a && a.is_admin ? `<a href="#/admin" data-route="admin">\u067E\u0646\u0644 \u0627\u062F\u0645\u06CC\u0646</a>` : ""}
  </nav>
  <div class="userbox">
    ${a ? `<a class="user-chip" href="#/profile" title="\u067E\u0631\u0648\u0641\u0627\u06CC\u0644"><span class="avatar">${esc((a.first_name || "\u061F")[0])}</span><span>${esc(a.first_name)}</span></a>
         <button class="btn ghost small" id="logoutBtn">\u062E\u0631\u0648\u062C</button>` : `<a class="btn small" href="#/login">\u0648\u0631\u0648\u062F</a><a class="btn ghost small" href="#/register">\u062B\u0628\u062A\u200C\u0646\u0627\u0645</a>`}
  </div>`;
  }
  function mountNav() {
    const host = document.getElementById("topbar");
    if (!host) return;
    host.innerHTML = `
    <a class="brand" href="#/home"><span class="brand-mark">\u2726</span><span>\u0641\u0627\u0644 \u0634\u0641\u0627\u0641</span></a>
    ${navHtml()}
    <button class="menu-btn" aria-label="\u0645\u0646\u0648" id="menuBtn">\u2630</button>`;
    document.getElementById("menuBtn").onclick = () => document.body.classList.toggle("nav-open");
    const logout = document.getElementById("logoutBtn");
    if (logout) logout.onclick = async () => {
      await api("/auth/logout", { method: "POST" }).catch(() => {
      });
      state.account = null;
      toast("\u062E\u0627\u0631\u062C \u0634\u062F\u06CC. \u0628\u0647 \u0627\u0645\u06CC\u062F \u062F\u06CC\u062F\u0627\u0631 \u{1F319}", "ok");
      location.hash = "#/home";
      mountNav();
    };
  }
  function setActiveNav(route) {
    document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.route === route));
    document.body.classList.remove("nav-open");
  }

  // js/jalali-input.js
  var breaks = [-61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210, 1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178];
  var div = (a, b) => ~~(a / b);
  var mod = (a, b) => a - ~~(a / b) * b;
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
  function jalaliToGregorian(jy, jm, jd) {
    const r = jalCal(jy);
    const jdn = g2d(r.gy, 3, r.march) + (jm - 1) * 31 - div(jm, 7) * (jm - 7) + jd - 1;
    return d2g(jdn);
  }
  function isLeapJalali(jy) {
    return jalCal(jy).leap === 0;
  }
  function monthLength(jy, jm) {
    if (jm <= 6) return 31;
    if (jm <= 11) return 30;
    return isLeapJalali(jy) ? 30 : 29;
  }
  var pad = (n) => String(n).padStart(2, "0");
  function jalaliInput(name, opts = {}) {
    const now = /* @__PURE__ */ new Date();
    const todayJ = window.__todayJalali || { jy: now.getFullYear() - 621, jm: 1, jd: 1 };
    const def = opts.default || { jy: 1370, jm: 1, jd: 1 };
    const years = [];
    for (let y = todayJ.jy; y >= 1300; y -= 1) years.push(y);
    const jm = def.jm;
    const days = monthLength(def.jy, jm);
    const dayOpts = Array.from({ length: days }, (_, i) => i + 1);
    return `
  <div class="field jfield" data-jalali="${esc(name)}">
    <label>${esc(opts.label || "\u062A\u0627\u0631\u06CC\u062E \u062A\u0648\u0644\u062F (\u0634\u0645\u0633\u06CC)")}${opts.required ? ' <span class="req">*</span>' : ""}</label>
    <div class="jrow">
      <select name="${esc(name)}_jy" aria-label="\u0633\u0627\u0644 \u0634\u0645\u0633\u06CC">
        ${years.map((y) => `<option value="${y}" ${y === def.jy ? "selected" : ""}>${faNum(y)}</option>`).join("")}
      </select>
      <select name="${esc(name)}_jm" aria-label="\u0645\u0627\u0647 \u0634\u0645\u0633\u06CC">
        ${PERSIAN_MONTHS.map((m, i) => `<option value="${i + 1}" ${i + 1 === jm ? "selected" : ""}>${m}</option>`).join("")}
      </select>
      <select name="${esc(name)}_jd" aria-label="\u0631\u0648\u0632">
        ${dayOpts.map((d) => `<option value="${d}" ${d === def.jd ? "selected" : ""}>${faNum(d)}</option>`).join("")}
      </select>
    </div>
    <input type="hidden" name="${esc(name)}" value="" />
    <div class="jpreview" data-preview="${esc(name)}"></div>
    ${opts.help ? `<div class="help">${esc(opts.help)}</div>` : ""}
  </div>`;
  }
  function bindJalali(root) {
    root.querySelectorAll("[data-jalali]").forEach((box) => {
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
          dSel.innerHTML = Array.from({ length: maxDay }, (_, i) => i + 1).map((d) => `<option value="${d}" ${d === Math.min(current, maxDay) ? "selected" : ""}>${faNum(d)}</option>`).join("");
        }
        const jd = parseInt(dSel.value, 10);
        const value = `${jy}/${pad(jm)}/${pad(jd)}`;
        hidden.value = value;
        const g = jalaliToGregorian(jy, jm, jd);
        const gText = `${g.gy}-${pad(g.gm)}-${pad(g.gd)}`;
        const leap = isLeapJalali(jy) ? " \xB7 \u0633\u0627\u0644 \u06A9\u0628\u06CC\u0633\u0647" : "";
        preview.innerHTML = `<span class="ok">\u2713 ${faNum(jd)} ${PERSIAN_MONTHS[jm - 1]} ${faNum(jy)}</span>
        <span class="muted">= ${faNum(gText)} \u0645\u06CC\u0644\u0627\u062F\u06CC${leap}</span>`;
        hidden.dataset.gregorian = gText;
      };
      [ySel, mSel, dSel].forEach((el) => el.addEventListener("change", refresh));
      refresh();
    });
  }
  function readJalali(form, name) {
    const hidden = form.querySelector(`[name="${name}"]`);
    return hidden ? hidden.value : "";
  }

  // js/pages-auth.js
  async function registerPage() {
    const t = jalaliToday();
    return `
  <section class="hero auth-hero">
    <h1>\u062B\u0628\u062A\u200C\u0646\u0627\u0645</h1>
    <p>\u0646\u0627\u0645\u060C \u0641\u0627\u0645\u06CC\u0644\u060C \u0646\u0627\u0645 \u0645\u0627\u062F\u0631 \u0648 \u062A\u0627\u0631\u06CC\u062E \u062A\u0648\u0644\u062F \u0634\u0645\u0633\u06CC. \u062A\u0627\u0631\u06CC\u062E \u0628\u0647\u200C\u0637\u0648\u0631 \u062E\u0648\u062F\u06A9\u0627\u0631 \u0628\u0647 \u0645\u06CC\u0644\u0627\u062F\u06CC \u062A\u0628\u062F\u06CC\u0644 \u0645\u06CC\u200C\u0634\u0648\u062F.
       \u0647\u0645\u0647\u0654 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627 \u0628\u0639\u062F\u0627\u064B \u062F\u0631 \u062F\u0627\u0634\u0628\u0648\u0631\u062F \u062E\u0648\u062F\u062A \u0642\u0627\u0628\u0644 \u0645\u0634\u0627\u0647\u062F\u0647\u200C\u0627\u0646\u062F.</p>
  </section>
  <div class="grid-2">
    <div class="card">
      <form id="registerForm" class="stack" autocomplete="on">
        <div class="row">
          <label class="field">\u0646\u0627\u0645 <span class="req">*</span>
            <input name="first_name" required maxlength="64" placeholder="\u0645\u062B\u0644\u0627\u064B \u0639\u0644\u06CC" />
          </label>
          <label class="field">\u0646\u0627\u0645 \u062E\u0627\u0646\u0648\u0627\u062F\u06AF\u06CC <span class="req">*</span>
            <input name="last_name" required maxlength="64" placeholder="\u0645\u062B\u0644\u0627\u064B \u0631\u0636\u0627\u06CC\u06CC" />
          </label>
        </div>
        <label class="field">\u0646\u0627\u0645 \u0645\u0627\u062F\u0631 <span class="req">*</span>
          <input name="mother_name" required maxlength="64" placeholder="\u0645\u062B\u0644\u0627\u064B \u0641\u0627\u0637\u0645\u0647" />
          <span class="help">\u0646\u0627\u0645 \u0645\u0627\u062F\u0631 \u0641\u0642\u0637 \u0628\u0631\u0627\u06CC \u0634\u062E\u0635\u06CC\u200C\u0633\u0627\u0632\u06CC \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627 \u0627\u0633\u062A\u0641\u0627\u062F\u0647 \u0645\u06CC\u200C\u0634\u0648\u062F \u0648 \u062F\u0631 \u062F\u0627\u0634\u0628\u0648\u0631\u062F \u062E\u0648\u062F\u062A \u062F\u06CC\u062F\u0647 \u0645\u06CC\u200C\u0634\u0648\u062F.</span>
        </label>
        ${jalaliInput("birth_date_jalali", { label: "\u062A\u0627\u0631\u06CC\u062E \u062A\u0648\u0644\u062F (\u0634\u0645\u0633\u06CC)", required: true, default: { jy: 1370, jm: 1, jd: 1 } })}
        <div class="row">
          <label class="field">\u0646\u0627\u0645 \u06A9\u0627\u0631\u0628\u0631\u06CC <span class="req">*</span>
            <input name="username" required minlength="3" maxlength="32" placeholder="ali.rezaei" />
            <span class="help">\u062D\u0631\u0648\u0641 \u0627\u0646\u06AF\u0644\u06CC\u0633\u06CC\u060C \u0639\u062F\u062F\u060C _ \u06CC\u0627 . \u2014 \u0628\u0627 \u062D\u0631\u0641 \u0634\u0631\u0648\u0639 \u0634\u0648\u062F.</span>
          </label>
          <label class="field">\u0631\u0645\u0632 \u0639\u0628\u0648\u0631 <span class="req">*</span>
            <input name="password" type="password" required minlength="8" placeholder="\u062D\u062F\u0627\u0642\u0644 \u06F8 \u06A9\u0627\u0631\u0627\u06A9\u062A\u0631" autocomplete="new-password" />
          </label>
        </div>
        <label class="check"><input type="checkbox" name="confirm" required /> \u0645\u06CC\u200C\u062F\u0627\u0646\u0645 \u0627\u06CC\u0646 \u0633\u0627\u06CC\u062A \u0641\u0642\u0637 \u0633\u0631\u06AF\u0631\u0645\u06CC \u0627\u0633\u062A \u0648 \u0645\u0634\u0627\u0648\u0631\u0647\u0654 \u062A\u062E\u0635\u0635\u06CC \u0646\u06CC\u0633\u062A.</label>
        <button class="btn" type="submit">\u0633\u0627\u062E\u062A \u062D\u0633\u0627\u0628 \u2728</button>
      </form>
      <div id="registerOut"></div>
    </div>
    <div class="card soft">
      <h3>\u062D\u0631\u06CC\u0645 \u062E\u0635\u0648\u0635\u06CC \u062A\u0648</h3>
      <ul class="clean">
        <li>\u{1F510} \u0631\u0645\u0632 \u0639\u0628\u0648\u0631 \u0628\u0627 scrypt \u0647\u0634 \u0645\u06CC\u200C\u0634\u0648\u062F \u2014 \u0647\u0631\u06AF\u0632 \u0628\u0647\u200C\u0635\u0648\u0631\u062A \u0645\u062A\u0646 \u0630\u062E\u06CC\u0631\u0647 \u0646\u0645\u06CC\u200C\u0634\u0648\u062F.</li>
        <li>\u{1F575}\uFE0F \u0646\u0627\u0645 \u0648 \u062A\u0627\u0631\u06CC\u062E \u062A\u0648\u0644\u062F \u0641\u0642\u0637 \u0628\u0631\u0627\u06CC \u0633\u0627\u062E\u062A \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627\u0633\u062A \u0648 \u0641\u0642\u0637 \u062E\u0648\u062F\u062A \u0645\u06CC\u200C\u0628\u06CC\u0646\u06CC.</li>
        <li>\u{1F5D1}\uFE0F \u0628\u0627 \xAB\u062D\u0630\u0641 \u062D\u0633\u0627\u0628\xBB \u0647\u0645\u0647\u0654 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627 \u0648 \u0627\u0637\u0644\u0627\u0639\u0627\u062A \u067E\u0627\u06A9 \u0645\u06CC\u200C\u0634\u0648\u0646\u062F.</li>
        <li>\u{1F6AB} \u0647\u06CC\u0686 \u067E\u0631\u062F\u0627\u062E\u062A\u06CC\u060C \u0637\u0644\u0633\u0645 \u06CC\u0627 \u0641\u0627\u0644 \u062E\u0635\u0648\u0635\u06CC \u0648\u062C\u0648\u062F \u0646\u062F\u0627\u0631\u062F.</li>
      </ul>
      <p class="muted">\u0627\u0645\u0631\u0648\u0632: ${esc(t.text)}</p>
      <p>\u062D\u0633\u0627\u0628 \u062F\u0627\u0631\u06CC\u061F <a href="#/login">\u0648\u0627\u0631\u062F \u0634\u0648</a></p>
    </div>
  </div>`;
  }
  function bindRegister(root) {
    bindJalali(root);
    const form = root.querySelector("#registerForm");
    const out = root.querySelector("#registerOut");
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const btn = form.querySelector("button");
      btn.disabled = true;
      out.innerHTML = "";
      try {
        const payload = {
          first_name: field(form, "first_name").value.trim(),
          last_name: field(form, "last_name").value.trim(),
          mother_name: field(form, "mother_name").value.trim(),
          birth_date_jalali: readJalali(form, "birth_date_jalali"),
          username: field(form, "username").value.trim(),
          password: field(form, "password").value
        };
        const account = await api("/auth/register", { method: "POST", body: JSON.stringify(payload) });
        state.account = account;
        mountNav();
        toast(`\u062E\u0648\u0634 \u0622\u0645\u062F\u06CC ${account.first_name}! \u{1F389}`, "ok");
        location.hash = "#/dashboard";
      } catch (e) {
        out.innerHTML = errorBox(e.message);
        btn.disabled = false;
      }
    };
  }
  async function loginPage(query = {}) {
    const next = query.next ? decodeURIComponent(query.next) : "#/dashboard";
    return `
  <section class="hero auth-hero"><h1>\u0648\u0631\u0648\u062F</h1><p>\u062E\u0648\u0634 \u0628\u0631\u06AF\u0634\u062A\u06CC \u2014 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627\u06CC\u062A \u0647\u0645\u0627\u0646\u200C\u062C\u0627 \u0645\u0646\u062A\u0638\u0631\u062A \u0647\u0633\u062A\u0646\u062F.</p></section>
  <div class="grid-2">
    <div class="card">
      <form id="loginForm" class="stack">
        <label class="field">\u0646\u0627\u0645 \u06A9\u0627\u0631\u0628\u0631\u06CC
          <input name="username" required autocomplete="username" placeholder="ali.rezaei" />
        </label>
        <label class="field">\u0631\u0645\u0632 \u0639\u0628\u0648\u0631
          <input name="password" type="password" required autocomplete="current-password" />
        </label>
        <input type="hidden" name="next" value="${esc(next)}" />
        <button class="btn" type="submit">\u0648\u0631\u0648\u062F</button>
      </form>
      <div id="loginOut"></div>
      <p class="muted" style="margin-top:14px">\u062D\u0633\u0627\u0628 \u0646\u062F\u0627\u0631\u06CC\u061F <a href="#/register">\u062B\u0628\u062A\u200C\u0646\u0627\u0645 \u06A9\u0646</a></p>
    </div>
    <div class="card soft">
      <h3>\u06CC\u0627\u062F\u0622\u0648\u0631\u06CC</h3>
      <p>\u0627\u06CC\u0646 \u0633\u0627\u06CC\u062A \u0641\u0642\u0637 <strong>\u0633\u0631\u06AF\u0631\u0645\u06CC</strong> \u0627\u0633\u062A. \u0647\u06CC\u0686\u200C\u06A9\u062F\u0627\u0645 \u0627\u0632 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627 \u067E\u06CC\u0634\u200C\u0628\u06CC\u0646\u06CC\u060C \u062F\u0631\u0645\u0627\u0646 \u06CC\u0627 \u062A\u0648\u0635\u06CC\u0647\u0654 \u0645\u0627\u0644\u06CC/\u062D\u0642\u0648\u0642\u06CC \u0646\u06CC\u0633\u062A.</p>
      <p class="muted">\u0627\u06AF\u0631 \u0628\u0627 \u062A\u0631\u0633\u200C\u0641\u0631\u0648\u0634\u06CC \u0631\u0648\u0628\u0647\u200C\u0631\u0648 \u0634\u062F\u06CC\u060C \u0628\u062E\u0634 <a href="#/education">\u0622\u0645\u0648\u0632\u0634 \u0636\u062F\u06A9\u0644\u0627\u0647\u0628\u0631\u062F\u0627\u0631\u06CC</a> \u0631\u0627 \u0628\u0628\u06CC\u0646.</p>
    </div>
  </div>`;
  }
  function bindLogin(root) {
    const form = root.querySelector("#loginForm");
    const out = root.querySelector("#loginOut");
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const btn = form.querySelector("button");
      btn.disabled = true;
      out.innerHTML = "";
      try {
        const account = await api("/auth/login", {
          method: "POST",
          body: JSON.stringify({ username: field(form, "username").value.trim(), password: field(form, "password").value })
        });
        state.account = account;
        mountNav();
        toast(`\u0633\u0644\u0627\u0645 ${account.first_name}! \u{1F338}`, "ok");
        location.hash = field(form, "next").value || "#/dashboard";
      } catch (e) {
        out.innerHTML = errorBox(e.message);
        btn.disabled = false;
      }
    };
  }
  async function profilePage() {
    const a = state.account;
    if (!a) return `<div class="note warn">\u0628\u0631\u0627\u06CC \u062F\u06CC\u062F\u0646 \u067E\u0631\u0648\u0641\u0627\u06CC\u0644 <a href="#/login?next=%23/profile">\u0648\u0627\u0631\u062F \u0634\u0648</a>.</div>`;
    return `
  <section class="hero auth-hero"><h1>\u067E\u0631\u0648\u0641\u0627\u06CC\u0644 \u0645\u0646</h1><p>\u0627\u0637\u0644\u0627\u0639\u0627\u062A\u062A \u0631\u0627 \u0648\u06CC\u0631\u0627\u06CC\u0634 \u06A9\u0646\u061B \u0647\u0645\u0647\u200C\u0686\u06CC\u0632 \u0632\u06CC\u0631 \u0646\u0638\u0631 \u062E\u0648\u062F\u062A \u0627\u0633\u062A.</p></section>
  <div class="grid-2">
    <div class="card">
      <h3>\u0627\u0637\u0644\u0627\u0639\u0627\u062A \u0634\u062E\u0635\u06CC</h3>
      <form id="profileForm" class="stack">
        <div class="row">
          <label class="field">\u0646\u0627\u0645 <input name="first_name" value="${esc(a.first_name)}" maxlength="64" /></label>
          <label class="field">\u0646\u0627\u0645 \u062E\u0627\u0646\u0648\u0627\u062F\u06AF\u06CC <input name="last_name" value="${esc(a.last_name)}" maxlength="64" /></label>
        </div>
        <label class="field">\u0646\u0627\u0645 \u0645\u0627\u062F\u0631 <input name="mother_name" value="${esc(a.mother_name)}" maxlength="64" /></label>
        ${jalaliInput("birth_date_jalali", {
      label: "\u062A\u0627\u0631\u06CC\u062E \u062A\u0648\u0644\u062F (\u0634\u0645\u0633\u06CC)",
      required: true,
      default: (() => {
        const [y, m, d] = a.birth_jalali.split("/").map(Number);
        return { jy: y, jm: m, jd: d };
      })()
    })}
        <label class="field">\u0633\u0628\u06A9 \u0645\u062A\u0646 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627
          <select name="style_pref">
            ${[
      ["auto", "\u062E\u0648\u062F\u06A9\u0627\u0631 (\u0647\u0631 \u0628\u0627\u0631 \u0645\u062A\u0641\u0627\u0648\u062A)"],
      ["warm", "\u06AF\u0631\u0645 \u0648 \u062F\u0648\u0633\u062A\u0627\u0646\u0647"],
      ["poetic", "\u0634\u0627\u0639\u0631\u0627\u0646\u0647"],
      ["playful", "\u0628\u0627\u0632\u06CC\u06AF\u0648\u0634"],
      ["concise", "\u06A9\u0648\u062A\u0627\u0647"],
      ["story", "\u0631\u0648\u0627\u06CC\u062A\u200C\u06AF\u0648\u0646\u0647"],
      ["practical", "\u06A9\u0627\u0631\u0628\u0631\u062F\u06CC"]
    ].map(([v, l]) => `<option value="${v}" ${a.style_pref === v ? "selected" : ""}>${l}</option>`).join("")}
          </select>
        </label>
        <button class="btn" type="submit">\u0630\u062E\u06CC\u0631\u0647\u0654 \u062A\u063A\u06CC\u06CC\u0631\u0627\u062A</button>
      </form>
      <div id="profileOut"></div>
    </div>
    <div class="card">
      <h3>\u0627\u0645\u0646\u06CC\u062A</h3>
      <form id="passwordForm" class="stack">
        <label class="field">\u0631\u0645\u0632 \u0641\u0639\u0644\u06CC <input name="current_password" type="password" required /></label>
        <label class="field">\u0631\u0645\u0632 \u062A\u0627\u0632\u0647 (\u062D\u062F\u0627\u0642\u0644 \u06F8 \u06A9\u0627\u0631\u0627\u06A9\u062A\u0631) <input name="new_password" type="password" required minlength="8" /></label>
        <button class="btn ghost" type="submit">\u062A\u063A\u06CC\u06CC\u0631 \u0631\u0645\u0632</button>
      </form>
      <div id="passwordOut"></div>
      <hr class="sep" />
      <h3>\u062F\u0627\u062F\u0647\u200C\u0647\u0627\u06CC \u0645\u0646</h3>
      <p class="muted">\u062D\u0633\u0627\u0628 \u0648 \u0647\u0645\u0647\u0654 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627 \u0628\u0631\u0627\u06CC \u0647\u0645\u06CC\u0634\u0647 \u067E\u0627\u06A9 \u0645\u06CC\u200C\u0634\u0648\u0646\u062F. \u0627\u06CC\u0646 \u06A9\u0627\u0631 \u0628\u0631\u06AF\u0634\u062A\u200C\u067E\u0630\u06CC\u0631 \u0646\u06CC\u0633\u062A.</p>
      <button class="btn danger" id="deleteAccount">\u062D\u0630\u0641 \u06A9\u0627\u0645\u0644 \u062D\u0633\u0627\u0628</button>
    </div>
  </div>`;
  }
  function bindProfile(root) {
    bindJalali(root);
    const form = root.querySelector("#profileForm");
    const out = root.querySelector("#profileOut");
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const account = await api("/auth/me", {
          method: "PATCH",
          body: JSON.stringify({
            first_name: field(form, "first_name").value.trim(),
            last_name: field(form, "last_name").value.trim(),
            mother_name: field(form, "mother_name").value.trim(),
            birth_date_jalali: readJalali(form, "birth_date_jalali"),
            style_pref: field(form, "style_pref").value
          })
        });
        state.account = account;
        toast("\u067E\u0631\u0648\u0641\u0627\u06CC\u0644 \u0630\u062E\u06CC\u0631\u0647 \u0634\u062F \u2705", "ok");
        out.innerHTML = `<div class="note">\u062A\u063A\u06CC\u06CC\u0631\u0627\u062A \u0630\u062E\u06CC\u0631\u0647 \u0634\u062F. \u062A\u0627\u0631\u06CC\u062E \u062A\u0648\u0644\u062F: ${esc(faNum(account.birth_jalali_text))} (${esc(account.weekday)})</div>`;
      } catch (e) {
        out.innerHTML = errorBox(e.message);
      }
    };
    const pwdForm = root.querySelector("#passwordForm");
    const pwdOut = root.querySelector("#passwordOut");
    pwdForm.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        await api("/auth/password", {
          method: "POST",
          body: JSON.stringify({
            current_password: field(pwdForm, "current_password").value,
            new_password: field(pwdForm, "new_password").value
          })
        });
        pwdOut.innerHTML = '<div class="note">\u0631\u0645\u0632 \u0639\u0648\u0636 \u0634\u062F \u0648 \u0646\u0634\u0633\u062A\u200C\u0647\u0627\u06CC \u0642\u0628\u0644\u06CC \u0628\u0633\u062A\u0647 \u0634\u062F\u0646\u062F.</div>';
        pwdForm.reset();
      } catch (e) {
        pwdOut.innerHTML = errorBox(e.message);
      }
    };
    root.querySelector("#deleteAccount").onclick = async () => {
      if (!confirm("\u0645\u0637\u0645\u0626\u0646\u06CC\u061F \u062D\u0633\u0627\u0628 \u0648 \u0647\u0645\u0647\u0654 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627 \u067E\u0627\u06A9 \u0645\u06CC\u200C\u0634\u0648\u0646\u062F.")) return;
      try {
        await api("/auth/me", { method: "DELETE" });
        state.account = null;
        mountNav();
        toast("\u062D\u0633\u0627\u0628 \u062D\u0630\u0641 \u0634\u062F. \u0645\u0631\u0627\u0642\u0628 \u062E\u0648\u062F\u062A \u0628\u0627\u0634 \u{1F49A}", "ok");
        location.hash = "#/home";
      } catch (e) {
        toast(e.message, "error");
      }
    };
  }

  // js/pages-modules.js
  var CATEGORY_LABEL = {
    daily: "\u0631\u0648\u0632\u0627\u0646\u0647",
    profile: "\u067E\u0631\u0648\u0646\u062F\u0647",
    numerology: "\u0639\u062F\u062F \u0648 \u062D\u0631\u0641",
    tarot: "\u062A\u0627\u0631\u0648\u062A",
    astro: "\u0646\u062C\u0648\u0645",
    fun: "\u0633\u0631\u06AF\u0631\u0645\u06CC",
    general: "\u0639\u0645\u0648\u0645\u06CC"
  };
  async function modulesPage() {
    const mods = state.modules.length ? state.modules : await (async () => {
      const r = await api("/modules");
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
    <h1 style="font-size:30px">\u{1F9E9} \u0645\u0627\u0698\u0648\u0644\u200C\u0647\u0627</h1>
    <p style="margin:0">\u0647\u0631 \u06A9\u0627\u0631\u062A \u06CC\u06A9 \u0645\u0627\u0698\u0648\u0644 \u0627\u0633\u062A. \u0627\u062F\u0645\u06CC\u0646 \u0645\u06CC\u200C\u062A\u0648\u0627\u0646\u062F \u0645\u0627\u0698\u0648\u0644 \u062A\u0627\u0632\u0647 \u0627\u0636\u0627\u0641\u0647 \u06CC\u0627 \u06AF\u0632\u06CC\u0646\u0647\u200C\u0647\u0627\u06CC\u0634 \u0631\u0627 \u0639\u0648\u0636 \u06A9\u0646\u062F\u061B
       \u062A\u0648 \u0641\u0642\u0637 \u0641\u06CC\u0644\u062F\u0647\u0627\u06CC \u0647\u0645\u0627\u0646 \u0645\u0627\u0698\u0648\u0644 \u0631\u0627 \u067E\u0631 \u0645\u06CC\u200C\u06A9\u0646\u06CC \u0648 \u06AF\u0632\u0627\u0631\u0634 \u0645\u06CC\u200C\u06AF\u06CC\u0631\u06CC.</p>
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
            <span class="chip">${faNum(m.fields.length)} \u0641\u06CC\u0644\u062F</span>
            ${m.guest_allowed ? "" : '<span class="chip chip-lock">\u0646\u06CC\u0627\u0632\u0645\u0646\u062F \u0648\u0631\u0648\u062F</span>'}
          </div>
        </a>`).join("")}
    </div>`).join("")}
  ${mods.length ? "" : errorBox("\u0647\u0646\u0648\u0632 \u0645\u0627\u0698\u0648\u0644\u06CC \u062A\u0639\u0631\u06CC\u0641 \u0646\u0634\u062F\u0647 \u0627\u0633\u062A.")}`;
  }
  function renderField(f) {
    var _a, _b, _c, _d, _e;
    const req = f.required ? ' <span class="req">*</span>' : "";
    const help = f.help ? `<span class="help">${esc(f.help)}</span>` : "";
    const label = `<label class="field-label">${esc(f.label)}${req}</label>`;
    switch (f.type) {
      case "date_jalali":
        return jalaliInput(f.key, {
          label: f.label,
          required: f.required,
          default: f.default ? parseDefaultJalali(f.default) : { jy: 1370, jm: 1, jd: 1 },
          help: f.help
        });
      case "date_gregorian":
        return `<label class="field">${esc(f.label)}${req}
        <input type="date" name="${esc(f.key)}" ${f.required ? "required" : ""} />
        ${help}</label>`;
      case "time":
        return `<label class="field">${esc(f.label)}${req}
        <input type="time" name="${esc(f.key)}" ${f.required ? "required" : ""} />
        ${help}</label>`;
      case "number":
        return `<label class="field">${esc(f.label)}${req}
        <input type="number" name="${esc(f.key)}" step="any"
          ${f.min !== null && f.min !== void 0 ? `min="${f.min}"` : ""}
          ${f.max !== null && f.max !== void 0 ? `max="${f.max}"` : ""}
          value="${(_a = f.default) != null ? _a : ""}" ${f.required ? "required" : ""} />
        ${help}</label>`;
      case "range":
        return `<label class="field">${esc(f.label)}${req}
        <input type="range" name="${esc(f.key)}" min="${f.min}" max="${f.max}" step="${f.step}"
          value="${(_b = f.default) != null ? _b : f.min}" oninput="this.nextElementSibling.textContent=this.value" />
        <output class="range-out">${(_c = f.default) != null ? _c : f.min}</output>
        ${help}</label>`;
      case "longtext":
        return `<label class="field">${esc(f.label)}${req}
        <textarea name="${esc(f.key)}" ${f.required ? "required" : ""}
          placeholder="${esc(f.placeholder)}">${esc((_d = f.default) != null ? _d : "")}</textarea>${help}</label>`;
      case "select":
        return `<label class="field">${esc(f.label)}${req}
        <select name="${esc(f.key)}" ${f.required ? "required" : ""}>
          ${(f.options || []).map((o) => `<option value="${esc(o.value)}" ${String(f.default) === String(o.value) ? "selected" : ""}>${esc(o.label)}</option>`).join("")}
        </select>${help}</label>`;
      case "multiselect":
        return `<div class="field">${label}
        <div class="chips-check">
          ${(f.options || []).map((o) => `<label class="check inline">
            <input type="checkbox" name="${esc(f.key)}" value="${esc(o.value)}" /> ${esc(o.label)}</label>`).join("")}
        </div>${help}</div>`;
      case "checkbox":
        return `<label class="check"><input type="checkbox" name="${esc(f.key)}" ${f.default ? "checked" : ""} /> ${esc(f.label)}</label>`;
      default:
        return `<label class="field">${esc(f.label)}${req}
        <input name="${esc(f.key)}" maxlength="200" placeholder="${esc(f.placeholder || "")}"
          value="${esc((_e = f.default) != null ? _e : "")}" ${f.required ? "required" : ""} />
        ${help}</label>`;
    }
  }
  function parseDefaultJalali(value) {
    if (value && typeof value === "object" && value.jy) return value;
    const parts = String(value).split("/").map(Number);
    if (parts.length === 3 && parts.every((n) => !Number.isNaN(n))) return { jy: parts[0], jm: parts[1], jd: parts[2] };
    return { jy: 1370, jm: 1, jd: 1 };
  }
  async function modulePage(key) {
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
    <a href="#/modules" class="back">\u2190 \u0647\u0645\u0647\u0654 \u0645\u0627\u0698\u0648\u0644\u200C\u0647\u0627</a>
    <h1 style="font-size:30px">${esc(module.icon)} ${esc(module.title)}</h1>
    <p style="margin:0">${esc(module.description)}</p>
  </section>
  <div class="grid-2">
    <div class="card">
      ${a ? `<div class="note ok-note">\u0627\u0637\u0644\u0627\u0639\u0627\u062A \u067E\u0631\u0648\u0641\u0627\u06CC\u0644 \u062A\u0648 (\u0646\u0627\u0645 \u0648 \u062A\u0627\u0631\u06CC\u062E \u062A\u0648\u0644\u062F) \u0628\u0647\u200C\u0637\u0648\u0631 \u062E\u0648\u062F\u06A9\u0627\u0631 \u067E\u0631 \u0634\u062F\u0647 \u0627\u0633\u062A\u061B \u0645\u06CC\u200C\u062A\u0648\u0627\u0646\u06CC \u062A\u063A\u06CC\u06CC\u0631\u0634\u0627\u0646 \u0628\u062F\u0647\u06CC.</div>` : ""}
      <form id="moduleForm" class="stack" data-module="${esc(module.key)}">
        ${module.fields.map(renderField).join("")}
        <label class="field">\u0633\u0628\u06A9 \u0645\u062A\u0646
          <select name="__style">
            <option value="">\u062E\u0648\u062F\u06A9\u0627\u0631 (\u0647\u0631 \u0628\u0627\u0631 \u0645\u062A\u0641\u0627\u0648\u062A)</option>
            <option value="warm">\u06AF\u0631\u0645 \u0648 \u062F\u0648\u0633\u062A\u0627\u0646\u0647</option>
            <option value="poetic">\u0634\u0627\u0639\u0631\u0627\u0646\u0647</option>
            <option value="playful">\u0628\u0627\u0632\u06CC\u06AF\u0648\u0634</option>
            <option value="story">\u0631\u0648\u0627\u06CC\u062A\u200C\u06AF\u0648\u0646\u0647</option>
            <option value="practical">\u06A9\u0627\u0631\u0628\u0631\u062F\u06CC</option>
            <option value="concise">\u06A9\u0648\u062A\u0627\u0647 \u0648 \u0631\u0648\u0634\u0646</option>
          </select>
        </label>
        <div class="actions">
          <button class="btn" type="submit">\u0645\u062D\u0627\u0633\u0628\u0647 \u06A9\u0646 \u0648 \u06AF\u0632\u0627\u0631\u0634 \u0628\u062F\u0647 \u2728</button>
          ${a ? '<button class="btn ghost" type="button" id="againBtn">\u06CC\u06A9 \u0646\u0633\u062E\u0647\u0654 \u0645\u062A\u0646\u06CC \u062F\u06CC\u06AF\u0631</button>' : ""}
        </div>
      </form>
      <div id="moduleOut"></div>
    </div>
    <div class="card soft">
      <h3>\u0686\u0637\u0648\u0631 \u06A9\u0627\u0631 \u0645\u06CC\u200C\u06A9\u0646\u062F\u061F</h3>
      <ol class="clean">
        <li>\u0641\u06CC\u0644\u062F\u0647\u0627\u06CC \u0627\u06CC\u0646 \u0645\u0627\u0698\u0648\u0644 \u0631\u0627 \u067E\u0631 \u0645\u06CC\u200C\u06A9\u0646\u06CC (\u062A\u0627\u0631\u06CC\u062E \u0634\u0645\u0633\u06CC \u062E\u0648\u062F\u06A9\u0627\u0631 \u0628\u0647 \u0645\u06CC\u0644\u0627\u062F\u06CC \u062A\u0628\u062F\u06CC\u0644 \u0645\u06CC\u200C\u0634\u0648\u062F).</li>
        <li>\u0633\u06CC\u0633\u062A\u0645 \u0645\u062D\u0627\u0633\u0628\u0647\u0654 \u0639\u062F\u062F\u06CC/\u0646\u062C\u0648\u0645\u06CC \u0631\u0627 \u0627\u0646\u062C\u0627\u0645 \u0645\u06CC\u200C\u062F\u0647\u062F.</li>
        <li>\u06CC\u06A9 \u06AF\u0632\u0627\u0631\u0634 \u0628\u0627 <strong>\u0645\u062A\u0646 \u062A\u0627\u0632\u0647</strong> \u0633\u0627\u062E\u062A\u0647 \u0645\u06CC\u200C\u0634\u0648\u062F \u2014 \u0628\u0631\u0627\u06CC \u0647\u0631 \u0646\u0641\u0631 \u0645\u062A\u0641\u0627\u0648\u062A.</li>
        <li>\u06AF\u0632\u0627\u0631\u0634 \u062F\u0631 <a href="#/dashboard">\u062F\u0627\u0634\u0628\u0648\u0631\u062F \u062A\u0648</a> \u0630\u062E\u06CC\u0631\u0647 \u0645\u06CC\u200C\u0634\u0648\u062F.</li>
      </ol>
      <p class="muted">\u0627\u0645\u0631\u0648\u0632: ${esc(t.text)}</p>
      ${a ? "" : '<p class="note warn">\u0645\u0647\u0645\u0627\u0646 \u0647\u0633\u062A\u06CC: \u06AF\u0632\u0627\u0631\u0634 \u0630\u062E\u06CC\u0631\u0647 \u0646\u0645\u06CC\u200C\u0634\u0648\u062F. <a href="#/register">\u062B\u0628\u062A\u200C\u0646\u0627\u0645 \u06A9\u0646</a> \u062A\u0627 \u062A\u0627\u0631\u06CC\u062E\u0686\u0647 \u062F\u0627\u0634\u062A\u0647 \u0628\u0627\u0634\u06CC.</p>'}
      ${module.config && module.config.warning ? `<p class="note warn">${esc(module.config.warning)}</p>` : ""}
      <p class="note">\u{1F3B2} \u0647\u0645\u0647\u0654 \u0627\u06CC\u0646\u200C\u0647\u0627 \u0641\u0642\u0637 \u0633\u0631\u06AF\u0631\u0645\u06CC \u0627\u0633\u062A\u061B \u0646\u0647 \u067E\u06CC\u0634\u200C\u0628\u06CC\u0646\u06CC\u060C \u0646\u0647 \u0645\u0634\u0627\u0648\u0631\u0647\u0654 \u062A\u062E\u0635\u0635\u06CC.</p>
    </div>
  </div>`;
  }
  function bindModulePage(root) {
    bindJalali(root);
    const form = root.querySelector("#moduleForm");
    const out = root.querySelector("#moduleOut");
    const moduleKey = form.dataset.module;
    const a = state.account;
    if (a) {
      const names = ["full_name", "name"];
      names.forEach((n) => {
        const el = field(form, n);
        if (el && !el.value) el.value = `${a.first_name} ${a.last_name}`;
      });
      const bd = a.birth_jalali;
      if (bd) {
        const box = form.querySelector('[data-jalali="birth_date"]');
        if (box) {
          const [jy, jm, jd] = bd.split("/").map(Number);
          const ySel = box.querySelector('[name="birth_date_jy"]');
          const mSel = box.querySelector('[name="birth_date_jm"]');
          const dSel = box.querySelector('[name="birth_date_jd"]');
          if (ySel) ySel.value = jy;
          if (mSel) mSel.value = jm;
          if (mSel) mSel.dispatchEvent(new Event("change"));
          if (dSel) dSel.value = jd;
          if (dSel) dSel.dispatchEvent(new Event("change"));
        }
      }
    }
    const collect = () => {
      const inputs = {};
      form.querySelectorAll("[name]").forEach((el) => {
        const name = el.name;
        if (!name || name.startsWith("__")) return;
        if (name.endsWith("_jy") || name.endsWith("_jm") || name.endsWith("_jd")) return;
        if (el.type === "checkbox" && !el.checked) return;
        if (el.type === "checkbox" && el.value) {
          inputs[name] = inputs[name] || [];
          if (el.checked) inputs[name].push(el.value);
          return;
        }
        if (name.includes("birth_date") && el.type === "hidden") {
          inputs[name] = el.value;
          return;
        }
        if (el.value !== "") inputs[name] = el.type === "checkbox" ? true : el.value;
      });
      form.querySelectorAll("[data-jalali]").forEach((box) => {
        const name = box.dataset.jalali;
        const val = readJalali(form, name);
        if (val) inputs[name] = val;
      });
      return inputs;
    };
    const call = async (label) => {
      const btn = form.querySelector("button[type=submit]");
      btn.disabled = true;
      out.innerHTML = spinner("\u062F\u0631 \u062D\u0627\u0644 \u0645\u062D\u0627\u0633\u0628\u0647 \u0648 \u0646\u0648\u0634\u062A\u0646 \u06AF\u0632\u0627\u0631\u0634\u2026");
      try {
        const payload = { inputs: collect(), style: field(form, "__style").value || null, save: true };
        const data = await api(`/modules/${encodeURIComponent(moduleKey)}/run`, {
          method: "POST",
          body: JSON.stringify(payload)
        });
        out.innerHTML = reportHtml(data);
        bindReportActions(out, data, call);
        if (data.report_id) toast("\u06AF\u0632\u0627\u0631\u0634 \u062F\u0631 \u062F\u0627\u0634\u0628\u0648\u0631\u062F \u0630\u062E\u06CC\u0631\u0647 \u0634\u062F \u2705", "ok");
      } catch (e) {
        out.innerHTML = errorBox(e.message);
      } finally {
        btn.disabled = false;
      }
    };
    form.onsubmit = (ev) => {
      ev.preventDefault();
      call();
    };
    const again = root.querySelector("#againBtn");
    if (again) again.onclick = () => call();
  }
  function reportHtml(data) {
    return `
  <div class="result report">
    <div class="report-head">
      <span class="chip">${esc(data.module_title)}</span>
      ${styleChip(data.style)}
      <span class="muted small">${data.report_id ? `#${faNum(data.report_id)}` : "\u0645\u0647\u0645\u0627\u0646 (\u0630\u062E\u06CC\u0631\u0647 \u0646\u0634\u062F)"}</span>
    </div>
    <p class="report-text">${esc(data.text)}</p>
    ${data.facts && data.facts.length ? `
      <div class="facts">
        <div class="facts-title">\u0627\u0639\u062F\u0627\u062F \u0648 \u0646\u0634\u0627\u0646\u0647\u200C\u0647\u0627\u06CC \u0627\u06CC\u0646 \u06AF\u0632\u0627\u0631\u0634</div>
        <ul class="clean">${data.facts.map((f) => `<li>\u2022 ${esc(f)}</li>`).join("")}</ul>
      </div>` : ""}
    ${data.data && data.data.cards ? tarotCards(data.data.cards) : ""}
    ${data.data && data.data.planets ? planetsTable(data.data) : ""}
    ${data.data && data.data.birth ? birthLine(data.data.birth) : ""}
    <div class="note warn">${esc(data.disclaimer)}</div>
  </div>`;
  }
  function birthLine(birth) {
    if (!birth) return "";
    return `<div class="chips-row">
    <span class="chip">${esc(faNum(birth.jalali_text))}</span>
    <span class="chip">${esc(birth.weekday)}</span>
    <span class="chip">${faNum(birth.age)} \u0633\u0627\u0644</span>
    <span class="chip muted">${esc(birth.gregorian)} \u0645\u06CC\u0644\u0627\u062F\u06CC</span>
  </div>`;
  }
  function tarotCards(cards) {
    return `<div class="tarot-cards">${cards.map((c, i) => `
    <article class="tarot-card ${c.orientation === "reversed" ? "reversed" : ""}" style="animation-delay:${i * 80}ms">
      <img src="${esc(c.image)}" alt="${esc(c.name)}" loading="lazy" />
      <div class="body">
        <div class="pos">${esc(c.position)} \xB7 ${c.orientation === "reversed" ? "\u0628\u0631\u06AF\u0634\u062A\u0647" : "\u0631\u0648\u200C\u0628\u0647\u200C\u0631\u0648"}</div>
        <h3>${esc(c.name)}</h3>
        <p>${esc(c.meaning)}</p>
      </div>
    </article>`).join("")}</div>`;
  }
  function planetsTable(chart) {
    return `<h4 class="sub-title">\u0645\u0648\u0642\u0639\u06CC\u062A \u0633\u06CC\u0627\u0631\u0627\u062A</h4>
  <div class="grid">
    ${Object.values(chart.planets).map((p) => `
      <div class="metric compact"><div class="value" style="font-size:16px">${esc(p.name_fa)} ${esc(p.glyph)}</div>
      <div class="label">${esc(p.sign_fa)} \xB7 ${faNum(p.degree)}\xB0</div></div>`).join("")}
  </div>`;
  }
  function bindReportActions(out, data, call) {
    const saveBtn = out.querySelector("#favBtn");
    if (saveBtn) {
      saveBtn.onclick = async () => {
        try {
          await api(`/dashboard/reports/${data.report_id}`, {
            method: "PATCH",
            body: JSON.stringify({ is_favorite: true })
          });
          saveBtn.textContent = "\u2B50 \u0630\u062E\u06CC\u0631\u0647 \u0634\u062F";
          saveBtn.disabled = true;
          toast("\u062F\u0631 \u0639\u0644\u0627\u0642\u0647\u200C\u0645\u0646\u062F\u06CC\u200C\u0647\u0627 \u0630\u062E\u06CC\u0631\u0647 \u0634\u062F \u2B50", "ok");
        } catch (e) {
          toast(e.message, "error");
        }
      };
    }
  }

  // js/pages-dashboard.js
  var faDate = (s) => faNum(String(s != null ? s : ""));
  var STYLE_LABEL = { poetic: "\u0634\u0627\u0639\u0631\u0627\u0646\u0647", warm: "\u06AF\u0631\u0645", playful: "\u0628\u0627\u0632\u06CC\u06AF\u0648\u0634", concise: "\u06A9\u0648\u062A\u0627\u0647", story: "\u0631\u0648\u0627\u06CC\u062A", practical: "\u06A9\u0627\u0631\u0628\u0631\u062F\u06CC" };
  function requireAuth() {
    if (!state.account) {
      return `<div class="card"><h3>\u0628\u0631\u0627\u06CC \u062F\u06CC\u062F\u0646 \u062F\u0627\u0634\u0628\u0648\u0631\u062F \u0628\u0627\u06CC\u062F \u0648\u0627\u0631\u062F \u0634\u0648\u06CC</h3>
      <p><a class="btn" href="#/login?next=%23/dashboard">\u0648\u0631\u0648\u062F</a>
      <a class="btn ghost" href="#/register">\u062B\u0628\u062A\u200C\u0646\u0627\u0645</a></p></div>`;
    }
    return null;
  }
  async function dashboardPage() {
    const gate = requireAuth();
    if (gate) return gate;
    let summary = null;
    let reports = { items: [] };
    try {
      [summary, reports] = await Promise.all([api("/dashboard/summary"), api("/dashboard/reports?limit=12")]);
    } catch (e) {
      return errorBox(e.message);
    }
    const maxActivity = Math.max(1, ...summary.activity.map((a2) => a2.count));
    const a = state.account;
    return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:30px">\u{1F4CA} \u062F\u0627\u0634\u0628\u0648\u0631\u062F ${esc(a.first_name)}</h1>
    <p style="margin:0">\u0647\u0645\u0647\u0654 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627\u060C \u0627\u0637\u0644\u0627\u0639\u0627\u062A \u0648 \u0641\u0639\u0627\u0644\u06CC\u062A\u200C\u0647\u0627\u06CC \u062A\u0648 \u06CC\u06A9\u200C\u062C\u0627 \u2014 \u06A9\u0627\u0645\u0644\u0627\u064B \u0632\u06CC\u0631 \u0646\u0638\u0631 \u062E\u0648\u062F\u062A.</p>
  </section>

  <div class="grid stats">
    ${metric(faNum(summary.total_reports), "\u06AF\u0632\u0627\u0631\u0634 \u06A9\u0644")}
    ${metric(faNum(summary.this_week), "\u06F7 \u0631\u0648\u0632 \u0627\u062E\u06CC\u0631")}
    ${metric(faNum(summary.favorites), "\u0639\u0644\u0627\u0642\u0647\u200C\u0645\u0646\u062F\u06CC")}
    ${metric(faNum(summary.modules_used), "\u0645\u0627\u0698\u0648\u0644 \u0627\u0633\u062A\u0641\u0627\u062F\u0647\u200C\u0634\u062F\u0647")}
  </div>

  <div class="grid-2" style="margin-top:16px">
    <div class="card">
      <h3>\u0641\u0639\u0627\u0644\u06CC\u062A \u06F7 \u0631\u0648\u0632 \u0627\u062E\u06CC\u0631</h3>
      <div class="bars">
        ${summary.activity.map((d) => `
          <div class="bar-wrap" title="${esc(d.date)}">
            <div class="bar" style="height:${Math.max(4, d.count / maxActivity * 100)}%"></div>
            <span class="bar-label">${esc(d.jalali)}</span>
            <span class="bar-count">${faNum(d.count)}</span>
          </div>`).join("")}
      </div>
    </div>
    <div class="card">
      <h3>\u06A9\u0627\u0631\u062A \u067E\u0631\u0648\u0641\u0627\u06CC\u0644</h3>
      <ul class="clean">
        <li>\u{1F464} ${esc(a.first_name)} ${esc(a.last_name)}</li>
        <li>\u{1F382} ${esc(faDate(a.birth_jalali_text))} \u2014 ${esc(a.weekday)}</li>
        <li>\u{1F9EE} \u0633\u0646: ${faNum(a.age)} \u0633\u0627\u0644</li>
        <li>\u{1F3A8} \u0633\u0628\u06A9 \u0645\u062A\u0646: ${esc(STYLE_LABEL[a.style_pref] || "\u062E\u0648\u062F\u06A9\u0627\u0631")}</li>
        <li>\u{1F511} \u0646\u0627\u0645 \u06A9\u0627\u0631\u0628\u0631\u06CC: <code>${esc(a.username)}</code></li>
      </ul>
      <p><a href="#/profile" class="btn ghost small">\u0648\u06CC\u0631\u0627\u06CC\u0634 \u067E\u0631\u0648\u0641\u0627\u06CC\u0644</a></p>
    </div>
  </div>

  <div class="card" style="margin-top:16px">
    <div class="card-head">
      <h3>\u062A\u0627\u0631\u06CC\u062E\u0686\u0647\u0654 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627</h3>
      <div class="filters">
        <input type="search" id="reportSearch" placeholder="\u062C\u0633\u062A\u062C\u0648 \u062F\u0631 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627\u2026" />
        <select id="reportModule"><option value="">\u0647\u0645\u0647\u0654 \u0645\u0627\u0698\u0648\u0644\u200C\u0647\u0627</option>
          ${(summary.top_modules || []).map((m) => `<option value="${esc(m.key)}">${esc(m.title)}</option>`).join("")}
        </select>
        <label class="check inline"><input type="checkbox" id="onlyFav" /> \u0641\u0642\u0637 \u0639\u0644\u0627\u0642\u0647\u200C\u0645\u0646\u062F\u06CC</label>
      </div>
    </div>
    <div id="reportsList">${reportsListHtml(reports.items)}</div>
    <p class="muted" id="reportsCount">${faNum(reports.total)} \u06AF\u0632\u0627\u0631\u0634</p>
  </div>

  <div id="reportModal" class="modal" hidden></div>`;
  }
  function reportsListHtml(items) {
    if (!items.length) {
      return `<div class="empty">\u0647\u0646\u0648\u0632 \u06AF\u0632\u0627\u0631\u0634\u06CC \u0646\u0633\u0627\u062E\u062A\u0647\u200C\u0627\u06CC. <a href="#/modules">\u06CC\u06A9 \u0645\u0627\u0698\u0648\u0644 \u0627\u0646\u062A\u062E\u0627\u0628 \u06A9\u0646</a> \u0648 \u0634\u0631\u0648\u0639 \u06A9\u0646.</div>`;
    }
    return `<div class="report-list">${items.map((r) => `
    <article class="report-row" data-id="${r.id}">
      <div class="rr-main">
        <div class="rr-title">
          ${r.is_favorite ? "\u2B50 " : ""}<strong>${esc(r.title)}</strong>
          ${styleChip(r.variant)}
        </div>
        <p class="rr-excerpt">${esc(r.excerpt)}\u2026</p>
        <div class="rr-meta">
          <span class="chip">${esc(r.module_key)}</span>
          <span class="muted small">#${faNum(r.id)}</span>
        </div>
      </div>
      <div class="rr-actions">
        <button class="btn small" data-act="open">\u0628\u0627\u0632 \u06A9\u0646</button>
        <button class="btn ghost small" data-act="again">\u0645\u062A\u0646 \u062A\u0627\u0632\u0647</button>
        <button class="btn ghost small" data-act="fav" title="\u0633\u062A\u0627\u0631\u0647">${r.is_favorite ? "\u2B50" : "\u2606"}</button>
        <button class="btn ghost small danger-text" data-act="del" title="\u062D\u0630\u0641">\u{1F5D1}\uFE0F</button>
      </div>
    </article>`).join("")}</div>`;
  }
  function bindDashboard(root) {
    if (!state.account) return;
    const list = root.querySelector("#reportsList");
    const countEl = root.querySelector("#reportsCount");
    let current = { items: [] };
    const load = async () => {
      const params = new URLSearchParams({ limit: "12" });
      const q = root.querySelector("#reportSearch").value.trim();
      const mod2 = root.querySelector("#reportModule").value;
      if (q) params.set("q", q);
      if (mod2) params.set("module_key", mod2);
      if (root.querySelector("#onlyFav").checked) params.set("favorites_only", "true");
      list.innerHTML = spinner("\u062F\u0631 \u062D\u0627\u0644 \u0628\u0627\u0631\u06AF\u0630\u0627\u0631\u06CC \u062A\u0627\u0631\u06CC\u062E\u0686\u0647\u2026");
      try {
        const data = await api(`/dashboard/reports?${params}`);
        current = data;
        list.innerHTML = reportsListHtml(data.items);
        countEl.textContent = `${faNum(data.total)} \u06AF\u0632\u0627\u0631\u0634`;
        bindActions();
      } catch (e) {
        list.innerHTML = errorBox(e.message);
      }
    };
    const bindActions = () => {
      list.querySelectorAll(".report-row").forEach((row) => {
        const id = row.dataset.id;
        row.querySelectorAll("[data-act]").forEach((btn) => {
          btn.onclick = async () => {
            const act = btn.dataset.act;
            try {
              if (act === "open") return openReport(id);
              if (act === "again") {
                btn.disabled = true;
                const res = await api(`/dashboard/reports/${id}/regenerate`, { method: "POST" });
                toast("\u0646\u0633\u062E\u0647\u0654 \u062A\u0627\u0632\u0647 \u0633\u0627\u062E\u062A\u0647 \u0634\u062F \u2728", "ok");
                await load();
                return openReport(res.id);
              }
              if (act === "fav") {
                const isFav = btn.textContent.includes("\u2B50");
                await api(`/dashboard/reports/${id}`, {
                  method: "PATCH",
                  body: JSON.stringify({ is_favorite: !isFav })
                });
                toast(isFav ? "\u0627\u0632 \u0639\u0644\u0627\u0642\u0647\u200C\u0645\u0646\u062F\u06CC \u0628\u0631\u062F\u0627\u0634\u062A\u0647 \u0634\u062F" : "\u0628\u0647 \u0639\u0644\u0627\u0642\u0647\u200C\u0645\u0646\u062F\u06CC \u0627\u0636\u0627\u0641\u0647 \u0634\u062F \u2B50", "ok");
                return load();
              }
              if (act === "del") {
                if (!confirm("\u0627\u06CC\u0646 \u06AF\u0632\u0627\u0631\u0634 \u062D\u0630\u0641 \u0634\u0648\u062F\u061F")) return;
                await api(`/dashboard/reports/${id}`, { method: "DELETE" });
                toast("\u06AF\u0632\u0627\u0631\u0634 \u062D\u0630\u0641 \u0634\u062F \u{1F5D1}\uFE0F", "ok");
                return load();
              }
            } catch (e) {
              toast(e.message, "error");
            }
          };
        });
      });
    };
    const modal = root.querySelector("#reportModal");
    async function openReport(id) {
      modal.hidden = false;
      modal.innerHTML = `<div class="modal-card">${spinner("\u062F\u0631 \u062D\u0627\u0644 \u0628\u0627\u0632 \u06A9\u0631\u062F\u0646\u2026")}</div>`;
      try {
        const r = await api(`/dashboard/reports/${id}`);
        modal.innerHTML = `
      <div class="modal-card">
        <button class="modal-close" aria-label="\u0628\u0633\u062A\u0646">\u2715</button>
        <h3>${esc(r.title)}</h3>
        <div class="chips-row">${styleChip(r.variant)}<span class="chip">#${faNum(r.id)}</span>
          <span class="muted small">${esc(String(r.created_at).slice(0, 16).replace("T", " "))}</span></div>
        <p class="report-text">${esc(r.text)}</p>
        ${r.facts && r.facts.length ? `<div class="facts"><div class="facts-title">\u0627\u0639\u062F\u0627\u062F \u06AF\u0632\u0627\u0631\u0634</div>
          <ul class="clean">${r.facts.map((f) => `<li>\u2022 ${esc(f)}</li>`).join("")}</ul></div>` : ""}
        ${r.data && r.data.birth ? `<div class="chips-row"><span class="chip">${esc(faDate(r.data.birth.jalali_text))}</span>
          <span class="chip">${esc(r.data.birth.weekday)}</span></div>` : ""}
        ${r.data && r.data.cards ? `<div class="tarot-cards">${r.data.cards.map((c) => `
          <article class="tarot-card ${c.orientation === "reversed" ? "reversed" : ""}">
            <img src="${esc(c.image)}" alt="${esc(c.name)}" loading="lazy" />
            <div class="body"><div class="pos">${esc(c.position)}</div><h3>${esc(c.name)}</h3><p>${esc(c.meaning)}</p></div>
          </article>`).join("")}</div>` : ""}
        <div class="actions">
          <a class="btn small" href="/api/dashboard/reports/${r.id}/export" target="_blank">\u2B07\uFE0F \u062E\u0631\u0648\u062C\u06CC JSON</a>
          <button class="btn ghost small" id="modalAgain">\u2728 \u0645\u062A\u0646 \u062A\u0627\u0632\u0647</button>
          <button class="btn ghost small danger-text" id="modalDel">\u{1F5D1}\uFE0F \u062D\u0630\u0641</button>
        </div>
        <div class="note warn">${esc(r.disclaimer)}</div>
      </div>`;
        modal.querySelector(".modal-close").onclick = () => {
          modal.hidden = true;
        };
        modal.onclick = (ev) => {
          if (ev.target === modal) modal.hidden = true;
        };
        modal.querySelector("#modalAgain").onclick = async () => {
          const res = await api(`/dashboard/reports/${id}/regenerate`, { method: "POST" });
          await load();
          openReport(res.id);
        };
        modal.querySelector("#modalDel").onclick = async () => {
          if (!confirm("\u0627\u06CC\u0646 \u06AF\u0632\u0627\u0631\u0634 \u062D\u0630\u0641 \u0634\u0648\u062F\u061F")) return;
          await api(`/dashboard/reports/${id}`, { method: "DELETE" });
          modal.hidden = true;
          toast("\u062D\u0630\u0641 \u0634\u062F", "ok");
          load();
        };
      } catch (e) {
        modal.innerHTML = `<div class="modal-card">${errorBox(e.message)}</div>`;
      }
    }
    root.querySelector("#reportSearch").oninput = debounce(load, 350);
    root.querySelector("#reportModule").onchange = load;
    root.querySelector("#onlyFav").onchange = load;
    bindActions();
  }
  function debounce(fn, ms) {
    let t;
    return (...args) => {
      clearTimeout(t);
      t = setTimeout(() => fn(...args), ms);
    };
  }
  async function timelinePage() {
    const gate = requireAuth();
    if (gate) return gate;
    let data = { events: [] };
    try {
      data = await api("/dashboard/timeline?limit=60");
    } catch (_) {
    }
    return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:28px">\u{1F570}\uFE0F \u062E\u0637 \u0632\u0645\u0627\u0646 \u0641\u0639\u0627\u0644\u06CC\u062A\u200C\u0647\u0627\u06CC \u0645\u0646</h1>
    <p style="margin:0">\u0647\u0631 \u06A9\u0627\u0631\u06CC \u06A9\u0647 \u062F\u0631 \u0633\u06CC\u0633\u062A\u0645 \u0627\u0646\u062C\u0627\u0645 \u062F\u0627\u062F\u0647\u200C\u0627\u06CC\u060C \u0628\u0627 \u062A\u0627\u0631\u06CC\u062E \u0634\u0645\u0633\u06CC.</p>
  </section>
  <div class="card">
    ${data.events.length ? `<ul class="timeline">${data.events.map((e) => `
      <li>
        <span class="tl-icon">${esc(e.icon)}</span>
        <div class="tl-body">
          <div class="tl-title"><a href="#/dashboard">${esc(e.module_title)}</a> <span class="muted small">${esc(e.jalali)}</span></div>
          <p class="muted">${esc(e.excerpt)}\u2026</p>
        </div>
      </li>`).join("")}</ul>` : '<div class="empty">\u0641\u0639\u0627\u0644\u06CC\u062A\u06CC \u062B\u0628\u062A \u0646\u0634\u062F\u0647 \u0627\u0633\u062A.</div>'}
  </div>`;
  }

  // js/pages-admin.js
  var FIELD_TYPES = [
    ["text", "\u0645\u062A\u0646 \u06A9\u0648\u062A\u0627\u0647"],
    ["longtext", "\u0645\u062A\u0646 \u0628\u0644\u0646\u062F"],
    ["number", "\u0639\u062F\u062F"],
    ["range", "\u0628\u0627\u0632\u0647"],
    ["date_jalali", "\u062A\u0627\u0631\u06CC\u062E \u0634\u0645\u0633\u06CC"],
    ["date_gregorian", "\u062A\u0627\u0631\u06CC\u062E \u0645\u06CC\u0644\u0627\u062F\u06CC"],
    ["time", "\u0633\u0627\u0639\u062A"],
    ["select", "\u0627\u0646\u062A\u062E\u0627\u0628 \u06CC\u06A9\u200C\u06AF\u0632\u06CC\u0646\u0647\u200C\u0627\u06CC"],
    ["multiselect", "\u0686\u0646\u062F\u0627\u0646\u062A\u062E\u0627\u0628\u06CC"],
    ["checkbox", "\u062A\u06CC\u06A9"]
  ];
  var FIELD_TEMPLATES = {
    full_name: { key: "full_name", type: "text", label: "\u0646\u0627\u0645 \u0648 \u0646\u0627\u0645 \u062E\u0627\u0646\u0648\u0627\u062F\u06AF\u06CC", required: true },
    birth_date: { key: "birth_date", type: "date_jalali", label: "\u062A\u0627\u0631\u06CC\u062E \u062A\u0648\u0644\u062F (\u0634\u0645\u0633\u06CC)", required: true },
    birth_time: { key: "birth_time", type: "time", label: "\u0633\u0627\u0639\u062A \u062A\u0648\u0644\u062F (\u0627\u062E\u062A\u06CC\u0627\u0631\u06CC)" },
    name1: { key: "name1", type: "text", label: "\u0646\u0627\u0645 \u0627\u0648\u0644", required: true },
    name2: { key: "name2", type: "text", label: "\u0646\u0627\u0645 \u062F\u0648\u0645", required: true },
    spread: {
      key: "spread",
      type: "select",
      label: "\u0646\u0648\u0639 \u067E\u062E\u0634",
      default: "three",
      options: [{ value: "three", label: "\u0633\u0647 \u06A9\u0627\u0631\u062A" }, { value: "single", label: "\u06CC\u06A9 \u06A9\u0627\u0631\u062A" }]
    }
  };
  function adminGate() {
    if (!state.account) return `<div class="card"><h3>\u0648\u0631\u0648\u062F \u0627\u062F\u0645\u06CC\u0646 \u0644\u0627\u0632\u0645 \u0627\u0633\u062A</h3><p><a class="btn" href="#/login?next=%23/admin">\u0648\u0631\u0648\u062F</a></p></div>`;
    if (!state.account.is_admin) {
      return `<div class="card"><h3>\u0627\u06CC\u0646 \u0628\u062E\u0634 \u0641\u0642\u0637 \u0628\u0631\u0627\u06CC \u0627\u062F\u0645\u06CC\u0646 \u0627\u0633\u062A</h3>
      <p class="muted">\u0627\u06AF\u0631 \u062A\u0648 \u0627\u062F\u0645\u06CC\u0646 \u0647\u0633\u062A\u06CC \u0648 \u0647\u0646\u0648\u0632 \u0641\u0639\u0627\u0644 \u0646\u0634\u062F\u0647\u060C \u0628\u0627 \u062A\u0648\u06A9\u0646 \u0627\u062F\u0645\u06CC\u0646 \u0645\u06CC\u200C\u062A\u0648\u0627\u0646\u06CC \u062E\u0648\u062F\u062A \u0631\u0627 \u0627\u0631\u062A\u0642\u0627 \u0628\u062F\u0647\u06CC:</p>
      <div class="row"><input id="promoteUser" placeholder="\u0646\u0627\u0645 \u06A9\u0627\u0631\u0628\u0631\u06CC" value="${esc(state.account.username)}" />
      <input id="promoteToken" type="password" placeholder="ADMIN_TOKEN" />
      <button class="btn" id="promoteBtn">\u0627\u0631\u062A\u0642\u0627 \u0628\u0647 \u0627\u062F\u0645\u06CC\u0646</button></div>
      <div id="promoteOut"></div></div>`;
    }
    return null;
  }
  async function adminPage() {
    const gate = adminGate();
    if (gate) return gate;
    let stats = {};
    let modules = [];
    let users = [];
    let engines = { engines: [] };
    try {
      [stats, modules, users, engines] = await Promise.all([
        api("/admin/stats"),
        api("/admin/modules"),
        api("/admin/users?limit=20"),
        api("/admin/engines")
      ]);
    } catch (e) {
      return errorBox(e.message);
    }
    state.adminModules = modules;
    state.adminEngines = engines;
    return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:30px">\u{1F6E0}\uFE0F \u067E\u0646\u0644 \u0627\u062F\u0645\u06CC\u0646</h1>
    <p style="margin:0">\u0645\u0627\u0698\u0648\u0644 \u0628\u0633\u0627\u0632\u060C \u06AF\u0632\u06CC\u0646\u0647\u200C\u0647\u0627 \u0631\u0627 \u0639\u0648\u0636 \u06A9\u0646\u060C \u06A9\u0627\u0631\u0628\u0631\u0627\u0646 \u0631\u0627 \u0645\u062F\u06CC\u0631\u06CC\u062A \u06A9\u0646.</p>
  </section>

  <div class="grid stats">
    ${metric(faNum(stats.accounts), "\u06A9\u0627\u0631\u0628\u0631")}
    ${metric(faNum(stats.reports), "\u06AF\u0632\u0627\u0631\u0634")}
    ${metric(faNum(stats.reports_7d), "\u06AF\u0632\u0627\u0631\u0634 \u06F7 \u0631\u0648\u0632")}
    ${metric(faNum(stats.modules_enabled) + "/" + faNum(stats.modules_total), "\u0645\u0627\u0698\u0648\u0644 \u0641\u0639\u0627\u0644")}
  </div>

  <div class="tabs" role="tablist">
    <button class="tab active" data-tab="modules">\u{1F4E6} \u0645\u0627\u0698\u0648\u0644\u200C\u0647\u0627</button>
    <button class="tab" data-tab="newmodule">\u2795 \u0645\u0627\u0698\u0648\u0644 \u062C\u062F\u06CC\u062F</button>
    <button class="tab" data-tab="users">\u{1F465} \u06A9\u0627\u0631\u0628\u0631\u0627\u0646</button>
    <button class="tab" data-tab="reports">\u{1F4C4} \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627</button>
  </div>

  <section class="tab-panel" data-panel="modules">
    <div class="card">
      <div class="card-head"><h3>\u0645\u0627\u0698\u0648\u0644\u200C\u0647\u0627\u06CC \u0633\u06CC\u0633\u062A\u0645</h3>
        <button class="btn ghost small" id="reseedBtn">\u0628\u0627\u0632\u06AF\u0631\u062F\u0627\u0646\u062F\u0646 \u067E\u06CC\u0634\u200C\u0641\u0631\u0636\u200C\u0647\u0627</button></div>
      <div class="table-wrap"><table class="table">
        <thead><tr><th>\u06A9\u0644\u06CC\u062F</th><th>\u0639\u0646\u0648\u0627\u0646</th><th>\u0645\u0648\u062A\u0648\u0631</th><th>\u0641\u06CC\u0644\u062F\u0647\u0627</th><th>\u0648\u0636\u0639\u06CC\u062A</th><th>\u0639\u0645\u0644\u06CC\u0627\u062A</th></tr></thead>
        <tbody>
        ${modules.map((m) => `<tr data-key="${esc(m.key)}">
          <td><code>${esc(m.key)}</code>${m.is_system ? ' <span class="chip tiny">\u0633\u06CC\u0633\u062A\u0645\u06CC</span>' : ""}</td>
          <td>${esc(m.icon)} ${esc(m.title)}</td>
          <td><code>${esc(m.engine)}</code></td>
          <td>${faNum(m.fields.length)}</td>
          <td>${m.enabled ? '<span class="badge on">\u0641\u0639\u0627\u0644</span>' : '<span class="badge off">\u062E\u0627\u0645\u0648\u0634</span>'}</td>
          <td class="row-actions">
            <button class="btn ghost small" data-a="edit">\u0648\u06CC\u0631\u0627\u06CC\u0634</button>
            <button class="btn ghost small" data-a="preview">\u067E\u06CC\u0634\u200C\u0646\u0645\u0627\u06CC\u0634</button>
            <button class="btn ghost small" data-a="toggle">${m.enabled ? "\u062E\u0627\u0645\u0648\u0634" : "\u0631\u0648\u0634\u0646"}</button>
            ${m.is_system ? "" : '<button class="btn ghost small danger-text" data-a="delete">\u062D\u0630\u0641</button>'}
          </td>
        </tr>`).join("")}
        </tbody></table></div>
    </div>
    <div id="adminModuleOut"></div>
  </section>

  <section class="tab-panel" data-panel="newmodule" hidden>
    ${moduleEditorHtml(null, engines.engines, engines.field_types)}
  </section>

  <section class="tab-panel" data-panel="users" hidden>
    <div class="card">
      <div class="card-head"><h3>\u06A9\u0627\u0631\u0628\u0631\u0627\u0646</h3><span class="muted">${faNum(users.total)} \u06A9\u0627\u0631\u0628\u0631</span></div>
      <div class="table-wrap"><table class="table">
        <thead><tr><th>#</th><th>\u0646\u0627\u0645 \u06A9\u0627\u0631\u0628\u0631\u06CC</th><th>\u0646\u0627\u0645</th><th>\u062A\u0648\u0644\u062F</th><th>\u06AF\u0632\u0627\u0631\u0634</th><th>\u0648\u0636\u0639\u06CC\u062A</th><th>\u0639\u0645\u0644\u06CC\u0627\u062A</th></tr></thead>
        <tbody>${users.items.map((u) => `<tr data-uid="${u.id}">
          <td>${faNum(u.id)}</td><td><code>${esc(u.username)}</code>${u.is_admin ? ' <span class="chip tiny">\u0627\u062F\u0645\u06CC\u0646</span>' : ""}</td>
          <td>${esc(u.name)}</td><td>${esc(u.birth_jalali)}</td><td>${faNum(u.reports)}</td>
          <td>${u.is_active ? '<span class="badge on">\u0641\u0639\u0627\u0644</span>' : '<span class="badge off">\u063A\u06CC\u0631\u0641\u0639\u0627\u0644</span>'}</td>
          <td class="row-actions">
            <button class="btn ghost small" data-a="toggleActive">${u.is_active ? "\u063A\u06CC\u0631\u0641\u0639\u0627\u0644" : "\u0641\u0639\u0627\u0644"}</button>
            <button class="btn ghost small" data-a="toggleAdmin">${u.is_admin ? "\u062D\u0630\u0641 \u0627\u062F\u0645\u06CC\u0646\u06CC" : "\u0627\u062F\u0645\u06CC\u0646 \u06A9\u0646"}</button>
          </td></tr>`).join("")}</tbody></table></div>
    </div>
  </section>

  <section class="tab-panel" data-panel="reports" hidden>
    <div class="card"><h3>\u0622\u062E\u0631\u06CC\u0646 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627\u06CC \u0633\u06CC\u0633\u062A\u0645</h3><div id="adminReports">${spinner()}</div></div>
  </section>`;
  }
  function moduleEditorHtml(m, engines, fieldTypes) {
    const isNew = !m;
    const engineOptions = (engines || []).map((e) => `<option value="${e.key}" ${m && m.engine === e.key ? "selected" : ""}>${esc(e.label)}</option>`).join("");
    return `
  <div class="card">
    <h3>${isNew ? "\u0633\u0627\u062E\u062A \u0645\u0627\u0698\u0648\u0644 \u062A\u0627\u0632\u0647" : `\u0648\u06CC\u0631\u0627\u06CC\u0634 \u0645\u0627\u0698\u0648\u0644 \xAB${esc(m.title)}\xBB`}</h3>
    <form id="moduleEditor" class="stack">
      <input type="hidden" name="__isNew" value="${isNew ? "1" : "0"}" />
      <div class="row">
        <label class="field">\u06A9\u0644\u06CC\u062F (\u0627\u0646\u06AF\u0644\u06CC\u0633\u06CC\u060C \u06CC\u06A9\u062A\u0627)
          <input name="key" required pattern="[a-z][a-z0-9_]{2,47}" value="${m ? esc(m.key) : ""}" ${m ? "readonly" : ""} placeholder="my_new_module" />
        </label>
        <label class="field">\u0639\u0646\u0648\u0627\u0646
          <input name="title" required maxlength="120" value="${m ? esc(m.title) : ""}" placeholder="\u0645\u062B\u0644\u0627\u064B: \u0641\u0627\u0644 \u0631\u0646\u06AF\u200C\u0647\u0627" />
        </label>
      </div>
      <div class="row">
        <label class="field">\u0622\u06CC\u06A9\u0648\u0646 (\u0627\u06CC\u0645\u0648\u062C\u06CC)
          <input name="icon" maxlength="4" value="${m ? esc(m.icon) : "\u2728"}" />
        </label>
        <label class="field">\u062F\u0633\u062A\u0647
          <input name="category" maxlength="32" value="${m ? esc(m.category) : "general"}" placeholder="daily / astro / fun" />
        </label>
        <label class="field">\u062A\u0631\u062A\u06CC\u0628 \u0646\u0645\u0627\u06CC\u0634
          <input name="sort_order" type="number" value="${m ? m.sort_order : 100}" />
        </label>
      </div>
      <label class="field">\u062A\u0648\u0636\u06CC\u062D \u06A9\u0648\u062A\u0627\u0647
        <input name="description" maxlength="600" value="${m ? esc(m.description) : ""}" />
      </label>
      <label class="field">\u0645\u0648\u062A\u0648\u0631 \u0645\u062D\u0627\u0633\u0628\u0627\u062A\u06CC
        <select name="engine">${engineOptions}</select>
        <span class="help">\u0647\u0631 \u0645\u0648\u062A\u0648\u0631\u060C \u0641\u06CC\u0644\u062F\u0647\u0627\u06CC \u067E\u06CC\u0634\u0646\u0647\u0627\u062F\u06CC \u062E\u0648\u062F\u0634 \u0631\u0627 \u062F\u0627\u0631\u062F\u061B \u0628\u0627 \u062F\u06A9\u0645\u0647\u0654 \xAB\u0627\u0641\u0632\u0648\u062F\u0646 \u0641\u06CC\u0644\u062F \u067E\u06CC\u0634\u0646\u0647\u0627\u062F\u06CC\xBB \u0627\u0636\u0627\u0641\u0647 \u0645\u06CC\u200C\u0634\u0648\u0646\u062F.</span>
      </label>
      <label class="check"><input type="checkbox" name="enabled" ${!m || m.enabled ? "checked" : ""} /> \u0641\u0639\u0627\u0644 \u0628\u0627\u0634\u062F</label>
      <label class="check"><input type="checkbox" name="guest_allowed" ${!m || m.guest_allowed ? "checked" : ""} /> \u0645\u0647\u0645\u0627\u0646 \u0647\u0645 \u0628\u062A\u0648\u0627\u0646\u062F \u0627\u0633\u062A\u0641\u0627\u062F\u0647 \u06A9\u0646\u062F</label>

      <h4 class="sub-title">\u0641\u06CC\u0644\u062F\u0647\u0627\u06CC \u0641\u0631\u0645 (\u067E\u0627\u0631\u0627\u0645\u062A\u0631\u06CC\u06A9)</h4>
      <div id="fieldsList" class="fields-list"></div>
      <div class="actions">
        <button type="button" class="btn ghost small" id="addField">\u2795 \u0627\u0641\u0632\u0648\u062F\u0646 \u0641\u06CC\u0644\u062F</button>
        <button type="button" class="btn ghost small" id="addSuggested">\u2728 \u0627\u0641\u0632\u0648\u062F\u0646 \u0641\u06CC\u0644\u062F \u067E\u06CC\u0634\u0646\u0647\u0627\u062F\u06CC \u0645\u0648\u062A\u0648\u0631</button>
      </div>

      <div class="actions">
        <button class="btn" type="submit">${isNew ? "\u0633\u0627\u062E\u062A \u0645\u0627\u0698\u0648\u0644" : "\u0630\u062E\u06CC\u0631\u0647\u0654 \u062A\u063A\u06CC\u06CC\u0631\u0627\u062A"}</button>
        <button class="btn ghost" type="button" id="validateBtn">\u0628\u0631\u0631\u0633\u06CC \u0635\u062D\u062A</button>
      </div>
    </form>
    <div id="editorOut"></div>
  </div>`;
  }
  function bindAdmin(root) {
    if (!state.account || !state.account.is_admin) {
      const btn = root.querySelector("#promoteBtn");
      if (btn) {
        btn.onclick = async () => {
          const out = root.querySelector("#promoteOut");
          try {
            await api(`/admin/promote-me?username=${encodeURIComponent(root.querySelector("#promoteUser").value)}`, {
              method: "POST",
              headers: { "Content-Type": "application/json", "X-Admin-Token": root.querySelector("#promoteToken").value }
            });
            toast("\u062D\u0627\u0644\u0627 \u0627\u062F\u0645\u06CC\u0646\u06CC! \u0635\u0641\u062D\u0647 \u0631\u0627 \u062A\u0627\u0632\u0647 \u06A9\u0646.", "ok");
            location.reload();
          } catch (e) {
            out.innerHTML = errorBox(e.message);
          }
        };
      }
      return;
    }
    root.querySelectorAll(".tab").forEach((tab) => {
      tab.onclick = () => {
        root.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
        root.querySelectorAll(".tab-panel").forEach((p) => {
          p.hidden = p.dataset.panel !== tab.dataset.tab;
        });
        if (tab.dataset.tab === "reports") loadAdminReports(root);
      };
    });
    root.querySelector("#reseedBtn").onclick = async () => {
      try {
        const r = await api("/admin/modules/reseed", { method: "POST" });
        toast(r.message, "ok");
        location.reload();
      } catch (e) {
        toast(e.message, "error");
      }
    };
    root.querySelectorAll("tr[data-key] [data-a]").forEach((btn) => {
      btn.onclick = async () => {
        const key = btn.closest("tr").dataset.key;
        const act = btn.dataset.a;
        const out = root.querySelector("#adminModuleOut");
        try {
          if (act === "toggle") {
            const r = await api(`/admin/modules/${key}/toggle`, { method: "POST" });
            toast(r.enabled ? "\u0645\u0627\u0698\u0648\u0644 \u0631\u0648\u0634\u0646 \u0634\u062F" : "\u0645\u0627\u0698\u0648\u0644 \u062E\u0627\u0645\u0648\u0634 \u0634\u062F", "ok");
            return location.reload();
          }
          if (act === "delete") {
            if (!confirm(`\u0645\u0627\u0698\u0648\u0644 \xAB${key}\xBB \u062D\u0630\u0641 \u0634\u0648\u062F\u061F`)) return;
            await api(`/admin/modules/${key}`, { method: "DELETE" });
            toast("\u062D\u0630\u0641 \u0634\u062F", "ok");
            return location.reload();
          }
          if (act === "edit") {
            const modules = state.adminModules || [];
            const m = modules.find((x) => x.key === key);
            switchTab(root, "newmodule");
            root.querySelector('[data-panel="newmodule"]').innerHTML = moduleEditorHtml(m, (state.adminEngines || {}).engines, null);
            bindEditor(root, m);
            return;
          }
          if (act === "preview") {
            out.innerHTML = spinner("\u062F\u0631 \u062D\u0627\u0644 \u0627\u062C\u0631\u0627\u06CC \u067E\u06CC\u0634\u200C\u0646\u0645\u0627\u06CC\u0634\u2026");
            const r = await api(`/modules/${key}/preview`, { method: "POST" });
            out.innerHTML = `<div class="card"><h3>\u067E\u06CC\u0634\u200C\u0646\u0645\u0627\u06CC\u0634: ${esc(r.module.title)}</h3>
            <div class="chips-row">${Object.entries(r.sample_inputs).map(([k, v]) => `<span class="chip">${esc(k)}: ${esc(v)}</span>`).join("")}</div>
            <p class="report-text">${esc(r.text)}</p>
            ${r.facts.length ? `<div class="facts"><ul class="clean">${r.facts.map((f) => `<li>\u2022 ${esc(f)}</li>`).join("")}</ul></div>` : ""}
            <p class="muted">\u0627\u06CC\u0646 \u067E\u06CC\u0634\u200C\u0646\u0645\u0627\u06CC\u0634 \u0628\u0627 \u0648\u0631\u0648\u062F\u06CC \u0646\u0645\u0648\u0646\u0647 \u0633\u0627\u062E\u062A\u0647 \u0634\u062F \u0648 \u0630\u062E\u06CC\u0631\u0647 \u0646\u0645\u06CC\u200C\u0634\u0648\u062F.</p></div>`;
          }
        } catch (e) {
          out.innerHTML = errorBox(e.message);
        }
      };
    });
    root.querySelectorAll("tr[data-uid] [data-a]").forEach((btn) => {
      btn.onclick = async () => {
        const uid = btn.closest("tr").dataset.uid;
        const act = btn.dataset.a;
        try {
          if (act === "toggleActive") {
            const text = btn.textContent.trim();
            await api(`/admin/users/${uid}`, { method: "PATCH", body: JSON.stringify({ is_active: text === "\u0641\u0639\u0627\u0644" }) });
          } else {
            const text = btn.textContent.trim();
            await api(`/admin/users/${uid}`, { method: "PATCH", body: JSON.stringify({ is_admin: text === "\u0627\u062F\u0645\u06CC\u0646 \u06A9\u0646" }) });
          }
          toast("\u0628\u0647\u200C\u0631\u0648\u0632\u0631\u0633\u0627\u0646\u06CC \u0634\u062F", "ok");
          location.reload();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
    bindEditor(root, null);
    const addBtn = root.querySelector('[data-panel="newmodule"] #addField');
    if (addBtn) addBtn.onclick = () => addFieldRow(root.querySelector('[data-panel="newmodule"]'), null);
  }
  function switchTab(root, name) {
    root.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
    root.querySelectorAll(".tab-panel").forEach((p) => {
      p.hidden = p.dataset.panel !== name;
    });
  }
  function addFieldRow(scope, field2) {
    const list = scope.querySelector("#fieldsList");
    const id = `f${Date.now()}${Math.floor(Math.random() * 999)}`;
    const f = field2 || { key: "", type: "text", label: "", required: false, options: [] };
    const el = document.createElement("div");
    el.className = "field-row";
    el.dataset.id = id;
    el.innerHTML = `
    <div class="fr-grid">
      <input name="key" placeholder="key" value="${esc(f.key)}" pattern="[a-z][a-z0-9_]{1,31}" />
      <input name="label" placeholder="\u0628\u0631\u0686\u0633\u0628 \u0641\u0627\u0631\u0633\u06CC" value="${esc(f.label)}" />
      <select name="type">${FIELD_TYPES.map(([v, l]) => `<option value="${v}" ${f.type === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <label class="check inline"><input type="checkbox" name="required" ${f.required ? "checked" : ""} /> \u0627\u062C\u0628\u0627\u0631\u06CC</label>
      <input name="default" placeholder="\u067E\u06CC\u0634\u200C\u0641\u0631\u0636" value="${f.default !== void 0 && f.default !== null ? esc(f.default) : ""}" />
      <input name="options" placeholder="\u06AF\u0632\u06CC\u0646\u0647\u200C\u0647\u0627 \u0628\u0627 \u06A9\u0627\u0645\u0627: a,b,c" value="${(f.options || []).map((o) => typeof o === "string" ? o : o.value).join(",")}" />
      <button type="button" class="btn ghost small danger-text" data-remove>\u2715</button>
    </div>`;
    el.querySelector("[data-remove]").onclick = () => el.remove();
    list.appendChild(el);
  }
  function readFields(scope) {
    const fields = [];
    scope.querySelectorAll(".field-row").forEach((row) => {
      const type = row.querySelector("[name=type]").value;
      const f = {
        key: row.querySelector("[name=key]").value.trim(),
        label: row.querySelector("[name=label]").value.trim(),
        type,
        required: row.querySelector("[name=required]").checked
      };
      const def = row.querySelector("[name=default]").value.trim();
      if (def) f.default = def;
      const opts = row.querySelector("[name=options]").value.trim();
      if (opts && ["select", "multiselect"].includes(type)) {
        f.options = opts.split(",").map((s) => s.trim()).filter(Boolean).map((s) => {
          const [value, label] = s.split(":").map((x) => x.trim());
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
    const form = scope.querySelector("#moduleEditor");
    if (!form) return;
    if (existing && existing.fields && !form.dataset.filled) {
      form.dataset.filled = "1";
      existing.fields.forEach((f) => addFieldRow(scope, f));
    }
    scope.querySelector("#addField").onclick = () => addFieldRow(scope, null);
    scope.querySelector("#addSuggested").onclick = () => {
      const engineKey = form.querySelector("[name=engine]").value;
      const meta = ((state.adminEngines || {}).engines || []).find((e) => e.key === engineKey);
      if (!meta) return;
      meta.suggested_fields.forEach((key) => {
        const tpl = FIELD_TEMPLATES[key];
        if (tpl) addFieldRow(scope, tpl);
      });
      toast("\u0641\u06CC\u0644\u062F\u0647\u0627\u06CC \u067E\u06CC\u0634\u0646\u0647\u0627\u062F\u06CC \u0627\u0636\u0627\u0641\u0647 \u0634\u062F\u0646\u062F", "ok");
    };
    scope.querySelector("#validateBtn").onclick = async () => {
      const out = scope.querySelector("#editorOut");
      try {
        const r = await api("/modules/validate-schema", { method: "POST", body: JSON.stringify({ fields: readFields(scope) }) });
        out.innerHTML = r.ok ? `<div class="note">\u2705 \u062A\u0639\u0631\u06CC\u0641 \u0641\u06CC\u0644\u062F\u0647\u0627 \u062F\u0631\u0633\u062A \u0627\u0633\u062A (${faNum(r.fields.length)} \u0641\u06CC\u0644\u062F).</div>` : errorBox(r.error);
      } catch (e) {
        out.innerHTML = errorBox(e.message);
      }
    };
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const out = scope.querySelector("#editorOut");
      const isNew = form.querySelector("[name=__isNew]").value === "1";
      const payload = {
        key: form.querySelector("[name=key]").value.trim(),
        title: form.querySelector("[name=title]").value.trim(),
        description: form.querySelector("[name=description]").value.trim(),
        icon: form.querySelector("[name=icon]").value.trim() || "\u2728",
        category: form.querySelector("[name=category]").value.trim() || "general",
        engine: form.querySelector("[name=engine]").value,
        sort_order: parseInt(form.querySelector("[name=sort_order]").value, 10) || 100,
        enabled: form.querySelector("[name=enabled]").checked,
        guest_allowed: form.querySelector("[name=guest_allowed]").checked,
        fields: readFields(scope)
      };
      try {
        if (isNew) await api("/admin/modules", { method: "POST", body: JSON.stringify(payload) });
        else {
          const { key, ...rest } = payload;
          await api(`/admin/modules/${key}`, { method: "PATCH", body: JSON.stringify(rest) });
        }
        out.innerHTML = '<div class="note">\u2705 \u0630\u062E\u06CC\u0631\u0647 \u0634\u062F.</div>';
        toast("\u0645\u0627\u0698\u0648\u0644 \u0630\u062E\u06CC\u0631\u0647 \u0634\u062F \u2705", "ok");
        setTimeout(() => location.reload(), 800);
      } catch (e) {
        out.innerHTML = errorBox(e.message);
      }
    };
  }
  async function loadAdminReports(root) {
    const host = root.querySelector("#adminReports");
    try {
      const data = await api("/admin/reports?limit=40");
      host.innerHTML = `<div class="table-wrap"><table class="table">
      <thead><tr><th>#</th><th>\u06A9\u0627\u0631\u0628\u0631</th><th>\u0645\u0627\u0698\u0648\u0644</th><th>\u0639\u0646\u0648\u0627\u0646</th><th>\u0633\u0628\u06A9</th><th>\u062E\u0644\u0627\u0635\u0647</th></tr></thead>
      <tbody>${data.items.map((r) => `<tr>
        <td>${faNum(r.id)}</td><td><code>${esc(r.user)}</code></td><td>${esc(r.module)}</td>
        <td>${esc(r.title)}</td><td><span class="chip tiny">${esc(r.variant)}</span></td>
        <td class="muted small">${esc(r.excerpt)}\u2026</td></tr>`).join("")}</tbody></table></div>`;
    } catch (e) {
      host.innerHTML = errorBox(e.message);
    }
  }

  // js/router.js
  var app = document.getElementById("app");
  async function homePage() {
    const t = jalaliToday();
    const a = state.account;
    const mods = state.modules.slice(0, 6);
    return `
  <section class="hero">
    <div class="hero-badge">${esc(t.text)}</div>
    <h1>\u0641\u0627\u0644\u060C \u062A\u0627\u0631\u0648\u062A \u0648 \u0637\u0627\u0644\u0639\u200C\u0628\u06CC\u0646\u06CC \u2014 \u0634\u0641\u0627\u0641 \u0648 \u0628\u06CC\u200C\u062A\u0631\u0633</h1>
    <p>\u0627\u06CC\u0646\u062C\u0627 \u0647\u06CC\u0686 \u067E\u06CC\u0634\u200C\u0628\u06CC\u0646\u06CC \u0642\u0637\u0639\u06CC\u060C \u062A\u0631\u0633\u200C\u0641\u0631\u0648\u0634\u06CC \u06CC\u0627 \u067E\u0631\u062F\u0627\u062E\u062A\u06CC \u0646\u06CC\u0633\u062A.
       \u062D\u0633\u0627\u0628 \u0628\u0633\u0627\u0632\u060C \u0645\u0627\u0698\u0648\u0644\u200C\u0647\u0627 \u0631\u0627 \u0627\u0646\u062A\u062E\u0627\u0628 \u06A9\u0646 \u0648 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627\u06CC\u062A \u0631\u0627 \u062F\u0631 \u062F\u0627\u0634\u0628\u0648\u0631\u062F \u062E\u0648\u062F\u062A \u0628\u0628\u06CC\u0646.</p>
    <div class="hero-actions">
      ${a ? `<a class="btn" href="#/modules">\u0634\u0631\u0648\u0639 \u06CC\u06A9 \u06AF\u0632\u0627\u0631\u0634 \u2728</a>
           <a class="btn ghost" href="#/dashboard">\u062F\u0627\u0634\u0628\u0648\u0631\u062F \u0645\u0646</a>` : `<a class="btn" href="#/register">\u0633\u0627\u062E\u062A \u062D\u0633\u0627\u0628 (\u0631\u0627\u06CC\u06AF\u0627\u0646)</a>
           <a class="btn ghost" href="#/modules">\u0627\u0645\u062A\u062D\u0627\u0646 \u0628\u062F\u0648\u0646 \u062B\u0628\u062A\u200C\u0646\u0627\u0645</a>`}
    </div>
  </section>

  <div class="grid" style="margin-top:26px">
    ${mods.map((m) => `
      <a class="tile module-tile" href="#/m/${encodeURIComponent(m.key)}">
        <div class="emoji">${esc(m.icon)}</div><h3>${esc(m.title)}</h3><p>${esc(m.description)}</p>
      </a>`).join("")}
    <a class="tile module-tile all" href="#/modules"><div class="emoji">\u{1F9E9}</div>
      <h3>\u0647\u0645\u0647\u0654 \u0645\u0627\u0698\u0648\u0644\u200C\u0647\u0627</h3><p>\u0647\u0631 \u0627\u0645\u06A9\u0627\u0646\u06CC \u06A9\u0647 \u0627\u062F\u0645\u06CC\u0646 \u062A\u0639\u0631\u06CC\u0641 \u06A9\u0631\u062F\u0647\u060C \u0647\u0645\u06CC\u0646\u200C\u062C\u0627\u0633\u062A.</p></a>
  </div>

  <div class="grid-2" style="margin-top:22px">
    <div class="card">
      <h2>\u0686\u0647 \u0686\u06CC\u0632\u06CC <em>\u0647\u0633\u062A</em> \u0648 \u0686\u0647 \u0686\u06CC\u0632\u06CC <em>\u0646\u06CC\u0633\u062A</em></h2>
      <ul class="clean two-col">
        <li>\u2705 \u0633\u0631\u06AF\u0631\u0645\u06CC \u0634\u0627\u062F\u060C \u0628\u062F\u0648\u0646 \u062A\u0631\u0633</li>
        <li>\u2705 \u0645\u062D\u0627\u0633\u0628\u0627\u062A \u0646\u062C\u0648\u0645\u06CC \u0648 \u0639\u062F\u062F\u06CC \u0648\u0627\u0642\u0639\u06CC</li>
        <li>\u2705 \u0622\u0645\u0648\u0632\u0634 \u062A\u0634\u062E\u06CC\u0635 \u06A9\u0644\u0627\u0647\u0628\u0631\u062F\u0627\u0631\u06CC</li>
        <li>\u2705 \u062F\u0627\u0634\u0628\u0648\u0631\u062F \u06A9\u0627\u0645\u0644 \u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627</li>
        <li>\u274C \u067E\u06CC\u0634\u200C\u0628\u06CC\u0646\u06CC \u0622\u06CC\u0646\u062F\u0647</li>
        <li>\u274C \u062F\u0631\u0645\u0627\u0646/\u062A\u0648\u0635\u06CC\u0647\u0654 \u0645\u0627\u0644\u06CC/\u062D\u0642\u0648\u0642\u06CC</li>
        <li>\u274C \u0637\u0644\u0633\u0645 \u0648 \u0628\u062E\u062A\u200C\u06AF\u0634\u0627\u06CC\u06CC</li>
        <li>\u274C \u0647\u06CC\u0686 \u067E\u0631\u062F\u0627\u062E\u062A\u06CC</li>
      </ul>
    </div>
    <div class="card">
      <h2>\u06AF\u0632\u0627\u0631\u0634\u200C\u0647\u0627 \u06CC\u06A9\u0633\u0627\u0646 \u0646\u06CC\u0633\u062A\u0646\u062F</h2>
      <p>\u0628\u0631\u0627\u06CC \u0647\u0631 \u0646\u0641\u0631 \u06CC\u06A9 <code>seed</code> \u0627\u0632 \u0646\u0627\u0645\u060C \u062A\u0627\u0631\u06CC\u062E \u062A\u0648\u0644\u062F \u0648 \u0645\u0627\u0698\u0648\u0644 \u0633\u0627\u062E\u062A\u0647 \u0645\u06CC\u200C\u0634\u0648\u062F\u061B
         \u0647\u0631 \u0628\u0627\u0631 \u0647\u0645 \u06CC\u06A9 \xAB\u0633\u0628\u06A9\xBB \u062A\u0627\u0632\u0647 (\u0634\u0627\u0639\u0631\u0627\u0646\u0647\u060C \u06AF\u0631\u0645\u060C \u0628\u0627\u0632\u06CC\u06AF\u0648\u0634\u060C \u0631\u0648\u0627\u06CC\u062A\u2026) \u0627\u0646\u062A\u062E\u0627\u0628 \u0645\u06CC\u200C\u0634\u0648\u062F.
         \u0646\u062A\u06CC\u062C\u0647: \u0647\u06CC\u0686 \u062F\u0648 \u06AF\u0632\u0627\u0631\u0634\u06CC \u0634\u0628\u06CC\u0647 \u0647\u0645 \u0646\u06CC\u0633\u062A\u0646\u062F.</p>
      <div class="chips-row">
        <span class="chip">\u06F6 \u0633\u0628\u06A9 \u0645\u062A\u0646</span><span class="chip">\u06F5 \u0628\u0627\u0646\u06A9 \u062C\u0645\u0644\u0647</span>
        <span class="chip">\u06F8 \u0645\u0636\u0645\u0648\u0646</span><span class="chip">seed \u0627\u062E\u062A\u0635\u0627\u0635\u06CC \u0647\u0631 \u0646\u0641\u0631</span>
      </div>
      ${a ? "" : '<p class="note warn">\u0628\u0631\u0627\u06CC \u0630\u062E\u06CC\u0631\u0647\u0654 \u062A\u0627\u0631\u06CC\u062E\u0686\u0647\u060C \u062D\u0633\u0627\u0628 \u0628\u0633\u0627\u0632. \u0628\u062F\u0648\u0646 \u062D\u0633\u0627\u0628 \u0647\u0645 \u0645\u06CC\u200C\u062A\u0648\u0627\u0646\u06CC \u06AF\u0632\u0627\u0631\u0634 \u0628\u06AF\u06CC\u0631\u06CC.</p>'}
    </div>
  </div>`;
  }
  async function educationPage() {
    let posts = [];
    try {
      posts = await api("/education/posts");
    } catch (_) {
    }
    return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:30px">\u{1F6E1}\uFE0F \u0622\u0645\u0648\u0632\u0634 \u0636\u062F\u06A9\u0644\u0627\u0647\u0628\u0631\u062F\u0627\u0631\u06CC</h1>
    <p style="margin:0">\u0647\u0641\u062A \u0645\u0642\u0627\u0644\u0647\u0654 \u06A9\u0648\u062A\u0627\u0647 \u0628\u0631\u0627\u06CC \u0634\u0646\u0627\u062E\u062A\u0646 \u062A\u0644\u0647\u0654 \u062A\u0631\u0633\u200C\u0641\u0631\u0648\u0634\u06CC\u060C \u062D\u0642\u0648\u0642 \u062E\u0648\u062F\u062A \u0648 \u0645\u0633\u06CC\u0631 \u0634\u06A9\u0627\u06CC\u062A.</p>
  </section>
  <div class="grid">
    ${posts.map((p) => `<a class="tile" href="#/education/${encodeURIComponent(p.slug)}">
      <div class="emoji">${p.category === "scam" ? "\u{1F6A8}" : p.category === "legal" ? "\u2696\uFE0F" : p.category === "rights" ? "\u{1F510}" : "\u{1F9ED}"}</div>
      <h3>${esc(p.title)}</h3><p>${esc(p.summary)}</p></a>`).join("")}
  </div>
  <div class="card" style="margin-top:20px">
    <h3>\u0627\u06AF\u0631 \u0647\u0645\u06CC\u0646 \u062D\u0627\u0644\u0627 \u062F\u0631 \u062E\u0637\u0631 \u0647\u0633\u062A\u06CC</h3>
    <p>\u0627\u0648\u0631\u0698\u0627\u0646\u0633 \u0627\u062C\u062A\u0645\u0627\u0639\u06CC <strong>\u06F1\u06F2\u06F3</strong> \xB7 \u067E\u0644\u06CC\u0633 <strong>\u06F1\u06F1\u06F0</strong> \xB7 \u0627\u0648\u0631\u0698\u0627\u0646\u0633 <strong>\u06F1\u06F1\u06F5</strong></p>
  </div>`;
  }
  async function articlePage(slug) {
    let post;
    try {
      post = await api(`/education/posts/${encodeURIComponent(slug)}`);
    } catch (e) {
      return errorBox(e.message);
    }
    return `<article class="article"><a href="#/education">\u2190 \u0628\u0627\u0632\u06AF\u0634\u062A</a>
    <h1>${esc(post.title)}</h1><p class="muted">${esc(post.summary)}</p>
    ${miniMarkdown(post.body)}
    <div class="note warn" style="margin-top:24px">\u{1F3B2} \u0627\u06CC\u0646 \u0645\u0642\u0627\u0644\u0647 \u0622\u0645\u0648\u0632\u0634\u06CC \u0627\u0633\u062A\u060C \u0646\u0647 \u0645\u0634\u0627\u0648\u0631\u0647\u0654 \u062D\u0642\u0648\u0642\u06CC.</div></article>`;
  }
  function miniMarkdown(md) {
    const lines = esc(md).split("\n");
    let html = "";
    let inList = false;
    let ordered = false;
    const closeList = () => {
      if (inList) {
        html += ordered ? "</ol>" : "</ul>";
        inList = false;
      }
    };
    for (const raw of lines) {
      const line = raw.trim();
      if (!line) {
        closeList();
        continue;
      }
      if (line.startsWith("## ")) {
        closeList();
        html += `<h2>${line.slice(3)}</h2>`;
        continue;
      }
      if (line.startsWith("> ")) {
        closeList();
        html += `<blockquote>${line.slice(2)}</blockquote>`;
        continue;
      }
      const ol = line.match(/^(\d+)\.\s+(.*)$/);
      if (ol) {
        if (!inList || !ordered) {
          closeList();
          html += "<ol>";
          inList = true;
          ordered = true;
        }
        html += `<li>${ol[2]}</li>`;
        continue;
      }
      if (line.startsWith("- ")) {
        if (!inList || ordered) {
          closeList();
          html += "<ul>";
          inList = true;
          ordered = false;
        }
        html += `<li>${line.slice(2)}</li>`;
        continue;
      }
      closeList();
      html += `<p>${line.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/\[(.+?)\]\((https?:\/\/[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')}</p>`;
    }
    closeList();
    return html;
  }
  async function reportPage() {
    return `
  <section class="hero" style="text-align:start;padding-top:8px">
    <h1 style="font-size:30px">\u{1F54A}\uFE0F \u06AF\u0632\u0627\u0631\u0634 \u0646\u0627\u0634\u0646\u0627\u0633</h1>
    <p style="margin:0">\u0627\u06AF\u0631 \u0628\u0627 \u062A\u0631\u0633\u200C\u0641\u0631\u0648\u0634\u06CC \u06CC\u0627 \u0622\u0632\u0627\u0631 \u0631\u0648\u0628\u0647\u200C\u0631\u0648 \u0634\u062F\u06CC\u060C \u0628\u062F\u0648\u0646 \u0647\u06CC\u0686 \u0634\u0646\u0627\u0633\u0647\u200C\u0627\u06CC \u06AF\u0632\u0627\u0631\u0634 \u0628\u062F\u0647.</p>
  </section>
  <div class="grid-2">
    <div class="card">
      <h3>\u0686\u0647 \u0686\u06CC\u0632\u06CC \u0630\u062E\u06CC\u0631\u0647 \u0645\u06CC\u200C\u0634\u0648\u062F\u061F</h3>
      <ul class="clean"><li>\u062F\u0633\u062A\u0647\u0654 \u06AF\u0632\u0627\u0631\u0634 \u0648 \u0645\u062A\u0646 \u062A\u0648</li><li>\u062A\u0627\u0631\u06CC\u062E \u062B\u0628\u062A</li></ul>
      <h3>\u0686\u0647 \u0686\u06CC\u0632\u06CC \u0630\u062E\u06CC\u0631\u0647 <em>\u0646\u0645\u06CC\u200C\u0634\u0648\u062F</em>\u061F</h3>
      <ul class="clean"><li>\u0646\u0627\u0645\u060C \u0627\u06CC\u0645\u06CC\u0644\u060C \u0634\u0645\u0627\u0631\u0647 \u062A\u0644\u0641\u0646\u060C IP</li><li>\u0634\u0646\u0627\u0633\u0647\u0654 \u06A9\u0627\u0631\u0628\u0631\u06CC</li></ul>
      <div class="note">\u0627\u06CC\u0645\u06CC\u0644/\u0634\u0645\u0627\u0631\u0647/\u06A9\u0627\u0631\u062A/\u0644\u06CC\u0646\u06A9 \u062E\u0648\u062F\u06A9\u0627\u0631 \u062D\u0630\u0641 \u0645\u06CC\u200C\u0634\u0648\u0646\u062F.</div>
    </div>
    <div class="card">
      <form id="reportForm" class="stack">
        <label class="field">\u062F\u0633\u062A\u0647
          <select name="category">
            <option value="fear_selling">\u062A\u0631\u0633\u200C\u0641\u0631\u0648\u0634\u06CC</option>
            <option value="fake_astrology">\u0641\u0627\u0644/\u0637\u0627\u0644\u0639\u200C\u0628\u06CC\u0646\u06CC \u0641\u0631\u06CC\u0628\u0646\u062F\u0647</option>
            <option value="harassment">\u0622\u0632\u0627\u0631 \u06CC\u0627 \u062A\u0647\u062F\u06CC\u062F</option>
            <option value="fraud">\u06A9\u0644\u0627\u0647\u0628\u0631\u062F\u0627\u0631\u06CC \u0645\u0627\u0644\u06CC</option>
            <option value="other">\u062F\u06CC\u06AF\u0631</option>
          </select>
        </label>
        <label class="field">\u062A\u0648\u0636\u06CC\u062D (\u062D\u062F\u0627\u0642\u0644 \u06F1\u06F0 \u06A9\u0627\u0631\u0627\u06A9\u062A\u0631)
          <textarea name="description" required minlength="10" maxlength="3000"></textarea>
        </label>
        <button class="btn" type="submit">\u062B\u0628\u062A \u0646\u0627\u0634\u0646\u0627\u0633 \u{1F54A}\uFE0F</button>
      </form>
      <div id="reportOut"></div>
    </div>
  </div>`;
  }
  function bindReport(root) {
    const form = root.querySelector("#reportForm");
    const out = root.querySelector("#reportOut");
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const btn = form.querySelector("button");
      btn.disabled = true;
      try {
        const data = await api("/report", {
          method: "POST",
          body: JSON.stringify({ category: form.querySelector("[name=category]").value, description: form.querySelector("[name=description]").value })
        });
        out.innerHTML = `<div class="note">\u2705 ${esc(data.message)}</div>`;
        form.reset();
      } catch (e) {
        out.innerHTML = errorBox(e.message);
      } finally {
        btn.disabled = false;
      }
    };
  }
  var routes = [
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
    [/^\/report$/, () => reportPage()]
  ];
  var binders = {
    "/register": bindRegister,
    "/login": bindLogin,
    "/profile": bindProfile,
    "/dashboard": bindDashboard,
    "/admin": bindAdmin
  };
  async function render() {
    const raw = location.hash.replace(/^#/, "") || "/";
    const [path, queryStr] = raw.split("?");
    const query = Object.fromEntries(new URLSearchParams(queryStr || ""));
    const routeName = path.split("/")[1] || "home";
    setActiveNav(routeName === "m" ? "modules" : routeName);
    app.innerHTML = spinner();
    const match = routes.find(([re]) => re.test(path));
    if (!match) {
      app.innerHTML = `<div class="note warn">\u0635\u0641\u062D\u0647 \u067E\u06CC\u062F\u0627 \u0646\u0634\u062F. <a href="#/home">\u062E\u0627\u0646\u0647</a></div>`;
      return;
    }
    try {
      app.innerHTML = await match[1](path.match(match[0]), query);
      if (path.startsWith("/m/")) bindModulePage(app);
      else if (path.includes("/education/")) {
      } else if (binders[path]) binders[path](app);
      if (path === "/report") bindReport(app);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) {
      app.innerHTML = errorBox(e.message || "\u062E\u0637\u0627\u06CC \u0646\u0627\u0645\u0634\u062E\u0635");
    }
  }
  async function boot() {
    window.__todayJalali = jalaliToday();
    mountNav();
    await loadSession();
    await loadModules();
    mountNav();
    await render();
    window.addEventListener("hashchange", render);
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {
      });
    }
  }
  window.addEventListener("DOMContentLoaded", boot);
})();
