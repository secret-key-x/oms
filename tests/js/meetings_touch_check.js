// Перевірка логіки вибору в meetings.js без браузера (простий імітований DOM). Запуск: node tests/js/meetings_touch_check.js
const fs = require("fs"), path = require("path"), vm = require("vm"), assert = require("assert");

class El {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.attrs = attrs; this.children = []; this.parentElement = null; this.checked = false; this.textContent = "";
    const set = new Set((attrs.class || "").split(" ").filter(Boolean));
    this.classList = { contains: (c) => set.has(c), add: (c) => set.add(c), remove: (c) => set.delete(c), toggle: (c) => (set.has(c) ? (set.delete(c), false) : (set.add(c), true)) };
  }
  add(child) { child.parentElement = this; this.children.push(child); return child; }
  get nextElementSibling() { const s = this.parentElement.children; return s[s.indexOf(this) + 1] || null; }
  getAttribute(n) { return this.attrs[n] ?? null; }
  setAttribute(n, v) { this.attrs[n] = String(v); }
  closest(sel) { for (let e = this; e; e = e.parentElement) if (match(e, sel)) return e; return null; }
  querySelector(sel) { for (const c of this.children) { if (match(c, sel)) return c; const r = c.querySelector(sel); if (r) return r; } return null; }
}
function match(e, sel) {
  if (sel === "label.slot") return e.tag === "label" && e.classList.contains("slot");
  if (sel === ".mgrid-wrap") return e.classList.contains("mgrid-wrap");
  if (sel === "[data-toggle-day]") return e.attrs["data-toggle-day"] !== undefined;
  if (sel === "[data-draw-toggle]") return e.attrs["data-draw-toggle"] !== undefined;
  if (sel === "td.heat") return e.tag === "td" && e.classList.contains("heat");
  if (sel === "input") return e.tag === "input";
  return false;
}

// сітка 1 стовпець × 4 клітинки всередині .mgrid-wrap, а перед нею .draw-help із кнопкою
const body = new El("body"), form = body.add(new El("form"));
const help = form.add(new El("div", { class: "draw-help" })), toggle = help.add(new El("button", { "data-draw-toggle": "" }));
const wrap = form.add(new El("div", { class: "mgrid-wrap" }));
const cells = [0, 1, 2, 3].map((i) => { const l = wrap.add(new El("label", { class: "slot" })); const cb = l.add(new El("input", { "data-day": "0" })); return { l, cb }; });
const byPoint = { 0: cells[0].cb, 1: cells[1].cb, 2: cells[2].cb, 3: cells[3].cb };

const listeners = {};
const document = {
  body, addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
  getElementById() { return null; }, querySelectorAll() { return []; }, querySelector() { return null; },
  elementFromPoint(x, y) { return byPoint[Math.floor(y / 100)] || null; },
};
const sandbox = { document, window: {}, navigator: {}, setTimeout, clearTimeout, JSON, Array, Math, fetch: () => Promise.reject() };
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../app/web/static/meetings.js"), "utf8"), sandbox);

function fire(type, target, extra = {}) {
  const e = { type, target, defaultPrevented: false, cancelable: true, preventDefault() { this.defaultPrevented = true; }, ...extra };
  (listeners[type] || []).forEach((fn) => fn(e));
  return e;
}
const touch = (y) => ({ touches: [{ clientX: 5, clientY: y }] });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const state = () => cells.map((c) => (c.cb.checked ? 1 : 0)).join("");
const reset = () => cells.forEach((c) => (c.cb.checked = false));

(async () => {
  // 1. утримання, потім ведення пальцем: вибираються клітинки під пальцем, сторінка не прокручується
  fire("touchstart", cells[0].cb, touch(10));
  assert.strictEqual(state(), "0000", "до утримання нічого не змінюється");
  await sleep(300);
  assert.strictEqual(state(), "1000", "після утримання клітинка вибрана");
  const mv1 = fire("touchmove", cells[0].cb, touch(110));
  const mv2 = fire("touchmove", cells[1].cb, touch(210));
  assert.strictEqual(state(), "1110");
  assert.ok(mv1.defaultPrevented && mv2.defaultPrevented, "під час малювання прокрутка заблокована");
  assert.ok(body.classList.contains("painting"));
  fire("touchend", cells[2].cb);
  assert.ok(!body.classList.contains("painting"));
  assert.ok(fire("click", cells[0].cb).defaultPrevented, "клік після малювання скасовано (інакше клітинка перемкнулась би двічі)");

  // 2. ведення по вибраних клітинках знімає вибір (стан визначає перша клітинка)
  await sleep(500);
  fire("touchstart", cells[1].cb, touch(110));
  await sleep(300);
  fire("touchmove", cells[1].cb, touch(210));
  fire("touchend", cells[2].cb);
  assert.strictEqual(state(), "1000", "вибрані клітинки 1 і 2 знято");

  // 3. швидкий дотик: малювання не починається, клік працює як звичайно
  await sleep(500); reset();
  fire("touchstart", cells[3].cb, touch(310));
  await sleep(60);
  fire("touchend", cells[3].cb);
  await sleep(300);
  assert.strictEqual(state(), "0000");
  assert.ok(!fire("click", cells[3].cb).defaultPrevented, "звичайний дотик не блокується");

  // 4. прокрутка: палець зрушив до утримання, малювання скасовано
  fire("touchstart", cells[0].cb, touch(10));
  const scroll = fire("touchmove", cells[0].cb, touch(60));
  await sleep(300);
  fire("touchend", cells[0].cb);
  assert.strictEqual(state(), "0000", "прокрутка нічого не вибрала");
  assert.ok(!scroll.defaultPrevented, "прокрутка не заблокована");

  // 5. режим «Малювати пальцем»: без затримки, кнопка перемикає стан
  await sleep(500);
  fire("click", toggle);
  assert.ok(wrap.classList.contains("draw") && toggle.getAttribute("aria-pressed") === "true");
  fire("touchstart", cells[0].cb, touch(10));
  assert.strictEqual(state(), "1000", "у режимі малювання клітинка вибирається одразу");
  fire("touchmove", cells[1].cb, touch(110));
  fire("touchmove", cells[3].cb, touch(310));
  fire("touchend", cells[3].cb);
  assert.strictEqual(state(), "1101", "клітинки під пальцем вибрано, 2 пропущено");
  fire("click", toggle);
  assert.ok(!wrap.classList.contains("draw") && toggle.getAttribute("aria-pressed") === "false");

  // 6. миша: затиснути й провести
  await sleep(500); reset();
  const down = fire("pointerdown", cells[0].cb, { pointerType: "mouse", button: 0 });
  assert.ok(down.defaultPrevented);
  fire("pointerover", cells[1].cb); fire("pointerover", cells[2].cb);
  fire("pointerup", cells[2].cb);
  fire("pointerover", cells[3].cb);
  assert.strictEqual(state(), "1110", "після відпускання кнопки малювання припиняється");
  assert.ok(fire("click", cells[2].cb).defaultPrevented);
  // дотик не обробляється гілкою миші
  fire("pointerdown", cells[3].cb, { pointerType: "touch", button: 0 });
  assert.strictEqual(state(), "1110");
  console.log("meetings.js: усі перевірки пройшли");
})().catch((e) => { console.error(e); process.exit(1); });
