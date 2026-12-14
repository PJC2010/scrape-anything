"""Adapter interface + shared helpers (M5).

An adapter is a site-native extractor: it knows how to talk to a platform's
internal or public API (Reddit .json, Bluesky XRPC, yt-dlp, GraphQL…) and
normalize the response into the shared `ScrapedDoc` schema.

Contract:
  - `matches(url)` decides whether this adapter owns the URL.
  - `scrape(url, ctx, limit)` returns a normalized `ScrapedDoc`, or None to
    fall back to the generic HTML pipeline (the CLI does this automatically).
  - Adapters must NOT do their own HTTP: they fetch through `ctx.fetch`,
    which is the EscalationEngine — so adapters inherit proxies, TLS
    impersonation, caching, rate limiting and host memory for free.

Per PLAN.md §5, adapters are "native-first, fallback-second": when an
adapter's primary endpoint breaks, it may try a secondary one and return
None if everything fails, letting the generic pipeline take over.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlparse

from ..engine.fetcher import FetchResult
from ..models import ScrapedDoc

# Tier number for site-native API adapters (PLAN.md §1 ladder: T5).
ADAPTER_TIER = 5


class AdapterError(Exception):
    """Raised by adapters when their primary path fails and there is no
    sensible fallback. The CLI catches it and falls back to generic."""


@dataclass
class AdapterContext:
    """What an adapter needs to fetch: the escalation engine's ban-evading
    `fetch(url) -> FetchResult`, plus logging."""

    fetch: Callable[..., FetchResult]
    verbose: bool = False
    timeout: float = field(default=20.0, repr=False)

    def log(self, msg: str) -> None:
        if self.verbose:
            from rich.console import Console

            Console(stderr=True).print(f"[dim]adapter: {msg}[/dim]")

    def get(self, url: str, headers: dict | None = None, **kwargs: Any) -> FetchResult:
        result = self.fetch(url, headers=headers, **kwargs)
        if result.status >= 400:
            raise AdapterError(f"HTTP {result.status} for {url}")
        return result

    def get_json(self, url: str, headers: dict | None = None, **kwargs: Any) -> Any:
        result = self.get(url, headers=headers, **kwargs)
        return _parse_json(result, url)

    def post_json(self, url: str, payload: dict | None = None, headers: dict | None = None) -> Any:
        """POST JSON through the same impersonated HTTP stack (curl_cffi).

        The escalation ladder's `fetch` is GET-only; a handful of platform
        APIs (e.g. X guest-token activation) need POST. This uses a plain
        curl_cffi session with the same Chrome impersonation — no proxies,
        no cache — which is fine for the occasional token handshake.
        """
        from curl_cffi import requests as cf_requests

        self.log(f"POST {url}")
        with cf_requests.Session(impersonate="chrome", timeout=self.timeout) as sess:
            resp = sess.post(url, json=payload or {}, headers=headers or {})
        if resp.status_code >= 400:
            raise AdapterError(f"POST {url} → HTTP {resp.status_code}")
        return json.loads(resp.text)


def _parse_json(result: FetchResult, url: str) -> Any:
    ctype = result.content_type
    if ctype and "json" not in ctype and not result.text.lstrip().startswith(("[", "{")):
        raise AdapterError(f"{url} did not return JSON (content-type={ctype})")
    try:
        return json.loads(result.text)
    except json.JSONDecodeError as e:
        raise AdapterError(f"{url}: invalid JSON ({e})") from e


def iso_from_epoch(seconds: float | int | None) -> str | None:
    """Epoch seconds → ISO-8601 UTC (adapters normalize timestamps this way)."""
    if not seconds:
        return None
    try:
        return datetime.fromtimestamp(float(seconds), tz=timezone.utc).isoformat(
            timespec="seconds"
        )
    except (OverflowError, OSError, ValueError):
        return None


class Adapter(ABC):
    """Base class for site adapters. Subclasses set `platform` and implement
    `matches` + `scrape`."""

    platform: str = ""

    @abstractmethod
    def matches(self, url: str) -> bool:
        """True if this adapter should handle the URL."""

    @abstractmethod
    def scrape(self, url: str, ctx: AdapterContext, limit: int = 25) -> ScrapedDoc | None:
        """Fetch natively and normalize. Return None to fall back to generic."""

    # -- helpers ---------------------------------------------------------

    def make_doc(self, url: str, **kwargs: Any) -> ScrapedDoc:
        """ScrapedDoc pre-filled with host/platform/tier for this adapter."""
        host = urlparse(url).netloc
        kwargs.setdefault("platform", self.platform)
        kwargs.setdefault("tier_used", ADAPTER_TIER)
        return ScrapedDoc(url=url, host=host, **kwargs)

    @staticmethod
    def _host_is(url: str, *hosts: str) -> bool:
        host = urlparse(url).netloc.lower().split(":")[0]
        return any(host == h or host.endswith("." + h) for h in hosts)