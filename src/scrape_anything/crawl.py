"""Depth-limited, URL-scoped crawling (M6, PLAN §8).

BFS crawl from a seed URL with:
  - depth limit and max-page cap
  - scope filtering: "host" (same registrable host, www-insensitive),
    "path" (under the seed's directory) or "any"
  - asset/extension filtering (images, PDFs, archives, media, code…)
  - robots.txt respect (per-host, fetched once; failures = allow)
  - URL normalization + visited dedup

Fetch and extraction are injected callables, so the crawl runs on the
EscalationEngine (proxies, impersonation, cache) and stays unit-testable
with a fake fetch.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Iterator
from urllib.parse import urljoin, urldefrag, urlparse
from urllib.robotparser import RobotFileParser

from selectolax.lexbor import LexborHTMLParser

SKIP_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".svg", ".ico", ".bmp",
    ".pdf", ".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".mp3", ".mp4", ".m4a", ".m4v", ".avi", ".mov", ".wmv", ".webm", ".mkv", ".flac", ".ogg", ".wav",
    ".css", ".js", ".mjs", ".map", ".json", ".xml", ".rss", ".atom",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".exe", ".dmg", ".iso", ".deb", ".rpm", ".apk",
    ".csv", ".tsv",
}

_SCHEME_RE = re.compile(r"^https?$", re.IGNORECASE)


@dataclass
class CrawlStats:
    seed: str
    visited: int = 0
    ok: int = 0
    failed: int = 0
    robots_skipped: int = 0
    enqueued: int = 0
    errors: list[str] = field(default_factory=list)


def normalize_url(url: str) -> str:
    """Fragment-free, case-normalized, default-port-free URL."""
    url, _ = urldefrag(url)
    p = urlparse(url)
    if not _SCHEME_RE.match(p.scheme or ""):
        return url
    host = (p.hostname or "").lower()
    port = p.port  # None for default ports
    netloc = host if port in (None, 443 if p.scheme == "https" else 80) else f"{host}:{port}"
    path = p.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query = f"?{p.query}" if p.query else ""
    return f"{p.scheme.lower()}://{netloc}{path}{query}"


def _host_key(netloc: str) -> str:
    host = (netloc or "").lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def in_scope(seed: str, url: str, scope: str = "host") -> bool:
    if scope == "any":
        return True
    s, u = urlparse(seed), urlparse(url)
    if not _SCHEME_RE.match(u.scheme or ""):
        return False
    if scope == "host":
        return _host_key(s.netloc) == _host_key(u.netloc)
    if scope == "path":
        seed_path = s.path or "/"
        base = seed_path.rsplit("/", 1)[0] or "/"
        if base == "/" or not seed_path.endswith("/"):
            # seed is a file or root: scope to its directory
            base = seed_path.rsplit("/", 1)[0] or "/"
        return (u.path or "/").startswith(base)
    return False


def has_skippable_extension(url: str) -> bool:
    path = urlparse(url).path.lower()
    dot = path.rfind(".")
    return dot > 0 and path[dot:] in SKIP_EXTENSIONS


def links_from_html(html: str, base_url: str) -> list[str]:
    """Absolute <a href> links from HTML."""
    out: list[str] = []
    try:
        parser = LexborHTMLParser(html)
        for a in parser.css("a[href]"):
            href = (a.attributes.get("href") or "").strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            absolute = urljoin(base_url, href)
            if _SCHEME_RE.match(urlparse(absolute).scheme or ""):
                out.append(absolute)
    except Exception:  # noqa: BLE001
        pass
    return out


class RobotsGate:
    """Per-host robots.txt cache. Fetch errors and 404s → allow everything."""

    def __init__(self, fetch: Callable[[str], object]):
        self._fetch = fetch
        self._cache: dict[str, RobotFileParser] = {}

    def allowed(self, url: str, user_agent: str = "*") -> bool:
        p = urlparse(url)
        host = _host_key(p.netloc)
        if not host:
            return True
        if host not in self._cache:
            rp = RobotFileParser()
            try:
                robots_url = f"{p.scheme}://{p.netloc}/robots.txt"
                resp = self._fetch(robots_url)
                body = getattr(resp, "text", "") or ""
                status = getattr(resp, "status", 200)
                if 200 <= status < 300 and "text/html" not in (
                    getattr(resp, "content_type", "") or ""
                ):
                    rp.parse(body.splitlines())
                else:
                    rp.parse([])  # allow-all
            except Exception:  # noqa: BLE001 — robots unreachable → allow
                rp.parse([])
            self._cache[host] = rp
        try:
            return self._cache[host].can_fetch(user_agent, url)
        except Exception:  # noqa: BLE001
            return True


def crawl(
    seed: str,
    fetch: Callable[[str], object],
    extract: Callable[[str, str, int], object],
    on_page: Callable[[object, object], None] | None = None,
    max_pages: int = 25,
    depth: int = 1,
    scope: str = "host",
    robots: bool = True,
    stats: CrawlStats | None = None,
) -> CrawlStats:
    """BFS crawl. `fetch(url) -> FetchResult`, `extract(html, url, status) -> doc`.

    `on_page(doc, result)` is called for every successfully extracted page
    (before following its links), so callers can stream output.
    """
    st = stats or CrawlStats(seed=seed)
    gate = RobotsGate(fetch) if robots else None

    seed_norm = normalize_url(seed)
    queue: deque[tuple[str, int]] = deque([(seed_norm, 0)])
    seen: set[str] = {seed_norm}

    while queue and st.visited < max_pages:
        url, d = queue.popleft()
        if gate is not None and not gate.allowed(url):
            st.robots_skipped += 1
            continue
        try:
            result = fetch(url)
        except Exception as e:  # noqa: BLE001 — one bad page must not kill the crawl
            st.failed += 1
            st.errors.append(f"{url}: {e}")
            continue
        status = getattr(result, "status", 0)
        body = getattr(result, "text", "") or ""
        ctype = getattr(result, "content_type", "") or ""
        final_url = getattr(result, "final_url", None) or url
        if not (200 <= status < 300) or ("html" not in ctype and ctype):
            st.failed += 1
            st.errors.append(f"{url}: HTTP {status} {ctype}".strip())
            continue
        st.visited += 1

        doc = extract(body, final_url, status)
        if on_page is not None:
            on_page(doc, result)
        st.ok += 1

        if d >= depth:
            continue
        for link in links_from_html(body, final_url):
            n = normalize_url(link)
            if n in seen or has_skippable_extension(n) or not in_scope(seed, n, scope):
                continue
            seen.add(n)
            st.enqueued += 1
            queue.append((n, d + 1))

    return st