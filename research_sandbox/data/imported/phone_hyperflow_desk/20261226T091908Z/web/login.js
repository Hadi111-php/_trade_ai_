(function () {
  const form = document.getElementById("loginForm");
  const errBox = document.getElementById("errBox");
  const btn = document.getElementById("submitBtn");

  function showError(msg) {
    errBox.textContent = msg;
    errBox.style.display = "block";
  }

  form.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    errBox.style.display = "none";
    btn.disabled = true;
    const username = document.getElementById("username").value.trim();
    const password = document.getElementById("password").value;
    try {
      const res = await fetch("/api/v1/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ username, password, client_type: "web" }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        showError(data.error || "ورود ناموفق بود");
        btn.disabled = false;
        return;
      }
      window.location.href = "/";
    } catch (_e) {
      showError("ارتباط با سرور برقرار نشد");
      btn.disabled = false;
    }
  });
})();
