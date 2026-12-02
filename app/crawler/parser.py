"""Parser for anonymous Telegram channel preview pages (https://t.me/s/<username>).

The public preview is a server-rendered HTML document that Telegram serves to
visitors without an account.  This module turns that document into the data
classes from the crawler models module:

* channel metadata: title, description, avatar, subscriber count and the other
  photos / videos / links counters;
* every regular post: id, date, plain text, sanitised rich-text HTML, media,
  link preview, view count, reply / forward information and pin flag;
* the "before" pagination cursor used to backfill older pages.

Defensive parsing matters here in two ways:

* Telegram markup changes frequently, so one malformed post must never make the
  whole page fail;
* the rich-text HTML is rendered with the Jinja safe filter by the admin web
  layer, so it is rebuilt from scratch with a small whitelist of tags and
  attributes instead of being copied from the remote document.
"""

from __future__ import annotations

import re
from html import escape as _escape
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Comment, NavigableString, Tag

from ..utils import normalize_username, parse_human_count, parse_telegram_date
from .models import ParsedChannel, ParsedMessage

#: Used to resolve relative links found inside message bodies.
DEFAULT_BASE_URL = "https://t.me"

#: Tags that survive the rich-text sanitiser.  Everything else is unwrapped to
#: its text content (or dropped, for tags that can execute code).
_SAFE_TAGS = frozenset({"b", "strong", "i", "em", "u", "s", "code", "pre", "blockquote", "span"})

#: Elements that are removed with their content: they can never be trusted in
#: the admin panel, and their payload is not message text.
_DROP_TAGS = frozenset(
    {
        "script",
        "style",
        "iframe",
        "frame",
        "frameset",
        "object",
        "embed",
        "applet",
        "form",
        "input",
        "button",
        "textarea",
        "select",
        "option",
        "noscript",
        "template",
        "svg",
        "math",
        "canvas",
        "video",
        "audio",
        "source",
        "track",
        "img",
        "link",
        "meta",
        "base",
        "head",
        "title",
    }
)

_WS_RE = re.compile(r"[ \t\r\n\f\v]+")
_ANY_WS_RE = re.compile(r"\s+")
_STYLE_URL_RE = re.compile(r"url\(\s*['\"]?(?P<url>[^'\")]+)['\"]?\s*\)", re.IGNORECASE)
_DATA_POST_ID_RE = re.compile(r"/(\d+)(?:\?.*)?\s*$")
_URL_ID_RE = re.compile(r"/(\d+)(?:\?.*)?\s*$")
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_BAD_URL_PREFIXES = (
    "javascript:",
    "data:",
    "vbscript:",
    "file:",
    "about:",
    "blob:",
    "chrome:",
    "ftp:",
)
_SAFE_SCHEMES = frozenset({"http", "https", "tg"})


# ---------------------------------------------------------------------------
# URLs and small DOM helpers
# ---------------------------------------------------------------------------


def _absolute_url(value, *, base: str = DEFAULT_BASE_URL):
    """Return a safe absolute URL for the value, or None.

    Only http/https/tg links are accepted, so javascript:, data: and other
    dangerous schemes can never survive into the admin web panel that renders
    the sanitised message HTML.
    """
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    lowered = raw.lower()
    if lowered.startswith(_BAD_URL_PREFIXES):
        return None
    if lowered.startswith("//"):
        raw = "https:" + raw
    elif not _SCHEME_RE.match(raw):
        try:
            raw = urljoin(base.rstrip("/") + "/", raw.lstrip("@"))
        except ValueError:
            return None
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _SAFE_SCHEMES:
        return None
    if scheme in ("http", "https") and not parts.netloc:
        return None
    return raw


def _style_url(element):
    """Extract the first background-image: url(...) from an element style."""
    if not isinstance(element, Tag):
        return None
    style = element.get("style")
    if not style:
        return None
    match = _STYLE_URL_RE.search(str(style))
    if match is None:
        return None
    return _absolute_url(match.group("url"))


def _attr_url(element, attribute: str):
    if not isinstance(element, Tag):
        return None
    return _absolute_url(element.get(attribute))


def _find_href(element):
    """Resolve an anchor href, including the case where element is the anchor."""
    if not isinstance(element, Tag):
        return None
    if element.name == "a":
        return _absolute_url(element.get("href"))
    anchor = element.select_one("a[href]")
    if anchor is not None:
        return _absolute_url(anchor.get("href"))
    return None


