"""Telegram update handlers: commands, private text search, inline mode and callbacks.

Search / database work always runs in a worker thread through BotService.call
or BotService.search so the event loop is never blocked.  Every user-supplied
string that ends up in an HTML message is escaped with html.escape.
"""

from __future__ import annotations

import asyncio
import functools
import html
import logging
import re
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import quote, unquote

from telegram import (
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    LinkPreviewOptions,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

from ..search import plain_snippet
from ..search_guard import BlockedSearchError
from ..utils import format_count, truncate
from . import keyboards
from .i18n import format_posted_date, normalize_lang, t

if TYPE_CHECKING:
    from .service import BotService

logger = logging.getLogger("tgsearch.bot")

MAX_MESSAGE_LENGTH = 3900
MAX_SEARCH_ENTRY_SNIPPET = 180
COMPACT_SNIPPET_LENGTH = 220

MEDIA_ICONS = {
    "photo": "🖼",
    "video": "🎬",
    "document": "📄",
    "audio": "🎧",
    "voice": "🎙",
    "poll": "📊",
    "link": "🔗",
    "sticker": "🧩",
    "location": "📍",
    "contact": "👤",
}
MAX_SAVED_ALERTS = 10
INLINE_PAGE_SIZE = 20
MAX_INLINE_RESULTS = 20
MAX_INLINE_PAGE = 100
MAX_INLINE_TITLE_LENGTH = 90
MAX_INLINE_DESCRIPTION_LENGTH = 170

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
WHITESPACE_RE = re.compile(r"\s+")


# --------------------------------------------------------------- small helpers


def _lang(user: dict[str, Any] | None) -> str:
    return normalize_lang((user or {}).get("language"))


def _escape(value: Any, *, quote: bool = False) -> str:
    return html.escape("" if value is None else str(value), quote=quote)


def parse_offset(value: Any) -> int:
    """Parse an inline-query offset into a non-negative integer (0 on error)."""
    if value is None:
        return 0
    text = str(value).strip()
    if not text:
        return 0
    try:
        offset = int(text, 10)
    except (TypeError, ValueError):
        return 0
    return offset if offset >= 0 else 0


def parse_page(value: Any) -> int:
    """Parse a pagination callback page number into an integer >= 1."""
    try:
        page = int(str(value).strip(), 10)
    except (TypeError, ValueError):
        return 1
    return page if page >= 1 else 1


def build_browser_url(base_url: str | None, query: str | None) -> str:
    """Build the web search URL for the search result keyboard (optional)."""
    base = str(base_url or "").strip().rstrip("/")
    text = str(query or "").strip()
    if not base or not text:
        return ""
    if not (base.lower().startswith("http://") or base.lower().startswith("https://")):
        return ""
    return base + "/search?q=" + quote(text, safe="")


def _per_page(user: dict[str, Any] | None) -> int:
    try:
        value = int((user or {}).get("results_per_page") or 5)
    except (TypeError, ValueError):
        value = 5
    return max(1, min(10, value))


def _telegram_snippet(value: Any) -> str:
    """Convert web-search <mark> highlights to a tag Telegram HTML accepts.

    Telegram's HTML parse mode supports <b>, <i>, <u>, <s>, <code>, links and
    spoilers, but not <mark>. Search snippets are generated for the Web UI with
    <mark>; sending them to Telegram unchanged makes the Bot API reject the
    whole message with "can't parse entities".
    """
    return str(value or "").replace("<mark>", "<b>").replace("</mark>", "</b>")


def _compact_snippet(value: Any, max_chars: int = COMPACT_SNIPPET_LENGTH) -> str:
    """Trim a snippet to a small visible length without breaking Telegram HTML."""
    text = _telegram_snippet(value)
    if not text:
        return ""
    tokens = re.split(r"(<[^>]+>|&[a-zA-Z#0-9]+;)", text)
    output: list[str] = []
    visible = 0
    open_bold = 0
    truncated = False
    for token in tokens:
        if not token:
            continue
        if token.startswith("<"):
            output.append(token)
            if token == "<b>":
                open_bold += 1
            elif token == "</b>":
                open_bold = max(0, open_bold - 1)
            continue
        if token.startswith("&") and token.endswith(";"):
            if visible >= max_chars:
                truncated = True
                break
            output.append(token)
            visible += 1
            continue
        remaining = max_chars - visible
        if len(token) > remaining:
            output.append(token[:remaining])
            visible = max_chars
            truncated = True
            break
        output.append(token)
        visible += len(token)
    if truncated:
        output.append("…")
        output.extend("</b>" for _ in range(open_bold))
    return "".join(output)


def _format_duration(seconds: Any) -> str:
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        return ""
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, secs)
    return "%d:%02d" % (minutes, secs)


