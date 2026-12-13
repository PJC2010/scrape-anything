"""Configuration: TOML config file + environment overrides.

Search order: $SCRAPE_ANYTHING_CONFIG, then ~/.config/scrape-anything/config.toml.

Example config.toml:

    [proxies]
    urls = [
      "http://user:pass@geo.residential.example:port",
      "socks5://user:pass@mobile.example:port",
    ]

    [rate]
    start_delay = 0.5     # seconds between requests to a host at full health
    min_delay = 0.2
    max_delay = 30.0

    [cache]
    ttl = 3600
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ProxyConfig:
    urls: list[str] = field(default_factory=list)


@dataclass
class RateConfig:
    start_delay: float = 0.5
    min_delay: float = 0.2
    max_delay: float = 30.0


@dataclass
class CacheConfig:
    ttl: float = 3600.0


@dataclass
class Config:
    proxies: ProxyConfig = field(default_factory=ProxyConfig)
    rate: RateConfig = field(default_factory=RateConfig)
    cache: CacheConfig = field(default_factory=CacheConfig)
    source: str | None = None  # path the config was loaded from (for doctor)


def config_path() -> Path | None:
    env = os.environ.get("SCRAPE_ANYTHING_CONFIG")
    if env:
        return Path(env).expanduser()
    p = Path.home() / ".config" / "scrape-anything" / "config.toml"
    return p if p.exists() else None


def load_config() -> Config:
    cfg = Config()
    path = config_path()
    if path is not None and path.exists():
        with open(path, "rb") as f:
            data = tomllib.load(f)
        cfg.source = str(path)
        proxies = data.get("proxies", {})
        if isinstance(proxies.get("urls"), list):
            cfg.proxies.urls = [str(u) for u in proxies["urls"]]
        rate = data.get("rate", {})
        for k in ("start_delay", "min_delay", "max_delay"):
            if k in rate:
                setattr(cfg.rate, k, float(rate[k]))
        cache = data.get("cache", {})
        if "ttl" in cache:
            cfg.cache.ttl = float(cache["ttl"])
    # env override: comma-separated proxy list
    env_proxies = os.environ.get("SCRAPE_ANYTHING_PROXIES")
    if env_proxies:
        cfg.proxies.urls = [u.strip() for u in env_proxies.split(",") if u.strip()]
    return cfg