"""PostgreSQL storage layer for TG Search.

The app is designed for a dedicated PostgreSQL container. Timestamps are unix
seconds, flags are integers, and full-text search uses a TSVECTOR column fed
from the precomputed bigram tokens (search_tokens).

Repository SQL uses qmark placeholders for readability; the Database class
translates them to psycopg placeholders in one place.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterable, Iterator, Sequence

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 6

SCHEMA_STATEMENTS: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS app_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS channels (
        id BIGSERIAL PRIMARY KEY,
        username TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        avatar_url TEXT NOT NULL DEFAULT '',
        subscribers BIGINT,
        enabled INTEGER NOT NULL DEFAULT 1,
        priority INTEGER NOT NULL DEFAULT 50,
        interval_seconds INTEGER,
        tags TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'manual',
        status TEXT NOT NULL DEFAULT 'pending',
        last_error TEXT NOT NULL DEFAULT '',
        error_count INTEGER NOT NULL DEFAULT 0,
        success_count INTEGER NOT NULL DEFAULT 0,
        last_crawl_at BIGINT,
        next_crawl_at BIGINT,
        last_duration_ms INTEGER,
        message_count BIGINT NOT NULL DEFAULT 0,
        newest_msg_id BIGINT,
        oldest_msg_id BIGINT,
        backfill_done INTEGER NOT NULL DEFAULT 0,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_channels_username_lower ON channels (lower(username))",
    "CREATE INDEX IF NOT EXISTS idx_channels_due ON channels (enabled, next_crawl_at)",
    "CREATE INDEX IF NOT EXISTS idx_channels_status ON channels (status)",
    """
    CREATE TABLE IF NOT EXISTS messages (
        id BIGSERIAL PRIMARY KEY,
        channel_id BIGINT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
        msg_id BIGINT NOT NULL,
        posted_at BIGINT NOT NULL,
        text TEXT NOT NULL DEFAULT '',
        html TEXT NOT NULL DEFAULT '',
        search_tokens TEXT NOT NULL DEFAULT '',
        search_vector TSVECTOR NOT NULL DEFAULT ''::tsvector,
        media_type TEXT,
        media_url TEXT,
        thumb_url TEXT,
        duration_seconds INTEGER,
        content_hash TEXT GENERATED ALWAYS AS (
            CASE
                WHEN text = '' AND COALESCE(media_url, '') = '' AND COALESCE(link_url, '') = ''
                    THEN 'id:' || id::text
                ELSE md5(
                    text || chr(31) || COALESCE(media_type, '') || chr(31) ||
                    COALESCE(media_url, '') || chr(31) || COALESCE(link_url, '') || chr(31) ||
                    COALESCE(link_title, '') || chr(31) || COALESCE(link_description, '')
                )
            END
        ) STORED,
        dedupe_key TEXT,
        duplicate_of BIGINT,
        link_url TEXT,
        link_title TEXT,
        link_description TEXT,
        link_image TEXT,
        views BIGINT,
        forwards BIGINT,
        replies BIGINT,
        reply_to_msg_id BIGINT,
        forwarded_from TEXT,
        hashtags TEXT NOT NULL DEFAULT '',
        mentions TEXT NOT NULL DEFAULT '',
        reactions TEXT NOT NULL DEFAULT '',
        is_pinned INTEGER NOT NULL DEFAULT 0,
        hidden INTEGER NOT NULL DEFAULT 0,
        edited_at BIGINT,
        ingested_at BIGINT NOT NULL,
        UNIQUE(channel_id, msg_id)
    )
    """,
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS duration_seconds INTEGER",
    """
    ALTER TABLE messages ADD COLUMN IF NOT EXISTS content_hash TEXT GENERATED ALWAYS AS (
        CASE
            WHEN text = '' AND COALESCE(media_url, '') = '' AND COALESCE(link_url, '') = ''
                THEN 'id:' || id::text
            ELSE md5(
                text || chr(31) || COALESCE(media_type, '') || chr(31) ||
                COALESCE(media_url, '') || chr(31) || COALESCE(link_url, '') || chr(31) ||
                COALESCE(link_title, '') || chr(31) || COALESCE(link_description, '')
            )
        END
    ) STORED
    """,
    "CREATE INDEX IF NOT EXISTS idx_messages_content_hash ON messages (content_hash)",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS dedupe_key TEXT",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS duplicate_of BIGINT",
    "CREATE INDEX IF NOT EXISTS idx_messages_dedupe_key ON messages (dedupe_key) WHERE dedupe_key IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_messages_media_posted ON messages (media_type, posted_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_messages_channel_date ON messages (channel_id, posted_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_messages_date_desc ON messages (posted_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_messages_channel_msg ON messages (channel_id, msg_id)",
    "CREATE INDEX IF NOT EXISTS idx_messages_hidden ON messages (hidden, posted_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_messages_ingested ON messages (ingested_at)",
    """
    CREATE OR REPLACE FUNCTION tgsearch_update_search_vector() RETURNS trigger AS $$
    BEGIN
        NEW.search_vector := to_tsvector('simple', COALESCE(NEW.search_tokens, ''));
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS tgsearch_messages_vector ON messages",
    """
    CREATE TRIGGER tgsearch_messages_vector
    BEFORE INSERT OR UPDATE OF search_tokens ON messages
    FOR EACH ROW EXECUTE FUNCTION tgsearch_update_search_vector()
    """,
    "CREATE INDEX IF NOT EXISTS idx_messages_search ON messages USING GIN (search_vector)",
    """
    CREATE TABLE IF NOT EXISTS content_rules (
        id BIGSERIAL PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '',
        pattern TEXT NOT NULL,
        match_type TEXT NOT NULL DEFAULT 'keyword',
        action TEXT NOT NULL DEFAULT 'reject',
        enabled INTEGER NOT NULL DEFAULT 1,
        hit_count INTEGER NOT NULL DEFAULT 0,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_content_rules_enabled ON content_rules (enabled, id)",
    """
    CREATE TABLE IF NOT EXISTS users (
        telegram_id BIGINT PRIMARY KEY,
        username TEXT NOT NULL DEFAULT '',
        first_name TEXT NOT NULL DEFAULT '',
        language TEXT NOT NULL DEFAULT 'zh',
        results_per_page INTEGER NOT NULL DEFAULT 5,
        hide_nsfw INTEGER NOT NULL DEFAULT 0,
        is_blocked INTEGER NOT NULL DEFAULT 0,
        search_count BIGINT NOT NULL DEFAULT 0,
        created_at BIGINT NOT NULL,
        last_seen_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_users_last_seen ON users (last_seen_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS admins (
        username TEXT PRIMARY KEY,
        password_hash TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        last_login_at BIGINT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS crawl_logs (
        id BIGSERIAL PRIMARY KEY,
        channel_id BIGINT REFERENCES channels(id) ON DELETE SET NULL,
        channel_username TEXT NOT NULL DEFAULT '',
        started_at BIGINT NOT NULL,
        finished_at BIGINT,
        status TEXT NOT NULL DEFAULT 'running',
        pages INTEGER NOT NULL DEFAULT 0,
        messages_new INTEGER NOT NULL DEFAULT 0,
        messages_updated INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER NOT NULL DEFAULT 0,
        error TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_crawl_logs_started ON crawl_logs (started_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_crawl_logs_channel ON crawl_logs (channel_id, started_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS search_logs (
        id BIGSERIAL PRIMARY KEY,
        query TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'web',
        results BIGINT NOT NULL DEFAULT 0,
        latency_ms INTEGER NOT NULL DEFAULT 0,
        user_id BIGINT,
        created_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_search_logs_created ON search_logs (created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS discoveries (
        username TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        subscribers BIGINT,
        source_channel_id BIGINT,
        source_username TEXT NOT NULL DEFAULT '',
        seen_count INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'new',
        channel_id BIGINT,
        first_seen_at BIGINT NOT NULL,
        last_seen_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_discoveries_status ON discoveries (status, last_seen_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS api_tokens (
        id BIGSERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        token_hash TEXT NOT NULL UNIQUE,
        prefix TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        last_used_at BIGINT,
        request_count BIGINT NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS saved_searches (
        id BIGSERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        keyword TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at BIGINT NOT NULL,
        last_notified_at BIGINT,
        UNIQUE(user_id, keyword)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_logs (
        id BIGSERIAL PRIMARY KEY,
        admin TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL,
        target TEXT NOT NULL DEFAULT '',
        detail TEXT NOT NULL DEFAULT '',
        ip TEXT NOT NULL DEFAULT '',
        created_at BIGINT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs (created_at DESC)",
]


@dataclass(slots=True)
class ExecuteResult:
    rowcount: int = 0


def _prepare_sql(sql: str, params: Sequence[Any] | None) -> str:
    if not params:
        return sql
    return sql.replace("%", "%%").replace("?", "%s")


class _TxConnection:
    def __init__(self, conn) -> None:
        self.conn = conn

    def execute(self, sql: str, params: Sequence[Any] = ()) -> ExecuteResult:
        with self.conn.cursor() as cursor:
            cursor.execute(_prepare_sql(sql, params), params)
            return ExecuteResult(rowcount=cursor.rowcount)


class Database:
    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 1,
        max_size: int = 10,
        connect_timeout: int = 60,
    ) -> None:
        if not dsn:
            raise ValueError("PostgreSQL DSN is empty; set DATABASE_URL or DB_* environment variables")
        self.dsn = dsn
        self.fts_available = True
        self._connect_timeout = max(5, int(connect_timeout))
        self._pool = ConnectionPool(
            conninfo=dsn,
            min_size=max(1, min_size),
            max_size=max(min_size + 1, max_size),
            kwargs={"row_factory": dict_row, "autocommit": True, "connect_timeout": 10},
            open=False,
        )

    @property
    def pool(self) -> ConnectionPool:
        return self._pool

    def init(self) -> None:
        try:
            self._pool.open(wait=True, timeout=self._connect_timeout)
        except PoolTimeout as exc:
            raise RuntimeError(
                "Cannot connect to PostgreSQL within %s seconds. Check DATABASE_URL or DB_* settings."
                % self._connect_timeout
            ) from exc
        with self._pool.connection() as conn:
            for statement in SCHEMA_STATEMENTS:
                conn.execute(statement)
        self.execute(
            "INSERT INTO app_meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            ("schema_version", str(SCHEMA_VERSION)),
        )
        logger.info("PostgreSQL ready (schema version %s)", SCHEMA_VERSION)

    def close(self) -> None:
        try:
            self._pool.close()
        except Exception:
            logger.debug("Error while closing PostgreSQL pool", exc_info=True)

    # ------------------------------------------------------------------ reads

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self._pool.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(_prepare_sql(sql, params), params)
                return [dict(row) for row in cursor.fetchall()]

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        with self._pool.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(_prepare_sql(sql, params), params)
                row = cursor.fetchone()
                return dict(row) if row is not None else None

    def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        with self._pool.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(_prepare_sql(sql, params), params)
                row = cursor.fetchone()
                if row is None:
                    return default
                value = next(iter(row.values()))
                return default if value is None else value

    def iter_rows(
        self, sql: str, params: Sequence[Any] = (), *, batch_size: int = 500
    ) -> Iterator[dict[str, Any]]:
        with self._pool.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(_prepare_sql(sql, params), params)
                while True:
                    batch = cursor.fetchmany(max(1, batch_size))
                    if not batch:
                        break
                    for row in batch:
                        yield dict(row)

    # ----------------------------------------------------------------- writes

    def execute(self, sql: str, params: Sequence[Any] = ()) -> ExecuteResult:
        with self._pool.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(_prepare_sql(sql, params), params)
                return ExecuteResult(rowcount=cursor.rowcount)

    def executemany(self, sql: str, seq: Iterable[Sequence[Any]]) -> ExecuteResult:
        rows = list(seq)
        if not rows:
            return ExecuteResult()
        with self._pool.connection() as conn:
            with conn.cursor() as cursor:
                cursor.executemany(_prepare_sql(sql, rows[0]), rows)
                return ExecuteResult(rowcount=cursor.rowcount)

    def insert(self, sql: str, params: Sequence[Any] = ()) -> int:
        statement = sql.strip().rstrip(";") + " RETURNING id"
        with self._pool.connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(_prepare_sql(statement, params), params)
                row = cursor.fetchone()
                if not row:
                    return 0
                return int(next(iter(row.values())))

    @contextmanager
    def transaction(self) -> Iterator[_TxConnection]:
        with self._pool.connection() as conn:
            with conn.transaction():
                yield _TxConnection(conn)

    # --------------------------------------------------------------- utilities

    def rebuild_fts(self) -> None:
        self.execute("REINDEX INDEX idx_messages_search")

    def optimize_fts(self) -> None:
        self.execute("ANALYZE messages")

    def analyze(self) -> None:
        self.execute("ANALYZE")

    def vacuum(self) -> None:
        self.execute("VACUUM (ANALYZE)")

    def size_bytes(self) -> int:
        try:
            return int(self.scalar("SELECT pg_database_size(current_database())", default=0) or 0)
        except Exception:
            return 0

    def table_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table in ("channels", "messages", "users", "discoveries", "search_logs", "crawl_logs"):
            try:
                counts[table] = int(self.scalar("SELECT COUNT(*) FROM " + table, default=0) or 0)
            except Exception:
                counts[table] = 0
        return counts

    def integrity_check(self) -> str:
        try:
            value = self.scalar("SELECT 1", default=0)
            return "ok" if value == 1 else "unknown"
        except Exception as exc:
            return "error: %s" % exc

    def ping(self) -> bool:
        try:
            return int(self.scalar("SELECT 1", default=0) or 0) == 1
        except Exception:
            return False
