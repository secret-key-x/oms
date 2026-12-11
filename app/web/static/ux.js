// Інтерфейс без «лагів»: індикатор лише для справді довгого завантаження, миттєва підсвітка меню, захист від подвійного надсилання,
// збереження позиції прокрутки після дій на сторінці та послідовне «Назад» (повернення туди, звідки ви прийшли).
// Працює і з HTMX (плавна навігація), і без нього (звичайні переходи сторінок).
(function () {
  if (window.__omsUx) return;
  window.__omsUx = true;

  var SHOW_AFTER_MS = 400;  // нормальні переходи (до 0,4 с) не показують нічого: жодного мигання й «лагів»
  var BUSY_VISUAL_MS = 500; // кнопка показує спінер, лише якщо відповідь справді затримується
  var FAILSAFE_MS = 8000;   // індикатор не може зависнути (наприклад, коли посилання завантажує файл)
  var BUSY_MS = 6000;
  var SCROLL_TTL_MS = 15000;
  var MAX_BACK = 50;
  var DOWNLOAD_RE = /\.(csv|pdf|zip|xlsx?|docx?)(\?|#|$)/i;
  var SCROLL_KEY = "oms-scroll", NAV_KEY = "oms-nav", FORM_KEY = "oms-form";
  var busyTimers = new WeakMap();
  var bar = null, active = false, pct = 0, showTimer = null, trickle = null, failsafe = null, hideTimer = null;
  var navCtx = null, pendingHistory = false, pendingFromForm = false;

  // ---------- індикатор завантаження ----------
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
    if (!bar || bar.style.opacity !== "1") return;  // завантаження було коротким: індикатор так і не показували
    setPct(1);
    hideTimer = setTimeout(function () { bar.style.opacity = "0"; }, 200);
  }

  // спінер на кнопці лише після BUSY_VISUAL_MS очікування (миттєві дії виглядають миттєвими)
  function markBusy(el, on, submitter) {
    if (!el || el.tagName !== "FORM") return;
    var btn = submitter || el.querySelector('button[type="submit"], button:not([type])');
    clearTimeout(busyTimers.get(el));
    if (!btn || !btn.classList) return;
    if (on) busyTimers.set(el, setTimeout(function () { btn.classList.add("is-busy"); }, BUSY_VISUAL_MS));
    else btn.classList.remove("is-busy");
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

  // ---------- «Назад» туди, звідки прийшли ----------
  // Для кожної сторінки пам'ятаємо, з якої сторінки на неї потрапили (sessionStorage). Дії на самій сторінці (адреса та сама,
  // змінюється лише ?msg=) нічого не міняють, тож після коментаря чи завантаження файлу «← Назад» усе ще веде до проєкту, звідки відкрили завдання.
  function loadNav() {
    try { var n = JSON.parse(sessionStorage.getItem(NAV_KEY)); if (n && n.back) return n; } catch (err) {}
    return { back: {}, cur: null, skip: false };
  }
  function saveNav(n) { try { sessionStorage.setItem(NAV_KEY, JSON.stringify(n)); } catch (err) {} }

  var LABELS = [[/^\/$/, "На головну"], [/^\/projects\/[^/]+/, "Проєкт"], [/^\/projects/, "Проєкти"], [/^\/tasks/, "Завдання"],
    [/^\/notifications/, "Сповіщення"], [/^\/calendar/, "Календар"], [/^\/analytics/, "Аналітика"], [/^\/departments/, "Відділи"],
    [/^\/members/, "Команда"], [/^\/meetings/, "Опитування часу"], [/^\/settings/, "Профіль"], [/^\/audit/, "Журнал подій"],
    [/^\/integrations/, "Інтеграції"], [/^\/announcements/, "Оголошення"]];
  function backLabel(url) {
    var path = url.split("?")[0].split("#")[0];
    for (var i = 0; i < LABELS.length; i++) if (LABELS[i][0].test(path)) return LABELS[i][1];
    return "Назад";
  }

  function applyBackLinks(nav) {
    var target = nav.back && nav.back[location.pathname];
    // лише внутрішні адреси, не та сама сторінка
    if (typeof target !== "string" || target.charAt(0) !== "/" || target.charAt(1) === "/" || target.split("?")[0] === location.pathname) return;
    Array.prototype.forEach.call(document.querySelectorAll("a[data-back]"), function (a) {
      a.setAttribute("href", target);
      a.textContent = "← " + backLabel(target);
    });
  }

  function trackPage(isHistory) {
    var nav = loadNav(), path = location.pathname;
    var viaHistory = isHistory || pendingHistory;  // кнопка «Назад» самого браузера не має записуватися як новий перехід
    var fromForm = pendingFromForm;
    pendingHistory = false;
    pendingFromForm = false;
    var changed = !nav.cur || nav.cur.path !== path;
    if (changed && nav.cur && !viaHistory && !nav.skip) {
      if (!fromForm) nav.back[path] = nav.cur.full;
      else if (nav.back[nav.cur.path]) nav.back[path] = nav.back[nav.cur.path];  // після форми (напр. «нове завдання») «назад» веде туди, звідки відкрили саму форму
      var keys = Object.keys(nav.back);
      if (keys.length > MAX_BACK) delete nav.back[keys[0]];
    }
    if (changed) nav.skip = false;
    nav.cur = { path: path, full: path + location.search };
    saveNav(nav);
    applyBackLinks(nav);
  }
  function scheduleTrack(isHistory) { setTimeout(function () { trackPage(isHistory); }, 0); }  // адреса вже оновлена після підміни вмісту
  function isBackForward() {
    try { var n = performance.getEntriesByType("navigation")[0]; return !!n && n.type === "back_forward"; } catch (err) { return false; }
  }

  // ---------- позиція прокрутки ----------
  function saveScroll() {
    try { sessionStorage.setItem(SCROLL_KEY, JSON.stringify({ path: location.pathname, y: window.scrollY, t: Date.now() })); } catch (err) {}
  }
  function markForm() {  // звичайна (не HTMX) форма: після редіректу нова сторінка дізнається, що ми прийшли з форми
    try { sessionStorage.setItem(FORM_KEY, JSON.stringify({ path: location.pathname, t: Date.now() })); } catch (err) {}
  }
  function consumeFormMarker() {
    try {
      var raw = sessionStorage.getItem(FORM_KEY);
      if (!raw) return;
      sessionStorage.removeItem(FORM_KEY);
      var m = JSON.parse(raw), nav = loadNav();
      if (m && nav.cur && m.path === nav.cur.path && Date.now() - m.t < SCROLL_TTL_MS) pendingFromForm = true;
    } catch (err) {}
  }
  function restoreSavedScroll() {  // після звичайної форми з редіректом на ту саму сторінку
    try {
      var raw = sessionStorage.getItem(SCROLL_KEY);
      if (!raw) return;
      sessionStorage.removeItem(SCROLL_KEY);
      var s = JSON.parse(raw);
      if (s && s.path === location.pathname && Date.now() - s.t < SCROLL_TTL_MS) window.scrollTo(0, s.y);
    } catch (err) {}
  }

  // ---------- HTMX ----------
  document.addEventListener("htmx:beforeRequest", function (e) {
    var elt = e.detail && e.detail.elt;
    if (elt && (elt.tagName === "A" || elt.tagName === "FORM")) navCtx = { kind: elt.tagName, path: location.pathname, y: window.scrollY, finalPath: null };
    start();
    markBusy(elt, true);
  });
  document.addEventListener("htmx:afterRequest", function (e) {
    var d = e.detail || {};
    markBusy(d.elt, false);
    if (navCtx && d.xhr && d.xhr.responseURL) { try { navCtx.finalPath = new URL(d.xhr.responseURL).pathname; } catch (err) {} }
    if (navCtx && navCtx.kind === "FORM" && d.successful) pendingFromForm = true;  // до подій історії, які запишуть перехід
    if (!d.successful) { navCtx = null; pendingFromForm = false; done(); }
  });
  document.addEventListener("htmx:afterSettle", function () {
    done();
    var c = navCtx;
    navCtx = null;
    // дія на сторінці (форма з редіректом назад на неї) лишає вас там, де ви були; перехід за посиланням чи на іншу сторінку веде нагору
    if (c) window.scrollTo(0, c.kind === "FORM" && c.finalPath === c.path ? c.y : 0);
    scheduleTrack(false);
  });
  ["htmx:responseError", "htmx:sendError", "htmx:swapError"].forEach(function (type) {
    document.addEventListener(type, function () { navCtx = null; pendingFromForm = false; done(); });
  });
  document.addEventListener("htmx:historyRestore", function () { navCtx = null; pendingHistory = true; done(); scheduleTrack(true); });
  ["htmx:pushedIntoHistory", "htmx:replacedInHistory"].forEach(function (type) {
    document.addEventListener(type, function () { scheduleTrack(false); });
  });
  document.addEventListener("htmx:xhr:progress", function (e) {  // справжній хід завантаження файлу
    var d = e.detail;
    if (active && d && d.lengthComputable && bar && bar.style.opacity === "1") setPct(Math.max(pct, Math.min(0.9, d.loaded / d.total)));
  });
  window.addEventListener("popstate", function () { pendingHistory = true; });

  // ---------- звичайні переходи (HTMX не працює або посилання/форма поза boost) ----------
  document.addEventListener("click", function (e) {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest("a[href]");
    if (!a) return;
    optimisticActive(a);
    if (a.hasAttribute("data-back")) { var n = loadNav(); n.skip = true; saveNav(n); }  // перехід назад не записується як новий крок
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
    markForm();
    if ((f.method || "").toLowerCase() === "post") saveScroll();  // після редіректу на ту саму сторінку повернемося на те саме місце
    if (!f.hasAttribute("data-no-progress")) start();
  });
  window.addEventListener("pageshow", function (e) {
    done();
    clearBusy();
    if (e && e.persisted) { pendingHistory = true; trackPage(true); }  // повернення з кешу браузера (кнопка «Назад»)
  });

  restoreSavedScroll();
  consumeFormMarker();
  trackPage(isBackForward());
})();
