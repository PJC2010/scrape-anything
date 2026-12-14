"""Bluesky adapter: public AT Protocol XRPC API (no auth required).

Endpoint: https://public.api.bsky.app/xrpc/...

Supported:
  bsky.app/profile/<handle-or-did>/post/<rkey>   → post thread (root + replies)
  bsky.app/profile/<handle-or-did>               → profile

Handles are resolved to DIDs via `com.atproto.identity.resolveHandle`;
`did:plc:...` identifiers are used as-is.
"""

from __future__ import annotations

import re
from typing import Any

from ..models import Media, ScrapedDoc
from .base import Adapter, AdapterContext

_BSKY_HOSTS = ("bsky.app", "www.bsky.app", "staging.bsky.app")
_XRPC = "https://public.api.bsky.app/xrpc"
_POST_RE = re.compile(r"/profile/(?P<actor>[^/]+)/post/(?P<rkey>[A-Za-z0-9]+)")
_PROFILE_RE = re.compile(r"/profile/(?P<actor>[^/?#]+)")


def parse_thread(thread_data: dict, url: str, platform: str = "bluesky") -> ScrapedDoc:
    """Normalize an app.bsky.feed.getPostThread (depth≥1) payload."""
    thread = thread_data.get("thread") or {}
    post = thread.get("post") or {}
    record = post.get("record") or {}
    author = post.get("author") or {}
    embed = post.get("embed") or {}

    media: list[Media] = []
    images = (((embed.get("images") or [])))
    for img in images:
        alt = img.get("alt")
        full = (img.get("fullsize") or {}).get("url") or (img.get("thumb") or {}).get("url")
        if full:
            media.append(Media(type="image", url=full))
    external = embed.get("external")
    if isinstance(external, dict) and external.get("uri"):
        media.append(Media(type="image", url=external["uri"]))  # card preview
    view = embed.get("record") or {}
    view_embed = view.get("embed") or {}
    for img in view_embed.get("images") or []:
        full = (img.get("fullsize") or {}).get("url")
        if full:
            media.append(Media(type="image", url=full))
    view_video = view_embed.get("video") or (view.get("embed") or {}).get("external")
    if isinstance(view_video, dict) and view_video.get("playlist"):
        media.append(Media(type="video", url=view_video["playlist"]))

    replies = [
        {
            "author": (r.get("post", {}).get("author") or {}).get("handle"),
            "text": (r.get("post", {}).get("record") or {}).get("text"),
        }
        for r in (thread_data.get("thread", {}).get("replies") or [])[:20]
        if isinstance(r, dict)
    ]

    uri = post.get("uri") or ""
    return ScrapedDoc(
        url=url,
        host="bsky.app",
        kind="post",
        platform=platform,
        title=(record.get("text") or "")[:80] or None,
        text=record.get("text"),
        author={
            "name": author.get("displayName") or author.get("handle"),
            "handle": author.get("handle"),
            "did": author.get("did"),
        },
        published_at=record.get("createdAt") or post.get("indexedAt"),
        stats={
            "like_count": post.get("likeCount"),
            "repost_count": post.get("repostCount"),
            "reply_count": post.get("replyCount"),
        },
        media=media[:10],
        extra={
            "uri": uri,
            "cid": post.get("cid"),
            "reply_to": (record.get("reply") or {}).get("root", {}).get("uri") if isinstance(record.get("reply"), dict) else None,
            "replies": replies,
        },
        tier_used=5,
    )


def parse_profile(profile_data: dict, url: str, platform: str = "bluesky") -> ScrapedDoc:
    profile = profile_data.get("profile") or {}
    counts = profile_data.get("counts") or {}
    return ScrapedDoc(
        url=url,
        host="bsky.app",
        kind="profile",
        platform=platform,
        title=profile.get("displayName") or profile.get("handle"),
        text=profile.get("description"),
        author={
            "name": profile.get("displayName"),
            "handle": profile.get("handle"),
            "did": profile.get("did"),
        },
        published_at=profile.get("createdAt"),
        stats={
            "post_count": counts.get("postsCount"),
            "follower_count": counts.get("followersCount"),
            "following_count": counts.get("followsCount"),
        },
        extra={
            "avatar": profile.get("avatar"),
            "banner": profile.get("banner"),
            "display_name": profile.get("displayName"),
        },
        tier_used=5,
    )


class BlueskyAdapter(Adapter):
    platform = "bluesky"

    def matches(self, url: str) -> bool:
        if not self._host_is(url, *_BSKY_HOSTS):
            return False
        path = url.split("bsky.app", 1)[-1]
        return bool(_POST_RE.search(path) or _PROFILE_RE.search(path))

    def _resolve_did(self, ctx: AdapterContext, actor: str) -> str:
        if actor.startswith("did:"):
            return actor
        data = ctx.get_json(f"{_XRPC}/com.atproto.identity.resolveHandle?handle={actor}")
        did = data.get("did")
        if not did:
            raise ValueError(f"could not resolve handle {actor}")
        return str(did)

    def scrape(self, url: str, ctx: AdapterContext, limit: int = 25) -> ScrapedDoc | None:
        path = url.split("bsky.app", 1)[-1]
        m = _POST_RE.search(path)
        if m:
            actor, rkey = m.group("actor"), m.group("rkey")
            did = self._resolve_did(ctx, actor)
            uri = f"at://{did}/app.bsky.feed.post/{rkey}"
            from urllib.parse import quote

            data = ctx.get_json(
                f"{_XRPC}/app.bsky.feed.getPostThread?uri={quote(uri, safe='')}&depth=2"
                f"&parentHeight=1"
            )
            if not (data.get("thread") or {}).get("post"):
                return None
            return parse_thread(data, url)

        m = _PROFILE_RE.search(path)
        if m:
            did = self._resolve_did(ctx, m.group("actor"))
            from urllib.parse import quote

            # getProfile returns profile + counts in one call
            data = ctx.get_json(f"{_XRPC}/app.bsky.feed.getProfile?actor={quote(did, safe='')}")
            if not data.get("profile"):
                return None
            return parse_profile(data, url)
        return None


ADAPTER = BlueskyAdapter()