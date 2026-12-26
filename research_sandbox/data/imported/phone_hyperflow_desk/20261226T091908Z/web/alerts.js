(function () {
  let audioCtx = null;
  let audioEnabled = false;
  const POLL_MS = 4000;

  const exchangeEl = document.getElementById("exchange");
  const symbolEl = document.getElementById("symbol");
  const condEl = document.getElementById("condition");
  const minEl = document.getElementById("minPrice");
  const maxEl = document.getElementById("maxPrice");
  const minWrap = document.getElementById("minWrap");
  const maxWrap = document.getElementById("maxWrap");
  const noteEl = document.getElementById("note");
  const repeatEl = document.getElementById("repeat");
  const formEl = document.getElementById("alertForm");
  const formErr = document.getElementById("formErr");
  const bodyEl = document.getElementById("alertsBody");
  const livePricesEl = document.getElementById("livePrices");
  const statusTxt = document.getElementById("statusTxt");
  const toastEl = document.getElementById("toast");

  function syncFields() {
    const c = condEl.value;
    minWrap.style.display = c === "below" ? "none" : "";
    maxWrap.style.display = c === "above" ? "none" : "";
  }
  condEl.addEventListener("change", syncFields);
  syncFields();

  function playBeep(times) {
    try {
      if (!audioCtx) {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        if (!Ctx) return;
        audioCtx = new Ctx();
      }
      if (audioCtx.state === "suspended") {
        audioCtx.resume().catch(() => {});
      }
      const n = times || 3;
      const now = audioCtx.currentTime;
      for (let i = 0; i < n; i++) {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(i % 2 === 0 ? 880 : 1175, now + i * 0.24);
        gain.gain.setValueAtTime(0.22, now + i * 0.24);
        gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.24 + 0.19);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now + i * 0.24);
        osc.stop(now + i * 0.24 + 0.2);
      }
    } catch (_e) {}
  }

  function showToast(msg) {
    toastEl.textContent = msg;
    toastEl.style.display = "block";
    clearTimeout(toastEl._t);
    toastEl._t = setTimeout(() => { toastEl.style.display = "none"; }, 8000);
  }

  function notifyUser(alertObj) {
    const msg = `🔔 ${alertObj.exchange} · ${alertObj.symbol} رسید به قیمت ${alertObj.last_price}${alertObj.note ? " — " + alertObj.note : ""}`;
    showToast(msg);
    playBeep(4);
    try {
      if (navigator.vibrate) navigator.vibrate([250, 100, 250, 100, 350]);
    } catch (_e) {}
    try {
      if ("Notification" in window && Notification.permission === "granted") {
        new Notification("HyperFlow هشدار قیمتی", { body: msg });
      }
    } catch (_e) {}
  }

  document.getElementById("beepEnableBtn").addEventListener("click", () => {
    audioEnabled = true;
    playBeep(2);
    showToast("🔊 بوق فعال شد — وقتی قیمت به محدوده برسد صدا پخش می‌شود.");
  });

  document.getElementById("notifBtn").addEventListener("click", async () => {
    if (!("Notification" in window)) {
      showToast("مرورگر شما اعلان سیستم را پشتیبانی نمی‌کند؛ بوق داخل صفحه فعال می‌ماند.");
      return;
    }
    const perm = await Notification.requestPermission();
    showToast(perm === "granted" ? "✅ اعلان مرورگر فعال شد." : "اجازهٔ اعلان داده نشد.");
  });

  function fmtCond(a) {
    if (a.condition === "inside_range") return `${a.min_price} تا ${a.max_price}`;
    if (a.condition === "above") return `>= ${a.min_price}`;
    return `<= ${a.max_price}`;
  }

  function renderPrices(prices) {
    livePricesEl.innerHTML = "";
    const entries = Object.entries(prices || {});
    if (!entries.length) {
      livePricesEl.textContent = "اتصال برقرار نیست؛ قیمت زنده‌ای از صرافی دریافت نشد.";
      return;
    }
    entries.sort().forEach(([k, v]) => {
      const span = document.createElement("span");
      span.className = "pill";
      span.textContent = `${k}: ${Number(v).toLocaleString("en-US", { maximumFractionDigits: 4 })}`;
      livePricesEl.appendChild(span);
    });
  }

  function renderAlerts(list) {
    bodyEl.innerHTML = "";
    if (!list || !list.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 7;
      td.style.color = "#94a3b8";
      td.textContent = "هنوز هشداری ثبت نشده است.";
      tr.appendChild(td);
      bodyEl.appendChild(tr);
      return;
    }
    list.forEach((a) => {
      const tr = document.createElement("tr");
      const cells = [
        a.exchange === "BITUNIX_FUTURES" ? "Bitunix" : "Hyperliquid",
        a.symbol,
        fmtCond(a),
        a.note || "—",
        a.is_active ? "فعال" : `بوق خورد (${a.last_price ?? ""})`,
        String(a.triggered_count || 0),
      ];
      cells.forEach((txt, idx) => {
        const td = document.createElement("td");
        td.textContent = txt;
        if (idx === 4) td.className = a.is_active ? "st-on" : "st-hit";
        tr.appendChild(td);
      });
      const act = document.createElement("td");
      if (!a.is_active) {
        const rBtn = document.createElement("button");
        rBtn.className = "btn sm ok";
        rBtn.type = "button";
        rBtn.textContent = "فعال‌سازی دوباره";
        rBtn.style.marginInlineEnd = "6px";
        rBtn.addEventListener("click", async () => {
          await fetch(`/api/v1/alerts/${a.id}/reset`, { method: "POST", credentials: "same-origin" });
          poll();
        });
        act.appendChild(rBtn);
      }
      const dBtn = document.createElement("button");
      dBtn.className = "btn danger";
      dBtn.type = "button";
      dBtn.textContent = "حذف";
      dBtn.addEventListener("click", async () => {
        await fetch(`/api/v1/alerts/${a.id}`, { method: "DELETE", credentials: "same-origin" });
        poll();
      });
      act.appendChild(dBtn);
      tr.appendChild(act);
      bodyEl.appendChild(tr);
    });
  }

  async function poll() {
    try {
      const res = await fetch("/api/v1/alerts/check", { credentials: "same-origin" });
      if (res.status === 401) {
        window.location.href = "/login";
        return;
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        const code = data.error_code || `HTTP_${res.status}`;
        const stage = data.error_stage || "server";
        statusTxt.textContent = stage === "database"
          ? `خطای خواندن دیتابیس (${code})؛ دیتای قیمت خوانده نشد`
          : `خطای اتصال به سرور (${code} · ${stage})؛ دیتای قیمت خوانده نشد`;
        renderPrices({});
        return;
      }
      const prices = data.prices || {};
      renderPrices(prices);
      renderAlerts(data.alerts);
      const missing = (data.connection && data.connection.missing_venues) || [];
      if (!Object.keys(prices).length) {
        statusTxt.textContent = "اتصال برقرار نیست؛ قیمت زنده‌ای دریافت نشد";
      } else if (missing.length) {
        statusTxt.textContent = `اتصال جزئی · بدون دیتا: ${missing.join(" / ")}`;
      } else {
        statusTxt.textContent = `آخرین بررسی: ${new Date().toLocaleTimeString("fa-IR")}${audioEnabled ? " · بوق روشن" : " · برای صدا روی دکمه بوق بزن"}`;
      }
      if (Array.isArray(data.triggered) && data.triggered.length) {
        data.triggered.forEach(notifyUser);
      }
    } catch (error) {
      statusTxt.textContent = `اتصال به سرور برقرار نیست (${error.message || "network error"})`;
      renderPrices({});
    }
  }

  formEl.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    formErr.textContent = "";
    const payload = {
      exchange: exchangeEl.value,
      symbol: symbolEl.value.trim().toUpperCase(),
      condition: condEl.value,
      min_price: minEl.value === "" ? null : Number(minEl.value),
      max_price: maxEl.value === "" ? null : Number(maxEl.value),
      note: noteEl.value.trim(),
      repeat_enabled: repeatEl.checked,
      cooldown_sec: 60,
    };
    let res;
    try {
      res = await fetch("/api/v1/alerts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(payload),
      });
    } catch (error) {
      formErr.textContent = `اتصال به سرور برقرار نیست؛ هشدار ثبت نشد (${error.message || "network error"})`;
      return;
    }
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) {
      window.location.href = "/login";
      return;
    }
    if (!res.ok || !data.ok) {
      formErr.textContent = data.error || "ثبت هشدار ناموفق بود";
      return;
    }
    noteEl.value = "";
    audioEnabled = true;
    playBeep(1);
    showToast("✅ هشدار با موفقیت ثبت شد.");
    poll();
  });

  document.getElementById("refreshBtn").addEventListener("click", poll);
  poll();
  setInterval(poll, POLL_MS);
})();
