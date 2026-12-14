"""Escalation engine: ban detection → strategy escalation → host memory.

The core ban-evading loop. Every fetch runs through a ladder of strategies,
cheapest first:

  1. primary identity + current proxy (or direct)
  2. rotated identity (fresh coherent browser profile)
  3. rotated proxy
  4. rotated identity + rotated proxy

Between attempts: adaptive per-host delays. Outcomes feed the proxy pool,
the rate limiter and per-host memory (SQLite), so future runs start at the
strategy that worked last time and quarantined hosts cool down instead of
getting hammered.

Browser tier (Patchright on real Chrome) plugs in here as the top tier (M3).
Camoufox remains a planned fallback for hardened targets.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import urlparse

from ..config import Config, load_config
from ..db import DB
from . import fingerprints
from .fetcher import FetchResult, Fetcher
from .proxies import ProxyPool
from .ratelimit import RateLimiter


class HostQuarantined(Exception):
    """Host has failed too many times recently; back off entirely."""

    def __init__(self, host: str, retry_after: float):
        self.host = host
        self.retry_after = retry_after
        super().__init__(f"{host} quarantined; retry in ~{retry_after:.0f}s")


@dataclass
class Attempt:
    profile: str
    proxy: str | None
    label: str
    kind: str = "http"  # "http" | "browser"


class EscalationEngine:
    HOST_QUARANTINE_FAILURES = 6        # consecutive fails before host cooldown
    HOST_QUARANTINE_WINDOW = 600.0      # seconds
    HOST_QUARANTINE_MAX = 900.0

    def __init__(
        self,
        config: Config | None = None,
        db: DB | None = None,
        max_attempts: int = 4,
        verbose: bool = False,
        retries: int = 2,
        timeout: float = 20.0,
        use_browser: bool = True,
    ) -> None:
        self.config = config or load_config()
        if db is None:
            db = DB()
            self._owns_db = True
        else:
            self._owns_db = False
        self.db = db
        self.verbose = verbose
        self.retries = retries
        self.timeout = timeout
        self.use_browser = use_browser
        self._browser = None  # lazy BrowserTier
        self.pool = ProxyPool(self.config.proxies.urls)
        self.limiter = RateLimiter(
            start_delay=self.config.rate.start_delay,
            min_delay=self.config.rate.min_delay,
            max_delay=self.config.rate.max_delay,
        )
        self.max_attempts = max_attempts
        self._fetchers: dict[tuple, Fetcher] = {}

    # -- strategy ladder ----------------------------------------------------

    @property
    def browser(self):
        """Lazy BrowserTier (None if nodriver unavailable or disabled)."""
        if not self.use_browser:
            return None
        if self._browser is None:
            from .browser import BrowserTier

            tier = BrowserTier()
            self._browser = tier if tier.available else False
        return self._browser or None

    def _strategies(self, preferred: str | None) -> list[Attempt]:
        seen: set[str] = set()
        attempts: list[Attempt] = []

        def add(pname: str, proxy: str | None, label: str, kind: str = "http") -> None:
            key = f"{kind}|{pname}|{proxy}"
            if key not in seen and len(attempts) < self.max_attempts:
                seen.add(key)
                attempts.append(Attempt(pname, proxy, label, kind))

        # warm-start: last known-good identity for this run is preferred
        primary = preferred or "chrome"
        add(primary, None if not len(self.pool) else self.pool.pick(None), "primary")
        if len(attempts) < self.max_attempts:
            add(fingerprints.random_profile().name, None if not len(self.pool) else None, "rotate-identity")
        if len(self.pool):
            if len(attempts) < self.max_attempts:
                add(primary, self.pool.pick(None), "rotate-proxy")
            if len(attempts) < self.max_attempts:
                add(fingerprints.random_profile().name, self.pool.pick(None), "rotate-both")

        # browser tier: last resort, beyond the http ladder cap
        if self.browser is not None:
            attempts.append(Attempt("chrome", None, "browser-tier", kind="browser"))
        return attempts

    def _log(self, msg: str) -> None:
        if self.verbose:
            from rich.console import Console

            Console(stderr=True).print(f"[dim]{msg}[/dim]")

    # -- host quarantine ------------------------------------------------------

    def _check_host(self, host: str) -> None:
        if self.db is None:
            return
        h = self.db.host_get(host)
        if h is None or h["consecutive_failures"] < self.HOST_QUARANTINE_FAILURES:
            return
        last_fail = h["last_fail_at"] or 0
        elapsed = time.time() - last_fail
        if elapsed >= self.HOST_QUARANTINE_WINDOW:
            return
        retry_after = min(self.HOST_QUARANTINE_MAX, elapsed) - elapsed + 30.0
        raise HostQuarantined(host, max(30.0, retry_after))

    # -- main loop -------------------------------------------------------------

    def _fetcher_for(self, pname: str, proxy: str | None, use_cache: bool, cache_ttl: float) -> Fetcher:
        key = (pname, proxy, use_cache)
        if key not in self._fetchers:
            self._fetchers[key] = Fetcher(
                profile=fingerprints.profile(pname),
                proxy=proxy,
                retries=self.retries,
                timeout=self.timeout,
                use_cache=use_cache,
                cache_ttl=cache_ttl,
                db=self.db,
                own_db=False,
            )
        return self._fetchers[key]

    def fetch(
        self, url: str, impersonate: str | None = None, use_cache: bool = True,
        headers: dict | None = None,
    ) -> FetchResult:
        """Fetch through the escalation ladder. Returns the first good result,
        or the last attempt's result if everything was blocked.

        `headers` are merged into HTTP-tier requests (browser tier ignores
        them; site-native API adapters that need auth headers should prefer
        the HTTP tier or supply their own session).
        """
        host = urlparse(url).netloc
        self._check_host(host)

        attempts = self._strategies(impersonate)
        last: FetchResult | None = None
        last_error: str | None = None
        for i, attempt in enumerate(attempts):
            self.limiter.wait(host)
            self._log(f"attempt {i + 1}/{len(attempts)}: {attempt.label} "
                      f"(profile={attempt.profile}, proxy={attempt.proxy or 'direct'})")
            try:
                if attempt.kind == "browser":
                    result = self.browser.fetch(url)
                else:
                    fetcher = self._fetcher_for(attempt.profile, attempt.proxy, use_cache, self.config.cache.ttl)
                    result = fetcher.get(url, proxy=attempt.proxy, headers=headers)
            except Exception as e:  # noqa: BLE001
                self._log(f"  error: {e}")
                last_error = f"{type(e).__name__}: {e}"
                self.pool.record(attempt.proxy, ok=False)
                self.limiter.record(host, ok=False)
                last = None
                continue

            good = 200 <= result.status < 300 and not result.blocked and not result.challenge
            self.pool.record(attempt.proxy, ok=good, challenged=result.challenge)
            self.limiter.record(host, ok=good, challenged=result.challenge)

            if good:
                if self.db is not None:
                    self.db.host_record_ok(host, tier=result.tier)
                    self.db.host_set_note(
                        host,
                        f"profile={attempt.profile};proxy={'direct' if not attempt.proxy else 'pool'};kind={attempt.kind}",
                    )
                self._log(f"  ok: status={result.status} via {attempt.label}")
                return result

            self._log(f"  blocked: status={result.status} challenge={result.challenge} via {attempt.label}")
            last = result
            if i < len(attempts) - 1:
                time.sleep(min(2.0 ** i, 8.0) * (0.5 + 0.5 * __import__("random").random()))

        if self.db is not None:
            self.db.host_record_fail(host)
        if last is None:
            detail = f" (last error: {last_error})" if last_error else ""
            raise RuntimeError(
                f"all {len(attempts)} escalation attempts failed for {url}{detail}"
            )
        return last

    def close(self) -> None:
        for f in self._fetchers.values():
            f.close()
        if self._owns_db and self.db is not None:
            self.db.close()