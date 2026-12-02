"""SQLite storage: schema, connection handling and small helpers.

The database runs in WAL mode. A single writer connection per thread plus a
process-wide write lock keeps writes serialized while readers keep working.
Full-text search uses FTS5 with an external-content table over the precomputed
search_tokens column (bigram tokens for CJK, words for latin scripts).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    subscribers INTEGER,
    enabled INTEGER NOT NULL DEFAULT 1,
    priority INTEGER NOT NULL DEFAULT 50,
    interval_seconds INTEGER,
    tags TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT NOT NULL DEFAULT '',
    error_count INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    last_crawl_at INTEGER,
    next_crawl_at INTEGER,
    last_duration_ms INTEGER,
    message_count INTEGER NOT NULL DEFAULT 0,
    newest_msg_id INTEGER,
    oldest_msg_id INTEGER,
    backfill_done INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_channels_due ON channels(enabled, next_crawl_at);
CREATE INDEX IF NOT EXISTS idx_channels_status ON channels(status);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    msg_id INTEGER NOT NULL,
    posted_at INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    html TEXT NOT NULL DEFAULT '',
    search_tokens TEXT NOT NULL DEFAULT '',
    media_type TEXT,
    media_url TEXT,
    thumb_url TEXT,
    link_url TEXT,
    link_title TEXT,
    link_description TEXT,
    link_image TEXT,
    views INTEGER,
    forwards INTEGER,
    replies INTEGER,
    reply_to_msg_id INTEGER,
    forwarded_from TEXT,
    hashtags TEXT NOT NULL DEFAULT '',
    mentions TEXT NOT NULL DEFAULT '',
    reactions TEXT NOT NULL DEFAULT '',
    is_pinned INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0,
    edited_at INTEGER,
    ingested_at INTEGER NOT NULL,
    UNIQUE(channel_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_messages_channel_date ON messages(channel_id, posted_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(posted_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_channel_msg ON messages(channel_id, msg_id);

CREATE TABLE IF NOT EXISTS content_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    pattern TEXT NOT NULL,
    match_type TEXT NOT NULL DEFAULT 'keyword',
    action TEXT NOT NULL DEFAULT 'reject',
    enabled INTEGER NOT NULL DEFAULT 1,
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_content_rules_enabled ON content_rules(enabled, id);

CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    username TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'zh',
    results_per_page INTEGER NOT NULL DEFAULT 5,
    hide_nsfw INTEGER NOT NULL DEFAULT 0,
    is_blocked INTEGER NOT NULL DEFAULT 0,
    search_count INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_users_last_seen ON users(last_seen_at DESC);

CREATE TABLE IF NOT EXISTS admins (
    username TEXT PRIMARY KEY COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    last_login_at INTEGER
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS crawl_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id INTEGER REFERENCES channels(id) ON DELETE SET NULL,
    channel_username TEXT NOT NULL DEFAULT '',
    started_at INTEGER NOT NULL,
    finished_at INTEGER,
    status TEXT NOT NULL DEFAULT 'running',
    pages INTEGER NOT NULL DEFAULT 0,
    messages_new INTEGER NOT NULL DEFAULT 0,
    messages_updated INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_crawl_logs_started ON crawl_logs(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_crawl_logs_channel ON crawl_logs(channel_id, started_at DESC);

CREATE TABLE IF NOT EXISTS search_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    query TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'web',
    results INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    user_id INTEGER,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_search_logs_created ON search_logs(created_at DESC);

CREATE TABLE IF NOT EXISTS discoveries (
    username TEXT PRIMARY KEY COLLATE NOCASE,
    title TEXT NOT NULL DEFAULT '',
    subscribers INTEGER,
    source_channel_id INTEGER,
    source_username TEXT NOT NULL DEFAULT '',
    seen_count INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'new',
    channel_id INTEGER,
    first_seen_at INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_discoveries_status ON discoveries(status, last_seen_at DESC);

CREATE TABLE IF NOT EXISTS api_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    prefix TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    last_used_at INTEGER,
    request_count INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS saved_searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    keyword TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    last_notified_at INTEGER,
    UNIQUE(user_id, keyword)
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs(created_at DESC);
"""

FTS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts
USING fts5(search_tokens, content='messages', content_rowid='id', tokenize='unicode61 remove_diacritics 2');

CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, search_tokens) VALUES (new.id, new.search_tokens);
END;

CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, search_tokens) VALUES ('delete', old.id, old.search_tokens);
END;

CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, search_tokens) VALUES ('delete', old.id, old.search_tokens);
    INSERT INTO messages_fts(rowid, search_tokens) VALUES (new.id, new.search_tokens);
END;
"""


class Database:
    """Thread-local SQLite connections with WAL, retry and transaction helpers."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._connections: list[sqlite3.Connection] = []
        self._connections_lock = threading.Lock()
        self.fts_available = True

    # ------------------------------------------------------------ connections

    def _new_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("PRAGMA cache_size=-20000")
            conn.execute("PRAGMA mmap_size=268435456")
        except sqlite3.DatabaseError as exc:  # pragma: no cover - filesystem oddities
            logger.warning("SQLite pragma setup failed: %s", exc)
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._new_connection()
            self._local.conn = conn
            with self._connections_lock:
                self._connections.append(conn)
        return conn

    # --------------------------------------------------------------- lifecycle

    def init(self) -> None:
        with self._write_lock:
            conn = self.conn
            conn.executescript(SCHEMA_SQL)
            self._migrate(conn)
            try:
                conn.executescript(FTS_SQL)
                self.fts_available = True
            except sqlite3.OperationalError as exc:
                self.fts_available = False
                logger.warning("FTS5 is unavailable, falling back to LIKE search: %s", exc)
            current = conn.execute("PRAGMA user_version").fetchone()[0]
            if current < SCHEMA_VERSION:
                conn.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
        logger.info("Database ready at %s (fts5=%s)", self.path, self.fts_available)

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Apply small idempotent migrations for databases created by older builds."""
        columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "hidden" not in columns:
            conn.execute("ALTER TABLE messages ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
            logger.info("Migrated messages table: added hidden column")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_hidden ON messages(hidden, posted_at DESC)")

    def close(self) -> None:
        with self._connections_lock:
            connections, self._connections = self._connections, []
        for conn in connections:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()

    # ------------------------------------------------------------------ writes

    @staticmethod
    def _is_locked_error(exc: sqlite3.OperationalError) -> bool:
        message = str(exc).lower()
        return "locked" in message or "busy" in message

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._write_lock:
            last_exc: sqlite3.OperationalError | None = None
            for attempt in range(4):
                try:
                    return self.conn.execute(sql, params)
                except sqlite3.OperationalError as exc:
                    last_exc = exc
                    if self._is_locked_error(exc) and attempt < 3:
                        time.sleep(0.05 * (attempt + 1))
                        continue
                    raise
            assert last_exc is not None
            raise last_exc

    def executemany(self, sql: str, seq: Iterable[Sequence[Any]]) -> sqlite3.Cursor:
        with self._write_lock:
            return self.conn.executemany(sql, list(seq))

    def executescript(self, sql: str) -> None:
        with self._write_lock:
            self.conn.executescript(sql)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self.conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except Exception:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    # ------------------------------------------------------------------- reads

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        cursor = self.conn.execute(sql, params)
        return [dict(row) for row in cursor.fetchall()]

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        cursor = self.conn.execute(sql, params)
        row = cursor.fetchone()
        return dict(row) if row is not None else None

    def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        cursor = self.conn.execute(sql, params)
        row = cursor.fetchone()
        if row is None or row[0] is None:
            return default
        return row[0]

    def insert(self, sql: str, params: Sequence[Any] = ()) -> int:
        cursor = self.execute(sql, params)
        return int(cursor.lastrowid or 0)

    # --------------------------------------------------------------- utilities

    def rebuild_fts(self) -> None:
        if not self.fts_available:
            return
        with self._write_lock:
            self.conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")

    def optimize_fts(self) -> None:
        if not self.fts_available:
            return
        try:
            with self._write_lock:
                self.conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('optimize')")
        except sqlite3.Error as exc:
            logger.warning("FTS optimize failed: %s", exc)

    def backup_to(self, destination: str | Path) -> Path:
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self._write_lock:
            target = sqlite3.connect(str(destination))
            try:
                self.conn.backup(target)
            finally:
                target.close()
        return destination

    def size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            if candidate.exists():
                total += candidate.stat().st_size
        return total

    def table_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table in ("channels", "messages", "users", "discoveries", "search_logs", "crawl_logs"):
            try:
                counts[table] = int(self.scalar("SELECT COUNT(*) FROM " + table, default=0) or 0)
            except sqlite3.Error:
                counts[table] = 0
        return counts

    def integrity_check(self) -> str:
        try:
            return str(self.scalar("PRAGMA integrity_check", default="unknown"))
        except sqlite3.Error as exc:
            return "error: %s" % exc
