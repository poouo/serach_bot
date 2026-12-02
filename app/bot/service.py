"""Telegram bot runtime.

BotService owns the python-telegram-bot Application lifecycle, the in-memory
pagination token cache, the per-user rate limiter and keyword-alert delivery
triggered by the crawler.  Handlers live in app.bot.handlers; this module keeps
the machinery that is easier to test and reason about in isolation.
"""

from __future__ import annotations

import asyncio
import html
import logging
import math
import re
import secrets
import time
from collections import OrderedDict, deque
from datetime import datetime
from typing import Any, Callable
from urllib.parse import quote

from telegram import LinkPreviewOptions, Update
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import Application

from ..utils import truncate
from .i18n import DEFAULT_DISPLAY_TZ, display_timezone, format_posted_date, normalize_lang, t

logger = logging.getLogger("tgsearch.bot")

MAX_ALERT_MESSAGES_PER_NOTIFY = 5
DEFAULT_PAGINATION_TTL = 1800
DEFAULT_PAGINATION_CAPACITY = 500
KEYWORD_SPLIT_RE = re.compile(r"[,，;；\n]+")

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


# --------------------------------------------------------------------- alerts


def split_keywords(keyword: str | None) -> list[str]:
    """Split a saved keyword into normalized, non-empty sub-keywords.

    Commas (ASCII or CJK), semicolons and newlines separate multiple keywords.
    Matching is case-insensitive, so keywords are lower-cased here.
    """
    parts = KEYWORD_SPLIT_RE.split(str(keyword or ""))
    return [part.strip().lower() for part in parts if part.strip()]


def message_matches_keywords(text: str | None, keywords: list[str] | tuple[str, ...] | None) -> bool:
    """Case-insensitive substring match of any keyword against message text."""
    haystack = (text or "").lower()
    if not haystack:
        return False
    for keyword in keywords or []:
        needle = str(keyword or "").strip().lower()
        if needle and needle in haystack:
            return True
    return False


def saved_search_matches(text: str | None, keyword: str | None) -> bool:
    """Match a message against a saved search entry (comma separated parts)."""
    return message_matches_keywords(text, split_keywords(keyword))


def message_url(username: str | None, msg_id: Any) -> str:
    """Build the public t.me link for a channel message."""
    name = str(username or "").strip().lstrip("@")
    if not name or msg_id in (None, ""):
        return ""
    try:
        return "https://t.me/" + quote(name) + "/" + str(int(msg_id))
    except (TypeError, ValueError):
        return ""


def format_alert_notification(
    lang: str,
    channel: dict[str, Any],
    messages: list[dict[str, Any]],
    *,
    extra: int = 0,
    display_tz: str = DEFAULT_DISPLAY_TZ,
) -> str:
    """Build the HTML alert message for one channel (max 5 entries)."""
    language = normalize_lang(lang)
    username = str(channel.get("username") or "").strip()
    title = str(channel.get("title") or username or "").strip()
    channel_label = html.escape(title, quote=False)
    if username:
        channel_label = (channel_label + " (@" + html.escape(username, quote=False) + ")").strip()
    lines: list[str] = [t(language, "alert_notification_title", channel=channel_label), ""]
    for index, message in enumerate(messages[:MAX_ALERT_MESSAGES_PER_NOTIFY], start=1):
        text = re.sub(r"\s+", " ", str(message.get("text") or "")).strip()
        snippet = html.escape(truncate(text, 120), quote=False)
        if not snippet:
            snippet = t(language, "no_text")
        date = format_posted_date(message.get("posted_at"), display_tz)
        header = "{}. {}".format(index, date) if date else "{}. ".format(index)
        link = message_url(username, message.get("msg_id"))
        if link:
            link_html = '<a href="' + html.escape(link, quote=True) + '">'
            link_html += t(language, "open_message") + "</a>"
            lines.append(header + "\n" + snippet + "\n" + link_html)
        else:
            lines.append(header + "\n" + snippet)
        lines.append("")
    if extra > 0:
        lines.append(t(language, "alert_notification_more", count=extra))
    return "\n".join(lines).strip()


# ------------------------------------------------------------- pagination cache


