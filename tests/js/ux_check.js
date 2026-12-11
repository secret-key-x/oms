// Перевірка логіки ux.js без браузера (імітований DOM і керований годинник). Запуск: node tests/js/ux_check.js
const fs = require("fs"), path = require("path"), vm = require("vm"), assert = require("assert");
const SRC = fs.readFileSync(path.join(__dirname, "../../app/web/static/ux.js"), "utf8");

// ---- керований годинник ----
let now = 0, nextId = 1, timers = [];
const clock = {
  setTimeout(fn, ms) { const t = { id: nextId++, at: now + ms, fn }; timers.push(t); return t.id; },
  clearTimeout(id) { timers = timers.filter((t) => t.id !== id); },
  setInterval(fn, ms) { const t = { id: nextId++, at: now + ms, fn, every: ms }; timers.push(t); return t.id; },
  clearInterval(id) { timers = timers.filter((t) => t.id !== id); },
  advance(ms) {
    const end = now + ms;
    for (;;) {
      const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      now = due.at;
      if (due.every) due.at += due.every; else timers = timers.filter((t) => t !== due);
      due.fn();
    }
    now = end;
  },
};

// ---- імітований DOM ----
class El {
  constructor(tag, attrs = {}, cls = "") {
    this.tagName = tag.toUpperCase(); this.attrs = attrs; this.children = []; this.parentElement = null; this.dataset = {}; this.style = {};
    this.isConnected = true; this.target = attrs.target || ""; this.href = attrs.href || ""; this.method = attrs.method || "get"; this.textContent = "";
    const set = new Set(cls.split(" ").filter(Boolean));
    this.classes = set;
    this.classList = { contains: (c) => set.has(c), add: (c) => set.add(c), remove: (c) => set.delete(c) };
  }
  set className(v) { v.split(" ").filter(Boolean).forEach((c) => this.classes.add(c)); }
  add(c) { c.parentElement = this; this.children.push(c); return c; }
  hasAttribute(n) { return this.attrs[n] !== undefined; }
  getAttribute(n) { return this.attrs[n] ?? null; }
  setAttribute(n, v) { this.attrs[n] = v; }
  offsetWidth() { return 0; }
  closest(sel) { for (let e = this; e; e = e.parentElement) if (matches(e, sel)) return e; return null; }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  querySelector(sel) { return this.all().find((e) => matches(e, sel)) || null; }
  querySelectorAll(sel) { return this.all().filter((e) => matches(e, sel)); }
}
function matches(e, sel) {
  return sel.split(",").map((s) => s.trim()).some((s) => {
    if (s === "a[href]") return e.tagName === "A" && e.attrs.href !== undefined;
    if (s === "a[data-back]") return e.tagName === "A" && e.attrs["data-back"] !== undefined;
    if (s === ".tabbar") return e.classes.has("tabbar");
    if (s === ".tabs") return e.classes.has("tabs");
    if (s === ".sidebar nav") return e.tagName === "NAV" && !!e.parentElement && e.parentElement.classes.has("sidebar");
    if (s === "a.active") return e.tagName === "A" && e.classes.has("active");
    if (s === 'form[data-busy="1"]') return e.tagName === "FORM" && e.dataset.busy === "1";
    if (s === 'button[type="submit"]') return e.tagName === "BUTTON" && e.attrs.type === "submit";
    if (s === "button:not([type])") return e.tagName === "BUTTON" && e.attrs.type === undefined;
    return false;
  });
}

