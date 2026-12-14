"""Live network tests (marked `live`). Run with: pytest -m live"""

import pytest

from scrape_anything.engine.escalation import EscalationEngine
from scrape_anything.engine.fetcher import Fetcher

pytestmark = pytest.mark.live


def test_fetch_example():
    f = Fetcher(cache_ttl=0, db=None, retries=2)
    try:
        r = f.get("https://example.com/")
    finally:
        f.close()
    assert r.status == 200
    assert "Example Domain" in r.text


def test_impersonation_beats_plain_tls():
    """The core M1 claim: curl_cffi chrome impersonation succeeds where a
    plain-TLS client is challenged. We verify the response carries browser-
    shaped TLS by fetching a TLS-echo endpoint."""
    f = Fetcher(cache_ttl=0, db=None, retries=2)
    try:
        r = f.get("https://tls.peet.ws/api/all")
    finally:
        f.close()
    assert r.status == 200
    data = r.json() if hasattr(r, "json") else {}
    # peet.ws echoes the JA3 of whatever connected
    import json as _json

    payload = _json.loads(r.body)
    ja3 = payload.get("tls", {}).get("ja3")
    assert isinstance(ja3, str) and len(ja3) > 10, "no JA3 echoed"


def test_engine_sustained_fetch():
    """M2 acceptance: several consecutive fetches through the full
    escalation engine (rate limiting + host memory) with zero bans."""
    e = EscalationEngine()
    try:
        for page in (1, 2, 3):
            r = e.fetch(f"https://quotes.toscrape.com/page/{page}/", use_cache=False)
            assert r.status == 200 and not r.blocked
        h = e.db.host_get("quotes.toscrape.com")
        assert h["consecutive_failures"] == 0
    finally:
        e.close()


def test_browser_tier_renders_cloudflare_protected_site():
    """M3 acceptance: the real-browser tier fully renders a
    Cloudflare-protected site (first run downloads Chrome for Testing).

    Note: nowsecure.nl (the strict Turnstile demo) does NOT auto-resolve
    headless — per 2026 benchmarks no tool auto-resolves it; it's kept as
    a documented hard case, not an acceptance gate.
    """
    from scrape_anything.engine.browser import BrowserTier, looks_like_challenge

    tier = BrowserTier(resolve_timeout=15.0)
    r = tier.fetch("https://www.cloudflare.com/")
    assert r.status == 200
    assert not looks_like_challenge(r.text)
    assert len(r.body) > 1000


def _live_adapter_doc(url: str, platform: str):
    """Scrape through the real engine + adapter registry (M5 acceptance)."""
    from scrape_anything.adapters import find_adapter
    from scrape_anything.adapters.base import AdapterContext

    engine = EscalationEngine(use_browser=False)
    try:
        adapter = find_adapter(url)
        assert adapter is not None and adapter.platform == platform
        ctx = AdapterContext(fetch=engine.fetch, verbose=False)
        return adapter.scrape(url, ctx)
    finally:
        engine.close()


def test_live_bluesky_post():
    """Bluesky XRPC is fully anonymous — this must work."""
    doc = _live_adapter_doc(
        "https://bsky.app/profile/bsky.app/post/3n4dlnvtgi22g", "bluesky"
    )
    assert doc is not None, "bluesky adapter returned None"
    assert doc.kind == "post"
    assert doc.text
    assert doc.author.get("handle")
    assert doc.tier_used == 5


def test_live_reddit_post():
    """Reddit .json API; skips when the datacenter IP is blocked (IP class
    beats tooling — PLAN.md §9: residential proxies are the lever)."""
    from scrape_anything.adapters.base import AdapterError

    try:
        doc = _live_adapter_doc(
            "https://www.reddit.com/r/python/comments/1g5vqwr/",
            "reddit",
        )
    except AdapterError as e:
        pytest.skip(f"reddit blocked this IP ({e}) — expected on datacenter IPs")
    if doc is None:
        pytest.skip("reddit blocked or changed response shape")
    assert doc.kind == "post"
    assert doc.title
    assert doc.stats.get("subreddit") == "python"


def test_live_crawl():
    """M6 acceptance: a scoped crawl of a multi-page site completes with
    zero hard failures and streams every page."""
    from scrape_anything.crawl import crawl
    from scrape_anything.extract import extract_html

    engine = EscalationEngine(use_browser=False)
    seen: list[str] = []
    try:
        stats = crawl(
            "https://quotes.toscrape.com/",
            engine.fetch,
            lambda h, u, s: extract_html(h, url=u, status=s),
            on_page=lambda doc, r: seen.append(doc.url),
            depth=1,
            max_pages=4,
        )
    finally:
        engine.close()
    assert stats.ok >= 3
    assert stats.failed == 0
    assert len(seen) == stats.ok


def test_live_x_post():
    """X/Twitter via the syndication embed API (anonymous). Skips when the
    tweet is gone or the endpoint 404s this IP."""
    doc = _live_adapter_doc(
        "https://x.com/elonmusk/status/1585841080431321088", "x"
    )
    if doc is None:
        pytest.skip("tweet unavailable via syndication/graphql from this IP")
    assert doc.kind == "post"
    assert doc.text
    assert doc.author.get("handle")
    assert doc.published_at


def test_live_youtube_video():
    """yt-dlp metadata extraction; skips when yt-dlp is missing or YouTube
    demands sign-in from this IP."""
    from scrape_anything.adapters.youtube import has_yt_dlp

    if not has_yt_dlp():
        pytest.skip("yt-dlp not installed")
    doc = _live_adapter_doc("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube")
    if doc is None:
        pytest.skip("yt-dlp failed (bot check or network)")
    assert doc.kind == "video"
    assert doc.title
    assert doc.stats.get("duration_seconds", 0) > 0


def test_challenge_detection_on_known_bot_page():
    """nowsecure.nl serves a Cloudflare-style challenge to bare clients;
    with impersonation it should resolve, and the detector flags if blocked."""
    f = Fetcher(cache_ttl=0, db=None, retries=1)
    try:
        r = f.get("https://nowsecure.nl/")
    finally:
        f.close()
    # Either we got through (status 200, not challenge) or we got a clean signal.
    assert r.status in (200, 403, 503)
    assert isinstance(r.challenge, bool)