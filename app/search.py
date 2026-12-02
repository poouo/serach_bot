"""Search: indexing tokenizer, query parser, FTS query builder and snippets.

CJK text is indexed as overlapping bigrams while latin words are indexed as
normalised words. Queries are translated into PostgreSQL tsquery expressions (phrases
for CJK runs, prefix matches for latin words); one-character CJK terms fall
back to LIKE so short Chinese queries still work.
"""

from __future__ import annotations

import html
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .search_guard import BlockedSearchError, match_blocked_term

CJK_RANGES = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x3040, 0x30FF),
    (0xAC00, 0xD7AF),
)

CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")
WORD_RE = re.compile(r"[0-9A-Za-z_]+")
HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
LATIN_TOKEN_RE = re.compile(r"^[0-9a-z_]+$")
FIELD_RE = re.compile(r"^(channel|type|has|before|after|date|min_views|max_views|sort):(.+)$", re.IGNORECASE)


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    for low, high in CJK_RANGES:
        if low <= code <= high:
            return True
    return False


def tokenize_for_index(text: str) -> str:
    """Split text into FTS tokens: CJK bigrams plus lower-cased words."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    tokens: list[str] = []
    cjk_run: list[str] = []
    word: list[str] = []

    def flush_cjk() -> None:
        if not cjk_run:
            return
        if len(cjk_run) == 1:
            # A single isolated CJK char is not indexed via bigrams.
            pass
        else:
            for i in range(len(cjk_run) - 1):
                tokens.append(cjk_run[i] + cjk_run[i + 1])
        cjk_run.clear()

    def flush_word() -> None:
        if word:
            tokens.append("".join(word).lower())
            word.clear()

    for ch in text:
        if _is_cjk(ch):
            flush_word()
            cjk_run.append(ch)
        elif ch.isalnum() or ch == "_":
            flush_cjk()
            word.append(ch)
        else:
            flush_cjk()
            flush_word()
    flush_cjk()
    flush_word()
    return " ".join(tokens)


def has_cjk(text: str) -> bool:
    return bool(CJK_CHAR_RE.search(text or ""))


def like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(slots=True)
class QueryFilters:
    channels: list[str] = field(default_factory=list)
    media_types: list[str] = field(default_factory=list)
    has_media: bool = False
    has_link: bool = False
    only_text: bool = False
    before: int | None = None
    after: int | None = None
    min_views: int | None = None
    max_views: int | None = None
    sort: str = "relevance"

    def is_empty(self) -> bool:
        return not (
            self.channels
            or self.media_types
            or self.has_media
            or self.has_link
            or self.only_text
            or self.before
            or self.after
            or self.min_views
            or self.max_views
            or self.sort != "relevance"
        )


@dataclass(slots=True)
class ParsedQuery:
    raw: str
    filters: QueryFilters = field(default_factory=QueryFilters)
    ts_query: str | None = None
    highlight_terms: list[str] = field(default_factory=list)
    like_terms: list[str] = field(default_factory=list)
    exclude_terms: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _split_terms(query: str) -> list[tuple[str, bool]]:
    terms: list[tuple[str, bool]] = []
    buffer: list[str] = []
    quoted = False
    for ch in query:
        if ch == '"':
            if quoted:
                if buffer:
                    terms.append(("".join(buffer), True))
                buffer = []
                quoted = False
            else:
                if buffer:
                    terms.append(("".join(buffer), False))
                buffer = []
                quoted = True
        elif ch.isspace() and not quoted:
            if buffer:
                terms.append(("".join(buffer), False))
                buffer = []
        else:
            buffer.append(ch)
    if buffer:
        terms.append(("".join(buffer), quoted))
    return [item for item in terms if item[0].strip()]


def _parse_local_date(value: str, display_tz: str, *, end: bool = False) -> int | None:
    try:
        tz = ZoneInfo(display_tz)
    except Exception:
        tz = timezone.utc
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            dt = datetime.strptime(value, fmt).replace(tzinfo=tz)
            if end:
                dt = dt + timedelta(days=1)
            return int(dt.timestamp())
        except ValueError:
            continue
    return None


def _ts_quote(token: str) -> str:
    return "'" + token.replace("'", "''") + "'"


def _ts_part(tokens: list[str], *, phrase: bool) -> str:
    quoted = [_ts_quote(token) for token in tokens]
    if not quoted:
        return ""
    if phrase:
        return " <-> ".join(quoted)
    if len(tokens[0]) >= 2 and LATIN_TOKEN_RE.match(tokens[0]):
        quoted[0] = quoted[0] + ":*"
    return " & ".join(quoted)


def parse_query(raw: str, *, display_tz: str = "Asia/Shanghai", max_length: int = 128) -> ParsedQuery:
    """Parse a user query string into FTS terms plus structured filters.

    Supported filters: channel:user, type:photo/video/document/audio/poll/link,
    has:media/link, before:YYYY-MM-DD, after:YYYY-MM-DD, date:YYYY-MM-DD,
    min_views:1000, max_views:5000, sort:newest|oldest|relevance.
    Negation via -term. Quoted phrases are preserved.
    """
    raw = (raw or "").strip()
    if len(raw) > max_length:
        raw = raw[:max_length]
    parsed = ParsedQuery(raw=raw)
    positives: list[str] = []

    for term, quoted in _split_terms(raw):
        negated = False
        if term.startswith("-") and len(term) > 1:
            negated = True
            term = term[1:]
        match = FIELD_RE.match(term)
        if match and not quoted:
            key = match.group(1).lower()
            value = match.group(2).strip()
            if key == "channel":
                name = value.lstrip("@").strip("/")
                if name.startswith("s/"):
                    name = name[2:]
                if name and re.match(r"^[A-Za-z][A-Za-z0-9_]{2,31}$", name):
                    parsed.filters.channels.append(name)
                else:
                    parsed.errors.append("无效频道: " + value)
                continue
            if key == "type":
                lowered = value.lower()
                aliases = {
                    "text": "text",
                    "photo": "photo",
                    "image": "photo",
                    "video": "video",
                    "gif": "video",
                    "doc": "document",
                    "document": "document",
                    "file": "document",
                    "audio": "audio",
                    "voice": "voice",
                    "music": "audio",
                    "poll": "poll",
                    "sticker": "sticker",
                }
                if lowered in aliases:
                    parsed.filters.media_types.append(aliases[lowered])
                else:
                    parsed.errors.append("未知类型: " + value)
                continue
            if key == "has":
                lowered = value.lower()
                if lowered in {"media", "photo", "video", "file", "document", "audio", "poll", "sticker"}:
                    if lowered in {"file", "document"}:
                        parsed.filters.media_types.append("document")
                    elif lowered in {"media"}:
                        parsed.filters.has_media = True
                    else:
                        parsed.filters.media_types.append(lowered)
                elif lowered in {"link", "url", "webpage"}:
                    parsed.filters.has_link = True
                elif lowered in {"text"}:
                    parsed.filters.only_text = True
                else:
                    parsed.errors.append("未知 has 条件: " + value)
                continue
            if key in {"before", "after"}:
                ts = _parse_local_date(value, display_tz, end=key == "before")
                if ts is None:
                    parsed.errors.append("日期格式应为 YYYY-MM-DD: " + value)
                elif key == "before":
                    parsed.filters.before = ts
                else:
                    parsed.filters.after = ts
                continue
            if key == "date":
                start = _parse_local_date(value, display_tz)
                if start is None:
                    parsed.errors.append("日期格式应为 YYYY-MM-DD: " + value)
                else:
                    parsed.filters.after = start
                    parsed.filters.before = start + 86400
                continue
            if key in {"min_views", "max_views"}:
                try:
                    number = int(value.replace(",", "").replace("k", "000").replace("K", "000"))
                except ValueError:
                    parsed.errors.append("数字格式错误: " + value)
                    continue
                if key == "min_views":
                    parsed.filters.min_views = number
                else:
                    parsed.filters.max_views = number
                continue
            if key == "sort":
                lowered = value.lower()
                if lowered in {"newest", "latest", "recent"}:
                    parsed.filters.sort = "newest"
                elif lowered in {"oldest"}:
                    parsed.filters.sort = "oldest"
                elif lowered in {"relevance", "rank"}:
                    parsed.filters.sort = "relevance"
                else:
                    parsed.errors.append("未知排序: " + value)
                continue

        content = term.strip().lstrip("#")
        if not content:
            continue
        if has_cjk(content) and len(content) == 1:
            if negated:
                parsed.exclude_terms.append(content)
            else:
                parsed.like_terms.append(content)
                parsed.highlight_terms.append(content)
            continue
        tokens = tokenize_for_index(content).split()
        if not tokens:
            if content and has_cjk(content):
                if negated:
                    parsed.exclude_terms.append(content)
                else:
                    parsed.like_terms.append(content)
                    parsed.highlight_terms.append(content)
            continue
        phrase = bool(quoted) or has_cjk(content)
        part = _ts_part(tokens, phrase=phrase)
        if negated:
            parsed.exclude_terms.append(content)
        else:
            positives.append(part)
            parsed.highlight_terms.append(content)

    if positives:
        parsed.ts_query = " & ".join("(" + part + ")" for part in positives)
    # De-duplicate highlight terms, longest first for highlighting.
    seen: set[str] = set()
    unique_terms: list[str] = []
    for term in parsed.highlight_terms:
        key = term.lower()
        if key not in seen:
            seen.add(key)
            unique_terms.append(term)
    parsed.highlight_terms = sorted(unique_terms, key=len, reverse=True)
    return parsed


def make_snippet(text: str, terms: Iterable[str], max_length: int = 240) -> tuple[str, bool]:
    """Return (html snippet with <mark> highlights, matched?)."""
    plain = re.sub(r"\s+", " ", (text or "").strip())
    if not plain:
        return "", False
    terms = [term for term in terms if term]
    matched = False
    if terms:
        pattern = re.compile("|".join(re.escape(term) for term in sorted(set(terms), key=len, reverse=True)), re.IGNORECASE)
        first = pattern.search(plain)
        if first:
            matched = True
            start = max(0, first.start() - max_length // 3)
            end = min(len(plain), start + max_length)
            if end - start < max_length:
                start = max(0, end - max_length)
            excerpt = plain[start:end]
            cursor = 0
            output: list[str] = []
            for m in pattern.finditer(excerpt):
                output.append(html.escape(excerpt[cursor : m.start()], quote=False))
                output.append("<mark>" + html.escape(m.group(0), quote=False) + "</mark>")
                cursor = m.end()
            output.append(html.escape(excerpt[cursor:], quote=False))
            snippet = "".join(output)
            if start > 0:
                snippet = "…" + snippet
            if end < len(plain):
                snippet += "…"
            return snippet, True
    excerpt = plain[:max_length]
    if len(plain) > max_length:
        excerpt += "…"
    return html.escape(excerpt, quote=False), matched


def plain_snippet(text: str, terms: Iterable[str], max_length: int = 200) -> str:
    snippet, _ = make_snippet(text, terms, max_length)
    return html.unescape(re.sub(r"<[^>]+>", "", snippet))


def _apply_filters(
    filters: QueryFilters,
    *,
    hide_nsfw: bool,
    exclude_words: list[str],
    extra_channels: list[str] | None = None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = ["m.hidden = 0"]
    params: list[Any] = []
    channels = list(filters.channels)
    if extra_channels:
        for name in extra_channels:
            if name and name.lower() not in {item.lower() for item in channels}:
                channels.append(name)
    if channels:
        clauses.append("lower(c.username) IN (" + ",".join("lower(?)" for _ in channels) + ")")
        params.extend(channels)
    if filters.media_types:
        clauses.append("m.media_type IN (" + ",".join("?" for _ in filters.media_types) + ")")
        params.extend(filters.media_types)
    if filters.has_media:
        clauses.append("m.media_type IS NOT NULL AND m.media_type != ''")
    if filters.has_link:
        clauses.append("(m.link_url IS NOT NULL AND m.link_url != '' OR m.link_title IS NOT NULL AND m.link_title != '')")
    if filters.only_text:
        clauses.append("(m.media_type IS NULL OR m.media_type = '')")
    if filters.after is not None:
        clauses.append("m.posted_at >= ?")
        params.append(filters.after)
    if filters.before is not None:
        clauses.append("m.posted_at < ?")
        params.append(filters.before)
    if filters.min_views is not None:
        clauses.append("m.views >= ?")
        params.append(filters.min_views)
    if filters.max_views is not None:
        clauses.append("m.views <= ?")
        params.append(filters.max_views)
    if hide_nsfw:
        clauses.append("(c.tags IS NULL OR lower(c.tags) NOT LIKE '%nsfw%')")
    for word in exclude_words[:30]:
        clauses.append("m.text NOT ILIKE ? ESCAPE '\\'")
        params.append("%" + like_escape(word) + "%")
    return clauses, params


BASE_COLUMNS = """
    m.id, m.channel_id, m.msg_id, m.posted_at, m.text, m.html, m.search_tokens,
    m.media_type, m.media_url, m.thumb_url, m.duration_seconds,
    m.link_url, m.link_title, m.link_description, m.link_image,
    m.views, m.forwards, m.replies, m.reply_to_msg_id, m.forwarded_from,
    m.hashtags, m.mentions, m.reactions, m.is_pinned, m.edited_at,
    c.username AS channel_username, c.title AS channel_title,
    c.avatar_url AS channel_avatar, c.tags AS channel_tags
