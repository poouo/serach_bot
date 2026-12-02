"""Inline keyboards and callback-data helpers for the Telegram bot.

Callback data is hard-limited to 64 bytes by Telegram.  Search pagination
therefore never embeds the query itself: a short random token refers to the
query inside the in-process PaginationCache (see app.bot.service), and the
callback only carries the token and the target page number.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from ..utils import truncate
from .i18n import normalize_lang, t

MAX_CALLBACK_BYTES = 64
CALLBACK_SEPARATOR = ":"

PREFIX_PAGE = "pg"
PREFIX_MEDIA = "mf"
PREFIX_SETTINGS = "st"
PREFIX_ALERT = "al"
PREFIX_CLOSE = "cl"

DEFAULT_PAGE_SIZES = (3, 5, 10)
MAX_ALERT_BUTTON_TEXT = 40


def callback_data_bytes(data: str) -> int:
    """Return the UTF-8 encoded length of a callback payload."""
    return len(str(data).encode("utf-8"))


def is_valid_callback(data: str) -> bool:
    """True when the callback payload is non-empty and fits the 64-byte limit."""
    try:
        size = callback_data_bytes(data)
    except Exception:
        return False
    return 0 < size <= MAX_CALLBACK_BYTES


def build_callback(prefix: str, *parts: Any) -> str:
    """Join callback parts with ':' and assert the Telegram size limit."""
    data = CALLBACK_SEPARATOR.join([str(prefix)] + [str(part) for part in parts])
    if callback_data_bytes(data) > MAX_CALLBACK_BYTES:
        raise ValueError("callback_data exceeds 64 bytes: {!r}".format(data))
    return data


def parse_callback(data: str | None) -> tuple[str, list[str]]:
    """Split callback data into (prefix, arguments); never raises."""
    raw = str(data or "")
    if not raw:
        return "", []
    parts = raw.split(CALLBACK_SEPARATOR)
    return parts[0], parts[1:]


def page_callback(token: str, page: int) -> str:
    return build_callback(PREFIX_PAGE, token, int(page))


def media_callback(token: str, media: str) -> str:
    return build_callback(PREFIX_MEDIA, token, str(media or "all"))


def settings_callback(name: str, value: Any) -> str:
    return build_callback(PREFIX_SETTINGS, name, value)


def alert_callback(search_id: int | str) -> str:
    return build_callback(PREFIX_ALERT, int(search_id))


def close_callback() -> str:
    return build_callback(PREFIX_CLOSE)


def search_keyboard(
    lang: str,
    token: str,
    page: int,
    pages: int,
    browser_url: str | None = None,
    media: str = "",
) -> InlineKeyboardMarkup:
    """Pagination keyboard: media filter / previous / next / browser / close."""
    language = normalize_lang(lang)
    page = max(1, int(page))
    pages = max(1, int(pages))
    rows: list[list[InlineKeyboardButton]] = []
    active_media = str(media or "all").lower()
    filter_row: list[InlineKeyboardButton] = []
    for value, key in (
        ("all", "filter_all"),
        ("text", "filter_text"),
        ("photo", "filter_photo"),
        ("video", "filter_video"),
    ):
        label = t(language, key)
        if active_media == value:
            label = "✓ " + label
        filter_row.append(
            InlineKeyboardButton(label, callback_data=media_callback(token, value))
        )
    rows.append(filter_row)
    if pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 1:
            nav.append(InlineKeyboardButton("⏮️", callback_data=page_callback(token, 1)))
            nav.append(InlineKeyboardButton("⬅️", callback_data=page_callback(token, page - 1)))
        # Compact clickable page indicator; tapping it refreshes the same page.
        nav.append(InlineKeyboardButton(str(page) + "/" + str(pages), callback_data=page_callback(token, page)))
        if page < pages:
            nav.append(InlineKeyboardButton("➡️", callback_data=page_callback(token, page + 1)))
            nav.append(InlineKeyboardButton("⏭️", callback_data=page_callback(token, pages)))
        rows.append(nav)
    bottom: list[InlineKeyboardButton] = []
    if browser_url:
        bottom.append(InlineKeyboardButton("🌐", url=str(browser_url)))
    bottom.append(InlineKeyboardButton("✖", callback_data=close_callback()))
    rows.append(bottom)
    return InlineKeyboardMarkup(rows)


def settings_keyboard(lang: str, user: Mapping[str, Any] | None) -> InlineKeyboardMarkup:
    """Language / page-size / NSFW toggles plus a close button."""
    language = normalize_lang(lang)
    record = user or {}
    current_lang = normalize_lang(record.get("language"))
    try:
        current_size = int(record.get("results_per_page") or 5)
    except (TypeError, ValueError):
        current_size = 5
    hide_nsfw = bool(record.get("hide_nsfw"))
    rows: list[list[InlineKeyboardButton]] = []
    language_row: list[InlineKeyboardButton] = []
    for code, label_key in (("zh", "language_zh"), ("en", "language_en")):
        label = t(language, label_key)
        if code == current_lang:
            label = "✅ " + label
        language_row.append(
            InlineKeyboardButton(label, callback_data=settings_callback("lang", code))
        )
    rows.append(language_row)
    size_row: list[InlineKeyboardButton] = []
    for size in DEFAULT_PAGE_SIZES:
        label = t(language, "btn_page_size", value=size)
        if size == current_size:
            label = "✅ " + label
        size_row.append(
            InlineKeyboardButton(label, callback_data=settings_callback("size", size))
        )
    rows.append(size_row)
    nsfw_key = "btn_nsfw_hide" if hide_nsfw else "btn_nsfw_show"
    nsfw_value = 0 if hide_nsfw else 1
    rows.append(
        [InlineKeyboardButton(t(language, nsfw_key), callback_data=settings_callback("nsfw", nsfw_value))]
    )
    rows.append([InlineKeyboardButton(t(language, "btn_close"), callback_data=close_callback())])
    return InlineKeyboardMarkup(rows)


def alerts_keyboard(lang: str, alerts: Iterable[Mapping[str, Any]]) -> InlineKeyboardMarkup:
    """One delete button per saved search plus a close button."""
    language = normalize_lang(lang)
    rows: list[list[InlineKeyboardButton]] = []
    for alert in alerts or []:
        try:
            search_id = int(alert.get("id"))
        except (TypeError, ValueError):
            continue
        keyword = truncate(str(alert.get("keyword") or ""), MAX_ALERT_BUTTON_TEXT)
        label = t(language, "btn_delete_alert", keyword=keyword)
        rows.append([InlineKeyboardButton(label, callback_data=alert_callback(search_id))])
    rows.append([InlineKeyboardButton(t(language, "btn_close"), callback_data=close_callback())])
    return InlineKeyboardMarkup(rows)


def close_keyboard(lang: str) -> InlineKeyboardMarkup:
    language = normalize_lang(lang)
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(t(language, "btn_close"), callback_data=close_callback())]]
    )
