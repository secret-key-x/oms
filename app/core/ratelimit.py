import time
from collections import defaultdict, deque


class RateLimiter:
    """Ковзне вікно в пам'яті процесу. Для кількох процесів потрібен Redis (Етап 5)."""

    def __init__(self, limit: int, window_seconds: float):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        q = self._hits[key]
        while q and now - q[0] >= self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        if len(self._hits) > 10_000:  # проста межа пам'яті
            for k in [k for k, v in self._hits.items() if not v][:5_000]:
                self._hits.pop(k, None)
        return True
