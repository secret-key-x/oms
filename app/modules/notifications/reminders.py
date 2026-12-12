"""Кроки нагадувань і ескалації (чисті функції). Кожен крок спрацьовує один раз: нескінченних повторів немає."""
import datetime as dt

# (номер, назва, зсув відносно дедлайну)
STEPS = (
    (1, "r24", dt.timedelta(hours=-24)),
    (2, "r2", dt.timedelta(hours=-2)),
    (3, "overdue", dt.timedelta(0)),
    (4, "overdue_repeat", dt.timedelta(hours=12)),
)
LAST_STEP = STEPS[-1][0]


def due_step(now: dt.datetime, deadline: dt.datetime) -> tuple[int, str] | None:
    """Найпізніший крок, час якого настав. Якщо завдання створене пізно, пропущені кроки не надсилаються."""
    latest = None
    for number, name, offset in STEPS:
        if now >= deadline + offset:
            latest = (number, name)
    return latest


# >>> reminders-flex:core
from dataclasses import dataclass

NEVER = dt.datetime(9999, 12, 31, tzinfo=dt.timezone.utc)  # «більше нічого не надсилати»
MAX_RULES = 10
MAX_COUNT = 20
MAX_MINUTES = 90 * 24 * 60
MAX_ITEMS = 60
KINDS = ("before", "after")
RECIPIENTS = ("auto", "assignees", "confirmer", "all")
RECIPIENT_LABELS = {"auto": "за замовчуванням", "assignees": "виконавцям", "confirmer": "куратору",
                    "all": "виконавцям і куратору"}
UNIT_MINUTES = {"m": 1, "h": 60, "d": 1440}

# Стандартні нагадування (як було до гнучких): назви кроків лишаються для сумісності з текстами й ботом.
LEGACY_RULES = [
    {"kind": "before", "offset": 1440, "count": 1, "every": 1440, "to": "auto", "name": "r24"},
    {"kind": "before", "offset": 120, "count": 1, "every": 120, "to": "auto", "name": "r2"},
    {"kind": "after", "offset": 0, "count": 1, "every": 60, "to": "auto", "name": "overdue"},
    {"kind": "after", "offset": 720, "count": 1, "every": 60, "to": "auto", "name": "overdue_repeat"},
]

PRESETS = {
    "default": None,  # як в організації (для завдання) або стандартні (для організації)
    "often": [
        {"kind": "before", "offset": 30, "count": 4, "every": 30, "to": "auto"},
        {"kind": "after", "offset": 0, "count": 1, "every": 60, "to": "auto"},
        {"kind": "after", "offset": 60, "count": 3, "every": 60, "to": "all"},
    ],
    "daily": [
        {"kind": "before", "offset": 1440, "count": 3, "every": 1440, "to": "auto"},
        {"kind": "after", "offset": 0, "count": 1, "every": 60, "to": "auto"},
    ],
    "off": [],
}


def preset_choices(scope: str) -> list[tuple[str, str]]:
    return [("default", "Як в організації" if scope == "task" else "Стандартні (за добу, за 2 год, у момент дедлайну, +12 год)"),
            ("often", "Часто: останні 2 години кожні 30 хв + після дедлайну"),
            ("daily", "Раз на добу: за 3 доби, 2 доби, 1 добу + у момент дедлайну"),
            ("off", "Без нагадувань")]


@dataclass(frozen=True)
class Step:
    at: dt.datetime
    name: str  # для бота й текстів: r24, r2, overdue, overdue_repeat або m:<хвилин до>, o:<хвилин після>
    overdue: bool
    to: str
    after_index: int  # номер серед нагадувань ПІСЛЯ дедлайну (0, 1, ...) для ескалації; -1 для «до дедлайну»
    minutes: int  # скільки хвилин до (або після) дедлайну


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


def split_minutes(minutes: int) -> tuple[int, str]:
    m = int(minutes)
    if m and m % 1440 == 0:
        return m // 1440, "d"
    if m and m % 60 == 0:
        return m // 60, "h"
    return m, "m"


def validate_rules(raw) -> list[dict]:
    """Приводить правила до єдиного вигляду. Кидає ValueError з поясненням українською."""
    if not isinstance(raw, list):
        raise ValueError("Правила мають бути списком")
    if len(raw) > MAX_RULES:
        raise ValueError(f"Забагато правил (максимум {MAX_RULES})")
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
    if sum(r["count"] for r in out) > MAX_ITEMS:
        raise ValueError(f"Забагато нагадувань (максимум {MAX_ITEMS})")
    return out


def _at(items, i, default=""):
    return items[i] if i < len(items) else default


def rows_to_rules(kinds, offsets, offset_units, counts, everys, every_units, tos) -> list[dict]:
    """Рядки форми (паралельні списки) у правила. Рядок без «скільки» вважається порожнім і пропускається."""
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


def preset_rules(key: str):
    """None означає «скинути до значень за замовчуванням»."""
    if key not in PRESETS:
        raise ValueError("Невідомий шаблон")
    rules = PRESETS[key]
    return None if rules is None else validate_rules(rules)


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


def org_rules(settings):
    cfg = settings.get("reminders") if isinstance(settings, dict) else None
    if isinstance(cfg, dict) and isinstance(cfg.get("rules"), list):
        try:
            return validate_rules(cfg["rules"])
        except ValueError:
            return None
    return None


def effective_rules(task_field, org_settings) -> tuple[list[dict], str]:
    """(правила, джерело): task (власні), org (налаштування організації) або default (стандартні)."""
    if isinstance(task_field, list):
        try:
            return validate_rules(task_field), "task"
        except ValueError:
            pass
    from_org = org_rules(org_settings)
    if from_org is not None:
        return from_org, "org"
    return LEGACY_RULES, "default"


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


def blank_row() -> dict:
    return {"kind": "before", "offset": "", "offset_unit": "m", "count": "1", "every": "", "every_unit": "m", "to": "auto"}


def rules_to_rows(rules: list[dict]) -> list[dict]:
    rows = []
    for r in rules:
        ov, ou = split_minutes(r["offset"])
        ev, eu = split_minutes(r["every"])
        rows.append({"kind": r["kind"], "offset": str(ov), "offset_unit": ou, "count": str(r["count"]),
                     "every": "" if r["count"] == 1 else str(ev), "every_unit": eu, "to": r.get("to", "auto")})
    return rows


def form_view(rules: list[dict], scope: str) -> dict:
    return {"rows": rules_to_rows(rules) + [blank_row() for _ in range(3)],
            "lines": [describe_rule(r) for r in rules], "presets": preset_choices(scope)}
# <<< reminders-flex:core
