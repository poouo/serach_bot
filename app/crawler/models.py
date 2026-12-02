"""Data structures shared by the crawler, parser and persistence layers."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class ParsedMessage:
    """A single channel post extracted from a public t.me preview page."""

    msg_id: int
    posted_at: int
    text: str = ""
    html: str = ""
    media_type: str | None = None
    media_url: str | None = None
    thumb_url: str | None = None
    duration_seconds: int | None = None
    link_url: str | None = None
    link_title: str | None = None
    link_description: str | None = None
    link_image: str | None = None
    views: int | None = None
    forwards: int | None = None
    replies: int | None = None
    reply_to_msg_id: int | None = None
    forwarded_from: str | None = None
    is_pinned: bool = False
    edited_at: int | None = None


@dataclass(slots=True)
class ParsedChannel:
    """Result of parsing one channel preview page."""

    username: str
    title: str = ""
    description: str = ""
    avatar_url: str = ""
    subscribers: int | None = None
    counters: dict[str, str] = field(default_factory=dict)
    is_public: bool = False
    available: bool = True
    error: str | None = None
    messages: list[ParsedMessage] = field(default_factory=list)
    next_before: int | None = None


@dataclass(slots=True)
class FetchPage:
    """Raw HTTP result for one preview page request."""

    status: int = 0
    url: str = ""
    html: str = ""
    error: str | None = None
    retry_after: float | None = None
    attempts: int = 1
