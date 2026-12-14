"""Scrape-Anything CLI.

    scrape <url>                 fetch + extract, pretty output
    scrape <url> --json          normalized JSON document
    scrape <url> --raw           raw response body
    scrape doctor                environment / fingerprint checks
    scrape profiles              list browser identity profiles
    scrape adapters              list site-native adapters (M5)
    scrape cache [--clear]       inspect / clear the response cache

Site-native adapters (Reddit, X, YouTube, Instagram, TikTok, Bluesky) are
tried automatically when the URL matches; `--no-adapter` forces the generic
HTML pipeline.

Implemented as one flat command (click groups choke on `url --flag`
ordering), with manual dispatch for the built-in actions.
"""

from __future__ import annotations

import sys
from typing import Optional

import typer
from rich.console import Console

from . import __version__  # noqa: F401
from .adapters import find_adapter
from .adapters.base import AdapterContext
from .config import load_config
from .db import DB
from .engine.escalation import EscalationEngine, HostQuarantined
from .engine import fingerprints
from .extract import extract_html
from .output import console, download_media, render_doc, write_csv, write_json, write_jsonl

app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    context_settings={"allow_interspersed_args": True, "help_option_names": ["-h", "--help"]},
)

_ACTIONS = ("doctor", "profiles", "cache", "proxies", "browser", "adapters")