"""


class SearchService:
    def __init__(
        self,
        db,
        runtime,
        *,
        display_tz: str = "Asia/Shanghai",
        exclude_words: Iterable[str] | None = None,
    ) -> None:
        self.db = db
        self.runtime = runtime
        self.display_tz = display_tz
        self._exclude_words = list(exclude_words or [])

    @property
    def exclude_words(self) -> list[str]:
        words = self.runtime.get_words("global_exclude_words")
        if words:
            return words
        return self._exclude_words

    # ------------------------------------------------------------------ search

    def search(
        self,
        query: str,
        *,
        page: int = 1,
        per_page: int = 20,
        sort: str | None = None,
        channel: str | None = None,
        media: str | None = None,
        source: str = "web",
        user_id: int | None = None,
        hide_nsfw: bool = False,
        log: bool = True,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        if source in {"bot", "api"} and (query or "").strip():
            blocked = match_blocked_term(query, self.runtime.get("blocked_search_terms", ""))
            if blocked is not None:
                raise BlockedSearchError(blocked)
        per_page = max(1, min(int(per_page or 20), 50))
        page = max(1, int(page or 1))
        parsed = parse_query(
            query,
            display_tz=self.display_tz,
            max_length=self.runtime.get_int("max_search_query_length", 128),
        )
        if sort in {"newest", "oldest", "relevance"}:
            parsed.filters.sort = sort
        extra_channels: list[str] = []
        if channel:
            name = channel.lstrip("@").strip()
            if name:
                extra_channels.append(name)
        if media:
            media_value = str(media).strip().lower()
            if media_value in {"text", "only_text"}:
                parsed.filters.only_text = True
            elif media_value in {"media", "has_media"}:
                parsed.filters.has_media = True
            elif media_value:
                parsed.filters.media_types.append(media_value)
        if (
            not parsed.ts_query
            and not parsed.like_terms
            and not parsed.exclude_terms
            and parsed.filters.is_empty()
            and not extra_channels
        ):
            return self._empty_result(started, page, per_page, parsed)

        where: list[str] = []
        params: list[Any] = []
        ts_query = parsed.ts_query

        if parsed.like_terms:
            for term in parsed.like_terms:
                where.append("m.text ILIKE ? ESCAPE '\\'")
                params.append("%" + like_escape(term) + "%")
        for term in parsed.exclude_terms:
            where.append("m.text NOT ILIKE ? ESCAPE '\\'")
            params.append("%" + like_escape(term) + "%")

        filter_clauses, filter_params = _apply_filters(
            parsed.filters,
            hide_nsfw=hide_nsfw,
            exclude_words=self.exclude_words,
            extra_channels=extra_channels,
        )
        where.extend(filter_clauses)
        params.extend(filter_params)

        base = "FROM messages m JOIN channels c ON c.id = m.channel_id"
        where_sql = (" WHERE " + " AND ".join("(" + clause + ")" for clause in where)) if where else ""

        dedupe = self.runtime.get_bool("cross_channel_dedupe", True)
        content_key = _content_key_sql() if dedupe else ""
        if ts_query:
            from_sql = (
                "FROM messages m JOIN channels c ON c.id = m.channel_id "
                "CROSS JOIN (SELECT to_tsquery('simple', ?) AS tsq) q"
            )
            match_sql = "m.search_vector @@ q.tsq"
            if where:
                match_sql += " AND " + " AND ".join("(" + clause + ")" for clause in where)
            query_params: list[Any] = [ts_query] + params
            rank_expr = "ts_rank_cd(m.search_vector, q.tsq)"
            if dedupe:
                count_sql = "SELECT COUNT(DISTINCT " + content_key + ") " + from_sql + " WHERE " + match_sql
                representative = _representative_order(parsed.filters.sort, has_rank=True)
                inner_sql = (
                    "SELECT " + BASE_COLUMNS + ", " + rank_expr + " AS rank, "
                    "ROW_NUMBER() OVER (PARTITION BY " + content_key + " ORDER BY " + representative + ") AS dedupe_rank "
                    + from_sql + " WHERE " + match_sql
                )
                order_sql = _dedupe_outer_order(parsed.filters.sort, has_rank=True)
                select_sql = (
                    "SELECT * FROM (" + inner_sql + ") ranked WHERE dedupe_rank = 1 "
                    + order_sql + " LIMIT ? OFFSET ?"
                )
            else:
                count_sql = "SELECT COUNT(*) " + from_sql + " WHERE " + match_sql
                order_sql = _order_clause(parsed.filters.sort, has_rank=True)
                select_sql = (
                    "SELECT " + BASE_COLUMNS + ", " + rank_expr + " AS rank "
                    + from_sql + " WHERE " + match_sql + order_sql + " LIMIT ? OFFSET ?"
                )
            total = int(self.db.scalar(count_sql, query_params, default=0) or 0)
            rows = self.db.query(select_sql, query_params + [per_page, (page - 1) * per_page])
        else:
            if dedupe:
                count_sql = "SELECT COUNT(DISTINCT " + content_key + ") " + base + where_sql
                representative = _representative_order(parsed.filters.sort, has_rank=False)
                inner_sql = (
                    "SELECT " + BASE_COLUMNS + ", "
                    "ROW_NUMBER() OVER (PARTITION BY " + content_key + " ORDER BY " + representative + ") AS dedupe_rank "
                    + base + where_sql
                )
                order_sql = _dedupe_outer_order(parsed.filters.sort, has_rank=False)
                select_sql = (
                    "SELECT * FROM (" + inner_sql + ") ranked WHERE dedupe_rank = 1 "
                    + order_sql + " LIMIT ? OFFSET ?"
                )
            else:
                count_sql = "SELECT COUNT(*) " + base + where_sql
                order_sql = _order_clause(parsed.filters.sort, has_rank=False)
                select_sql = "SELECT " + BASE_COLUMNS + " " + base + where_sql + order_sql + " LIMIT ? OFFSET ?"
            total = int(self.db.scalar(count_sql, params, default=0) or 0)
            rows = self.db.query(select_sql, params + [per_page, (page - 1) * per_page])

        items = []
        for row in rows:
            snippet, _matched = make_snippet(row.get("text") or "", parsed.highlight_terms)
            item = dict(row)
            item["snippet_html"] = snippet
            item["url"] = "https://t.me/" + row["channel_username"] + "/" + str(row["msg_id"])
            item.pop("search_tokens", None)
            item.pop("dedupe_rank", None)
            items.append(item)

        took_ms = int((time.perf_counter() - started) * 1000)
        if log and self.runtime.get_bool("analytics_enabled", True) and query.strip():
            try:
                self.db.execute(
                    "INSERT INTO search_logs(query, source, results, latency_ms, user_id, created_at) VALUES(?,?,?,?,?,?)",
                    (query.strip()[:500], source, total, took_ms, user_id, int(time.time())),
                )
            except Exception:
                pass
        return {
            "query": query,
            "parsed": parsed,
            "items": items,
            "total": total,
            "page": page,
            "per_page": per_page,
            "pages": max(1, (total + per_page - 1) // per_page) if total else 1,
            "has_more": page * per_page < total,
            "took_ms": took_ms,
            "sort": parsed.filters.sort,
            "filters": parsed.filters,
            "errors": parsed.errors,
        }

    def _empty_result(self, started: float, page: int, per_page: int, parsed: ParsedQuery) -> dict[str, Any]:
        return {
            "query": parsed.raw,
            "parsed": parsed,
            "items": [],
            "total": 0,
            "page": page,
            "per_page": per_page,
            "pages": 1,
            "has_more": False,
            "took_ms": int((time.perf_counter() - started) * 1000),
            "sort": parsed.filters.sort,
            "filters": parsed.filters,
            "errors": parsed.errors,
        }

    # ------------------------------------------------------------- suggestions

    def suggest(self, prefix: str, limit: int = 10) -> list[dict[str, str]]:
        prefix = (prefix or "").strip()
        if not prefix:
            return []
        like = prefix + "%"
        results: list[dict[str, str]] = []
        seen: set[str] = set()
        for row in self.db.query(
            "SELECT username, title FROM channels WHERE username ILIKE ? OR title ILIKE ? "
            "ORDER BY message_count DESC LIMIT ?",
            (like, "%" + prefix + "%", limit),
        ):
            label = "@" + row["username"]
            if row["title"]:
                label += " · " + row["title"]
            results.append({"type": "channel", "value": row["username"], "label": label})
            seen.add(row["username"].lower())
        for row in self.db.query(
            "SELECT query, COUNT(*) AS c FROM search_logs WHERE query ILIKE ? GROUP BY query ORDER BY c DESC LIMIT ?",
            (like, limit),
        ):
            value = row["query"]
            if value.lower() in seen:
                continue
            results.append({"type": "query", "value": value, "label": value})
        return results[:limit]

    def top_queries(self, days: int = 7, limit: int = 10) -> list[dict[str, Any]]:
        since = int(time.time()) - days * 86400
        return self.db.query(
            "SELECT query, COUNT(*) AS hits, MAX(created_at) AS last_at FROM search_logs "
            "WHERE created_at >= ? GROUP BY query ORDER BY hits DESC LIMIT ?",
            (since, limit),
        )

    def popular_hashtags(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT hashtags FROM messages WHERE hashtags != '' ORDER BY id DESC LIMIT 5000"
        )
        counts: dict[str, int] = {}
        for row in rows:
            for tag in (row["hashtags"] or "").split(","):
                if tag:
                    counts[tag] = counts.get(tag, 0) + 1
        top = sorted(counts.items(), key=lambda item: item[1], reverse=True)[:limit]
        return [{"tag": tag, "count": count} for tag, count in top]


def _content_key_sql() -> str:
    """SQL expression identifying *exactly* identical message content.

    Text is compared byte-for-byte after the database stores it; media type,
    media URL and link preview fields are included so a post that merely has
    the same caption but different media/link is not merged.
    """
    return (
        "CASE WHEN m.text = '' AND COALESCE(m.media_url, '') = '' AND COALESCE(m.link_url, '') = '' "
        "THEN 'id:' || m.id "
        "ELSE md5(m.text || chr(31) || COALESCE(m.media_type, '') || chr(31) || "
        "COALESCE(m.media_url, '') || chr(31) || COALESCE(m.link_url, '') || chr(31) || "
        "COALESCE(m.link_title, '') || chr(31) || COALESCE(m.link_description, '')) END"
    )


def _representative_order(sort: str, *, has_rank: bool) -> str:
    if sort == "newest":
        return "m.posted_at DESC, m.id DESC"
    if sort == "oldest":
        return "m.posted_at ASC, m.id ASC"
    if has_rank:
        return "ts_rank_cd(m.search_vector, q.tsq) DESC, m.posted_at DESC, m.id DESC"
    return "m.posted_at DESC, m.id DESC"


def _dedupe_outer_order(sort: str, *, has_rank: bool) -> str:
    if sort == "newest":
        return " ORDER BY posted_at DESC, id DESC"
    if sort == "oldest":
        return " ORDER BY posted_at ASC, id ASC"
    if has_rank:
        return " ORDER BY rank DESC, posted_at DESC"
    return " ORDER BY posted_at DESC, id DESC"


def _order_clause(sort: str, *, has_rank: bool) -> str:
    if sort == "newest":
        return " ORDER BY m.posted_at DESC, m.id DESC"
    if sort == "oldest":
        return " ORDER BY m.posted_at ASC, m.id ASC"
    if has_rank:
        return " ORDER BY rank DESC, m.posted_at DESC"
    return " ORDER BY m.posted_at DESC, m.id DESC"
