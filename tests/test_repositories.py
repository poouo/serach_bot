"""Repository layer behaviour."""

from __future__ import annotations

import time

from tests.conftest import add_message


def test_channel_add_and_duplicate(repo):
    channel, created = repo.channels.add("ExampleChannel", title="示例")
    assert created is True
    same, created_again = repo.channels.add("examplechannel", title="示例2")
    assert created_again is False
    assert same["id"] == channel["id"]
    assert repo.channels.count() == 1


def test_channel_bulk_add(repo):
    result = repo.channels.bulk_add(["a_channel", "b_channel", "https://t.me/c_channel"], source="import")
    assert len(result["added"]) == 3
    assert result["existing"] == []


def test_channel_due_and_crawl_records(repo):
    channel, _ = repo.channels.add("due_channel", next_crawl_at=0)
    assert [item["id"] for item in repo.channels.due(int(time.time()), 10)] == [channel["id"]]
    repo.channels.record_success(
        channel["id"], now=int(time.time()), duration_ms=123, next_crawl_at=int(time.time()) + 600, messages_new=2
    )
    updated = repo.channels.get(channel["id"])
    assert updated["status"] == "ok"
    assert updated["success_count"] == 1
    repo.channels.record_error(channel["id"], now=int(time.time()), error="boom", next_crawl_at=0)
    failed = repo.channels.get(channel["id"])
    assert failed["status"] == "error"
    assert failed["error_count"] == 1
    assert "boom" in failed["last_error"]


def test_messages_upsert_and_dedupe(repo, sample_channel):
    channel_id = sample_channel["id"]
    first = add_message(repo, channel_id, 1, "hello world", views=10)
    assert first["new"] == 1
    assert repo.messages.count(channel_id) == 1
    second = add_message(repo, channel_id, 1, "hello world changed", views=11)
    assert second["new"] == 0
    assert second["updated"] == 1
    assert repo.messages.count(channel_id) == 1
    channel = repo.channels.get(channel_id)
    assert channel["message_count"] == 1
    assert channel["newest_msg_id"] == 1


def test_message_delete_refresh(repo, sample_channel):
    channel_id = sample_channel["id"]
    add_message(repo, channel_id, 1, "to delete")
    message = repo.messages.recent(1)[0]
    assert repo.messages.delete(message["id"]) is True
    repo.channels.refresh_counts(channel_id)
    assert repo.messages.count(channel_id) == 0
    assert repo.channels.get(channel_id)["message_count"] == 0


def test_delete_channel_cascades(repo, sample_channel):
    channel_id = sample_channel["id"]
    add_message(repo, channel_id, 1, "cascade")
    assert repo.channels.delete(channel_id) is True
    assert repo.messages.count(channel_id) == 0


def test_retention_cleanup(repo, sample_channel):
    channel_id = sample_channel["id"]
    now = int(time.time())
    add_message(repo, channel_id, 1, "old message", posted_at=now - 30 * 86400)
    add_message(repo, channel_id, 2, "new message", posted_at=now)
    deleted = repo.messages.delete_older_than(now - 7 * 86400)
    assert deleted == 1
    assert repo.messages.count(channel_id) == 1
    assert repo.channels.get(channel_id)["oldest_msg_id"] == 2


def test_users_touch_and_settings(repo):
    user = repo.users.touch(123456, username="tester", first_name="Test")
    assert user["language"] == "zh"
    repo.users.update_settings(123456, language="en", results_per_page=10, hide_nsfw=True)
    updated = repo.users.get(123456)
    assert updated["language"] == "en"
    assert updated["results_per_page"] == 10
    assert updated["hide_nsfw"] == 1
    repo.users.set_blocked(123456, True)
    assert repo.users.get(123456)["is_blocked"] == 1


def test_api_tokens(repo):
    from app.utils import hash_api_token

    token_id = repo.api_tokens.create("test", hash_api_token("secret-token"), "secret-toke...")
    row = repo.api_tokens.verify(hash_api_token("secret-token"))
    assert row is not None
    assert row["id"] == token_id
    assert repo.api_tokens.verify(hash_api_token("wrong")) is None
    assert repo.api_tokens.delete(token_id) is True


def test_discoveries(repo):
    added = repo.discoveries.record(["newchannel", "otherchannel"], source_channel_id=1, source_username="source")
    assert added == 2
    repo.discoveries.record(["newchannel"], source_channel_id=1, source_username="source")
    rows = repo.discoveries.list(status="new")
    assert len(rows) == 2
    assert rows[0]["seen_count"] == 2
    repo.discoveries.set_status("newchannel", "ignored")
    assert repo.discoveries.count("new") == 1


def test_saved_searches(repo):
    ok, reason = repo.saved_searches.add(1, "人工智能")
    assert ok and reason == "ok"
    ok2, _ = repo.saved_searches.add(1, "人工智能")
    assert ok2 is False
    assert len(repo.saved_searches.list_for_user(1)) == 1
    assert repo.saved_searches.remove(1, "人工智能") is True


def test_dashboard_stats(repo, sample_channel):
    add_message(repo, sample_channel["id"], 1, "dashboard")
    data = repo.dashboard()
    assert data["messages"] == 1
    assert data["channels"]["total"] == 1
    assert "crawl" in data
