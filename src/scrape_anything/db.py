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
    hits       INTEGER NOT NULL DEFAULT 1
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
CREATE INDEX IF NOT EXISTS idx_cache_fetched ON cache(fetched_at);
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
        self._conn.executescript(SCHEMA)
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

        return {
            "url": url,
            "status": status,
            "content_type": ctype,
            "headers": json.loads(headers or "{}"),
            "body": body,
            "fetched_at": fetched_at,
        }

    def cache_put(
        self,
        cache_key: str,
        url: str,
        status: int,
        content_type: str | None,
        headers: dict,
        body: bytes,
    ) -> None:
        import json

        self._conn.execute(
            "INSERT OR REPLACE INTO cache "
            "(cache_key, url, status, content_type, headers, body, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cache_key, url, status, content_type, json.dumps(headers), body, time.time()),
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

    def host_set_note(self, host: str, note: str) -> None:
        self._conn.execute(
            "UPDATE host_memory SET notes = ? WHERE host = ?", (note, host)
        )
        self._conn.commit()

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