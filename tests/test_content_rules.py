"""Content rules, hidden messages and admin bulk data management."""

from __future__ import annotations

import time

from app.content_filter import ContentFilter
from app.search import SearchService
from tests.conftest import add_message


def test_content_rule_crud(repo):
    rule_id = repo.content_rules.add(name="广告", pattern="广告", match_type="keyword", action="reject")
    assert rule_id > 0
    rules = repo.content_rules.list()
    assert len(rules) == 1
    assert rules[0]["pattern"] == "广告"
    repo.content_rules.update(rule_id, action="hide")
    assert repo.content_rules.get(rule_id)["action"] == "hide"
    repo.content_rules.increment_hits([rule_id, rule_id])
    assert repo.content_rules.get(rule_id)["hit_count"] == 1
    assert repo.content_rules.delete(rule_id) is True
    assert repo.content_rules.list() == []


def test_content_filter_engine(repo):
    repo.content_rules.add(name="ad", pattern="广告", action="reject")
    repo.content_rules.add(name="spam", pattern=r"https?://spam\.example", match_type="regex", action="hide")
    content_filter = ContentFilter(repo)
    assert content_filter.check("这里有广告").action == "reject"
    assert content_filter.check("正常内容").action is None
    verdict = content_filter.check("访问 https://spam.example/x 看看")
    assert verdict.action == "hide"
    assert verdict.rule_ids
    # Reject rules take precedence over hide rules.
    both = content_filter.check("广告 https://spam.example")
    assert both.action == "reject"


def test_keyword_rules_support_pipe_or(repo):
    repo.content_rules.add(name="ads", pattern="广告|推广|加微信", action="hide")
    content_filter = ContentFilter(repo)
    assert content_filter.check("这里有广告").action == "hide"
    assert content_filter.check("欢迎推广一下").action == "hide"
    assert content_filter.check("请加微信领取").action == "hide"
    assert content_filter.check("正常内容").action is None


def test_invalid_regex_rule_is_ignored(repo):
    repo.content_rules.add(name="bad", pattern="([", match_type="regex", action="reject")
    content_filter = ContentFilter(repo)
    assert content_filter.check("anything").action is None


def test_hidden_messages_are_search_only_for_admins(db, runtime, repo, sample_channel):
    channel_id = sample_channel["id"]
    add_message(repo, channel_id, 1, "visible content about python")
    add_message(repo, channel_id, 2, "hidden content about python")
    rows = repo.messages.list_admin(q="python")
    hidden_row = next(row for row in rows if row["msg_id"] == 2)
    assert repo.messages.bulk_set_hidden([hidden_row["id"]], True) == 1
    service = SearchService(db, runtime, display_tz="Asia/Shanghai")
    result = service.search("python", per_page=20)
    assert result["total"] == 1
    assert result["items"][0]["msg_id"] == 1
    # The admin content manager still sees the hidden message.
    admin_rows = repo.messages.list_admin(hidden=True)
    assert len(admin_rows) == 1
    assert admin_rows[0]["msg_id"] == 2


def test_admin_bulk_delete_and_purge(repo, sample_channel):
    channel_id = sample_channel["id"]
    for index in range(5):
        add_message(repo, channel_id, index + 1, "bulk test message %d" % index)
    rows = repo.messages.list_admin()
    assert len(rows) == 5
    assert repo.messages.bulk_delete([rows[0]["id"]]) == 1
    assert repo.messages.count() == 4
    deleted = repo.messages.purge(action="delete", q="bulk test message")
    assert deleted == 4
    assert repo.messages.count() == 0
    assert repo.channels.get(channel_id)["message_count"] == 0


def test_admin_purge_by_channel_and_date(repo, sample_channel):
    channel_id = sample_channel["id"]
    now = int(time.time())
    add_message(repo, channel_id, 1, "old alpha", posted_at=now - 10 * 86400)
    add_message(repo, channel_id, 2, "new alpha", posted_at=now)
    hidden_count = repo.messages.purge(action="hide", channel="technews", date_from=now - 86400)
    assert hidden_count == 1
    assert repo.messages.count_admin(hidden=True) == 1
    assert repo.messages.count_admin(hidden=False) == 1


def test_content_filter_applies_during_crawl(db, runtime, repo, sample_channel):
    # Covered end-to-end in test_crawler_service; here only verify rule state caching.
    repo.content_rules.add(name="广告", pattern="广告", action="reject")
    content_filter = ContentFilter(repo, ttl=60)
    assert content_filter.check("这是广告").action == "reject"
    repo.content_rules.add(name="新规则", pattern="新规则", action="hide", enabled=True)
    content_filter.invalidate()
    assert content_filter.check("命中新规则").action == "hide"
