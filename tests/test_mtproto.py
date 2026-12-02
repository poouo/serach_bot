"""Tests for the optional MTProto user-account crawler."""

from datetime import datetime, timezone
from types import SimpleNamespace

from app.crawler.mtproto import _mask_phone, message_to_parsed

POSTED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def test_message_to_parsed_maps_common_fields():
    message = SimpleNamespace(
        id=42,
        message="hello <world>\nsecond line",
        text="hello <world>\nsecond line",
        date=POSTED,
        edit_date=POSTED,
        views=123,
        forwards=4,
        replies=SimpleNamespace(replies=5),
        reply_to_msg_id=7,
        pinned=True,
        action=None,
        forward=SimpleNamespace(from_name="source channel"),
        web_preview=None,
        media=None,
        photo=None,
        video=None,
        video_note=None,
        voice=None,
        audio=None,
        sticker=None,
        poll=None,
        geo=None,
        geo_live=None,
        contact=None,
        document=None,
    )
    parsed = message_to_parsed(message, "demo_channel")
    assert parsed is not None
    assert parsed.msg_id == 42
    assert parsed.posted_at == int(POSTED.timestamp())
    assert parsed.text == "hello <world>\nsecond line"
    assert "&lt;world&gt;" in parsed.html
    assert parsed.views == 123
    assert parsed.forwards == 4
    assert parsed.replies == 5
    assert parsed.reply_to_msg_id == 7
    assert parsed.forwarded_from == "source channel"
    assert parsed.is_pinned is True
    assert parsed.edited_at == int(POSTED.timestamp())


def test_message_to_parsed_skips_service_and_empty_messages():
    assert message_to_parsed(SimpleNamespace(action=object()), "demo") is None
    empty = SimpleNamespace(action=None, message="", text="", media=None, photo=None)
    assert message_to_parsed(empty, "demo") is None


def test_message_to_parsed_keeps_media_only_posts():
    message = SimpleNamespace(
        id=7,
        message="",
        text="",
        date=POSTED,
        edit_date=None,
        action=None,
        media=None,
        photo=object(),
        views=None,
        forwards=None,
        replies=None,
        pinned=False,
    )
    parsed = message_to_parsed(message, "demo")
    assert parsed is not None
    assert parsed.media_type == "photo"
    assert parsed.text == ""


def test_message_to_parsed_reads_video_duration():
    message = SimpleNamespace(
        id=8,
        message="video caption",
        text="video caption",
        date=POSTED,
        edit_date=None,
        action=None,
        media=None,
        photo=None,
        video=SimpleNamespace(duration=65),
        video_note=None,
        voice=None,
        audio=None,
        sticker=None,
        poll=None,
        geo=None,
        geo_live=None,
        contact=None,
        document=None,
    )
    parsed = message_to_parsed(message, "demo")
    assert parsed is not None
    assert parsed.media_type == "video"
    assert parsed.duration_seconds == 65


def test_mask_phone():
    assert _mask_phone("+8613800001234") == "+*********1234"
    assert _mask_phone("") == ""