def _media_meta(item: dict[str, Any]) -> str:
    media = str(item.get("media_type") or "").lower()
    parts: list[str] = []
    icon = MEDIA_ICONS.get(media)
    if icon:
        parts.append(icon)
    duration = _format_duration(item.get("duration_seconds"))
    if duration:
        parts.append(duration)
    return " ".join(parts)


def _message_text_content(lang: str, item: dict[str, Any], display_tz: str) -> str:
    title = _escape(item.get("channel_title") or item.get("channel_username") or "")
    date = format_posted_date(item.get("posted_at"), display_tz)
    header = "<b>" + title + "</b>" if title else ""
    if date:
        header = (header + " · " + date).strip(" ·")
    body = _telegram_snippet(item.get("snippet_html"))
    if not body:
        raw = WHITESPACE_RE.sub(" ", str(item.get("text") or "")).strip()
        body = _escape(truncate(raw, MAX_SEARCH_ENTRY_SNIPPET)) if raw else t(lang, "no_text")
    content = header + "\n\n" + body
    url = str(item.get("url") or "")
    if url:
        content += '\n\n<a href="' + _escape(url, quote=True) + '">' + t(lang, "open_message") + "</a>"
    return content


def format_search_message(
    lang: str,
    result: dict[str, Any],
    *,
    display_tz: str = "Asia/Shanghai",
) -> str:
    """Render a compact SearchService result dict as safe Telegram HTML."""
    language = normalize_lang(lang)
    query = _escape(result.get("query") or "")
    items = list(result.get("items") or [])
    if not items:
        return t(language, "search_no_results", query=query)
    total = int(result.get("total") or 0)
    page = max(1, int(result.get("page") or 1))
    pages = max(1, int(result.get("pages") or 1))
    header = t(language, "search_header", query=query, total=total, page=page, pages=pages)
    entries: list[str] = []
    for index, item in enumerate(items, start=1):
        username = str(item.get("channel_username") or "").strip()
        title = str(item.get("channel_title") or "").strip()
        date = format_posted_date(item.get("posted_at"), display_tz)
        if len(date) == 10:
            date = date[5:]
        media_meta = _media_meta(item)
        url = str(item.get("url") or "")
        channel_label = ("@" + username) if username else title
        channel_html = _escape(channel_label)
        if url:
            prefix = str(index) + '. <a href="' + _escape(url, quote=True) + '">' + channel_html + "</a>"
        else:
            prefix = str(index) + ". " + channel_html
        meta_parts = [part for part in (date, media_meta) if part]
        try:
            views = int(item.get("views") or 0)
        except (TypeError, ValueError):
            views = 0
        if views > 0:
            meta_parts.append("👁 " + format_count(views))
        if meta_parts:
            prefix += " · " + " · ".join(meta_parts)
        snippet = _compact_snippet(item.get("snippet_html"))
        if not snippet:
            raw = WHITESPACE_RE.sub(" ", str(item.get("text") or "")).strip()
            snippet = _escape(truncate(raw, COMPACT_SNIPPET_LENGTH)) if raw else t(language, "no_text")
        if url:
            # Make the whole snippet tappable: Telegram supports nested HTML
            # entities, so highlights inside the link remain bold.
            snippet = '<a href="' + _escape(url, quote=True) + '">' + snippet + "</a>"
        entries.append(prefix + "\n" + snippet)
    body = header + "\n\n" + "\n\n".join(entries)
    if len(body) <= MAX_MESSAGE_LENGTH:
        return body
    notice = t(language, "truncated")
    while entries and len(body) > MAX_MESSAGE_LENGTH:
        entries.pop()
        body = header + "\n\n" + "\n\n".join(entries) + "\n\n" + notice
    return body


