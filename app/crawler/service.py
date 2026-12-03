"""Crawler scheduler and crawl orchestration for public channel previews.

No Telegram user account is involved: pages are fetched from the public
t.me/s/<username> web preview that Telegram serves to anonymous visitors.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..content_dedupe import content_length
from ..content_filter import ContentFilter
from ..repositories import Repo
from .client import TelegramPreviewClient
from .models import ParsedChannel
from .mtproto import MTProtoAccount, MTProtoError
from .parser import parse_channel_page

logger = logging.getLogger("tgsearch.crawler")

AlertCallback = Callable[[dict[str, Any], list[dict[str, Any]]], Awaitable[None]]

INTERVAL_MIN = 60


def compute_backoff(
    base_interval: int,
    error_count: int,
    *,
    max_backoff: int = 21600,
    now: int | None = None,
) -> int:
    """Exponential backoff timestamp for a channel that keeps failing."""
    current = now if now is not None else int(time.time())
    exponent = max(0, min(int(error_count) - 1, 16))
    delay = min(max_backoff, max(INTERVAL_MIN, int(base_interval)) * (2 ** exponent))
    return current + delay


def jittered_interval(interval: int, *, rng: random.Random | None = None) -> int:
    generator = rng or random
    interval = max(INTERVAL_MIN, int(interval))
    factor = generator.uniform(0.9, 1.1)
    return max(INTERVAL_MIN, int(interval * factor))


@dataclass(slots=True)
class CrawlOutcome:
    channel_id: int
    username: str
    status: str = "ok"
    pages: int = 0
    messages_new: int = 0
    messages_updated: int = 0
    messages_filtered: int = 0
    duration_ms: int = 0
    error: str = ""
    skipped: bool = False
    reached_start: bool = False


class CrawlError(Exception):
    def __init__(self, kind: str, message: str = "") -> None:
        super().__init__(message or kind)
        self.kind = kind


class CrawlService:
    def __init__(
        self,
        *,
        settings,
        db,
        repo: Repo,
        runtime,
        client: TelegramPreviewClient | None = None,
        alert_callback: AlertCallback | None = None,
        content_filter: ContentFilter | None = None,
        mtproto: MTProtoAccount | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.repo = repo
        self.runtime = runtime
        self.client = client or TelegramPreviewClient(
            user_agent=settings.crawl_user_agent,
            proxy=settings.crawl_proxy or None,
            timeout=float(settings.crawl_timeout_seconds),
            retries=settings.crawl_retries,
        )
        self.alert_callback = alert_callback
        self.content_filter = content_filter or ContentFilter(repo)
        self.mtproto = mtproto
        self._scheduler_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._active: set[int] = set()
        self._pending: set[int] = set()
        self._hard_semaphore = asyncio.Semaphore(8)
        self._throttle_lock = asyncio.Lock()
        self._discovery_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._stopping = False
        self._last_dispatch = 0.0
        self._last_outcome: CrawlOutcome | None = None

    # ------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        if self._scheduler_task is None or self._scheduler_task.done():
            self._stopping = False
            self._scheduler_task = asyncio.create_task(self._scheduler_loop(), name="crawl-scheduler")
            logger.info("Crawler scheduler started")

    async def stop(self) -> None:
        self._stopping = True
        if self._scheduler_task:
            self._scheduler_task.cancel()
            try:
                await self._scheduler_task
            except (asyncio.CancelledError, Exception):
                pass
            self._scheduler_task = None
        pending = list(self._tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        try:
            await self.client.aclose()
        except Exception:
            pass
        logger.info("Crawler stopped")

    # ------------------------------------------------------------ scheduler

    async def _scheduler_loop(self) -> None:
        while not self._stopping:
            try:
                await self._scheduler_tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Scheduler tick failed: %s", exc)
            await asyncio.sleep(2.0)

    async def _scheduler_tick(self) -> None:
        if not self.runtime.get_bool("crawl_enabled", True):
            return
        now = int(time.time())
        concurrency = max(1, self.runtime.get_int("crawl_concurrency", 2))
        if len(self._active) >= concurrency:
            return
        due = self.repo.channels.due(now, limit=concurrency * 4)
        for channel in due:
            if len(self._active) + len(self._pending) >= concurrency:
                break
            channel_id = int(channel["id"])
            if channel_id in self._active or channel_id in self._pending:
                continue
            self._spawn(channel_id, "auto")
        self._last_dispatch = now

    def _spawn(self, channel_id: int, mode: str) -> None:
        self._pending.add(channel_id)

        async def runner() -> None:
            try:
                await self.crawl_channel(channel_id, mode=mode)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled crawl error for channel %s", channel_id)
            finally:
                self._pending.discard(channel_id)

        task = asyncio.create_task(runner(), name="crawl-%s" % channel_id)
        self._tasks.add(task)

        def _done(_task: asyncio.Task) -> None:
            self._tasks.discard(task)

        task.add_done_callback(_done)

    def request_crawl(self, channel_id: int, mode: str = "auto") -> bool:
        """Queue an immediate crawl for the admin panel. Returns False if busy."""
        if channel_id in self._active or channel_id in self._pending:
            return False
        if not self.runtime.get_bool("crawl_enabled", True) and mode == "auto":
            # Manual crawls are allowed even when the scheduler is paused.
            pass
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        self._pending.add(channel_id)

        async def runner() -> None:
            try:
                await self.crawl_channel(channel_id, mode=mode)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled manual crawl error for channel %s", channel_id)
            finally:
                self._pending.discard(channel_id)

        task = loop.create_task(runner(), name="crawl-manual-%s" % channel_id)
        self._tasks.add(task)
        task.add_done_callback(lambda _task: self._tasks.discard(task))
        return True

    def is_busy(self, channel_id: int) -> bool:
        return channel_id in self._active or channel_id in self._pending

    @property
    def active_count(self) -> int:
        return len(self._active)

    def status(self) -> dict[str, Any]:
        return {
            "active": len(self._active),
            "pending": len(self._pending),
            "queued_tasks": len(self._tasks),
            "crawl_enabled": self.runtime.get_bool("crawl_enabled", True),
            "last_dispatch": int(self._last_dispatch),
            "last_outcome": (
                {
                    "channel_id": self._last_outcome.channel_id,
                    "username": self._last_outcome.username,
                    "status": self._last_outcome.status,
                    "messages_new": self._last_outcome.messages_new,
                }
                if self._last_outcome
                else None
            ),
        }

    # ---------------------------------------------------------------- crawl

    async def crawl_channel(self, channel_id: int, *, mode: str = "auto") -> CrawlOutcome:
        channel = self.repo.channels.get(channel_id)
        if not channel:
            return CrawlOutcome(channel_id=channel_id, username="", status="error", error="channel not found")
        username = channel["username"]
        if channel_id in self._active:
            return CrawlOutcome(
                channel_id=channel_id, username=username, status="skipped", skipped=True, error="already running"
            )
        self._active.add(channel_id)
        started = time.perf_counter()
        log_id = self.repo.crawl_logs.start(channel_id, username)
        pages = 0
        messages_new = 0
        messages_updated = 0
        messages_filtered = 0
        rule_hits: set[int] = set()
        reached_start = False
        parsed_meta: ParsedChannel | None = None
        alert_items: list[dict[str, Any]] = []
        discovered: set[str] = set()
        acquired = False

        try:
            await self._hard_semaphore.acquire()
            acquired = True
            try:
                runtime = self.runtime
                interval = int(channel.get("interval_seconds") or runtime.get_int("crawl_interval_seconds", 900))
                count = self.repo.messages.count(channel_id)
                if mode == "auto" and count == 0:
                    mode = "initial"
                if mode == "initial":
                    page_limit = max(1, runtime.get_int("crawl_backfill_pages", 15))
                elif mode == "history":
                    page_limit = max(1, runtime.get_int("crawl_history_pages_per_run", 1))
                else:
                    page_limit = max(1, runtime.get_int("crawl_pages_per_run", 8))
                history_limit = (
                    0 if mode in {"initial"} else max(0, runtime.get_int("crawl_history_pages_per_run", 1))
                )
                if mode == "history":
                    page_limit = max(1, runtime.get_int("crawl_history_pages_per_run", 1))

                # --- newest messages -------------------------------------
                if mode != "history":
                    cursor: int | None = None
                    known_total = 0
                    for page_index in range(page_limit):
                        await self._throttle()
                        parsed = await self._fetch_parsed(username, before=cursor)
                        if parsed_meta is None:
                            parsed_meta = parsed
                        if not parsed.messages:
                            reached_start = parsed.next_before is None
                            break
                        known = self.repo.messages.existing_ids(channel_id, [m.msg_id for m in parsed.messages])
                        known_total += len(known)
                        new_items = self._persist_messages(channel_id, parsed.messages)
                        messages_new += new_items["new"]
                        messages_updated += new_items["updated"]
                        messages_filtered += new_items.get("filtered", 0)
                        rule_hits.update(new_items.get("rule_ids") or ())
                        alert_items.extend(
                            item for item in new_items["new_items"] if not item.get("hidden")
                        )
                        discovered.update(self._collect_candidates(parsed))
                        pages += 1
                        cursor = parsed.next_before
                        if cursor is None:
                            reached_start = True
                            break
                        if page_index == 0 and known_total > 0 and new_items["new"] == 0:
                            break
                        if page_index >= 1 and known_total > 0:
                            break

                # --- older history backfill ------------------------------
                if not reached_start and (mode == "history" or (mode == "auto" and history_limit > 0)):
                    oldest = self.db.scalar(
                        "SELECT MIN(msg_id) FROM messages WHERE channel_id = ?", (channel_id,), default=None
                    )
                    before = int(oldest) if oldest else None
                    limit = page_limit if mode == "history" else history_limit
                    for _ in range(limit):
                        if before is None:
                            break
                        await self._throttle()
                        parsed = await self._fetch_parsed(username, before=before)
                        if parsed_meta is None:
                            parsed_meta = parsed
                        if not parsed.messages:
                            reached_start = parsed.next_before is None
                            break
                        new_items = self._persist_messages(channel_id, parsed.messages)
                        messages_new += new_items["new"]
                        messages_updated += new_items["updated"]
                        messages_filtered += new_items.get("filtered", 0)
                        rule_hits.update(new_items.get("rule_ids") or ())
                        discovered.update(self._collect_candidates(parsed))
                        pages += 1
                        before = parsed.next_before
                        if before is None:
                            reached_start = True
                            break

                if rule_hits:
                    try:
                        self.repo.content_rules.increment_hits(rule_hits)
                    except Exception:
                        logger.debug("Could not update content rule hit counters", exc_info=True)
                duration_ms = int((time.perf_counter() - started) * 1000)
                next_crawl = int(time.time()) + jittered_interval(interval)
                self.repo.channels.record_success(
                    channel_id,
                    now=int(time.time()),
                    duration_ms=duration_ms,
                    next_crawl_at=next_crawl,
                    messages_new=messages_new,
                    meta=self._channel_meta(parsed_meta),
                    backfill_done=1 if reached_start else None,
                )
                self.repo.crawl_logs.finish(
                    log_id,
                    status="ok",
                    pages=pages,
                    messages_new=messages_new,
                    messages_updated=messages_updated,
                    duration_ms=duration_ms,
                )
                outcome = CrawlOutcome(
                    channel_id=channel_id,
                    username=username,
                    status="ok",
                    pages=pages,
                    messages_new=messages_new,
                    messages_updated=messages_updated,
                    messages_filtered=messages_filtered,
                    duration_ms=duration_ms,
                    reached_start=reached_start,
                )
                self._last_outcome = outcome
                self._record_discoveries(channel, discovered)
                await self._auto_approve_discoveries()
                if alert_items and self.alert_callback:
                    try:
                        await asyncio.wait_for(self.alert_callback(channel, alert_items), timeout=20)
                    except Exception as exc:
                        logger.warning("Alert callback failed: %s", exc)
                logger.info(
                    "Crawled @%s: %s new, %s updated, %s filtered, %s pages in %sms",
                    username,
                    messages_new,
                    messages_updated,
                    messages_filtered,
                    pages,
                    duration_ms,
                )
                return outcome
            finally:
                if acquired:
                    self._hard_semaphore.release()
        except CrawlError as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            status, next_crawl, auto_disable = self._handle_failure(channel, exc, duration_ms)
            self.repo.crawl_logs.finish(
                log_id,
                status=status,
                pages=pages,
                messages_new=messages_new,
                messages_updated=messages_updated,
                duration_ms=duration_ms,
                error=str(exc),
            )
            outcome = CrawlOutcome(
                channel_id=channel_id,
                username=username,
                status=status,
                pages=pages,
                messages_new=messages_new,
                messages_updated=messages_updated,
                duration_ms=duration_ms,
                error=str(exc),
            )
            self._last_outcome = outcome
            logger.warning("Crawl failed for @%s (%s): %s", username, exc.kind, exc)
            return outcome
        except asyncio.CancelledError:
            self.repo.crawl_logs.finish(
                log_id,
                status="cancelled",
                pages=pages,
                messages_new=messages_new,
                messages_updated=messages_updated,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error="cancelled",
            )
            raise
        except Exception as exc:  # pragma: no cover - unexpected failures
            logger.exception("Unexpected crawl failure for @%s", username)
            duration_ms = int((time.perf_counter() - started) * 1000)
            self.repo.channels.record_error(
                channel_id,
                now=int(time.time()),
                error="unexpected: " + str(exc),
                next_crawl_at=compute_backoff(int(channel.get("interval_seconds") or 900), int(channel.get("error_count") or 0) + 1),
            )
            self.repo.crawl_logs.finish(
                log_id,
                status="error",
                pages=pages,
                messages_new=messages_new,
                messages_updated=messages_updated,
                duration_ms=duration_ms,
                error=str(exc),
            )
            return CrawlOutcome(
                channel_id=channel_id,
                username=username,
                status="error",
                pages=pages,
                messages_new=messages_new,
                messages_updated=messages_updated,
                duration_ms=duration_ms,
                error=str(exc),
            )
        finally:
            self._active.discard(channel_id)

    # -------------------------------------------------------------- helpers

    async def _fetch_parsed(self, username: str, *, before: int | None = None) -> ParsedChannel:
        """Fetch one page from MTProto (optional) or the public web preview."""
        source = str(self.runtime.get("crawl_source", "auto") or "auto").lower()
        if source not in {"auto", "web", "mtproto"}:
            source = "auto"
        use_mtproto = False
        if self.mtproto is not None and source != "web" and self.runtime.get_bool("mtproto_enabled", False):
            if source == "mtproto":
                use_mtproto = True
            else:
                use_mtproto = bool(self.mtproto.session_configured and self.mtproto.configured)
        if use_mtproto:
            try:
                return await self.mtproto.fetch_channel_page(username, before=before, limit=20)
            except MTProtoError as exc:
                if source == "mtproto":
                    raise CrawlError(exc.kind, str(exc))
                logger.warning("MTProto fetch failed for @%s (%s); falling back to web preview", username, exc)
        fetch = await self.client.fetch_channel_page(username, before=before)
        if fetch.error:
            raise CrawlError(fetch.error, fetch.error)
        parsed = parse_channel_page(fetch.html, username)
        if not parsed.is_public:
            raise CrawlError(parsed.error or "private", "channel preview unavailable")
        return parsed

    @staticmethod
    def _channel_meta(parsed: ParsedChannel | None) -> dict[str, Any] | None:
        if parsed is None:
            return None
        meta: dict[str, Any] = {}
        for key in ("title", "description", "avatar_url", "subscribers"):
            value = getattr(parsed, key, None)
            if value not in (None, "", 0):
                meta[key] = value
        return meta or None

    async def _throttle(self) -> None:
        delay_ms = self.runtime.get_int("crawl_delay_ms", 1000)
        delay = max(0.0, delay_ms / 1000.0)
        async with self._throttle_lock:
            now = asyncio.get_running_loop().time()
            wait = self._next_request_at - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_request_at = asyncio.get_running_loop().time() + delay * random.uniform(0.8, 1.2)

    def _persist_messages(self, channel_id: int, messages) -> dict[str, Any]:
        prepared = []
        rejected = 0
        rule_ids: set[int] = set()
        dedupe_enabled = self.runtime.get_bool("content_dedupe_enabled", False)
        dedupe_min = max(1, self.runtime.get_int("content_dedupe_min_chars", 20))
        cross_channel_only = self.runtime.get_bool("content_dedupe_cross_channel_only", True)
        delete_duplicates = self.runtime.get_bool("content_dedupe_delete_duplicates", False)
        seen_keys: dict[str, dict[str, Any]] = {}
        for message in messages:
            verdict = self.content_filter.check(
                message.text or "",
                message.link_title or "",
                message.link_description or "",
            )
            if verdict.rule_ids:
                rule_ids.update(verdict.rule_ids)
            if verdict.action == "reject":
                rejected += 1
                continue
            item = self.repo.messages.prepare(
                msg_id=message.msg_id,
                posted_at=message.posted_at,
                text=message.text,
                html=message.html,
                media_type=message.media_type,
                media_url=message.media_url,
                thumb_url=message.thumb_url,
                duration_seconds=message.duration_seconds,
                link_url=message.link_url,
                link_title=message.link_title,
                link_description=message.link_description,
                link_image=message.link_image,
                views=message.views,
                forwards=message.forwards,
                replies=message.replies,
                reply_to_msg_id=message.reply_to_msg_id,
                forwarded_from=message.forwarded_from,
                is_pinned=message.is_pinned,
                hidden=verdict.action == "hide",
                edited_at=message.edited_at,
            )
            if dedupe_enabled and content_length(message.text) >= dedupe_min:
                key = str(item.get("dedupe_key") or "")
                duplicate = None
                if key:
                    prior = seen_keys.get(key)
                    if prior is not None and (not cross_channel_only or int(prior["channel_id"]) != channel_id):
                        duplicate = prior
                    if duplicate is None:
                        duplicate = self.repo.messages.find_duplicate(
                            key,
                            channel_id=channel_id,
                            msg_id=message.msg_id,
                            cross_channel_only=cross_channel_only,
                            min_chars=dedupe_min,
                        )
                if duplicate is not None:
                    if delete_duplicates:
                        rejected += 1
                        continue
                    item["hidden"] = 1
                    item["duplicate_of"] = duplicate.get("id")
                else:
                    if key:
                        seen_keys[key] = {"id": None, "channel_id": channel_id}
            prepared.append(item)
        result = self.repo.messages.upsert_many(channel_id, prepared)
        result["filtered"] = rejected
        result["rule_ids"] = rule_ids
        return result

    def _collect_candidates(self, parsed: ParsedChannel) -> set[str]:
        if not self.runtime.get_bool("discovery_enabled", True):
            return set()
        candidates: set[str] = set()
        for message in parsed.messages:
            blobs = (
                message.text,
                message.link_url,
                message.link_title,
                message.link_description,
                message.forwarded_from,
            )
            for blob in blobs:
                for name in self._extract_names(blob or ""):
                    if name.lower() != parsed.username.lower():
                        candidates.add(name)
        return candidates

    @staticmethod
    def _extract_names(text: str) -> set[str]:
        from ..utils import extract_usernames

        return set(extract_usernames(text or ""))

    def _record_discoveries(self, channel: dict[str, Any], names: set[str]) -> None:
        if not names or not self.runtime.get_bool("discovery_enabled", True):
            return
        names = set(list({name for name in names if name})[:900])
        if not names:
            return
        placeholders = ",".join("?" for _ in names)
        existing = {
            row["username"].lower()
            for row in self.repo.db.query(
                "SELECT username FROM channels WHERE username IN (" + placeholders + ")", list(names)
            )
        }
        unknown = [name for name in names if name.lower() not in existing]
        if unknown:
            self.repo.discoveries.record(
                unknown,
                source_channel_id=int(channel["id"]),
                source_username=channel["username"],
            )

    async def _auto_approve_discoveries(self) -> int:
        """Validate high-confidence discoveries and add them to the crawl queue.

        Newly added channels are public, have at least one message and match the
        configured subscriber threshold. Their next crawl can discover more
        channels, producing the recursive graph from the admin docs.
        """
        runtime = self.runtime
        if not runtime.get_bool("discovery_enabled", True):
            return 0
        if not runtime.get_bool("discovery_auto_approve", False):
            return 0
        daily_limit = max(0, runtime.get_int("discovery_daily_limit", 20))
        if daily_limit <= 0:
            return 0
        min_mentions = max(1, runtime.get_int("discovery_min_mentions", 3))
        min_subscribers = max(0, runtime.get_int("discovery_min_subscribers", 0))
        async with self._discovery_lock:
            now = int(time.time())
            day_start = now - (now % 86400)
            already = self.repo.channels.count_added_since(day_start, source="discovery")
            remaining = daily_limit - already
            if remaining <= 0:
                return 0
            candidates = self.repo.discoveries.candidates(
                min_seen=min_mentions,
                limit=min(remaining, 5),
            )
            added = 0
            for candidate in candidates:
                username = str(candidate.get("username") or "").strip()
                if not username:
                    continue
                existing = self.repo.channels.get_by_username(username)
                if existing:
                    self.repo.discoveries.set_status(username, "added", int(existing["id"]))
                    continue
                await self._throttle()
                try:
                    parsed = await self._fetch_parsed(username)
                except CrawlError as exc:
                    if exc.kind in {"private", "not_found"}:
                        self.repo.discoveries.set_status(username, "ignored")
                    logger.debug("Auto discovery skipped @%s: %s", username, exc)
                    continue
                except Exception:
                    logger.debug("Auto discovery validation failed for @%s", username, exc_info=True)
                    continue
                if not parsed.is_public or not parsed.messages:
                    continue
                if min_subscribers and int(parsed.subscribers or 0) < min_subscribers:
                    continue
                try:
                    channel, created = self.repo.channels.add(
                        username,
                        source="discovery",
                        next_crawl_at=int(time.time()),
                    )
                    self.repo.discoveries.set_status(username, "added", int(channel["id"]))
                    if created:
                        added += 1
                        logger.info(
                            "Auto-approved discovered channel @%s (mentions=%s, subscribers=%s)",
                            username,
                            candidate.get("seen_count"),
                            parsed.subscribers,
                        )
                except Exception:
                    logger.exception("Could not auto-approve discovered channel @%s", username)
                if added >= remaining:
                    break
            return added

    def _handle_failure(self, channel: dict[str, Any], exc: CrawlError, duration_ms: int) -> tuple[str, int, bool]:
        now = int(time.time())
        runtime = self.runtime
        interval = int(channel.get("interval_seconds") or runtime.get_int("crawl_interval_seconds", 900))
        error_count = int(channel.get("error_count") or 0) + 1
        threshold = max(1, runtime.get_int("crawl_auto_disable_after_errors", 20))
        max_backoff = runtime.get_int("crawl_max_backoff_seconds", 21600)
        kind = exc.kind
        if kind == "not_found":
            status = "notfound"
            next_crawl = now + 7 * 86400
            auto_disable = True
        elif kind == "private":
            status = "private"
            next_crawl = now + 7 * 86400
            auto_disable = True
        elif kind == "rate_limited":
            status = "error"
            next_crawl = compute_backoff(interval, max(error_count, 3), max_backoff=max_backoff, now=now)
            auto_disable = False
        else:
            status = "error"
            next_crawl = compute_backoff(interval, error_count, max_backoff=max_backoff, now=now)
            auto_disable = error_count >= threshold
        self.repo.channels.record_error(
            int(channel["id"]),
            now=now,
            error="%s: %s" % (kind, str(exc)),
            next_crawl_at=next_crawl,
            status=status,
            auto_disable=auto_disable,
        )
        return status, next_crawl, auto_disable
