// Telegram Mini App: працює лише всередині Telegram (в URL є tgWebAppData). Для звичайного сайту нічого не робить.
(function () {
  if (!/tgWebAppData=/.test(window.location.hash)) return;

  var s = document.createElement("script");
  s.src = "https://telegram.org/js/telegram-web-app.js";
  s.onload = init;
  document.head.appendChild(s);

  function applyTheme(tg) {
    var p = tg.themeParams || {}, root = document.documentElement;
    root.setAttribute("data-theme", tg.colorScheme === "dark" ? "dark" : "light");
    var map = { "--bg": p.secondary_bg_color, "--surface": p.bg_color, "--text": p.text_color, "--muted": p.hint_color,
                "--accent": p.button_color, "--accent-text": p.button_text_color };
    Object.keys(map).forEach(function (k) { if (map[k]) root.style.setProperty(k, map[k]); });
    try { tg.setHeaderColor("bg_color"); } catch (e) {}
  }

  function showError() {
    var el = document.getElementById("tg-error");
    if (el) el.hidden = false;
  }

  function init() {
    var tg = window.Telegram && window.Telegram.WebApp;
    if (!tg) return;
    tg.ready();
    tg.expand();
    applyTheme(tg);
    tg.onEvent("themeChanged", function () { applyTheme(tg); });

    // кнопка «Назад» Telegram повторює history.back() усередині застосунку
    function syncBack() {
      var onRoot = window.location.pathname === "/" || window.location.pathname === "/login";
      if (onRoot) tg.BackButton.hide(); else tg.BackButton.show();
    }
    tg.BackButton.onClick(function () { window.history.back(); });
    syncBack();
    document.addEventListener("htmx:afterSettle", syncBack);
    window.addEventListener("popstate", syncBack);

    if (document.body.hasAttribute("data-public")) {  // публічна сторінка (опитування): без входу в OMS, лише передаємо Telegram далі
      document.dispatchEvent(new CustomEvent("oms:tg-ready", { detail: tg }));
      return;
    }
    if (document.body.hasAttribute("data-authed")) return;
    fetch("/auth/telegram-webapp", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ init_data: tg.initData })
    }).then(function (r) {
      if (r.ok) window.location.replace("/"); else showError();
    }).catch(showError);
  }
})();