// ---- одне «завантаження сторінки»: свіжий документ і скрипт, спільні sessionStorage та адреса ----
function makeEnv(storage, loc) {
  const html = new El("html"), body = html.add(new El("body"));
  const listeners = {};
  const on = (type, fn) => (listeners[type] = listeners[type] || []).push(fn);
  html.appendChild = (c) => { c.parentElement = html; html.children.push(c); };
  const scrolls = [];
  const win = { addEventListener: on, scrollY: 0, scrollTo: (x, y) => scrolls.push(y) };
  const document = { documentElement: html, body, createElement: (t) => new El(t), querySelectorAll: (s) => body.querySelectorAll(s), addEventListener: on };
  const sessionStorage = { getItem: (k) => (storage.has(k) ? storage.get(k) : null), setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) };
  const sandbox = { document, window: win, location: loc, sessionStorage, URL, Array, Math, Object, JSON, Date, WeakMap, ...clock };
  vm.runInNewContext(SRC, sandbox);
  const fire = (type, extra = {}) => {
    const e = { type, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...extra };
    (listeners[type] || []).forEach((fn) => fn(e));
    return e;
  };
  const bar = () => html.children.find((c) => c.classes.has("topprogress"));
  return { html, body, win, scrolls, fire, bar, shown: () => bar() && bar().style.opacity === "1", loc, storage };
}
const sleep = clock.advance;
const fresh = (p = "/tasks", s = "") => makeEnv(new Map(), new URL("https://oms.test" + p + s));
const nav = (E) => JSON.parse(E.storage.get("oms-nav"));

// ================= індикатор, кнопки, меню (як і раніше) =================
{
  const E = fresh();
  const { body, fire, shown, bar } = E;
  const menu = body.add(new El("nav", {}, "tabbar"));
  const home = menu.add(new El("a", { href: "/" }, "active")), tasks = menu.add(new El("a", { href: "/tasks" }));
  const link = (href, extra = {}) => { const a = body.add(new El("a", { href, ...extra })); a.href = "https://oms.test" + href; return a; };
  const click = (a, extra = {}) => fire("click", { target: a, button: 0, ...extra });

  // 1. нормальні переходи (відповідь до 0,4 с): не показується нічого
  fire("htmx:beforeRequest", { detail: { elt: body } });
  sleep(50); fire("htmx:afterSettle"); sleep(1000);
  assert.ok(!shown(), "швидкий перехід не мигає");
  fire("htmx:beforeRequest", { detail: { elt: body } });
  sleep(350);
  assert.ok(!shown(), "навіть 350 мс індикатор не показує");
  fire("htmx:afterSettle"); sleep(500);
  assert.ok(!shown());

  // 2. справді повільний перехід: смуга після 0,4 с, повзе, доходить до кінця й зникає
  fire("htmx:beforeRequest", { detail: { elt: body } });
  sleep(450);
  assert.ok(shown(), "після 0,4 с смуга показана");
  const first = parseFloat(bar().style.transform.slice(7));
  sleep(1500);
  const later = parseFloat(bar().style.transform.slice(7));
  assert.ok(later > first && later < 0.95, "смуга повзе, але не доходить до кінця сама");
  fire("htmx:xhr:progress", { detail: { lengthComputable: true, loaded: 50, total: 100 } });
  assert.ok(parseFloat(bar().style.transform.slice(7)) >= later, "хід завантаження файлу не відкочує смугу назад");
  fire("htmx:afterSettle");
  assert.strictEqual(bar().style.transform, "scaleX(1)");
  sleep(250);
  assert.strictEqual(bar().style.opacity, "0");

  // 3. помилка запиту
  fire("htmx:beforeRequest", { detail: { elt: body } });
  sleep(200);
  fire("htmx:afterRequest", { detail: { elt: body, successful: false } });
  sleep(450);
  assert.ok(!shown(), "після помилки індикатор не з'являється пізніше");

  // 4. меню підсвічується одразу; boost індикатор запускає сам HTMX; звичайний довгий перехід показує смугу
  click(tasks, { defaultPrevented: true });
  assert.ok(tasks.classList.contains("active") && !home.classList.contains("active"));
  sleep(450);
  assert.ok(!shown(), "для boost індикатор запускає htmx:beforeRequest, а не клік");
  click(link("/projects")); sleep(450);
  assert.ok(shown(), "звичайний довгий перехід показує індикатор");
  fire("pageshow", {}); sleep(300);
  assert.strictEqual(bar().style.opacity, "0");

  // 5. винятки
  for (const a of [link("/analytics/export.csv?days=30"), { ...link("/x"), href: "https://other.example/x" }, link("/x", { target: "_blank" }),
                   link("/x", { download: "" }), link("/x", { "data-no-progress": "" })]) {
    click(a); sleep(450);
    assert.ok(!shown(), "індикатор не запускається: " + a.href);
  }
  click(link("/x"), { ctrlKey: true }); sleep(450);
  assert.ok(!shown(), "Ctrl+клік");
  click(link("/tasks#top")); sleep(450);
  assert.ok(!shown(), "якір на тій самій сторінці");

  // 6. страховка
  click(link("/slow")); sleep(8100); sleep(400);
  assert.strictEqual(bar().style.opacity, "0");

  // 7. форма: повторне надсилання блокується одразу, спінер лише після 0,5 с
  const form = body.add(new El("form")), btn = form.add(new El("button", { type: "submit" }, "btn"));
  const s1 = fire("submit", { target: form, submitter: btn });
  assert.ok(!s1.defaultPrevented && form.dataset.busy === "1" && !btn.classList.contains("is-busy"));
  sleep(600);
  assert.ok(btn.classList.contains("is-busy"), "після 0,5 с кнопка показує очікування");
  assert.ok(fire("submit", { target: form, submitter: btn }).defaultPrevented, "повторне натискання блокується");
  sleep(5500);
  assert.ok(!btn.classList.contains("is-busy") && form.dataset.busy === "0");
  fire("submit", { target: form, submitter: btn });
  fire("pageshow", {});
  assert.ok(!btn.classList.contains("is-busy") && form.dataset.busy === "0", "повернення «Назад» знімає зайнятість");

  // 8. скасована форма і boost-форма
  const form2 = body.add(new El("form")), btn2 = form2.add(new El("button", { type: "submit" }, "btn"));
  fire("submit", { target: form2, submitter: btn2, defaultPrevented: true });
  assert.ok(form2.dataset.busy === undefined);
  fire("htmx:beforeRequest", { detail: { elt: form2 } });
  assert.ok(!btn2.classList.contains("is-busy"));
  sleep(600);
  assert.ok(btn2.classList.contains("is-busy"));
  fire("htmx:afterRequest", { detail: { elt: form2, successful: true } });
  assert.ok(!btn2.classList.contains("is-busy"));
  fire("htmx:afterSettle");
}

