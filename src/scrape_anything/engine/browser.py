"""Tier-2 browser fetch via Patchright (patched Playwright on real Chrome).

Used when the HTTP tier is blocked or challenged: Patchright drives an
unmodified Chrome through the DevTools Protocol with the automation tells
removed (no `navigator.webdriver`, clean CDP surface), so JS challenges like
Cloudflare "Just a moment" resolve on their own. A persistent user-data-dir
acts as a cookie jar across runs — real browsers accumulate history, ours
should too.

Limitations (by design, for now):
  - one browser per fetch (start/stop); a warm pool is a later optimization
  - authenticated proxies need a gateway URL (Chrome can't do proxy auth
    interactively); residential gateway IPs work as-is
"""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .fetcher import CHALLENGE_MARKERS, FetchResult


def state_home() -> Path:
    home = os.environ.get("SCRAPE_ANYTHING_HOME")
    if home:
        return Path(home).expanduser()
    return Path(
        os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
    ) / "scrape-anything"


def default_profile_dir() -> Path:
    return state_home() / "browser-profile"


def _ensure_library_path() -> None:
    """Make conda-forge-installed libs (atk, cups, gbm, ...) visible to Chrome.

    When Chrome's system libraries come from a micromamba/conda env rather
    than the OS, the child process needs them on LD_LIBRARY_PATH.
    """
    lib = Path(sys.prefix) / "lib"
    if not lib.is_dir():
        return
    current = os.environ.get("LD_LIBRARY_PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    if str(lib) not in parts:
        os.environ["LD_LIBRARY_PATH"] = os.pathsep.join([str(lib), *parts])


CHROME_FOR_TESTING_URL = (
    "https://googlechromelabs.github.io/chrome-for-testing/"
    "last-known-good-versions-with-downloads.json"
)
KNOWN_GOOD_VERSIONS_URL = (
    "https://googlechromelabs.github.io/chrome-for-testing/known-good-versions.json"
)
# nodriver's flat-mode CDP routing breaks on Chromium >=148 (stricter
# browser-level command routing) and >=156 (permission changes); pin below
# that until nodriver catches up. See nodriver issue #42.
PINNED_CHROME_MAJOR = 147


def managed_chrome_dir() -> Path:
    return state_home() / "chrome"


def find_chrome() -> str | None:
    """Locate a Chrome binary: env override → managed install → system."""
    env = os.environ.get("SCRAPE_ANYTHING_CHROME")
    if env and Path(env).exists():
        return env
    managed = managed_chrome_dir()
    if managed.exists():
        cands = [p for p in managed.rglob("chrome") if p.is_file() and os.access(p, os.X_OK)]
        if cands:
            return str(max(cands, key=lambda p: p.stat().st_mtime))
    try:
        from nodriver.core.config import find_chrome_executable

        return find_chrome_executable()
    except Exception:  # noqa: BLE001
        return None


def _pinned_chrome_url() -> str | None:
    """Latest Chrome for Testing build with major <= PINNED_CHROME_MAJOR."""
    req = urllib.request.Request(
        KNOWN_GOOD_VERSIONS_URL, headers={"User-Agent": "scrape-anything"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    best: tuple | None = None
    best_version = ""
    for v in data.get("versions", []):
        try:
            parts = tuple(int(x) for x in v["version"].split("."))
        except (ValueError, KeyError, IndexError):
            continue
        if parts[0] <= PINNED_CHROME_MAJOR and (best is None or parts > best):
            best = parts
            best_version = v["version"]
    if not best_version:
        return None
    return (
        "https://storage.googleapis.com/chrome-for-testing-public/"
        f"{best_version}/linux64/chrome-linux64.zip"
    )


def install_chrome(progress=None) -> Path:
    """Download Chrome for Testing (linux64) into the managed dir.

    Returns the path to the chrome binary.
    """
    if progress is None:
        def progress(msg: str) -> None:  # noqa: E301
            pass
    try:
        url = _pinned_chrome_url()
        if url is None:
            raise RuntimeError("no pinned build found")
    except Exception:  # noqa: BLE001 — fall back to the stable channel
        progress("fetching Chrome for Testing metadata…")
        req = urllib.request.Request(
            CHROME_FOR_TESTING_URL, headers={"User-Agent": "scrape-anything"}
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
        stable = data["channels"]["Stable"]
        url = next(
            d["url"] for d in stable["downloads"]["chrome"] if d["platform"] == "linux64"
        )
    progress(f"downloading {url.rsplit('/', 1)[-1]} …")
    with urllib.request.urlopen(url, timeout=300) as resp:
        blob = resp.read()
    progress("extracting …")
    target = managed_chrome_dir()
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        zf.extractall(target)
    # zipfile drops the executable bit — restore it for every file in the tree
    for p in target.rglob("*"):
        if p.is_file():
            p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    binaries = [p for p in target.rglob("chrome") if p.is_file()]
    if not binaries:
        raise RuntimeError("chrome binary not found in downloaded archive")
    binary = max(binaries, key=lambda p: p.stat().st_mtime)
    progress(f"installed: {binary}")
    return binary


def looks_like_challenge(html: str) -> bool:
    head = html[:8192].lower().encode()
    if b"<html" not in head:
        return False
    return any(m in head for m in CHALLENGE_MARKERS)


@dataclass
class BrowserTier:
    """Tier-2 browser fetch via Patchright (patched Playwright).

    Patchright drives an unmodified Chrome through CDP while removing the
    automation tells out of the box (no `navigator.webdriver`, clean CDP
    surface), so JS challenges like Cloudflare "Just a moment" resolve on
    their own. A persistent user-data-dir acts as a cookie jar across runs.

    (An earlier implementation used nodriver, whose flat-mode CDP routing is
    racy against current Chromium builds — see nodriver issue #42. Patchright
    is the more reliable driver here; nodriver remains a supported fallback.)
    """

    headless: bool = True
    user_data_dir: Path = field(default_factory=default_profile_dir)
    proxy: str | None = None
    timeout: float = 45.0
    resolve_timeout: float = 15.0   # wait for JS challenges to self-resolve
    poll_interval: float = 1.0
    browser_executable: str | None = None  # else auto-detected via find_chrome()
    tier: int = 2

    @property
    def available(self) -> bool:
        try:
            import patchright  # noqa: F401

            return True
        except ImportError:
            return False

    # -- core ----------------------------------------------------------------

    def _fetch_once(self, url: str) -> FetchResult:
        from patchright.sync_api import sync_playwright

        self.user_data_dir.mkdir(parents=True, exist_ok=True)
        _ensure_library_path()
        exec_path = self.browser_executable or find_chrome()
        if not exec_path:
            raise RuntimeError(
                "no Chrome binary found — run `scrape browser --install` "
                "or set SCRAPE_ANYTHING_CHROME"
            )
        launch_kwargs: dict = dict(
            headless=self.headless,
            executable_path=exec_path,
            args=["--no-sandbox"],
        )
        if self.proxy:
            launch_kwargs["proxy"] = {"server": self.proxy}

        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(self.user_data_dir), **launch_kwargs
            )
            try:
                page = ctx.new_page()
                page.set_default_timeout(int(self.timeout * 1000))
                try:
                    page.goto(url, wait_until="domcontentloaded")
                except Exception:  # noqa: BLE001 — some sites never fire it
                    pass
                # Poll for settled content while a JS challenge is up.
                html = ""
                waited = 0.0
                while True:
                    try:
                        html = page.content() or ""
                    except Exception:  # noqa: BLE001
                        html = ""
                    if (html and not looks_like_challenge(html)) or waited >= self.resolve_timeout:
                        break
                    time.sleep(self.poll_interval)
                    waited += self.poll_interval

                status = 200 if html and not looks_like_challenge(html) else 503
                return FetchResult(
                    url=url,
                    status=status,
                    body=html.encode("utf-8", errors="replace"),
                    headers={"content-type": "text/html; charset=utf-8"},
                    final_url=page.url or url,
                    elapsed=0.0,
                    blocked=status >= 500,
                    challenge=looks_like_challenge(html),
                    tier=self.tier,
                )
            finally:
                try:
                    ctx.close()
                except Exception:  # noqa: BLE001
                    pass

    def fetch(self, url: str, attempts: int = 3) -> FetchResult:
        """Fetch through a real browser, retrying launch races.

        Raises if patchright or Chrome is unavailable.
        """
        if not self.available:
            raise RuntimeError("patchright not installed (pip install patchright)")
        last: Exception | None = None
        result: FetchResult | None = None
        for attempt in range(1, attempts + 1):
            try:
                result = self._fetch_once(url)
            except Exception as e:  # noqa: BLE001
                last = e
                if attempt < attempts:
                    time.sleep(0.5 * attempt)
                continue
            if result.status == 200 and result.body:
                return result
            if attempt < attempts:
                time.sleep(0.5 * attempt)
        if result is not None:
            return result
        assert last is not None
        raise last