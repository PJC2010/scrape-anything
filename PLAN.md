# Scrape-Anything — Design & Build Plan

**Goal:** A powerful, all-encompassing, ban-evading Python tool that can scrape any data it is
pointed at on any site — up to and including social media posts — with minimal configuration.

Usage vision:

```bash
scrape https://x.com/user/status/123          # single social post → JSON
scrape https://example.com --crawl --depth 3  # crawl a site, extract everything
scrape r/python --platform reddit --limit 500 # platform shortcut
scrape doctor                                 # verify proxies/fingerprints still pass
```

---

## 1. Architecture Overview

Five cooperating tiers. Each request starts at the cheapest tier and **auto-escalates** only
when the target fights back. This is the core "ban evading" design: escalation ladder +
per-domain memory of what worked.

```
┌──────────────────────────────────────────────────────────┐
│  CLI / (optional) API + Scheduler                        │
├──────────────────────────────────────────────────────────┤
│  Escalation Engine (ban detection → tier escalation)     │
│   T1 HTTP+TLS impersonation (curl_cffi)                  │
│   T2 Same + rotating residential proxy                   │
│   T3 Clean CDP browser (nodriver / Patchright)           │
│   T4 Patched browser (Camoufox) + residential proxy      │
│   T5 Site-native API adapter (GraphQL/.json/yt-dlp)      │
│   T6 LLM-assisted extraction fallback                    │
├──────────────────────────────────────────────────────────┤
│  Extraction Pipeline (LLM + selector + structured data)  │
├──────────────────────────────────────────────────────────┤
│  Data Layer (SQLite: state, cache, proxies, accounts)    │
├──────────────────────────────────────────────────────────┤
│  Output (normalized JSONL / CSV / SQLite / media files)  │
└──────────────────────────────────────────────────────────┘
```

## 2. Tech Stack (chosen from current 2025/26 research)

| Concern | Choice | Why |
|---|---|---|
| HTTP + TLS impersonation | **curl_cffi** (`impersonate="chrome"`) | Fixes JA3/JA4, HTTP/2 SETTINGS, header order in one arg. Solves the whole "403 but browser works" tier. Use *current* Chrome version identifiers — allowlist-based detectors reject stale versions. |
| Clean browser tier | **nodriver** (primary), **Patchright** as alt | 2026 benchmarks: nodriver on system Chrome channel scored best across 31 real targets; Patchright removes CDP/automation tells from a Playwright fork. |
| Hardened tier | **Camoufox** (patched Firefox) | Canvas/WebGL/audio noise + fingerprint randomization at the source, for Cloudflare/DataDome JS challenges. Slow & heavy → last resort. |
| Video/social media | **yt-dlp** (1,000+ sites), **twikit/twscrape** (X GraphQL), PRAW-style `.json` for Reddit | Native-first, fallback-second strategy: call internal APIs directly, fall back to yt-dlp when signatures change. |
| Parsing | **selectolax / lxml** for speed; **LLM extraction** as fallback & auto-healer | Deterministic selectors when known; LLM when layout is unknown or has changed. |
| Storage | **SQLite** (WAL) for cache/state/proxy health; JSONL for results | Zero-ops, single file, survives crashes. |
| CLI | **typer** + rich | Nice UX, progress bars, table output. |
| Scheduling | built-in async (asyncio + aiohttp/curl_cffi async) | Adaptive concurrency per domain. |

## 3. Ban-Evasion Design (the "ban evading" part)

### 3.1 Fingerprint discipline
- **Consistent, not random, fingerprints.** Random JA3 per request is a tell. Each *session
  profile* = one coherent identity (browser version + matching UA + locale + timezone +
  viewport). Profiles are persisted and reused; a profile that gets burned is retired, not patched.
- Match UA ↔ TLS version ↔ timezone ↔ language. Mismatches are detected by modern anti-bots.
- `scrape doctor` runs live checks (tls.browserleaks.com, bot.sannysoft.com, per-proxy
  reputation) and reports what leaks.

### 3.2 IP management
- Pluggable **proxy pool**: residential (primary), mobile, datacenter (cheap tier). Providers
  behind one interface (HTTP/SOCKS5, rotating-gateway APIs like IPRoyal/Smartproxy/Webshare).
