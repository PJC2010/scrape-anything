from scrape_anything.engine.ratelimit import DomainBudget, RateLimiter


def test_budget_backoff_on_failure():
    b = DomainBudget(delay=1.0, min_delay=0.1, max_delay=30.0)
    b.record_failure()
    assert b.delay == 2.0
    b.record_failure()
    assert b.delay == 4.0


def test_budget_eases_on_success():
    b = DomainBudget(delay=8.0, min_delay=0.1, max_delay=30.0)
    b.record_success()
    assert b.delay < 8.0
    assert b.delay > 0.1


def test_budget_clamps():
    b = DomainBudget(delay=29.0, min_delay=0.1, max_delay=30.0)
    b.record_failure()
    assert b.delay == 30.0
    b2 = DomainBudget(delay=0.15, min_delay=0.1, max_delay=30.0)
    b2.record_success()
    assert b2.delay >= 0.1


def test_jitter_within_band():
    b = DomainBudget(delay=2.0, min_delay=0.1, max_delay=30.0)
    for _ in range(50):
        j = b.jitter()
        assert 2.0 * 0.75 <= j <= 2.0 * 1.25


def test_limiter_waits_with_fake_sleep():
    rl = RateLimiter(start_delay=1.0, min_delay=0.1, max_delay=30.0)
    slept: list[float] = []
    d1 = rl.wait("example.com", sleep=slept.append)  # first request: no wait
    assert d1 == 0.0
    d2 = rl.wait("example.com", sleep=slept.append)  # second: waits ~delay
    assert d2 > 0
    assert slept and slept[-1] > 0


def test_limiter_records():
    rl = RateLimiter(start_delay=1.0)
    rl.record("h", ok=False, challenged=True)
    assert rl.budget("h").delay == 2.0
    for _ in range(12):
        rl.record("h", ok=True)
    assert rl.budget("h").delay < 1.0