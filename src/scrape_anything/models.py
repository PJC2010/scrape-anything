"""Normalized document schema shared by all adapters and output formats."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any


@dataclass
class Media:
    type: str  # image | video | audio
    url: str
    local_path: str | None = None


@dataclass
class ScrapedDoc:
    url: str
    host: str
    kind: str = "page"  # article|post|video|profile|table|page|listing
    platform: str | None = None
    title: str | None = None
    text: str | None = None
    author: dict[str, Any] = field(default_factory=dict)
    published_at: str | None = None
    stats: dict[str, Any] = field(default_factory=dict)
    media: list[Media] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    scraped_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    tier_used: int = 1
    recipe_version: int = 0

    @property
    def id(self) -> str:
        # normalize: trailing slash and host case are not identity
        norm_url = self.url.rstrip("/")
        if "://" in norm_url:
            scheme, rest = norm_url.split("://", 1)
            norm_url = f"{scheme}://{rest.lower()}"
        basis = f"{norm_url}|{self.title or ''}|{(self.text or '')[:500]}"
        return hashlib.sha256(basis.encode()).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["id"] = self.id
        d["media"] = [asdict(m) for m in self.media]
        return d