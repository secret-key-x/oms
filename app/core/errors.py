from app.core.i18n import ERRORS


class DomainError(Exception):
    """Очікувана бізнес-помилка. code має відповідати ключу в i18n.ERRORS; detail уточнює повідомлення."""

    def __init__(self, code: str, status: int = 400, detail: str | None = None):
        self.code = code
        self.status = status
        self.message = detail or ERRORS.get(code, ERRORS["unknown"])
        super().__init__(code)
