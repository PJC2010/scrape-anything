# HANDOFF — scrape-anything

Last updated: M7 done + CI green on GitHub. **M1–M7 all complete.** Read this first, then
`PLAN.md` for the roadmap and backlog.

## Starting a new session

Work in `/home/openclaw/projects/scrape-anything` and open with:

> Read HANDOFF.md and PLAN.md, then continue with the backlog under
> "Immediate next steps" (all milestones M1–M7 are done).

Verify the baseline before changing anything:

```bash
micromamba run -n scrape python -m pytest -q   # expect 125 passed, 1 skipped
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
- **M5 done** (`8f28949`): site adapters (`adapters/` package): base interface +
  registry, Reddit (.json API), YouTube (yt-dlp), X/Twitter (syndication
  CDN primary, guest-token GraphQL secondary), Instagram (embedded
  JSON-LD), TikTok (`__UNIVERSAL_DATA_FOR_REHYDRATION__`), Bluesky (XRPC).
  Adapters run inside the escalation engine (inherit proxies/impersonation/
  cache/host memory), emit tier_used=5 docs, and return None to fall back
  to the generic pipeline. Golden-file fixture tests (M5 acceptance).
  `Fetcher.get`/`EscalationEngine.fetch` gained a `headers` passthrough
  for API auth; `AdapterContext.post_json` for POST handshakes.
  CLI: `--no-adapter`, `--limit`, `adapters` action, doctor checks yt-dlp.
- **M6 done** (`0092c70`): crawl mode + LLM extraction + recipe auto-healing.
  - `crawl.py`: BFS crawl, depth/max-pages caps, scope host|path|any,
    asset-extension filter, URL normalization/dedup, robots.txt gate
    (per-host cache; failures allow). Injected fetch/extract callables.
  - `extract/recipes.py` + DB `recipes` table: per-host body/title selector
    cache. Recipes apply first on re-scrapes; a stale selector is marked
    broken and (with `--llm`) auto-healed: LLM proposes → verified on the
    live HTML → cached with bumped version. Best-match selector semantics
    (a selector may match several containers; longest text wins).
  - `extract/llm.py`: OpenAI-compatible `/chat/completions` via curl_cffi
    (no new deps; works with OpenAI/Ollama/LM Studio/vLLM). Env: `SCRAPE_LLM_MODEL`,
    `SCRAPE_LLM_BASE_URL`, `OPENAI_API_KEY`/`SCRAPE_LLM_API_KEY`. Chunked
    schema extraction (≤3×24k chars, merged); `--llm` is opt-in, best-effort.
  - CLI: `--crawl --depth --max-pages --scope --no-robots`, `--llm
    --llm-schema` (inline JSON or file), doctor shows LLM status. Crawl
    streams each page to `--jsonl`/`--csv` + summary.
  - 125 tests pass. Live-verified: 5-page crawl of quotes.toscrape.com
    (0 failures), recipe save→reuse, full `--llm` path against a mock
    OpenAI server (OPENAI_API_KEY on this box is set but EMPTY — no real
    LLM live test possible here).
- **M7 done**: docs + packaging + CI + diagnostics.
  - README rewritten (M1–M6 features, usage per tier, config, honest
    limits); MIT LICENSE; pyproject metadata (classifiers, urls, keywords).
  - CI: `.github/workflows/ci.yml` — unit tests on py3.11/3.13 +
    wheel build + clean-venv install smoke (on push/PR);
    `.github/workflows/live.yml` — manual/weekly live tests incl.
    `scrape browser --install`. `test_browser_tier_available` now skips
    gracefully without patchright/Chrome so bare CI passes.
  - Diagnostics: `scrape --version`; engine failures carry the last error
    and the CLI prints actionable hints instead of a traceback; doctor
    rich-markup bug fixed (`[social]` was eaten as a style tag).
  - Packaging verified: `python -m build` → wheel installs into a fresh
    venv; `scrape --version/adapters/doctor` + a real scrape all work
    from the installed wheel (optional deps report cleanly when absent).
  - `build` added to the pyproject dev extra; `pyyaml` in the local env
    for workflow linting.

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

All milestones M1–M7 are complete. Backlog, roughly in priority order:

1. ~~Push the CI workflows~~ **DONE** — token re-issued with `workflow`
   scope; workflows merged (`cd8b54a`) and the first CI run is green:
   unit tests on py3.11 + py3.13 and the wheel build + clean-venv smoke
   all passed. live.yml is manual/weekly (`workflow_dispatch` + Monday
   cron). NOTE: the current fine-grained PAT (github_pat_…) can push
   workflow files but API dispatch returns 403 — trigger live.yml from
   the GitHub UI (Actions tab → Live → Run workflow) or wait for the
   Monday cron; either way it should be run once to confirm the
   Chrome-install path on runners.
2. **X GraphQL runtime queryId discovery** (twikit-style: fetch the x.com
   entry bundle, scan `assets/*.js` chunks for the operation name) so the
   primary X path stops 404ing on stale hardcoded ids. Syndication covers
   most tweets meanwhile.
3. **Real LLM verification** when an actual API key exists (the local
   OPENAI_API_KEY is set but empty): run `scrape --llm` against OpenAI and
   against a local Ollama to validate both providers.
4. Nice-to-haves: `scrape doctor` font/LD_LIBRARY_PATH checks; warm
   browser pool; Instagram/TikTok cookie-pool support (PLAN §3.5);
   publish to PyPI if desired (the wheel already builds clean).
5. Adapter notes (not gates):
   - Reddit 403s from datacenter IPs (expected; residential proxy is the
     lever — the live test skips with a clear message).
   - X matcher requires ≥8-digit status ids (legacy short ids like
     `/status/20` fall through to the generic pipeline).
   - Instagram/TikTok adapters are best-effort anonymous.

## File map

```
src/scrape_anything/
  cli.py               # flat single-command CLI + action dispatch
  config.py            # TOML + env config
  db.py                # SQLite WAL: cache, host_memory
  models.py            # ScrapedDoc schema
  output.py            # rich rendering, JSON writer
  adapters/            # M5: site-native extractors
    base.py            # Adapter ABC, AdapterContext (fetch via engine)
    __init__.py        # registry: find_adapter(url)
    reddit.py youtube.py twitter.py instagram.py tiktok.py bluesky.py
  crawl.py             # M6: BFS crawl, scope/robots/extension filters
  engine/
    fetcher.py         # curl_cffi tier, retries, ban detection, cache
    fingerprints.py    # coherent identity profiles
    proxies.py         # ProxyPool
    ratelimit.py       # per-host adaptive delays
    escalation.py      # strategy ladder engine (top of the stack)
    browser.py         # Patchright tier + managed Chrome install
  extract/
    pipeline.py        # generic HTML -> ScrapedDoc (+ recipe application)
    recipes.py         # M6: per-host selector cache + auto-heal
    llm.py             # M6: OpenAI-compatible client, schema extraction
tests/                 # unit + live (pytest -m live)
tests/fixtures/        # golden-file fixtures for adapter tests
PLAN.md                # roadmap; HANDOFF.md  # this file
```

## How to verify M5–M7

```bash
micromamba run -n scrape python -m pytest -q            # 125 passed, 1 skipped
micromamba run -n scrape python -m pytest -q -m "not live"  # CI selection, ~2s
micromamba run -n scrape python -m build                # wheel + sdist
python -m venv /tmp/v && /tmp/v/bin/pip install dist/scrape_anything-0.1.0-py3-none-any.whl
/tmp/v/bin/scrape --version && /tmp/v/bin/scrape doctor  # clean-venv smoke
micromamba run -n scrape scrape adapters                # registry listing
micromamba run -n scrape scrape https://bsky.app/profile/bsky.app/post/3n4dlnvtgi22g
micromamba run -n scrape scrape https://www.youtube.com/watch?v=dQw4w9WgXcQ --json -o out.json
micromamba run -n scrape scrape https://x.com/elonmusk/status/1585841080431321088 --json -o out.json
# M6:
micromamba run -n scrape scrape https://quotes.toscrape.com/ --crawl --depth 1 --max-pages 5 --jsonl crawl.jsonl
micromamba run -n scrape scrape https://quotes.toscrape.com/ --json -o a.json   # saves recipe
micromamba run -n scrape scrape https://quotes.toscrape.com/ --json -o b.json   # extra.recipe applied
```

Live-verified: Bluesky (anonymous XRPC), YouTube (yt-dlp metadata),
X (syndication CDN). Reddit live-skips on this datacenter IP (403 —
IP class, not tooling). Instagram/TikTok adapters are fixture-tested.