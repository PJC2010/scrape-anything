"""Adapter registry: URL → owning adapter (M5).

`find_adapter(url)` returns the adapter that claims the URL, or None (the
CLI then uses the generic HTML pipeline). Registration is lazy so optional
dependencies (e.g. yt-dlp) never block import of unrelated adapters.
"""

from __future__ import annotations

from .base import Adapter, AdapterContext, AdapterError  # noqa: F401

_REGISTRY: list[Adapter] | None = None

# (module attribute path) — each module exposes `ADAPTER`.
_ADAPTER_MODULES = (
    ".reddit",
    ".youtube",
    ".twitter",
    ".instagram",
    ".tiktok",
    ".bluesky",
    ".facebook_marketplace",
)


def all_adapters() -> list[Adapter]:
    global _REGISTRY
    if _REGISTRY is None:
        import importlib

        registry: list[Adapter] = []
        for mod_name in _ADAPTER_MODULES:
            try:
                mod = importlib.import_module(mod_name, __name__)
            except ImportError:
                continue
            adapter = getattr(mod, "ADAPTER", None)
            if adapter is not None:
                registry.append(adapter)
        _REGISTRY = registry
    return _REGISTRY


def find_adapter(url: str) -> Adapter | None:
    for adapter in all_adapters():
        try:
            if adapter.matches(url):
                return adapter
        except Exception:  # noqa: BLE001 — a broken matcher must not kill scraping
            continue
    return None