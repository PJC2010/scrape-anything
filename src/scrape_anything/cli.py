"""Scrape-Anything CLI.

    scrape <url>                 fetch + extract, pretty output
    scrape <url> --json          normalized JSON document
    scrape <url> --raw           raw response body
    scrape doctor                environment / fingerprint checks
    scrape profiles              list browser identity profiles
    scrape cache [--clear]       inspect / clear the response cache

Implemented as one flat command (click groups choke on `url --flag`
ordering), with manual dispatch for the built-in actions.
"""

from __future__ import annotations

import sys
from typing import Optional

import typer
from rich.console import Console

from . import __version__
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

_ACTIONS = ("doctor", "profiles", "cache", "proxies", "browser")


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
) -> None:
    """Fetch a URL and extract structured data from it."""
    argv = sys.argv[1:]
    if url in _ACTIONS:
        if url == "doctor":
            _doctor()
        elif url == "profiles":
            _profiles()
        elif url == "proxies":
            _proxies()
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
) -> None:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    config = load_config()
    if proxy:  # explicit --proxy wins over config pool
        config.proxies.urls = [proxy]
    engine = EscalationEngine(
        config=config, verbose=verbose, retries=retries, timeout=timeout,
        use_browser=not no_browser,
    )
    try:
        with console.status(f"[bold]fetching {url}[/bold] (impersonate={impersonate})"):
            result = engine.fetch(url, impersonate=impersonate, use_cache=use_cache)
    except HostQuarantined as hq:
        console.print(
            f"[yellow]⚠ {hq.host} is in cooldown after repeated blocks — "
            f"retry in ~{hq.retry_after:.0f}s[/yellow]"
        )
        raise typer.Exit(2)
    finally:
        engine.close()

    if raw:
        console.print(result.text, markup=False)
        raise typer.Exit(0 if 200 <= result.status < 300 else 1)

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

    doc = extract_html(result.text, url=result.final_url, status=result.status)
    doc.tier_used = result.tier

    # structured outputs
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
    if result.blocked or result.challenge:
        console.print(
            "[yellow]⚠ target blocked/challenged every escalation tier "
            "(http → proxies → browser); try --no-cache or a proxy via config[/yellow]"
        )

    raise typer.Exit(0 if 200 <= result.status < 300 else 1)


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