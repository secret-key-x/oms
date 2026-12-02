"""Вносить у репозиторій OMS зміни з пріоритетних пунктів TODO.md.

Запуск з кореня проєкту:  python apply_admin_gaps.py
Скрипт ідемпотентний: повторний запуск нічого не ламає. Якщо якір не знайдено (файл уже змінено інакше),
скрипт зупиняється з поясненням і нічого не пише в цей файл.
"""
import sys
from pathlib import Path

ROOT = Path(".")

# ---------------------------------------------------------------- нові блоки коду
DEPT_SERVICE = '''

async def update_department(
    session: AsyncSession, org_id: uuid.UUID, dept_id: uuid.UUID, name: str, description: str | None, actor: AuditActor
) -> Department:
    d = await get_department(session, org_id, dept_id)
    name = " ".join((name or "").split())
    description = (description or "").strip() or None
    if not name or len(name) > 200 or (description and len(description) > 4000):
        raise DomainError("invalid_input")
    clash = (await session.execute(select(Department.id).where(
        Department.organization_id == org_id, func.lower(Department.name) == name.lower(), Department.id != dept_id
    ))).first()
    if clash:
        raise DomainError("department_exists", 409)
    changes: dict = {}
    if d.name != name:
        changes["name"] = (d.name, name)
        d.name = name
    if d.description != description:
        changes["description"] = (d.description, description)
        d.description = description
    if changes:
        audit.record(session, org_id, "department.updated", "department", d.id, actor, changes)
        await session.flush()
    return d
'''

AUTH_SERVICE = '''

async def update_owner_account(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, current_password: str, new_password: str,
    new_email: str, keep_session_id: uuid.UUID,
) -> list[str]:
    """Зміна пошти та/або пароля Голови. Потрібен чинний пароль. Після зміни пароля інші сесії завершуються."""
    import re

    from app.core.security import hash_password
    from app.modules.audit import service as audit
    from app.modules.audit.service import AuditActor

    user = await _active_user(session, org_id, user_id)
    if user is None or user.org_role != "owner":
        raise DomainError("forbidden", 403)
    if not verify_password(user.password_hash, current_password or ""):
        raise DomainError("credentials_invalid", 401)
    changed: list[str] = []
    email = (new_email or "").strip().lower()
    if email and email != (user.email or ""):
        if len(email) > 254 or not re.match(r"^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", email):
            raise DomainError("invalid_input")
        clash = (await session.execute(select(User.id).where(
            User.organization_id == org_id, User.email == email, User.id != user.id))).first()
        if clash:
            raise DomainError("email_taken", 409)
        user.email = email
        changed.append("email")
    if new_password:
        if len(new_password) < 12 or len(new_password) > 256:
            raise DomainError("password_weak")
        user.password_hash = hash_password(new_password)
        changed.append("password")
    if not changed:
        raise DomainError("invalid_input")
    await session.flush()
    if "password" in changed:
        await session.execute(delete(WebSession).where(
            WebSession.organization_id == org_id, WebSession.user_id == user_id, WebSession.id != keep_session_id))
    audit.record(session, org_id, "user.account_updated", "user", user.id, AuditActor(user_id=user.id), {"fields": changed})
    return changed
'''

