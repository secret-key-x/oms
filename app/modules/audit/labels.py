"""Людські підписи подій журналу. Тест перевіряє, що кожна дія в коді має підпис."""
ACTION_LABELS = {
    "member.created": "Додано учасника", "member.updated": "Змінено дані учасника", "member.deactivated": "Учасника деактивовано",
    "member.reactivated": "Учасника відновлено", "member.department_set": "Призначено відділ учаснику",
    "member.department_moved": "Учасника переведено", "member.department_removed": "Учасника виведено з відділу",
    "member.telegram_forced": "Telegram ID вказано вручну", "member.telegram_unlinked": "Прив'язку Telegram скасовано",
    "department.created": "Створено відділ", "department.deleted": "Видалено відділ",
    "department.head_set": "Призначено голову відділу", "department.head_cleared": "Знято голову відділу",
    "task.created": "Створено завдання", "task.updated": "Змінено завдання", "task.assignee_added": "Призначено виконавця",
    "task.assignee_removed": "Знято виконавця", "task.accept": "Завдання прийнято", "task.decline": "Завдання відхилено",
    "task.start": "Завдання розпочато", "task.need_help": "Потрібна допомога", "task.resume": "Роботу продовжено",
    "task.submit": "Здано на перевірку", "task.approve": "Результат підтверджено", "task.reject": "Повернуто на доопрацювання",
    "task.cancel": "Завдання скасовано", "task.reopen": "Завдання відкрито знову",
    "api_key.created": "Створено API-ключ", "api_key.revoked": "Відкликано API-ключ",
    "webhook.created": "Додано вихідний webhook", "webhook.toggled": "Змінено стан webhook",
    "webhook.deleted": "Видалено webhook", "webhook.ping": "Тест webhook", "webhook.delivery_retried": "Повторено доставку webhook",
    "inbound.created": "Додано вхідний webhook", "inbound.toggled": "Змінено стан вхідного webhook",
    "inbound.deleted": "Видалено вхідний webhook", "inbound.rotated": "Змінено адресу вхідного webhook",
    "inbound.rule_added": "Додано правило вхідного webhook", "inbound.rule_removed": "Видалено правило вхідного webhook",
    "inbound.event_retried": "Повторено обробку вхідної події",
    "project.created": "Створено проєкт", "project.updated": "Змінено проєкт", "project.completed": "Проєкт завершено",
    "project.reopened": "Проєкт відновлено", "project.archived": "Проєкт архівовано", "project.unarchived": "Проєкт повернуто з архіву",
    "project.deleted": "Проєкт видалено", "project.lead_changed": "Змінено керівника проєкту", "task.project_changed": "Завдання перенесено в інший проєкт",
    "task.attachment_added": "Додано файл до завдання", "task.attachment_removed": "Видалено файл із завдання",
    "meeting.created": "Створено опитування часу", "meeting.closed": "Опитування часу закрито",
    "meeting.reopened": "Опитування часу відкрито знову", "meeting.finalized": "Обрано час за опитуванням",
    "meeting.deleted": "Опитування часу видалено",
    "announcement.sent": "Надіслано оголошення", "organization.settings_updated": "Змінено налаштування організації",
    "department.updated": "Змінено відділ", "user.account_updated": "Змінено пошту чи пароль Голови",
# >>> reminders-flex:label
    "task.reminders_changed": "Змінено нагадування завдання",
# <<< reminders-flex:label
# >>> dept-assignee:label
    "task.delegated": "Відділ призначено відповідальним за завдання",
    "task.delegation_removed": "Відділ знято із завдання",
# <<< dept-assignee:label
}

CATEGORIES = {
    "all": ("Усе", None),
    "people": ("Люди", ("member.", "department.")),
    "tasks": ("Завдання та проєкти", ("task.", "project.")),
    "integrations": ("Інтеграції та ключі", ("webhook.", "inbound.", "api_key.")),
    "other": ("Оголошення та налаштування", ("announcement.", "organization.", "meeting.")),
}


def label(action: str) -> str:
    return ACTION_LABELS.get(action, action)


def summarize(action: str, diff: dict | None, limit: int = 160) -> str:
    """Коротке пояснення зі збереженого diff: що саме змінилося."""
    diff = diff or {}
    parts: list[str] = []
    if action in ("member.updated", "task.updated"):
        parts.append("поля: " + ", ".join(sorted(k for k in diff)))
    for key in ("title", "name", "url", "recipients"):
        if key in diff and diff[key] not in (None, ""):
            parts.append(f"{key}: {diff[key]}")
    if diff.get("from") and diff.get("to") and diff["from"] != diff["to"]:
        parts.append(f"{diff['from']} → {diff['to']}")
    if diff.get("note"):
        parts.append(f"примітка: {diff['note']}")
    text = "; ".join(str(p) for p in parts)
    return text if len(text) <= limit else text[: limit - 1] + "…"
