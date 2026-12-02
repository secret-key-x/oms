// Опитування часу: мишею можна «малювати» по клітинках; на дотик працює звичайне натискання на кожну клітинку
// (без JavaScript це прості чекбокси). Кнопка з датою обирає або знімає весь день. Підсумок показує, хто вільний у клітинці.
(function () {
  if (window.__omsMeetings) return;
  window.__omsMeetings = true;
  var painting = null, suppress = false, data = null, dataEl = null;

  function slotOf(el) { return el && el.closest ? el.closest("label.slot") : null; }
  function boxOf(label) { return label.querySelector("input"); }

  document.addEventListener("pointerdown", function (e) {
    suppress = false;
    var lab = slotOf(e.target);
    if (!lab || e.pointerType === "touch" || e.button !== 0) return;
    var cb = boxOf(lab);
    e.preventDefault();
    suppress = true;
    painting = !cb.checked;
    cb.checked = painting;
  });
  document.addEventListener("pointerover", function (e) {
    if (painting === null) return;
    var lab = slotOf(e.target);
    if (lab) boxOf(lab).checked = painting;
  });
  function stop() { painting = null; }
  document.addEventListener("pointerup", stop);
  document.addEventListener("pointercancel", stop);
  document.addEventListener("click", function (e) {
    if (suppress && slotOf(e.target)) e.preventDefault(); // клітинку вже змінено при натисканні
    suppress = false;
  }, true);

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-toggle-day]");
    if (!b) return;
    var boxes = document.querySelectorAll('.mgrid.respond input[data-day="' + b.getAttribute("data-toggle-day") + '"]');
    var all = Array.prototype.every.call(boxes, function (x) { return x.checked; });
    Array.prototype.forEach.call(boxes, function (x) { x.checked = !all; });
  });

  // Mini App: ім'я та попередня відповідь підтягуються з Telegram (сервер перевіряє підпис initData)
  function initTelegram(tg) {
    var form = document.querySelector("form[data-public-form]");
    if (!form || !tg || !tg.initData) return;
    var hidden = form.querySelector('input[name="tg_init_data"]'), input = form.querySelector('input[name="name"]');
    if (!hidden || !input) return;
    hidden.value = tg.initData;
    fetch(form.getAttribute("data-tg-url"), {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ init_data: tg.initData })
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (!res || !res.verified) return; // підпис не підтверджено: людина вводить ім'я сама
      input.value = res.name;
      input.readOnly = true;
      input.required = false;
      var label = document.getElementById("name-field"), note = document.getElementById("tg-note"), who = document.getElementById("tg-name");
      if (label) label.hidden = true;
      if (who) who.textContent = res.name;
      if (note) note.hidden = false;
      if (res.answered) {
        var chosen = {};
        res.slots.forEach(function (i) { chosen[i] = true; });
        Array.prototype.forEach.call(form.querySelectorAll('input[name="slot"]'), function (cb) { cb.checked = !!chosen[cb.value]; });
      }
    }).catch(function () {});
  }
  document.addEventListener("oms:tg-ready", function (e) { initTelegram(e.detail); });

  function names(list) { return list.length ? list.join(", ") : "ніхто"; }
  function show(td) {
    var info = document.getElementById("slot-info"), el = document.getElementById("slot-data");
    if (!info || !el) return;
    if (el !== dataEl) {
      try { data = JSON.parse(el.textContent); } catch (err) { data = null; }
      dataEl = el;
    }
    if (!data) return;
    var yes = data.slots[td.getAttribute("data-i")] || [], set = {};
    yes.forEach(function (k) { set[k] = true; });
    var free = yes.map(function (k) { return data.names[k]; });
    var busy = data.names.filter(function (_, k) { return !set[k]; });
    info.textContent = "";
    var h = document.createElement("strong");
    h.textContent = td.getAttribute("data-label");
    var a = document.createElement("div");
    a.textContent = "Вільні (" + free.length + "): " + names(free);
    var c = document.createElement("div");
    c.textContent = "Не вказали (" + busy.length + "): " + names(busy);
    info.appendChild(h); info.appendChild(a); info.appendChild(c);
  }
  ["mouseover", "focusin", "click"].forEach(function (type) {
    document.addEventListener(type, function (ev) {
      var td = ev.target.closest && ev.target.closest("td.heat");
      if (td) show(td);
    });
  });
})();