ROUTES_ORG = '''

# ---------- дрібні прогалини адміністрування ----------
_account_limiter = RateLimiter(limit=5, window_seconds=300)  # спроби зміни пароля на людину; для кількох процесів потрібен Redis


@router.post("/departments/{dept_id}/edit")
async def edit_department(dept_id: uuid.UUID, name: str = Form(""), description: str = Form(""),
                          ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(policy.can_create_department(ctx.actor))
    try:
        await departments.update_department(session, ctx.actor.org_id, dept_id, name, description, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return redirect(f"/departments/{dept_id}", err=e.code)
    return redirect(f"/departments/{dept_id}", msg="department_updated")


@router.post("/members/{user_id}/edit")
async def edit_member(user_id: uuid.UUID, first_name: str = Form(""), last_name: str = Form(""), group_name: str = Form(""),
                      birth_date: str = Form(""), next: str = Form("/members"), ctx: AuthContext = Depends(current),
                      session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_members(ctx.actor))
    target = _safe_next(next)
    try:
        try:
            data = {"first_name": first_name.strip(), "last_name": last_name.strip(),
                    "group_name": group_name.strip() or None, "birth_date": parse_date(birth_date)}
        except ValueError:
            raise DomainError("invalid_input")
        await members.patch_member(session, ctx.actor.org_id, user_id, data, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return redirect(target, err=e.code)
    return redirect(target, msg="member_updated")


@router.post("/members/{user_id}/deactivate")
async def deactivate_member(user_id: uuid.UUID, next: str = Form("/members"), ctx: AuthContext = Depends(current),
                            session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_members(ctx.actor))
    target = _safe_next(next)
    try:
        await members.deactivate_member(session, ctx.actor.org_id, user_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return redirect(target, err=e.code)
    return redirect(target, msg="member_deactivated")


@router.post("/settings/account")
async def update_account(current_password: str = Form(""), new_password: str = Form(""), email: str = Form(""),
                         ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx.actor.is_owner)
    try:
        if not _account_limiter.allow(str(ctx.actor.user_id)):
            raise DomainError("too_many_requests", 429)
        await auth_service.update_owner_account(session, ctx.actor.org_id, ctx.actor.user_id, current_password,
                                                new_password, email, ctx.session_id)
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return redirect("/settings", err=e.code)
    return redirect("/settings", msg="account_saved")
'''

CLI_FUNC = '''async def set_password(a) -> None:
    """Аварійне відновлення: задає новий пароль Голови й завершує всі його сесії."""
    password = a.password or getpass.getpass("Новий пароль Голови (мін. 12 символів): ")
    if len(password) < 12:
        sys.exit("Пароль закороткий.")
    async with SessionLocal() as s:
        stmt = (select(User).join(Organization, Organization.id == User.organization_id)
                .where(User.email == a.email.strip().lower(), User.org_role == "owner", User.is_active.is_(True))
                .order_by(User.created_at))
        if a.org:
            stmt = stmt.where(Organization.slug == a.org)
        user = (await s.execute(stmt)).scalars().first()
        if user is None:
            sys.exit("Голову з такою поштою не знайдено.")
        user.password_hash = hash_password(password)
        await s.execute(delete(WebSession).where(WebSession.organization_id == user.organization_id,
                                                 WebSession.user_id == user.id))
        await s.commit()
    print(f"Пароль для {a.email} змінено, усі сесії завершено.")


def main() -> None:'''

CLI_PARSER = '''    sub.add_parser("gen-secrets-key", help="згенерувати SECRETS_KEY для .env")
    sp = sub.add_parser("set-password", help="задати новий пароль Голови (якщо забули)")
    sp.add_argument("--email", required=True)
    sp.add_argument("--org", help="slug організації, якщо така пошта є в кількох")
    sp.add_argument("--password")
'''

CLI_DISPATCH = '''    handlers = {"create-org": create_org, "create-api-key": create_key, "set-password": set_password}
    asyncio.run(handlers[a.cmd](a))
'''

MEMBERS_TPL = '''  </details>
  <details class="tgbox">
    <summary class="btn small">Редагувати</summary>
    <form method="post" action="/members/{{ p.id }}/edit" class="stack">
      {{ m.csrf_field(csrf) }}
      <input type="hidden" name="next" value="{{ next_url }}">
      <div class="two">
        <label>Прізвище <input name="last_name" required maxlength="100" value="{{ p.last_name }}"></label>
        <label>Ім'я <input name="first_name" required maxlength="100" value="{{ p.first_name }}"></label>
      </div>
      <div class="two">
        <label>Група <input name="group_name" maxlength="64" value="{{ p.group_name or '' }}"></label>
        <label>День народження <input name="birth_date" placeholder="ДД.ММ.РРРР" value="{{ p.birth_date.strftime('%d.%m.%Y') if p.birth_date else '' }}"></label>
      </div>
      <button class="btn small primary" type="submit">Зберегти</button>
    </form>
    {% if p.org_role != 'owner' %}
    <form method="post" action="/members/{{ p.id }}/deactivate" data-confirm="Деактивувати учасника? Його буде знято з відкритих завдань, а сесії завершено.">
      {{ m.csrf_field(csrf) }}
      <input type="hidden" name="next" value="{{ next_url }}">
      <button class="btn small danger" type="submit">Деактивувати</button>
    </form>
    {% endif %}
  </details>
  {% endif %}
</div>
{% else %}
<div class="card muted">Нікого не знайдено.</div>'''

