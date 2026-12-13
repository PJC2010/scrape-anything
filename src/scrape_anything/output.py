"""Output formatting: human-readable terminal output and JSON export."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from rich.console import Console
from rich.markdown import Markdown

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