def build_inline_results(
    lang: str,
    result: dict[str, Any],
    *,
    display_tz: str = "Asia/Shanghai",
) -> list[InlineQueryResultArticle]:
    """Build up to 20 InlineQueryResultArticle entries from a search result."""
    language = normalize_lang(lang)
    parsed = result.get("parsed")
    terms = list(getattr(parsed, "highlight_terms", None) or [])
    items = list(result.get("items") or [])[:MAX_INLINE_RESULTS]
    articles: list[InlineQueryResultArticle] = []
    for index, item in enumerate(items):
        channel_name = str(item.get("channel_title") or item.get("channel_username") or "").strip()
        if not channel_name:
            channel_name = "Telegram"
        date = format_posted_date(item.get("posted_at"), display_tz)
        title = channel_name + (" · " + date if date else "")
        title = truncate(title, MAX_INLINE_TITLE_LENGTH)
        description = plain_snippet(str(item.get("text") or ""), terms, 120).strip()
        if not description:
            description = t(language, "no_text")
        description = truncate(WHITESPACE_RE.sub(" ", description), MAX_INLINE_DESCRIPTION_LENGTH)
        url = str(item.get("url") or "")
        thumb = str(item.get("thumb_url") or "").strip()
        if not thumb.lower().startswith(("http://", "https://")):
            thumb = ""
        result_id = str(item.get("id") or "")
        if not result_id:
            result_id = "{}-{}-{}".format(item.get("channel_id") or "c", item.get("msg_id") or "m", index)
        articles.append(
            InlineQueryResultArticle(
                id=result_id,
                title=title,
                description=description,
                url=url or None,
                thumbnail_url=thumb or None,
                input_message_content=InputTextMessageContent(
                    message_text=_message_text_content(language, item, display_tz),
                    parse_mode=ParseMode.HTML,
                    link_preview_options=NO_PREVIEW,
                ),
            )
        )
    return articles


# ------------------------------------------------------------- reply utilities


async def _reply(
    update: Update,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    message = update.effective_message
    if message is None or not text:
        return
    await message.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=reply_markup,
        link_preview_options=NO_PREVIEW,
    )


async def _answer(query, text: str | None = None, *, show_alert: bool = False) -> None:
    if query is None:
        return
    try:
        await query.answer(text=text, show_alert=show_alert)
    except TelegramError as exc:
        logger.debug("Could not answer callback query: %s", exc)


async def _edit_callback(query, text: str, reply_markup: InlineKeyboardMarkup | None) -> bool:
    if query is None or query.message is None:
        return False
    try:
        await query.edit_message_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            link_preview_options=NO_PREVIEW,
        )
        return True
    except BadRequest as exc:
        reason = str(exc).lower()
        if "not modified" in reason:
            return True
        logger.info("Could not edit callback message: %s", exc)
        return False
    except TelegramError as exc:
        logger.info("Could not edit callback message: %s", exc)
        return False


async def _answer_inline(inline, results: list[Any], *, cache_time: int = 30, next_offset: str = "") -> None:
    try:
        await inline.answer(
            results=list(results),
            cache_time=cache_time,
            is_personal=True,
            next_offset=next_offset,
        )
    except TelegramError as exc:
        logger.debug("Could not answer inline query: %s", exc)


# --------------------------------------------------------------- search flow

NotifyCallback = Callable[..., Awaitable[None]]