- Per-proxy health score: success rate, latency, challenge rate → automatic rotation &
  **quarantine** of burned IPs with exponential cool-down.
- Sticky sessions per domain where the site sets cookies (IP change mid-session is a tell).
- Fallback path: direct connection when no proxies configured.

### 3.3 Adaptive rate limiting (per domain)
- Token-bucket with **warm-up ramps**: start slow, increase while success rate is high,
  halve on 403/429/captcha.
- Jittered delays, human-like request patterns (not fixed intervals).
- Respect robots.txt by default (opt-out flag), per-domain crawl delays, burst limits.

### 3.4 Ban detection & escalation
Detect: HTTP 403/429/503, challenge pages (Cloudflare "Just a moment", DataDome, PerimeterX
signatures), empty/redirected content, captcha DOM markers. On detection:
1. Retry with backoff + fresh session profile (same tier).
2. Rotate proxy (next tier up).
3. Escalate to browser tier (solve JS challenges, harvest cookies/tokens).
4. Escalate to patched browser.
5. Try site-native API with account/cookie pool.
6. Report graceful failure with diagnostics.
The engine **remembers** the winning tier per host in SQLite, so future requests skip the
ladder (fail-fast-cheap, escalate-on-demand).

### 3.5 Account/cookie pools
- Optional login accounts per platform (X, Instagram, TikTok…) with rotation, cookie
  persistence, and burn detection (login walls, "account suspended" signals).
- Cookie jar import from a real browser (`--cookies-from-browser chrome|firefox`) — instant
  authenticated access for social sites.

## 4. Extraction Pipeline

1. **Structured-data sniffing first** (cheapest, most reliable): JSON-LD, microdata,
   `__NEXT_DATA__`/`__UNIVERSAL_DATA_FOR_REHYDRATION__` blobs, OpenGraph meta, sitemap/feeds.
2. **Site adapter registry**: known hosts get purpose-built extractors (social media first,
   see §5). Adapters declare: url patterns, tier preference, auth needs, normalizers.
3. **Generic selector extraction**: readability-style article/body extraction + table
   detection + link enumeration.
4. **LLM-assisted mode** (`--llm`): send rendered text/HTML (chunked) to an LLM with a
   schema; also used as an **auto-healer** — when a saved selector recipe stops matching,
   the LLM proposes a new one, which is verified and cached for next time.
5. **Recipe cache**: per-host extraction recipes (selectors + tier + rate hints) stored in
   SQLite; "scrapes any site" = generic pipeline works out of the box, recipes get smarter
   with use.

## 5. Social Media Adapters (native-first, fallback-second)

| Platform | Primary method | Fallback |
|---|---|---|
| Reddit | Public `.json` API (append `.json`, listing pagination) | browser tier |
| X/Twitter | Guest-token GraphQL / twikit; syndication API for anonymous | yt-dlp; browser tier |
| YouTube | yt-dlp (metadata `--dump-json`, subtitles, media) | browser tier |
| Instagram | Polaris/GQL internals + `?__a=1`-style endpoints w/ cookies | yt-dlp; browser tier |
| TikTok | Mobile web `__UNIVERSAL_DATA_FOR_REHYDRATION__`; shortlink resolution | yt-dlp |
| Bluesky | Public AT Protocol XRPC API (no auth) | — |
| Mastodon/Lemmy | Instance public APIs | — |
| Telegram | `t.me/s/` web preview pages | browser tier |
| Facebook | mbasic/mobile endpoints + cookies | browser tier |
| HN | Algolia API | — |

Every adapter emits the same normalized document schema.

## 6. Data Model

```python
ScrapedDoc = {
  "id": str,               # content hash
  "url": str, "host": str,
  "kind": "article|post|video|profile|table|page|listing",
  "platform": str | None,  # reddit|x|youtube|...
  "title": str | None,
  "text": str | None,
  "author": {...}, "published_at": iso8601 | None,
  "stats": {...},          # likes, views, replies — platform-specific
  "media": [ {"type": "image|video|audio", "url": str, "local_path": str | None} ],
  "extra": {...},          # adapter-specific structured data
  "scraped_at": iso8601, "tier_used": int, "recipe_version": int,
}
```

