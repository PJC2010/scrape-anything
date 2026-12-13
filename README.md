# scrape-anything

Ban-evading, all-encompassing Python scraper: point it at any URL and get
structured data — web pages, articles, and (as adapters land) social media
posts from Reddit, X, YouTube, Instagram, TikTok and more.

> **Status:** M1–M3 of the [build plan](PLAN.md) — HTTP tier with browser TLS
> impersonation, proxy pool + adaptive rate limiting + escalation engine, and
> a Patchright browser tier for JS-challenge sites.
>
> See [HANDOFF.md](HANDOFF.md) for the environment setup and current state.

## Install

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
```

## Usage

```bash
scrape https://example.com            # fetch + extract, pretty output
scrape https://example.com --json     # normalized JSON document
scrape https://example.com --raw      # raw response body
scrape https://example.com --json -o out.json
scrape doctor                         # environment & live TLS check
scrape profiles                       # available browser identities
scrape cache --clear                  # clear response cache
```

## How ban evasion works (M1)

`curl_cffi` reproduces a real browser's TLS handshake (JA3/JA4), HTTP/2
settings and header order, so requests look like Chrome instead of Python —
this alone defeats the "403 with requests but works in a browser" tier.
Retries use exponential backoff with jitter; challenge pages (Cloudflare,
DataDome, …) are detected and flagged. Later milestones add proxy rotation,
stealth-browser escalation tiers, and per-platform adapters.

## Development

```bash
pip install -e ".[dev]"
pytest                # unit tests
pytest -m live        # live network tests
```

The browser tier needs Patchright and a Chrome binary:

```bash
pip install -e ".[browser]"
scrape browser --install   # managed Chrome for Testing (~150MB)
scrape doctor              # verify everything
```