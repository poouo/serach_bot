"""Storage-level normalized content dedupe tests."""

from __future__ import annotations

from app.content_dedupe import apply_existing_dedupe, content_fingerprint, normalize_content
from tests.conftest import add_message


def test_normalize_content_ignores_only_formatting():
    assert normalize_content("  Hello\u200b   World  ") == "Hello World"
    assert content_fingerprint("Hello   World") == content_fingerprint("Hello World")
    assert content_fingerprint("Hello World") != content_fingerprint("Hello World!")


def test_existing_dedupe_hides_cross_channel_duplicates(db, repo):
    first, _ = repo.channels.add("dedupe_a")
    second, _ = repo.channels.add("dedupe_b")
    text = "跨频道重复内容测试消息"
    add_message(repo, first["id"], 1, text)
    add_message(repo, first["id"], 2, text)  # same channel: keep with cross_channel_only
    add_message(repo, second["id"], 1, text)
    stats = apply_existing_dedupe(db, cross_channel_only=True, min_chars=1)
    assert stats["duplicates"] == 1
    assert stats["hidden"] == 1
    rows = repo.messages.list_admin(q="跨频道重复", limit=10)
    hidden = [row for row in rows if row["hidden"]]
    assert len(hidden) == 1
    assert hidden[0]["channel_id"] == second["id"]


def test_existing_dedupe_can_delete_all_duplicates(db, repo):
    first, _ = repo.channels.add("dedupe_c")
    second, _ = repo.channels.add("dedupe_d")
    text = "完全重复的内容用于删除测试"
    add_message(repo, first["id"], 1, text)
    add_message(repo, second["id"], 1, text)
    stats = apply_existing_dedupe(
        db,
        delete_duplicates=True,
        cross_channel_only=False,
        min_chars=1,
    )
    assert stats["deleted"] == 1
    assert repo.messages.count(first["id"]) == 1
    assert repo.messages.count(second["id"]) == 0
