"""Offline tests for app.crawler.parser.

All HTML comes from checked-in fixtures (tests/fixtures) or from small synthetic
snippets copied from real t.me preview markup; nothing touches the network.
"""

from __future__ import annotations

import pathlib

from app.crawler.parser import parse_channel_page

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"
TZ_DATE = "2024-01-01T00:00:00+00:00"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def channel_page(
    messages: str = "",
    *,
    title: str = "Test Channel",
    username: str = "testchan",
    description: str = "",
    counters=None,
    before=None,
    href_only_more: bool = False,
    with_history: bool = True,
) -> str:
    if counters is None:
        counters = [("subscribers", "1.5K"), ("photos", "2")]
    counters_html = "".join(
        '<div class="tgme_channel_info_counter"><span class="counter_value">%s</span> '
        '<span class="counter_type">%s</span></div>' % (value, kind)
        for kind, value in counters
    )
    more_html = ""
    if before is not None:
        if href_only_more:
            more_html = (
                '<a class="tme_messages_more js-messages_more" href="/s/%s?before=%d"></a>'
                % (username, before)
            )
        else:
            more_html = (
                '<a class="tme_messages_more js-messages_more" data-before="%d" '
                'href="/s/%s?before=%d"></a>' % (before, username, before)
            )
    info_html = ""
    if with_history:
        info_html = (
            '<div class="tgme_channel_info">'
            '<div class="tgme_channel_info_header">'
            '<i class="tgme_page_photo_image bgcolor4" data-content="T">'
            '<img src="https://cdn.example/avatar.jpg"/></i>'
            '<div class="tgme_channel_info_header_title_wrap">'
            '<div class="tgme_channel_info_header_title"><span dir="auto">%s</span></div>'
            "</div>"
            '<div class="tgme_channel_info_header_username"><a href="https://t.me/%s">@%s</a></div>'
            "</div>"
            '<div class="tgme_channel_info_description">%s</div>'
            '<div class="tgme_channel_info_counters">%s</div>'
            "</div>"
            '<section class="tgme_channel_history">%s</section>'
            "%s"
        ) % (title, username, username, description, counters_html, messages, more_html)
    return "<!DOCTYPE html><html><head></head><body>%s</body></html>" % info_html


def message_html(msg_id, inner: str = "", *, date=TZ_DATE, wrapper_classes="tgme_widget_message") -> str:
    date_html = ""
    if date:
        date_html = (
            '<div class="tgme_widget_message_footer">'
            '<div class="tgme_widget_message_info">'
            '<a class="tgme_widget_message_date" href="https://t.me/testchan/%d">'
            '<time class="time" datetime="%s">12:00</time></a>'
            "</div></div>" % (msg_id, date)
        )
    return '<div class="%s" data-post="testchan/%d">%s%s</div>' % (
        wrapper_classes,
        msg_id,
        inner,
        date_html,
    )


def text_block(text: str) -> str:
    return '<div class="tgme_widget_message_text js-message_text" dir="auto">%s</div>' % text


# ---------------------------------------------------------------------------
# Real fixtures
# ---------------------------------------------------------------------------


def test_telegram_fixture_channel_metadata() -> None:
    channel = parse_channel_page(read_fixture("channel_telegram.html"), "telegram")

    assert channel.username == "telegram"
    assert channel.title == "Telegram News"
    assert channel.subscribers == 9_020_000
    assert channel.counters == {"photos": "16", "videos": "228", "links": "378"}
    assert channel.description.startswith("The official Telegram on Telegram")
    assert channel.avatar_url.startswith("https://cdn")
    assert channel.is_public is True
    assert channel.available is True
    assert channel.error is None


def test_telegram_fixture_messages_and_pagination() -> None:
    channel = parse_channel_page(read_fixture("channel_telegram.html"), "@telegram")

    assert len(channel.messages) == 20
    assert [item.msg_id for item in channel.messages] == list(range(441, 461))
    assert channel.next_before == 441
    assert all(item.posted_at > 0 for item in channel.messages)
    first = channel.messages[0]
    assert first.msg_id == 441
    assert first.posted_at == 1778774911
    assert "Bot-to-Bot Communication." in first.text
    assert first.views == 1_780_000


