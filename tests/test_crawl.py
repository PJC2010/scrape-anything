"""M6 crawl tests: BFS, depth/scope/extension filters, robots, dedup."""

from __future__ import annotations

import pytest

from scrape_anything.crawl import (
    CrawlStats,
    RobotsGate,
    crawl,
    has_skippable_extension,
    in_scope,
    links_from_html,
    normalize_url,
)
from scrape_anything.engine.fetcher import FetchResult
from scrape_anything.models import ScrapedDoc

BODY = "<p>" + ("real content paragraph. " * 20) + "</p>"


def page(links: str, body: str = BODY) -> str:
    return f"<html><head><title>t</title></head><body><main>{body}</main>{links}</body></html>"


PAGES = {
    "https://example.com/": page(
        '<a href="/a/">A</a><a href="/b/">B</a>'
        '<a href="https://other.com/x">X</a><a href="/pic.png">P</a>'
    ),
    "https://example.com/a": page('<a href="/a/deep/">D</a><a href="/b/">B2</a>'),
    "https://example.com/a/deep": page(""),
    "https://example.com/b": page(""),
    "https://other.com/x": page(""),
    "https://example.com/dir": page('<a href="/dir/one/">1</a><a href="/other/">o</a>'),
    "https://example.com/dir/one": page(""),
    "https://example.com/other": page(""),
}


def make_result(url: str, html: str | None = None, status: int = 200, ctype: str = "text/html") -> FetchResult:
    return FetchResult(
        url=url,
        status=status,
        body=(html or "").encode(),
        headers={"content-type": ctype},
        final_url=url,
        elapsed=0.0,
    )


class FakeEngine:
    """Scripted fetch: dict url→html; missing urls 404. Records calls."""

    def __init__(self, pages: dict[str, str], robots: str | None = None):
        self.pages = pages
        self.robots = robots
        self.calls: list[str] = []

    def __call__(self, url: str) -> FetchResult:
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            if self.robots is None:
                return make_result(url, "User-agent: *\n", ctype="text/plain")
            return make_result(url, self.robots, ctype="text/plain")
        if url in self.pages:
            return make_result(url, self.pages[url])
        return make_result(url, "<html>nope</html>", status=404)


def extract(html: str, url: str, status: int) -> ScrapedDoc:
    return ScrapedDoc(url=url, host="example.com", title=url)


def test_normalize_url():
    assert normalize_url("https://Example.COM/a/#frag") == "https://example.com/a"
    assert normalize_url("https://example.com:443/a/") == "https://example.com/a"
    assert normalize_url("http://example.com:80/x") == "http://example.com/x"
    assert normalize_url("https://example.com:8443/x") == "https://example.com:8443/x"
    assert normalize_url("https://example.com/a?b=1") == "https://example.com/a?b=1"


def test_in_scope():
    assert in_scope("https://example.com/", "https://www.example.com/a", "host")
    assert not in_scope("https://example.com/", "https://other.com/a", "host")
    assert in_scope("https://example.com/dir/", "https://example.com/dir/x", "path")
    assert not in_scope("https://example.com/dir/", "https://example.com/other", "path")
    assert in_scope("https://example.com/", "https://anything.example/x", "any")


def test_extension_filter():
    assert has_skippable_extension("https://x.com/a/b.png")
    assert has_skippable_extension("https://x.com/report.pdf")
    assert not has_skippable_extension("https://x.com/about")
    assert not has_skippable_extension("https://x.com/v1.2/release")


def test_links_from_html_absolute():
    links = links_from_html('<a href="/a">a</a><a href="mailto:x@y">m</a><a href="#f">f</a>', "https://example.com/p/")
    assert links == ["https://example.com/a"]


def test_crawl_depth_zero_is_seed_only():
    eng = FakeEngine(PAGES)
    st = crawl("https://example.com/", eng, extract, depth=0)
    assert st.ok == 1 and st.visited == 1
    assert [c for c in eng.calls if not c.endswith("robots.txt")] == ["https://example.com/"]


