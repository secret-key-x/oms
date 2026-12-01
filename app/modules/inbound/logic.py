"""Чисті функції вхідних webhook: підпис, вилучення полів, шаблони, правила. Без БД і мережі."""
import fnmatch
import hashlib
import hmac
import json
import re
import uuid

from app.modules.tasks import rules as task_rules

MAX_RULES = 20
ACTIONS = ("create_task", "notify")
_SOURCE_RE = re.compile(r"^(header|json):([A-Za-z0-9_.\-]{1,64})$")
_TPL_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}")
_PATTERN_RE = re.compile(r"^[A-Za-z0-9_.:*?\-\[\]/]{1,120}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def get_path(data, path: str):
    """a.b.0.c: ключі словників і індекси списків. Відсутнє значення дає None."""
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def parse_source(spec: str | None) -> tuple[str, str] | None:
    """'header:X-GitHub-Event' або 'json:type'. Порожнє значення дає None, некоректне ValueError."""
    spec = (spec or "").strip()
    if not spec:
        return None
    m = _SOURCE_RE.match(spec)
    if not m:
        raise ValueError("Джерело має вигляд header:Назва-заголовка або json:шлях.до.поля")
    kind, name = m.groups()
    return kind, name.lower() if kind == "header" else name


def extract(source: tuple[str, str] | None, headers: dict[str, str], payload) -> str | None:
    if source is None:
        return None
    kind, name = source
    value = headers.get(name) if kind == "header" else get_path(payload, name)
    if value is None or isinstance(value, (dict, list)):
        return None
    value = str(value).strip()
    return value[:200] or None


def render_template(template: str, ctx: dict, limit: int = 2000) -> str:
    """Підставляє {{ шлях.у.json }}. Нічого не виконує: лише читання полів. Відсутнє поле дає порожній рядок."""
    def sub(m: re.Match) -> str:
        v = get_path(ctx, m.group(1))
        if v is None:
            return ""
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        return str(v)
    out = _CONTROL_RE.sub("", _TPL_RE.sub(sub, template or ""))
    return out[:limit]


def verify_hmac(secret: str, body: bytes, header_value: str | None) -> bool:
    """Приймає hex або sha256=hex (стиль GitHub) від HMAC-SHA256 сирого тіла."""
    if not header_value:
        return False
    given = header_value.strip()
    if given.lower().startswith("sha256="):
        given = given[7:]
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, given.lower())


def event_matches(pattern: str, event_type: str | None) -> bool:
    return fnmatch.fnmatchcase(event_type or "", pattern)


def _uuid_or_none(value, field: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise ValueError(f"Некоректний ідентифікатор у полі {field}")


def validate_rule(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Правило має бути об'єктом")
    event = str(raw.get("event", "*")).strip() or "*"
    if not _PATTERN_RE.match(event):
        raise ValueError("Некоректний шаблон події")
    action = raw.get("action")
    if action not in ACTIONS:
        raise ValueError("Невідома дія. Доступні: create_task, notify")
    title = str(raw.get("title", "")).strip()
    if not title or len(title) > 500:
        raise ValueError("Вкажіть заголовок (до 500 символів)")
    rule = {"event": event, "action": action, "title": title}
    if action == "create_task":
        desc = str(raw.get("description", "") or "")
        if len(desc) > 2000:
            raise ValueError("Опис задовгий")
        priority = raw.get("priority") or "normal"
        if priority not in task_rules.PRIORITIES:
            raise ValueError("Некоректний пріоритет")
        hours = raw.get("deadline_hours")
        if hours in (None, ""):
            hours = None
        else:
            try:
                hours = int(hours)
            except (TypeError, ValueError):
                raise ValueError("Дедлайн у годинах має бути числом")
            if not 0 <= hours <= 24 * 365:
                raise ValueError("Дедлайн у годинах поза діапазоном")
        rule.update(description=desc, priority=priority, deadline_hours=hours,
                    assignee_id=_uuid_or_none(raw.get("assignee_id"), "assignee_id"),
                    department_id=_uuid_or_none(raw.get("department_id"), "department_id"),
                    curator_id=_uuid_or_none(raw.get("curator_id"), "curator_id"))
    else:
        text = str(raw.get("text", "")).strip()
        if not text or len(text) > 1000:
            raise ValueError("Вкажіть текст сповіщення (до 1000 символів)")
        audience = str(raw.get("audience", "all")).strip() or "all"
        if audience != "all":
            kind, _, ident = audience.partition(":")
            if kind not in ("department", "user"):
                raise ValueError("Аудиторія: all, department:<id> або user:<id>")
            audience = f"{kind}:{_uuid_or_none(ident, 'audience')}"
        rule.update(text=text, audience=audience)
    return rule


def validate_rules(raw) -> list[dict]:
    if not isinstance(raw, list):
        raise ValueError("Правила мають бути списком")
    if len(raw) > MAX_RULES:
        raise ValueError(f"Забагато правил (максимум {MAX_RULES})")
    return [validate_rule(r) for r in raw]
