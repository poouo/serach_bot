"""Localization helpers for the Telegram bot UI (Simplified Chinese / English).

All user-visible bot strings live in TRANSLATIONS.  Templates use Python
str.format placeholders, e.g. {query}; t() performs the lookup with a graceful
fallback chain (requested language -> zh -> key).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_LANGUAGE = "zh"
FALLBACK_LANGUAGE = "zh"
SUPPORTED_LANGUAGES = ("zh", "en")
DEFAULT_DISPLAY_TZ = "Asia/Shanghai"

TRANSLATIONS: dict[str, dict[str, str]] = {
    "zh": {
        # ---------------------------------------------------------- start/help
        "start": (
            "👋 欢迎使用 {app_name}！\n\n"
            "直接发送关键词即可搜索公开频道消息，例如：AI\n"
            "也可以使用命令：/search 人工智能\n\n"
            "发送 /help 查看全部命令。\n"
            "🤖 机器人：{username}"
        ),
        "help": (
            "📖 使用帮助\n\n"
            "🔍 搜索\n"
            "/search <关键词>  搜索公开频道消息\n"
            "私聊中直接发送文字也可以搜索\n\n"
            "📢 频道与统计\n"
            "/channels  查看收录的频道\n"
            "/stats  查看运行统计\n\n"
            "🔔 关键词提醒\n"
            "/alert <关键词>  订阅提醒（多个关键词用英文逗号分隔）\n"
            "/alerts  管理我的提醒\n"
            "/delalert <关键词>  删除提醒\n\n"
            "⚙️ 其他\n"
            "/settings  个人设置（语言 / 每页条数 / NSFW）\n"
            "/about  关于本机器人"
        ),
        "about": (
            "ℹ️ 关于 {app_name}\n\n"
            "一个无需 Telegram 账号的公开频道搜索机器人：本地索引公开频道消息，"
            "支持文字搜索与关键词提醒。\n\n"
            "🌐 网页版：{base_url}\n"
            "🤖 机器人：{username}\n\n"
            "发送 /help 查看命令列表。"
        ),
        "not_configured": "未配置",
        "unknown_command": "未知命令。发送 /help 查看可用命令。",
        # ------------------------------------------------------------- search
        "search_header": "🔍 “{query}” · {total} 条 · {page}/{pages} 页",
        "search_no_results": (
            "😕 没有找到与 “{query}” 相关的内容。\n"
            "试试更换关键词，或使用更简短的关键词。"
        ),
        "search_empty_query": "请输入要搜索的关键词。",
        "search_too_long": "关键词太长了，最多 {max_length} 个字符。",
        "search_failed": "⚠️ 搜索出了点问题，请稍后再试。",
        "search_blocked": "🚫 该搜索词已被管理员屏蔽，请更换关键词。",
        "search_usage": "用法：/search <关键词>\n例如：/search 人工智能",
        "no_text": "（无文本内容）",
        "open_message": "查看原消息",
        "truncated": "…… 结果较多，已省略部分条目。",
        "filter_all": "全部",
        "filter_text": "文本",
        "filter_photo": "图片",
        "filter_video": "视频",
        # ----------------------------------------------------------- settings
        "settings_title": "⚙️ 个人设置",
        "settings_body": (
            "当前设置：\n"
            "· 语言：{language}\n"
            "· 每页结果：{per_page} 条\n"
            "· 隐藏 NSFW：{nsfw}\n\n"
            "点击下方按钮调整，修改立即生效。"
        ),
        "settings_updated": "✅ 设置已更新",
        "language_zh": "中文",
        "language_en": "English",
        "on": "开",
        "off": "关",
        # ----------------------------------------------------------- buttons
        "btn_prev": "« 上一页",
        "btn_next": "下一页 »",
        "btn_close": "✖ 关闭",
        "btn_browser": "🌐 在浏览器中搜索",
        "btn_page_size": "每页 {value} 条",
        "btn_nsfw_hide": "🙈 隐藏 NSFW：开",
        "btn_nsfw_show": "🙈 隐藏 NSFW：关",
        "btn_delete_alert": "🗑 {keyword}",
        # ------------------------------------------------- channels and stats
        "channels_title": "📢 收录频道（按消息数排序）",
        "channels_empty": "还没有收录任何频道，请稍后再试。",
        "channels_line": "{index}. {title} · @{username} · {count} 条消息",
        "stats_title": "📊 运行统计",
        "stats_body": (
            "📢 频道：{channels} 个（已启用 {enabled} 个）\n"
            "💬 消息：{messages}\n"
            "👤 用户：{users}\n"
            "🔍 今日搜索：{searches}\n"
            "🕷 今日抓取：成功 {crawl_ok} · 失败 {crawl_error}"
        ),
        "stats_failed": "统计信息暂时不可用，请稍后再试。",
        # ------------------------------------------------------------- alerts
        "alerts_title": "🔔 我的关键词提醒（{count}/{max_count}）",
        "alerts_empty": (
            "你还没有订阅任何关键词。\n\n"
            "发送 /alert <关键词> 即可订阅，例如：\n"
            "/alert 人工智能"
        ),
        "alerts_hint": "点击下方按钮删除订阅，或发送 /delalert <关键词>。",
        "alert_usage": (
            "用法：/alert <关键词>\n"
            "多个关键词可用英文逗号分隔，命中任意一个即提醒。\n"
            "例如：/alert 比特币,以太坊"
        ),
        "alert_del_usage": "用法：/delalert <关键词>\n发送 /alerts 查看已订阅的关键词。",
        "alert_added": (
            "✅ 已添加提醒：{keyword}\n"
            "命中后我会私聊通知你（每日最多 {limit} 条）。"
        ),
        "alert_exists": "该关键词已经在你的提醒列表中。",
        "alert_limit": "最多只能订阅 10 个关键词，请先发送 /alerts 删除一些。",
        "alert_too_long": "关键词太长了（最多 {max_length} 个字符）。",
        "alert_removed": "✅ 已删除提醒：{keyword}",
        "alert_not_found": "没有找到提醒：{keyword}",
        "alert_not_found_generic": "没有找到该提醒，可能已被删除。",
        "alert_notification_title": "🔔 关键词提醒 · {channel}",
        "alert_notification_more": "…… 还有 {count} 条匹配消息",
        # ------------------------------------------------------------- common
        "rate_limited": "⏳ 操作太频繁了，请 {seconds} 秒后再试。",
        "expired": "⌛ 这条结果已过期，请重新搜索。",
        "error_generic": "⚠️ 出了点小问题，请稍后再试。",
        "closed": "已关闭",
    },
    "en": {
        # ---------------------------------------------------------- start/help
        "start": (
            "👋 Welcome to {app_name}!\n\n"
            "Send a keyword to search public channel messages, e.g. AI.\n"
            "Or use the command: /search artificial intelligence\n\n"
            "Send /help to see all commands.\n"
            "🤖 Bot: {username}"
        ),
        "help": (
            "📖 Help\n\n"
            "🔍 Search\n"
            "/search <keywords>  search public channel messages\n"
            "Just send text in a private chat to search\n\n"
            "📢 Channels and stats\n"
            "/channels  list indexed channels\n"
            "/stats  runtime statistics\n\n"
            "🔔 Keyword alerts\n"
            "/alert <keywords>  subscribe (separate multiple keywords with commas)\n"
            "/alerts  manage my alerts\n"
            "/delalert <keywords>  remove an alert\n\n"
            "⚙️ Other\n"
            "/settings  personal settings (language / page size / NSFW)\n"
            "/about  about this bot"
        ),
        "about": (
            "ℹ️ About {app_name}\n\n"
            "A public channel search bot that needs no Telegram user account: "
            "messages are indexed locally and can be searched by text, with keyword alerts.\n\n"
            "🌐 Web: {base_url}\n"
            "🤖 Bot: {username}\n\n"
            "Send /help for the command list."
        ),
        "not_configured": "not configured",
        "unknown_command": "Unknown command. Send /help to see the available commands.",
        # ------------------------------------------------------------- search
        "search_header": "🔍 “{query}” · {total} · {page}/{pages}",
        "search_no_results": (
            "😕 Nothing found for “{query}”.\n"
            "Try different or shorter keywords."
        ),
        "search_empty_query": "Please provide a keyword to search.",
        "search_too_long": "Keyword is too long (at most {max_length} characters).",
        "search_failed": "⚠️ Something went wrong with the search. Please try again later.",
        "search_blocked": "🚫 This search term has been blocked by the administrator. Please try different keywords.",
        "search_usage": "Usage: /search <keywords>\ne.g. /search artificial intelligence",
        "no_text": "(no text content)",
        "open_message": "Open message",
        "truncated": "… too many results, some entries were omitted.",
        "filter_all": "All",
        "filter_text": "Text",
        "filter_photo": "Photos",
        "filter_video": "Videos",
        # ----------------------------------------------------------- settings
        "settings_title": "⚙️ Settings",
        "settings_body": (
            "Current settings:\n"
            "· Language: {language}\n"
            "· Results per page: {per_page}\n"
            "· Hide NSFW: {nsfw}\n\n"
            "Tap a button below to change it; changes apply immediately."
        ),
        "settings_updated": "✅ Settings updated",
        "language_zh": "中文",
        "language_en": "English",
        "on": "on",
        "off": "off",
        # ----------------------------------------------------------- buttons
        "btn_prev": "« Previous",
        "btn_next": "Next »",
        "btn_close": "✖ Close",
        "btn_browser": "🌐 Search in browser",
        "btn_page_size": "{value} per page",
        "btn_nsfw_hide": "🙈 Hide NSFW: on",
        "btn_nsfw_show": "🙈 Hide NSFW: off",
        "btn_delete_alert": "🗑 {keyword}",
        # ------------------------------------------------- channels and stats
        "channels_title": "📢 Indexed channels (by message count)",
        "channels_empty": "No channels indexed yet. Please check back later.",
        "channels_line": "{index}. {title} · @{username} · {count} messages",
        "stats_title": "📊 Runtime statistics",
        "stats_body": (
            "📢 Channels: {channels} ({enabled} enabled)\n"
            "💬 Messages: {messages}\n"
            "👤 Users: {users}\n"
            "🔍 Searches today: {searches}\n"
            "🕷 Crawls today: {crawl_ok} ok · {crawl_error} failed"
        ),
        "stats_failed": "Statistics are temporarily unavailable. Please try again later.",
        # ------------------------------------------------------------- alerts
        "alerts_title": "🔔 My keyword alerts ({count}/{max_count})",
        "alerts_empty": (
            "You have no keyword alerts yet.\n\n"
            "Send /alert <keywords> to subscribe, e.g.\n"
            "/alert bitcoin"
        ),
        "alerts_hint": "Tap a button below to remove an alert, or send /delalert <keywords>.",
        "alert_usage": (
            "Usage: /alert <keywords>\n"
            "Separate multiple keywords with commas; any match triggers an alert.\n"
            "e.g. /alert bitcoin, ethereum"
        ),
        "alert_del_usage": "Usage: /delalert <keywords>\nSend /alerts to see your subscriptions.",
        "alert_added": (
            "✅ Alert added: {keyword}\n"
            "I will message you when it matches (up to {limit} alerts per day)."
        ),
        "alert_exists": "This keyword is already in your alert list.",
        "alert_limit": "You can subscribe to at most 10 keywords. Send /alerts to remove some.",
        "alert_too_long": "Keyword is too long (at most {max_length} characters).",
        "alert_removed": "✅ Alert removed: {keyword}",
        "alert_not_found": "Alert not found: {keyword}",
        "alert_not_found_generic": "That alert was not found; it may have been removed already.",
        "alert_notification_title": "🔔 Keyword alert · {channel}",
        "alert_notification_more": "… and {count} more matching messages",
        # ------------------------------------------------------------- common
        "rate_limited": "⏳ Too many requests. Please wait {seconds} seconds and try again.",
        "expired": "⌛ This result has expired. Please search again.",
        "error_generic": "⚠️ Something went wrong. Please try again later.",
        "closed": "Closed",
    },
}


def normalize_lang(value: Any) -> str:
    """Normalize an arbitrary language tag to a supported bot language."""
    if value is None:
        return DEFAULT_LANGUAGE
    tag = str(value).strip().lower().replace("_", "-")
    if not tag:
        return DEFAULT_LANGUAGE
    primary = tag.split("-", 1)[0]
    return primary if primary in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE


def has_key(lang: str, key: str) -> bool:
    """Return True when key exists for lang or in the fallback language."""
    language = normalize_lang(lang)
    return key in TRANSLATIONS.get(language, {}) or key in TRANSLATIONS[FALLBACK_LANGUAGE]


def t(lang: Any, key: str, **kwargs: Any) -> str:
    """Translate key for lang, falling back to zh and finally to the key itself."""
    language = normalize_lang(lang)
    template = TRANSLATIONS.get(language, {}).get(key)
    if template is None:
        template = TRANSLATIONS[FALLBACK_LANGUAGE].get(key)
    if template is None:
        return key
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        # Never let a malformed template break a user-facing reply.
        return template


# Windows dev machines may lack the IANA tz database (the tzdata package is
# not a project dependency), so fall back to fixed offsets for common zones.
_TZ_FALLBACK_OFFSETS = {
    "asia/shanghai": 8,
    "asia/hong_kong": 8,
    "asia/singapore": 8,
    "asia/taipei": 8,
    "asia/tokyo": 9,
    "asia/seoul": 9,
    "utc": 0,
    "etc/utc": 0,
    "gmt": 0,
}


def display_timezone(tz_name: str | None = None) -> timezone | ZoneInfo:
    """Resolve a display timezone, degrading gracefully when tzdata is missing."""
    name = str(tz_name or DEFAULT_DISPLAY_TZ).strip() or DEFAULT_DISPLAY_TZ
    try:
        return ZoneInfo(name)
    except Exception:
        offset = _TZ_FALLBACK_OFFSETS.get(name.lower())
        if offset is not None:
            return timezone(timedelta(hours=offset))
        return timezone.utc


def format_posted_date(timestamp: Any, tz_name: str = DEFAULT_DISPLAY_TZ) -> str:
    """Format a unix timestamp as YYYY-MM-DD in the configured display timezone."""
    if timestamp is None or timestamp == "":
        return ""
    try:
        value = int(timestamp)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    try:
        moment = datetime.fromtimestamp(value, display_timezone(tz_name))
    except (OverflowError, OSError, ValueError):
        return ""
    return moment.strftime("%Y-%m-%d")