def test_telegram_fixture_media() -> None:
    channel = parse_channel_page(read_fixture("channel_telegram.html"), "telegram")
    media = [item.media_type for item in channel.messages]

    assert media.count("video") == 13
    assert media.count("photo") == 3
    video = next(item for item in channel.messages if item.media_type == "video")
    assert video.media_url is not None and video.media_url.startswith("https://")
    assert video.thumb_url is not None and video.thumb_url.startswith("https://")
    assert video.duration_seconds == 6
    photo = next(item for item in channel.messages if item.media_type == "photo")
    assert photo.media_url is not None and photo.media_url.startswith("https://")
    assert photo.thumb_url == photo.media_url


def test_telegram_fixture_link_preview() -> None:
    channel = parse_channel_page(read_fixture("channel_telegram.html"), "telegram")
    previews = [item for item in channel.messages if item.link_url]

    assert len(previews) == 4
    assert all(item.media_type is None for item in previews)
    blog = next(item for item in previews if item.msg_id == 445)
    assert blog.link_url == "https://telegram.org/blog/ai-bot-revolution-11-new-features"
    assert "Guest AI Bots" in blog.link_title
    assert blog.link_description
    assert blog.link_image.startswith("https://")


def test_telegram_fixture_html_is_sanitised() -> None:
    channel = parse_channel_page(read_fixture("channel_telegram.html"), "telegram")
    first = channel.messages[0]

    assert first.html.startswith("<b>Bot-to-Bot Communication.</b>")
    assert "<br>" in first.html
    assert "onclick" not in first.html
    assert "style=" not in first.html
    assert "class=" not in first.html
    assert "javascript:" not in first.html
    assert 'rel="noopener noreferrer"' in first.html
    assert 'target="_blank"' in first.html
    assert '<a href="https://t.me/telegram/440"' in first.html
    assert "&lt;" not in first.html


def test_durov_fixture_reply_and_forward_fields() -> None:
    channel = parse_channel_page(read_fixture("channel_durov.html"), "durov")

    assert channel.title == "Pavel Durov"
    assert len(channel.messages) == 20
    assert channel.next_before == 559

    reply = next(item for item in channel.messages if item.reply_to_msg_id == 572)
    assert reply.msg_id == 573
    assert reply.text.startswith("💰 He actually paid")
    # the reply quote's text must not leak into the message body
    assert "Someone offered me" not in reply.text
    assert '"forwarded_from"' not in reply.html
    assert channel.messages[0].views == 2_460_000


def test_notfound_fixture_is_unavailable() -> None:
    channel = parse_channel_page(read_fixture("channel_notfound.html"), "this_channel_does_not_exist_zzz_999")

    assert channel.available is False
    assert channel.is_public is False
    assert channel.error == "not_found"
    assert channel.messages == []
    assert channel.next_before is None


# ---------------------------------------------------------------------------
# Synthetic pages
# ---------------------------------------------------------------------------


def test_description_br_converted_to_newline() -> None:
    html = channel_page(description="Line one<br/>Line two<br><br>Line three")
    channel = parse_channel_page(html, "testchan")
    assert channel.description == "Line one\nLine two\n\nLine three"


def test_private_landing_page_is_recognised() -> None:
    html = (
        "<!DOCTYPE html><html><body>"
        '<div class="tgme_page">'
        '<div class="tgme_page_photo"><i class="tgme_page_photo_image">'
        '<img src="https://cdn.example/private.jpg"/></i></div>'
        '<div class="tgme_page_title"><span dir="auto">Private Channel</span></div>'
        '<div class="tgme_page_extra">1 234 subscribers</div>'
        '<div class="tgme_page_description">Members only</div>'
        '<div class="tgme_page_action"><a href="tg://resolve?domain=privatechan">View in Telegram</a></div>'
        "</div></body></html>"
    )
    channel = parse_channel_page(html, "privatechan")

    assert channel.available is True
    assert channel.is_public is False
    assert channel.error == "private"
    assert channel.title == "Private Channel"
    assert channel.subscribers == 1234
    assert channel.avatar_url == "https://cdn.example/private.jpg"


