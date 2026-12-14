"""LLM-assisted extraction + recipe auto-healing (M6, PLAN §4).

Provider-agnostic: speaks the OpenAI-compatible `/chat/completions`
protocol via curl_cffi (no new dependencies), so it works with OpenAI,
Ollama, LM Studio, vLLM, etc.

Configuration (environment):
    SCRAPE_LLM_MODEL      model name          (default: gpt-4o-mini)
    SCRAPE_LLM_BASE_URL   API base URL        (default: https://api.openai.com/v1)
    OPENAI_API_KEY        or SCRAPE_LLM_API_KEY (optional for local servers)

The LLM tier is opt-in (`--llm`) and used for two jobs:
  1. schema extraction — send page text + a JSON schema, get structured data
  2. recipe auto-healing — when a cached selector stops matching, propose a
     replacement, which the caller verifies before caching.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
CHUNK_CHARS = 24_000  # ~6k tokens of page text per request


@dataclass
class LLMConfig:
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    api_key: str | None = None
    timeout: float = 90.0


def from_env() -> LLMConfig | None:
    """Config from environment; None when no LLM is configured.

    Configured = an API key is set, or an explicit base URL (local servers
    often need no key).
    """
    api_key = os.environ.get("SCRAPE_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
    base_url = os.environ.get("SCRAPE_LLM_BASE_URL")
    model = os.environ.get("SCRAPE_LLM_MODEL")
    if not api_key and not base_url:
        return None
    return LLMConfig(
        model=model or DEFAULT_MODEL,
        base_url=(base_url or DEFAULT_BASE_URL).rstrip("/"),
        api_key=api_key,
    )


def available() -> bool:
    return from_env() is not None


class LLMError(Exception):
    pass


def complete(cfg: LLMConfig, messages: list[dict], max_tokens: int = 2000) -> str:
    """One chat-completions call. Raises LLMError on transport/parse failure."""
    from curl_cffi import requests as cf_requests

    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    payload = {
        "model": cfg.model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0,
    }
    try:
        resp = cf_requests.post(
            f"{cfg.base_url}/chat/completions",
            json=payload,
            headers=headers,
            impersonate="chrome",
            timeout=cfg.timeout,
        )
    except Exception as e:  # noqa: BLE001
        raise LLMError(f"LLM request failed: {e}") from e
    if resp.status_code >= 400:
        raise LLMError(f"LLM HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, ValueError) as e:
        raise LLMError(f"LLM response unparseable: {resp.text[:200]}") from e


def _extract_json(text: str) -> Any:
    """Pull the first JSON object/array out of an LLM reply (fences or not)."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # scan for a balanced top-level JSON value
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start < 0:
            continue
        depth = 0
        for i in range(start, len(text)):
            if text[i] == opener:
                depth += 1
            elif text[i] == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except json.JSONDecodeError:
                        break
    raise LLMError("no JSON found in LLM reply")


def extract_schema(
    cfg: LLMConfig,
    text: str,
    schema: str | dict,
    url: str | None = None,
    title: str | None = None,
) -> Any:
    """Extract structured data matching `schema` from page text (chunked).

    Returns parsed JSON (dict/list per the schema) or raises LLMError.
    """
    schema_str = schema if isinstance(schema, str) else json.dumps(schema, indent=2)
    system = (
        "You extract structured data from web page text. "
        "Respond with a single JSON value matching the given schema. "
        "No prose, no markdown fences. Use null for fields you cannot determine."
    )
    chunks = [text[i : i + CHUNK_CHARS] for i in range(0, len(text), CHUNK_CHARS)] or [""]
    results: list[Any] = []
    for chunk in chunks[:3]:  # cap cost; first 72k chars is plenty for most pages
        user = f"Schema:\n{schema_str}"
        if url or title:
            user += f"\n\nPage: {title or ''} ({url or ''})"
        user += f"\n\nPage text:\n{chunk}"
        reply = complete(cfg, [{"role": "system", "content": system},
                                {"role": "user", "content": user}])
        results.append(_extract_json(reply))

    # merge: dicts merge (later chunks don't clobber), lists concatenate
    if len(results) == 1:
        return results[0]
    merged: Any = results[0]
    for r in results[1:]:
        if isinstance(merged, dict) and isinstance(r, dict):
            for k, v in r.items():
                if merged.get(k) in (None, [], {}):
                    merged[k] = v
                elif isinstance(merged.get(k), list) and isinstance(v, list):
                    merged[k] = merged[k] + v
        elif isinstance(merged, list) and isinstance(r, list):
            merged = merged + r
    return merged


def propose_selector(cfg: LLMConfig, html: str) -> str | None:
    """Recipe auto-healing: propose a CSS selector for the main content
    container given the page HTML. Returns None when no confident answer."""
    # give the model structure, not bulk: collapse long text runs
    condensed = re.sub(r">[^<>]{400,}<", "><…</", html)
    condensed = condensed[:30_000]
    system = (
        "You are a CSS-selector expert repairing a broken scraping recipe. "
        "Given page HTML, reply with ONLY one CSS selector identifying the "
        "element that contains the page's main content (article body, post, "
        "or primary data). Prefer id/class-based selectors over bare tags. "
        "Reply with the selector alone, nothing else."
    )
    try:
        reply = complete(cfg, [{"role": "system", "content": system},
                               {"role": "user", "content": condensed}], max_tokens=100)
    except LLMError:
        return None
    line = reply.strip().splitlines()[0].strip() if reply.strip() else ""
    line = line.strip("`\"' ").split()[0] if line else ""
    # basic sanity: CSS-selector-ish, not prose
    if not line or len(line) > 120 or " " in line and not re.match(r"^[\w.#\[:~>*\-\s\[\]()=\\,]+$", line):
        return None
    return line