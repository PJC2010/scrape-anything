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

def test_write_json_accepts_dict(tmp_path):
    from scrape_anything.output import write_json

    p = tmp_path / "o.json"
    write_json({"url": "https://x", "status": 200}, str(p))
    import json

    assert json.loads(p.read_text())["status"] == 200