@app.command(context_settings={"allow_interspersed_args": True})
def main(
    ctx: typer.Context,
    url: Optional[str] = typer.Argument(None, help="URL or host to scrape, or: doctor | profiles | cache"),
    impersonate: str = typer.Option(
        "chrome", help="Browser identity to impersonate (chrome, safari, edge101, ...)"
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit normalized JSON document"),
    raw: bool = typer.Option(False, "--raw", help="Print raw response body"),
    output: Optional[str] = typer.Option(None, "-o", "--out", help="Write JSON to file"),
    timeout: float = typer.Option(20.0, help="Per-request timeout (seconds)"),
    retries: int = typer.Option(3, min=1, max=10, help="Max attempts per request"),
    use_cache: bool = typer.Option(True, "--cache/--no-cache", help="Use local response cache"),
    proxy: Optional[str] = typer.Option(None, help="Proxy URL, e.g. http://user:pass@host:port"),
    max_text: int = typer.Option(4000, help="Truncate displayed text to N chars"),
    verbose: bool = typer.Option(False, "-v", "--verbose", help="Show escalation attempts"),
    no_browser: bool = typer.Option(False, "--no-browser", help="Skip the browser escalation tier"),
    jsonl: Optional[str] = typer.Option(None, "--jsonl", help="Append result as a JSON line to FILE (deduped by id)"),
    csv_out: Optional[str] = typer.Option(None, "--csv", help="Append result row to CSV FILE"),
    media_dir: Optional[str] = typer.Option(None, "--media-dir", help="Download page media into DIR (implies --download-media)"),
    download_media_flag: bool = typer.Option(False, "--download-media", help="Download page media into ./media/<host>/"),
    clear: bool = typer.Option(False, "--clear", hidden=True, help="With `cache`: clear it"),
    install: bool = typer.Option(False, "--install", hidden=True, help="With `browser`: install Chrome"),
    no_adapter: bool = typer.Option(False, "--no-adapter", help="Skip site-native adapters; force the generic pipeline"),
    limit: int = typer.Option(25, min=1, max=100, help="Max items for listing-style adapters (e.g. a subreddit)"),
    crawl_flag: bool = typer.Option(False, "--crawl", help="Crawl from this URL (BFS, depth/scope limited)"),
    depth: int = typer.Option(1, "--depth", min=0, max=5, help="Crawl depth (0 = the seed page only)"),
    max_pages: int = typer.Option(25, "--max-pages", min=1, max=500, help="Max pages to visit while crawling"),
    scope: str = typer.Option("host", "--scope", help="Crawl scope: host | path | any"),
    no_robots: bool = typer.Option(False, "--no-robots", help="Ignore robots.txt while crawling"),
    llm_flag: bool = typer.Option(False, "--llm", help="LLM-assisted extraction + recipe auto-healing (needs SCRAPE_LLM_* / OPENAI_API_KEY)"),
    llm_schema: Optional[str] = typer.Option(None, "--llm-schema", help="JSON schema (inline JSON or file path) guiding --llm extraction"),
    version: bool = typer.Option(False, "--version", help="Print version and exit"),
) -> None:
    """Fetch a URL and extract structured data from it."""
    if version:
        console.print(f"scrape-anything {__version__}")
        raise typer.Exit()
    argv = sys.argv[1:]
    if url in _ACTIONS:
        if url == "doctor":
            _doctor()
        elif url == "profiles":
            _profiles()
        elif url == "proxies":
            _proxies()
        elif url == "adapters":
            _adapters()
        elif url == "browser":
            _browser_action(install=install or ("--install" in argv))
        else:  # cache
            _cache(clear=("--clear" in argv) or clear)
        raise typer.Exit()
    if url is None:
        console.print(ctx.get_help())
        raise typer.Exit()
    _run_scrape(
        url, impersonate, json_out, raw, output, timeout, retries, use_cache,
        proxy, max_text, verbose, no_browser,
        jsonl, csv_out, media_dir, download_media_flag,
        no_adapter, limit,
        crawl_flag, depth, max_pages, scope, no_robots,
        llm_flag, llm_schema,
    )


def _run_scrape(
    url: str,
    impersonate: str,
    json_out: bool,
    raw: bool,
    output: Optional[str],
    timeout: float,
    retries: int,
    use_cache: bool,
    proxy: Optional[str],
    max_text: int,
    verbose: bool,
    no_browser: bool,
    jsonl: Optional[str],
    csv_out: Optional[str],
    media_dir: Optional[str],
    download_media_flag: bool,
    no_adapter: bool = False,
    limit: int = 25,
    crawl_flag: bool = False,
    depth: int = 1,
    max_pages: int = 25,
    scope: str = "host",
    no_robots: bool = False,
    llm_flag: bool = False,
    llm_schema: Optional[str] = None,
) -> None:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if scope not in ("host", "path", "any"):
        console.print(f"[red]✗ --scope must be host | path | any (got {scope!r})[/red]")
        raise typer.Exit(2)

    config = load_config()
    if proxy:  # explicit --proxy wins over config pool
        config.proxies.urls = [proxy]
    engine = EscalationEngine(
        config=config, verbose=verbose, retries=retries, timeout=timeout,
        use_browser=not no_browser,
    )
    # LLM tier (M6): opt-in; configure via SCRAPE_LLM_* / OPENAI_API_KEY
    llm_cfg = None
    schema = None
    if llm_flag:
        from .extract import llm as llmmod

        llm_cfg = llmmod.from_env()
        if llm_cfg is None:
            console.print(
                "[red]✗ --llm needs an LLM: set SCRAPE_LLM_BASE_URL (local server) "
                "or OPENAI_API_KEY, and optionally SCRAPE_LLM_MODEL[/red]"
            )
            raise typer.Exit(2)
        if llm_schema:
            schema = _load_schema(llm_schema)

    if crawl_flag:
        _run_crawl(
            url, engine, depth, max_pages, scope, robots=not no_robots,
            use_cache=use_cache, impersonate=impersonate,
            llm_cfg=llm_cfg, schema=schema,
            jsonl=jsonl, csv_out=csv_out, verbose=verbose,
        )
        raise typer.Exit(0)

    doc = None
    result = None
    try:
        # M5: site-native adapters run before generic extraction when the
        # URL matches; they fetch through this same engine (proxies, TLS
        # impersonation, caching, host memory) and return None to defer.
        adapter = None if (no_adapter or raw) else find_adapter(url)
        if adapter is not None:
            if verbose:
                Console(stderr=True).print(f"[dim]adapter: {adapter.platform}[/dim]")
            ctx = AdapterContext(
                fetch=lambda u, headers=None: engine.fetch(
                    u, impersonate=impersonate, use_cache=use_cache, headers=headers
                ),
                verbose=verbose,
                timeout=timeout,
            )
            try:
                doc = adapter.scrape(url, ctx, limit=limit)
            except Exception as e:  # noqa: BLE001 — adapters must never hard-fail
                console.print(
                    f"[yellow]⚠ {adapter.platform} adapter failed ({e}) — "
                    f"falling back to generic pipeline[/yellow]"
                )
                doc = None
        if doc is None:
            with console.status(f"[bold]fetching {url}[/bold] (impersonate={impersonate})"):
                try:
                    result = engine.fetch(url, impersonate=impersonate, use_cache=use_cache)
                except RuntimeError as e:
                    console.print(f"[red]✗[/red] {e}")
                    console.print(
                        "[dim]hints: check connectivity; retry with --no-cache; "
                        "configure a residential proxy in config.toml; or --no-browser[/dim]"
                    )
                    raise typer.Exit(1)
    except HostQuarantined as hq:
        console.print(
            f"[yellow]⚠ {hq.host} is in cooldown after repeated blocks — "
            f"retry in ~{hq.retry_after:.0f}s[/yellow]"
        )
        raise typer.Exit(2)
    finally:
        engine.close()

    if result is not None and raw:
        console.print(result.text, markup=False)
        raise typer.Exit(0 if 200 <= result.status < 300 else 1)

    if doc is not None:
        if llm_cfg is not None and schema is not None and doc.text:
            _apply_llm(doc, llm_cfg, schema)
        _emit(doc, output, json_out, jsonl, csv_out, media_dir, download_media_flag, max_text)
        raise typer.Exit(0)

    ctype = result.content_type
    if "html" not in ctype and "xml" not in ctype and ctype:
        # Non-HTML: emit as-is with metadata
        write_json(
            {
                "url": result.final_url,
                "status": result.status,
                "content_type": ctype,
                "bytes": len(result.body),
                "blocked": result.blocked,
                "challenge": result.challenge,
                "body": result.text if len(result.body) < 1_000_000 else None,
            },
            output,
        )
        raise typer.Exit(0 if 200 <= result.status < 300 else 1)

    with DB() as db:
        from .extract.recipes import extract_page

        doc = extract_page(
            result.text, result.final_url, status=result.status,
            db=db, llm=llm_cfg, schema=schema,
        )
    doc.tier_used = result.tier

    _emit(doc, output, json_out, jsonl, csv_out, media_dir, download_media_flag, max_text)

    if result.blocked or result.challenge:
        console.print(
            "[yellow]⚠ target blocked/challenged every escalation tier "
            "(http → proxies → browser); try --no-cache or a proxy via config[/yellow]"
        )

    raise typer.Exit(0 if 200 <= result.status < 300 else 1)


def _load_schema(spec: str) -> str:
    """--llm-schema: a file path or inline JSON. Returns the JSON text."""
    import json
    from pathlib import Path

    p = Path(spec).expanduser()
    text = p.read_text(encoding="utf-8") if p.exists() else spec
    try:
        json.loads(text)
    except json.JSONDecodeError as e:
        console.print(f"[red]✗ --llm-schema is not valid JSON: {e}[/red]")
        raise typer.Exit(2)
    return text


def _apply_llm(doc, llm_cfg, schema: str) -> None:
    from .extract.llm import LLMError, extract_schema

    try:
        data = extract_schema(llm_cfg, doc.text or "", schema, url=doc.url, title=doc.title)
        if data is not None:
            doc.extra["llm"] = data
    except LLMError as e:
        console.print(f"[yellow]⚠ LLM extraction failed: {e}[/yellow]")


def _run_crawl(
    seed: str,
    engine,
    depth: int,
    max_pages: int,
    scope: str,
    robots: bool,
    use_cache: bool,
    impersonate: str,
    llm_cfg,
    schema: str | None,
    jsonl: Optional[str],
    csv_out: Optional[str],
    verbose: bool,
) -> None:
    """M6 crawl mode: BFS from the seed, stream every page to the output
    streams, print a summary."""
    from .crawl import crawl
    from .extract.recipes import extract_page

    counter = {"n": 0}
    db = DB()
    try:
        def fetch(u: str):
            return engine.fetch(u, impersonate=impersonate, use_cache=use_cache)

        def extract(html: str, u: str, status: int):
            return extract_page(html, u, status, db=db, llm=llm_cfg, schema=schema)

        def on_page(doc, result) -> None:
            counter["n"] += 1
            title = (doc.title or "")[:70]
            console.print(f"[green]✓[/green] [{counter['n']}] {doc.host} — {title}")
            if jsonl:
                with DB() as wdb:
                    write_jsonl(doc, jsonl, db=wdb)
            if csv_out:
                with DB() as wdb:
                    write_csv([doc], csv_out, db=wdb)

        with console.status(
            f"[bold]crawling {seed}[/bold] (depth={depth}, max {max_pages} pages, scope={scope})"
        ):
            stats = crawl(
                seed, fetch, extract, on_page=on_page,
                max_pages=max_pages, depth=depth, scope=scope, robots=robots,
            )
    finally:
        db.close()
        engine.close()

    console.print(
        f"\n[bold]crawl summary[/bold]  pages={stats.ok}/{stats.visited} ok, "
        f"failed={stats.failed}, robots-skipped={stats.robots_skipped}, "
        f"links-queued={stats.enqueued}"
    )
    for err in stats.errors[:10]:
        console.print(f"[dim]  ✗ {err}[/dim]")
    if verbose and stats.errors:
        for err in stats.errors[10:]:
            console.print(f"[dim]  ✗ {err}[/dim]")
    if jsonl or csv_out:
        console.print(f"[green]wrote[/green] {' + '.join(filter(None, (jsonl, csv_out)))}")
    raise typer.Exit(0 if stats.ok else 1)


def _emit(
    doc,
    output: Optional[str],
    json_out: bool,
    jsonl: Optional[str],
    csv_out: Optional[str],
    media_dir: Optional[str],
    download_media_flag: bool,
    max_text: int,
) -> None:
    """Shared structured-output path for adapter and generic docs."""
    if media_dir is None and download_media_flag:
        media_dir = f"media/{doc.host}"
    if media_dir:
        n = download_media(doc, media_dir)
        console.print(f"[green]media:[/green] downloaded {n} file(s) to {media_dir}/")
    if jsonl:
        with DB() as db:
            if write_jsonl(doc, jsonl, db=db):
                console.print(f"[green]appended[/green] {jsonl}")
            else:
                console.print(f"[dim]duplicate (id {doc.id}) — skipped {jsonl}[/dim]")
    if csv_out:
        with DB() as db:
            n = write_csv([doc], csv_out, db=db)
            console.print(
                f"[green]appended[/green] {csv_out}" if n else f"[dim]duplicate — skipped[/dim]"
            )

    if json_out or output:
        write_json(doc, output)
    if not (json_out or output or jsonl or csv_out):
        render_doc(doc, max_text=max_text)


def _browser_action(install: bool) -> None:
    from .engine.browser import find_chrome, install_chrome

    path = find_chrome()
    if path and not install:
        console.print(f"[green]✓[/green] chrome: {path}")
        raise typer.Exit()
    if path and install:
        console.print(f"[dim]already installed: {path} (delete to reinstall)[/dim]")
        raise typer.Exit()
    if not install:
        console.print(
            "[yellow]![/yellow] no Chrome found — run "
            "[bold]scrape browser --install[/bold] (~170MB download)"
        )
        raise typer.Exit(1)
    install_chrome(progress=lambda m: console.print(f"[dim]{m}[/dim]"))
    console.print("[green]✓[/green] installed — verify with [bold]scrape doctor[/bold]")


def _cache(clear: bool) -> None:
    with DB() as db:
        if clear:
            n = db.cache_clear()
            console.print(f"[green]cleared[/green] {n} cached entries")
        else:
            n = db._conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
            console.print(f"cache entries: {n}  (db: {db.path})")


def _profiles() -> None:
    for p in fingerprints.all_profiles():
        console.print(f"{p.name:<16} impersonate={p.impersonate}")


def _adapters() -> None:
    from .adapters import all_adapters
    from .adapters.youtube import has_yt_dlp

    for a in all_adapters():
        note = ""
        if a.platform == "youtube" and not has_yt_dlp():
            note = "  [dim](yt-dlp missing — pip install 'scrape-anything\\[social]')[/dim]"
        console.print(f"{a.platform:<12} {type(a).__module__.rsplit('.', 1)[-1]}{note}")


def _proxies() -> None:
    config = load_config()
    if not config.proxies.urls:
        console.print(
            "[dim]no proxies configured — direct connections only.\n"
            "Set [proxies] urls in config.toml or SCRAPE_ANYTHING_PROXIES "
            "(see `scrape doctor` for the config path).[/dim]"
        )
        return
    for u in config.proxies.urls:
        # mask credentials in display
        masked = u
        if "@" in u:
            scheme, rest = u.split("://", 1)
            creds, hostport = rest.rsplit("@", 1)
            user = creds.split(":")[0]
            masked = f"{scheme}://{user}:***@{hostport}"
        console.print(masked)
    console.print(f"[dim]source: {config.source or 'defaults/env'}[/dim]")


def _doctor() -> None:
    ok = True
    console.print(f"[bold]scrape-anything {__version__}[/bold]")
    try:
        import curl_cffi

        console.print(f"[green]✓[/green] curl_cffi {curl_cffi.__version__}")
    except ImportError as e:
        console.print(f"[red]✗[/red] curl_cffi missing: {e}")
        ok = False
    try:
        with DB() as db:
            console.print(f"[green]✓[/green] state db: {db.path}")
    except OSError as e:
        console.print(f"[red]✗[/red] state db: {e}")
        ok = False
    try:
        cfg = load_config()
        src = cfg.source or "no config file (defaults)"
        console.print(f"[green]✓[/green] config: {src}")
        if cfg.proxies.urls:
            console.print(f"[green]✓[/green] proxies: {len(cfg.proxies.urls)} configured")
        else:
            console.print("[yellow]![/yellow] proxies: none configured (direct connections)")
    except Exception as e:  # noqa: BLE001
        console.print(f"[red]✗[/red] config: {e}")
        ok = False
    # Live impersonation check against a TLS-echo endpoint
    try:
        from curl_cffi import requests as cf

        r = cf.get("https://tls.peet.ws/api/all", impersonate="chrome", timeout=15)
        data = r.json()
        ja3 = data.get("tls", {}).get("ja3", "?")
        ua = data.get("user_agent", "?")
        if isinstance(ua, dict):
            ua = ua.get("string", "?")
        console.print(
            f"[green]✓[/green] live TLS impersonation ok (ja3={str(ja3)[:12]}…, ua={str(ua)[:40]}…)"
        )
    except Exception as e:  # noqa: BLE001
        console.print(f"[yellow]![/yellow] live TLS check failed (offline?): {e}")
    try:
        from .extract import llm as llmmod

        cfg = llmmod.from_env()
        if cfg:
            console.print(f"[green]✓[/green] LLM tier: {cfg.model} @ {cfg.base_url}")
        else:
            console.print(
                "[dim]LLM tier: not configured (--llm needs SCRAPE_LLM_BASE_URL "
                "or OPENAI_API_KEY)[/dim]"
            )
    except ImportError:
        pass
    try:
        from .adapters.youtube import has_yt_dlp

        if has_yt_dlp():
            console.print("[green]✓[/green] social adapters: yt-dlp available (YouTube adapter active)")
        else:
            console.print(
                "[yellow]![/yellow] social adapters: yt-dlp missing — YouTube adapter "
                "disabled (pip install 'scrape-anything\\[social]')"
            )
    except ImportError:
        pass
    try:
        import patchright  # noqa: F401

        from .engine.browser import find_chrome

        chrome = find_chrome()
        if chrome:
            console.print(f"[green]✓[/green] browser tier: patchright + chrome ({chrome})")
        else:
            console.print(
                "[yellow]![/yellow] browser tier: patchright ok but no Chrome "
                "(run `scrape browser --install`)"
            )
    except ImportError:
        console.print("[yellow]![/yellow] browser tier: patchright not installed (pip install patchright)")
    raise typer.Exit(0 if ok else 1)


if __name__ == "__main__":
    app()