"""X/Twitter adapter: guest-token GraphQL, syndication-CDN fallback.

Anonymous access strategy (PLAN.md §5, "native-first, fallback-second"):
  1. `cdn.syndication.twimg.com/tweet-result` — the embed API. No auth at
     all; the `token` is derived deterministically from the tweet id
     (the same JS algorithm the embed widget uses). One GET, no handshake.
  2. GraphQL `TweetResultByRestId` with a guest token (activated via the
     public web bearer). Heavier; for tweets syndication won't serve.
     Query IDs rotate — when they all 404, runtime discovery from the
     x.com JS bundle is the next step (twikit-style).
  3. Give up → None → the generic pipeline / browser tier handles the page.

Account-pool login (cookies) is a later milestone; anonymous covers most
public-post reads at low volume.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from typing import Any
from urllib.parse import quote

from ..models import Media, ScrapedDoc
from .base import Adapter, AdapterContext, AdapterError, iso_from_epoch

_X_HOSTS = ("twitter.com", "x.com", "mobile.twitter.com", "mobile.x.com", "fxtwitter.com", "fixupx.com")
_STATUS_RE = re.compile(r"/status(?:es)?/(?P<id>\d{8,25})")

# Public web bearer token (shipped in twitter's web bundle; stable for years)
WEB_BEARER = (
    "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs"
    "%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)

# TweetResultByRestId query ids, newest first (they rotate; try each).
_GQL_QUERY_IDS = (
    "VDZRmaBtmd4s0Mgg9kLlLlQ",
    "C4dPBKVGFvWNzHtqkaW1sQ",
    "dcbYkMbBJE3sXfd5-5bRrA",
)

_GQL_FEATURES = {
    "rweb_video_screen_enabled": False,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "premium_content_api_read_enabled": False,
    "responsive_web_enhance_cards_enabled": False,
}


def extract_tweet_id(url: str) -> str | None:
    m = _STATUS_RE.search(url)
    return m.group("id") if m else None


def syndication_token(tweet_id: str) -> str:
    """Reproduce JS `(id / 1e15 * Math.PI).toString(36).replace(/(0+|\\.)/g,'')`."""
    value = (int(tweet_id) / 1e15) * math.pi
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    ip = int(value)
    frac = value - ip
    out = ""
    while ip:
        out = digits[ip % 36] + out
        ip //= 36
    out += "."
    for _ in range(11):
        frac *= 36
        d = int(frac)
        out += digits[d]
        frac -= d
    return re.sub(r"(0+|\.)", "", out)


def parse_tweet_result(data: dict, url: str, platform: str = "x") -> ScrapedDoc:
    """Normalize either a syndication tweet-result or unwrapped GraphQL
    legacy payload (same field names: legacy is the superset)."""
    # GraphQL wraps: data.tweetResult.result.{legacy,core,user_result,...}
    if "tweetResult" in data:
        result = (data.get("tweetResult") or {}).get("result") or {}
        data = result.get("legacy") or {}
        user_result = ((result.get("core") or {}).get("user_results") or {}).get("result") or {}
        legacy_user = user_result.get("legacy") or {}
        syndication_user = None
    else:
        legacy_user = None
        syndication_user = data.get("user") or {}

    if legacy_user:
        author_name = legacy_user.get("name")
        handle = legacy_user.get("screen_name")
    elif syndication_user:
        author_name = syndication_user.get("name")
        handle = syndication_user.get("screen_name")
    else:
        author_name = handle = None

    created = data.get("created_at")
    published = None
    if isinstance(created, str):
        # two formats seen in the wild: RFC-style (GraphQL legacy) and ISO
        # (syndication CDN, e.g. "2006-03-21T20:50:14.000Z")
        try:
            published = datetime.fromisoformat(created.replace("Z", "+00:00")).isoformat(
                timespec="seconds"
            )
        except ValueError:
            try:
                published = datetime.strptime(created, "%a %b %d %H:%M:%S %z %Y").isoformat(
                    timespec="seconds"
                )
            except ValueError:
                published = None
    elif isinstance(created, (int, float)):
        published = iso_from_epoch(created / 1000.0)

    media: list[Media] = []
    for detail in data.get("mediaDetails") or []:
        murl = detail.get("media_url_https")
        if not murl:
            continue
        mtype = "video" if detail.get("type") in ("video", "animated_gif") else "image"
        media.append(Media(type=mtype, url=murl))
    for photo in data.get("photos") or []:
        if photo.get("url"):
            media.append(Media(type="image", url=photo["url"]))

    text = data.get("full_text") or data.get("text")

    return ScrapedDoc(
        url=url,
        host="x.com",
        kind="post",
        platform=platform,
        title=(text or "")[:80] or None,
        text=text,
        author={"name": author_name, "handle": handle} if (author_name or handle) else {},
        published_at=published,
        stats={
            "like_count": data.get("favorite_count"),
            "reply_count": data.get("conversation_count"),
            "retweet_count": data.get("retweet_count"),
        },
        media=media[:10],
        extra={
            "tweet_id": data.get("id_str") or str(data.get("id") or ""),
            "lang": data.get("lang"),
            "in_reply_to": data.get("in_reply_to_screen_name"),
            "source": data.get("source"),
            "possibly_sensitive": data.get("possibly_sensitive"),
        },
        tier_used=5,
    )


class TwitterAdapter(Adapter):
    platform = "x"

    def matches(self, url: str) -> bool:
        return self._host_is(url, *_X_HOSTS) and extract_tweet_id(url) is not None

    # -- primary: guest-token GraphQL --------------------------------------

    def _guest_token(self, ctx: AdapterContext) -> str | None:
        try:
            data = ctx.post_json(
                "https://api.twitter.com/1.1/guest/activate.json",
                payload={},
                headers={"Authorization": f"Bearer {WEB_BEARER}"},
            )
            token = data.get("guest_token")
            return str(token) if token else None
        except Exception as e:  # noqa: BLE001
            ctx.log(f"guest activation failed: {e}")
            return None

    def _graphql_tweet(self, ctx: AdapterContext, tweet_id: str, guest_token: str) -> dict | None:
        variables = {
            "tweetId": tweet_id,
            "withCommunity": False,
            "includePromotedContent": False,
            "withVoice": False,
        }
        headers = {
            "Authorization": f"Bearer {WEB_BEARER}",
            "x-guest-token": guest_token,
        }
        for qid in _GQL_QUERY_IDS:
            api = (
                f"https://api.twitter.com/graphql/{qid}/TweetResultByRestId"
                f"?variables={quote(_dumps(variables))}"
                f"&features={quote(_dumps(_GQL_FEATURES))}"
            )
            try:
                ctx.log(f"GraphQL {qid[:8]}… for {tweet_id}")
                data = ctx.get_json(api, headers=headers)
                if isinstance(data, dict):
                    inner = data.get("data") or data
                    tr = inner.get("tweetResult")
                    if isinstance(tr, dict) and tr.get("result"):
                        return inner
            except Exception as e:  # noqa: BLE001 — try the next query id
                ctx.log(f"GraphQL {qid[:8]}… failed: {e}")
                continue
        return None

    # -- fallback: syndication CDN ------------------------------------------

    def _syndication_tweet(self, ctx: AdapterContext, tweet_id: str) -> dict | None:
        api = f"https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}&token={syndication_token(tweet_id)}&lang=en"
        try:
            ctx.log(f"syndication for {tweet_id}")
            result = ctx.fetch(api)
            if result.status >= 400:
                return None
            data = _parse_json_lenient(result, api)
            if isinstance(data, dict) and (data.get("text") or data.get("legacy")):
                return data
        except Exception as e:  # noqa: BLE001
            ctx.log(f"syndication failed: {e}")
        return None

    def scrape(self, url: str, ctx: AdapterContext, limit: int = 25) -> ScrapedDoc | None:
        tweet_id = extract_tweet_id(url)
        if tweet_id is None:
            return None
        # syndication first: no auth handshake, one GET, works for the
        # overwhelming majority of public tweets. GraphQL (guest token) is
        # the heavier secondary path for tweets syndication won't serve.
        data = self._syndication_tweet(ctx, tweet_id)
        if data:
            return parse_tweet_result(data, url)
        guest = self._guest_token(ctx)
        if guest:
            data = self._graphql_tweet(ctx, tweet_id, guest)
            if data:
                return parse_tweet_result(data, url)
        return None


def _dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def _parse_json_lenient(result, url: str) -> Any:
    try:
        return json.loads(result.text)
    except json.JSONDecodeError:
        # GraphQL sometimes wraps JSON in a while(1) guard or returns JSONP
        m = re.search(r"[\[{].*[\]}]", result.text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
        raise AdapterError(f"{url}: unparseable JSON response")


ADAPTER = TwitterAdapter()