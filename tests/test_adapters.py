"""M5 adapter tests: golden-file parsing against fixtures + registry.

Each adapter exposes a pure parse function; these tests feed it the exact
JSON/HTML a platform returns and assert the normalized ScrapedDoc fields
(PLAN.md M5 acceptance: "golden-file tests against fixture HTML/JSON").
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scrape_anything.adapters import all_adapters, find_adapter
from scrape_anything.adapters.base import AdapterContext, AdapterError
from scrape_anything.adapters.bluesky import parse_thread
from scrape_anything.adapters.instagram import parse_instagram_html
from scrape_anything.adapters.reddit import parse_listing, parse_post
from scrape_anything.adapters.tiktok import parse_tiktok_html
from scrape_anything.adapters.twitter import extract_tweet_id, parse_tweet_result, syndication_token
from scrape_anything.adapters.youtube import parse_info
from scrape_anything.engine.fetcher import FetchResult

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str):
    raw = (FIXTURES / name).read_text(encoding="utf-8")
    return json.loads(raw) if name.endswith(".json") else raw


# -- registry ----------------------------------------------------------------


def test_registry_contains_all_platforms():
    platforms = {a.platform for a in all_adapters()}
    assert platforms == {"reddit", "youtube", "x", "instagram", "tiktok", "bluesky", "facebook_marketplace"}


@pytest.mark.parametrize(
    "url,platform",
    [
        ("https://www.reddit.com/r/python/comments/abc123/title/", "reddit"),
        ("https://old.reddit.com/r/python/", "reddit"),
        ("https://reddit.com/user/someone/", "reddit"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube"),
        ("https://youtu.be/dQw4w9WgXcQ", "youtube"),
        ("https://x.com/user/status/1870000000000000001", "x"),
        ("https://twitter.com/user/status/1234567890123456789?s=20", "x"),
        ("https://www.instagram.com/p/abcDEF123/", "instagram"),
        ("https://www.instagram.com/reel/xyz789/", "instagram"),
        ("https://www.tiktok.com/@user/video/7300000000000000001", "tiktok"),
        ("https://bsky.app/profile/testactor.bsky.social/post/3lugTEST", "bluesky"),
        ("https://bsky.app/profile/did:plc:testactor123", "bluesky"),
    ],
)
def test_adapter_url_matching(url, platform):
    adapter = find_adapter(url)
    assert adapter is not None, f"no adapter for {url}"
    assert adapter.platform == platform


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/hello",
        "https://news.ycombinator.com/item?id=1",
        "https://www.youtube.com/",  # browse page, no video id
        "https://x.com/justaperson",  # profile, no status
        "https://reddit.com/",  # front page
        "https://notreddit.com/r/python/comments/abc123/",  # host suffix trap
    ],
)
def test_no_adapter_for_unrelated_urls(url):
    assert find_adapter(url) is None


# -- reddit ------------------------------------------------------------------


def test_reddit_post_golden():
    data = fixture("reddit_post.json")
    doc = parse_post(data, "https://www.reddit.com/r/python/comments/abc123/x/")
    assert doc.platform == "reddit"
    assert doc.kind == "post"
    assert doc.title == "Python 3.14 is out — what's new?"
    assert doc.author["name"] == "guido_fan"
    assert doc.stats["score"] == 4211
    assert doc.stats["num_comments"] == 512
    assert doc.stats["subreddit"] == "python"
    assert doc.published_at == "2026-01-01T00:00:00+00:00"
    assert doc.media and doc.media[0].url == "https://preview.redd.it/abc1234.png"
    assert len(doc.extra["top_comments"]) == 2
    assert doc.extra["top_comments"][0]["body"].startswith("The free-threaded")
    assert doc.tier_used == 5
    assert doc.host == "reddit.com"


def test_reddit_listing_golden_skips_stickied():
    data = fixture("reddit_listing.json")
    doc = parse_listing(data, "https://www.reddit.com/r/python/", limit=25)
    assert doc.kind == "listing"
    ids = [i["id"] for i in doc.extra["items"]]
    assert ids == ["post0001", "post0002"]  # stickied excluded
    assert doc.extra["after"] == "t3_nextpage"
    assert doc.links[0].endswith("/show_hn_my_scraper/")
    assert doc.extra["items"][0]["flair"] == "Project"


# -- twitter -----------------------------------------------------------------


def test_tweet_id_extraction():
    assert extract_tweet_id("https://x.com/u/status/1870000000000000001") == "1870000000000000001"
    assert extract_tweet_id("https://twitter.com/u/status/1234567890123456789?s=20&t=x") == "1234567890123456789"
    assert extract_tweet_id("https://x.com/u") is None


def test_syndication_token_is_stable_and_alnum():
    t1 = syndication_token("1870000000000000001")
    t2 = syndication_token("1870000000000000001")
    assert t1 == t2
    assert t1 and all(c.isalnum() for c in t1)
    # sufficiently different ids → different tokens
    assert syndication_token("1870001000000000001") != t1


def test_tweet_golden():
    data = fixture("tweet.json")
    doc = parse_tweet_result(data, "https://x.com/petecodes/status/1870000000000000001")
    assert doc.kind == "post"
    assert doc.platform == "x"
    assert doc.text.startswith("Scrape-anything M5")
    assert doc.author == {"name": "Pete C", "handle": "petecodes"}
    assert doc.published_at == "2026-01-05T12:34:56+00:00"
    assert doc.stats["like_count"] == 321
    assert doc.media and doc.media[0].url == "https://pbs.twimg.com/media/testphoto.jpg"
    assert doc.extra["tweet_id"] == "1870000000000000001"
    assert doc.host == "x.com"
    assert doc.tier_used == 5


# -- youtube -----------------------------------------------------------------


def test_youtube_golden():
    info = fixture("youtube_info.json")
    doc = parse_info(info, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert doc.kind == "video"
    assert doc.platform == "youtube"
    assert doc.title == "Test Video Title (fixture)"
    assert doc.text == "A fixture description for golden-file tests."
    assert doc.author == {"name": "Test Channel", "url": "https://www.youtube.com/@testchannel"}
    assert doc.published_at.startswith("2026-01-04")
    assert doc.stats["view_count"] == 1234567
    assert doc.stats["duration_seconds"] == 212
    assert any(m.type == "video" for m in doc.media)
    assert any(m.type == "image" and "hqdefault" in m.url for m in doc.media)
    assert doc.extra["format_count"] == 3
    assert sorted(doc.extra["subtitles"]) == ["de", "en"]


# -- tiktok ------------------------------------------------------------------


def test_tiktok_golden():
    html = fixture("tiktok.html")
    doc = parse_tiktok_html(html, "https://www.tiktok.com/@testcreator/video/7300000000000000001")
    assert doc is not None
    assert doc.kind == "video"
    assert doc.platform == "tiktok"
    assert doc.text.startswith("POV:")
    assert doc.author == {
        "name": "Test Creator",
        "handle": "testcreator",
        "url": "https://www.tiktok.com/@testcreator",
    }
    assert doc.published_at == "2026-01-04T12:14:56+00:00"
    assert doc.stats["like_count"] == 152300
    assert doc.stats["play_count"] == 3200000
    types = {m.type for m in doc.media}
    assert {"video", "image", "audio"} <= types
    assert doc.extra["video_id"] == "7300000000000000001"


def test_tiktok_without_blob_returns_none():
    assert parse_tiktok_html("<html><body>nothing here</body></html>", "https://t/e") is None


# -- instagram ---------------------------------------------------------------


def test_instagram_golden():
    html = fixture("instagram.html")
    doc = parse_instagram_html(html, "https://www.instagram.com/p/abcDEF123/")
    assert doc is not None
    assert doc.kind == "post"
    assert doc.platform == "instagram"
    assert doc.title == "Sunset from the test account"
    assert "#goldenhour" in doc.text
    assert doc.author["name"] == "test_account"
    assert doc.published_at == "2026-01-04T18:30:00+00:00"
    urls = {m.url for m in doc.media}
    assert "https://instagram.fra3-1.fna.fbcdn.net/v/fixture_thumb.jpg" in urls
    assert any("fixture_video.mp4" in u for u in urls)


def test_instagram_empty_page_returns_none():
    assert parse_instagram_html("<html><body>login wall</body></html>", "https://i/p/x") is None


# -- bluesky -----------------------------------------------------------------


def test_bluesky_golden():
    data = fixture("bsky_thread.json")
    doc = parse_thread(data, "https://bsky.app/profile/testactor.bsky.social/post/3lugTEST")
    assert doc.kind == "post"
    assert doc.platform == "bluesky"
    assert doc.text.startswith("M5 adapters are live")
    assert doc.author["handle"] == "testactor.bsky.social"
    assert doc.author["did"] == "did:plc:testactor123"
    assert doc.published_at == "2026-01-05T09:00:00.000Z"
    assert doc.stats == {"like_count": 87, "repost_count": 23, "reply_count": 4}
    assert doc.media and doc.media[0].url == "https://cdn.bsky.app/img/fullsize/test1@jpeg"
    assert doc.extra["replies"][0]["author"] == "friend.bsky.social"
    assert doc.host == "bsky.app"


# -- context plumbing ----------------------------------------------------------


def _fake_fetch(result: FetchResult):
    return lambda url, headers=None: result


def test_adapter_context_json_and_errors():
    ok = FetchResult(
        url="https://api/x", status=200, body=b'{"ok": true}',
        headers={"content-type": "application/json"}, final_url="https://api/x", elapsed=0.0,
    )
    ctx = AdapterContext(fetch=_fake_fetch(ok))
    assert ctx.get_json("https://api/x") == {"ok": True}

    bad = FetchResult(
        url="https://api/y", status=200, body=b"<html>login wall</html>",
        headers={"content-type": "text/html"}, final_url="https://api/y", elapsed=0.0,
    )
    with pytest.raises(AdapterError):
        AdapterContext(fetch=_fake_fetch(bad)).get_json("https://api/y")

    err = FetchResult(
        url="https://api/z", status=404, body=b"{}",
        headers={"content-type": "application/json"}, final_url="https://api/z", elapsed=0.0,
    )
    with pytest.raises(AdapterError):
        AdapterContext(fetch=_fake_fetch(err)).get("https://api/z")