def _first_src(element, base: str, selectors):
    if not isinstance(element, Tag):
        return None
    for selector in selectors:
        found = element.select_one(selector)
        if found is None:
            continue
        url = _absolute_url(found.get("src"), base=base)
        if url:
            return url
    return None


def _element_text(element, separator: str = " ") -> str:
    """Collapsed plain text of the element (whitespace normalised)."""
    if element is None:
        return ""
    try:
        value = element.get_text(separator, strip=True)
    except AttributeError:  # pragma: no cover - defensive
        value = str(element)
    return _ANY_WS_RE.sub(" ", value).strip()


def _text_with_breaks(element) -> str:
    """Text of the element with br tags turned into real newlines.

    Used for the channel description; t.me encodes paragraph breaks as br
    elements there instead of newline characters.
    """
    if element is None:
        return ""
    chunks = []

    def walk(node) -> None:
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            chunks.append(str(node))
            return
        if not isinstance(node, Tag):
            return
        if (node.name or "").lower() == "br":
            chunks.append("\n")
            return
        for child in node.children:
            walk(child)

    walk(element)
    raw = "".join(chunks).replace("\r\n", "\n").replace("\r", "\n")
    lines = [_WS_RE.sub(" ", line).strip() for line in raw.split("\n")]
    return "\n".join(lines).strip()


def _clean_username(value) -> str:
    normalized = normalize_username(value)
    if normalized:
        return normalized
    if value is None:
        return ""
    return str(value).strip().lstrip("@").strip("/")


def _post_id_from_url(value):
    url = _absolute_url(value)
    if url is None:
        return None
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    match = _URL_ID_RE.search(path)
    if match is None:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


def _make_soup(html: str):
    for parser in ("lxml", "html.parser"):
        try:
            return BeautifulSoup(html, parser)
        except Exception:  # pragma: no cover - parser availability differences
            continue
    return None


# ---------------------------------------------------------------------------
# Rich-text sanitising
# ---------------------------------------------------------------------------


def _render_children(node, base: str, out, *, in_pre: bool) -> None:
    for child in node.children:
        _render_node(child, base, out, in_pre=in_pre)


def _render_node(node, base: str, out, *, in_pre: bool) -> None:
    if isinstance(node, Comment):
        return
    if isinstance(node, NavigableString):
        text = str(node)
        if in_pre:
            out.append(_escape(text, quote=False))
        else:
            out.append(_escape(_WS_RE.sub(" ", text), quote=False))
        return
    if not isinstance(node, Tag):
        return

    name = (node.name or "").lower()
    classes = [str(item) for item in (node.get("class") or [])]

    # Custom emoji (tg-emoji wrapping an i.emoji) become the emoji character
    # itself; the sprite URL is not useful in the search UI.
    if name == "tg-emoji" or ("emoji" in classes and name in ("i", "em", "span", "b")):
        text = node.get_text("", strip=False).strip()
        if text:
            out.append(_escape(_WS_RE.sub(" ", text), quote=False))
        return

    if name in _DROP_TAGS:
        return
    if name == "br":
        out.append("<br>")
        return
    if name == "a":
        href = _absolute_url(node.get("href"), base=base)
        if href:
            out.append('<a href="' + _escape(href, quote=True) + '" rel="noopener noreferrer" target="_blank">')
            _render_children(node, base, out, in_pre=in_pre)
            out.append("</a>")
        else:
            _render_children(node, base, out, in_pre=in_pre)
        return
    if name in _SAFE_TAGS:
        out.append("<" + name + ">")
        _render_children(node, base, out, in_pre=in_pre or name in ("pre", "code"))
        out.append("</" + name + ">")
        return

    # Unknown tags are not trusted: keep their (escaped) text content only.
    _render_children(node, base, out, in_pre=in_pre)


def _rich_text(element, base: str = DEFAULT_BASE_URL) -> str:
    """Sanitised rich-text HTML for a message body element."""
    if element is None:
        return ""
    out = []
    try:
        _render_children(element, base, out, in_pre=False)
    except Exception:  # pragma: no cover - renderer is defensive already
        return ""
    return "".join(out).strip()


def _plain_text(element) -> str:
    return _element_text(element)


