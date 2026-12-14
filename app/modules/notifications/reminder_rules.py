"""Гнучкі нагадування: правила, плашки, шаблони, розклад. Чиста логіка без БД (тестується окремо)."""
import datetime as dt
import re
from dataclasses import dataclass

NEVER = dt.datetime(9999, 12, 31, tzinfo=dt.timezone.utc)  # «більше нічого не надсилати»
MAX_PLATES = 8
MAX_TEMPLATES = 20
MAX_RULES_PER_PLATE = 5
MAX_COUNT = 20
MAX_MINUTES = 90 * 24 * 60
MAX_ITEMS = 60
TITLE_MAX = 60
DESC_MAX = 300
KINDS = ("before", "after")
RECIPIENTS = ("auto", "assignees", "confirmer", "all")
RECIPIENT_LABELS = {"auto": "за замовчуванням", "assignees": "виконавцям", "confirmer": "куратору",
                    "all": "виконавцям і куратору"}
UNIT_MINUTES = {"m": 1, "h": 60, "d": 1440}
ORIGINS = ("template", "custom", "default")

# Стандартні нагадування (як було до гнучких): назви кроків лишаються для сумісності з текстами й ботом.
LEGACY_RULES = [
    {"kind": "before", "offset": 1440, "count": 1, "every": 1440, "to": "auto", "name": "r24"},
    {"kind": "before", "offset": 120, "count": 1, "every": 120, "to": "auto", "name": "r2"},
    {"kind": "after", "offset": 0, "count": 1, "every": 60, "to": "auto", "name": "overdue"},
    {"kind": "after", "offset": 720, "count": 1, "every": 60, "to": "auto", "name": "overdue_repeat"},
]


@dataclass(frozen=True)
class Step:
    at: dt.datetime
    name: str  # для бота й текстів: r24, r2, overdue, overdue_repeat або m:<хвилин до>, o:<хвилин після>
    overdue: bool
    to: str
    after_index: int  # номер серед нагадувань ПІСЛЯ дедлайну (0, 1, ...) для ескалації; -1 для «до дедлайну»
    minutes: int  # скільки хвилин до (або після) дедлайну


# ---------------- час ----------------
def human_minutes(value) -> str:
    try:
        m = int(value)
    except (TypeError, ValueError):
        return "?"
    if m < 60:
        return f"{m} хв"
    if m < 1440:
        h, r = divmod(m, 60)
        return f"{h} год" + (f" {r} хв" if r else "")
    d, r = divmod(m, 1440)
    h, mm = divmod(r, 60)
    return f"{d} дн." + (f" {h} год" if h else "") + (f" {mm} хв" if mm else "")


def to_minutes(value, unit) -> int:
    factor = UNIT_MINUTES.get(unit or "m")
    if factor is None:
        raise ValueError("Невідома одиниця часу")
    try:
        number = float(str(value).strip().replace(",", "."))
    except ValueError:
        raise ValueError("Час має бути числом")
    if number != number or number < 0 or number > MAX_MINUTES:
        raise ValueError("Час поза допустимим діапазоном")
    return int(round(number * factor))


# ---------------- правила ----------------
def validate_rules(raw) -> list[dict]:
    """Приводить правила до єдиного вигляду. Кидає ValueError з поясненням українською."""
    if not isinstance(raw, list):
        raise ValueError("Правила мають бути списком")
    if len(raw) > MAX_PLATES * MAX_RULES_PER_PLATE:
        raise ValueError("Забагато правил")
    out = []
    for r in raw:
        if not isinstance(r, dict):
            raise ValueError("Некоректне правило")
        kind = r.get("kind")
        if kind not in KINDS:
            raise ValueError("Оберіть, коли нагадувати: до чи після дедлайну")
        to = r.get("to") or "auto"
        if to not in RECIPIENTS:
            raise ValueError("Некоректний одержувач")
        try:
            offset = int(r.get("offset"))
            count = r.get("count")
            count = 1 if count in (None, "") else int(count)
            every = r.get("every")
            every = int(every) if every not in (None, "") else None
        except (TypeError, ValueError):
            raise ValueError("Час і кількість мають бути цілими числами")
        if not (1 if kind == "before" else 0) <= offset <= MAX_MINUTES:
            raise ValueError("Час до дедлайну має бути від 1 хвилини й не більше 90 днів")
        if not 1 <= count <= MAX_COUNT:
            raise ValueError(f"Кількість нагадувань від 1 до {MAX_COUNT}")
        if every is None:
            every = offset if offset > 0 else 60
        if not 1 <= every <= MAX_MINUTES:
            raise ValueError("Крок має бути від 1 хвилини й не більше 90 днів")
        if offset + (count - 1) * every > MAX_MINUTES:
            raise ValueError("Нагадування виходить за межі 90 днів")
        out.append({"kind": kind, "offset": offset, "count": count, "every": every, "to": to})
    return out


