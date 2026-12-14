"""CLI smoke tests (offline parts)."""

from typer.testing import CliRunner

from scrape_anything.cli import app

runner = CliRunner()


def test_no_args_shows_help():
    result = runner.invoke(app, [])
    assert result.exit_code == 0
    assert "URL or host" in result.output


def test_profiles():
    result = runner.invoke(app, ["profiles"])
    assert result.exit_code == 0
    assert "chrome-default" in result.output


def test_cache_inspect(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRAPE_ANYTHING_HOME", str(tmp_path))
    result = runner.invoke(app, ["cache"])
    assert result.exit_code == 0
    assert "cache entries" in result.output


def test_cache_clear(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRAPE_ANYTHING_HOME", str(tmp_path))
    result = runner.invoke(app, ["cache", "--clear"])
    assert result.exit_code == 0
    assert "cleared" in result.output


def test_doctor(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRAPE_ANYTHING_HOME", str(tmp_path))
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert "curl_cffi" in result.output

def test_crawl_cli_streams_pages(tmp_path, monkeypatch):
    """--crawl end-to-end through the CLI with a fake engine."""
    monkeypatch.setenv("SCRAPE_ANYTHING_HOME", str(tmp_path))
    import scrape_anything.cli as cli
    from scrape_anything.engine.fetcher import FetchResult

    body = "<p>" + ("content here. " * 20) + "</p>"

    def page(links):
        return f"<html><body><main>{body}</main>{links}</body></html>"

    pages = {
        "https://example.com/": page('<a href="/a/">A</a><a href="/b/">B</a>'),
        "https://example.com/a": page(""),
        "https://example.com/b": page(""),
    }

    class FakeEngine:
        def __init__(self, **kwargs):
            pass

        def fetch(self, url, **kwargs):
            if url.endswith("/robots.txt"):
                body_, ctype = "User-agent: *\n", "text/plain"
            elif url in pages:
                body_, ctype = pages[url], "text/html"
            else:
                body_, ctype = "<html>x</html>", "text/html"
            status = 200 if (url in pages or url.endswith("/robots.txt")) else 404
            return FetchResult(
                url=url, status=status, body=body_.encode(),
                headers={"content-type": ctype}, final_url=url, elapsed=0.0,
            )

        def close(self):
            pass

    monkeypatch.setattr(cli, "EscalationEngine", FakeEngine)
    out = tmp_path / "c.jsonl"
    result = runner.invoke(
        app, ["https://example.com/", "--crawl", "--depth", "1", "--jsonl", str(out)]
    )
    assert result.exit_code == 0, result.output
    assert "crawl summary" in result.output
    lines = [ln for ln in out.read_text().splitlines() if ln.strip()]
    assert len(lines) == 3  # seed + /a/ + /b/


def test_crawl_cli_bad_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRAPE_ANYTHING_HOME", str(tmp_path))
    result = runner.invoke(app, ["https://example.com/", "--crawl", "--scope", "nope"])
    assert result.exit_code == 2
    assert "host | path | any" in result.output


def test_write_json_accepts_dict(tmp_path):
    from scrape_anything.output import write_json

    p = tmp_path / "o.json"
    write_json({"url": "https://x", "status": 200}, str(p))
    import json

    assert json.loads(p.read_text())["status"] == 200
