"""Search tokenizer, query parsing and FTS behaviour."""

from __future__ import annotations

import time

from app.search import SearchService, parse_query, tokenize_for_index
from tests.conftest import add_message


def test_tokenizer_chinese_bigrams():
    tokens = tokenize_for_index("人工智能").split()
    assert tokens == ["人工", "工智", "智能"]


def test_tokenizer_mixed_text():
    tokens = tokenize_for_index("OpenAI 发布 GPT-5 模型").split()
    assert "openai" in tokens
    assert "gpt" in tokens
    assert "发布" in tokens
    assert "5" in tokens


def test_parse_query_filters():
    parsed = parse_query('AI channel:technews has:photo after:2026-01-01 -广告 "machine learning"')
    assert "technews" in parsed.filters.channels
    assert parsed.filters.has_media is False
    assert "photo" in parsed.filters.media_types
    assert parsed.filters.after is not None
    assert "广告" in parsed.exclude_terms
    assert parsed.ts_query
    assert "'ai':*" in parsed.ts_query
    assert "'machine' <-> 'learning'" in parsed.ts_query


def test_parse_query_negative_expression():
    parsed = parse_query("人工智能 -广告")
    expression = parsed.ts_query or ""
    assert "'人工' <-> '工智' <-> '智能'" in expression
    assert "广告" in parsed.exclude_terms


def test_search_chinese_substring(db, runtime, repo, sample_channel):
    channel_id = sample_channel["id"]
    add_message(repo, channel_id, 1, "人工智能正在改变世界，机器学习和深度学习是热门话题。")
    add_message(repo, channel_id, 2, "OpenAI releases new reasoning model")
    add_message(repo, channel_id, 3, "新闻速递：今天的科技新闻汇总")
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    assert service.search("人工智能", per_page=10)["total"] == 1
    assert service.search("智能", per_page=10)["total"] == 1
    assert service.search("新闻", per_page=10)["total"] == 1
    result = service.search("openai", per_page=10)
    assert result["total"] == 1
    assert result["items"][0]["snippet_html"].count("<mark>") >= 1


def test_search_short_single_char_falls_back_to_like(db, runtime, repo, sample_channel):
    add_message(repo, sample_channel["id"], 1, "新闻速递：今天的科技新闻汇总")
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    result = service.search("闻", per_page=10)
    assert result["total"] == 1


def test_search_phrase_requires_adjacency(db, runtime, repo, sample_channel):
    channel_id = sample_channel["id"]
    add_message(repo, channel_id, 1, "中国人民")
    add_message(repo, channel_id, 2, "中国的 人民")
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    result = service.search("中国人民", per_page=10)
    assert result["total"] == 1
    assert result["items"][0]["msg_id"] == 1


def test_search_filters(db, runtime, repo, sample_channel):
    channel_id = sample_channel["id"]
    add_message(repo, channel_id, 1, "photo message about cat", media_type="photo", views=5000)
    add_message(repo, channel_id, 2, "plain text message about cat", views=10)
    add_message(repo, channel_id, 3, "video message about cat", media_type="video", duration_seconds=65)
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    assert service.search("cat has:photo", per_page=10)["total"] == 1
    assert service.search("cat min_views:1000", per_page=10)["total"] == 1
    assert service.search("cat", media="photo", per_page=10)["total"] == 1
    assert service.search("cat", media="text", per_page=10)["total"] == 1
    video = service.search("cat", media="video", per_page=10)
    assert video["total"] == 1
    assert video["items"][0]["duration_seconds"] == 65


def test_search_dedupes_exactly_identical_cross_channel_content(db, runtime, repo, sample_channel):
    other, _ = repo.channels.add("other_channel")
    third, _ = repo.channels.add("third_channel")
    add_message(repo, sample_channel["id"], 1, "跨频道重复内容")
    add_message(repo, other["id"], 2, "跨频道重复内容")
    add_message(repo, third["id"], 3, "跨频道重复内容", media_type="photo")
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    deduped = service.search("跨频道", per_page=10)
    assert deduped["total"] == 2
    assert len(deduped["items"]) == 2
    # Any content/media difference keeps a separate result.
    runtime.update({"cross_channel_dedupe": "0"})
    all_rows = service.search("跨频道", per_page=10)
    assert all_rows["total"] == 3


def test_search_channel_filter_and_sort(db, runtime, repo, sample_channel):
    channel_id = sample_channel["id"]
    now = int(time.time())
    add_message(repo, channel_id, 1, "alpha older", posted_at=now - 100)
    add_message(repo, channel_id, 2, "alpha newer", posted_at=now)
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    newest = service.search("alpha", per_page=10, sort="newest")
    assert [item["msg_id"] for item in newest["items"]] == [2, 1]
    filtered = service.search("alpha", per_page=10, channel="technews")
    assert filtered["total"] == 2
    other = service.search("alpha", per_page=10, channel="unknown")
    assert other["total"] == 0


def test_search_pagination_and_logging(db, runtime, repo, sample_channel):
    channel_id = sample_channel["id"]
    for index in range(5):
        add_message(repo, channel_id, index + 1, "分页测试 第%d条" % index)
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    page1 = service.search("分页测试", page=1, per_page=2)
    assert page1["total"] == 5
    assert page1["pages"] == 3
    assert len(page1["items"]) == 2
    assert db.scalar("SELECT COUNT(*) FROM search_logs", default=0) >= 1
