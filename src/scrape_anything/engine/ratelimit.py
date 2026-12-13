"""Adaptive per-domain rate limiting with warm-up ramps.

Token-bucket-style budgets per host:
  - start slow (warm-up), increase while success rate is high
  - halve throughput (double delay) on 403/429/captcha
  - jittered, human-ish delays — never fixed intervals
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field


@dataclass
class DomainBudget:
    delay: float
    min_delay: float
    max_delay: float
    last_request: float = 0.0
    successes: int = 0
    failures: int = 0

    @property
    def success_rate(self) -> float:
        total = self.successes + self.failures
        return self.successes / total if total else 0.5

    def jitter(self) -> float:
        # ±25% jitter; humans don't tick at fixed intervals
        return self.delay * (0.75 + random.random() * 0.5)

    def record_success(self) -> None:
        self.successes += 1
        # ease up gently while things work
        self.delay = max(self.min_delay, self.delay * 0.92)

    def record_failure(self) -> None:
        self.failures += 1
        # back off hard — halve throughput
        self.delay = min(self.max_delay, self.delay * 2.0)


class RateLimiter:
    """Per-host adaptive delays. One instance per run."""

    def __init__(
        self,
        start_delay: float = 0.5,
        min_delay: float = 0.2,
        max_delay: float = 30.0,
    ) -> None:
        self.start_delay = start_delay
        self.min_delay = min_delay
        self.max_delay = max_delay
        self._budgets: dict[str, DomainBudget] = {}

    def budget(self, host: str) -> DomainBudget:
        if host not in self._budgets:
            self._budgets[host] = DomainBudget(
                delay=self.start_delay,
                min_delay=self.min_delay,
                max_delay=self.max_delay,
            )
        return self._budgets[host]

    def wait(self, host: str, sleep=None) -> float:
        """Block until this host's turn. Returns the delay applied."""
        if sleep is None:
            sleep = time.sleep
        b = self.budget(host)
        now = time.monotonic()
        due = b.last_request + b.jitter()
        delay = max(0.0, due - now)
        if delay > 0:
            sleep(delay)
        b.last_request = time.monotonic()
        return delay

    def record(self, host: str, ok: bool, challenged: bool = False) -> None:
        b = self.budget(host)
        if ok and not challenged:
            b.record_success()
        else:
            b.record_failure()

    def snapshot(self) -> dict[str, dict]:
        return {
            h: {"delay": round(b.delay, 2), "rate": round(b.success_rate, 2)}
            for h, b in self._budgets.items()
        }