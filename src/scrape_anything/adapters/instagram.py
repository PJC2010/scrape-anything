"""Instagram adapter: embedded structured data from the public web page.

Anonymous Instagram is the hardest social target (login walls, aggressive
throttling). This adapter is deliberately best-effort:

  1. Fetch the post page through the escalation engine (browser tier can
     break through where plain HTTP can't).
  2. Parse embedded JSON-LD (`SocialMediaPosting`/`ImageObject`/`VideoObject`)
     and OpenGraph meta, which Instagram still emits for crawlers.
  3. If nothing usable is found (login wall), return None → the generic
     pipeline handles it, and M6's cookie pool / recipe healing can improve
     this later.
"""

from __future__ import annotations

import json
import re
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from ..models import Media, ScrapedDoc
from .base import Adapter, AdapterContext

_IG_HOSTS = ("instagram.com", "www.instagram.com")
_POST_RE = re.compile(r"^/(?:p|reel|reels|tv)/(?P<code>[A-Za-z0-9_-]+)")

_BLOB_RE = re.compile(
    r'<script[^>]+type="application/(?:json|ld\+json)"[^>]*>(.*?)</script>',
    re.DOTALL,
)


def parse_instagram_html(html: str, url: str, platform: str = "instagram") -> ScrapedDoc | None:
    """Extract whatever embedded structured data the page carries."""
    parser = LexborHTMLParser(html)

    def meta(*names: str) -> str | None:
        for name in names:
            node = parser.css_first(f'meta[property="{name}"]') or parser.css_first(
                f'meta[name="{name}"]'
            )
            if node is not None:
                val = (node.attributes.get("content") or "").strip()
                if val:
                    return val
        return None

    og_title = meta("og:title", "twitter:title")
    title: str | None = None  # JSON-LD headline wins over generic og:title
    description = meta("og:description", "meta description", "description")
    og_image = meta("og:image", "twitter:image")

    # JSON-LD blocks
    ld_blocks: list[dict] = []
    for node in parser.css("script[type='application/ld+json']"):
        try:
            data = json.loads(node.text(deep=False) or "")
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(data, list):
            ld_blocks.extend(d for d in data if isinstance(d, dict))
        elif isinstance(data, dict):
            ld_blocks.append(data)
            graph = data.get("@graph")
            if isinstance(graph, list):
                ld_blocks.extend(g for g in graph if isinstance(g, dict))

    text = None
    author: dict[str, Any] = {}
    published = None
    for block in ld_blocks:
        types = block.get("@type", "")
        types = types if isinstance(types, list) else [types]
        if not any(
            t in ("SocialMediaPosting", "Article", "NewsArticle", "ImageObject", "VideoObject")
            for t in types
        ):
            continue
        caption = block.get("articleBody") or block.get("caption")
        if isinstance(caption, str) and caption.strip():
            text = caption.strip()
        if not title and block.get("headline"):
            title = block["headline"]
        a = block.get("author")
        if isinstance(a, dict):
            author = {"name": a.get("name"), "url": a.get("url")}
        elif isinstance(a, list) and a and isinstance(a[0], dict):
            author = {"name": a[0].get("name"), "url": a[0].get("url")}
        if not published and block.get("datePublished"):
            published = block["datePublished"]
    if title is None:
        title = og_title

    media: list[Media] = []
    if og_image:
        media.append(Media(type="image", url=og_image))
    # embedded video/image urls from any blob
    blob_text = " ".join(
        (node.text(deep=False) or "") for node in parser.css("script[type='application/json']")
    )
    for m in re.finditer(r'"(?:video_url|contentUrl|url)"\s*:\s*"(https:[^"]+?)"', blob_text):
        u = m.group(1).replace("\\/", "/")
        if any(u == existing.url for existing in media):
            continue
        mtype = "video" if re.search(r"\.(mp4|mov|m3u8)(\?|$)", u, re.I) else "image"
        if "instagram" in u or "cdninstagram" in u or "fbcdn" in u:
            media.append(Media(type=mtype, url=u))

    author_name = author.get("name") if author else None
    if not (title or text or author_name):
        return None  # login wall / nothing usable → generic pipeline

    if not title and text:
        title = text[:80]

    return ScrapedDoc(
        url=url,
        host="instagram.com",
        kind="post",
        platform=platform,
        title=title,
        text=text,
        author={k: v for k, v in author.items() if v} if author else {},
        published_at=published,
        media=media[:10],
        extra={"description": description, "og_type": meta("og:type")},
        tier_used=5,
    )


class InstagramAdapter(Adapter):
    platform = "instagram"

    def matches(self, url: str) -> bool:
        if not self._host_is(url, *_IG_HOSTS):
            return False
        path = url.split("instagram.com", 1)[-1]
        return bool(_POST_RE.match(path))

    def scrape(self, url: str, ctx: AdapterContext, limit: int = 25) -> ScrapedDoc | None:
        ctx.log(f"GET {url} (embedded structured data)")
        try:
            result = ctx.get(url)
        except Exception as e:  # noqa: BLE001
            ctx.log(f"fetch failed: {e}")
            return None
        doc = parse_instagram_html(result.text, url)
        if doc is None:
            ctx.log("no usable embedded data — falling back to generic pipeline")
        return doc


ADAPTER = InstagramAdapter()