def test_synthetic_media_types() -> None:
    inner = "".join(
        [
            message_html(
                10,
                '<a class="tgme_widget_message_document_wrap" href="https://t.me/testchan/10">'
                '<div class="tgme_widget_message_document">'
                '<div class="tgme_widget_message_document_title">file.pdf</div>'
                '<div class="tgme_widget_message_document_extra">1 MB</div>'
                "</div></a>",
            ),
            message_html(
                11,
                '<a class="tgme_widget_message_audio_player" href="https://t.me/testchan/11">'
                '<i class="tgme_widget_message_audio_thumb" '
                'style="background-image:url(\'https://cdn.example/audio.jpg\')"></i>'
                '<audio src="https://cdn.example/song.mp3"></audio></a>',
            ),
            message_html(
                12,
                '<a class="tgme_widget_message_voice_player" href="https://t.me/testchan/12">'
                '<audio src="https://cdn.example/voice.ogg"></audio></a>',
            ),
            message_html(
                13,
                '<div class="tgme_widget_message_sticker_wrap">'
                '<i class="tgme_widget_message_sticker js-sticker_image" '
                'data-webp="https://cdn.example/sticker.webp" '
                'style="background-image:url(\'data:image/svg+xml;base64,AAAA\')">'
                "</i></div>",
            ),
            message_html(
                14,
                '<div class="tgme_widget_message_poll">'
                '<div class="tgme_widget_message_poll_question">Pick one</div>'
                '<div class="tgme_widget_message_poll_type">Anonymous Poll</div>'
                "</div>",
            ),
            message_html(
                15,
                '<a class="tgme_widget_message_location_wrap" href="https://maps.google.com/maps?q=1,2">'
                '<div class="tgme_widget_message_location" '
                'style="background-image:url(\'https://static-maps.example/map.png\')"></div></a>',
            ),
            message_html(
                16,
                '<div class="tgme_widget_message_contact">'
                '<a href="https://t.me/contactuser">Contact</a>'
                '<div class="tgme_widget_message_contact_name">Someone</div>'
                "</div>",
            ),
        ]
    )
    channel = parse_channel_page(channel_page(inner), "testchan")
    by_id = {item.msg_id: item for item in channel.messages}

    assert by_id[10].media_type == "document"
    assert by_id[10].media_url == "https://t.me/testchan/10"
    assert by_id[11].media_type == "audio"
    assert by_id[11].media_url == "https://cdn.example/song.mp3"
    assert by_id[11].thumb_url == "https://cdn.example/audio.jpg"
    assert by_id[12].media_type == "voice"
    assert by_id[12].media_url == "https://cdn.example/voice.ogg"
    assert by_id[13].media_type == "sticker"
    assert by_id[13].media_url == "https://cdn.example/sticker.webp"
    assert by_id[14].media_type == "poll"
    assert by_id[15].media_type == "location"
    assert by_id[15].media_url.startswith("https://maps.google.com/")
    assert by_id[15].thumb_url == "https://static-maps.example/map.png"
    assert by_id[16].media_type == "contact"
    assert by_id[16].media_url == "https://t.me/contactuser"


