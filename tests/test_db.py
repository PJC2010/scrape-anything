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

def test_doc_id_url_normalization():
    from scrape_anything.models import ScrapedDoc

    a = ScrapedDoc(url="https://Example.COM/page/", host="example.com", title="T", text="x")
    b = ScrapedDoc(url="https://example.com/page", host="example.com", title="T", text="x")
    assert a.id == b.id


def test_doc_streams_independent():
    from scrape_anything.models import ScrapedDoc

    with DB(__import__("pathlib").Path("/tmp/_t_doc_streams.sqlite3")) as d:
        pass
    import tempfile, pathlib
    with DB(pathlib.Path(tempfile.mkdtemp()) / "s.sqlite3") as d:
        doc = ScrapedDoc(url="https://x.example/a", host="x.example", title="t")
        assert d.doc_add(doc.id, doc.url, "page", None, "t", "x.example", stream="jsonl") is True
        assert d.doc_add(doc.id, doc.url, "page", None, "t", "x.example", stream="jsonl") is False
        assert d.doc_add(doc.id, doc.url, "page", None, "t", "x.example", stream="csv") is True


def test_cache_final_url_roundtrip(tmp_path):
    with DB(tmp_path / "c.sqlite3") as d:
        d.cache_put("k", "https://a.example", 200, "text/html", {}, b"x",
                    final_url="https://a.example/")
        hit = d.cache_get("k", max_age=60)
        assert hit["final_url"] == "https://a.example/"
