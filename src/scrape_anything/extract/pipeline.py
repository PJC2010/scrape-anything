"""Generic HTML extraction pipeline (M1 version).

Order of attack (cheapest/most reliable first, per PLAN.md §4):
  1. structured-data sniffing: JSON-LD, OpenGraph, <title>
  2. generic body/text extraction via selectolax
Site-specific adapters (M5) slot in before step 2.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from ..models import Media, ScrapedDoc

_STRIP_TAGS = ("script", "style", "noscript", "iframe", "svg", "nav", "footer", "form")
_BLOCK_TAGS = ("p", "div", "section", "article", "li", "h1", "h2", "h3", "h4", "br", "tr")


def _meta(parser: HTMLParser, *names: str) -> str | None:
    for name in names:
        node = parser.css_first(f'meta[property="{name}"]') or parser.css_first(
            f'meta[name="{name}"]'
        )
        if node is not None:
            val = node.attributes.get("content")
            if val:
                return val.strip()
    return None


def _jsonld_blocks(parser: HTMLParser) -> list[dict]:
    out: list[dict] = []
    for node in parser.css("script[type='application/ld+json']"):
        try:
            data = json.loads(node.text(deep=False) or "")
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(data, list):
            out.extend(d for d in data if isinstance(d, dict))
        elif isinstance(data, dict):
            out.append(data)
            # @graph containers
            graph = data.get("@graph")
            if isinstance(graph, list):
                out.extend(g for g in graph if isinstance(g, dict))
    return out


def extract_text(html: str) -> str:
    """Extract readable text: strip script/style/nav blocks, collapse whitespace."""
    cleaned = html
    for tag in _STRIP_TAGS:
        cleaned = re.sub(
            rf"<{tag}\b[^>]*>.*?</{tag}\s*>", " ", cleaned, flags=re.IGNORECASE | re.DOTALL
        )
        cleaned = re.sub(rf"<{tag}\b[^>]*/?>", " ", cleaned, flags=re.IGNORECASE)
    # remove comments
    cleaned = re.sub(r"<!--.*?-->", " ", cleaned, flags=re.DOTALL)
    # block tags become newlines
    for tag in _BLOCK_TAGS:
        cleaned = re.sub(rf"</?{tag}\b[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
    # strip remaining tags
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    # unescape common entities
    for ent, ch in (
        ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'),
        ("&#39;", "'"), ("&nbsp;", " "), ("&apos;", "'"),
    ):
        cleaned = cleaned.replace(ent, ch)
    cleaned = re.sub(r"&#\d+;", " ", cleaned)
    # collapse whitespace
    cleaned = re.sub(r"[ \t\r\f\v]+", " ", cleaned)
    cleaned = re.sub(r"\n\s*", "\n", cleaned)
    cleaned = re.sub(r"\n{2,}", "\n\n", cleaned)
    return cleaned.strip()


def extract_html(html: str, url: str = "", status: int = 200) -> ScrapedDoc:
    """Turn raw HTML + URL into a normalized ScrapedDoc."""
    parser = HTMLParser(html)
    from urllib.parse import urlparse

    host = urlparse(url).netloc if url else None

    title = _meta(parser, "og:title", "twitter:title")
    if not title:
        t = parser.css_first("title")
        title = t.text(strip=True) if t else None
    description = _meta(parser, "og:description", "twitter:description", "description")
    og_type = _meta(parser, "og:type")

    doc = ScrapedDoc(
        url=url,
        host=host or "",
        kind="article" if og_type in ("article", "article:author") else "page",
        title=title,
        text=extract_text(html) if html else None,
        extra={"description": description} if description else {},
        tier_used=1,
    )

    # JSON-LD structured data (articles, products, recipes, ...)
    ld = _jsonld_blocks(parser)
    if ld:
        doc.extra["jsonld"] = ld
        for block in ld:
            t = block.get("@type", "")
            types = t if isinstance(t, list) else [t]
            if any(x in ("Article", "NewsArticle", "BlogPosting") for x in types):
                doc.kind = "article"
                if block.get("headline") and not doc.title:
                    doc.title = block["headline"]
                author = block.get("author")
                if isinstance(author, dict):
                    doc.author = {"name": author.get("name")}
                elif isinstance(author, list) and author and isinstance(author[0], dict):
                    doc.author = {"name": author[0].get("name")}
                date = block.get("datePublished")
                if isinstance(date, str):
                    doc.published_at = date

    # OpenGraph image
    og_image = _meta(parser, "og:image", "twitter:image")
    if og_image:
        doc.media.append(Media(type="image", url=urljoin(url, og_image) if url else og_image))

    # Internal + notable external links
    seen: set[str] = set()
    for a in parser.css("a[href]"):
        href = a.attributes.get("href", "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        absolute = urljoin(url, href) if url else href
        if absolute in seen:
            continue
        seen.add(absolute)
    doc.links = sorted(seen)[:200]

    # Tables
    tables = parser.css("table")
    if tables:
        doc.extra["table_count"] = len(tables)

    return doc