// Kanban-дошка: перетягування карток (лише там, де є миша). На телефоні працює кнопка «Перемістити».
// Перетягування лише заповнює приховану форму: усі перевірки прав і станів виконує сервер.
(function () {
  if (window.__omsBoard) return;
  window.__omsBoard = true;
  var dragged = null;

  function columns() { return document.querySelectorAll(".bcol"); }
  function movesOf(card) { try { return JSON.parse(card.dataset.moves || "{}"); } catch (e) { return {}; } }
  function toast(text) {
    var el = document.getElementById("board-toast");
    if (!el) return;
    el.textContent = text;
    el.hidden = false;
    clearTimeout(el._timer);
    el._timer = setTimeout(function () { el.hidden = true; }, 5000);
  }

  document.addEventListener("dragstart", function (e) {
    var card = e.target.closest && e.target.closest(".bcard[draggable=true]");
    if (!card) return;
    dragged = card;
    card.classList.add("dragging");
    try { e.dataTransfer.setData("text/plain", card.dataset.task); e.dataTransfer.effectAllowed = "move"; } catch (err) {}
    var moves = movesOf(card);
    columns().forEach(function (c) { if (moves[c.dataset.status]) c.classList.add("droppable"); });
  });

  document.addEventListener("dragend", function () {
    if (dragged) dragged.classList.remove("dragging");
    dragged = null;
    columns().forEach(function (c) { c.classList.remove("droppable", "dragover"); });
  });

  document.addEventListener("dragover", function (e) {
    var col = e.target.closest && e.target.closest(".bcol.droppable");
    if (!col) return;
    e.preventDefault();
    col.classList.add("dragover");
  });

  document.addEventListener("dragleave", function (e) {
    var col = e.target.closest && e.target.closest(".bcol");
    if (col && !col.contains(e.relatedTarget)) col.classList.remove("dragover");
  });

  document.addEventListener("drop", function (e) {
    var col = e.target.closest && e.target.closest(".bcol");
    if (!col || !dragged) return;
    e.preventDefault();
    var mv = movesOf(dragged)[col.dataset.status];
    if (!mv) {
      toast("Цю картку не можна перемістити в «" + col.dataset.label + "». Відкрийте завдання, там видно доступні дії.");
      return;
    }
    var note = "";
    if (mv.note === "required") {
      note = window.prompt("Потрібне коротке пояснення або звіт:") || "";
      if (!note.trim()) { toast("Без пояснення переміщення скасовано."); return; }
    }
    var form = document.getElementById("board-move-form");
    if (!form) return;
    form.elements.task_id.value = dragged.dataset.task;
    form.elements.to.value = col.dataset.status;
    form.elements.note.value = note;
    if (form.requestSubmit) form.requestSubmit(); else form.submit();
  });
})();
