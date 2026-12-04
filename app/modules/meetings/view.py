"""Побудова даних для сторінок опитування (чиста логіка, без БД)."""
import json

from app.modules.dashboard import calendar_utils as cu
from app.modules.meetings import rules


def safe_json(data) -> str:
    """JSON для вставки в <script type="application/json">: без символів, що можуть закрити тег чи зламати парсер."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for ch, esc in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        text = text.replace(ch, esc)
    return text


def build(grid: rules.Grid, responses: list, mine: frozenset, see_results: bool) -> dict:
    """responses: список (ім'я, множина слотів). Якщо see_results=False, підсумок не розкривається."""
    n = len(responses)
    counts = rules.count_slots(grid, [s for _, s in responses]) if see_results else [0] * grid.total
    cols = [{"day": i, "label": f"{cu.WEEKDAYS_SHORT_UK[d.weekday()]} {d.strftime('%d.%m')}"} for i, d in enumerate(grid.dates)]
    rows = []
    for r in range(grid.per_day):
        cells = []
        for d in range(len(grid.dates)):
            i = d * grid.per_day + r
            cells.append({"i": i, "day": d, "row": r, "count": counts[i], "mine": i in mine,
                          "level": rules.level(counts[i], n) if see_results else 0,
                          "label": cols[d]["label"] if grid.whole_day else f"{cols[d]['label']} {grid.row_clock(r)}"})
        rows.append({"row": r, "label": grid.row_label(r), "mark": (grid.start_minute + r * grid.step) % 60 == 0, "cells": cells})
    windows = []
    length = rules.window_length(grid.step)
    if see_results and n:
        for w in rules.best_windows(grid, counts, length):
            windows.append({**w, "text": rules.describe_window(grid, w["start"], w["length"])})
    slots: dict[str, list[int]] = {}
    if see_results:
        for k, (_, sel) in enumerate(responses):
            for i in sel:
                if 0 <= i < grid.total:
                    slots.setdefault(str(i), []).append(k)
    data = {"names": [nm for nm, _ in responses] if see_results else [], "slots": slots}
    return {"cols": cols, "rows": rows, "n": n, "see_results": see_results, "windows": windows,
            "window_label": rules.duration_label(length * grid.step), "whole_day": grid.whole_day, "data_json": safe_json(data), "names": data["names"], "counts": counts}
