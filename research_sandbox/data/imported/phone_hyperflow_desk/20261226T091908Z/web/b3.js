/* HyperFlow — صفحهٔ مغز سوم (b3): فقط /api/b3/* را می‌خواند.
 * CSP-safe: هیچ اسکریپت/رویداد درون‌خطی؛ همه با addEventListener سیم‌کشی می‌شوند. */
async function jget(url) {
  const res = await fetch(url, { headers: { "Accept": "application/json" } });
  if (!res.ok) throw new Error("HTTP " + res.status);
  return res.json();
}
function fmt(v, digits = 3) {
  return (v === null || v === undefined) ? "—" : Number(v).toFixed(digits);
}
async function loadOverview() {
  try {
    const o = await jget("/api/b3/overview");
    document.getElementById("openCount").textContent = o.open_count ?? "—";
    document.getElementById("closedCount").textContent = o.closed_count ?? "—";
    document.getElementById("deltaMean").textContent = fmt(o.pnl_delta_mean_pct);
    document.getElementById("enabledFlag").textContent = o.enabled ? "فعال 🟢" : "خاموش 🔴";
  } catch (e) { /* سرور در دسترس نیست — جدول هم پیام می‌دهد */ }
}
async function loadSessions() {
  const status = document.getElementById("status").value;
  const tbody = document.getElementById("rows");
  try {
    const data = await jget("/api/b3/sessions?limit=200" + (status ? "&status=" + status : ""));
    const sessions = data.sessions || [];
    if (!sessions.length) {
      tbody.innerHTML = '<tr><td colspan="9" class="empty">هنوز sessionی ثبت نشده — منتظر سیگنال/رویداد</td></tr>';
      return;
    }
    tbody.innerHTML = sessions.map(s => `
      <tr data-id="${s.id}">
        <td class="mono">${s.id}</td>
        <td class="mono">${s.symbol || "—"}</td>
        <td class="mono">${s.side || "—"}</td>
        <td class="mono">${s.origin_brain_id || "—"}</td>
        <td class="mono">${s.pattern_key || "—"}</td>
        <td class="mono">${s.bitunix_decision || "—"}</td>
        <td><span class="tag outcome">${s.outcome_class || "در انتظار"}</span></td>
        <td class="mono">${fmt(s.pnl_delta_pct)}</td>
        <td><span class="tag ${s.status}">${s.status === "OPEN" ? "باز" : "بسته"}</span></td>
      </tr>`).join("");
  } catch (e) {
    tbody.innerHTML = '<tr><td colspan="9" class="empty">خطا در دریافت از API: ' + e.message + '</td></tr>';
  }
}
async function loadRelations() {
  const minN = document.getElementById("minN").value;
  const tbody = document.getElementById("relRows");
  try {
    const data = await jget("/api/b3/relationships?limit=200&min_n=" + minN);
    const rels = data.relationships || [];
    if (!rels.length) {
      tbody.innerHTML = '<tr><td colspan="11" class="empty">هنوز رابطه‌ای ثبت نشده — منتظر sessionهای بسته‌شده</td></tr>';
      return;
    }
    tbody.innerHTML = rels.map(r => `
      <tr>
        <td class="mono">${r.origin_brain_id || "—"}</td>
        <td class="mono">${r.pattern_key || "—"}</td>
        <td class="mono">${r.sessions ?? "—"}</td>
        <td class="mono">${r.favorable ?? 0}</td>
        <td class="mono">${r.unfavorable ?? 0}</td>
        <td class="mono">${r.neutral ?? 0}</td>
        <td class="mono">${r.response_any ?? 0}</td>
        <td class="mono">${fmt(r.favorable_rate * 100, 1)}%</td>
        <td class="mono">${r.favorable_ci95_low != null ? fmt(r.favorable_ci95_low * 100, 1) + "–" + fmt(r.favorable_ci95_high * 100, 1) + "%" : "—"}</td>
        <td class="mono">${fmt(r.pnl_delta_mean_pct)}</td>
        <td>${r.small_sample ? '<span class="tag CLOSED">n&lt;12 کاندیدا</span>' : ""}</td>
      </tr>`).join("");
  } catch (e) {
    tbody.innerHTML = '<tr><td colspan="11" class="empty">خطا در دریافت از API: ' + e.message + '</td></tr>';
  }
}
async function loadDetail(id) {
  const detail = document.getElementById("detail");
  const body = document.getElementById("detailBody");
  document.getElementById("detailTitle").textContent = "جزئیات session #" + id;
  detail.style.display = "block";
  body.textContent = "در حال بارگذاری…";
  try {
    const data = await jget("/api/b3/sessions/" + id);
    body.textContent = JSON.stringify(data, null, 2);
  } catch (e) { body.textContent = "خطا: " + e.message; }
}

/* ==== سیم‌کشی رویدادها (CSP: onclick درون‌خطی ممنوع) ==== */
(function wire() {
  const bind = (id, fn) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("click", fn);
  };
  bind("btnLoadSessions", () => loadSessions());
  bind("btnLoadRelations", () => loadRelations());
  // کلیک روی ردیف جدول sessionها → جزئیات (delegation روی tbody پایدار)
  const rows = document.getElementById("rows");
  if (rows) {
    rows.addEventListener("click", (e) => {
      const tr = e.target.closest("tr[data-id]");
      if (tr) loadDetail(tr.getAttribute("data-id"));
    });
  }
  document.getElementById("status")?.addEventListener("change", () => loadSessions());
})();

loadOverview();
loadSessions();
loadRelations();
setInterval(() => { loadOverview(); loadSessions(); loadRelations(); }, 15000);
