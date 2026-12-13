from scrape_anything.config import load_config


def test_defaults_without_config(tmp_path, monkeypatch):
    monkeypatch.delenv("SCRAPE_ANYTHING_CONFIG", raising=False)
    monkeypatch.delenv("SCRAPE_ANYTHING_PROXIES", raising=False)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    cfg = load_config()
    assert cfg.proxies.urls == []
    assert cfg.rate.start_delay == 0.5
    assert cfg.cache.ttl == 3600.0
    assert cfg.source is None


def test_toml_config(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text(
        '[proxies]\nurls = ["http://a:1", "http://b:2"]\n'
        "[rate]\nstart_delay = 1.5\nmax_delay = 60\n"
        "[cache]\nttl = 120\n"
    )
    monkeypatch.setenv("SCRAPE_ANYTHING_CONFIG", str(p))
    monkeypatch.delenv("SCRAPE_ANYTHING_PROXIES", raising=False)
    cfg = load_config()
    assert cfg.proxies.urls == ["http://a:1", "http://b:2"]
    assert cfg.rate.start_delay == 1.5
    assert cfg.rate.max_delay == 60.0
    assert cfg.cache.ttl == 120.0
    assert cfg.source == str(p)


def test_env_overrides_toml(tmp_path, monkeypatch):
    p = tmp_path / "config.toml"
    p.write_text('[proxies]\nurls = ["http://a:1"]\n')
    monkeypatch.setenv("SCRAPE_ANYTHING_CONFIG", str(p))
    monkeypatch.setenv("SCRAPE_ANYTHING_PROXIES", "http://x:9, socks5://y:8 ")
    cfg = load_config()
    assert cfg.proxies.urls == ["http://x:9", "socks5://y:8"]