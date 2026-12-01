"""Рішення після спроби доставки: успіх, повтор із затримкою чи остаточна помилка."""
BACKOFF_SECONDS = (30, 120, 600, 1800, 7200, 21600, 43200)  # затримка після невдалої спроби №1..7
MAX_ATTEMPTS = len(BACKOFF_SECONDS) + 1
RETRYABLE_4XX = {408, 425, 429}


def next_delay(attempt: int) -> int | None:
    return BACKOFF_SECONDS[attempt - 1] if 1 <= attempt <= len(BACKOFF_SECONDS) else None


def decide_outcome(attempt: int, status_code: int | None) -> tuple[str, int | None]:
    """attempt: скільки спроб уже зроблено, включно з цією. Повертає (статус, затримка до наступної спроби)."""
    if status_code is not None and 200 <= status_code < 300:
        return "delivered", None
    if status_code is not None and 400 <= status_code < 500 and status_code not in RETRYABLE_4XX:
        return "failed", None  # бот відповів помилкою клієнта: повторювати марно
    delay = next_delay(attempt)
    return ("pending", delay) if delay is not None else ("failed", None)
