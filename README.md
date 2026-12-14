# scrape-anything

**Ban-evading, all-encompassing Python scraper.** Point it at any URL and get
structured data — web pages, articles, and native social-media posts from
Reddit, X, YouTube, Bluesky, Instagram and TikTok.

```bash
scrape https://example.com                     # fetch + readable extraction
scrape https://x.com/user/status/123           # native post → normalized JSON
scrape https://example.com --crawl --depth 2   # scoped site crawl
scrape r/python --limit 50                     # platform shortcut (Reddit)
scrape doctor                                  # fingerprints, proxies, tiers
```

Every result is the same normalized document schema (title, text, author,
publish date, stats, media, structured extras) — render it, or stream it to
JSONL/CSV/SQLite with dedup.

## Install

```bash
pipx install scrape-anything          # or: pip install scrape-anything
scrape browser --install              # optional: managed Chrome for the browser tier
scrape doctor                         # verify the environment
```

Optional extras:

```bash
pip install "scrape-anything[browser]"   # Patchright browser tier (JS-challenge sites)
pip install "scrape-anything[social]"    # yt-dlp (YouTube adapter)
```

Requires Python ≥ 3.11. No system Chrome, no sudo, no database server:
state lives in one SQLite file under `~/.local/share/scrape-anything/`.

## How it works

Five cooperating tiers. Every request starts cheap and **escalates only when
the target fights back**; per-host memory in SQLite remembers what worked.

```
T1  HTTP + browser TLS impersonation (curl_cffi — real Chrome JA3/JA4/HTTP2)
T2  Same, through a rotating proxy pool (health-scored, quarantined IPs)
T3  Real-browser tier (Patchright on Chrome for Testing) — solves JS challenges
T5  Site-native API adapters (Reddit .json, Bluesky XRPC, yt-dlp, syndication…)
T6  LLM-assisted extraction + recipe auto-healing (opt-in)
```

- **Consistent fingerprints**, not random ones: each session profile is a
  coherent identity (browser version + matching UA/locale/timezone).
- **Adaptive rate limiting** with warm-up ramps per host; delays halve on
  429/403 and recover slowly.
- **Ban detection** on status codes + challenge-page signatures (Cloudflare,
  DataDome, PerimeterX…); burned hosts cool down instead of getting hammered.
- **Generic extraction works out of the box** (JSON-LD → OpenGraph →
  readability-style body scoring → tables → media), and gets smarter with
  use: per-host extraction recipes are cached, and a stale recipe is
  auto-healed by the LLM when configured.

See [PLAN.md](PLAN.md) for the full design and [HANDOFF.md](HANDOFF.md)
for the verified milestone state.

## Usage

### Single page / article

```bash
scrape https://example.com                   # pretty terminal output
scrape https://example.com --json -o doc.json
scrape https://example.com --jsonl feed.jsonl --csv rows.csv   # deduped streams
scrape https://example.com --download-media  # pull images/video into ./media/
```

### Social media (native adapters)

```bash
scrape https://reddit.com/r/python/comments/abc123/   # post + top comments
scrape reddit.com/r/python --limit 50                 # subreddit listing
scrape https://bsky.app/profile/user.bsky.social/post/3lxyz
scrape https://x.com/user/status/1234567890123456789
scrape https://www.youtube.com/watch?v=dQw4w9WgXcQ    # via yt-dlp metadata
scrape https://www.tiktok.com/@user/video/7300…
scrape adapters                                       # list registered adapters
```

Adapters are automatic (URL-matched) and fall back to the generic pipeline
when their native API can't serve the page. `--no-adapter` forces generic.

### Crawling

```bash
scrape https://example.com --crawl --depth 2 --max-pages 50 \
    --scope host --jsonl pages.jsonl
# --scope host|path|any · robots.txt respected by default (--no-robots to skip)
```

### LLM-assisted extraction (opt-in)

```bash
export OPENAI_API_KEY=sk-…            # or SCRAPE_LLM_BASE_URL for a local server
scrape https://example.com --llm \
    --llm-schema '{"type":"object","properties":{"price":{"type":"number"}}}'
```

Works with any OpenAI-compatible endpoint (OpenAI, Ollama, LM Studio, vLLM)
via `SCRAPE_LLM_MODEL` / `SCRAPE_LLM_BASE_URL`. Also powers recipe
auto-healing for repeat scrapes of changed layouts.

### Operations

```bash
scrape doctor            # env, live TLS-impersonation check, tiers, LLM, proxies
scrape profiles          # browser identity profiles
scrape proxies           # configured proxy pool (credentials masked)
scrape cache / cache --clear
scrape browser --install # managed Chrome for Testing (~170MB), pinned major
```

## Configuration

Optional TOML at `~/.config/scrape-anything/config.toml` (or
`$SCRAPE_ANYTHING_CONFIG`):

```toml
[proxies]
urls = [
  "http://user:pass@geo.residential.example:port",
  "socks5://user:pass@mobile.example:port",
]

[rate]
start_delay = 0.5     # seconds between requests at full health
min_delay = 0.2
max_delay = 30.0

[cache]
ttl = 3600
```

Environment: `SCRAPE_ANYTHING_PROXIES` (comma-separated),
`SCRAPE_ANYTHING_HOME` (state dir), `SCRAPE_ANYTHING_CHROME` (browser path),
`OPENAI_API_KEY` / `SCRAPE_LLM_*` (LLM tier).

**Honest limit:** IP class beats tooling. Datacenter IPs get blocked by
Reddit/Cloudflare no matter how clean the fingerprint — residential proxies
are the single biggest lever, and they're config, not code.

## Development

```bash
git clone https://github.com/PJC2010/scrape-anything && cd scrape-anything
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,browser,social]"
pytest                  # unit tests (~10s)
pytest -m live          # live network tests (need network; browser test needs Chrome)
scrape doctor
```

Adding a new site = one module in `src/scrape_anything/adapters/` against
the documented `Adapter` interface (see `adapters/base.py`); register it in
`adapters/__init__.py`. Golden-file fixture tests live in `tests/fixtures/`.

## License

MIT — see [LICENSE](LICENSE).