class PaginationCache:
    """TTL + capacity bounded map from short random tokens to search context.

    The token replaces the full query in callback_data so pagination buttons
    always stay below Telegram's 64-byte callback_data limit.
    """

    def __init__(
        self,
        *,
        ttl: int | float = DEFAULT_PAGINATION_TTL,
        max_entries: int = DEFAULT_PAGINATION_CAPACITY,
        token_bytes: int = 8,
    ) -> None:
        self.ttl = max(1.0, float(ttl))
        self.max_entries = max(1, int(max_entries))
        self.token_bytes = max(4, int(token_bytes))
        self._entries: "OrderedDict[str, tuple[float, dict[str, Any]]]" = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    def clear(self) -> None:
        self._entries.clear()

    def _now(self, now: float | int | None) -> float:
        return float(time.monotonic() if now is None else now)

    def _purge(self, now: float) -> None:
        expired = [token for token, (expires_at, _payload) in self._entries.items() if expires_at <= now]
        for token in expired:
            self._entries.pop(token, None)

    def new_token(self, now: float | int | None = None) -> str:
        """Generate a fresh unique token."""
        current = self._now(now)
        self._purge(current)
        for _ in range(8):
            token = secrets.token_urlsafe(self.token_bytes)
            if token not in self._entries:
                return token
        return secrets.token_urlsafe(self.token_bytes + 4)

    def put(
        self,
        query: str,
        *,
        page: int = 1,
        per_page: int = 5,
        hide_nsfw: bool = False,
        media: str = "",
        now: float | int | None = None,
    ) -> str:
        """Store a search context and return its token."""
        current = self._now(now)
        self._purge(current)
        token = self.new_token(current)
        payload = {
            "query": query,
            "page": max(1, int(page)),
            "per_page": max(1, int(per_page)),
            "hide_nsfw": bool(hide_nsfw),
            "media": str(media or ""),
        }
        self._entries[token] = (current + self.ttl, payload)
        self._entries.move_to_end(token)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
        return token

    def get(self, token: str | None, *, now: float | int | None = None) -> dict[str, Any] | None:
        """Look up the search context for a token, returning None when stale."""
        key = str(token or "")
        if not key:
            return None
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires_at, payload = entry
        if expires_at <= self._now(now):
            self._entries.pop(key, None)
            return None
        self._entries.move_to_end(key)
        return dict(payload)


# ---------------------------------------------------------------- rate limiter


class RateLimiter:
    """Per-user sliding-window limiter (in-process, no persistence)."""

    def __init__(self, *, window: float = 60.0) -> None:
        self.window = max(1.0, float(window))
        self._hits: dict[int, deque[float]] = {}

    def clear(self) -> None:
        self._hits.clear()

    def allow(
        self,
        user_id: int,
        limit: int,
        *,
        now: float | int | None = None,
    ) -> tuple[bool, int]:
        """Record a hit and return (allowed, retry_after_seconds)."""
        try:
            key = int(user_id)
        except (TypeError, ValueError):
            return True, 0
        limit = int(limit)
        if limit <= 0:
            return True, 0
        current = float(time.monotonic() if now is None else now)
        cutoff = current - self.window
        hits = self._hits.get(key)
        if hits is None:
            hits = deque()
            self._hits[key] = hits
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= limit:
            retry_after = int(math.ceil(hits[0] + self.window - current))
            return False, max(1, retry_after)
        hits.append(current)
        return True, 0


# -------------------------------------------------------------------- service


