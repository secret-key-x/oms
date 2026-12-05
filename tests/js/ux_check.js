// Перевірка логіки ux.js без браузера (імітований DOM і керований годинник). Запуск: node tests/js/ux_check.js
const fs = require("fs"), path = require("path"), vm = require("vm"), assert = require("assert");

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
    this.isConnected = true; this.target = attrs.target || ""; this.href = attrs.href || "";
    const set = new Set(cls.split(" ").filter(Boolean));
    this.classes = set;
    this.classList = { contains: (c) => set.has(c), add: (c) => set.add(c), remove: (c) => set.delete(c) };
  }
  set className(v) { v.split(' ').filter(Boolean).forEach((c) => this.classes.add(c)); }
  add(c) { c.parentElement = this; this.children.push(c); return c; }
  hasAttribute(n) { return this.attrs[n] !== undefined; }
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

const html = new El("html"), body = html.add(new El("body"));
const root = { documentElement: html, body, createElement: (t) => new El(t), querySelectorAll: (s) => body.querySelectorAll(s) };
const listeners = {};
const on = (type, fn) => (listeners[type] = listeners[type] || []).push(fn);
root.addEventListener = on;
html.appendChild = (c) => { c.parentElement = html; html.children.push(c); };
const win = { addEventListener: on };
const sandbox = { document: root, window: win, location: new URL("https://oms.test/tasks"), URL, Array, Math, ...clock };
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../app/web/static/ux.js"), "utf8"), sandbox);
const bar = () => html.children.find((c) => c.classes.has("topprogress"));
const fire = (type, extra = {}) => {
  const e = { type, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...extra };
  (listeners[type] || []).forEach((fn) => fn(e));
  return e;
};
const shown = () => bar() && bar().style.opacity === "1";

// меню
const nav = body.add(new El("nav", {}, "tabbar"));
const home = nav.add(new El("a", { href: "/" }, "active")), tasks = nav.add(new El("a", { href: "/tasks" }));
const link = (href, extra = {}) => { const a = body.add(new El("a", { href, ...extra })); a.href = "https://oms.test" + href; return a; };
const click = (a, extra = {}) => fire("click", { target: a, button: 0, ...extra });

// 1. швидкий htmx-перехід (відповідь до 90 мс): індикатор так і не з'являється
fire("htmx:beforeRequest", { detail: { elt: body } });
clock.advance(50);
fire("htmx:afterSettle");
clock.advance(1000);
assert.ok(!shown() && !body.classList.contains("is-loading"), "швидкий перехід не мигає");

// 2. повільний перехід: смуга з'являється, повзе, на завершенні доходить до кінця й зникає
fire("htmx:beforeRequest", { detail: { elt: body } });
clock.advance(100);
assert.ok(shown() && body.classList.contains("is-loading"), "після 90 мс смуга показана");
const early = bar().style.transform;
clock.advance(1500);
const later = parseFloat(bar().style.transform.slice(7)), first = parseFloat(early.slice(7));
assert.ok(later > first && later < 0.95, "смуга повзе, але не доходить до кінця сама");
fire("htmx:afterSettle");
assert.strictEqual(bar().style.transform, "scaleX(1)");
assert.ok(!body.classList.contains("is-loading"));
clock.advance(250);
assert.strictEqual(bar().style.opacity, "0", "після завершення смуга зникає");

// 3. помилка запиту завершує індикатор
fire("htmx:beforeRequest", { detail: { elt: body } });
clock.advance(200);
fire("htmx:afterRequest", { detail: { elt: body, successful: false } });
assert.ok(!body.classList.contains("is-loading"), "помилка знімає стан завантаження");
clock.advance(300);

// 4. звичайне посилання: миттєва підсвітка пункту меню й індикатор; boost (defaultPrevented) індикатор не запускає сам
const prevented = click(tasks, { defaultPrevented: true });
assert.ok(tasks.classList.contains("active") && !home.classList.contains("active"), "пункт меню підсвічується одразу");
clock.advance(200);
assert.ok(!shown(), "для boost індикатор запускає htmx:beforeRequest, а не клік");
click(link("/projects"));
clock.advance(100);
assert.ok(shown(), "звичайний перехід показує індикатор");
fire("pageshow");
assert.ok(!body.classList.contains("is-loading"), "повернення «Назад» знімає індикатор");
clock.advance(300);

// 5. винятки: завантаження файлів, інший сайт, нова вкладка, модифікатори, якір, download
for (const a of [link("/analytics/export.csv?days=30"), { ...link("/x"), href: "https://other.example/x" }, link("/x", { target: "_blank" }),
                 link("/x", { download: "" }), link("/x", { "data-no-progress": "" })]) {
  click(a); clock.advance(200);
  assert.ok(!shown(), "індикатор не запускається: " + a.href);
}
click(link("/x"), { ctrlKey: true }); clock.advance(200);
assert.ok(!shown(), "Ctrl+клік відкриває вкладку: індикатора немає");
click(link("/tasks#top")); clock.advance(200);
assert.ok(!shown(), "якір на тій самій сторінці");

// 6. страховка: якщо сторінка так і не змінилась, індикатор не зависає
click(link("/slow"));
clock.advance(8100);
assert.ok(!body.classList.contains("is-loading"), "через 8 с індикатор знімається сам");
clock.advance(400);
assert.strictEqual(bar().style.opacity, "0");

// 7. форма: кнопка зайнята, повторне надсилання блокується, потім знімається
const form = body.add(new El("form")), btn = form.add(new El("button", { type: "submit" }, "btn"));
const first1 = fire("submit", { target: form, submitter: btn });
assert.ok(!first1.defaultPrevented && btn.classList.contains("is-busy") && form.dataset.busy === "1");
const second = fire("submit", { target: form, submitter: btn });
assert.ok(second.defaultPrevented, "повторне натискання блокується");
clock.advance(6100);
assert.ok(!btn.classList.contains("is-busy") && form.dataset.busy === "0", "через 6 с форма знову доступна");
const afterBack = fire("submit", { target: form, submitter: btn });
assert.ok(!afterBack.defaultPrevented);
fire("pageshow");
assert.ok(!btn.classList.contains("is-busy") && form.dataset.busy === "0", "повернення «Назад» знімає стан зайнятості");

// 8. підтвердження скасовано (preventDefault до нас) або форму веде HTMX: нічого не вмикаємо
const form2 = body.add(new El("form")), btn2 = form2.add(new El("button", { type: "submit" }, "btn"));
fire("submit", { target: form2, submitter: btn2, defaultPrevented: true });
assert.ok(!btn2.classList.contains("is-busy") && form2.dataset.busy === undefined, "скасована форма не стає «зайнятою»");
fire("htmx:beforeRequest", { detail: { elt: form2 } });
assert.ok(btn2.classList.contains("is-busy"), "boost-форма показує зайнятість через події HTMX");
fire("htmx:afterRequest", { detail: { elt: form2, successful: true } });
assert.ok(!btn2.classList.contains("is-busy"));
fire("htmx:afterSettle");
console.log("ux.js: усі перевірки пройшли");