Outputs: JSONL (default), CSV, SQLite table, plus optional media downloads
(`--download-media`, ffmpeg merge for DASH streams as needed).

## 7. Repository Layout

```
scrape-anything/
├── pyproject.toml
├── PLAN.md                      ← this file
├── README.md
├── src/scrape_anything/
│   ├── cli.py                   # typer app: scrape, crawl, doctor, platforms
│   ├── config.py                # settings, env, profiles
│   ├── db.py                    # SQLite state: cache, recipes, proxy health
│   ├── engine/
│   │   ├── fetcher.py           # curl_cffi HTTP tier + session profiles
│   │   ├── browser.py           # nodriver/Patchright/Camoufox tiers
│   │   ├── escalation.py        # ban detection + tier ladder + host memory
│   │   ├── proxies.py           # proxy pool, health scoring, rotation
│   │   ├── ratelimit.py         # adaptive per-domain budgets
│   │   └── fingerprints.py      # coherent identity profiles
│   ├── extract/
│   │   ├── pipeline.py          # structured-data → adapter → generic → LLM
│   │   ├── llm.py               # schema-guided extraction + recipe healer
│   │   └── recipes.py           # selector recipe cache
│   ├── adapters/                # one module per platform
│   │   ├── base.py              # Adapter interface + registry
│   │   ├── reddit.py, twitter.py, youtube.py, instagram.py,
│   │   ├── tiktok.py, bluesky.py, mastodon.py, telegram.py,
│   │   └── generic.py
│   ├── output.py                # JSONL/CSV/SQLite writers, media downloads
│   └── models.py                # ScrapedDoc schema
└── tests/
```

## 8. Build Milestones

- **M1 — Skeleton & HTTP tier**: project scaffold, config, SQLite state, curl_cffi fetcher
  with impersonation, `scrape <url>` returns readable text. *Verifiable: fetch a
  Cloudflare-protected page that plain `requests` gets 403'd on.*
- **M2 — Proxy + rate limiting + escalation core**: pool, health scores, adaptive budgets,
  ban detection, host tier memory. *Verifiable: sustained crawl of a rate-limit-hostile site
  without bans.*
- **M3 — Browser tiers**: nodriver → Camoufox ladder, cookie harvest & persistence,
  `doctor` command. *Verifiable: pass bot.sannysoft.com and a Turnstile-gated page.*
- **M4 — Extraction pipeline**: structured-data sniffing, generic extraction, ScrapedDoc,
  JSONL/CSV/SQLite output, media downloads.
- **M5 — Social adapters**: Reddit, X, YouTube, Instagram, TikTok, Bluesky (+ generic
  adapter interface). *Verifiable: golden-file tests against fixture HTML/JSON.*
- **M6 — Crawl mode + LLM extraction**: depth/URL-scoped crawling, link filtering,
  LLM schema extraction + recipe auto-healing.
- **M7 — Polish**: docs, packaging (`pipx install`), error diagnostics, CI.

## 9. Risks & Honest Limits

- **The arms race never ends.** Unofficial endpoints (X GraphQL, IG Polaris) break
  periodically; mitigation = yt-dlp fallbacks, browser-tier escalation, recipe auto-healing,
  and `doctor` to catch breakage early.
- **IP class beats tooling.** A datacenter IP fails against Reddit/Cloudflare no matter how
  clean the fingerprint — residential proxies are the single biggest lever (config, not code).
- **Logins**: X and Instagram aggressively throttle anonymous traffic; expect account-pool
  requirements for volume.
- **ToS/legal**: reading public data is generally fine; scraping may violate platform ToS —
  configurable robots.txt respect and rate ceilings.
- **LLM costs**: LLM tier is opt-in and chunked; recipes cache results so cost is one-time
  per layout.

## 10. Definition of Done

- `scrape <any-url>` returns structured data on a stock machine with no config
  (escalates tiers automatically; degrades gracefully without proxies).
- Posts from Reddit, X, YouTube, Instagram, TikTok extract natively.
- A 1,000-page crawl of a rate-limited site completes with zero hard bans.
- `scrape doctor` verifies fingerprints/proxies and flags leaks.
- Adding a new site = writing one adapter module against a documented interface.