// ================= позиція прокрутки =================
{
  const E = fresh("/tasks/T");
  const { body, fire, win, scrolls } = E;
  const form = body.add(new El("form", { method: "post" })), link = body.add(new El("a", { href: "/tasks" }));
  const run = (elt, finalUrl, y) => {
    scrolls.length = 0; win.scrollY = y;
    fire("htmx:beforeRequest", { detail: { elt } });
    fire("htmx:afterRequest", { detail: { elt, successful: true, xhr: { responseURL: finalUrl } } });
    fire("htmx:afterSettle");
    return scrolls.slice();
  };
  assert.deepStrictEqual(run(form, "https://oms.test/tasks/T?msg=attachment_added", 700), [700], "дія на сторінці (файл, коментар): лишаємось на тому ж місці");
  assert.deepStrictEqual(run(form, "https://oms.test/tasks/NEW", 700), [0], "форма привела на іншу сторінку: нагору");
  assert.deepStrictEqual(run(link, "https://oms.test/tasks?page=2", 700), [0], "перехід за посиланням: нагору");
  assert.deepStrictEqual(run(link, "https://oms.test/tasks/T", 700), [0], "посилання на ту саму сторінку теж нагору");
  scrolls.length = 0;
  fire("htmx:beforeRequest", { detail: { elt: form } });
  fire("htmx:afterRequest", { detail: { elt: form, successful: false, xhr: {} } });
  fire("htmx:afterSettle");
  assert.deepStrictEqual(scrolls, [], "після помилки прокрутку не чіпаємо");
  fire("htmx:afterSettle");
  assert.deepStrictEqual(scrolls, [], "заміна вмісту без нашого запиту прокрутку не чіпає");

  // без HTMX: звичайна форма з редіректом на ту саму сторінку
  const storage = E.storage;
  const plain = body.add(new El("form", { method: "post" }));
  win.scrollY = 1234;
  fire("submit", { target: plain, submitter: null });
  assert.ok(storage.get("oms-scroll"));
  const sameUrl = new URL("https://oms.test/tasks/T?msg=attachment_added");
  const E2 = makeEnv(storage, sameUrl);  // «нова сторінка» після редіректу
  assert.deepStrictEqual(E2.scrolls, [1234], "позицію відновлено після звичайного перезавантаження");
  assert.ok(!storage.get("oms-scroll"), "використана позиція видаляється");

  const getForm = body.add(new El("form", { method: "get" }));
  fire("submit", { target: getForm, submitter: null });
  assert.ok(!storage.get("oms-scroll"), "GET-форма (фільтри) позицію не зберігає");
  plain.dataset.busy = "0";  // подвійне надсилання блокується, тож скидаємо стан між перевірками
  fire("submit", { target: plain, submitter: null });
  const other = makeEnv(storage, new URL("https://oms.test/projects"));
  assert.deepStrictEqual(other.scrolls, [], "інша сторінка: прокрутка зверху");
  plain.dataset.busy = "0";
  fire("submit", { target: plain, submitter: null });
  const raw = JSON.parse(storage.get("oms-scroll")); raw.t -= 60000; storage.set("oms-scroll", JSON.stringify(raw));
  assert.deepStrictEqual(makeEnv(storage, sameUrl).scrolls, [], "застаріла позиція ігнорується");
}

