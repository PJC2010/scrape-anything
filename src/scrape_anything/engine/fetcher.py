"""Tier-1 fetcher: curl_cffi HTTP with browser TLS impersonation.

Solves the "403 with requests but my browser works" tier by reproducing the
browser's TLS handshake (JA3/JA4), HTTP/2 settings and header order. Includes
retry with exponential backoff + jitter, ban/challenge detection, per-host
success memory and an optional SQLite response cache.
"""

from __future__ import annotations

import hashlib
import random
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

from curl_cffi import requests as cf_requests

from .. import db as dbmod
from ..db import DB
from . import fingerprints

# Signals that we are being blocked or challenged (not just a 404).
CHALLENGE_MARKERS = (
    b"just a moment",
    b"checking your browser",
    b"cf-browser-verification",
    b"challenge-platform",
    b"datadome",
    b"_pxhd",
    b"captcha",
    b"are you a robot",
    b"unusual traffic",
)

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 524}


@dataclass
class FetchResult:
    url: str
    status: int
    body: bytes
    headers: dict
    final_url: str
    elapsed: float
    from_cache: bool = False
    blocked: bool = False          # detected 403/429/challenge
    challenge: bool = False        # JS challenge page detected
    attempts: int = 1
    tier: int = 1                  # escalation tier used

    @property
    def text(self) -> str:
        ctype = self.headers.get("content-type", "")
        if "charset=" in ctype:
            enc = ctype.split("charset=")[1].split(";")[0].strip()
            try:
                return self.body.decode(enc, errors="replace")
            except LookupError:
                pass
        return self.body.decode("utf-8", errors="replace")

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip()


@dataclass
class Fetcher:
    """HTTP fetch tier with retries, backoff and host memory.

    One Fetcher instance per run; sessions are cached per profile.
    """

    profile: fingerprints.Profile = field(default_factory=fingerprints.random_profile)
    timeout: float = 20.0
    retries: int = 3
    cache_ttl: float = 3600.0
    use_cache: bool = True
    proxy: str | None = None       # e.g. http://user:pass@host:port (M2 pool)
    verify_tls: bool = True
    db: DB | None = None
    own_db: bool = True            # False when the db is shared (e.g. by EscalationEngine)
    _sessions: dict = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.db is None and self.own_db:
            try:
                self.db = DB()
            except OSError:
                self.db = None
                self.own_db = False

    # -- sessions ----------------------------------------------------------

    def _session(self, impersonate: str | None = None):
        return self._session_for(impersonate or self.profile.impersonate, self.proxy)

    def _session_for(self, target: str, proxy: str | None):
        key = (target, proxy)
        if key not in self._sessions:
            kwargs: dict = {"impersonate": target, "timeout": self.timeout}
            if proxy:
                kwargs["proxies"] = {"http": proxy, "https": proxy}
            if not self.verify_tls:
                kwargs["verify"] = False
            self._sessions[key] = cf_requests.Session(**kwargs)
        sess = self._sessions[key]
        for k, v in self.profile.headers().items():
            sess.headers.set(k, v)
        return sess

    # -- cache -------------------------------------------------------------

    @staticmethod
    def cache_key(url: str, impersonate: str, proxy: str | None, headers: dict | None = None) -> str:
        h = hashlib.sha256()
        h.update(url.encode())
        h.update(b"|")
        h.update(impersonate.encode())
        h.update(b"|")
        h.update((proxy or "").encode())
        if headers:
            h.update(b"|")
            h.update(repr(sorted(headers.items())).encode())
        return h.hexdigest()[:32]

    # -- fetching -----------------------------------------------------------

    def get(
        self,
        url: str,
        impersonate: str | None = None,
        proxy: str | None | str = "",
        headers: dict | None = None,
    ) -> FetchResult:
        """Fetch a URL with retries, backoff, caching and ban detection.

        `proxy` overrides the fetcher's proxy for this call (None = direct,
        a URL = use it, "" = keep the fetcher default). `headers` are merged
        into the request (per-request headers, e.g. API auth).
        """
        target = impersonate or self.profile.impersonate
        host = urlparse(url).netloc
        if proxy is not "":
            effective_proxy = proxy  # may be None (direct)
        else:
            effective_proxy = self.proxy

        ck = self.cache_key(url, target, effective_proxy, headers)
        if self.use_cache and self.db is not None:
            cached = self.db.cache_get(ck, self.cache_ttl)
            if cached is not None:
                return FetchResult(
                    url=url,
                    status=cached["status"],
                    body=cached["body"],
                    headers=cached["headers"],
                    final_url=cached.get("final_url") or url,
                    elapsed=0.0,
                    from_cache=True,
                    tier=1,
                )

        last_err: Exception | None = None
        result: FetchResult | None = None
        for attempt in range(1, self.retries + 1):
            try:
                if effective_proxy is not None and effective_proxy != self.proxy:
                    sess = self._session_for(target, effective_proxy)
                else:
                    sess = self._session(target)
                resp = sess.get(url, allow_redirects=True, headers=headers or None)
                body = resp.content
                headers = {k.lower(): v for k, v in dict(resp.headers).items()}
                result = FetchResult(
                    url=url,
                    status=resp.status_code,
                    body=body,
                    headers=headers,
                    final_url=str(resp.url),
                    elapsed=resp.elapsed.total_seconds() if hasattr(resp, "elapsed") else 0.0,
                    attempts=attempt,
                    tier=1,
                )
                result.blocked = self._is_blocked(result)
                result.challenge = self._is_challenge(result)
                if result.status in RETRYABLE_STATUS or result.challenge:
                    if self.db is not None and host:
                        self.db.host_record_fail(host)
                    if attempt < self.retries:
                        self._sleep_backoff(attempt)
                        continue
                else:
                    if self.db is not None and host:
                        self.db.host_record_ok(host, tier=1)
                    if (
                        self.use_cache
                        and self.db is not None
                        and 200 <= result.status < 300
                        and result.content_type
                        not in ("image/png", "image/jpeg", "image/gif", "image/webp", "video/mp4")
                    ):
                        keep = {
                            k: headers[k]
                            for k in ("content-type", "etag", "last-modified", "date")
                            if k in headers
                        }
                        self.db.cache_put(
                            ck, url, result.status, result.content_type, keep, body,
                            final_url=result.final_url,
                        )
                return result
            except Exception as e:  # noqa: BLE001 — network layer raises many types
                last_err = e
                if self.db is not None and host:
                    self.db.host_record_fail(host)
                if attempt < self.retries:
                    self._sleep_backoff(attempt)

        assert result is not None or last_err is not None
        if result is None:
            raise RuntimeError(f"fetch failed after {self.retries} attempts: {last_err}") from last_err
        return result

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _is_blocked(r: FetchResult) -> bool:
        return r.status in (401, 403, 429) or r.status >= 500

    @staticmethod
    def _is_challenge(r: FetchResult) -> bool:
        if r.status not in (200, 403, 503, 429):
            return False
        head = r.body[:4096].lower()
        return any(m in head for m in CHALLENGE_MARKERS) and b"<html" in r.body[:4096].lower()

    @staticmethod
    def _sleep_backoff(attempt: int) -> None:
        # Exponential backoff with jitter; human-ish, not fixed intervals.
        delay = min(2.0 ** attempt, 30.0) * (0.5 + random.random())
        time.sleep(delay)

    def close(self) -> None:
        for sess in self._sessions.values():
            try:
                sess.close()
            except Exception:  # noqa: BLE001
                pass
        self._sessions.clear()
        if self.db is not None and self.own_db:
            self.db.close()