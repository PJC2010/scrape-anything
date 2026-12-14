"""SQLite-backed state: HTTP cache, per-host memory, generic key/value.

Single WAL-mode database under ~/.local/share/scrape-anything/state.sqlite3
(override with SCRAPE_ANYTHING_HOME). Crash-safe and dependency-free.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    cache_key  TEXT PRIMARY KEY,
    url        TEXT NOT NULL,
    status     INTEGER NOT NULL,
    content_type TEXT,
    headers    TEXT,           -- JSON of selected response headers
    body       BLOB,
    fetched_at REAL NOT NULL,
    hits       INTEGER NOT NULL DEFAULT 1,
    final_url  TEXT
);
CREATE TABLE IF NOT EXISTS host_memory (
    host        TEXT PRIMARY KEY,
    tier        INTEGER,            -- winning fetch tier (M3+); NULL until known
    notes       TEXT,
    success_rate REAL,
    last_ok_at  REAL,
    last_fail_at REAL,
    consecutive_failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS docs (
    id         TEXT NOT NULL,
    stream     TEXT NOT NULL DEFAULT 'default',
    url        TEXT NOT NULL,
    kind       TEXT,
    platform   TEXT,
    title      TEXT,
    host       TEXT,
    scraped_at REAL NOT NULL,
    PRIMARY KEY (id, stream)
);
CREATE INDEX IF NOT EXISTS idx_docs_host ON docs(host);
CREATE INDEX IF NOT EXISTS idx_cache_fetched ON cache(fetched_at);
CREATE TABLE IF NOT EXISTS recipes (
    host          TEXT PRIMARY KEY,
    body_selector TEXT,
    title_selector TEXT,
    version       INTEGER NOT NULL DEFAULT 1,
    status        TEXT NOT NULL DEFAULT 'ok',  -- ok | broken
    updated_at    REAL NOT NULL
);
"""


def default_home() -> Path:
    home = os.environ.get("SCRAPE_ANYTHING_HOME")
    if home:
        return Path(home).expanduser()
    return Path(
        os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
    ) / "scrape-anything"


