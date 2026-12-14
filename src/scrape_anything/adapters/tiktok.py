"""TikTok adapter: `__UNIVERSAL_DATA_FOR_REHYDRATION__` web blob.

TikTok embeds the video-detail payload in a hydration script on the watch
page (PLAN.md §5 "mobile web internals"). The blob path is:

    __DEFAULT_SCOPE__["webapp.video-detail"].itemInfo.itemStruct

Fallback: `SIGI_STATE` (older layout). If neither parses, return None →
generic pipeline / yt-dlp territory.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..models import Media, ScrapedDoc
from .base import Adapter, AdapterContext, iso_from_epoch

_TT_HOSTS = ("tiktok.com", "www.tiktok.com", "vm.tiktok.com", "m.tiktok.com")
_VIDEO_RE = re.compile(r"/(?:video|@[\w.\-]+/video)/(?P<id>\d+)")

_UNIVERSAL_RE = re.compile(
    r'<script\s+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', re.DOTALL
)
_SIGI_RE = re.compile(r'<script\s+id="SIGI_STATE"[^>]*>(.*?)</script>', re.DOTALL)


def _find_item_struct(html: str) -> dict | None:
    m = _UNIVERSAL_RE.search(html)
    if m:
        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            scope = data.get("__DEFAULT_SCOPE__") or {}
            detail = scope.get("webapp.video-detail") or {}
            item = ((detail.get("itemInfo") or {}).get("itemStruct"))
            if isinstance(item, dict):
                return item
            # some variants nest under statusCode 0 checks
            for key in scope:
                if "video-detail" in key:
                    item = ((scope[key].get("itemInfo") or {}).get("itemStruct"))
                    if isinstance(item, dict):
                        return item
    m = _SIGI_RE.search(html)
    if m:
        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError:
            return None
        if isinstance(data, dict):
            modules = data.get("ItemModule") or {}
            for item in modules.values():
                if isinstance(item, dict):
                    return item
    return None


def parse_tiktok_html(html: str, url: str, platform: str = "tiktok") -> ScrapedDoc | None:
    item = _find_item_struct(html)
    if item is None:
        return None

    author = item.get("author") or {}
    stats = item.get("stats") or item.get("statsV2") or {}
    video = item.get("video") or {}
    music = item.get("music") or {}

    media: list[Media] = []
    play = video.get("playAddr")
    if play:
        media.append(Media(type="video", url=play))
    for cover_key in ("cover", "originCover", "dynamicCover"):
        cover = video.get(cover_key)
        if cover:
            media.append(Media(type="image", url=cover))
            break
    if music.get("playUrl"):
        media.append(Media(type="audio", url=music["playUrl"]))

    created = item.get("createTime")
    desc = item.get("desc")

    return ScrapedDoc(
        url=url,
        host="tiktok.com",
        kind="video",
        platform=platform,
        title=(desc or "")[:80] or None,
        text=desc or None,
        author={
            "name": author.get("nickname"),
            "handle": author.get("uniqueId"),
            "url": f"https://www.tiktok.com/@{author.get('uniqueId')}" if author.get("uniqueId") else None,
        },
        published_at=iso_from_epoch(created),
        stats={
            "like_count": stats.get("diggCount"),
            "comment_count": stats.get("commentCount"),
            "share_count": stats.get("shareCount"),
            "play_count": stats.get("playCount"),
            "collect_count": stats.get("collectCount"),
        },
        media=media[:10],
        extra={
            "video_id": item.get("id"),
            "duration_seconds": video.get("duration"),
            "music": {"title": music.get("title"), "artist": music.get("title")},
            "duet_info": bool(item.get("duetInfo")),
        },
        tier_used=5,
    )


class TikTokAdapter(Adapter):
    platform = "tiktok"

    def matches(self, url: str) -> bool:
        return self._host_is(url, *_TT_HOSTS) and bool(_VIDEO_RE.search(url))

    def scrape(self, url: str, ctx: AdapterContext, limit: int = 25) -> ScrapedDoc | None:
        ctx.log(f"GET {url} (hydration blob)")
        try:
            result = ctx.get(url)
        except Exception as e:  # noqa: BLE001
            ctx.log(f"fetch failed: {e}")
            return None
        doc = parse_tiktok_html(result.text, url)
        if doc is None:
            ctx.log("no hydration blob found — falling back to generic pipeline")
        return doc


ADAPTER = TikTokAdapter()