from app.core.ratelimit import RateLimiter


def test_limit_and_window():
    rl = RateLimiter(limit=3, window_seconds=10)
    assert [rl.allow("k", now=t) for t in (0, 1, 2)] == [True, True, True]
    assert rl.allow("k", now=3) is False
    assert rl.allow("other", now=3) is True
    assert rl.allow("k", now=10.5) is True  # перше потрапляння вийшло з вікна
