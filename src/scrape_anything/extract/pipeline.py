"""Generic HTML extraction pipeline (M4 version).

Order of attack (cheapest/most reliable first, per PLAN.md §4):
  1. structured-data sniffing: JSON-LD, OpenGraph, <title>
  2. readability-style body extraction (text-density scoring)
  3. table + media extraction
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


_BODY_SELECTORS = (
    "article, main, [role=main], "
    "#content, #main, .content, .main, .post, .article, .entry-content, .post-content, "
    ".article-body, .article__body, .story-body, .td-post-content, "
    "section, div"
)


def selector_text(html: str, selector: str) -> str | None:
    """Apply a recipe selector: the text of the BEST-matching node.

    A selector like `div.col-md-8` can match several containers (header,
    content…); we take the longest readable text, mirroring how the
    heuristic picks its winner, so recipes stay valid across layouts.
    """
    try:
        parser = HTMLParser(html)
        best = None
        for node in parser.css(selector):
            try:
                text = extract_text(node.html or "")
            except Exception:  # noqa: BLE001
                continue
            if best is None or len(text) > len(best):
                best = text
        return best
    except Exception:  # noqa: BLE001 — invalid selector syntax
        return None


def selector_for(node) -> str | None:
    """Stable-ish CSS selector for a selectolax node (for recipes)."""
    try:
        attrs = node.attributes or {}
        if attrs.get("id"):
            return f"{node.tag}#{attrs['id']}"
        cls = (attrs.get("class") or "").split()
        if cls:
            return f"{node.tag}.{cls[0]}"
        return node.tag
    except Exception:  # noqa: BLE001
        return None


def _best_body_node(html: str):
    """Score candidate containers; return (best_node, score)."""
    parser = HTMLParser(html)
    best_node = None
    best_score = 0.0
    for node in parser.css(_BODY_SELECTORS):
        try:
            text = node.text(deep=True, separator=" ") or ""
        except TypeError:
            text = node.text(strip=True) or ""
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) < 120:
            continue
        link_text_len = 0
        for a in node.css("a"):
            try:
                link_text_len += len(a.text(strip=True) or "")
            except Exception:  # noqa: BLE001
                pass
        score = len(text) - 3 * min(link_text_len, len(text))
        # semantic bonus: prefer real content containers
        attrs = " ".join(
            f"{k}={v}" for k, v in (node.attributes or {}).items()
        ).lower()
        if node.tag in ("article", "main") or "role=main" in attrs:
            score *= 1.5
        elif any(tok in attrs for tok in ("content", "post", "article", "entry", "story", "body")):
            score *= 1.25
        if score > best_score:
            best_score = score
            best_node = node
    return best_node, best_score


def best_body(html: str) -> tuple[str | None, str | None]:
    """Readability-style main-body extraction.

    Returns (selector, text) for the winning container, or (None, None).
    The selector is what recipe caching stores per host (M6).
    """
    node, score = _best_body_node(html)
    if node is None or score < 150:
        return None, None
    try:
        node_html = node.html
    except Exception:  # noqa: BLE001
        return None, None
    if not node_html:
        return None, None
    return selector_for(node), extract_text(node_html)


def body_text(html: str) -> str | None:
    """Readability-style main-body text (see best_body)."""
    _, text = best_body(html)
    return text


def extract_tables(parser: HTMLParser, max_tables: int = 5, max_rows: int = 100) -> list[list[list[str]]]:
    """Extract <table> elements as lists of rows of cell strings."""
    out: list[list[list[str]]] = []
    for table in parser.css("table")[:max_tables]:
        rows: list[list[str]] = []
        for tr in table.css("tr")[:max_rows]:
            cells: list[str] = []
            for cell in tr.css("th, td"):
                try:
                    cells.append(re.sub(r"\s+", " ", cell.text(strip=True) or "").strip())
                except Exception:  # noqa: BLE001
                    cells.append("")
            if any(cells):
                rows.append(cells)
        if rows:
            out.append(rows)
    return out


def extract_media(parser: HTMLParser, base_url: str, limit: int = 50) -> list[Media]:
    """Collect <img>/<video>/<audio>/<source> media URLs as absolute links."""
    media: list[Media] = []
    seen: set[str] = set()

    def add(mtype: str, raw: str | None) -> None:
        if not raw or not raw.strip():
            return
        raw = raw.strip()
        if raw.startswith("data:"):
            return
        url = urljoin(base_url, raw) if base_url else raw
        if url in seen or not url.startswith(("http://", "https://")):
            return
        seen.add(url)
        media.append(Media(type=mtype, url=url))

    for img in parser.css("img")[:limit]:
        src = img.attributes.get("src") or ""
        if not src:
            srcset = img.attributes.get("srcset") or ""
            if srcset:
                src = srcset.split(",")[0].split()[0]
        add("image", src)
    for v in parser.css("video"): 
        add("video", v.attributes.get("src"))
        for s in v.css("source"):
            add("video", s.attributes.get("src"))
    for a in parser.css("audio"):
        add("audio", a.attributes.get("src"))
        for s in a.css("source"):
            add("audio", s.attributes.get("src"))
    return media[:limit]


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


def extract_html(html: str, url: str = "", status: int = 200, recipe: dict | None = None) -> ScrapedDoc:
    """Turn raw HTML + URL into a normalized ScrapedDoc.

    `recipe` (M6): a cached per-host extraction recipe dict from the DB
    (keys: body_selector, title_selector, version, status). When present
    and 'ok', its selectors are applied first; a selector that no longer
    matches sets `extra["recipe_broken"]` so the caller can heal it.
    """
    parser = HTMLParser(html)
    from urllib.parse import urlparse

    host = urlparse(url).netloc if url else None

    title = _meta(parser, "og:title", "twitter:title")
    if not title:
        t = parser.css_first("title")
        title = t.text(strip=True) if t else None
    description = _meta(parser, "og:description", "twitter:description", "description")
    og_type = _meta(parser, "og:type")

    body = None
    recipe_info: dict | None = None
    recipe_broken = False
    if recipe and recipe.get("status") == "ok" and recipe.get("body_selector"):
        cand = selector_text(html, recipe["body_selector"])
        if cand and len(cand) >= 150:
            body = cand
            recipe_info = {"selector": recipe["body_selector"], "version": recipe.get("version")}
        else:
            recipe_broken = True  # cached selector stopped matching
    if body is None:
        body = body_text(html) if html else None

    # recipe title selector (falls back to OG/<title> below)
    if recipe and recipe.get("title_selector") and recipe.get("status") == "ok":
        tnode = parser.css_first(recipe["title_selector"])
        if tnode is not None:
            try:
                ttext = (tnode.text(strip=True) or "").strip()
                if ttext:
                    title = ttext
            except Exception:  # noqa: BLE001
                pass

    doc = ScrapedDoc(
        url=url,
        host=host or "",
        kind="article" if og_type in ("article", "article:author") else "page",
        title=title,
        text=body if body else (extract_text(html) if html else None),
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

    # OpenGraph image (first media slot, deduped against page media below)
    og_image = _meta(parser, "og:image", "twitter:image")
    page_media = extract_media(parser, url) if url else []
    if og_image:
        og_url = urljoin(url, og_image) if url else og_image
        if not any(m.url == og_url for m in page_media):
            doc.media.insert(0, Media(type="image", url=og_url))
    doc.media.extend(page_media)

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

    # Tables (structured rows, capped)
    tables = extract_tables(parser)
    if tables:
        doc.extra["tables"] = tables
        doc.extra["table_count"] = len(tables)

    if recipe_info:
        doc.extra["recipe"] = recipe_info
    if recipe_broken:
        doc.extra["recipe_broken"] = True

    return doc