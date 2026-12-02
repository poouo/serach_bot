"""Administrator-managed blocked search terms."""

from __future__ import annotations

import pytest

from app.search import SearchService
from app.search_guard import BlockedSearchError, blocked_search_terms, match_blocked_term
from tests.conftest import add_message


def test_blocked_terms_parsing():
    raw = "# comment\n\n广告\nre:加\\s*微信\nexact:完整查询\n"
    assert blocked_search_terms(raw) == ["广告", r"re:加\s*微信", "exact:完整查询"]


def test_plain_keyword_match_is_case_insensitive():
    raw = "广告\nSpam"
    assert match_blocked_term("看看广告内容", raw) == "广告"
    assert match_blocked_term("buy SPAM now", raw) == "Spam"
    assert match_blocked_term("正常内容", raw) is None
    assert match_blocked_term("", raw) is None


def test_regex_and_exact_rules():
    raw = "re:(?i)加\\s*微信\nexact:完整查询"
    assert match_blocked_term("老师加 微信", raw) is not None
    assert match_blocked_term("完整查询", raw) == "exact:完整查询"
    assert match_blocked_term("这不是完整查询啊", raw) is None
    # Invalid regex lines are ignored rather than breaking every search.
    assert match_blocked_term("anything", "re:([") is None


def test_blocked_terms_apply_to_bot_and_api_only(db, runtime, repo, sample_channel):
    add_message(repo, sample_channel["id"], 1, "广告内容可以搜索到")
    runtime.update({"blocked_search_terms": "广告\nre:加\\s*微信"})
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    with pytest.raises(BlockedSearchError):
        service.search("广告", source="bot")
    with pytest.raises(BlockedSearchError):
        service.search("加微信", source="api")
    # Admin web console bypasses query blocking so moderators can audit content.
    result = service.search("广告", source="web")
    assert result["total"] == 1
    # Non-blocked queries still work for users.
    assert service.search("内容", source="bot")["total"] == 1


def test_disabled_when_setting_empty(db, runtime, repo, sample_channel):
    add_message(repo, sample_channel["id"], 1, "普通消息")
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    assert service.search("普通", source="bot")["total"] == 1
