/* HyperFlow Desk — theme boot (CSP-safe: no inline scripts anywhere).
 * پوسته‌ها: dark (سیاه) / light (شیری) / gray (خاکستری) — کلید hf_theme.
 * فونت: small / normal / large — کلید hf_font (پیش‌فرض large).
 *
 * رفع باگ ۲۰۲۶-۱۲-۱۸: ذخیره‌سازی بین دو داشبورد (پورت 8080 و 8081) مشترک نیست
 * (localStorage مخصوص host:port است). راه‌حل: کوکی (بین پورت‌های یک host مشترک است)
 * + localStorage به‌عنوان پشتیبان؛ و با هر بار برگشت به تب مرورگر، مقدار جدید
 * به‌صورت زنده اعمال می‌شود (بدون نیاز به رفرش دستی).
 */
(function () {
  "use strict";

  function readVal(key) {
    try {
      var m = document.cookie.match(new RegExp("(?:^|; )" + key + "=([^;]*)"));
      if (m && m[1]) return decodeURIComponent(m[1]);
    } catch (e) { /* ignore */ }
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }

  function writeVal(key, val) {
    try { localStorage.setItem(key, val); } catch (e) { /* ignore */ }
    try {
      document.cookie = key + "=" + encodeURIComponent(val) +
        "; path=/; max-age=31536000; SameSite=Lax";
    } catch (e) { /* ignore */ }
  }

  /* ==== پوستهٔ سه‌حالته ==== */
  var savedTheme = readVal("hf_theme");
  if (savedTheme) {
    document.documentElement.dataset.theme = savedTheme;
  }

  function setTheme(name) {
    writeVal("hf_theme", name);
    document.documentElement.dataset.theme = name;
    location.reload(); // بازسازی نمودارها/بوم‌ها با رنگ‌های پوستهٔ جدید
  }
  window.setTheme = setTheme;

  function wireThemeButtons() {
    document.querySelectorAll("[data-set-theme]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setTheme(btn.getAttribute("data-set-theme"));
      });
    });
    markThemeButtons();
  }
  function markThemeButtons() {
    var cur = document.documentElement.dataset.theme || "dark";
    ["dark", "light", "gray"].forEach(function (name) {
      var el = document.getElementById("th-" + name);
      if (el) el.classList.toggle("active", name === cur);
    });
  }

  /* ==== اندازهٔ فونت ==== */
  var LEVELS = ["small", "normal", "large"];
  var savedFont = readVal("hf_font");
  if (!savedFont || LEVELS.indexOf(savedFont) < 0) savedFont = "large";
  document.documentElement.dataset.font = savedFont;

  function setFontScale(level) {
    if (LEVELS.indexOf(level) < 0) return;
    document.documentElement.dataset.font = level;
    writeVal("hf_font", level);
    markFontButtons();
  }
  function markFontButtons() {
    var cur = document.documentElement.dataset.font || "large";
    document.querySelectorAll("[data-font-scale]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-font-scale") === cur);
    });
  }
  window.setFontScale = setFontScale;

  /* ==== همگام‌سازی زنده بین تب‌های مرورگر/دو داشبورد ====
   * با برگشت به این تب، مقداری که روی داشبورد دیگر تنظیم شده اعمال می‌شود. */
  function resyncFromStore() {
    var th = readVal("hf_theme");
    if (th && th !== document.documentElement.dataset.theme) {
      document.documentElement.dataset.theme = th;
      markThemeButtons();
    }
    var ft = readVal("hf_font");
    if (ft && LEVELS.indexOf(ft) >= 0 && ft !== document.documentElement.dataset.font) {
      document.documentElement.dataset.font = ft;
      markFontButtons();
    }
  }
  window.addEventListener("focus", resyncFromStore);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) resyncFromStore();
  });

  function wireFontButtons() {
    document.querySelectorAll("[data-font-scale]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setFontScale(btn.getAttribute("data-font-scale"));
      });
    });
    markFontButtons();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      wireThemeButtons();
      wireFontButtons();
    });
  } else {
    wireThemeButtons();
    wireFontButtons();
  }
})();
