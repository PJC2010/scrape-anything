import pytest

from scrape_anything.db import DB


@pytest.fixture()
def db(tmp_path):
    with DB(tmp_path / "test.sqlite3") as d:
        yield d


def test_cache_roundtrip(db):
    db.cache_put("k1", "https://example.com", 200, "text/html", {"content-type": "text/html"}, b"<html>hi</html>")
    hit = db.cache_get("k1", max_age=60)
    assert hit is not None
    assert hit["status"] == 200
    assert hit["body"] == b"<html>hi</html>"
    assert hit["headers"]["content-type"] == "text/html"


def test_cache_miss_expired(db):
    db.cache_put("k1", "https://example.com", 200, "text/html", {}, b"x")
    assert db.cache_get("k1", max_age=0) is None


def test_host_memory(db):
    db.host_record_ok("example.com", tier=1)
    h = db.host_get("example.com")
    assert h["tier"] == 1
    assert h["consecutive_failures"] == 0
    db.host_record_fail("example.com")
    h = db.host_get("example.com")
    assert h["consecutive_failures"] == 1
    assert h["success_rate"] < 1.0


def test_cache_clear(db):
    db.cache_put("k1", "https://a.com", 200, None, {}, b"x")
    db.cache_put("k2", "https://b.com", 200, None, {}, b"y")
    assert db.cache_clear() == 2