def test_synthetic_reply_and_forward() -> None:
    reply_inner = (
        text_block("My reply body")
        + '<a class="tgme_widget_message_reply" href="https://t.me/testchan/8">'
        '<span class="tgme_widget_message_author_name">Author</span>'
        + text_block("quoted text")
        + "</a>"
    )
    forward_named = (
        '<div class="tgme_widget_message_forwarded_from accent_color">'
        'Forwarded from <span class="tgme_widget_message_forwarded_from_name">'
        '<span dir="auto">Source Channel</span></span></div>'
        '<div class="tgme_widget_message_forwarded_from_name">Source Channel</div>'
        + text_block("forwarded body")
    )
    forward_hidden = (
        '<div class="tgme_widget_message_forwarded_from accent_color">'
        "Forwarded from&nbsp;"
        '<span class="tgme_widget_message_forwarded_from_name"><span dir="auto"></span></span>'
        "</div>"
        + text_block("hidden forward")
    )
    reply_only_inner = (
        '<a class="tgme_widget_message_reply" href="https://t.me/testchan/7">'
        + text_block("quoted only")
        + "</a>"
    )
    inner = (
        message_html(20, reply_inner)
        + message_html(21, forward_named)
        + message_html(22, forward_hidden)
        + message_html(23, reply_only_inner)
    )
    channel = parse_channel_page(channel_page(inner), "testchan")
    by_id = {item.msg_id: item for item in channel.messages}

    assert by_id[20].reply_to_msg_id == 8
    assert by_id[20].text == "My reply body"
    assert "quoted text" not in by_id[20].html
    assert by_id[21].forwarded_from == "Source Channel"
    assert by_id[22].forwarded_from is None
    assert by_id[23].reply_to_msg_id == 7
    assert by_id[23].text == ""
    assert by_id[23].html == ""


def test_synthetic_pinned_and_service_messages_skipped() -> None:
    inner = (
        message_html(30, text_block("normal"), wrapper_classes="tgme_widget_message")
        + message_html(31, text_block("pinned"), wrapper_classes="tgme_widget_message tgme_widget_message_pinned")
        + message_html(32, text_block("pinned too")).replace(
            'class="tgme_widget_message"', 'class="tgme_widget_message" data-pinned="1"'
        )
        + message_html(
            33,
            text_block("Channel created"),
            wrapper_classes="tgme_widget_message service_message",
        )
        + message_html(34, '<div class="tgme_widget_message_service">service</div>')
        + '<div class="tgme_widget_message" data-post="testchan/not-a-number">'
        + text_block("bad id")
        + "</div>"
        + '<div class="tgme_widget_message">' + text_block("no data post") + "</div>"
    )
    channel = parse_channel_page(channel_page(inner), "testchan")
    by_id = {item.msg_id: item for item in channel.messages}

    assert sorted(by_id) == [30, 31, 32]
    assert by_id[30].is_pinned is False
    assert by_id[31].is_pinned is True
    assert by_id[32].is_pinned is True


def test_synthetic_counters_and_pagination() -> None:
    inner = message_html(
        40,
        text_block("counted")
        + '<span class="tgme_widget_message_views">1.2K</span>'
        + '<span class="tgme_widget_message_replies">12 replies</span>'
        + '<span class="tgme_widget_message_forwards">3 forwards</span>',
    )
    channel = parse_channel_page(channel_page(inner, before=123), "testchan")
    assert channel.next_before == 123
    item = channel.messages[0]
    assert item.views == 1200
    assert item.replies == 12
    assert item.forwards == 3

    href_only = parse_channel_page(
        channel_page(inner, before=77, href_only_more=True), "testchan"
    )
    assert href_only.next_before == 77
    assert parse_channel_page(channel_page(inner), "testchan").next_before is None


def test_posted_at_sequence_fallback() -> None:
    inner = (
        message_html(50, text_block("first"), date="2024-02-01T00:00:00+00:00")
        + message_html(51, text_block("no date"), date=None)
        + message_html(52, text_block("third"), date="2024-02-03T00:00:00+00:00")
    )
    channel = parse_channel_page(channel_page(inner), "testchan")
    by_id = {item.msg_id: item for item in channel.messages}

    assert by_id[50].posted_at == by_id[51].posted_at
    assert by_id[51].posted_at < by_id[52].posted_at

    leading = (
        message_html(60, text_block("leading"), date=None)
        + message_html(61, text_block("dated"), date="2024-03-01T00:00:00+00:00")
    )
    channel = parse_channel_page(channel_page(leading), "testchan")
    leading_item = next(item for item in channel.messages if item.msg_id == 60)
    assert leading_item.posted_at > 0