async def _run_search(
    bot: "BotService",
    user: dict[str, Any],
    query: str,
    page: int,
    *,
    notify: NotifyCallback,
    media: str = "",
) -> tuple[str, InlineKeyboardMarkup] | None:
    lang = _lang(user)
    query = str(query or "").strip()
    if not query:
        await notify("search_empty_query")
        return None
    max_length = bot.runtime.get_int("max_search_query_length", 128)
    if max_length > 0 and len(query) > max_length:
        await notify("search_too_long", max_length=max_length)
        return None
    telegram_id = int(user.get("telegram_id") or 0)
    allowed, retry_after = bot.limit_requests(telegram_id)
    if not allowed:
        await notify("rate_limited", seconds=retry_after)
        return None
    per_page = _per_page(user)
    hide_nsfw = bool(user.get("hide_nsfw"))
    try:
        result = await bot.search(
            query,
            page=page,
            per_page=per_page,
            hide_nsfw=hide_nsfw,
            media=media or None,
            user_id=telegram_id or None,
        )
    except BlockedSearchError:
        await notify("search_blocked")
        return None
    except Exception:
        logger.exception("Search failed for Telegram user %s", telegram_id)
        await notify("search_failed")
        return None
    try:
        await bot.call(bot.repo.users.increment_search, telegram_id)
    except Exception:
        logger.debug("Could not increment search_count", exc_info=True)
    pages = max(1, int(result.get("pages") or 1))
    current_page = max(1, int(result.get("page") or page))
    total = int(result.get("total") or 0)
    if current_page > pages and total > 0:
        # A stale page button after the index shrank: fall back to the last page.
        current_page = pages
        try:
            result = await bot.search(
                query,
                page=current_page,
                per_page=per_page,
                hide_nsfw=hide_nsfw,
                media=media or None,
                user_id=telegram_id or None,
            )
        except Exception:
            logger.exception("Search retry failed for Telegram user %s", telegram_id)
            await notify("search_failed")
            return None
        result["page"] = current_page
        pages = max(1, int(result.get("pages") or 1))
    token = bot.pagination.put(
        query,
        page=current_page,
        per_page=per_page,
        hide_nsfw=hide_nsfw,
        media=media,
    )
    text = format_search_message(lang, result, display_tz=bot.settings.display_tz)
    browser_url = build_browser_url(getattr(bot.settings, "base_url", ""), query)
    markup = keyboards.search_keyboard(lang, token, current_page, pages, browser_url or None, media)
    return text, markup


async def _search_command(
    bot: "BotService",
    update: Update,
    user: dict[str, Any],
    query: str,
    page: int = 1,
    media: str = "",
) -> None:
    lang = _lang(user)

    async def notify(key: str, **kwargs: Any) -> None:
        await _reply(update, t(lang, key, **kwargs))

    payload = await _run_search(bot, user, query, page, notify=notify, media=media)
    if payload is None:
        return
    text, markup = payload
    await _reply(update, text, reply_markup=markup)


async def _search_callback(
    bot: "BotService",
    update: Update,
    user: dict[str, Any],
    query: str,
    page: int,
    media: str = "",
) -> None:
    lang = _lang(user)
    query_obj = update.callback_query
    answered = False

    async def notify(key: str, **kwargs: Any) -> None:
        nonlocal answered
        answered = True
        await _answer(query_obj, t(lang, key, **kwargs), show_alert=True)

    payload = await _run_search(bot, user, query, page, notify=notify, media=media)
    if payload is None:
        if not answered:
            await _answer(query_obj)
        return
    text, markup = payload
    if await _edit_callback(query_obj, text, markup):
        await _answer(query_obj)
    else:
        await _answer(query_obj, t(lang, "expired"), show_alert=True)


# ------------------------------------------------------------------- commands