DEPT_TPL = '''  <details>
    <summary class="btn">Редагувати відділ</summary>
    <form method="post" action="/departments/{{ dept.id }}/edit" class="stack">
      {{ m.csrf_field(csrf) }}
      <label>Назва <input name="name" required maxlength="200" value="{{ dept.name }}"></label>
      <label>Опис <textarea name="description" rows="3" maxlength="4000">{{ dept.description or '' }}</textarea></label>
      <button class="btn primary" type="submit">Зберегти</button>
    </form>
  </details>
  <form method="post" action="/departments/{{ dept.id }}/delete" data-confirm="Видалити відділ?">'''

SETTINGS_TPL = '''{% if actor.is_owner %}
<section class="card">
  <h2>Пошта й пароль Голови</h2>
  <form method="post" action="/settings/account" class="stack">
    {{ m.csrf_field(csrf) }}
    <label>Поточний пароль <input name="current_password" type="password" autocomplete="current-password" required></label>
    <label>Нова пошта (залиште порожнім, щоб не змінювати) <input name="email" type="email" autocomplete="username"></label>
    <label>Новий пароль (мін. 12 символів, порожнє значення не змінює пароль) <input name="new_password" type="password" autocomplete="new-password" minlength="12"></label>
    <p class="muted">Після зміни пароля всі інші ваші сесії буде завершено.</p>
    <button class="btn" type="submit">Зберегти</button>
  </form>
</section>
{% endif %}

<section class="card">
  <h2>Розділи</h2>'''

NEW_MESSAGES = '''    "telegram_unlinked": "Прив'язку Telegram скасовано.",
    "department_updated": "Відділ оновлено.",
    "member_updated": "Дані учасника збережено.",
    "member_deactivated": "Учасника деактивовано.",
    "account_saved": "Пошту й пароль збережено.",
}'''

NEW_ERRORS = '''    "init_data_invalid": "Не вдалося підтвердити вхід через Telegram.",
    "password_weak": "Пароль має містити щонайменше 12 символів.",
    "email_taken": "Ця пошта вже використовується в організації.",
}'''

NEW_LABELS = '''    "announcement.sent": "Надіслано оголошення", "organization.settings_updated": "Змінено налаштування організації",
    "department.updated": "Змінено відділ", "user.account_updated": "Змінено пошту чи пароль Голови",
}'''


# ---------------------------------------------------------------- допоміжні функції
def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def write(path: str, text: str) -> None:
    (ROOT / path).write_text(text, encoding="utf-8")


def sub(path: str, old: str, new: str) -> None:
    text = read(path)
    already = (new in text) if old in new else (old not in text)  # вставка може містити якір, тоді дивимось на неї
    if already:
        print(f"  = {path}: уже застосовано")
        return
    if text.count(old) != 1:
        sys.exit(f"ПОМИЛКА: у {path} якір знайдено {text.count(old)} раз(и), очікувалося 1:\n{old[:120]}")
    write(path, text.replace(old, new))
    print(f"  + {path}")


def append(path: str, block: str, marker: str) -> None:
    text = read(path)
    if marker in text:
        print(f"  = {path}: уже застосовано")
        return
    write(path, text.rstrip("\n") + "\n" + block)
    print(f"  + {path} (додано в кінець)")


def replace_lines(path: str, prefix: str, new_line: str | None) -> None:
    lines = read(path).split("\n")
    out, hit = [], False
    for ln in lines:
        if ln.startswith(prefix):
            hit = True
            if new_line is not None:
                out.append(new_line)
        else:
            out.append(ln)
    if hit:
        write(path, "\n".join(out))
        print(f"  + {path}: {prefix[:40]}…")