def test_html_sanitiser_blocks_xss() -> None:
    hostile = (
        "<b>safe</b>"
        "<script>alert(1)</script>"
        '<a href="javascript:alert(1)" onclick="steal()">bad link</a>'
        '<a href="https://example.com/x" onclick="steal()" style="color:red" rel="opener" '
        'target="_self" data-x="1">good link</a>'
        '<img src="x" onerror="alert(1)"/>'
        '<span style="color:red" class="evil" onclick="steal()">span text</span>'
        "<unknown-tag>unknown text</unknown-tag>"
        '<iframe src="https://evil.example"></iframe>'
    )
    channel = parse_channel_page(channel_page(message_html(70, text_block(hostile))), "testchan")
    html = channel.messages[0].html

    assert "alert(1)" not in html
    assert "javascript:" not in html
    assert "onclick" not in html
    assert "onerror" not in html
    assert "style=" not in html
    assert "class=" not in html
    assert "iframe" not in html
    assert "steal()" not in html
    assert "<b>safe</b>" in html
    assert "<span>span text</span>" in html
    assert "bad link" in html
    assert '<a href="https://example.com/x" rel="noopener noreferrer" target="_blank">good link</a>' in html
    assert "unknown text" in html


def test_html_sanitiser_keeps_formatting_and_resolves_links() -> None:
    body = (
        "<strong>bold</strong><i>italic</i><u>under</u><s>strike</s>"
        "<code>code</code><blockquote>quote</blockquote>"
        '<a href="/telegram/1">relative link</a>'
        '<a href="//example.com/page">protocol relative</a>'
        "line<br/>break"
    )
    channel = parse_channel_page(channel_page(message_html(71, text_block(body))), "testchan")
    html = channel.messages[0].html

    assert "<strong>bold</strong>" in html
    assert "<i>italic</i>" in html
    assert "<u>under</u>" in html
    assert "<s>strike</s>" in html
    assert "<code>code</code>" in html
    assert "<blockquote>quote</blockquote>" in html
    assert '<a href="https://t.me/telegram/1"' in html
    assert '<a href="https://example.com/page"' in html
    assert "line<br>break" in html


def test_emoji_converted_to_plain_character() -> None:
    body = (
        '<tg-emoji emoji-id="123"><i class="emoji" '
        'style="background-image:url(\'//telegram.org/img/emoji/40/F09F918D.png\')">'
        "<b>👍</b></i></tg-emoji> hello "
        '<i class="emoji" style="background-image:url(\'//telegram.org/img/emoji/40/E2AD90.png\')">'
        "<b>⭐</b></i>"
    )
    channel = parse_channel_page(channel_page(message_html(72, text_block(body))), "testchan")
    item = channel.messages[0]

    assert "👍" in item.text
    assert "⭐" in item.text
    assert "👍" in item.html
    assert "background-image" not in item.html
    assert "tg-emoji" not in item.html


def test_plain_text_whitespace_is_normalised() -> None:
    body = "  lots    of\n\n   space   "
    channel = parse_channel_page(channel_page(message_html(73, text_block(body))), "testchan")
    assert channel.messages[0].text == "lots of space"


def test_empty_and_malformed_input_do_not_raise() -> None:
    assert parse_channel_page("", "x").error == "empty"
    assert parse_channel_page(None, "x").error == "empty"

    garbage = parse_channel_page("<html><body><p>not a channel</p>", "x")
    assert garbage.available is False
    assert garbage.error == "not_found"
    assert garbage.messages == []

    broken_message = parse_channel_page(
        channel_page(message_html(80, text_block("ok")) + '<div class="tgme_widget_message"'),
        "testchan",
    )
    assert any(item.msg_id == 80 for item in broken_message.messages)


def test_channel_username_normalisation() -> None:
    # The username in the channel info header wins over the requested value.
    channel = parse_channel_page(channel_page(), "https://t.me/TestChan")
    assert channel.username == "testchan"

    # A landing page has no username block, so the requested value is normalised.
    landing = (
        '<div class="tgme_page"><div class="tgme_page_title">X</div>'
        '<div class="tgme_page_action"><a href="tg://resolve?domain=TestChan">Open</a></div></div>'
    )
    private = parse_channel_page(landing, "https://t.me/TestChan")
    assert private.username == "TestChan"
