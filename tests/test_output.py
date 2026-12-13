"""Output writer tests (offline)."""

import json

from scrape_anything.db import DB
from scrape_anything.models import Media, ScrapedDoc
from scrape_anything.output import download_media, write_csv, write_jsonl


def make_doc(url="https://example.com/a", title="T"):
    d = ScrapedDoc(url=url, host="example.com", title=title, text="body text here")
    d.media = [Media(type="image", url="https://example.com/x.jpg")]
    return d


def test_jsonl_append_and_dedup(tmp_path):
    p = tmp_path / "out.jsonl"
    with DB(tmp_path / "t.sqlite3") as db:
        d = make_doc()
        assert write_jsonl(d, str(p), db=db) is True
        # same doc again -> duplicate
        assert write_jsonl(d, str(p), db=db) is False
        # different doc -> appended
        d2 = make_doc(url="https://example.com/b", title="T2")
        assert write_jsonl(d2, str(p), db=db) is True
    lines = [json.loads(l) for l in p.read_text().splitlines()]
    assert len(lines) == 2
    assert lines[0]["title"] == "T"


def test_csv_append_and_dedup(tmp_path):
    p = tmp_path / "out.csv"
    with DB(tmp_path / "t.sqlite3") as db:
        d = make_doc()
        assert write_csv([d], str(p), db=db) == 1
        assert write_csv([d], str(p), db=db) == 0
        d2 = make_doc(url="https://example.com/b", title="T2")
        assert write_csv([d2], str(p), db=db) == 1
    text = p.read_text()
    assert text.count("\n") == 3  # header + 2 rows
    assert "T2" in text


class FakeFetchResult:
    def __init__(self, status, body):
        self.status = status
        self.body = body


class FakeFetcher:
    def __init__(self):
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        return FakeFetchResult(200, b"JPEGDATA")

    def close(self):
        pass


def test_download_media(tmp_path):
    d = make_doc()
    ff = FakeFetcher()
    n = download_media(d, str(tmp_path / "media"), fetcher=ff)
    assert n == 1
    assert d.media[0].local_path
    files = list((tmp_path / "media").iterdir())
    assert len(files) == 1
    assert files[0].read_bytes() == b"JPEGDATA"
    assert ff.calls == ["https://example.com/x.jpg"]


def test_download_media_skips_failures(tmp_path):
    class FailFetcher(FakeFetcher):
        def get(self, url):
            return FakeFetchResult(404, b"")

    d = make_doc()
    n = download_media(d, str(tmp_path / "m2"), fetcher=FailFetcher())
    assert n == 0
    assert d.media[0].local_path is None


def test_jsonl_and_csv_dedup_independently(tmp_path):
    """The same doc going to both streams must not collide."""
    p_jsonl = tmp_path / "o.jsonl"
    p_csv = tmp_path / "o.csv"
    with DB(tmp_path / "t.sqlite3") as db:
        d = make_doc()
        assert write_jsonl(d, str(p_jsonl), db=db) is True
        assert write_csv([d], str(p_csv), db=db) == 1  # not shadowed by jsonl
        assert write_jsonl(d, str(p_jsonl), db=db) is False
        assert write_csv([d], str(p_csv), db=db) == 0
