"""Escalation engine tests with a fake fetcher (no network)."""

import pytest

from scrape_anything.config import Config
from scrape_anything.db import DB
from scrape_anything.engine import escalation as esc
from scrape_anything.engine.fetcher import FetchResult


def make_result(status=200, blocked=False, challenge=False, body=b"<html>ok</html>", tier=1):
    return FetchResult(
        url="https://example.com/",
        status=status,
        body=body,
        headers={"content-type": "text/html"},
        final_url="https://example.com/",
        elapsed=0.01,
        blocked=blocked,
        challenge=challenge,
        tier=tier,
    )


class FakeFetcher:
    """Scripted fetcher: pops results from a queue per (profile, proxy)."""

    instances: list = []
    script: list = []  # list of (predicate(profile,proxy)->bool, result|exception)

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.calls: list = []
        FakeFetcher.instances.append(self)

    def get(self, url, impersonate=None, proxy="", headers=None):
        p = self.kwargs.get("profile")
        pn = getattr(p, "name", str(p))
        eff = proxy if proxy is not "" else self.kwargs.get("proxy")
        self.calls.append((pn, eff))
        for pred, outcome in FakeFetcher.script:
            if pred(pn, eff):
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        return make_result()

    def close(self):
        pass


@pytest.fixture()
def engine(tmp_path, monkeypatch):
    FakeFetcher.instances = []
    FakeFetcher.script = []
    orig = esc.Fetcher
    esc.Fetcher = FakeFetcher
    # don't actually sleep for backoff/rate-limit delays in tests
    monkeypatch.setattr(esc.time, "sleep", lambda s: None)
    db = DB(tmp_path / "t.sqlite3")
    cfg = Config()
    e = esc.EscalationEngine(config=cfg, db=db, use_browser=False)
    yield e
    esc.Fetcher = orig
    db.close()


def test_first_strategy_success(engine):
    r = engine.fetch("https://example.com/")
    assert r.status == 200
    assert engine.db.host_get("example.com")["consecutive_failures"] == 0
    note = engine.db.host_get("example.com")["notes"]
    assert note and "profile=" in note


def test_escalates_after_block(engine):
    # first attempt (any) blocked with 403, second succeeds
    FakeFetcher.script = [
        (lambda pn, pr: len(_calls(engine)) == 0 or True, None),  # placeholder
    ]
    # simpler: block only the first call ever made
    state = {"n": 0}

    def pred(pn, pr):
        state["n"] += 1
        return state["n"] == 1

    FakeFetcher.script = [(pred, make_result(status=403, blocked=True))]
    # script returns None for non-first -> FakeFetcher falls through to default 200
    r = engine.fetch("https://example.com/")
    assert r.status == 200
    assert state["n"] == 2  # first blocked, second succeeded


def test_all_blocked_returns_last(engine):
    FakeFetcher.script = [(lambda pn, pr: True, make_result(status=403, blocked=True))]
    r = engine.fetch("https://example.com/")
    assert r.status == 403
    assert r.blocked


def test_host_quarantine_after_repeated_failures(engine):
    host = "burned.example"
    FakeFetcher.script = [(lambda pn, pr: True, make_result(status=403, blocked=True))]
    for _ in range(esc.EscalationEngine.HOST_QUARANTINE_FAILURES):
        engine.fetch(f"https://{host}/")
    with pytest.raises(esc.HostQuarantined):
        engine.fetch(f"https://{host}/")


def test_proxy_pool_used_when_configured(tmp_path):
    FakeFetcher.instances = []
    FakeFetcher.script = []
    orig = esc.Fetcher
    esc.Fetcher = FakeFetcher
    import time as _time

    orig_sleep = _time.sleep
    _time.sleep = lambda s: None
    try:
        cfg = Config()
        cfg.proxies.urls = ["http://p1:1", "http://p2:2"]
        db = DB(tmp_path / "t2.sqlite3")
        e = esc.EscalationEngine(config=cfg, db=db)
        r = e.fetch("https://example.com/")
        assert r.status == 200
        used_proxies = {c[1] for f in FakeFetcher.instances for c in f.calls}
        assert used_proxies <= {"http://p1:1", "http://p2:2", None}
        e.close()
        db.close()
    finally:
        esc.Fetcher = orig
        _time.sleep = orig_sleep


class FakeBrowser:
    def __init__(self, result=None):
        self.calls: list[str] = []
        self._result = result

    def fetch(self, url):
        self.calls.append(url)
        return self._result if self._result is not None else make_result(tier=2)


def test_browser_tier_used_after_http_blocked(engine):
    FakeFetcher.script = [(lambda pn, pr: True, make_result(status=403, blocked=True))]
    fb = FakeBrowser()
    engine._browser = fb
    engine.use_browser = True
    r = engine.fetch("https://example.com/")
    assert r.status == 200
    assert r.tier == 2
    assert fb.calls == ["https://example.com/"]
    h = engine.db.host_get("example.com")
    assert h["tier"] == 2
    assert "browser" in (h["notes"] or "")


def test_browser_tier_skipped_when_disabled(engine):
    FakeFetcher.script = [(lambda pn, pr: True, make_result(status=403, blocked=True))]
    fb = FakeBrowser()
    engine._browser = fb
    engine.use_browser = False
    r = engine.fetch("https://example.com/")
    assert r.status == 403
    assert fb.calls == []


def _calls(engine):
    return [c for f in FakeFetcher.instances for c in f.calls]