def test_crawl_depth_one_respects_scope_and_extensions():
    eng = FakeEngine(PAGES)
    st = crawl("https://example.com/", eng, extract, depth=1, max_pages=10)
    assert st.ok == 3  # seed, /a/, /b/ — other.com out of scope, .png skipped
    assert "https://other.com/x" not in eng.calls
    assert not any(c.endswith(".png") for c in eng.calls)
    assert st.enqueued == 2


def test_crawl_depth_two():
    eng = FakeEngine(PAGES)
    st = crawl("https://example.com/", eng, extract, depth=2, max_pages=10)
    urls = {c for c in eng.calls if not c.endswith("robots.txt")}
    assert "https://example.com/a/deep" in urls
    assert st.ok == 4


def test_crawl_max_pages_caps():
    eng = FakeEngine(PAGES)
    st = crawl("https://example.com/", eng, extract, depth=3, max_pages=2)
    assert st.visited == 2
    assert len([c for c in eng.calls if not c.endswith("robots.txt")]) == 2


def test_crawl_scope_any():
    eng = FakeEngine(PAGES)
    st = crawl("https://example.com/", eng, extract, depth=1, scope="any", max_pages=10)
    assert "https://other.com/x" in [c for c in eng.calls if not c.endswith("robots.txt")]


def test_crawl_scope_path():
    eng = FakeEngine(PAGES)
    st = crawl("https://example.com/dir/", eng, extract, depth=2, scope="path", max_pages=10)
    real = [c for c in eng.calls if not c.endswith("robots.txt")]
    assert "https://example.com/dir/one" in real
    assert "https://example.com/other" not in real


def test_crawl_robots_disallow():
    eng = FakeEngine(PAGES, robots="User-agent: *\nDisallow: /b\n")
    st = crawl("https://example.com/", eng, extract, depth=1, max_pages=10)
    assert "https://example.com/b/" not in eng.calls
    assert st.robots_skipped == 1
    assert st.ok == 2  # seed + /a/


def test_crawl_robots_unreachable_allows():
    class NoRobots(FakeEngine):
        def __call__(self, url):
            if url.endswith("/robots.txt"):
                return make_result(url, "gone", status=404, ctype="text/plain")
            return super().__call__(url)

    eng = NoRobots(PAGES)
    st = crawl("https://example.com/", eng, extract, depth=1, max_pages=10)
    assert st.robots_skipped == 0
    assert st.ok == 3


def test_crawl_no_robots_flag_skips_gate():
    eng = FakeEngine(PAGES, robots="User-agent: *\nDisallow: /\n")
    st = crawl("https://example.com/", eng, extract, depth=0, robots=False)
    assert st.ok == 1
    assert not any(c.endswith("robots.txt") for c in eng.calls)


def test_crawl_fetch_error_counts_and_continues():
    class Flaky(FakeEngine):
        def __call__(self, url):
            if url == "https://example.com/b":
                raise RuntimeError("boom")
            return super().__call__(url)

    eng = Flaky(PAGES)
    st = crawl("https://example.com/", eng, extract, depth=1, max_pages=10)
    assert st.failed == 1
    assert st.ok == 2
    assert any("boom" in e for e in st.errors)


def test_crawl_on_page_streaming():
    eng = FakeEngine(PAGES)
    seen = []
    crawl("https://example.com/", eng, extract, on_page=lambda d, r: seen.append(d.url), depth=1, max_pages=10)
    assert len(seen) == 3


def test_robots_gate_caches_per_host():
    eng = FakeEngine(PAGES, robots="User-agent: *\nDisallow: /b\n")
    gate = RobotsGate(eng)
    assert gate.allowed("https://example.com/a")
    assert not gate.allowed("https://example.com/b")
    assert sum(1 for c in eng.calls if c.endswith("robots.txt")) == 1