def main() -> None:
    if not (ROOT / "app" / "main.py").exists():
        sys.exit("Запускайте з кореня проєкту (де лежить app/main.py).")
    print("Код:")
    sub("app/core/i18n.py", '    "telegram_unlinked": "Прив\'язку Telegram скасовано.",\n}', NEW_MESSAGES)
    sub("app/core/i18n.py", '    "init_data_invalid": "Не вдалося підтвердити вхід через Telegram.",\n}', NEW_ERRORS)
    sub("app/modules/audit/labels.py",
        '    "announcement.sent": "Надіслано оголошення", "organization.settings_updated": "Змінено налаштування організації",\n}',
        NEW_LABELS)
    append("app/modules/departments/service.py", DEPT_SERVICE, "async def update_department(")
    append("app/modules/auth/service.py", AUTH_SERVICE, "async def update_owner_account(")
    sub("app/web/routes_org.py", "from app.core.errors import DomainError\n",
        "from app.core.errors import DomainError\nfrom app.core.ratelimit import RateLimiter\n"
        "from app.modules.auth import service as auth_service\n")
    append("app/web/routes_org.py", ROUTES_ORG, "async def update_account(")

    sub("app/cli.py", "from sqlalchemy import select\n", "from sqlalchemy import delete, select\n")
    sub("app/cli.py", "from app.models import Organization, User\n", "from app.models import Organization, User, WebSession\n")
    sub("app/cli.py", "def main() -> None:", CLI_FUNC)
    sub("app/cli.py", '    sub.add_parser("gen-secrets-key", help="згенерувати SECRETS_KEY для .env")\n', CLI_PARSER)
    sub("app/cli.py", '    asyncio.run(create_org(a) if a.cmd == "create-org" else create_key(a))\n', CLI_DISPATCH)

    print("Шаблони:")
    sub("app/web/templates/members.html",
        '  </details>\n  {% endif %}\n</div>\n{% else %}\n<div class="card muted">Нікого не знайдено.</div>', MEMBERS_TPL)
    sub("app/web/templates/department_detail.html",
        '  <form method="post" action="/departments/{{ dept.id }}/delete" data-confirm="Видалити відділ?">', DEPT_TPL)
    sub("app/web/templates/settings.html", '<section class="card">\n  <h2>Розділи</h2>', SETTINGS_TPL)
    sub("app/web/templates/home.html",
        "  <p class=\"muted\">Автоматичні завдання «Привітати» з'являться на Етапі 5.</p>\n", "")

    print("Документація:")
    sub("README.md", "канбан-дошка, «Найближчі заходи»", "«Найближчі заходи»")
    for prefix in ("| Редагування учасника у веб-інтерфейсі", "| Деактивація учасника з сайту", "| Редагування відділу (назва, опис)"):
        replace_lines("TODO.md", prefix, None)
    replace_lines("TODO.md", "| Зміна пароля й пошти Голови, відновлення пароля",
                  "| Відновлення пароля електронною поштою | Зміна пароля й пошти Голови є на сторінці «Профіль», аварійне скидання командою `python -m app.cli set-password`. Листа з посиланням для відновлення немає (немає пошти-відправника) | середній |")
    replace_lines("TODO.md", "2. **Дрібні, але відчутні прогалини в адмініструванні:**",
                  "2. ~~Дрібні прогалини в адмініструванні~~ (зроблено: деактивація й редагування учасника, зміна пароля, редагування відділу).")
    append("DONE.md", "\n## 11. Додатково (адміністрування)\n\n"
           "- **Учасник:** редагування імені, прізвища, групи й дня народження та деактивація з сторінки «Команда» (лише Голова організації).\n"
           "- **Відділ:** редагування назви й опису.\n"
           "- **Голова організації:** зміна пошти й пароля в «Профілі» (потрібен чинний пароль, інші сесії завершуються, ліміт спроб); "
           "аварійне скидання `python -m app.cli set-password --email ...`.\n",
           "## 11. Додатково (адміністрування)")
    print("\nГотово. Далі: pytest tests --ignore=tests/integration, потім інтеграційні тести з PostgreSQL.")


if __name__ == "__main__":
    main()
