"""Proxy pool: rotation, per-proxy health scoring, quarantine, sticky hosts.

Provider-agnostic — any HTTP/SOCKS5 proxy URL works (residential gateway
APIs, individual IPs, ssh tunnels). Per-proxy health is tracked in-process;
quarantined proxies cool down for `quarantine_seconds` after too many
failures/challenges, then get a second chance.

Sticky sessions: a host keeps the same proxy across requests, because an IP
change mid-session is itself a bot tell.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field


@dataclass
class ProxyStat:
    url: str
    successes: int = 0
    failures: int = 0
    challenges: int = 0
    quarantined_until: float = 0.0
    total_quarantines: int = 0

    @property
    def score(self) -> float:
        total = self.successes + self.failures
        if total == 0:
            return 0.5  # unknown, mildly trusted
        return self.successes / total

    @property
    def quarantined(self) -> bool:
        return time.time() < self.quarantined_until


class ProxyPool:
    def __init__(
        self,
        urls: list[str],
        max_failures: int = 3,
        quarantine_seconds: float = 300.0,
    ) -> None:
        self._stats: dict[str, ProxyStat] = {u: ProxyStat(u) for u in urls}
        self._max_failures = max_failures
        self._quarantine_seconds = quarantine_seconds
        self._sticky: dict[str, str] = {}  # host -> proxy url

    def __len__(self) -> int:
        return len(self._stats)

    @property
    def healthy(self) -> list[ProxyStat]:
        return [s for s in self._stats.values() if not s.quarantined]

    def pick(self, host: str | None = None) -> str | None:
        """Choose a proxy for a host (sticky). None = direct connection."""
        if not self._stats:
            return None
        if host is not None and host in self._sticky:
            stat = self._stats[self._sticky[host]]
            if not stat.quarantined:
                return stat.url
            self._sticky.pop(host, None)
        candidates = self.healthy
        if not candidates:
            return None
        # prefer highest score, random tie-break to avoid lockstep
        best = max(s.score for s in candidates)
        chosen = random.choice([s for s in candidates if s.score == best])
        if host is not None:
            self._sticky[host] = chosen.url
        return chosen.url

    def record(self, url: str | None, ok: bool, challenged: bool = False) -> None:
        if url is None or url not in self._stats:
            return
        stat = self._stats[url]
        if challenged:
            stat.challenges += 1
        if ok:
            stat.successes += 1
        else:
            stat.failures += 1
        fails = stat.failures + stat.challenges
        if fails >= self._max_failures and not stat.quarantined:
            stat.quarantined_until = time.time() + self._quarantine_seconds
            stat.total_quarantines += 1
            stat.failures = 0
            stat.challenges = 0
            # unstick any host pinned to it
            for h, p in list(self._sticky.items()):
                if p == url:
                    del self._sticky[h]

    def stats(self) -> list[dict]:
        out = []
        for s in self._stats.values():
            out.append(
                {
                    "url": s.url,
                    "score": round(s.score, 2),
                    "successes": s.successes,
                    "failures": s.failures,
                    "challenges": s.challenges,
                    "quarantined": s.quarantined,
                    "quarantines": s.total_quarantines,
                }
            )
        return out