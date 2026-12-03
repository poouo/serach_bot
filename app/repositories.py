"""Data-access layer shared by the crawler, bot and web admin panel."""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from .content_dedupe import content_fingerprint
from .search import tokenize_for_index
from .utils import extract_hashtags, extract_usernames, normalize_username, now_ts, truncate

CHANNEL_EDITABLE = {
    "title",
    "description",
    "avatar_url",
    "subscribers",
    "enabled",
    "priority",
    "interval_seconds",
    "tags",
    "status",
    "last_error",
    "error_count",
    "success_count",
    "last_crawl_at",
    "next_crawl_at",
    "last_duration_ms",
    "message_count",
    "newest_msg_id",
    "oldest_msg_id",
    "backfill_done",
}


def _row(row: Any) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _rows(rows: Iterable[Any]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


class ChannelRepo:
    def __init__(self, db) -> None:
        self.db = db

    def add(
        self,
        username: str,
        *,
        title: str = "",
        description: str = "",
        avatar_url: str = "",
        subscribers: int | None = None,
        tags: str = "",
        source: str = "manual",
        priority: int = 50,
        interval_seconds: int | None = None,
        enabled: bool = True,
        status: str = "pending",
        next_crawl_at: int | None = None,
    ) -> tuple[dict[str, Any], bool]:
        now = now_ts()
        existing = self.get_by_username(username)
        if existing:
            updates: dict[str, Any] = {}
            if title and title != existing["title"]:
                updates["title"] = title
            if description and description != existing["description"]:
                updates["description"] = description
            if avatar_url and avatar_url != existing["avatar_url"]:
                updates["avatar_url"] = avatar_url
            if subscribers is not None and subscribers != existing["subscribers"]:
                updates["subscribers"] = subscribers
            if updates:
                self.update(existing["id"], **updates)
            return self.get(existing["id"]) or existing, False
        channel_id = self.db.insert(
            "INSERT INTO channels(username, title, description, avatar_url, subscribers, enabled, "
            "priority, interval_seconds, tags, source, status, next_crawl_at, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                username,
                title or "",
                description or "",
                avatar_url or "",
                subscribers,
                1 if enabled else 0,
                priority,
                interval_seconds,
                tags or "",
                source,
                status,
                next_crawl_at if next_crawl_at is not None else now,
                now,
                now,
            ),
        )
        return self.get(channel_id) or {}, True  # type: ignore[return-value]

    def get(self, channel_id: int) -> dict[str, Any] | None:
        return _row(self.db.query_one("SELECT * FROM channels WHERE id = ?", (channel_id,)))

    def get_by_username(self, username: str) -> dict[str, Any] | None:
        return _row(self.db.query_one("SELECT * FROM channels WHERE lower(username) = lower(?)", (username,)))

    def count_added_since(self, since: int, *, source: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM channels WHERE created_at >= ?"
        params: list[Any] = [int(since)]
        if source:
            sql += " AND source = ?"
            params.append(source)
        return int(self.db.scalar(sql, params, default=0) or 0)

    def update(self, channel_id: int, **fields: Any) -> None:
        updates = {key: value for key, value in fields.items() if key in CHANNEL_EDITABLE}
        if not updates:
            return
        updates["updated_at"] = now_ts()
        assignments = ", ".join(key + " = ?" for key in updates)
        values = list(updates.values()) + [channel_id]
        self.db.execute("UPDATE channels SET " + assignments + " WHERE id = ?", values)

    def set_enabled(self, channel_id: int, enabled: bool) -> None:
        self.update(channel_id, enabled=1 if enabled else 0, status="pending" if enabled else "paused")

    def delete(self, channel_id: int) -> bool:
        cursor = self.db.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
        return cursor.rowcount > 0

    def list(
        self,
        *,
        q: str | None = None,
        status: str | None = None,
        enabled: bool | None = None,
        tag: str | None = None,
        sort: str = "priority",
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if q:
            like = "%" + q.strip() + "%"
            where.append("(username ILIKE ? OR title ILIKE ? OR tags ILIKE ?)")
            params.extend([like, like, like])
        if status:
            where.append("status = ?")
            params.append(status)
        if enabled is not None:
            where.append("enabled = ?")
            params.append(1 if enabled else 0)
        if tag:
            where.append("(',' || tags || ',') LIKE ?")
            params.append("%,%" + tag + ",%")
        order = {
            "priority": "priority DESC, message_count DESC, id ASC",
            "messages": "message_count DESC, id ASC",
            "recent": "COALESCE(last_crawl_at, 0) DESC, id DESC",
            "username": "lower(username) ASC",
            "added": "id DESC",
        }.get(sort, "priority DESC, message_count DESC, id ASC")
        sql = "SELECT * FROM channels"
        if where:
            sql += " WHERE " + " AND ".join("(" + clause + ")" for clause in where)
        sql += " ORDER BY " + order + " LIMIT ? OFFSET ?"
        return _rows(self.db.query(sql, params + [limit, offset]))

    def count(
        self,
        *,
        q: str | None = None,
        status: str | None = None,
        enabled: bool | None = None,
        tag: str | None = None,
    ) -> int:
        where: list[str] = []
        params: list[Any] = []
        if q:
            like = "%" + q.strip() + "%"
            where.append("(username ILIKE ? OR title ILIKE ? OR tags ILIKE ?)")
            params.extend([like, like, like])
        if status:
            where.append("status = ?")
            params.append(status)
        if enabled is not None:
            where.append("enabled = ?")
            params.append(1 if enabled else 0)
        if tag:
            where.append("(',' || tags || ',') LIKE ?")
            params.append("%,%" + tag + ",%")
        sql = "SELECT COUNT(*) FROM channels"
        if where:
            sql += " WHERE " + " AND ".join("(" + clause + ")" for clause in where)
        return int(self.db.scalar(sql, params, default=0) or 0)

    def all(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM channels"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY priority DESC, id ASC"
        return _rows(self.db.query(sql))

    def due(self, now: int, limit: int = 10) -> list[dict[str, Any]]:
        return _rows(
            self.db.query(
                "SELECT * FROM channels WHERE enabled = 1 AND status IN ('pending','ok','error') "
                "AND (next_crawl_at IS NULL OR next_crawl_at <= ?) "
                "ORDER BY priority DESC, COALESCE(next_crawl_at, 0) ASC, id ASC LIMIT ?",
                (now, limit),
            )
        )

    def due_count(self, now: int) -> int:
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM channels WHERE enabled = 1 AND status IN ('pending','ok','error') "
                "AND (next_crawl_at IS NULL OR next_crawl_at <= ?)",
                (now,),
                default=0,
            )
            or 0
        )

    def record_success(
        self,
        channel_id: int,
        *,
        now: int,
        duration_ms: int,
        next_crawl_at: int,
        messages_new: int,
        meta: dict[str, Any] | None = None,
        backfill_done: int | None = None,
    ) -> None:
        self.db.execute(
            "UPDATE channels SET last_crawl_at = ?, next_crawl_at = ?, status = 'ok', last_error = '', "
            "error_count = 0, success_count = success_count + 1, last_duration_ms = ?, "
            "message_count = (SELECT COUNT(*) FROM messages WHERE channel_id = channels.id), "
            "newest_msg_id = (SELECT MAX(msg_id) FROM messages WHERE channel_id = channels.id), "
            "oldest_msg_id = (SELECT MIN(msg_id) FROM messages WHERE channel_id = channels.id), "
            "backfill_done = COALESCE(?, backfill_done), updated_at = ? "
            "WHERE id = ?",
            (now, next_crawl_at, duration_ms, backfill_done, now, channel_id),
        )
        if meta:
            updates = {}
            if meta.get("title"):
                updates["title"] = meta["title"]
            if meta.get("description"):
                updates["description"] = meta["description"]
            if meta.get("avatar_url"):
                updates["avatar_url"] = meta["avatar_url"]
            if meta.get("subscribers"):
                updates["subscribers"] = meta["subscribers"]
            if updates:
                self.update(channel_id, **updates)

    def record_error(
        self,
        channel_id: int,
        *,
        now: int,
        error: str,
        next_crawl_at: int,
        status: str = "error",
        auto_disable: bool = False,
    ) -> None:
        suffix = " (连续失败已自动停用)" if auto_disable else ""
        self.db.execute(
            "UPDATE channels SET last_crawl_at = ?, next_crawl_at = ?, status = ?, "
            "last_error = ?, error_count = error_count + 1, "
            "enabled = CASE WHEN ? = 1 THEN 0 ELSE enabled END, updated_at = ? WHERE id = ?",
            (now, next_crawl_at, status, truncate(error, 500) + suffix, 1 if auto_disable else 0, now, channel_id),
        )

    def schedule_next(self, channel_id: int, next_crawl_at: int) -> None:
        self.db.execute("UPDATE channels SET next_crawl_at = ? WHERE id = ?", (next_crawl_at, channel_id))

    def refresh_counts(self, channel_id: int) -> None:
        self.db.execute(
            "UPDATE channels SET message_count = (SELECT COUNT(*) FROM messages WHERE channel_id = ?), "
            "newest_msg_id = (SELECT MAX(msg_id) FROM messages WHERE channel_id = ?), "
            "oldest_msg_id = (SELECT MIN(msg_id) FROM messages WHERE channel_id = ?), updated_at = ? "
            "WHERE id = ?",
            (channel_id, channel_id, channel_id, now_ts(), channel_id),
        )

    def stats(self) -> dict[str, Any]:
        data = {"total": 0, "enabled": 0, "ok": 0, "error": 0, "private": 0, "pending": 0, "paused": 0, "notfound": 0}
        for row in self.db.query("SELECT enabled, status, COUNT(*) AS c FROM channels GROUP BY enabled, status"):
            data["total"] += row["c"]
            if row["enabled"]:
                data["enabled"] += row["c"]
            status = row["status"] or "pending"
            if status in data:
                data[status] += row["c"]
        return data

    def top(self, limit: int = 8) -> list[dict[str, Any]]:
        return _rows(
            self.db.query(
                "SELECT id, username, title, message_count, subscribers, avatar_url, status, last_crawl_at "
                "FROM channels ORDER BY message_count DESC, id ASC LIMIT ?",
                (limit,),
            )
        )

    def export(self) -> list[dict[str, Any]]:
        rows = self.list(limit=100000, sort="username")
        keep = ("username", "title", "tags", "priority", "interval_seconds", "enabled", "source")
        return [{key: row[key] for key in keep} for row in rows]

    def bulk_add(self, usernames: Iterable[str], *, source: str = "import") -> dict[str, list[str]]:
        added: list[str] = []
        existing: list[str] = []
        invalid: list[str] = []
        for raw in usernames:
            name = normalize_username((raw or "").strip())
            if not name:
                invalid.append((raw or "").strip())
                continue
            channel, created = self.add(name, source=source)
            if not channel:
                invalid.append(name)
            elif created:
                added.append(name)
            else:
                existing.append(name)
        return {"added": added, "existing": existing, "invalid": invalid}


def _message_filter_sql(
    *,
    q: str | None = None,
    channel: str | None = None,
    media: str | None = None,
    hidden: bool | None = None,
    date_from: int | None = None,
    date_to: int | None = None,
) -> tuple[str, list[Any]]:
    """Build a WHERE fragment (with m/c aliases) for admin message management."""
    clauses: list[str] = []
    params: list[Any] = []
    if q and q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = "%" + escaped + "%"
        clauses.append(
            "(m.text ILIKE ? ESCAPE '\\' OR m.link_title ILIKE ? ESCAPE '\\' "
            "OR m.link_description ILIKE ? ESCAPE '\\')"
        )
        params.extend([like, like, like])
    if channel:
        clauses.append("lower(c.username) = lower(?)")
        params.append(channel.strip().lstrip("@"))
    if media:
        if media == "text":
            clauses.append("(m.media_type IS NULL OR m.media_type = '')")
        else:
            clauses.append("m.media_type = ?")
            params.append(media)
    if hidden is not None:
        clauses.append("m.hidden = ?")
        params.append(1 if hidden else 0)
    if date_from is not None:
        clauses.append("m.posted_at >= ?")
        params.append(int(date_from))
    if date_to is not None:
        clauses.append("m.posted_at < ?")
        params.append(int(date_to))
    return (" AND ".join(clauses) if clauses else "1=1"), params


MESSAGE_CONTENT_FIELDS = (
    "text",
    "html",
    "media_type",
    "media_url",
    "thumb_url",
    "duration_seconds",
    "dedupe_key",
    "duplicate_of",
    "link_url",
    "link_title",
    "link_description",
    "link_image",
    "reply_to_msg_id",
    "forwarded_from",
)


class MessageRepo:
    def __init__(self, db) -> None:
        self.db = db

    def prepare(
        self,
        *,
        msg_id: int,
        posted_at: int,
        text: str,
        html: str,
        media_type: str | None = None,
        media_url: str | None = None,
        thumb_url: str | None = None,
        duration_seconds: int | None = None,
        duplicate_of: int | None = None,
        link_url: str | None = None,
        link_title: str | None = None,
        link_description: str | None = None,
        link_image: str | None = None,
        views: int | None = None,
        forwards: int | None = None,
        replies: int | None = None,
        reply_to_msg_id: int | None = None,
        forwarded_from: str | None = None,
        is_pinned: bool = False,
        hidden: bool = False,
        edited_at: int | None = None,
    ) -> dict[str, Any]:
        hashtags = extract_hashtags(text)
        mentions = extract_usernames(text)
        return {
            "msg_id": int(msg_id),
            "posted_at": int(posted_at),
            "text": text or "",
            "html": html or "",
            "search_tokens": tokenize_for_index(text or ""),
            "media_type": media_type,
            "media_url": media_url,
            "thumb_url": thumb_url,
            "duration_seconds": int(duration_seconds) if duration_seconds is not None else None,
            "dedupe_key": content_fingerprint(text),
            "duplicate_of": int(duplicate_of) if duplicate_of is not None else None,
            "link_url": link_url,
            "link_title": link_title,
            "link_description": link_description,
            "link_image": link_image,
            "views": views,
            "forwards": forwards,
            "replies": replies,
            "reply_to_msg_id": reply_to_msg_id,
            "forwarded_from": forwarded_from,
            "hashtags": ",".join(hashtags),
            "mentions": ",".join(mentions),
            "is_pinned": 1 if is_pinned else 0,
            "hidden": 1 if hidden else 0,
            "edited_at": edited_at,
        }

    def upsert_many(self, channel_id: int, items: list[dict[str, Any]]) -> dict[str, Any]:
        if not items:
            return {"new": 0, "updated": 0, "new_items": []}
        now = now_ts()
        msg_ids = [item["msg_id"] for item in items]
        placeholders = ",".join("?" for _ in msg_ids)
        existing_rows = self.db.query(
            "SELECT id, msg_id, text, html, media_type, media_url, duration_seconds, dedupe_key, duplicate_of, link_url FROM messages "
            "WHERE channel_id = ? AND msg_id IN (" + placeholders + ")",
            [channel_id] + msg_ids,
        )
        existing = {row["msg_id"]: row for row in existing_rows}
        new_items: list[dict[str, Any]] = []
        updated = 0
        for item in items:
            old = existing.get(item["msg_id"])
            if old is None:
                continue
            changed = any((old.get(field) or "") != (item.get(field) or "") for field in MESSAGE_CONTENT_FIELDS)
            if changed:
                updated += 1
            self.db.execute(
                "UPDATE messages SET posted_at = ?, text = ?, html = ?, search_tokens = ?, media_type = ?, "
                "media_url = ?, thumb_url = ?, duration_seconds = ?, dedupe_key = ?, duplicate_of = ?, "
                "link_url = ?, link_title = ?, link_description = ?, "
                "link_image = ?, views = ?, forwards = ?, replies = ?, reply_to_msg_id = ?, "
                "forwarded_from = ?, hashtags = ?, mentions = ?, is_pinned = ?, hidden = ?, edited_at = ? "
                "WHERE id = ?",
                (
                    item["posted_at"],
                    item["text"],
                    item["html"],
                    item["search_tokens"],
                    item["media_type"],
                    item["media_url"],
                    item["thumb_url"],
                    item["duration_seconds"],
                    item["dedupe_key"],
                    item["duplicate_of"],
                    item["link_url"],
                    item["link_title"],
                    item["link_description"],
                    item["link_image"],
                    item["views"],
                    item["forwards"],
                    item["replies"],
                    item["reply_to_msg_id"],
                    item["forwarded_from"],
                    item["hashtags"],
                    item["mentions"],
                    item["is_pinned"],
                    item["hidden"],
                    item["edited_at"],
                    old["id"],
                ),
            )
        to_insert = [item for item in items if item["msg_id"] not in existing]
        if to_insert:
            columns = [
                "channel_id",
                "msg_id",
                "posted_at",
                "text",
                "html",
                "search_tokens",
                "media_type",
                "media_url",
                "thumb_url",
                "duration_seconds",
                "dedupe_key",
                "duplicate_of",
                "link_url",
                "link_title",
                "link_description",
                "link_image",
                "views",
                "forwards",
                "replies",
                "reply_to_msg_id",
                "forwarded_from",
                "hashtags",
                "mentions",
                "is_pinned",
                "hidden",
                "edited_at",
                "ingested_at",
            ]
            sql = (
                "INSERT INTO messages(" + ", ".join(columns) + ") VALUES("
                + ", ".join("?" for _ in columns) + ") ON CONFLICT(channel_id, msg_id) DO NOTHING"
            )
            rows = []
            for item in to_insert:
                rows.append(
                    (
                        channel_id,
                        item["msg_id"],
                        item["posted_at"],
                        item["text"],
                        item["html"],
                        item["search_tokens"],
                        item["media_type"],
                        item["media_url"],
                        item["thumb_url"],
                        item["duration_seconds"],
                        item["dedupe_key"],
                        item["duplicate_of"],
                        item["link_url"],
                        item["link_title"],
                        item["link_description"],
                        item["link_image"],
                        item["views"],
                        item["forwards"],
                        item["replies"],
                        item["reply_to_msg_id"],
                        item["forwarded_from"],
                        item["hashtags"],
                        item["mentions"],
                        item["is_pinned"],
                        item["hidden"],
                        item["edited_at"],
                        now,
                    )
                )
            self.db.executemany(sql, rows)
            new_items = to_insert
        self.db.execute(
            "UPDATE channels SET message_count = (SELECT COUNT(*) FROM messages WHERE channel_id = ?), "
            "newest_msg_id = (SELECT MAX(msg_id) FROM messages WHERE channel_id = ?), "
            "oldest_msg_id = (SELECT MIN(msg_id) FROM messages WHERE channel_id = ?), updated_at = ? "
            "WHERE id = ?",
            (channel_id, channel_id, channel_id, now, channel_id),
        )
        return {"new": len(new_items), "updated": updated, "new_items": new_items}

    def existing_ids(self, channel_id: int, msg_ids: Sequence[int]) -> set[int]:
        if not msg_ids:
            return set()
        placeholders = ",".join("?" for _ in msg_ids)
        rows = self.db.query(
            "SELECT msg_id FROM messages WHERE channel_id = ? AND msg_id IN (" + placeholders + ")",
            [channel_id] + list(msg_ids),
        )
        return {int(row["msg_id"]) for row in rows}

    def find_duplicate(
        self,
        dedupe_key: str,
        *,
        channel_id: int,
        msg_id: int,
        cross_channel_only: bool = False,
        min_chars: int = 1,
    ) -> dict[str, Any] | None:
        key = str(dedupe_key or "").strip()
        if not key:
            return None
        clauses = [
            "dedupe_key = ?",
            "hidden = 0",
            "char_length(text) >= ?",
            "NOT (channel_id = ? AND msg_id = ?)",
        ]
        params: list[Any] = [key, max(1, int(min_chars)), int(channel_id), int(msg_id)]
        if cross_channel_only:
            clauses.append("channel_id <> ?")
            params.append(int(channel_id))
        row = self.db.query_one(
            "SELECT id, channel_id, posted_at FROM messages WHERE "
            + " AND ".join(clauses)
            + " ORDER BY posted_at ASC, id ASC LIMIT 1",
            params,
        )
        return _row(row)

    def get(self, message_pk: int) -> dict[str, Any] | None:
        return _row(self.db.query_one("SELECT * FROM messages WHERE id = ?", (message_pk,)))

    def get_by_channel_msg(self, channel_id: int, msg_id: int) -> dict[str, Any] | None:
        return _row(
            self.db.query_one("SELECT * FROM messages WHERE channel_id = ? AND msg_id = ?", (channel_id, msg_id))
        )

    def recent(
        self,
        limit: int = 20,
        *,
        channel_id: int | None = None,
        offset: int = 0,
        include_hidden: bool = False,
    ) -> list[dict[str, Any]]:
        hidden_clause = "" if include_hidden else " AND m.hidden = 0"
        if channel_id:
            return _rows(
                self.db.query(
                    "SELECT m.*, c.username AS channel_username, c.title AS channel_title "
                    "FROM messages m JOIN channels c ON c.id = m.channel_id "
                    "WHERE m.channel_id = ?" + hidden_clause + " "
                    "ORDER BY m.posted_at DESC, m.msg_id DESC LIMIT ? OFFSET ?",
                    (channel_id, limit, offset),
                )
            )
        return _rows(
            self.db.query(
                "SELECT m.*, c.username AS channel_username, c.title AS channel_title "
                "FROM messages m JOIN channels c ON c.id = m.channel_id "
                "WHERE 1=1" + hidden_clause + " "
                "ORDER BY m.posted_at DESC, m.msg_id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
        )

    def count(self, channel_id: int | None = None) -> int:
        if channel_id:
            return int(self.db.scalar("SELECT COUNT(*) FROM messages WHERE channel_id = ?", (channel_id,), default=0) or 0)
        return int(self.db.scalar("SELECT COUNT(*) FROM messages", default=0) or 0)

    # ------------------------------------------------- admin message manager

    def list_admin(
        self,
        *,
        q: str | None = None,
        channel: str | None = None,
        media: str | None = None,
        hidden: bool | None = None,
        date_from: int | None = None,
        date_to: int | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        where, params = _message_filter_sql(
            q=q, channel=channel, media=media, hidden=hidden, date_from=date_from, date_to=date_to
        )
        return _rows(
            self.db.query(
                "SELECT m.*, c.username AS channel_username, c.title AS channel_title "
                "FROM messages m JOIN channels c ON c.id = m.channel_id WHERE " + where + " "
                "ORDER BY m.posted_at DESC, m.id DESC LIMIT ? OFFSET ?",
                params + [limit, offset],
            )
        )

    def count_admin(
        self,
        *,
        q: str | None = None,
        channel: str | None = None,
        media: str | None = None,
        hidden: bool | None = None,
        date_from: int | None = None,
        date_to: int | None = None,
    ) -> int:
        where, params = _message_filter_sql(
            q=q, channel=channel, media=media, hidden=hidden, date_from=date_from, date_to=date_to
        )
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM messages m JOIN channels c ON c.id = m.channel_id WHERE " + where,
                params,
                default=0,
            )
            or 0
        )

    def bulk_set_hidden(self, ids: Sequence[int], hidden: bool) -> int:
        ids = [int(item) for item in ids]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        cursor = self.db.execute(
            "UPDATE messages SET hidden = ? WHERE id IN (" + placeholders + ")", [1 if hidden else 0] + ids
        )
        return cursor.rowcount

    def set_hidden(self, message_pk: int, hidden: bool) -> bool:
        cursor = self.db.execute("UPDATE messages SET hidden = ? WHERE id = ?", (1 if hidden else 0, message_pk))
        return cursor.rowcount > 0

    def bulk_delete(self, ids: Sequence[int]) -> int:
        ids = [int(item) for item in ids]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        channel_ids = [
            int(row["channel_id"])
            for row in self.db.query(
                "SELECT DISTINCT channel_id FROM messages WHERE id IN (" + placeholders + ")", ids
            )
        ]
        cursor = self.db.execute("DELETE FROM messages WHERE id IN (" + placeholders + ")", ids)
        self._refresh_channels(channel_ids)
        return cursor.rowcount

    def purge(
        self,
        *,
        action: str = "delete",
        q: str | None = None,
        channel: str | None = None,
        media: str | None = None,
        hidden: bool | None = None,
        date_from: int | None = None,
        date_to: int | None = None,
    ) -> int:
        where, params = _message_filter_sql(
            q=q, channel=channel, media=media, hidden=hidden, date_from=date_from, date_to=date_to
        )
        channel_ids = [
            int(row["channel_id"])
            for row in self.db.query(
                "SELECT DISTINCT m.channel_id FROM messages m JOIN channels c ON c.id = m.channel_id WHERE " + where,
                params,
            )
        ]
        try:
            if action == "delete":
                cursor = self.db.execute(
                    "DELETE FROM messages WHERE id IN ("
                    "SELECT m.id FROM messages m JOIN channels c ON c.id = m.channel_id WHERE " + where + ")",
                    params,
                )
            else:
                cursor = self.db.execute(
                    "UPDATE messages SET hidden = ? WHERE id IN ("
                    "SELECT m.id FROM messages m JOIN channels c ON c.id = m.channel_id WHERE " + where + ")",
                    [1 if action == "hide" else 0] + params,
                )
        finally:
            self._refresh_channels(channel_ids)
        return cursor.rowcount

    def _refresh_channels(self, channel_ids: Iterable[int]) -> None:
        for channel_id in set(int(item) for item in channel_ids):
            self.db.execute(
                "UPDATE channels SET message_count = (SELECT COUNT(*) FROM messages WHERE channel_id = ?), "
                "newest_msg_id = (SELECT MAX(msg_id) FROM messages WHERE channel_id = ?), "
                "oldest_msg_id = (SELECT MIN(msg_id) FROM messages WHERE channel_id = ?) WHERE id = ?",
                (channel_id, channel_id, channel_id, channel_id),
            )

    def delete(self, message_pk: int) -> bool:
        cursor = self.db.execute("DELETE FROM messages WHERE id = ?", (message_pk,))
        return cursor.rowcount > 0

    def delete_by_channel(self, channel_id: int) -> int:
        cursor = self.db.execute("DELETE FROM messages WHERE channel_id = ?", (channel_id,))
        return cursor.rowcount

    def delete_older_than(self, cutoff: int) -> int:
        channel_ids = [
            row["channel_id"]
            for row in self.db.query("SELECT DISTINCT channel_id FROM messages WHERE posted_at < ?", (cutoff,))
        ]
        cursor = self.db.execute("DELETE FROM messages WHERE posted_at < ?", (cutoff,))
        deleted = cursor.rowcount
        for channel_id in channel_ids:
            self.db.execute(
                "UPDATE channels SET message_count = (SELECT COUNT(*) FROM messages WHERE channel_id = ?), "
                "newest_msg_id = (SELECT MAX(msg_id) FROM messages WHERE channel_id = ?), "
                "oldest_msg_id = (SELECT MIN(msg_id) FROM messages WHERE channel_id = ?) WHERE id = ?",
                (channel_id, channel_id, channel_id, channel_id),
            )
        return deleted

    def counts_by_day(
        self, days: int = 14, tz_offset_seconds: int = 0, *, column: str = "ingested_at"
    ) -> list[dict[str, Any]]:
        column = column if column in {"ingested_at", "posted_at"} else "ingested_at"
        since = now_ts() - days * 86400
        rows = self.db.query(
            "SELECT to_char((to_timestamp(" + column + ") AT TIME ZONE 'UTC') "
            "+ (? * interval '1 second'), 'YYYY-MM-DD') AS day, COUNT(*) AS c "
            "FROM messages WHERE " + column + " >= ? GROUP BY day ORDER BY day ASC",
            (tz_offset_seconds, since),
        )
        return [{"day": row["day"], "count": row["c"]} for row in rows]

    def top_channels(self, limit: int = 8) -> list[dict[str, Any]]:
        return _rows(
            self.db.query(
                "SELECT c.id, c.username, c.title, COUNT(m.id) AS message_count "
                "FROM channels c LEFT JOIN messages m ON m.channel_id = c.id "
                "GROUP BY c.id ORDER BY message_count DESC LIMIT ?",
                (limit,),
            )
        )

    def media_breakdown(self) -> list[dict[str, Any]]:
        return _rows(
            self.db.query(
                "SELECT COALESCE(NULLIF(media_type, ''), 'text') AS media_type, COUNT(*) AS c "
                "FROM messages GROUP BY media_type ORDER BY c DESC"
            )
        )


class UserRepo:
    def __init__(self, db) -> None:
        self.db = db

    def get(self, telegram_id: int) -> dict[str, Any] | None:
        return _row(self.db.query_one("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)))

    def touch(self, telegram_id: int, username: str = "", first_name: str = "") -> dict[str, Any]:
        now = now_ts()
        existing = self.get(telegram_id)
        if existing:
            self.db.execute(
                "UPDATE users SET username = ?, first_name = ?, last_seen_at = ? WHERE telegram_id = ?",
                (username or existing["username"], first_name or existing["first_name"], now, telegram_id),
            )
            return self.get(telegram_id) or existing
        self.db.execute(
            "INSERT INTO users(telegram_id, username, first_name, language, results_per_page, "
            "hide_nsfw, is_blocked, search_count, created_at, last_seen_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (telegram_id, username or "", first_name or "", "zh", 5, 0, 0, 0, now, now),
        )
        return self.get(telegram_id) or {}

    def update_settings(
        self,
        telegram_id: int,
        *,
        language: str | None = None,
        results_per_page: int | None = None,
        hide_nsfw: bool | None = None,
    ) -> None:
        updates: list[str] = []
        params: list[Any] = []
        if language in {"zh", "en"}:
            updates.append("language = ?")
            params.append(language)
        if results_per_page is not None:
            updates.append("results_per_page = ?")
            params.append(max(1, min(10, int(results_per_page))))
        if hide_nsfw is not None:
            updates.append("hide_nsfw = ?")
            params.append(1 if hide_nsfw else 0)
        if not updates:
            return
        params.append(telegram_id)
        self.db.execute("UPDATE users SET " + ", ".join(updates) + " WHERE telegram_id = ?", params)

    def set_blocked(self, telegram_id: int, blocked: bool) -> None:
        self.db.execute("UPDATE users SET is_blocked = ? WHERE telegram_id = ?", (1 if blocked else 0, telegram_id))

    def increment_search(self, telegram_id: int) -> None:
        self.db.execute(
            "UPDATE users SET search_count = search_count + 1, last_seen_at = ? WHERE telegram_id = ?",
            (now_ts(), telegram_id),
        )

    def list(self, *, q: str | None = None, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if q:
            like = "%" + q + "%"
            where.append("(username ILIKE ? OR first_name ILIKE ? OR CAST(telegram_id AS TEXT) LIKE ?)")
            params.extend([like, like, like])
        sql = "SELECT * FROM users"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY last_seen_at DESC LIMIT ? OFFSET ?"
        return _rows(self.db.query(sql, params + [limit, offset]))

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM users", default=0) or 0)

    def active_count(self, days: int = 7) -> int:
        since = now_ts() - days * 86400
        return int(self.db.scalar("SELECT COUNT(*) FROM users WHERE last_seen_at >= ?", (since,), default=0) or 0)


class AdminRepo:
    def __init__(self, db) -> None:
        self.db = db

    def get(self, username: str) -> dict[str, Any] | None:
        return _row(self.db.query_one("SELECT * FROM admins WHERE lower(username) = lower(?)", (username,)))

    def ensure(self, username: str, password_hash: str) -> None:
        now = now_ts()
        self.db.execute(
            "INSERT INTO admins(username, password_hash, created_at, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(username) DO NOTHING",
            (username, password_hash, now, now),
        )

    def set_password(self, username: str, password_hash: str) -> None:
        self.db.execute(
            "UPDATE admins SET password_hash = ?, updated_at = ? WHERE lower(username) = lower(?)",
            (password_hash, now_ts(), username),
        )

    def touch_login(self, username: str) -> None:
        self.db.execute(
            "UPDATE admins SET last_login_at = ? WHERE lower(username) = lower(?)", (now_ts(), username)
        )


class CrawlLogRepo:
    def __init__(self, db) -> None:
        self.db = db

    def start(self, channel_id: int, channel_username: str) -> int:
        return self.db.insert(
            "INSERT INTO crawl_logs(channel_id, channel_username, started_at, status) VALUES(?,?,?,?)",
            (channel_id, channel_username, now_ts(), "running"),
        )

    def finish(
        self,
        log_id: int,
        *,
        status: str,
        pages: int,
        messages_new: int,
        messages_updated: int,
        duration_ms: int,
        error: str = "",
    ) -> None:
        self.db.execute(
            "UPDATE crawl_logs SET finished_at = ?, status = ?, pages = ?, messages_new = ?, "
            "messages_updated = ?, duration_ms = ?, error = ? WHERE id = ?",
            (now_ts(), status, pages, messages_new, messages_updated, duration_ms, truncate(error, 1000), log_id),
        )

    def recent(self, *, limit: int = 50, channel_id: int | None = None, status: str | None = None) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if channel_id:
            where.append("channel_id = ?")
            params.append(channel_id)
        if status:
            where.append("status = ?")
            params.append(status)
        sql = "SELECT * FROM crawl_logs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC, id DESC LIMIT ?"
        return _rows(self.db.query(sql, params + [limit]))

    def summary(self, since: int) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT status, COUNT(*) AS c, COALESCE(SUM(messages_new), 0) AS new_messages, "
            "COALESCE(AVG(duration_ms), 0) AS avg_ms FROM crawl_logs WHERE started_at >= ? GROUP BY status",
            (since,),
        )
        summary = {"total": 0, "ok": 0, "error": 0, "running": 0, "new_messages": 0, "avg_ms": 0}
        for row in rows:
            summary["total"] += row["c"]
            if row["status"] in summary:
                summary[row["status"]] += row["c"]
            summary["new_messages"] += row["new_messages"]
        if summary["total"]:
            summary["avg_ms"] = int(
                self.db.scalar(
                    "SELECT COALESCE(AVG(duration_ms), 0) FROM crawl_logs WHERE started_at >= ? AND status != 'running'",
                    (since,),
                    default=0,
                )
                or 0
            )
        return summary

    def purge_older_than(self, cutoff: int) -> int:
        cursor = self.db.execute("DELETE FROM crawl_logs WHERE started_at < ?", (cutoff,))
        return cursor.rowcount


class DiscoveryRepo:
    def __init__(self, db) -> None:
        self.db = db

    def record(self, usernames: Iterable[str], *, source_channel_id: int, source_username: str) -> int:
        now = now_ts()
        added = 0
        for username in usernames:
            if not username:
                continue
            existing = self.db.query_one("SELECT username FROM discoveries WHERE lower(username) = lower(?)", (username,))
            if existing:
                self.db.execute(
                    "UPDATE discoveries SET seen_count = seen_count + 1, last_seen_at = ? WHERE lower(username) = lower(?)",
                    (now, username),
                )
            else:
                self.db.execute(
                    "INSERT INTO discoveries(username, source_channel_id, source_username, first_seen_at, last_seen_at) "
                    "VALUES(?,?,?,?,?)",
                    (username, source_channel_id, source_username, now, now),
                )
                added += 1
        return added

    def list(self, *, status: str | None = "new", limit: int = 100, offset: int = 0, q: str | None = None) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if status and status != "all":
            where.append("status = ?")
            params.append(status)
        if q:
            where.append("username ILIKE ?")
            params.append("%" + q + "%")
        sql = "SELECT * FROM discoveries"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY seen_count DESC, last_seen_at DESC LIMIT ? OFFSET ?"
        return _rows(self.db.query(sql, params + [limit, offset]))

    def candidates(self, *, min_seen: int = 1, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM discoveries WHERE status = 'new' AND seen_count >= ? "
            "ORDER BY seen_count DESC, last_seen_at DESC LIMIT ?",
            (max(1, int(min_seen)), max(1, int(limit))),
        )
        return _rows(rows)

    def count(self, status: str | None = None) -> int:
        if status and status != "all":
            return int(self.db.scalar("SELECT COUNT(*) FROM discoveries WHERE status = ?", (status,), default=0) or 0)
        return int(self.db.scalar("SELECT COUNT(*) FROM discoveries", default=0) or 0)

    def set_status(self, username: str, status: str, channel_id: int | None = None) -> None:
        self.db.execute(
            "UPDATE discoveries SET status = ?, channel_id = COALESCE(?, channel_id) WHERE lower(username) = lower(?)",
            (status, channel_id, username),
        )


class SearchLogRepo:
    def __init__(self, db) -> None:
        self.db = db

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        return _rows(
            self.db.query("SELECT * FROM search_logs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,))
        )

    def count(self, since: int | None = None) -> int:
        if since:
            return int(self.db.scalar("SELECT COUNT(*) FROM search_logs WHERE created_at >= ?", (since,), default=0) or 0)
        return int(self.db.scalar("SELECT COUNT(*) FROM search_logs", default=0) or 0)

    def clear(self) -> int:
        cursor = self.db.execute("DELETE FROM search_logs")
        return cursor.rowcount


class ApiTokenRepo:
    def __init__(self, db) -> None:
        self.db = db

    def create(self, name: str, token_hash: str, prefix: str) -> int:
        return self.db.insert(
            "INSERT INTO api_tokens(name, token_hash, prefix, created_at, enabled) VALUES(?,?,?,?,1)",
            (name, token_hash, prefix, now_ts()),
        )

    def list(self) -> list[dict[str, Any]]:
        return _rows(self.db.query("SELECT * FROM api_tokens ORDER BY created_at DESC"))

    def verify(self, token_hash: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM api_tokens WHERE token_hash = ? AND enabled = 1", (token_hash,))
        if row is None:
            return None
        self.db.execute(
            "UPDATE api_tokens SET last_used_at = ?, request_count = request_count + 1 WHERE id = ?",
            (now_ts(), row["id"]),
        )
        return dict(row)

    def revoke(self, token_id: int) -> bool:
        cursor = self.db.execute("UPDATE api_tokens SET enabled = 0 WHERE id = ?", (token_id,))
        return cursor.rowcount > 0

    def delete(self, token_id: int) -> bool:
        cursor = self.db.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,))
        return cursor.rowcount > 0


class AuditRepo:
    def __init__(self, db) -> None:
        self.db = db

    def add(self, admin: str, action: str, target: str = "", detail: str = "", ip: str = "") -> None:
        self.db.execute(
            "INSERT INTO audit_logs(admin, action, target, detail, ip, created_at) VALUES(?,?,?,?,?,?)",
            (admin, action, target, truncate(detail, 1000), ip, now_ts()),
        )

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        return _rows(
            self.db.query("SELECT * FROM audit_logs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,))
        )


class SavedSearchRepo:
    def __init__(self, db) -> None:
        self.db = db

    def add(self, user_id: int, keyword: str) -> tuple[bool, str]:
        keyword = (keyword or "").strip()
        if not keyword:
            return False, "empty"
        if len(keyword) > 100:
            return False, "too_long"
        count = int(
            self.db.scalar("SELECT COUNT(*) FROM saved_searches WHERE user_id = ?", (user_id,), default=0) or 0
        )
        if count >= 10:
            return False, "limit"
        try:
            self.db.execute(
                "INSERT INTO saved_searches(user_id, keyword, enabled, created_at) VALUES(?,?,1,?)",
                (user_id, keyword, now_ts()),
            )
        except Exception:
            return False, "exists"
        return True, "ok"

    def remove(self, user_id: int, keyword: str) -> bool:
        cursor = self.db.execute(
            "DELETE FROM saved_searches WHERE user_id = ? AND lower(keyword) = lower(?)", (user_id, keyword)
        )
        return cursor.rowcount > 0

    def list_for_user(self, user_id: int) -> list[dict[str, Any]]:
        return _rows(
            self.db.query(
                "SELECT * FROM saved_searches WHERE user_id = ? ORDER BY id ASC", (user_id,)
            )
        )

    def all_enabled(self) -> list[dict[str, Any]]:
        return _rows(
            self.db.query(
                "SELECT s.*, u.is_blocked, u.last_seen_at FROM saved_searches s "
                "JOIN users u ON u.telegram_id = s.user_id WHERE s.enabled = 1 AND u.is_blocked = 0"
            )
        )

    def touch_notified(self, search_id: int) -> None:
        self.db.execute("UPDATE saved_searches SET last_notified_at = ? WHERE id = ?", (now_ts(), search_id))

    def count_for_user(self, user_id: int) -> int:
        return int(
            self.db.scalar("SELECT COUNT(*) FROM saved_searches WHERE user_id = ?", (user_id,), default=0) or 0
        )


class ContentRuleRepo:
    """Admin-managed ingestion/search filtering rules."""

    EDITABLE = {"name", "pattern", "match_type", "action", "enabled"}

    def __init__(self, db) -> None:
        self.db = db

    def list(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM content_rules"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id ASC"
        return _rows(self.db.query(sql))

    def get(self, rule_id: int) -> dict[str, Any] | None:
        return _row(self.db.query_one("SELECT * FROM content_rules WHERE id = ?", (rule_id,)))

    def add(
        self,
        *,
        name: str,
        pattern: str,
        match_type: str = "keyword",
        action: str = "reject",
        enabled: bool = True,
    ) -> int:
        now = now_ts()
        return self.db.insert(
            "INSERT INTO content_rules(name, pattern, match_type, action, enabled, hit_count, created_at, updated_at) "
            "VALUES(?,?,?,?,?,0,?,?)",
            (name, pattern, match_type, action, 1 if enabled else 0, now, now),
        )

    def update(self, rule_id: int, **fields: Any) -> None:
        updates = {key: value for key, value in fields.items() if key in self.EDITABLE}
        if not updates:
            return
        updates["updated_at"] = now_ts()
        assignments = ", ".join(key + " = ?" for key in updates)
        self.db.execute(
            "UPDATE content_rules SET " + assignments + " WHERE id = ?",
            list(updates.values()) + [rule_id],
        )

    def delete(self, rule_id: int) -> bool:
        cursor = self.db.execute("DELETE FROM content_rules WHERE id = ?", (rule_id,))
        return cursor.rowcount > 0

    def increment_hits(self, rule_ids: Iterable[int]) -> None:
        unique = sorted({int(rule_id) for rule_id in rule_ids})
        if not unique:
            return
        self.db.executemany(
            "UPDATE content_rules SET hit_count = hit_count + 1 WHERE id = ?",
            [(rule_id,) for rule_id in unique],
        )


class Repo:
    """Container with every repository used by the application."""

    def __init__(self, db) -> None:
        self.db = db
        self.channels = ChannelRepo(db)
        self.messages = MessageRepo(db)
        self.users = UserRepo(db)
        self.admins = AdminRepo(db)
        self.crawl_logs = CrawlLogRepo(db)
        self.discoveries = DiscoveryRepo(db)
        self.search_logs = SearchLogRepo(db)
        self.api_tokens = ApiTokenRepo(db)
        self.audit = AuditRepo(db)
        self.saved_searches = SavedSearchRepo(db)
        self.content_rules = ContentRuleRepo(db)

    def dashboard(self) -> dict[str, Any]:
        now = now_ts()
        day_ago = now - 86400
        week_ago = now - 7 * 86400
        counts = self.db.table_counts()
        crawl = self.crawl_logs.summary(day_ago)
        messages_today = int(
            self.db.scalar("SELECT COUNT(*) FROM messages WHERE ingested_at >= ?", (now - 86400,), default=0) or 0
        )
        messages_week = int(
            self.db.scalar("SELECT COUNT(*) FROM messages WHERE ingested_at >= ?", (week_ago,), default=0) or 0
        )
        return {
            "channels": self.channels.stats(),
            "messages": counts.get("messages", 0),
            "messages_today": messages_today,
            "messages_week": messages_week,
            "users": self.users.count(),
            "active_users": self.users.active_count(7),
            "discoveries": self.discoveries.count("new"),
            "search_today": self.search_logs.count(day_ago),
            "crawl": crawl,
            "due_channels": self.channels.due_count(now),
            "db_size": self.db.size_bytes(),
            "media": self.messages.media_breakdown(),
            "top_channels": self.messages.top_channels(6),
            "counts": counts,
        }
