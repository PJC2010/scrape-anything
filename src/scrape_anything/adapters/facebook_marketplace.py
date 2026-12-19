"""Facebook Marketplace adapter.

Marketplace search results are not public-API accessible; the practical
path is an authenticated HTTP fetch of the search page (SSR HTML carries
the listing data in embedded JSON) using cookies from a logged-in session:

    export SCRAPE_FB_COOKIES='datr=...; sb=...; cuser=...'

The adapter parses ``/marketplace/item/<id>`` anchors and pairs each with
the nearest title and price in a surrounding window, which works for both
SSR-embedded JSON and browser-rendered DOM. Without cookies the page is
usually the login wall; the parser then finds nothing and the CLI falls
back to the generic pipeline, which reports the wall honestly.
"""

from __future__ import annotations

import json
import os
import re
from urllib.parse import urlparse
from typing import Any

from .base import Adapter, AdapterContext

_ITEM_HREF = re.compile(r"/marketplace/item/(\d+)")
_TITLE = re.compile(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"')
_PRICE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)")

_BEFORE = 1_500
_AFTER = 2_500


def _json_unescape(raw: str) -> str:
    try:
        return json.loads(f'"{raw}"')
    except json.JSONDecodeError:
        return raw


def parse_marketplace_html(html: str) -> list[dict[str, Any]]:
    """Extract {id, title, price, url} listings from Marketplace HTML.

    Each item anchor is paired with the first title and price that appear
    AFTER it within a bounded window; anchors without both are skipped
    rather than guessed.
    """
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for match in _ITEM_HREF.finditer(html):
        item_id = match.group(1)
        if item_id in seen:
            continue
        start = max(0, match.start() - _BEFORE)
        end = min(len(html), match.end() + _AFTER)
        window = html[start:end]
        offset = match.start() - start
        title_match = _TITLE.search(window, offset)
        price_match = _PRICE.search(window, offset)
        if not (title_match and price_match):
            continue
        seen.add(item_id)
        out.append(
            {
                "id": item_id,
                "title": _json_unescape(title_match.group(1)),
                "price": price_match.group(0),
                "url": f"https://www.facebook.com/marketplace/item/{item_id}/",
            }
        )
    return out


class FacebookMarketplaceAdapter(Adapter):
    platform = "facebook_marketplace"

    def matches(self, url: str) -> bool:
        parsed = urlparse(url)
        host = parsed.netloc.lower().split(":")[0]
        return (
            (host == "facebook.com" or host.endswith(".facebook.com"))
            and "/marketplace" in parsed.path
        )

    def scrape(
        self, url: str, ctx: AdapterContext, limit: int = 25
    ) -> Any:
        cookies = os.environ.get("SCRAPE_FB_COOKIES", "").strip()
        headers = {"Cookie": cookies} if cookies else None
        if not cookies:
            ctx.log(
                "SCRAPE_FB_COOKIES is not set; expecting a public results page"
            )
        result = ctx.get(url, headers=headers)
        listings = parse_marketplace_html(result.text)[:limit]
        if not listings:
            # Login wall or layout change: let the generic pipeline report.
            return None
        return self.make_doc(
            url,
            kind="listing",
            title="Facebook Marketplace search results",
            extra={"listings": listings},
            links=[listing["url"] for listing in listings],
        )


ADAPTER = FacebookMarketplaceAdapter()
