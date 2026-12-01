// Тема: застосовується одразу в <head>, щоб не було спалаху. Без inline-скриптів (CSP: script-src 'self').
(function () {
  try {
    var t = localStorage.getItem("oms-theme");
    if (t === "dark" || t === "light") document.documentElement.setAttribute("data-theme", t);
  } catch (e) {}
})();

document.addEventListener("click", function (e) {
  var btn = e.target.closest("[data-theme-toggle]");
  if (!btn) return;
  var cur = document.documentElement.getAttribute("data-theme");
  var dark = cur ? cur === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  var next = dark ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try { localStorage.setItem("oms-theme", next); } catch (err) {}
});

document.addEventListener("submit", function (e) {
  var msg = e.target.getAttribute && e.target.getAttribute("data-confirm");
  if (msg && !window.confirm(msg)) e.preventDefault();
}, true);

// ---- PWA: service worker та кнопка «Встановити» ----
if ("serviceWorker" in navigator) {
  window.addEventListener("load", function () {
    navigator.serviceWorker.register("/sw.js").catch(function () {});
  });
}
var installEvent = null;
function syncInstallUi() {
  var standalone = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone;
  document.querySelectorAll("[data-install]").forEach(function (b) { b.hidden = !installEvent || standalone; });
  document.querySelectorAll("[data-installed]").forEach(function (b) { b.hidden = !standalone; });
}
window.addEventListener("beforeinstallprompt", function (e) { e.preventDefault(); installEvent = e; syncInstallUi(); });
window.addEventListener("appinstalled", function () { installEvent = null; syncInstallUi(); });
document.addEventListener("htmx:afterSettle", syncInstallUi);
document.addEventListener("DOMContentLoaded", syncInstallUi);
document.addEventListener("click", function (e) {
  var b = e.target.closest("[data-install]");
  if (!b || !installEvent) return;
  installEvent.prompt();
  installEvent.userChoice.then(function () { installEvent = null; syncInstallUi(); });
});

// ---- Web Push: увімкнення на цьому пристрої (сторінка «Профіль») ----
function b64uToUint8(s) {
  var pad = "=".repeat((4 - (s.length % 4)) % 4);
  var raw = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, function (c) { return c.charCodeAt(0); });
}
async function pushUi() {
  var box = document.querySelector("[data-push]");
  if (!box) return;
  var status = box.querySelector("[data-push-status]"), on = box.querySelector("[data-push-on]"), off = box.querySelector("[data-push-off]");
  on.hidden = true; off.hidden = true;
  if (!("serviceWorker" in navigator && "PushManager" in window && "Notification" in window)) {
    status.textContent = "Цей браузер не підтримує push-сповіщень. На iPhone спершу встановіть застосунок на початковий екран.";
    return;
  }
  var cfg;
  try { cfg = await (await fetch("/push/config", { credentials: "same-origin" })).json(); } catch (e) { return; }
  if (!cfg.enabled) { status.textContent = "Push-сповіщення не налаштовано на сервері."; return; }
  if (Notification.permission === "denied") { status.textContent = "Сповіщення заблоковано в налаштуваннях браузера."; return; }
  var reg = await navigator.serviceWorker.ready;
  var sub = await reg.pushManager.getSubscription();
  status.textContent = sub ? "Сповіщення на цьому пристрої увімкнено." : "Сповіщення на цьому пристрої вимкнено.";
  (sub ? off : on).hidden = false;
}
document.addEventListener("click", async function (e) {
  var on = e.target.closest("[data-push-on]"), off = e.target.closest("[data-push-off]");
  if (!on && !off) return;
  var headers = { "Content-Type": "application/json", "X-CSRF-Token": document.getElementById("push-csrf").value };
  var reg = await navigator.serviceWorker.ready;
  try {
    if (on) {
      if ((await Notification.requestPermission()) !== "granted") { pushUi(); return; }
      var cfg = await (await fetch("/push/config", { credentials: "same-origin" })).json();
      var sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64uToUint8(cfg.public_key) });
      await fetch("/push/subscribe", { method: "POST", credentials: "same-origin", headers: headers, body: JSON.stringify(sub.toJSON()) });
    } else {
      var current = await reg.pushManager.getSubscription();
      if (current) {
        await fetch("/push/unsubscribe", { method: "POST", credentials: "same-origin", headers: headers, body: JSON.stringify({ endpoint: current.endpoint }) });
        await current.unsubscribe();
      }
    }
  } catch (err) {
    var st = document.querySelector("[data-push-status]");
    if (st) st.textContent = "Не вдалося змінити налаштування сповіщень. Спробуйте ще раз.";
    return;
  }
  pushUi();
});
document.addEventListener("DOMContentLoaded", pushUi);
document.addEventListener("htmx:afterSettle", pushUi);