def _at(items, i, default=""):
    return items[i] if i < len(items) else default


def rows_to_rules(kinds, offsets, offset_units, counts, everys, every_units, tos) -> list[dict]:
    """Поля форми (паралельні списки) у правила. Рядок без «скільки» вважається порожнім і пропускається."""
    rules = []
    for i in range(max(len(kinds), len(offsets))):
        offset = str(_at(offsets, i)).strip()
        if not offset:
            continue
        every = str(_at(everys, i)).strip()
        rules.append({
            "kind": _at(kinds, i, "before"), "offset": to_minutes(offset, _at(offset_units, i, "m")),
            "count": str(_at(counts, i)).strip() or 1,
            "every": to_minutes(every, _at(every_units, i, "m")) if every else None,
            "to": _at(tos, i, "auto") or "auto"})
    return validate_rules(rules)


def build_schedule(deadline: dt.datetime, rules: list[dict]) -> list[Step]:
    """Розклад: усі нагадування за часом. Однакові моменти зливаються (лишається перше правило)."""
    raw = []
    for r in rules:
        for i in range(int(r["count"])):
            minutes = int(r["offset"]) + i * int(r["every"])
            if r["kind"] == "before":
                raw.append((deadline - dt.timedelta(minutes=minutes), r.get("name") or f"m:{minutes}", False, r.get("to", "auto"), minutes))
            else:
                raw.append((deadline + dt.timedelta(minutes=minutes), r.get("name") or f"o:{minutes}", True, r.get("to", "auto"), minutes))
    raw.sort(key=lambda x: x[0])
    out, seen, after = [], set(), 0
    for at, name, overdue, to, minutes in raw:
        if at in seen:
            continue
        seen.add(at)
        out.append(Step(at, name, overdue, to, after if overdue else -1, minutes))
        after += 1 if overdue else 0
    return out


def due_index(now: dt.datetime, steps: list[Step], done: int) -> int | None:
    """Найпізніший крок, час якого настав (з тих, що ще не оброблені). Пропущені раніші кроки не надсилаються."""
    latest = None
    for i in range(max(done, 0), len(steps)):
        if steps[i].at <= now:
            latest = i
        else:
            break
    return latest


def next_at(steps: list[Step], done: int) -> dt.datetime:
    return steps[done].at if 0 <= done < len(steps) else NEVER


def past_count(steps: list[Step], now: dt.datetime) -> int:
    return sum(1 for s in steps if s.at <= now)


def pick_recipients(to: str, overdue: bool, in_review: bool, assignees, confirmer) -> set:
    if in_review:
        return {confirmer}  # виконавець уже здав: нагадуємо тому, хто перевіряє
    people = set(assignees)
    if to == "assignees":
        return people or {confirmer}
    if to == "confirmer":
        return {confirmer}
    if to == "all":
        return people | {confirmer}
    result = people or {confirmer}  # auto: до дедлайну виконавцям, після дедлайну ще й куратору
    return result | {confirmer} if overdue else result


def step_label(s: Step) -> str:
    if s.overdue:
        return "у момент дедлайну" if s.minutes == 0 else f"через {human_minutes(s.minutes)} після дедлайну"
    return f"за {human_minutes(s.minutes)} до дедлайну"


def describe_rule(r: dict) -> str:
    offs = [r["offset"] + i * r["every"] for i in range(r["count"])]
    if r["kind"] == "before":
        text = "за " + ", ".join(human_minutes(m) for m in reversed(offs)) + " до дедлайну"
    else:
        text = "після дедлайну: " + ", ".join("одразу" if m == 0 else human_minutes(m) for m in offs)
    return f"{text} → {RECIPIENT_LABELS[r['to']]}"


