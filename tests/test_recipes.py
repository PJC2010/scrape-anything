"""M6 tests: recipe caching, auto-healing, LLM schema extraction."""

from __future__ import annotations

import json

import pytest

from scrape_anything.db import DB
from scrape_anything.extract import llm as llmmod
from scrape_anything.extract import recipes
from scrape_anything.extract.llm import LLMConfig, _extract_json

BROKEN_HTML = """<html><body>
<article id="content"><h1>Old layout</h1><p>{body}</p></article>
</body></html>"""

NEW_HTML = """<html><body>
<div class="page-body"><main><h1>New layout</h1><p>{body}</p></main></div>
</body></html>"""

BODY = "meaningful body text. " * 20


@pytest.fixture()
def db(tmp_path):
    d = DB(tmp_path / "t.sqlite3")
    yield d
    d.close()


# -- derive / validate ---------------------------------------------------------


def test_derive_finds_content_selector():
    html = BROKEN_HTML.format(body=BODY)
    body_sel, title_sel = recipes.derive(html)
    assert body_sel is not None
    assert recipes.validate(html, body_sel)
    assert title_sel == "h1"


def test_validate_rejects_bogus_selectors():
    html = BROKEN_HTML.format(body=BODY)
    assert not recipes.validate(html, "article#missing")
    assert not recipes.validate(html, "%%%not a selector%%%")


# -- recipe cache lifecycle ----------------------------------------------------


def test_recipe_saved_then_reused(db):
    url = "https://site.example/post/1"
    html = BROKEN_HTML.format(body=BODY)

    doc1 = recipes.extract_page(html, url, db=db)
    assert doc1.extra.get("recipe_saved", "").startswith("article")
    assert db.recipe_get("site.example")["status"] == "ok"
    version = db.recipe_get("site.example")["version"]
    assert version == 1

    doc2 = recipes.extract_page(html, url, db=db)
    assert doc2.extra.get("recipe") == {"selector": doc1.extra["recipe_saved"], "version": 1}
    assert "recipe_saved" not in doc2.extra
    assert doc2.recipe_version == 1


def test_broken_recipe_detected_and_marked(db):
    url = "https://site.example/post/2"
    recipes.extract_page(BROKEN_HTML.format(body=BODY), url, db=db)
    # layout changed: article#content is gone
    doc = recipes.extract_page(NEW_HTML.format(body=BODY), url, db=db, llm=None)
    assert db.recipe_get("site.example")["status"] == "broken"
    # extraction still produced content via the heuristic fallback
    assert doc.text and "meaningful body text" in doc.text


def test_auto_heal_with_llm(db, monkeypatch):
    url = "https://site.example/post/3"
    recipes.extract_page(BROKEN_HTML.format(body=BODY), url, db=db)

    cfg = LLMConfig(model="test", base_url="http://localhost:1/v1", api_key=None)
    monkeypatch.setattr(llmmod, "complete", lambda cfg, messages, max_tokens=2000: "div.page-body")

    doc = recipes.extract_page(NEW_HTML.format(body=BODY), url, db=db, llm=cfg)
    healed = doc.extra.get("recipe_healed")
    assert healed and healed["selector"] == "div.page-body"
    rec = db.recipe_get("site.example")
    assert rec["status"] == "ok"
    assert rec["body_selector"] == "div.page-body"
    assert rec["version"] == 2  # bumped by the heal


def test_auto_heal_rejects_unverifiable_candidate(db, monkeypatch):
    url = "https://site.example/post/4"
    recipes.extract_page(BROKEN_HTML.format(body=BODY), url, db=db)

    cfg = LLMConfig(model="test", base_url="http://localhost:1/v1")
    monkeypatch.setattr(llmmod, "complete", lambda cfg, messages, max_tokens=2000: "aside.nonexistent")

    doc = recipes.extract_page(NEW_HTML.format(body=BODY), url, db=db, llm=cfg)
    assert "recipe_healed" not in doc.extra
    assert db.recipe_get("site.example")["status"] == "broken"


# -- LLM client ----------------------------------------------------------------


def test_extract_json_handles_fences_and_prose():
    assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert _extract_json('Sure! Here you go: {"a": [1,2]} hope that helps') == {"a": [1, 2]}
    assert _extract_json("[1, 2, 3]") == [1, 2, 3]


def test_extract_schema_single_chunk(monkeypatch):
    calls = []

    def fake_complete(cfg, messages, max_tokens=2000):
        calls.append(messages)
        return '{"title": "T", "items": [{"name": "x"}]}'

    monkeypatch.setattr(llmmod, "complete", fake_complete)
    cfg = LLMConfig(model="m", base_url="http://x/v1")
    out = llmmod.extract_schema(cfg, "page text", {"type": "object"}, url="https://e.com", title="t")
    assert out == {"title": "T", "items": [{"name": "x"}]}
    assert len(calls) == 1
    assert "Schema:" in calls[0][1]["content"]


def test_extract_schema_merges_chunks(monkeypatch):
    replies = iter(
        [
            '{"items": [{"name": "a"}]}',
            '{"items": [{"name": "b"}], "total": 2}',
        ]
    )
    monkeypatch.setattr(llmmod, "complete", lambda cfg, messages, max_tokens=2000: next(replies))
    cfg = LLMConfig(model="m", base_url="http://x/v1")
    long_text = "word " * (llmmod.CHUNK_CHARS // 5 + 10)  # ~24k chars: exactly 2 chunks
    out = llmmod.extract_schema(cfg, long_text, {})
    assert out["items"] == [{"name": "a"}, {"name": "b"}]
    assert out["total"] == 2


def test_extract_schema_via_llm_in_extract_page(db, monkeypatch):
    monkeypatch.setattr(
        llmmod, "complete", lambda cfg, messages, max_tokens=2000: '{"summary": "s"}'
    )
    cfg = LLMConfig(model="m", base_url="http://x/v1")
    doc = recipes.extract_page(
        BROKEN_HTML.format(body=BODY),
        "https://site.example/post/5",
        db=db,
        llm=cfg,
        schema='{"type": "object"}',
    )
    assert doc.extra.get("llm") == {"summary": "s"}


def test_llm_config_from_env(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("SCRAPE_LLM_API_KEY", raising=False)
    monkeypatch.delenv("SCRAPE_LLM_BASE_URL", raising=False)
    assert llmmod.from_env() is None
    monkeypatch.setenv("SCRAPE_LLM_BASE_URL", "http://localhost:11434/v1")
    cfg = llmmod.from_env()
    assert cfg is not None and cfg.base_url == "http://localhost:11434/v1"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    cfg = llmmod.from_env()
    assert cfg.api_key == "sk-test"