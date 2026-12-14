"""YouTube adapter via yt-dlp metadata extraction (PLAN.md §5).

Uses yt-dlp's `--dump-json` equivalent in-process: full metadata
(title, channel, views, duration, captions, formats) without downloading.
yt-dlp is an optional dependency (`pip install scrape-anything[social]`);
when missing, `matches()` still claims the URL but `scrape()` returns None
so the generic pipeline (JSON-LD VideoObject on the watch page) takes over.

Supports youtube.com/watch, youtu.be/ID, shorts/, and channel/video lists.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from ..models import Media, ScrapedDoc
from .base import Adapter, AdapterContext

_YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com", "www.youtube-nocookie.com")
_VIDEO_ID_RE = re.compile(
    r"(?:watch\?(?:.*&)?v=|youtu\.be/|/shorts/|/embed/|/v/)([A-Za-z0-9_-]{11})"
)


def has_yt_dlp() -> bool:
    try:
        import yt_dlp  # noqa: F401

        return True
    except ImportError:
        return False


def parse_info(info: dict, url: str, platform: str = "youtube") -> ScrapedDoc:
    """Normalize a yt-dlp info dict into a ScrapedDoc."""
    upload_date = info.get("upload_date") or info.get("timestamp")
    published = None
    if isinstance(upload_date, str) and re.fullmatch(r"\d{8}", upload_date):
        published = datetime.strptime(upload_date, "%Y%m%d").isoformat(timespec="seconds")
    elif isinstance(upload_date, (int, float)):
        published = datetime.fromtimestamp(upload_date).isoformat(timespec="seconds")

    media: list[Media] = []
    video_url = info.get("url")
    if isinstance(video_url, str) and video_url.startswith("http"):
        media.append(Media(type="video", url=video_url))
    for thumb in info.get("thumbnails") or []:
        if isinstance(thumb, dict) and thumb.get("url"):
            media.append(Media(type="image", url=str(thumb["url"])))
    if info.get("thumbnail"):
        media.insert(0, Media(type="image", url=str(info["thumbnail"])))

    channel = info.get("channel") or info.get("uploader")
    channel_url = info.get("channel_url") or info.get("uploader_url")

    return ScrapedDoc(
        url=url,
        host="youtube.com",
        kind="video",
        platform=platform,
        title=info.get("title"),
        text=info.get("description") or None,
        author={"name": channel, "url": channel_url} if (channel or channel_url) else {},
        published_at=published,
        stats={
            "view_count": info.get("view_count"),
            "like_count": info.get("like_count"),
            "comment_count": info.get("comment_count"),
            "duration_seconds": info.get("duration"),
        },
        media=media[:20],
        extra={
            "video_id": info.get("id"),
            "channel_id": info.get("channel_id"),
            "duration_string": info.get("duration_string"),
            "is_live": info.get("is_live"),
            "availability": info.get("availability"),
            "subtitles": sorted((info.get("subtitles") or {}).keys())[:20],
            "format_count": len(info.get("formats") or []),
        },
        tier_used=5,
    )


class YouTubeAdapter(Adapter):
    platform = "youtube"

    def matches(self, url: str) -> bool:
        if not self._host_is(url, *_YT_HOSTS):
            return False
        # only claim videos, not search/browse pages
        return bool(_VIDEO_ID_RE.search(url)) or "/watch" in url

    def scrape(self, url: str, ctx: AdapterContext, limit: int = 25) -> ScrapedDoc | None:
        if not has_yt_dlp():
            ctx.log("yt-dlp not installed — falling back to generic pipeline")
            return None
        import yt_dlp

        opts: dict[str, Any] = {
            "skip_download": True,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": 20,
            "extract_flat": False,
        }
        ctx.log(f"yt-dlp dump-json: {url}")
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as e:  # noqa: BLE001 — yt-dlp raises many types
            ctx.log(f"yt-dlp failed: {e}")
            return None
        if info is None:
            return None
        # playlist entries: take the first video
        if info.get("_type") == "playlist" and info.get("entries"):
            first = next((e for e in info["entries"] if e), None)
            if first is None:
                return None
            if "_type" not in first and first.get("url"):
                with yt_dlp.YoutubeDL(opts) as ydl:
                    first = ydl.extract_info(first["url"], download=False)
            info = first
        return parse_info(info, url)


ADAPTER = YouTubeAdapter()