class BotService:
    """Owns the Telegram bot application and the bot-side runtime state."""

    def __init__(self, settings, db, repo, runtime, search_service) -> None:
        self.settings = settings
        self.db = db
        self.repo = repo
        self.runtime = runtime
        self.search_service = search_service
        self.pagination = PaginationCache()
        self.limiter = RateLimiter()
        self._app: Application | None = None
        self._running = False
        self._webhook_mode = False
        self._username = str(
            runtime.get("bot_username") or getattr(settings, "bot_username", "") or ""
        ).lstrip("@")
        self._started_at = 0.0
        self._last_error = ""
        self._alert_counts: dict[tuple[int, str], int] = {}
        self._update_lock = asyncio.Lock()

    # ------------------------------------------------------------ properties

    @property
    def application(self) -> Application | None:
        return self._app

    @property
    def running(self) -> bool:
        return self._running

    @property
    def username(self) -> str:
        return self._username

    @property
    def token(self) -> str:
        """Bot token from the runtime settings table (DB overrides env)."""
        return str(self.runtime.get("bot_token") or "").strip()

    @property
    def token_configured(self) -> bool:
        return bool(self.token)

    @property
    def enabled_setting(self) -> bool:
        return bool(
            self.runtime.get_bool("bot_enabled", bool(getattr(self.settings, "bot_enabled", True)))
        )

    @property
    def enabled(self) -> bool:
        return bool(self.enabled_setting and self.token)

    @property
    def webhook_url(self) -> str:
        return str(self.runtime.get("bot_webhook_url") or "").strip()

    @property
    def webhook_secret(self) -> str:
        return str(self.runtime.get("bot_webhook_secret") or "").strip()

    def status(self) -> dict[str, Any]:
        """Small status dict for the web admin panel (never includes secrets)."""
        if not self._running:
            mode = "disabled"
        elif self._webhook_mode:
            mode = "webhook"
        else:
            mode = "polling"
        return {
            "configured": self.token_configured,
            "enabled": self.enabled_setting,
            "running": self._running,
            "username": self._username,
            "mode": mode,
            "webhook_url": self.webhook_url,
            "webhook_configured": bool(self.webhook_url),
            "webhook_secret_configured": bool(self.webhook_secret),
            "started_at": int(self._started_at) if self._started_at else 0,
            "last_error": self._last_error,
            "pagination_entries": len(self.pagination),
        }

    # ------------------------------------------------------------- lifecycle

    def _build_application(self) -> Application:
        from .handlers import register_handlers

        token = self.token
        if not token:
            raise RuntimeError("Telegram bot token is not configured")
        application = Application.builder().token(token).build()
        register_handlers(application, self)
        return application

    async def reload(self) -> dict[str, Any]:
        """Stop the current bot, re-read DB settings and start again."""
        await self.stop()
        self._last_error = ""
        self._username = str(
            self.runtime.get("bot_username") or getattr(self.settings, "bot_username", "") or ""
        ).lstrip("@")
        await self.start()
        return self.status()

    async def start(self) -> None:
        """Build and start the PTB Application; no-op without a configured token."""
        self._last_error = ""
        self._username = str(
            self.runtime.get("bot_username") or getattr(self.settings, "bot_username", "") or ""
        ).lstrip("@")
        if self._running:
            return
        if not self.enabled:
            logger.info("Telegram bot disabled: token is empty or BOT_ENABLED=0")
            return
        try:
            application = self._build_application()
        except Exception as exc:
            logger.warning("Telegram bot configuration invalid: %s", exc)
            self._last_error = str(exc) or "invalid bot token"
            return
        self._app = application
        try:
            await application.initialize()
            await application.start()
        except Exception:
            logger.exception("Telegram bot application failed to start")
            self._last_error = "application start failed"
            self._app = None
            await self._stop_application(application)
            return
        # PTB 22.8 Application.initialize() already validates the token via get_me
        # and caches the bot profile, so no extra network round-trip is needed here.
        try:
            bot_user = application.bot.bot
            if bot_user is not None and bot_user.username:
                self._username = bot_user.username
        except Exception:
            logger.debug("Could not read the cached Telegram bot profile", exc_info=True)
        webhook_url = self.webhook_url
        if webhook_url:
            secret = self.webhook_secret or None
            try:
                await application.bot.set_webhook(
                    url=webhook_url,
                    secret_token=secret,
                    allowed_updates=Update.ALL_TYPES,
                    drop_pending_updates=True,
                )
            except Exception as exc:
                logger.warning(
                    "Could not register webhook %s (%s); falling back to polling", webhook_url, exc
                )
            else:
                self._webhook_mode = True
                self._running = True
                self._started_at = time.time()
                logger.info("Telegram bot started in webhook mode: %s", webhook_url)
                return
        await self._start_polling(application)

    async def _start_polling(self, application: Application) -> None:
        # Telegram refuses getUpdates while a webhook is still registered. This
        # also makes switching webhook -> long polling reliable.
        try:
            await application.bot.delete_webhook(drop_pending_updates=False)
        except Exception:
            logger.debug("Could not clear an existing Telegram webhook before polling", exc_info=True)
        if application.updater is None:
            logger.error("Telegram bot cannot poll: application has no updater")
            self._last_error = "updater unavailable"
            self._app = None
            await self._stop_application(application)
            return
        try:
            await application.updater.start_polling(
                drop_pending_updates=True,
                allowed_updates=Update.ALL_TYPES,
            )
        except Exception:
            logger.exception("Telegram bot failed to start polling")
            self._last_error = "polling start failed"
            self._app = None
            await self._stop_application(application)
            return
        self._webhook_mode = False
        self._running = True
        self._started_at = time.time()
        logger.info("Telegram bot started in polling mode as @%s", self._username or "?")

    async def _stop_application(self, application: Application) -> None:
        updater = getattr(application, "updater", None)
        if updater is not None and updater.running:
            try:
                await updater.stop()
            except Exception:
                logger.debug("Failed to stop the Telegram updater", exc_info=True)
        try:
            if application.running:
                await application.stop()
        except Exception:
            logger.debug("Failed to stop the Telegram application", exc_info=True)
        try:
            await application.shutdown()
        except Exception:
            logger.debug("Failed to shut down the Telegram application", exc_info=True)

    async def stop(self) -> None:
        """Stop polling/webhook and shut the application down gracefully."""
        application = self._app
        self._app = None
        was_webhook = self._webhook_mode
        self._webhook_mode = False
        self._running = False
        self._started_at = 0.0
        self._alert_counts.clear()
        if application is None:
            return
        if was_webhook:
            try:
                await application.bot.delete_webhook(drop_pending_updates=False)
            except Exception:
                logger.debug("Failed to delete the Telegram webhook during shutdown", exc_info=True)
        await self._stop_application(application)
        logger.info("Telegram bot stopped")

    async def feed_update(self, payload: dict) -> None:
        """Process one webhook update (used by the web layer in webhook mode)."""
        if not isinstance(payload, dict):
            raise ValueError("Telegram webhook payload must be an object")
        application = self._app
        if application is None:
            raise RuntimeError("Telegram bot is not initialized")
        update = Update.de_json(payload, application.bot)
        if update is None:
            raise ValueError("Invalid Telegram update payload")
        # Telegram may deliver overlapping webhook requests; serialize them so
        # per-user state (settings, pagination tokens) stays consistent.
        async with self._update_lock:
            await application.process_update(update)

    # ----------------------------------------------------------- data helpers

    async def call(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run a blocking repository/database function in a worker thread."""
        return await asyncio.to_thread(func, *args, **kwargs)

    async def ensure_user_from(self, tg_user) -> dict[str, Any] | None:
        """Upsert the Telegram user and return the row, or None when blocked."""
        telegram_id = getattr(tg_user, "id", None) if tg_user is not None else None
        if not telegram_id:
            return None
        try:
            user = await asyncio.to_thread(
                self.repo.users.touch,
                int(telegram_id),
                getattr(tg_user, "username", "") or "",
                getattr(tg_user, "first_name", "") or "",
            )
        except Exception:
            logger.exception("Failed to register Telegram user %s", telegram_id)
            return None
        if not user:
            return None
        if user.get("is_blocked"):
            return None
        return user

    async def ensure_user(self, update: Update) -> dict[str, Any] | None:
        """Upsert the user behind an update, ignoring blocked users."""
        return await self.ensure_user_from(getattr(update, "effective_user", None))

    async def get_user_from(self, tg_user) -> dict[str, Any] | None:
        """Read-only user lookup (used by inline queries to avoid per-keystroke writes)."""
        telegram_id = getattr(tg_user, "id", None) if tg_user is not None else None
        if not telegram_id:
            return None
        try:
            user = await asyncio.to_thread(self.repo.users.get, int(telegram_id))
        except Exception:
            logger.exception("Failed to load Telegram user %s", telegram_id)
            return None
        if user is None:
            return await self.ensure_user_from(tg_user)
        if user.get("is_blocked"):
            return None
        return user

    async def search(
        self,
        query: str,
        *,
        page: int = 1,
        per_page: int = 5,
        hide_nsfw: bool = False,
        media: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Run SearchService.search in a worker thread (source='bot')."""
        return await asyncio.to_thread(
            self.search_service.search,
            query,
            page=page,
            per_page=per_page,
            media=media,
            source="bot",
            user_id=user_id,
            hide_nsfw=hide_nsfw,
        )

    def limit_requests(self, user_id: int) -> tuple[bool, int]:
        """Apply the runtime-configured per-user rate limit."""
        limit = self.runtime.get_int("bot_rate_limit_per_minute", 15)
        return self.limiter.allow(int(user_id), limit)

    # -------------------------------------------------------- keyword alerts

    def _alert_day_key(self) -> str:
        display_tz = display_timezone(str(getattr(self.settings, "display_tz", "") or DEFAULT_DISPLAY_TZ))
        return datetime.now(display_tz).strftime("%Y-%m-%d")

    def _prune_alert_counts(self, today: str) -> None:
        for key in [key for key in self._alert_counts if key[1] != today]:
            self._alert_counts.pop(key, None)

    async def notify_new_messages(self, channel: dict, messages: list[dict]) -> int:
        """Deliver keyword alerts for freshly crawled messages.

        Never raises: alert delivery must not break the crawler.  Returns the
        number of alerts that were sent.
        """
        try:
            return await self._notify_new_messages(channel, messages)
        except Exception:
            logger.exception("Keyword alert delivery failed for channel %s", channel.get("username"))
            return 0

    async def _notify_new_messages(self, channel: dict, messages: list[dict]) -> int:
        if not messages or self._app is None or not self._running:
            return 0
        if not self.runtime.get_bool("bot_alerts_enabled", True):
            return 0
        try:
            subscriptions = await asyncio.to_thread(self.repo.saved_searches.all_enabled)
        except Exception:
            logger.exception("Could not load keyword subscriptions")
            return 0
        if not subscriptions:
            return 0
        grouped: dict[int, dict[str, Any]] = {}
        for subscription in subscriptions:
            keywords = split_keywords(subscription.get("keyword") or "")
            if not keywords:
                continue
            matched = [
                message
                for message in messages
                if message_matches_keywords(message.get("text") or "", keywords)
            ]
            if not matched:
                continue
            try:
                user_id = int(subscription["user_id"])
            except (KeyError, TypeError, ValueError):
                continue
            bucket = grouped.setdefault(user_id, {"messages": [], "search_ids": []})
            try:
                bucket["search_ids"].append(int(subscription["id"]))
            except (KeyError, TypeError, ValueError):
                pass
            seen = {int(message.get("msg_id") or 0) for message in bucket["messages"]}
            for message in matched:
                try:
                    message_id = int(message.get("msg_id") or 0)
                except (TypeError, ValueError):
                    message_id = 0
                if message_id and message_id not in seen:
                    bucket["messages"].append(message)
                    seen.add(message_id)
        if not grouped:
            return 0
        max_per_day = max(1, self.runtime.get_int("bot_alert_max_per_day", 20))
        day_key = self._alert_day_key()
        display_tz = str(getattr(self.settings, "display_tz", "") or DEFAULT_DISPLAY_TZ)
        sent = 0
        touched_ids: list[int] = []
        for user_id, bucket in grouped.items():
            try:
                user = await asyncio.to_thread(self.repo.users.get, user_id)
            except Exception:
                logger.exception("Could not load alert subscriber %s", user_id)
                continue
            if not user or user.get("is_blocked"):
                continue
            used = self._alert_counts.get((user_id, day_key), 0)
            if used >= max_per_day:
                logger.debug("Daily alert limit reached for user %s", user_id)
                continue
            lang = normalize_lang(user.get("language"))
            extra = max(0, len(bucket["messages"]) - MAX_ALERT_MESSAGES_PER_NOTIFY)
            text = format_alert_notification(
                lang,
                channel,
                bucket["messages"],
                extra=extra,
                display_tz=display_tz,
            )
            try:
                await self._app.bot.send_message(
                    chat_id=user_id,
                    text=text,
                    parse_mode="HTML",
                    link_preview_options=NO_PREVIEW,
                )
            except Forbidden:
                logger.info("Alert subscriber %s blocked the bot; marking as blocked", user_id)
                try:
                    await asyncio.to_thread(self.repo.users.set_blocked, user_id, True)
                except Exception:
                    logger.debug("Could not mark user %s as blocked", user_id, exc_info=True)
                continue
            except RetryAfter as exc:
                logger.warning("Telegram rate limited alert delivery: %s", exc)
                continue
            except TelegramError as exc:
                logger.warning("Could not deliver alert to %s: %s", user_id, exc)
                continue
            self._alert_counts[(user_id, day_key)] = used + 1
            sent += 1
            touched_ids.extend(bucket["search_ids"])
        for search_id in touched_ids:
            try:
                await asyncio.to_thread(self.repo.saved_searches.touch_notified, search_id)
            except Exception:
                logger.debug("Could not update last_notified_at for %s", search_id, exc_info=True)
        if len(self._alert_counts) > 5000:
            self._prune_alert_counts(day_key)
        return sent