# ---------------------------------------------------------------------------
# Channel metadata
# ---------------------------------------------------------------------------


def _avatar_url(soup) -> str:
    for selector in (
        ".tgme_page_photo_image img[src]",
        ".tgme_channel_info img[src]",
        ".tgme_page_photo img[src]",
        'meta[property="og:image"]',
    ):
        element = soup.select_one(selector)
        if element is None:
            continue
        raw = element.get("src") or element.get("content")
        url = _absolute_url(raw)
        if url:
            return url
    return ""


def _fill_header_metadata(channel: ParsedChannel, soup) -> None:
    # Only channel preview pages carry the channel info block; the generic
    # t.me/telegram.org landing page must not be parsed as a channel.
    if soup.select_one(".tgme_channel_info") is None and soup.select_one(".tgme_channel_history") is None:
        return

    title = _element_text(soup.select_one(".tgme_channel_info_header_title"))
    if not title:
        title = _element_text(soup.select_one("meta[property='og:title']"))
        if title and title.lower() in {"telegram", "telegram messenger"}:
            title = ""
    if title:
        channel.title = title

    username_el = soup.select_one(".tgme_channel_info_header_username")
    username = _clean_username(_element_text(username_el))
    if username:
        channel.username = username

    description_el = soup.select_one(".tgme_channel_info_description")
    description = _text_with_breaks(description_el)
    if description:
        channel.description = description

    avatar = _avatar_url(soup)
    if avatar:
        channel.avatar_url = avatar

    for counter in soup.select(".tgme_channel_info_counter"):
        value = _element_text(counter.select_one(".counter_value"))
        kind = _element_text(counter.select_one(".counter_type")).lower()
        if not kind:
            # Older markup used a single text node, e.g. "16 photos".
            raw = _element_text(counter)
            match = re.match(r"^([\d.,]+\s*[KMB]?)\s*(.*)$", raw, re.IGNORECASE)
            if match is None:
                continue
            value = value or match.group(1).strip()
            kind = match.group(2).strip().lower()
        if not kind:
            continue
        if "subscriber" in kind:
            if channel.subscribers is None:
                channel.subscribers = parse_human_count(value or _element_text(counter))
        else:
            channel.counters[kind] = value or _element_text(counter)


def _fill_landing_metadata(channel: ParsedChannel, soup) -> None:
    """Copy what we can from a t.me/<username> landing page (private channel)."""
    if not channel.title:
        channel.title = _element_text(soup.select_one(".tgme_page_title"))
    if not channel.description:
        channel.description = _text_with_breaks(soup.select_one(".tgme_page_description"))
    if not channel.avatar_url:
        channel.avatar_url = _avatar_url(soup)
    extra = _element_text(soup.select_one(".tgme_page_extra"))
    if extra and channel.subscribers is None and "subscriber" in extra.lower():
        channel.subscribers = parse_human_count(extra)


# ---------------------------------------------------------------------------
# Media and link previews
# ---------------------------------------------------------------------------


def _parse_duration(text: str | None) -> int | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    if not 1 <= len(parts) <= 3 or not all(part.strip().isdigit() for part in parts):
        return None
    values = [int(part.strip()) for part in parts]
    if len(values) == 3:
        hours, minutes, seconds = values
        return hours * 3600 + minutes * 60 + seconds
    if len(values) == 2:
        minutes, seconds = values
        return minutes * 60 + seconds
    return values[0]


def _extract_duration(container, selectors: tuple[str, ...]) -> int | None:
    for selector in selectors:
        node = container.select_one(selector)
        if node is not None:
            duration = _parse_duration(node.get_text(" ", strip=True))
            if duration is not None:
                return duration
    return None


