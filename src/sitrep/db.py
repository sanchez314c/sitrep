"""SQLite database: single-owner thread, serialized ops, migrations.

sqlite3 connections are NOT safe for concurrent use. Every statement
(read or write) is therefore executed on one dedicated owner thread; async
callers await the result, sync callers block on it. This keeps the writer
serialized without any cross-thread use of a connection object.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import queue
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Sequence

from sitrep.clock import Clock, WallClock

SCHEMA_VERSION = 1

SCHEMA_SQL = """\
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=5000;
PRAGMA foreign_keys=ON;
PRAGMA temp_store=MEMORY;
PRAGMA mmap_size=268435456;

CREATE TABLE IF NOT EXISTS sources(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, owner_group TEXT NOT NULL,
  country TEXT, region TEXT, tier INTEGER NOT NULL CHECK(tier BETWEEN 1 AND 4),
  state_affiliated INTEGER NOT NULL DEFAULT 0, state_country TEXT,
  wire_syndicated INTEGER NOT NULL DEFAULT 0,
  class TEXT NOT NULL DEFAULT 'news',
  lang TEXT DEFAULT 'en', homepage TEXT);

CREATE TABLE IF NOT EXISTS feeds(
  id INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
  url TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'rss',
  category_hint TEXT, min_s INTEGER, max_s INTEGER, interval_s INTEGER,
  etag TEXT, last_modified TEXT, body_hash TEXT,
  next_due_at INTEGER, last_poll_at INTEGER, last_ok_at INTEGER, last_new_item_at INTEGER,
  median_gap_s INTEGER, consec_fail INTEGER DEFAULT 0, last_status INTEGER, last_error TEXT,
  state TEXT NOT NULL DEFAULT 'active', enabled INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS feeds_due ON feeds(next_due_at) WHERE enabled=1 AND state!='disabled';

CREATE TABLE IF NOT EXISTS feed_health_daily(
  feed_id INTEGER, day TEXT, polls INTEGER DEFAULT 0, ok INTEGER DEFAULT 0,
  not_modified INTEGER DEFAULT 0, errors INTEGER DEFAULT 0,
  items_new INTEGER DEFAULT 0, avg_latency_ms INTEGER DEFAULT 0,
  p95_latency_ms INTEGER DEFAULT 0,
  PRIMARY KEY(feed_id, day)) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS articles(
  id INTEGER PRIMARY KEY, feed_id INTEGER NOT NULL, source_id TEXT NOT NULL,
  url TEXT NOT NULL, canon_url TEXT NOT NULL, url_key BLOB NOT NULL UNIQUE,
  title TEXT NOT NULL, title_key BLOB NOT NULL, summary TEXT,
  published_at INTEGER NOT NULL, first_seen_at INTEGER NOT NULL,
  wire_origin TEXT, origin_key TEXT NOT NULL, backfill INTEGER DEFAULT 0,
  revision_count INTEGER DEFAULT 0, cluster_id INTEGER REFERENCES clusters(id),
  alert_json TEXT);
CREATE INDEX IF NOT EXISTS art_cluster ON articles(cluster_id);
CREATE INDEX IF NOT EXISTS art_pub ON articles(published_at);
CREATE INDEX IF NOT EXISTS art_titlekey ON articles(source_id, title_key, published_at);

CREATE TABLE IF NOT EXISTS clusters(
  id INTEGER PRIMARY KEY, rep_title TEXT NOT NULL, llm_title TEXT,
  first_seen_at INTEGER NOT NULL, last_update_at INTEGER NOT NULL,
  member_count INTEGER DEFAULT 0, independent_count INTEGER DEFAULT 0,
  state_count INTEGER DEFAULT 0, x_count INTEGER DEFAULT 0,
  tier_min INTEGER, region_count INTEGER DEFAULT 0, corroboration REAL DEFAULT 0,
  confirm_label TEXT NOT NULL DEFAULT 'SINGLE_SOURCE',
  heur_severity INTEGER DEFAULT 1, severity INTEGER DEFAULT 1,
  severity_src TEXT DEFAULT 'heuristic', severity_reason TEXT,
  category TEXT, region TEXT, country TEXT, summary TEXT,
  entities_json TEXT, claims_status TEXT, claims_note TEXT,
  unverified_high INTEGER DEFAULT 0,
  llm_status TEXT DEFAULT 'none', llm_input_hash TEXT, llm_at INTEGER,
  rank REAL DEFAULT 0, is_alert INTEGER DEFAULT 0,
  hidden INTEGER DEFAULT 0, merged_into INTEGER);
CREATE INDEX IF NOT EXISTS cl_rank ON clusters(hidden, rank DESC);
CREATE INDEX IF NOT EXISTS cl_upd ON clusters(last_update_at);
CREATE INDEX IF NOT EXISTS cl_sev ON clusters(severity DESC, last_update_at DESC);

CREATE TABLE IF NOT EXISTS cluster_origins(
  cluster_id INTEGER, origin_key TEXT, tier INTEGER, region TEXT,
  state INTEGER, class TEXT DEFAULT 'news', n INTEGER,
  PRIMARY KEY(cluster_id, origin_key)) WITHOUT ROWID;

CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
  title, summary, content='articles', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2');

CREATE TRIGGER IF NOT EXISTS articles_ai AFTER INSERT ON articles BEGIN
  INSERT INTO articles_fts(rowid, title, summary)
    VALUES (new.id, new.title, new.summary);
END;
CREATE TRIGGER IF NOT EXISTS articles_ad AFTER DELETE ON articles BEGIN
  INSERT INTO articles_fts(articles_fts, rowid, title, summary)
    VALUES ('delete', old.id, old.title, old.summary);
END;
CREATE TRIGGER IF NOT EXISTS articles_au AFTER UPDATE OF title, summary ON articles BEGIN
  INSERT INTO articles_fts(articles_fts, rowid, title, summary)
    VALUES ('delete', old.id, old.title, old.summary);
  INSERT INTO articles_fts(rowid, title, summary)
    VALUES (new.id, new.title, new.summary);
END;

CREATE TABLE IF NOT EXISTS llm_queue(
  cluster_id INTEGER PRIMARY KEY, reason TEXT, priority INTEGER,
  enqueued_at INTEGER, attempts INTEGER DEFAULT 0);

CREATE TABLE IF NOT EXISTS llm_calls(
  id INTEGER PRIMARY KEY, at INTEGER, model TEXT, purpose TEXT,
  tokens_in INTEGER, tokens_out INTEGER, latency_ms INTEGER,
  status TEXT, error TEXT);

CREATE TABLE IF NOT EXISTS briefs(
  id INTEGER PRIMARY KEY, created_at INTEGER, model TEXT,
  headline TEXT, body_json TEXT, input_hash TEXT);

CREATE TABLE IF NOT EXISTS events_log(
  id INTEGER PRIMARY KEY, at INTEGER, type TEXT,
  cluster_id INTEGER, payload TEXT);

CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""

# A job is (callable(conn) -> Any, future). None on the queue shuts the thread down.
_Job = tuple[Callable[[sqlite3.Connection], Any], "concurrent.futures.Future"]


class Database:
    """Thread-wrapped SQLite single-writer.

    All statements run on one owner thread; callers await (or block on) the
    result. Read-modify-write sequences that must be atomic belong in a single
    callable (see ``run``) so no other statement interleaves.
    """

    def __init__(self, db_path: Path, clock: Clock | None = None) -> None:
        self.db_path = Path(db_path)
        self.clock = clock or WallClock()
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._closed = False

    # --- owner thread ---

    def _worker(self) -> None:
        conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(SCHEMA_SQL)
            conn.execute(
                "INSERT OR REPLACE INTO kv(k, v) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            conn.commit()
            while True:
                job = self._jobs.get()
                if job is None:
                    break
                fn, fut = job
                if not fut.set_running_or_notify_cancel():
                    continue
                try:
                    fut.set_result(fn(conn))
                except BaseException as exc:  # propagate to the caller
                    fut.set_exception(exc)
            conn.commit()
        finally:
            conn.close()

    def _ensure_started(self) -> threading.Thread:
        thread = self._thread
        if thread is not None and thread.is_alive():
            return thread
        with self._start_lock:
            thread = self._thread
            if thread is not None and thread.is_alive():
                return thread
            if self._closed:
                raise RuntimeError("database is closed")
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            thread = threading.Thread(
                target=self._worker, name="sitrep-db", daemon=True
            )
            thread.start()
            self._thread = thread
            return thread

    # --- job submission ---

    def _submit_sync(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        self._ensure_started()
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._jobs.put((fn, fut))
        return fut.result()

    async def _submit(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        self._ensure_started()
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._jobs.put((fn, fut))
        return await asyncio.wrap_future(fut)

    async def run(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        """Run an arbitrary callable on the owner thread (atomic unit)."""
        return await self._submit(fn)

    def run_sync(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        return self._submit_sync(fn)

    # --- sync writer ops (used by tests and seeding) ---

    def _execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        self._submit_sync(lambda conn: conn.execute(sql, params).close())

    def _executemany(self, sql: str, params_seq: Sequence[Sequence[Any]]) -> None:
        self._submit_sync(lambda conn: conn.executemany(sql, params_seq).close())

    def _commit(self) -> None:
        self._submit_sync(lambda conn: conn.commit() if conn.in_transaction else None)

    def _fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return self._submit_sync(lambda conn: conn.execute(sql, params).fetchall())

    def _fetchone(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        return self._submit_sync(lambda conn: conn.execute(sql, params).fetchone())

    # --- async API ---

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        await self._submit(lambda conn: conn.execute(sql, params).close())

    async def execute_returning(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Execute INSERT and return lastrowid."""
        def _run(conn: sqlite3.Connection) -> int:
            return conn.execute(sql, params).lastrowid or 0
        return await self._submit(_run)

    async def insert_ignoring(
        self, sql: str, params: Sequence[Any] = ()
    ) -> int | None:
        """Execute an INSERT OR IGNORE style statement.

        Returns the new rowid, or None when the insert was skipped (conflict).
        Never returns a stale rowid from a previous statement.
        """
        def _run(conn: sqlite3.Connection) -> int | None:
            cur = conn.execute(sql, params)
            if cur.rowcount == 0:
                return None
            return cur.lastrowid or None
        return await self._submit(_run)

    async def executemany(
        self, sql: str, params_seq: Sequence[Sequence[Any]]
    ) -> None:
        await self._submit(lambda conn: conn.executemany(sql, params_seq).close())

    async def commit(self) -> None:
        await self._submit(lambda conn: conn.commit() if conn.in_transaction else None)

    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return await self._submit(lambda conn: conn.execute(sql, params).fetchall())

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        return await self._submit(lambda conn: conn.execute(sql, params).fetchone())

    # --- introspection / lifecycle ---

    def get_reader(self) -> sqlite3.Connection:
        """Open a separate read-only connection (for callers in other threads)."""
        conn = sqlite3.connect(
            f"file:{self.db_path}?mode=ro", uri=True, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return conn

    async def init(self) -> None:
        await self._submit(lambda conn: None)

    def init_sync(self) -> None:
        self._submit_sync(lambda conn: None)

    def close(self) -> None:
        thread = self._thread
        if thread is not None and thread.is_alive():
            self._jobs.put(None)
            thread.join(timeout=10)
        self._thread = None
        self._closed = True

    # --- convenience ---

    async def kv_get(self, key: str) -> str | None:
        row = await self.fetchone("SELECT v FROM kv WHERE k=?", (key,))
        return row["v"] if row else None

    async def kv_set(self, key: str, value: str) -> None:
        await self.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (key, value))
        await self.commit()

    async def emit_event(self, event_type: str, cluster_id: int | None, payload: dict) -> int:
        eid = await self.execute_returning(
            "INSERT INTO events_log(at,type,cluster_id,payload) VALUES(?,?,?,?)",
            (int(self.clock.now()), event_type, cluster_id, json.dumps(payload)),
        )
        await self.commit()
        return eid

    async def log_llm_call(
        self, model: str, purpose: str, tokens_in: int, tokens_out: int,
        latency_ms: int, status: str, error: str | None = None,
    ) -> None:
        await self.execute(
            "INSERT INTO llm_calls(at,model,purpose,tokens_in,tokens_out,latency_ms,status,error)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (int(self.clock.now()), model, purpose, tokens_in, tokens_out,
             latency_ms, status, error),
        )
        await self.commit()