# ---------------- плашки (набори правил на завданні) ----------------
def _clean_text(value, limit: int, field: str) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        raise ValueError(f"{field}: не більше {limit} символів")
    return text


def validate_plates(raw) -> list[dict]:
    """Плашки завдання: [{"title", "origin", "rules"}]. Старий формат (плаский список правил) стає однією плашкою."""
    if not isinstance(raw, list):
        raise ValueError("Нагадування мають бути списком")
    if raw and all(isinstance(x, dict) and "kind" in x for x in raw):
        raw = [{"title": "Власні", "origin": "custom", "rules": raw}]
    if len(raw) > MAX_PLATES:
        raise ValueError(f"Забагато нагадувань (максимум {MAX_PLATES})")
    out = []
    for p in raw:
        if not isinstance(p, dict):
            raise ValueError("Некоректне нагадування")
        rules = validate_rules(p.get("rules"))
        if not rules or len(rules) > MAX_RULES_PER_PLATE:
            raise ValueError("У нагадуванні має бути від 1 до 5 правил")
        origin = p.get("origin") if p.get("origin") in ORIGINS else "custom"
        out.append({"title": _clean_text(p.get("title"), TITLE_MAX, "Назва") or "Нагадування", "origin": origin, "rules": rules})
    if sum(r["count"] for p in out for r in p["rules"]) > MAX_ITEMS:
        raise ValueError(f"Забагато нагадувань загалом (максимум {MAX_ITEMS})")
    return out


def flatten(plates: list[dict]) -> list[dict]:
    return [r for p in plates for r in p["rules"]]


def plate_from_template(t: dict) -> dict:
    """Шаблон копіюється в плашку: пізніші зміни чи видалення шаблону вже створені нагадування не чіпають."""
    return {"title": t["name"], "origin": "template", "rules": [dict(r) for r in t["rules"]]}


def legacy_plate() -> dict:
    return {"title": "Стандартні", "origin": "default", "rules": LEGACY_RULES}


# ---------------- шаблони організації ----------------
def validate_templates(raw) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > MAX_TEMPLATES:
        raise ValueError(f"Шаблонів може бути не більше {MAX_TEMPLATES}")
    out, ids = [], set()
    for t in raw:
        if not isinstance(t, dict):
            raise ValueError("Некоректний шаблон")
        tid = str(t.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,16}", tid) or tid in ids or tid == "off":
            raise ValueError("Некоректний шаблон")
        ids.add(tid)
        name = _clean_text(t.get("name"), TITLE_MAX, "Назва")
        if not name:
            raise ValueError("Вкажіть назву шаблону")
        rules = validate_rules(t.get("rules"))
        if not rules or len(rules) > MAX_RULES_PER_PLATE:
            raise ValueError("У шаблоні має бути від 1 до 5 правил")
        out.append({"id": tid, "name": name, "description": _clean_text(t.get("description"), DESC_MAX, "Опис"), "rules": rules})
    return out


def org_config(settings) -> tuple[list[dict], str | None]:
    """(шаблони, id шаблону за замовчуванням). None означає «стандартні», "off" означає «без нагадувань».
    Старий формат {"rules": [...]} читається як єдиний шаблон «Налаштування організації»."""
    cfg = settings.get("reminders") if isinstance(settings, dict) else None
    if not isinstance(cfg, dict):
        return [], None
    if isinstance(cfg.get("rules"), list) and "templates" not in cfg:
        try:
            rules = validate_rules(cfg["rules"])
        except ValueError:
            return [], None
        if not rules:
            return [], "off"
        return [{"id": "org", "name": "Налаштування організації", "description": "", "rules": rules}], "org"
    try:
        templates = validate_templates(cfg.get("templates", []))
    except ValueError:
        templates = []
    default = cfg.get("default")
    if default != "off" and not any(t["id"] == default for t in templates):
        default = None
    return templates, default


def effective_plates(task_field, org_settings) -> tuple[list[dict], str]:
    """(плашки, джерело): task (власні), org (налаштування організації) або default (стандартні)."""
    if isinstance(task_field, list):
        try:
            return validate_plates(task_field), "task"
        except ValueError:
            pass
    templates, default = org_config(org_settings)
    if default == "off":
        return [], "org"
    tpl = next((t for t in templates if t["id"] == default), None)
    if tpl is not None:
        return [plate_from_template(tpl)], "org"
    return [legacy_plate()], "default"
