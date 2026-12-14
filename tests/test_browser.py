"""Browser tier tests (offline parts)."""

import pytest

from scrape_anything.engine.browser import BrowserTier, default_profile_dir, find_chrome, looks_like_challenge


def test_challenge_detection():
    assert looks_like_challenge(
        "<html><head><title>Just a moment...</title></head><body>Checking</body></html>"
    )
    assert looks_like_challenge("<html><body><div class='cf-browser-verification'></div></body></html>")
    assert not looks_like_challenge("<html><body><p>Hello world, lots of real content here.</p></body></html>")
    assert not looks_like_challenge("not html at all")
    assert not looks_like_challenge("")


def test_browser_tier_available():
    """The tier reports availability only with patchright installed;
    a Chrome binary is needed to actually fetch (skipped in bare CI)."""
    tier = BrowserTier()
    try:
        import patchright  # noqa: F401
    except ImportError:
        pytest.skip("patchright not installed (pip install .[browser])")
    assert tier.available is True
    if find_chrome() is None:
        pytest.skip("no Chrome binary (scrape browser --install)")


def test_default_profile_dir_under_state_home(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRAPE_ANYTHING_HOME", str(tmp_path))
    assert default_profile_dir() == tmp_path / "browser-profile"


def test_tier_number():
    assert BrowserTier().tier == 2