// ================= послідовне «Назад» =================
{
  const E = fresh("/projects");
  const { body, fire } = E;
  const back = body.add(new El("a", { href: "/tasks", "data-back": "" }));
  back.textContent = "← Завдання";
  const go = (p, s = "", type = "htmx:pushedIntoHistory") => { E.loc.pathname = p; E.loc.search = s; fire(type); sleep(5); };

  go("/projects/P", "?view=board");
  assert.strictEqual(nav(E).back["/projects/P"], "/projects");
  go("/tasks/T");
  assert.strictEqual(nav(E).back["/tasks/T"], "/projects/P?view=board", "завдання відкрито з проєкту");
  assert.strictEqual(back.attrs.href, "/projects/P?view=board");
  assert.strictEqual(back.textContent, "← Проєкт", "посилання веде назад у проєкт, а не у вкладку «Завдання»");

  go("/tasks/T", "?msg=comment_added", "htmx:replacedInHistory");  // дія на сторінці
  go("/tasks/T", "?msg=attachment_added", "htmx:replacedInHistory");
  assert.strictEqual(back.attrs.href, "/projects/P?view=board", "після дій на сторінці «Назад» усе ще веде в проєкт");

  fire("click", { target: back, button: 0 });  // натиснули «← Проєкт»
  assert.strictEqual(nav(E).skip, true);
  go("/projects/P", "?view=board");
  assert.strictEqual(nav(E).back["/projects/P"], "/projects", "перехід назад не стирає й не підміняє пам'ять");
  assert.strictEqual(nav(E).skip, false);

  E.fire("popstate"); E.loc.pathname = "/projects"; E.loc.search = "";  // кнопка «Назад» браузера
  fire("htmx:historyRestore"); sleep(5);
  assert.strictEqual(nav(E).cur.path, "/projects");
  assert.strictEqual(nav(E).back["/projects"], undefined, "історія браузера не записується як новий перехід");

  go("/notifications");
  go("/tasks/T2");  // відкрили завдання зі сповіщення
  assert.strictEqual(back.attrs.href, "/notifications");
  assert.strictEqual(back.textContent, "← Сповіщення");
  go("/tasks/T");  // перейшли зі сторінки іншого завдання: «Назад» веде туди
  assert.strictEqual(back.attrs.href, "/tasks/T2");
  go("/notifications");
  go("/tasks/T");  // те саме завдання, але тепер зі сповіщень: пам'ять оновлюється
  assert.strictEqual(back.attrs.href, "/notifications");

  go("/");
  go("/tasks/T3");
  assert.strictEqual(back.textContent, "← На головну");
  go("/tasks?scope=managed&status=overdue".split("?")[0], "?scope=managed&status=overdue");
  go("/tasks/T4");
  assert.strictEqual(back.attrs.href, "/tasks?scope=managed&status=overdue", "повертає на список із тими самими фільтрами");

  // небезпечні значення в сховищі ігноруються (адреса сторінки не змінюється, тож перевіряється саме відсів)
  for (const [pagePath, poisoned] of [["/x", "//evil.example/a"], ["/y", "https://evil.example/a"], ["/z", "/z"], ["/w", "javascript:alert(1)"], ["/v", 42]]) {
    const bad = fresh(pagePath);
    const link = bad.body.add(new El("a", { href: "/tasks", "data-back": "" }));
    bad.storage.set("oms-nav", JSON.stringify({ back: { [pagePath]: poisoned }, cur: { path: pagePath, full: pagePath }, skip: false }));
    bad.fire("htmx:pushedIntoHistory"); sleep(5);
    assert.strictEqual(link.attrs.href, "/tasks", "не підставляється: " + poisoned);
  }
  const broken = fresh("/q");
  broken.storage.set("oms-nav", "{зламаний json");
  broken.loc.pathname = "/w"; broken.fire("htmx:pushedIntoHistory"); sleep(5);
  assert.strictEqual(nav(broken).cur.path, "/w", "пошкоджене сховище не ламає скрипт");

  // створення завдання з проєкту: проміжна форма не стає «назад» для нового завдання
  const created = fresh("/projects/P", "?view=board");
  const l3 = created.body.add(new El("a", { href: "/tasks", "data-back": "" }));
  const step = (p, s = "", type = "htmx:pushedIntoHistory") => { created.loc.pathname = p; created.loc.search = s; created.fire(type); sleep(5); };
  step("/tasks/new");
  assert.strictEqual(l3.attrs.href, "/projects/P?view=board", "форма «нове завдання» веде назад у проєкт");
  const formEl = created.body.add(new El("form", { method: "post" }));
  created.fire("htmx:beforeRequest", { detail: { elt: formEl } });
  created.fire("htmx:afterRequest", { detail: { elt: formEl, successful: true, xhr: { responseURL: "https://oms.test/tasks/T9?msg=task_created" } } });
  step("/tasks/T9", "?msg=task_created");
  created.fire("htmx:afterSettle"); sleep(5);
  assert.strictEqual(nav(created).back["/tasks/T9"], "/projects/P?view=board", "нове завдання: «назад» веде в проєкт, а не на форму створення");
  assert.strictEqual(l3.attrs.href, "/projects/P?view=board");

  // те саме для звичайної (не HTMX) форми
  const plainStorage = new Map();
  const p1 = makeEnv(plainStorage, new URL("https://oms.test/projects/P?view=board"));
  p1.loc.pathname = "/tasks/new"; p1.loc.search = ""; p1.fire("htmx:pushedIntoHistory"); sleep(5);
  const pf = p1.body.add(new El("form", { method: "post" }));
  p1.fire("submit", { target: pf, submitter: null });
  const p2 = makeEnv(plainStorage, new URL("https://oms.test/tasks/T10?msg=task_created"));
  assert.strictEqual(nav(p2).back["/tasks/T10"], "/projects/P?view=board", "без HTMX теж");
  const p3 = makeEnv(plainStorage, new URL("https://oms.test/notifications"));  // звичайний перехід за посиланням (без форми) записується як зазвичай
  assert.strictEqual(nav(p3).back["/notifications"], "/tasks/T10?msg=task_created");

  // нова вкладка: пам'яті немає, лишається посилання за замовчуванням
  const tab = fresh("/tasks/T");
  const l2 = tab.body.add(new El("a", { href: "/tasks", "data-back": "" }));
  tab.fire("htmx:pushedIntoHistory"); sleep(5);
  assert.strictEqual(l2.attrs.href, "/tasks");
}
console.log("ux.js: усі перевірки пройшли");
