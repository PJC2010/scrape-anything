"""Unit tests for the Facebook Marketplace adapter (no network)."""

from __future__ import annotations

from scrape_anything.adapters.facebook_marketplace import (
    ADAPTER,
    parse_marketplace_html,
)
from scrape_anything.adapters.base import AdapterContext, AdapterError
from scrape_anything.engine.fetcher import FetchResult

FIXTURE_HTML = """
<html><body>
<div>
  <a href="/marketplace/item/111111111111111/" role="link">
    <span>MSI GeForce RTX 4060 Ti 16GB Ventus 2X</span>
  </a>
  <span>"title":"MSI GeForce RTX 4060 Ti 16GB Ventus 2X"</span>
  <div><span>$439.00</span></div>
</div>
<div>
  <a href="/marketplace/item/222222222222222/">Certified Refurbished RX 7900 XTX 24GB</a>
  <span>"title":"Certified Refurbished RX 7900 XTX \\u2014 like new"</span>
  <div><span>$749</span></div>
</div>
<div>
  <!-- item anchor with no price nearby: must be skipped -->
  <a href="/marketplace/item/333333333333333/">Gaming PC bundle</a>
</div>
</body></html>
"""


def _fake_ctx(html: str, status: int = 200) -> AdapterContext:
    def fetch(url, headers=None, **kwargs):
        assert headers and "Cookie" in headers
        return FetchResult(
            url=url,
            status=status,
            body=html.encode(),
            headers={"content-type": "text/html; charset=utf-8"},
            final_url=url,
            elapsed=0.1,
        )

    return AdapterContext(fetch=fetch)


def test_matches_marketplace_urls():
    assert ADAPTER.matches("https://www.facebook.com/marketplace/category/computers?searchQuery=RTX+4090")
    assert ADAPTER.matches("https://m.facebook.com/marketplace/item/123/")
    assert not ADAPTER.matches("https://www.facebook.com/some/other/page")
    assert not ADAPTER.matches("https://example.com/marketplace/x")


def test_parse_pairs_titles_and_prices_and_skips_incomplete():
    listings = parse_marketplace_html(FIXTURE_HTML)
    assert len(listings) == 2
    first, second = listings
    assert first["id"] == "111111111111111"
    assert first["title"] == "MSI GeForce RTX 4060 Ti 16GB Ventus 2X"
    assert first["price"] == "$439.00"
    assert second["id"] == "222222222222222"
    assert "\\u2014" in second["title"] or "\u2014" in second["title"]
    assert second["price"] == "$749"
    # The anchor without a nearby price is skipped, not guessed.
    assert all(l["id"] != "333333333333333" for l in listings)


def test_scrape_returns_listing_doc(monkeypatch):
    monkeypatch.setenv("SCRAPE_FB_COOKIES", "datr=x; sb=y")
    doc = ADAPTER.scrape(
        "https://www.facebook.com/marketplace/category/computers?searchQuery=GPU",
        _fake_ctx(FIXTURE_HTML),
    )
    assert doc is not None
    assert doc.kind == "listing"
    assert doc.extra["listings"][0]["id"] == "111111111111111"
    assert len(doc.links) == 2


def test_scrape_falls_back_on_login_wall(monkeypatch):
    monkeypatch.setenv("SCRAPE_FB_COOKIES", "datr=x")
    login_wall = "<html><title>Log in to Facebook</title></html>"
    doc = ADAPTER.scrape(
        "https://www.facebook.com/marketplace/category/computers",
        _fake_ctx(login_wall),
    )
    assert doc is None  # generic pipeline takes over


def test_scrape_raises_on_http_error(monkeypatch):
    monkeypatch.setenv("SCRAPE_FB_COOKIES", "datr=x")
    try:
        ADAPTER.scrape(
            "https://www.facebook.com/marketplace/category/computers",
            _fake_ctx("<html></html>", status=500),
        )
        raised = False
    except AdapterError:
        raised = True
    assert raised