def _extract_media(block, base: str = DEFAULT_BASE_URL):
    """Return (media_type, media_url, thumb_url, duration_seconds)."""

    # Photo (also covers albums: use the first photo).
    photo = block.select_one(".tgme_widget_message_photo_wrap")
    if photo is not None:
        url = _style_url(photo) or _attr_url(photo, "data-webp")
        if url is None:
            image = photo.select_one("img[src]")
            if image is not None:
                url = _absolute_url(image.get("src"), base=base)
        return "photo", url, url, None

    # Regular video and round video (video note).
    video = block.select_one(".tgme_widget_message_video_player, .tgme_widget_message_roundvideo_player")
    if video is not None:
        media_url = _first_src(video, base, ("video[src]", "source[src]"))
        if media_url is None:
            media_url = _find_href(video)
        thumb_url = _style_url(
            video.select_one(".tgme_widget_message_video_thumb, .tgme_widget_message_roundvideo_thumb")
        )
        if thumb_url is None:
            video_el = video.select_one("video[poster]")
            if video_el is not None:
                thumb_url = _absolute_url(video_el.get("poster"), base=base)
        duration = _extract_duration(
            block,
            (".message_video_duration", ".tgme_widget_message_video_duration", "time"),
        )
        return "video", media_url, thumb_url, duration

    # Sticker: current markup uses data-webp, older variants use background style.
    sticker = block.select_one(
        ".tgme_widget_message_sticker_wrap, .tgme_widget_message_sticker, "
        ".tgme_widget_message_tgsticker_wrap, .tgme_widget_message_tgsticker, "
        ".tgme_widget_message_videosticker"
    )
    if sticker is not None:
        candidates = [sticker]
        candidates.extend(
            sticker.select(
                "[data-webp], .tgme_widget_message_sticker, .tgme_widget_message_tgsticker, "
                ".tgme_widget_message_videosticker"
            )
        )
        media_url = None
        for candidate in candidates:
            media_url = _attr_url(candidate, "data-webp")
            if media_url is not None:
                break
            media_url = _style_url(candidate)
            if media_url is not None:
                break
        if media_url is None:
            inner = sticker.select_one("img[src], video[src], source[src]")
            if inner is not None:
                media_url = _absolute_url(inner.get("src"), base=base)
        if media_url is None:
            media_url = _find_href(sticker)
        return "sticker", media_url, media_url, None

    # Document (file icon + name + size).  The preview does not expose a direct
    # file URL, so link to the post itself when available.
    document = block.select_one(".tgme_widget_message_document_wrap, .tgme_widget_message_document")
    if document is None:
        document = block.select_one(".tgme_widget_message_document_title")
    if document is not None:
        media_url = _find_href(document)
        if media_url is None and isinstance(document, Tag) and document.name == "a":
            media_url = _absolute_url(document.get("href"), base=base)
        return "document", media_url, None, None

    # Voice message.
    voice = block.select_one(".tgme_widget_message_voice_player, .tgme_widget_message_voice")
    if voice is not None:
        media_url = _first_src(voice, base, ("audio[src]", "source[src]"))
        if media_url is None:
            media_url = _find_href(voice)
        thumb_url = _style_url(voice.select_one(".tgme_widget_message_audio_thumb"))
        duration = _extract_duration(
            voice,
            (".message_voice_duration", ".tgme_widget_message_voice_duration", "time"),
        )
        return "voice", media_url, thumb_url, duration

    # Audio track.
    audio = block.select_one(".tgme_widget_message_audio_player, .tgme_widget_message_audio")
    if audio is None:
        audio = block.select_one("audio[src]")
    if audio is not None:
        media_url = _first_src(audio, base, ("audio[src]", "source[src]"))
        if media_url is None:
            media_url = _find_href(audio)
        thumb_url = _style_url(audio.select_one(".tgme_widget_message_audio_thumb"))
        duration = _extract_duration(
            audio,
            (".message_audio_duration", ".tgme_widget_message_audio_duration", "time"),
        )
        return "audio", media_url, thumb_url, duration

    # Poll: the model has no poll fields, only the media type.
    if block.select_one(".tgme_widget_message_poll") is not None:
        return "poll", None, None, None

    # Location: link to the map plus a static map thumbnail when available.
    location = block.select_one(".tgme_widget_message_location_wrap, .tgme_widget_message_location")
    if location is not None:
        media_url = _find_href(location)
        thumb_url = _style_url(location)
        if thumb_url is None:
            inner = location.select_one(".tgme_widget_message_location")
            thumb_url = _style_url(inner)
        return "location", media_url, thumb_url, None

    # Contact card.
    contact = block.select_one(".tgme_widget_message_contact")
    if contact is not None:
        return "contact", _find_href(contact), None, None

    # Last resort: a bare video element (e.g. GIF in older layouts).
    bare_video = block.select_one("video.tgme_widget_message_video, video.tgme_widget_message_roundvideo")
    if bare_video is not None:
        media_url = _absolute_url(bare_video.get("src"), base=base)
        thumb_url = _absolute_url(bare_video.get("poster"), base=base)
        return "video", media_url, thumb_url, None

    return None, None, None, None


