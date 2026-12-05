// Плавність інтерфейсу: тонкий індикатор завантаження, миттєвий відгук на натискання, захист від подвійного надсилання.
// Працює і з HTMX (плавна навігація), і без нього (звичайні переходи сторінок).
(function () {
  if (window.__omsUx) return;
  window.__omsUx = true;

  var SHOW_AFTER_MS = 90;   // швидкі переходи не мають мигати індикатором
  var FAILSAFE_MS = 8000;   // індикатор не може зависнути (наприклад, коли посилання завантажує файл)
  var BUSY_MS = 6000;
  var DOWNLOAD_RE = /\.(csv|pdf|zip|xlsx?|docx?)(\?|#|$)/i;
  var bar = null, active = false, pct = 0, showTimer = null, trickle = null, failsafe = null, hideTimer = null;

  function ensureBar() {
    if (bar && bar.isConnected) return bar;
    bar = document.createElement("div");
    bar.className = "topprogress";
    bar.setAttribute("aria-hidden", "true");
    document.documentElement.appendChild(bar);  // поза body: HTMX підміняє вміст body, індикатор мусить пережити заміну
    return bar;
  }
  function setPct(p) { pct = p; if (bar) bar.style.transform = "scaleX(" + p + ")"; }

  function start() {
    if (active) return;
    active = true;
    clearTimeout(hideTimer);
    var b = ensureBar();
    b.style.transition = "none";
    b.style.opacity = "0";
    b.style.transform = "scaleX(0)";
    void b.offsetWidth;
    b.style.transition = "";
    showTimer = setTimeout(function () {
      b.style.opacity = "1";
      setPct(0.15);
      if (document.body) document.body.classList.add("is-loading");
      trickle = setInterval(function () { setPct(pct + (0.92 - pct) * 0.1); }, 220);  // повільно «повзе», але не доходить до кінця
    }, SHOW_AFTER_MS);
    failsafe = setTimeout(done, FAILSAFE_MS);
  }

  function done() {
    if (!active) return;
    active = false;
    clearTimeout(showTimer);
    clearTimeout(failsafe);
    clearInterval(trickle);
    if (document.body) document.body.classList.remove("is-loading");
    if (!bar || bar.style.opacity !== "1") return;  // завантаження було коротким: індикатор так і не показували
    setPct(1);
    hideTimer = setTimeout(function () { bar.style.opacity = "0"; }, 200);
  }

  // кнопка надсилання показує, що запит пішов, і не приймає повторних натискань
  function markBusy(el, on, submitter) {
    if (!el || el.tagName !== "FORM") return;
    var btn = submitter || el.querySelector('button[type="submit"], button:not([type])');
    if (btn && btn.classList) btn.classList[on ? "add" : "remove"]("is-busy");
  }
  function clearBusy() {
    Array.prototype.forEach.call(document.querySelectorAll('form[data-busy="1"]'), function (f) {
      f.dataset.busy = "0";
      markBusy(f, false);
    });
  }

  // пункт меню підсвічується одразу, не чекаючи відповіді сервера
  function optimisticActive(a) {
    var nav = a.closest(".tabbar, .sidebar nav, .tabs");
    if (!nav || a.classList.contains("active")) return;
    Array.prototype.forEach.call(nav.querySelectorAll("a.active"), function (x) { x.classList.remove("active"); });
    a.classList.add("active");
  }

  // HTMX
  document.addEventListener("htmx:beforeRequest", function (e) { start(); markBusy(e.detail && e.detail.elt, true); });
  document.addEventListener("htmx:afterRequest", function (e) {
    markBusy(e.detail && e.detail.elt, false);
    if (e.detail && !e.detail.successful) done();
  });
  ["htmx:afterSettle", "htmx:responseError", "htmx:sendError", "htmx:swapError", "htmx:historyRestore"].forEach(function (type) {
    document.addEventListener(type, done);
  });

  // звичайні переходи (HTMX не працює або посилання/форма поза boost)
  document.addEventListener("click", function (e) {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest("a[href]");
    if (!a) return;
    optimisticActive(a);
    if (e.defaultPrevented) return;  // обробляє HTMX (індикатор запустить htmx:beforeRequest) або код сторінки
    if ((a.target && a.target !== "_self") || a.hasAttribute("download") || a.hasAttribute("data-no-progress")) return;
    var url;
    try { url = new URL(a.href, location.href); } catch (err) { return; }
    if (url.origin !== location.origin || DOWNLOAD_RE.test(url.pathname)) return;
    if (url.pathname === location.pathname && url.search === location.search && url.hash) return;  // якір на цій самій сторінці
    start();
  });
  document.addEventListener("submit", function (e) {
    var f = e.target;
    if (!f || f.tagName !== "FORM" || e.defaultPrevented) return;  // скасовано підтвердженням або обробляється HTMX
    if (f.dataset.busy === "1") { e.preventDefault(); return; }
    f.dataset.busy = "1";
    markBusy(f, true, e.submitter);
    setTimeout(function () { f.dataset.busy = "0"; markBusy(f, false); }, BUSY_MS);
    if (!f.hasAttribute("data-no-progress")) start();
  });
  window.addEventListener("pageshow", function () { done(); clearBusy(); });  // повернення з кешу браузера (кнопка «Назад»)
})();