class DB:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            p = default_home()
            p.mkdir(parents=True, exist_ok=True)
            path = p / "state.sqlite3"
        self.path = str(path)
        self._conn = sqlite3.connect(self.path, timeout=30)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._migrate()
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def _migrate(self) -> None:
        """Pre-stream docs table -> per-(id, stream) primary key;
        cache table gains final_url."""
        cols = [r[1] for r in self._conn.execute("PRAGMA table_info(docs)")]
        if cols and "stream" not in cols:
            self._conn.execute("DROP TABLE docs")
            self._conn.commit()
        cache_cols = [r[1] for r in self._conn.execute("PRAGMA table_info(cache)")]
        if cache_cols and "final_url" not in cache_cols:
            self._conn.execute("ALTER TABLE cache ADD COLUMN final_url TEXT")
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "DB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- HTTP cache -------------------------------------------------------

    def cache_get(self, cache_key: str, max_age: float) -> dict | None:
        row = self._conn.execute(
            "SELECT url, status, content_type, headers, body, fetched_at "
            "FROM cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        if row is None:
            return None
        url, status, ctype, headers, body, fetched_at = row
        if time.time() - fetched_at > max_age:
            return None
        self._conn.execute(
            "UPDATE cache SET hits = hits + 1 WHERE cache_key = ?", (cache_key,)
        )
        self._conn.commit()
        import json

        final_url_row = self._conn.execute(
            "SELECT final_url FROM cache WHERE cache_key = ?", (cache_key,)
        ).fetchone()
        return {
            "url": url,
            "status": status,
            "content_type": ctype,
            "headers": json.loads(headers or "{}"),
            "body": body,
            "fetched_at": fetched_at,
            "final_url": (final_url_row[0] if final_url_row else None) or url,
        }

    def cache_put(
        self,
        cache_key: str,
        url: str,
        status: int,
        content_type: str | None,
        headers: dict,
        body: bytes,
        final_url: str | None = None,
    ) -> None:
        import json

        self._conn.execute(
            "INSERT OR REPLACE INTO cache "
            "(cache_key, url, status, content_type, headers, body, fetched_at, final_url) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (cache_key, url, status, content_type, json.dumps(headers), body,
             time.time(), final_url or url),
        )
        self._conn.commit()

    def cache_clear(self) -> int:
        n = self._conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
        self._conn.execute("DELETE FROM cache")
        self._conn.commit()
        return n

    # -- Host memory ------------------------------------------------------

    def host_record_ok(self, host: str, tier: int | None = None) -> None:
        now = time.time()
        self._conn.execute(
            """
            INSERT INTO host_memory (host, tier, success_rate, last_ok_at, consecutive_failures)
            VALUES (?, ?, 1.0, ?, 0)
            ON CONFLICT(host) DO UPDATE SET
                tier = COALESCE(excluded.tier, host_memory.tier),
                last_ok_at = excluded.last_ok_at,
                consecutive_failures = 0,
                success_rate = MIN(1.0, host_memory.success_rate * 1.1 + 0.1)
            """,
            (host, tier, now),
        )
        self._conn.commit()

    def host_record_fail(self, host: str) -> None:
        now = time.time()
        self._conn.execute(
            """
            INSERT INTO host_memory (host, consecutive_failures, last_fail_at, success_rate)
            VALUES (?, 1, ?, 0.0)
            ON CONFLICT(host) DO UPDATE SET
                consecutive_failures = host_memory.consecutive_failures + 1,
                last_fail_at = excluded.last_fail_at,
                success_rate = host_memory.success_rate * 0.7
            """,
            (host, now),
        )
        self._conn.commit()

    # -- document store (dedup) --------------------------------------------

    def doc_add(self, doc_id: str, url: str, kind: str | None, platform: str | None,
                title: str | None, host: str | None, stream: str = "default") -> bool:
        """Record a scraped document in a stream. Returns False if already seen."""
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO docs (id, stream, url, kind, platform, title, host, scraped_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (doc_id, stream, url, kind, platform, title, host, time.time()),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def doc_seen(self, doc_id: str, stream: str = "default") -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM docs WHERE id = ? AND stream = ?", (doc_id, stream)
        ).fetchone()
        return row is not None

    def host_set_note(self, host: str, note: str) -> None:
        self._conn.execute(
            "UPDATE host_memory SET notes = ? WHERE host = ?", (note, host)
        )
        self._conn.commit()

    # -- extraction recipes (M6) ---------------------------------------------

    def recipe_get(self, host: str) -> dict | None:
        row = self._conn.execute(
            "SELECT host, body_selector, title_selector, version, status, updated_at "
            "FROM recipes WHERE host = ?",
            (host,),
        ).fetchone()
        if row is None:
            return None
        keys = ("host", "body_selector", "title_selector", "version", "status", "updated_at")
        return dict(zip(keys, row))

    def recipe_put(
        self,
        host: str,
        body_selector: str | None,
        title_selector: str | None = None,
        status: str = "ok",
    ) -> int:
        """Insert or replace a recipe; bumps version on replace. Returns version."""
        row = self._conn.execute(
            "SELECT version FROM recipes WHERE host = ?", (host,)
        ).fetchone()
        version = (row[0] + 1) if row else 1
        self._conn.execute(
            "INSERT OR REPLACE INTO recipes "
            "(host, body_selector, title_selector, version, status, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (host, body_selector, title_selector, version, status, time.time()),
        )
        self._conn.commit()
        return version

    def recipe_mark_broken(self, host: str) -> None:
        self._conn.execute(
            "UPDATE recipes SET status = 'broken', updated_at = ? WHERE host = ?",
            (time.time(), host),
        )
        self._conn.commit()

    def recipe_list(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT host, body_selector, title_selector, version, status, updated_at "
            "FROM recipes ORDER BY host"
        ).fetchall()
        keys = ("host", "body_selector", "title_selector", "version", "status", "updated_at")
        return [dict(zip(keys, r)) for r in rows]

    def host_get(self, host: str) -> dict | None:
        row = self._conn.execute(
            "SELECT host, tier, notes, success_rate, last_ok_at, last_fail_at, "
            "consecutive_failures FROM host_memory WHERE host = ?",
            (host,),
        ).fetchone()
        if row is None:
            return None
        keys = ("host", "tier", "notes", "success_rate", "last_ok_at", "last_fail_at", "consecutive_failures")
        return dict(zip(keys, row))