def _extract_link_preview(block, message: ParsedMessage, base: str = DEFAULT_BASE_URL) -> None:
    preview = block.select_one(".tgme_widget_message_link_preview")
    if preview is None:
        preview = block.select_one(".tgme_widget_message_webpage")
    if preview is None:
        return

    link_url = _absolute_url(preview.get("href"), base=base)
    if link_url is None:
        anchor = preview.select_one("a[href]")
        if anchor is not None:
            link_url = _absolute_url(anchor.get("href"), base=base)
    message.link_url = link_url

    title = _element_text(preview.select_one(".link_preview_title"))
    message.link_title = title or None
    description = _element_text(preview.select_one(".link_preview_description"))
    message.link_description = description or None

    image = preview.select_one(
        ".link_preview_image, .link_preview_right_image, .link_preview_video_thumb, "
        ".link_preview_video, img[src]"
    )
    if image is not None:
        image_url = _style_url(image)
        if image_url is None:
            img = image if image.name == "img" else image.select_one("img[src]")
            if img is not None:
                image_url = _absolute_url(img.get("src"), base=base)
        if image_url is None:
            video_el = image.select_one("video[poster]")
            if video_el is not None:
                image_url = _absolute_url(video_el.get("poster"), base=base)
        message.link_image = image_url


# ---------------------------------------------------------------------------
# Message parsing
# ---------------------------------------------------------------------------


def _is_service_message(block) -> bool:
    classes = [str(item) for item in (block.get("class") or [])]
    if "tgme_widget_message_service" in classes or "service_message" in classes:
        return True
    if block.select_one(".tgme_widget_message_service, .service_message") is not None:
        return True
    return False


def _is_pinned(block) -> bool:
    classes = [str(item) for item in (block.get("class") or [])]
    if any("pinned" in item.lower() for item in classes):
        return True
    data_pinned = block.get("data-pinned")
    if data_pinned is not None and str(data_pinned).strip().lower() not in {"", "0", "false", "no"}:
        return True
    try:
        if block.select_one('[class*="pinned"], [data-pinned]') is not None:
            return True
    except Exception:  # pragma: no cover - soupsieve edge cases
        pass
    return False


def _own_text_element(block):
    """The message body, ignoring text that belongs to a reply quote."""
    for element in block.select(".tgme_widget_message_text"):
        if element.find_parent(class_="tgme_widget_message_reply") is not None:
            continue
        return element
    return None


def _reply_target(block):
    reply = block.select_one(".tgme_widget_message_reply, .js-message_reply")
    if reply is None:
        return None
    href = reply.get("href")
    if not href:
        anchor = reply.select_one("a[href]")
        if anchor is not None:
            href = anchor.get("href")
    return _post_id_from_url(href)


def _forwarded_from(block):
    name_el = block.select_one(".tgme_widget_message_forwarded_from_name")
    name = _element_text(name_el)
    if not name:
        container = block.select_one(".tgme_widget_message_forwarded_from")
        if container is not None:
            raw = _element_text(container)
            raw = re.sub(
                r"^(?:forwarded\s+from|переслано\s+от)\s*:?\s*",
                "",
                raw,
                flags=re.IGNORECASE,
            )
            name = raw.strip()
    return name or None


def _counter_number(block, selectors):
    for selector in selectors:
        element = block.select_one(selector)
        if element is not None:
            value = parse_human_count(_element_text(element))
            if value is not None:
                return value
    return None


def _parse_message(block, msg_id: int) -> ParsedMessage:
    message = ParsedMessage(msg_id=msg_id, posted_at=0)

    time_el = block.select_one(".tgme_widget_message_date time[datetime]")
    timestamp = parse_telegram_date(time_el.get("datetime")) if time_el is not None else None
    message.posted_at = int(timestamp) if timestamp else 0

    text_el = _own_text_element(block)
    if text_el is not None:
        message.text = _plain_text(text_el)
        message.html = _rich_text(text_el)

    media_type, media_url, thumb_url, duration_seconds = _extract_media(block)
    message.media_type = media_type
    message.media_url = media_url
    message.thumb_url = thumb_url
    message.duration_seconds = duration_seconds

    _extract_link_preview(block, message)

    message.views = _counter_number(block, (".tgme_widget_message_views",))
    message.replies = _counter_number(
        block,
        (".tgme_widget_message_replies", ".js-message_replies", ".tgme_widget_message_reply_count"),
    )
    message.forwards = _counter_number(
        block,
        (".tgme_widget_message_forwards", ".js-message_forwards", ".tgme_widget_message_forward_count"),
    )
    message.reply_to_msg_id = _reply_target(block)
    message.forwarded_from = _forwarded_from(block)
    message.is_pinned = _is_pinned(block)
    return message


