# HANDOFF — scrape-anything

Last updated: M4 done (`5ff2504`). M1–M4 committed and pushed.
Read this first, then `PLAN.md` for the full roadmap.

## Starting a new session

Work in `/home/openclaw/projects/scrape-anything` and open with:

> Read HANDOFF.md and PLAN.md, then continue the build at the next milestone
> listed under "Immediate next steps" (currently M5: site adapters).

Verify the baseline before changing anything:

```bash
micromamba run -n scrape python -m pytest -q   # expect 61 passed
```

## What this project is

A ban-evading Python scraper: point it at any URL, get structured data.
Architecture, milestone breakdown (M1–M7) and design rationale are in
**PLAN.md** — follow it. The GitHub repo is `PJC2010/scrape-anything`
(public, branch `master`, pushes work with the stored token).

## Current state (verified)

- **M1 done** (`d5259c8`): curl_cffi HTTP tier with Chrome TLS impersonation,
  retries/backoff, ban+challenge detection, SQLite cache + host memory,
  generic HTML extraction (JSON-LD/OG), CLI (`scrape <url>`, `doctor`,
  `profiles`, `cache`).
- **M2 done** (`2435575`): ProxyPool (rotation/health/quarantine/sticky
  hosts), RateLimiter (per-host warm-up ramps), EscalationEngine (strategy
  ladder + host memory + host quarantine), TOML config, `proxies` CLI action.
- **M3 done** (`cf8e716`): browser tier via **Patchright** + managed Chrome
  for Testing (pinned 147), challenge-polling fetch with retries.
- **M4 done** (`5ff2504`): readability-style body extraction
  (density scoring), structured table extraction, page media extraction,
  `--download-media`/`--media-dir`, JSONL/CSV writers with per-stream
  dedup (SQLite `docs` table, `(id, stream)` PK), URL-normalized doc ids.
  All 61 tests pass.

## Environment quirks (READ BEFORE RUNNING ANYTHING)

1. **Python env**: there is NO system pip. Use the micromamba env named
   `scrape` (Python 3.13):
   ```bash
   micromamba run -n scrape python -m pytest -q
   micromamba run -n scrape scrape <args>
   ```
   Package installs: `micromamba run -n scrape python -m pip install -e ".[dev]"`.

2. **`micromamba run` prints `{"log_history": []}` to stdout** after the real
   output. It is micromamba noise, not our bug. When piping to a JSON parser,
   use `json.JSONDecoder().raw_decode(...)` or write to a file with `-o`.

3. **Chrome system libs live in the conda env**, not the OS (no sudo on this
   box). `engine/browser.py::_ensure_library_path()` prepends
   `sys.prefix/lib` to `LD_LIBRARY_PATH` before launch — keep that call.
   Installed via micromamba: atk, at-spi2, libcups, alsa-lib, libgbm,
   xorg-lib*, cairo, pango, libdrm, expat, glib, nspr, nss, libxkbcommon,
   libxcb, fontconfig.

4. **Fonts**: Chrome's renderer FATALs (`SkFontMgr_FontConfigInterface ...
   Not implemented`) on text-heavy pages with no fonts installed. Fixed by
   copying DejaVu/Ubuntu TTFs to `~/.local/share/fonts` + `fc-cache -f`.
   If a future machine crashes on JS-heavy pages, check fonts first.

5. **Chrome version pin**: `PINNED_CHROME_MAJOR = 147` in `engine/browser.py`.
   nodriver broke on Chromium ≥148/≥156 (flat-mode CDP routing, issue #42);
   we use Patchright now, but the pin keeps things reproducible. Managed
   Chrome installs to `~/.local/share/scrape-anything/chrome/` via
   `scrape browser --install`.

6. **nodriver was abandoned** for the browser tier: its CDP websocket drops
   deterministically on this box after attach (raw CDP with the identical
   message sequence works fine — bug is inside nodriver). Don't go back
   without re-running `tests/test_live.py`.

7. **`pkill -f <pattern>` kills its own shell** if the pattern appears in the
   bash -c command line (exit 143). Use `pkill -f "pat[t]ern"` style.

8. **CLI is a single flat click command** (not a group): click's group parser
   can't handle `scrape <url> --flag` ordering, so `cli.py` uses one command
   with `allow_interspersed_args` and manually dispatches the action words
   (`doctor`, `profiles`, `cache`, `proxies`, `browser`) found in the url
   argument. Preserve this pattern when adding actions.

## How to verify

```bash
micromamba run -n scrape python -m pytest -q          # 48 tests, ~5s
micromamba run -n scrape python -m pytest -q -m live  # network tests
micromamba run -n scrape scrape doctor
micromamba run -n scrape scrape -v https://example.com
```

Key acceptance evidence so far:
- nowsecure.nl: plain urllib → 403, curl_cffi tier → 200 (M1 claim).
- quotes.toscrape.com 8-page crawl: 8/8 OK, zero bans, warm-up ramp visible (M2).
- cloudflare.com via browser tier: 200, no challenge, 1.3MB rendered (M3).
- **nowsecure.nl does NOT auto-resolve headless** (hard Turnstile demo; per
  2026 benchmarks no tool does). Documented hard case, not a gate.

## Immediate next steps (pick up here)

1. **M5 — site adapters**: implement the adapter interface
   (`adapters/base.py` + registry) and the first platforms: Reddit
   (public `.json` API), YouTube (yt-dlp `--dump-json`), X/Twitter
   (guest-token GraphQL or twikit), Instagram/TikTok (mobile-web internals),
   Bluesky (public XRPC). Adapters slot into `_run_scrape` before generic
   extraction when the URL matches their patterns.
2. Then M6 (crawl mode + LLM extraction + recipe auto-healing) and
   M7 (docs, packaging, CI).
3. Optional cleanup: `scrape doctor` could also verify fonts/LD_LIBRARY_PATH;
   a warm browser pool would speed up repeated browser-tier fetches.

## File map

```
src/scrape_anything/
  cli.py               # flat single-command CLI + action dispatch
  config.py            # TOML + env config
  db.py                # SQLite WAL: cache, host_memory
  models.py            # ScrapedDoc schema
  output.py            # rich rendering, JSON writer
  engine/
    fetcher.py         # curl_cffi tier, retries, ban detection, cache
    fingerprints.py    # coherent identity profiles
    proxies.py         # ProxyPool
    ratelimit.py       # per-host adaptive delays
    escalation.py      # strategy ladder engine (top of the stack)
    browser.py         # Patchright tier + managed Chrome install
  extract/pipeline.py  # generic HTML -> ScrapedDoc
tests/                 # unit + live (pytest -m live)
PLAN.md                # roadmap; HANDOFF.md  # this file
```