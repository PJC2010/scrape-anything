"""Reddit adapter: public `.json` API (PLAN.md §5).

No auth needed. Appending `.json` to a post URL returns
`[link_listing, comment_listing]`; appending it to `/r/<sub>` or
`/user/<name>` returns a paginated listing. Reddit blocks some datacenter
IPs — fetches go through the escalation engine (proxy/browser tiers) like
any other host.

Supported URL shapes:
  https://reddit.com/r/<sub>/comments/<id>/<slug>/…   → post + top comments
  https://reddit.com/r/<sub>/                          → listing of posts
  https://reddit.com/user/<name>/                      → user's post listing
"""

from __future__ import annotations

import re
from typing import Any

from ..models import Media, ScrapedDoc
from .base import Adapter, AdapterContext, AdapterError, iso_from_epoch

_REDDIT_HOSTS = ("reddit.com", "old.reddit.com", "np.reddit.com")
_POST_RE = re.compile(r"/comments/(?P<id>[a-z0-9]{5,11})", re.IGNORECASE)
_SUB_RE = re.compile(r"^/?(?:r/(?P<sub>[^/]+))/?$", re.IGNORECASE)
_USER_RE = re.compile(r"^/(?:(?:user|u)/(?P<user>[^/]+))/?$", re.IGNORECASE)


def _listing_children(data: Any) -> list[dict]:
    """Children of a .json listing payload, tolerating both shapes."""
    if isinstance(data, list):
        for block in data:
            if isinstance(block, dict) and block.get("kind") == "Listing":
                kids = block.get("data", {}).get("children", [])
                if isinstance(kids, list):
                    return [k for k in kids if isinstance(k, dict)]
    elif isinstance(data, dict) and data.get("kind") == "Listing":
        kids = data.get("data", {}).get("children", [])
        return [k for k in kids if isinstance(k, dict)]
    return []


def parse_post(data: Any, url: str, platform: str = "reddit") -> ScrapedDoc:
    """Parse a `[link_listing, comment_listing]` .json payload into a doc."""
    host = "reddit.com"
    link_data: dict = {}
    comments: list[dict] = []
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, dict) and first.get("kind") == "Listing":
            kids = first.get("data", {}).get("children", [])
            if kids and isinstance(kids[0], dict):
                link_data = kids[0].get("data", {})
        if len(data) > 1 and isinstance(data[1], dict):
            kids = data[1].get("data", {}).get("children") or []
            comments = [k for k in kids if isinstance(k, dict)]
    elif isinstance(data, dict):
        link_data = data.get("data", data)

    d = link_data if isinstance(link_data, dict) else {}
    subreddit = d.get("subreddit")
    author = d.get("author")
    if isinstance(author, dict):
        author = author.get("name")
    elif not isinstance(author, str):
        author = None

    media: list[Media] = []
    preview = d.get("preview") or {}
    for child in (preview.get("images") or [{}])[0].get("source_list") or []:
        if child.get("url"):
            media.append(Media(type="image", url=str(child["url"]).replace("&amp;", "&")))
    if not media:
        overridden = d.get("url_overridden_by_dest") or d.get("url") or ""
        if isinstance(overridden, str) and re.search(r"\.(jpe?g|png|gif|webp)(\?|$)", overridden, re.I):
            media.append(Media(type="image", url=overridden))

    doc_kwargs: dict[str, Any] = {
        "kind": "post",
        "platform": platform,
        "title": d.get("title"),
        "text": d.get("selftext") or None,
        "author": {"name": author, "url": f"https://www.reddit.com/user/{author}"} if author else {},
        "published_at": iso_from_epoch(d.get("created_utc")),
        "stats": {
            "score": d.get("score"),
            "ups": d.get("ups"),
            "upvote_ratio": d.get("upvote_ratio"),
            "num_comments": d.get("num_comments"),
            "subreddit": subreddit,
        },
        "media": media,
        "extra": {
            "subreddit": subreddit,
            "permalink": d.get("permalink"),
            "flair": d.get("link_flair_text"),
            "nsfw": d.get("over_18"),
            "is_self": d.get("is_self"),
            "top_comments": [
                {
                    "author": (c.get("data", {}).get("author") if isinstance(c, dict) else None),
                    "body": (c.get("data", {}).get("body") if isinstance(c, dict) else None),
                    "score": (c.get("data", {}).get("score") if isinstance(c, dict) else None),
                }
                for c in comments[:20]
            ],
        },
    }
    doc_kwargs = {k: v for k, v in doc_kwargs.items() if v not in (None, {}, [])}
    return ScrapedDoc(url=url, host=host, tier_used=5, **doc_kwargs)


def parse_listing(data: Any, url: str, limit: int, platform: str = "reddit") -> ScrapedDoc:
    """Parse a subreddit/user listing into a listing doc with items in extra."""
    items: list[dict] = []
    for child in _listing_children(data):
        d = child.get("data", {})
        if not isinstance(d, dict) or d.get("stickied"):
            continue
        items.append(
            {
                "id": d.get("id") or d.get("name"),
                "title": d.get("title"),
                "author": d.get("author"),
                "score": d.get("score"),
                "num_comments": d.get("num_comments"),
                "permalink": d.get("permalink"),
                "url": f"https://www.reddit.com{d.get('permalink')}" if d.get("permalink") else None,
                "created_utc": iso_from_epoch(d.get("created_utc")),
                "flair": d.get("link_flair_text"),
            }
        )
        if len(items) >= limit:
            break
    return ScrapedDoc(
        url=url,
        host="reddit.com",
        kind="listing",
        platform=platform,
        title=f"reddit listing ({len(items)} items)",
        text=f"{len(items)} items",
        links=[i["url"] for i in items if i.get("url")],
        extra={"items": items, "after": (data[0].get("data", {}) or {}).get("after") if isinstance(data, list) and data else None},
        tier_used=5,
    )


class RedditAdapter(Adapter):
    platform = "reddit"

    def matches(self, url: str) -> bool:
        if not self._host_is(url, *_REDDIT_HOSTS):
            return False
        path = url.split("reddit.com", 1)[-1] if "reddit.com" in url else ""
        # any reddit URL: post threads, subreddits, users
        return bool(_POST_RE.search(path) or _SUB_RE.match(path) or _USER_RE.match(path))

    def scrape(self, url: str, ctx: AdapterContext, limit: int = 25) -> ScrapedDoc | None:
        parsed = url.split("reddit.com", 1)[-1].split("?", 1)[0]
        api = f"https://www.reddit.com{parsed.rstrip('/')}.json?raw_json=1"
        if _POST_RE.search(parsed):
            api += f"&limit={min(max(limit, 5), 100)}&sort=top&depth=1"
        else:
            api += f"&limit={min(limit, 100)}"
        ctx.log(f"GET {api}")
        data = ctx.get_json(api)
        if _POST_RE.search(parsed):
            return parse_post(data, url)
        return parse_listing(data, url, limit)


ADAPTER = RedditAdapter()