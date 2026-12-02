"""Offline unit tests for the Telegram bot helper functions.

These tests never create a real telegram.Bot, never contact the network and
never start polling: they only exercise pure helpers, caches and formatters.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.bot import i18n, keyboards
from app.bot.handlers import (
    MAX_INLINE_RESULTS,
    build_browser_url,
    build_inline_results,
    format_search_message,
    parse_offset,
    parse_page,
)
from app.bot.service import (
    MAX_ALERT_MESSAGES_PER_NOTIFY,
    PaginationCache,
    RateLimiter,
    format_alert_notification,
    message_matches_keywords,
    saved_search_matches,
    split_keywords,
)
from app.search import make_snippet, plain_snippet


# --------------------------------------------------------------------- helpers


def _sample_item(**overrides):
    item = {
        "id": 1,
        "channel_id": 7,
        "msg_id": 42,
        "posted_at": 1700000000,
        "text": "关键词测试 <script>alert(1)</script>",
        "snippet_html": "…<mark>关键词</mark>测试 &lt;script&gt;alert(1)&lt;/script&gt;…",
        "channel_username": "demo_channel",
        "channel_title": "<b>Demo</b>",
        "url": "https://t.me/demo_channel/42",
        "thumb_url": "https://cdn.example.com/thumb.jpg",
    }
    item.update(overrides)
    return item


def _sample_result(**overrides):
    result = {
        "query": "<img src=x onerror=alert(1)>",
        "items": [_sample_item()],
        "total": 1,
        "page": 1,
        "pages": 1,
        "has_more": False,
        "parsed": None,
    }
    result.update(overrides)
    return result


# ------------------------------------------------------------------------ i18n


def test_translation_catalogs_are_complete():
    zh = i18n.TRANSLATIONS["zh"]
    en = i18n.TRANSLATIONS["en"]
    assert i18n.DEFAULT_LANGUAGE == "zh"
    assert set(zh) == set(en)
    assert len(zh) > 30
    for key, value in zh.items():
        assert isinstance(value, str) and value.strip(), key
    for key, value in en.items():
        assert isinstance(value, str) and value.strip(), key
    for key in zh:
        assert i18n.has_key("zh", key) is True
        assert i18n.has_key("en", key) is True
    assert i18n.has_key("en", "definitely_missing_key") is False


def test_translation_formatting_and_fallbacks(monkeypatch):
    assert "{app_name}" in i18n.t("zh", "start")
    rendered = i18n.t("zh", "start", app_name="TG Search", username="@demo_bot")
    assert "TG Search" in rendered and "@demo_bot" in rendered
    assert "7" in i18n.t("zh", "rate_limited", seconds=7)
    assert "7" in i18n.t("en", "rate_limited", seconds=7)
    # Unknown language falls back to zh; unknown key falls back to the key.
    assert i18n.t("fr", "settings_title") == i18n.t("zh", "settings_title")
    assert i18n.t(None, "settings_title") == i18n.t("zh", "settings_title")
    assert i18n.t("zh", "no_such_translation_key") == "no_such_translation_key"
    # A missing en entry falls back to the zh catalog.
    monkeypatch.delitem(i18n.TRANSLATIONS["en"], "help")
    assert i18n.t("en", "help") == i18n.t("zh", "help")


def test_normalize_lang_and_dates():
    assert i18n.normalize_lang("en-US") == "en"
    assert i18n.normalize_lang("ZH") == "zh"
    assert i18n.normalize_lang("zh_CN") == "zh"
    assert i18n.normalize_lang("fr") == "zh"
    assert i18n.normalize_lang(None) == "zh"
    assert i18n.normalize_lang("") == "zh"
    assert i18n.format_posted_date(1700000000, "Asia/Shanghai") == "2023-11-15"
    assert i18n.format_posted_date(None) == ""
    assert i18n.format_posted_date("not-a-number") == ""
    probe = datetime(2023, 11, 15, 12, 0)
    shanghai = i18n.display_timezone("Asia/Shanghai")
    assert shanghai.utcoffset(probe) == timedelta(hours=8)
    fallback = i18n.display_timezone("Mars/Base")
    assert fallback.utcoffset(probe) == timedelta(0)


# ------------------------------------------------------ snippets and escaping


def test_make_snippet_escapes_html_and_highlights():
    snippet, matched = make_snippet("<script>alert(1)</script> 关键词测试", ["关键词"])
    assert matched is True
    assert "<script>" not in snippet
    assert "&lt;script&gt;" in snippet
    assert "<mark>关键词</mark>" in snippet


def test_plain_snippet_is_plain_text():
    plain = plain_snippet("abc 关键词", [])
    assert plain == "abc 关键词"
    plain_with_html = plain_snippet("<b>粗体</b> 内容", [])
    assert "粗体" in plain_with_html
    assert plain_with_html == "<b>粗体</b> 内容"


def test_format_search_message_escapes_user_content():
    text = format_search_message("zh", _sample_result(), display_tz="Asia/Shanghai")
    assert "<img" not in text
    assert "&lt;img" in text
    assert "<script>" not in text
    assert "&lt;script&gt;" in text
    assert "<b>Demo</b>" not in text
    assert "&lt;b&gt;Demo&lt;/b&gt;" not in text
    assert "<mark>" not in text
    assert "<b>关键词</b>" in text
    assert '<a href="https://t.me/demo_channel/42">' in text
    assert "https://t.me/demo_channel/42" in text
    assert "11-15" in text
    assert "demo_channel" in text
    assert len(text) <= 3900


def test_format_search_message_keeps_snippet_to_two_lines():
    item = _sample_item(snippet_html="字" * 600)
    text = format_search_message("zh", _sample_result(items=[item]), display_tz="Asia/Shanghai")
    # 60 visible characters plus a possible ellipsis is about two phone lines.
    assert text.count("字") <= 61


def test_format_search_message_shows_media_and_duration():
    item = _sample_item(media_type="video", duration_seconds=65, snippet_html="短视频")
    text = format_search_message("zh", _sample_result(items=[item]), display_tz="Asia/Shanghai")
    assert "🎬" in text
    assert "1:05" in text
    assert "<mark>" not in text


def test_search_keyboard_has_media_filter_buttons():
    markup = keyboards.search_keyboard("zh", "token123", 1, 2, media="video")
    labels = [button.text for button in markup.inline_keyboard[0]]
    assert labels == ["全部", "文本", "图片", "✓ 视频"]
    callbacks = [button.callback_data for button in markup.inline_keyboard[0]]
    assert all(keyboards.parse_callback(data)[0] == keyboards.PREFIX_MEDIA for data in callbacks)


def test_search_keyboard_uses_compact_emoji_pagination():
    markup = keyboards.search_keyboard("zh", "token123", 2, 4, "https://example.com/search?q=x")
    nav = markup.inline_keyboard[1]
    assert [button.text for button in nav] == ["⏮️", "⬅️", "2/4", "➡️", "⏭️"]
    assert [button.callback_data for button in nav] == [
        keyboards.page_callback("token123", 1),
        keyboards.page_callback("token123", 1),
        keyboards.page_callback("token123", 2),
        keyboards.page_callback("token123", 3),
        keyboards.page_callback("token123", 4),
    ]
    assert [button.text for button in markup.inline_keyboard[2]] == ["🌐", "✖"]


def test_format_search_message_empty_and_truncation():
    empty = format_search_message("en", _sample_result(items=[], total=0))
    assert "Nothing found" in empty
    assert "<img" not in empty
    many = [
        _sample_item(id=index, msg_id=index, snippet_html="字" * 600)
        for index in range(1, 41)
    ]
    result = _sample_result(items=many, total=40, pages=4)
    text = format_search_message("en", result, display_tz="Asia/Shanghai")
    assert len(text) <= 3900
    assert "too many results" in text


# ------------------------------------------------------------------ inline mode


def test_build_inline_results_metadata():
    articles = build_inline_results("zh", _sample_result(), display_tz="Asia/Shanghai")
    assert len(articles) == 1
    article = articles[0]
    assert "Demo" in article.title
    assert "2023-11-15" in article.title
    assert "关键词" in article.description
    assert article.url == "https://t.me/demo_channel/42"
    assert article.thumbnail_url == "https://cdn.example.com/thumb.jpg"
    content = article.input_message_content
    assert content.parse_mode == "HTML"
    assert "<script>" not in content.message_text
    assert "<mark>" not in content.message_text
    assert "<b>关键词</b>" in content.message_text
    assert "https://t.me/demo_channel/42" in content.message_text


def test_build_inline_results_respects_limit_and_thumb_filter():
    items = [
        _sample_item(id=index, msg_id=index, thumb_url="not-a-url")
        for index in range(1, 40)
    ]
    articles = build_inline_results("en", _sample_result(items=items, total=40))
    assert len(articles) == MAX_INLINE_RESULTS
    assert articles[0].thumbnail_url is None


# ------------------------------------------------------- pagination token cache


def test_pagination_cache_roundtrip_and_expiry():
    cache = PaginationCache(ttl=60, max_entries=4)
    token = cache.put("hello world", page=2, per_page=5, hide_nsfw=True, now=100.0)
    assert ":" not in token
    assert cache.get(token, now=130.0) == {
        "query": "hello world",
        "page": 2,
        "per_page": 5,
        "hide_nsfw": True,
        "media": "",
    }
    assert cache.get(token, now=161.0) is None
    assert cache.get("missing-token", now=100.0) is None
    assert cache.get("", now=100.0) is None
    assert cache.get(None, now=100.0) is None


def test_pagination_cache_capacity_and_unique_tokens():
    cache = PaginationCache(ttl=3600, max_entries=3)
    tokens = [
        cache.put("query-" + str(index), page=1, per_page=5, now=float(index))
        for index in range(6)
    ]
    assert len(tokens) == len(set(tokens)) == 6
    assert len(cache) == 3
    assert cache.get(tokens[0], now=10.0) is None
    assert cache.get(tokens[-1], now=10.0) is not None
    cache.clear()
    assert len(cache) == 0


def test_callback_data_fits_telegram_limit():
    cache = PaginationCache()
    token = cache.put("一个非常长的搜索关键词" * 10, page=1, per_page=10, hide_nsfw=True)
    assert len(token) < 64
    samples = [
        keyboards.page_callback(token, 1),
        keyboards.page_callback(token, 999999),
        keyboards.media_callback(token, "photo"),
        keyboards.media_callback(token, "all"),
        keyboards.settings_callback("lang", "en"),
        keyboards.settings_callback("size", 10),
        keyboards.settings_callback("nsfw", 1),
        keyboards.alert_callback(2**31 - 1),
        keyboards.close_callback(),
    ]
    for data in samples:
        assert keyboards.is_valid_callback(data) is True
        assert len(data.encode("utf-8")) <= keyboards.MAX_CALLBACK_BYTES
    prefix, args = keyboards.parse_callback(keyboards.page_callback(token, 7))
    assert prefix == keyboards.PREFIX_PAGE
    assert args == [token, "7"]
    assert keyboards.parse_callback("") == ("", [])
    with pytest.raises(ValueError):
        keyboards.build_callback("x" * 80)


# --------------------------------------------------------------- offset parsing


def test_parse_offset_and_page():
    assert parse_offset(None) == 0
    assert parse_offset("") == 0
    assert parse_offset("0") == 0
    assert parse_offset("20") == 20
    assert parse_offset(" 40 ") == 40
    assert parse_offset("abc") == 0
    assert parse_offset("-3") == 0
    assert parse_offset("3.5") == 0
    assert parse_offset("1e3") == 0
    assert parse_page("2") == 2
    assert parse_page("0") == 1
    assert parse_page("-1") == 1
    assert parse_page("nope") == 1
    assert parse_page(None) == 1


def test_build_browser_url():
    assert (
        build_browser_url("https://example.com/", "你好 world")
        == "https://example.com/search?q=%E4%BD%A0%E5%A5%BD%20world"
    )
    assert build_browser_url("", "keyword") == ""
    assert build_browser_url("https://example.com", "   ") == ""
    assert build_browser_url("ftp://example.com", "keyword") == ""


# ------------------------------------------------------------- rate limiting


def test_rate_limiter_sliding_window():
    limiter = RateLimiter(window=60)
    assert limiter.allow(1, 2, now=100.0) == (True, 0)
    assert limiter.allow(1, 2, now=101.0) == (True, 0)
    allowed, retry_after = limiter.allow(1, 2, now=102.0)
    assert allowed is False
    assert retry_after == 58
    assert limiter.allow(2, 2, now=102.0)[0] is True
    assert limiter.allow(1, 2, now=161.0)[0] is True
    assert limiter.allow(3, 0, now=161.0)[0] is True
    limiter.clear()
    assert limiter.allow(1, 1, now=200.0) == (True, 0)


# ------------------------------------------------------------- alert matching


def test_split_keywords_and_matching():
    assert split_keywords("苹果, 香蕉 ，Orange；pear") == ["苹果", "香蕉", "orange", "pear"]
    assert split_keywords("") == []
    assert split_keywords(None) == []
    assert message_matches_keywords("今天买了苹果手机", ["苹果"]) is True
    assert message_matches_keywords("hello WORLD", ["world"]) is True
    assert message_matches_keywords("nothing here", ["比特币", "以太坊"]) is False
    assert message_matches_keywords("", ["a"]) is False
    assert message_matches_keywords("any text", []) is False
    assert saved_search_matches("Buy ETH now", "比特币,ETH") is True
    assert saved_search_matches("Buy BTC now", "比特币,以太坊") is False


def test_format_alert_notification_is_html_safe():
    channel = {"username": "demo", "title": "<script>x</script>"}
    messages = [
        {"msg_id": index, "posted_at": 1700000000, "text": "<img src=x onerror=1> 命中 " + str(index)}
        for index in range(1, 8)
    ]
    text = format_alert_notification("zh", channel, messages, extra=2, display_tz="Asia/Shanghai")
    assert "<script>" not in text
    assert "<img" not in text
    assert "&lt;script&gt;" in text
    assert "https://t.me/demo/1" in text
    assert "还有 2 条" in text
    assert text.count("https://t.me/demo/") == MAX_ALERT_MESSAGES_PER_NOTIFY
    assert "2023-11-15" in text