async def _on_start(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    lang = _lang(user)
    args = list(getattr(context, "args", []) or [])
    payload = str(args[0]).strip() if args else ""
    if payload.lower().startswith("search_"):
        deep_link_query = unquote(payload[len("search_"):]).strip()
        if deep_link_query:
            await _search_command(bot, update, user, deep_link_query)
        else:
            await _reply(update, t(lang, "search_usage"))
        return
    username = ("@" + bot.username) if bot.username else t(lang, "not_configured")
    text = t(
        lang,
        "start",
        app_name=_escape(getattr(bot.settings, "app_name", "TG Search")),
        username=_escape(username),
    )
    await _reply(update, text)


async def _on_help(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    await _reply(update, t(_lang(user), "help"))


async def _on_search_command(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    lang = _lang(user)
    query = " ".join(str(part) for part in (getattr(context, "args", []) or [])).strip()
    if not query:
        await _reply(update, t(lang, "search_usage"))
        return
    await _search_command(bot, update, user, query)


async def _on_channels(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    lang = _lang(user)
    try:
        rows = await bot.call(bot.repo.channels.top, 10)
    except Exception:
        logger.exception("Could not load channel list")
        rows = []
    if not rows:
        await _reply(update, t(lang, "channels_empty"))
        return
    lines = [t(lang, "channels_title"), ""]
    for index, row in enumerate(rows, start=1):
        title = _escape(row.get("title") or row.get("username") or "")
        username = _escape(str(row.get("username") or ""))
        count = format_count(row.get("message_count") or 0)
        lines.append(
            t(lang, "channels_line", index=index, title=title, username=username, count=count)
        )
    await _reply(update, "\n".join(lines))


async def _on_stats(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    lang = _lang(user)
    try:
        data = await bot.call(bot.repo.dashboard)
    except Exception:
        logger.exception("Could not load dashboard statistics")
        await _reply(update, t(lang, "stats_failed"))
        return
    channels = data.get("channels") or {}
    crawl = data.get("crawl") or {}
    text = t(lang, "stats_title") + "\n\n" + t(
        lang,
        "stats_body",
        channels=format_count(channels.get("total")),
        enabled=format_count(channels.get("enabled")),
        messages=format_count(data.get("messages")),
        users=format_count(data.get("users")),
        searches=format_count(data.get("search_today")),
        crawl_ok=format_count(crawl.get("ok")),
        crawl_error=format_count(crawl.get("error")),
    )
    await _reply(update, text)


def _settings_text(bot: "BotService", user: dict[str, Any]) -> str:
    lang = _lang(user)
    try:
        per_page = int(user.get("results_per_page") or 5)
    except (TypeError, ValueError):
        per_page = 5
    language_label = t(lang, "language_" + lang)
    nsfw = t(lang, "on") if bool(user.get("hide_nsfw")) else t(lang, "off")
    return t(lang, "settings_title") + "\n\n" + t(
        lang,
        "settings_body",
        language=language_label,
        per_page=per_page,
        nsfw=nsfw,
    )


async def _on_settings(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    lang = _lang(user)
    await _reply(
        update,
        _settings_text(bot, user),
        reply_markup=keyboards.settings_keyboard(lang, user),
    )


def _alerts_text(user: dict[str, Any], alerts: list[dict[str, Any]]) -> str:
    lang = _lang(user)
    title = t(lang, "alerts_title", count=len(alerts), max_count=MAX_SAVED_ALERTS)
    if not alerts:
        return title + "\n\n" + t(lang, "alerts_empty")
    lines = [title, ""]
    for alert in alerts:
        lines.append("• " + _escape(alert.get("keyword") or ""))
    lines.append("")
    lines.append(t(lang, "alerts_hint"))
    return "\n".join(lines)


async def _on_alerts(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    lang = _lang(user)
    telegram_id = int(user.get("telegram_id") or 0)
    try:
        alerts = await bot.call(bot.repo.saved_searches.list_for_user, telegram_id)
    except Exception:
        logger.exception("Could not load saved searches for %s", telegram_id)
        await _reply(update, t(lang, "error_generic"))
        return
    await _reply(
        update,
        _alerts_text(user, alerts),
        reply_markup=keyboards.alerts_keyboard(lang, alerts),
    )


async def _on_alert(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    lang = _lang(user)
    keyword = " ".join(str(part) for part in (getattr(context, "args", []) or [])).strip()
    if not keyword:
        await _reply(update, t(lang, "alert_usage"))
        return
    telegram_id = int(user.get("telegram_id") or 0)
    try:
        ok, reason = await bot.call(bot.repo.saved_searches.add, telegram_id, keyword)
    except Exception:
        logger.exception("Could not add alert for %s", telegram_id)
        await _reply(update, t(lang, "error_generic"))
        return
    if ok:
        limit = bot.runtime.get_int("bot_alert_max_per_day", 20)
        text = t(lang, "alert_added", keyword=_escape(keyword), limit=limit)
    elif reason == "limit":
        text = t(lang, "alert_limit")
    elif reason == "too_long":
        text = t(lang, "alert_too_long", max_length=100)
    elif reason == "exists":
        text = t(lang, "alert_exists")
    else:
        text = t(lang, "error_generic")
    await _reply(update, text)


async def _on_delalert(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    lang = _lang(user)
    keyword = " ".join(str(part) for part in (getattr(context, "args", []) or [])).strip()
    if not keyword:
        await _reply(update, t(lang, "alert_del_usage"))
        return
    telegram_id = int(user.get("telegram_id") or 0)
    try:
        removed = await bot.call(bot.repo.saved_searches.remove, telegram_id, keyword)
    except Exception:
        logger.exception("Could not remove alert for %s", telegram_id)
        await _reply(update, t(lang, "error_generic"))
        return
    if removed:
        await _reply(update, t(lang, "alert_removed", keyword=_escape(keyword)))
    else:
        await _reply(update, t(lang, "alert_not_found", keyword=_escape(keyword)))


async def _on_about(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    lang = _lang(user)
    base_url = str(getattr(bot.settings, "base_url", "") or "").strip()
    if not base_url:
        base_url = t(lang, "not_configured")
    username = ("@" + bot.username) if bot.username else t(lang, "not_configured")
    text = t(
        lang,
        "about",
        app_name=_escape(getattr(bot.settings, "app_name", "TG Search")),
        base_url=_escape(base_url),
        username=_escape(username),
    )
    await _reply(update, text)


async def _on_private_text(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    message = update.effective_message
    text = str(getattr(message, "text", "") or "").strip()
    if not text:
        return
    await _search_command(bot, update, user, text)


async def _on_unknown_command(bot: "BotService", update: Update, context) -> None:
    user = await bot.ensure_user(update)
    if user is None:
        return
    await _reply(update, t(_lang(user), "unknown_command"))


# ------------------------------------------------------------------ inline mode


async def _on_inline_query(bot: "BotService", update: Update, context) -> None:
    inline = update.inline_query
    if inline is None:
        return
    user = await bot.get_user_from(inline.from_user)
    if user is None:
        await _answer_inline(inline, [], cache_time=0)
        return
    lang = _lang(user)
    query = str(inline.query or "").strip()
    if not query:
        await _answer_inline(inline, [], cache_time=1)
        return
    max_length = bot.runtime.get_int("max_search_query_length", 128)
    if max_length > 0 and len(query) > max_length:
        await _answer_inline(inline, [], cache_time=0)
        return
    offset = parse_offset(inline.offset)
    page = offset // INLINE_PAGE_SIZE + 1
    if page > MAX_INLINE_PAGE:
        await _answer_inline(inline, [], cache_time=0)
        return
    telegram_id = int(user.get("telegram_id") or 0)
    try:
        result = await bot.search(
            query,
            page=page,
            per_page=INLINE_PAGE_SIZE,
            hide_nsfw=bool(user.get("hide_nsfw")),
            user_id=telegram_id or None,
        )
    except BlockedSearchError:
        await _answer_inline(inline, [], cache_time=0)
        return
    except Exception:
        logger.exception("Inline search failed for Telegram user %s", telegram_id)
        await _answer_inline(inline, [], cache_time=5)
        return
    articles = build_inline_results(lang, result, display_tz=bot.settings.display_tz)
    articles = articles[:MAX_INLINE_RESULTS]
    next_offset = ""
    if result.get("has_more") and articles:
        next_offset = str(offset + len(articles))
    cache_time = 30 if articles else 0
    await _answer_inline(inline, articles, cache_time=cache_time, next_offset=next_offset)


# -------------------------------------------------------------------- callbacks


async def _handle_page_callback(bot: "BotService", update: Update, user: dict[str, Any], args: list[str]) -> None:
    query_obj = update.callback_query
    lang = _lang(user)
    token = args[0] if args else ""
    page = parse_page(args[1] if len(args) > 1 else 1)
    meta = bot.pagination.get(token)
    if meta is None:
        await _answer(query_obj, t(lang, "expired"), show_alert=True)
        try:
            await query_obj.edit_message_reply_markup(reply_markup=None)
        except TelegramError:
            pass
        return
    await _search_callback(
        bot,
        update,
        user,
        str(meta.get("query") or ""),
        page,
        str(meta.get("media") or ""),
    )


async def _handle_media_callback(bot: "BotService", update: Update, user: dict[str, Any], args: list[str]) -> None:
    query_obj = update.callback_query
    lang = _lang(user)
    token = args[0] if args else ""
    media = args[1].lower() if len(args) > 1 else "all"
    if media not in {"all", "text", "photo", "video"}:
        media = "all"
    meta = bot.pagination.get(token)
    if meta is None:
        await _answer(query_obj, t(lang, "expired"), show_alert=True)
        try:
            await query_obj.edit_message_reply_markup(reply_markup=None)
        except TelegramError:
            pass
        return
    await _search_callback(
        bot,
        update,
        user,
        str(meta.get("query") or ""),
        1,
        "" if media == "all" else media,
    )


async def _handle_settings_callback(
    bot: "BotService",
    update: Update,
    user: dict[str, Any],
    args: list[str],
) -> None:
    query_obj = update.callback_query
    lang = _lang(user)
    name = args[0] if args else ""
    value = args[1] if len(args) > 1 else ""
    telegram_id = int(user.get("telegram_id") or 0)
    try:
        if name == "lang" and value in ("zh", "en"):
            await bot.call(bot.repo.users.update_settings, telegram_id, language=value)
        elif name == "size":
            try:
                size = int(value)
            except (TypeError, ValueError):
                size = 0
            if size not in keyboards.DEFAULT_PAGE_SIZES:
                await _answer(query_obj, t(lang, "error_generic"), show_alert=True)
                return
            await bot.call(bot.repo.users.update_settings, telegram_id, results_per_page=size)
        elif name == "nsfw":
            await bot.call(bot.repo.users.update_settings, telegram_id, hide_nsfw=(value == "1"))
        else:
            await _answer(query_obj)
            return
    except Exception:
        logger.exception("Could not update settings for Telegram user %s", telegram_id)
        await _answer(query_obj, t(lang, "error_generic"), show_alert=True)
        return
    try:
        refreshed = await bot.call(bot.repo.users.get, telegram_id) or user
    except Exception:
        refreshed = user
    lang = _lang(refreshed)
    text = _settings_text(bot, refreshed)
    markup = keyboards.settings_keyboard(lang, refreshed)
    if await _edit_callback(query_obj, text, markup):
        await _answer(query_obj, t(lang, "settings_updated"))
    else:
        await _answer(query_obj, t(lang, "expired"), show_alert=True)


async def _handle_alert_callback(bot: "BotService", update: Update, user: dict[str, Any], args: list[str]) -> None:
    query_obj = update.callback_query
    lang = _lang(user)
    telegram_id = int(user.get("telegram_id") or 0)
    try:
        alert_id = int(args[0]) if args else 0
    except (TypeError, ValueError):
        alert_id = 0
    try:
        alerts = await bot.call(bot.repo.saved_searches.list_for_user, telegram_id)
    except Exception:
        logger.exception("Could not load alerts for Telegram user %s", telegram_id)
        await _answer(query_obj, t(lang, "error_generic"), show_alert=True)
        return
    target = next((item for item in alerts if int(item.get("id") or 0) == alert_id), None)
    if target is None:
        await _answer(query_obj, t(lang, "alert_not_found_generic"), show_alert=True)
        return
    keyword = _escape(target.get("keyword") or "")
    try:
        removed = await bot.call(
            bot.repo.saved_searches.remove, telegram_id, str(target.get("keyword") or "")
        )
    except Exception:
        logger.exception("Could not remove alert %s for Telegram user %s", alert_id, telegram_id)
        await _answer(query_obj, t(lang, "error_generic"), show_alert=True)
        return
    try:
        remaining = await bot.call(bot.repo.saved_searches.list_for_user, telegram_id)
    except Exception:
        remaining = [item for item in alerts if int(item.get("id") or 0) != alert_id]
    text = _alerts_text(user, remaining)
    markup = keyboards.alerts_keyboard(lang, remaining)
    if await _edit_callback(query_obj, text, markup):
        message = t(lang, "alert_removed", keyword=keyword) if removed else t(lang, "alert_not_found_generic")
        await _answer(query_obj, message)
    else:
        await _answer(query_obj, t(lang, "expired"), show_alert=True)


async def _handle_close_callback(bot: "BotService", update: Update, user: dict[str, Any], args: list[str]) -> None:
    query_obj = update.callback_query
    lang = _lang(user)
    message = getattr(query_obj, "message", None)
    if message is not None:
        try:
            await message.delete()
            await _answer(query_obj, t(lang, "closed"))
            return
        except TelegramError as exc:
            logger.debug("Could not delete bot message: %s", exc)
    if await _edit_callback(query_obj, t(lang, "closed"), None):
        await _answer(query_obj, t(lang, "closed"))
    else:
        await _answer(query_obj, t(lang, "expired"), show_alert=True)


async def _on_callback(bot: "BotService", update: Update, context) -> None:
    query_obj = update.callback_query
    if query_obj is None:
        return
    user = await bot.ensure_user(update)
    if user is None:
        await _answer(query_obj)
        return
    prefix, args = keyboards.parse_callback(query_obj.data)
    if prefix == keyboards.PREFIX_PAGE:
        await _handle_page_callback(bot, update, user, args)
    elif prefix == keyboards.PREFIX_MEDIA:
        await _handle_media_callback(bot, update, user, args)
    elif prefix == keyboards.PREFIX_SETTINGS:
        await _handle_settings_callback(bot, update, user, args)
    elif prefix == keyboards.PREFIX_ALERT:
        await _handle_alert_callback(bot, update, user, args)
    elif prefix == keyboards.PREFIX_CLOSE:
        await _handle_close_callback(bot, update, user, args)
    else:
        await _answer(query_obj)


# ----------------------------------------------------------------------- errors


async def _on_error(bot: "BotService", update: object, context) -> None:
    error = getattr(context, "error", None)
    logger.error("Unhandled exception while processing a bot update: %s", error, exc_info=error)
    lang = "zh"
    try:
        tg_user = getattr(update, "effective_user", None) if update is not None else None
        if tg_user is not None:
            record = await asyncio.to_thread(bot.repo.users.get, int(tg_user.id))
            if record:
                lang = normalize_lang(record.get("language"))
    except Exception:
        logger.debug("Could not resolve user language in error handler", exc_info=True)
    query_obj = getattr(update, "callback_query", None) if update is not None else None
    if query_obj is not None:
        await _answer(query_obj, t(lang, "error_generic"), show_alert=True)
        return
    message = getattr(update, "effective_message", None) if update is not None else None
    if message is not None:
        try:
            await message.reply_text(t(lang, "error_generic"))
        except TelegramError:
            logger.debug("Could not send the generic error reply", exc_info=True)


# --------------------------------------------------------------------- wiring


def register_handlers(application: Application, bot: "BotService") -> None:
    """Attach every bot handler to a PTB Application."""
    bind = functools.partial
    application.add_handler(CommandHandler("start", bind(_on_start, bot)))
    application.add_handler(CommandHandler("help", bind(_on_help, bot)))
    application.add_handler(CommandHandler("search", bind(_on_search_command, bot)))
    application.add_handler(CommandHandler("channels", bind(_on_channels, bot)))
    application.add_handler(CommandHandler("stats", bind(_on_stats, bot)))
    application.add_handler(CommandHandler("settings", bind(_on_settings, bot)))
    application.add_handler(CommandHandler("alerts", bind(_on_alerts, bot)))
    application.add_handler(CommandHandler("alert", bind(_on_alert, bot)))
    application.add_handler(CommandHandler("delalert", bind(_on_delalert, bot)))
    application.add_handler(CommandHandler("about", bind(_on_about, bot)))
    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
            bind(_on_private_text, bot),
        )
    )
    application.add_handler(
        MessageHandler(
            filters.COMMAND & filters.ChatType.PRIVATE,
            bind(_on_unknown_command, bot),
        )
    )
    application.add_handler(InlineQueryHandler(bind(_on_inline_query, bot)))
    application.add_handler(CallbackQueryHandler(bind(_on_callback, bot)))
    application.add_error_handler(bind(_on_error, bot))
