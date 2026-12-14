"""Per-host extraction recipes: cache, verify, auto-heal (M6, PLAN §4.5).

A recipe remembers the CSS selector that worked for a host's main content.
Flow per page:

  1. host has an 'ok' recipe  → apply its selector (fast, precise).
  2. selector no longer matches → mark broken; if an LLM is configured,
     ask it to propose a replacement, VERIFY it on the current HTML, and
     cache the new one (version bumped). This is the auto-healer.
  3. no recipe yet → derive one from the heuristic pipeline and cache it.

Recipes make "scrapes any site" smarter with use: the generic pipeline
works out of the box, and repeat visits to a host get deterministic,
cheap extraction (no LLM, no re-scoring).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from ..db import DB
from ..models import ScrapedDoc
from .llm import LLMConfig
from .pipeline import best_body, extract_html

MIN_BODY_CHARS = 150


def load(db: DB | None, url: str) -> dict | None:
    if db is None:
        return None
    host = urlparse(url).netloc
    try:
        return db.recipe_get(host)
    except Exception:  # noqa: BLE001 — recipe store must never break scraping
        return None


def validate(html: str, selector: str, min_chars: int = MIN_BODY_CHARS) -> bool:
    """A candidate selector is valid if it matches and yields real content
    (best-match semantics, same as recipe application)."""
    from .pipeline import selector_text

    text = selector_text(html, selector)
    return bool(text) and len(text) >= min_chars


def derive(html: str) -> tuple[str | None, str | None]:
    """Derive (body_selector, title_selector) from the heuristic pipeline."""
    body_sel, _ = best_body(html)
    from selectolax.lexbor import LexborHTMLParser

    title_sel = None
    try:
        parser = LexborHTMLParser(html)
        if parser.css_first("h1"):
            title_sel = "h1"
        elif parser.css_first("article h1, main h1, .post h1"):
            title_sel = "article h1, main h1, .post h1"
    except Exception:  # noqa: BLE001
        pass
    return body_sel, title_sel


def heal(html: str, llm: LLMConfig | None, current: str | None = None) -> str | None:
    """Ask the LLM for a replacement selector; verify before trusting it."""
    if llm is None:
        return None
    from .llm import propose_selector

    candidate = propose_selector(llm, html)
    if candidate and validate(html, candidate):
        return candidate
    return None


def extract_page(
    html: str,
    url: str,
    status: int = 200,
    db: DB | None = None,
    llm: LLMConfig | None = None,
    schema: str | dict | None = None,
) -> ScrapedDoc:
    """Recipe-aware extraction with auto-healing. Used by the CLI for both
    single scrapes and crawls."""
    recipe = load(db, url)
    doc = extract_html(html, url=url, status=status, recipe=recipe)
    host = urlparse(url).netloc

    if db is not None:
        if doc.extra.pop("recipe_broken", False):
            db.recipe_mark_broken(host)
            healed = heal(html, llm, current=(recipe or {}).get("body_selector"))
            if healed:
                version = db.recipe_put(host, healed, (recipe or {}).get("title_selector"))
                doc.extra["recipe_healed"] = {"selector": healed, "version": version}
        elif recipe is None:
            body_sel, title_sel = derive(html)
            if body_sel:
                db.recipe_put(host, body_sel, title_sel)
                doc.extra["recipe_saved"] = body_sel

    if llm is not None and schema is not None:
        from .llm import LLMError, extract_schema

        text = doc.text or ""
        if text.strip():
            try:
                data = extract_schema(llm, text, schema, url=url, title=doc.title)
                if data is not None:
                    doc.extra["llm"] = data
            except LLMError:
                pass  # LLM is best-effort; never fail the scrape over it

    doc.recipe_version = (recipe or {}).get("version", 0)
    return doc