def _apply_posted_at_fallbacks(messages) -> None:
    """Fill missing timestamps from neighbouring posts, preserving page order."""
    last_known = None
    for message in messages:
        if message.posted_at:
            last_known = message.posted_at
        elif last_known is not None:
            message.posted_at = last_known
    next_known = None
    for message in reversed(messages):
        if message.posted_at:
            next_known = message.posted_at
        elif next_known is not None:
            message.posted_at = next_known


def _collect_messages(channel: ParsedChannel, soup) -> None:
    parsed = []
    for block in soup.select(".tgme_widget_message"):
        try:
            if _is_service_message(block):
                continue
            post = block.get("data-post")
            if not post:
                continue
            match = _DATA_POST_ID_RE.search(str(post))
            if match is None:
                continue
            msg_id = int(match.group(1))
            if msg_id <= 0:
                continue
        except Exception:
            continue
        try:
            parsed.append(_parse_message(block, msg_id))
        except Exception:  # pragma: no cover - defensive: skip a broken post
            continue
    _apply_posted_at_fallbacks(parsed)
    channel.messages.extend(parsed)


def _next_before(soup):
    more = soup.select_one(
        "a.tme_messages_more[data-before], .js-messages_more[data-before], [data-before]"
    )
    if more is not None:
        raw = str(more.get("data-before") or "").strip()
        if raw.isdigit():
            return int(raw)
        href = more.get("href")
        if href:
            match = re.search(r"(?:before|after)[=/](\d+)", str(href))
            if match is not None:
                return int(match.group(1))
    for anchor in soup.select("a[href]"):
        href = str(anchor.get("href") or "")
        match = re.search(r"[?&]before=(\d+)", href)
        if match is not None:
            return int(match.group(1))
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def parse_channel_page(html: str, username: str) -> ParsedChannel:
    """Parse one t.me/s/<username> preview page.

    The function never raises for malformed input: on failure it returns a
    ParsedChannel with available=False (and a short error code) instead.  For a
    channel that exists but whose preview is not public (private channel,
    restricted saving, invite links) available stays True, is_public is False
    and error is "private".
    """
    channel = ParsedChannel(username=_clean_username(username))
    if not isinstance(html, str):
        try:
            html = str(html) if html is not None else ""
        except Exception:  # pragma: no cover - defensive
            html = ""
    if not html.strip():
        channel.available = False
        channel.error = "empty"
        return channel

    soup = _make_soup(html)
    if soup is None:  # pragma: no cover - BeautifulSoup ships a pure-python parser
        channel.available = False
        channel.error = "parse_error"
        return channel

    try:
        _fill_header_metadata(channel, soup)
    except Exception:  # pragma: no cover - defensive
        channel.error = channel.error or "parse_error"

    try:
        history = soup.select_one("section.tgme_channel_history")
        has_info = bool(
            channel.title or channel.avatar_url or channel.counters or channel.subscribers is not None
        )
        if history is not None and has_info:
            channel.is_public = True
            channel.available = True
            try:
                _collect_messages(channel, soup)
                channel.next_before = _next_before(soup)
            except Exception:  # pragma: no cover - defensive
                channel.error = channel.error or "parse_error"
        else:
            landing = soup.select_one(".tgme_page, .tgme_page_action")
            if landing is not None:
                try:
                    _fill_landing_metadata(channel, soup)
                except Exception:  # pragma: no cover - defensive
                    pass
                channel.is_public = False
                channel.available = True
                channel.error = "private"
            else:
                channel.is_public = False
                channel.available = False
                channel.error = "not_found"
    except Exception:  # pragma: no cover - defensive
        channel.error = channel.error or "parse_error"
    return channel


__all__ = ["parse_channel_page"]
