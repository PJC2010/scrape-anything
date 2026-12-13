"""Output formatting: terminal rendering, JSON/JSONL/CSV export, media downloads."""

from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

from rich.console import Console
from rich.markdown import Markdown

from .db import DB
from .models import ScrapedDoc

console = Console()


def render_doc(doc: ScrapedDoc, raw: bool = False, max_text: int = 4000) -> None:
    """Pretty-print a ScrapedDoc to the terminal."""
    console.print()
    title = doc.title or "(no title)"
    console.print(f"[bold]{title}[/bold]")
    meta_bits = [doc.host, f"kind={doc.kind}"]
    if doc.platform:
        meta_bits.append(f"platform={doc.platform}")
    meta_bits.append(f"tier={doc.tier_used}")
    console.print(f"[dim]{' · '.join(meta_bits)}[/dim]")
    if doc.published_at:
        console.print(f"[dim]published: {doc.published_at}[/dim]")
    if doc.author:
        console.print(f"[dim]author: {doc.author.get('name') or doc.author}[/dim]")
    if doc.extra.get("description"):
        console.print(f"\n[italic]{doc.extra['description']}[/italic]")
    if doc.text:
        console.print()
        text = doc.text
        if len(text) > max_text:
            text = text[:max_text] + f"\n\n… [truncated {len(doc.text) - max_text} chars; use --json for full]"
        console.print(Markdown(text))
    if doc.media:
        console.print(f"\n[dim]media: {len(doc.media)} item(s)[/dim]")
        for m in doc.media[:5]:
            console.print(f"[dim]  {m.type}: {m.url}[/dim]")


def write_json(doc: "ScrapedDoc | dict", path: str | None = None) -> None:
    payload = doc.to_dict() if isinstance(doc, ScrapedDoc) else doc
    data = json.dumps(payload, indent=2, ensure_ascii=False)
    if path:
        Path(path).write_text(data + "\n", encoding="utf-8")
        console.print(f"[green]wrote[/green] {path}")
    else:
        sys.stdout.write(data + "\n")


def write_jsonl(doc: ScrapedDoc, path: str, db: DB | None = None, dedup: bool = True) -> bool:
    """Append a document as one JSON line. Dedups by doc id per stream.

    Returns True if written, False if skipped as a duplicate.
    """
    if dedup and db is not None and not db.doc_add(
        doc.id, doc.url, doc.kind, doc.platform, doc.title, doc.host, stream="jsonl"
    ):
        return False
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(doc.to_dict(), ensure_ascii=False) + "\n")
    return True


_CSV_COLUMNS = (
    "id", "url", "host", "kind", "platform", "title", "published_at",
    "author_name", "scraped_at", "tier_used", "n_links", "n_media",
    "text_preview",
)


def _csv_row(doc: ScrapedDoc) -> dict:
    return {
        "id": doc.id,
        "url": doc.url,
        "host": doc.host,
        "kind": doc.kind,
        "platform": doc.platform or "",
        "title": doc.title or "",
        "published_at": doc.published_at or "",
        "author_name": (doc.author or {}).get("name", ""),
        "scraped_at": doc.scraped_at,
        "tier_used": doc.tier_used,
        "n_links": len(doc.links),
        "n_media": len(doc.media),
        "text_preview": re.sub(r"\s+", " ", doc.text or "")[:500],
    }


def write_csv(docs: list[ScrapedDoc], path: str, db: DB | None = None, dedup: bool = True) -> int:
    """Append documents to a CSV file (header written if new). Returns written count."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_header = not p.exists() or p.stat().st_size == 0
    written = 0
    with open(p, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(_CSV_COLUMNS))
        if write_header:
            writer.writeheader()
        for doc in docs:
            if dedup and db is not None and not db.doc_add(
                doc.id, doc.url, doc.kind, doc.platform, doc.title, doc.host, stream="csv"
            ):
                continue
            writer.writerow(_csv_row(doc))
            written += 1
    return written


def download_media(doc: ScrapedDoc, out_dir: str, fetcher=None, limit: int = 20) -> int:
    """Download a document's media files into out_dir. Returns count saved.

    Uses the given fetcher (any object with .get(url) -> result with .body);
    falls back to a fresh curl_cffi-tier Fetcher.
    """
    from .engine.fetcher import Fetcher

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    owns = fetcher is None
    if owns:
        fetcher = Fetcher(retries=2, use_cache=False)
    saved = 0
    try:
        for i, m in enumerate(doc.media[:limit]):
            name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(m.url.split("?")[0]).name) or f"media_{i}"
            ext = Path(name).suffix or {"image": ".jpg", "video": ".mp4", "audio": ".mp3"}.get(m.type, "")
            dest = out / f"{doc.id}_{i}{ext or ''}"
            try:
                result = fetcher.get(m.url)
                if 200 <= result.status < 300 and result.body:
                    dest.write_bytes(result.body)
                    m.local_path = str(dest)
                    saved += 1
            except Exception as e:  # noqa: BLE001
                console.print(f"[dim]media skip {m.url}: {e}[/dim]")
    finally:
        if owns:
            fetcher.close()
    return saved