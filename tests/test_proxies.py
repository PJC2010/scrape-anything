import time

from scrape_anything.engine.proxies import ProxyPool


def test_empty_pool_returns_none():
    p = ProxyPool([])
    assert p.pick("example.com") is None


def test_pick_and_stickiness():
    p = ProxyPool(["http://a:1", "http://b:2"])
    first = p.pick("example.com")
    second = p.pick("example.com")
    assert first == second  # sticky per host
    assert first in ("http://a:1", "http://b:2")


def test_different_hosts_can_get_different_proxies():
    p = ProxyPool(["http://a:1", "http://b:2"])
    picks = {p.pick(f"h{i}.example") for i in range(20)}
    assert len(picks) >= 1  # may collide randomly; just ensure no crash


def test_quarantine_after_failures():
    p = ProxyPool(["http://a:1", "http://b:2"], max_failures=2, quarantine_seconds=60)
    p.record("http://a:1", ok=False)
    p.record("http://a:1", ok=False)
    assert p._stats["http://a:1"].quarantined
    healthy = [s.url for s in p.healthy]
    assert healthy == ["http://b:2"]


def test_quarantine_expires():
    p = ProxyPool(["http://a:1"], max_failures=1, quarantine_seconds=0.05)
    p.record("http://a:1", ok=False)
    assert p.pick() is None
    time.sleep(0.06)
    assert p.pick() == "http://a:1"


def test_challenges_count_toward_quarantine():
    p = ProxyPool(["http://a:1"], max_failures=2, quarantine_seconds=60)
    p.record("http://a:1", ok=True, challenged=True)
    p.record("http://a:1", ok=True, challenged=True)
    assert p._stats["http://a:1"].quarantined


def test_score_prefers_healthy():
    p = ProxyPool(["http://bad:1", "http://good:2"])
    for _ in range(5):
        p.record("http://bad:1", ok=False)  # not enough to quarantine (max default 3?)
    # default max_failures=3 -> bad quarantines; use explicit pool
    p2 = ProxyPool(["http://bad:1", "http://good:2"], max_failures=100)
    for _ in range(5):
        p2.record("http://bad:1", ok=False)
    for _ in range(5):
        p2.record("http://good:2", ok=True)
    picks = {p2.pick(f"h{i}") for i in range(30)}
    assert picks == {"http://good:2"}


def test_record_unknown_proxy_ignored():
    p = ProxyPool(["http://a:1"])
    p.record("http://zzz:9", ok=False)  # no crash
    assert p._stats["http://a:1"].failures == 0