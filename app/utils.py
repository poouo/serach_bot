"""Shared low-level helpers: time, usernames, passwords, tokens, formatting."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import quote

USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{2,31}$")
TELEGRAM_LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(?:(?:s|joinchat)/)?@?([A-Za-z][A-Za-z0-9_]{2,31})",
    re.IGNORECASE,
)
MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z][A-Za-z0-9_]{4,31})\b")
HASHTAG_RE = re.compile(r"(?<![\w#])#([\w\u4e00-\u9fff]{1,64})")
VIEW_COUNT_RE = re.compile(r"([\d.,]+)\s*([KMB]?)", re.IGNORECASE)


def now_ts() -> int:
    """Current unix timestamp in seconds (UTC)."""
    return int(time.time())


def utc_iso(ts: int | None = None) -> str:
    dt = datetime.fromtimestamp(ts if ts is not None else now_ts(), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_telegram_date(value: str | None) -> int | None:
    """Parse the ISO date found in t.me previews, e.g. 2024-01-31T12:34:56+00:00."""
    if not value:
        return None
    value = value.strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(value, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def parse_human_count(value: str | None) -> int | None:
    """Parse 1.78M / 9 023 / 1,234 style counters."""
    if not value:
        return None
    cleaned = value.replace("\u00a0", " ").replace(" ", "")
    m = VIEW_COUNT_RE.search(cleaned)
    if not m:
        return None
    num = float(m.group(1).replace(",", "."))
    suffix = (m.group(2) or "").upper()
    mult = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[suffix]
    return int(num * mult)


def normalize_username(value: str | None) -> str | None:
    """Normalize an @name / t.me/name / plain username into a bare username."""
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    if "t.me/" in raw or "telegram.me/" in raw:
        m = TELEGRAM_LINK_RE.search(raw)
        if m:
            return m.group(1)
    raw = raw.lstrip("@").strip("/")
    if raw.startswith("s/"):
        raw = raw[2:]
    raw = raw.split("?", 1)[0].split("#", 1)[0].strip()
    if USERNAME_RE.match(raw):
        return raw
    return None


def extract_usernames(text: str, *, include_mentions: bool = True) -> list[str]:
    """Extract referenced public channel usernames from a text blob."""
    found: list[str] = []
    seen: set[str] = set()
    for m in TELEGRAM_LINK_RE.finditer(text or ""):
        name = m.group(1)
        key = name.lower()
        if key not in seen:
            seen.add(key)
            found.append(name)
    if include_mentions:
        for m in MENTION_RE.finditer(text or ""):
            name = m.group(1)
            key = name.lower()
            if key not in seen:
                seen.add(key)
                found.append(name)
    return found


def extract_hashtags(text: str) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    for m in HASHTAG_RE.finditer(text or ""):
        tag = m.group(1)
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            tags.append(tag)
    return tags


def message_url(username: str, msg_id: int) -> str:
    return "https://t.me/" + quote(username) + "/" + str(int(msg_id))


def channel_url(username: str) -> str:
    return "https://t.me/" + quote(username)


def preview_url(username: str) -> str:
    return "https://t.me/s/" + quote(username)


# ---------------------------------------------------------------- security --

_SCRYPT_N = 2 ** 14
_SCRYPT_R = 8
_SCRYPT_P = 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32
    )
    return "%s$%s$%s$%s$%s$%s" % (
        "scrypt",
        _SCRYPT_N,
        _SCRYPT_R,
        _SCRYPT_P,
        base64.b64encode(salt).decode(),
        base64.b64encode(digest).decode(),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        digest = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected)
        )
        return hmac.compare_digest(digest, expected)
    except (ValueError, TypeError):
        return False


def new_api_token() -> str:
    return "tgs_" + secrets.token_urlsafe(32)


def hash_api_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_secret_key() -> str:
    return secrets.token_urlsafe(48)


def csrf_token() -> str:
    return secrets.token_urlsafe(24)


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest((a or "").encode(), (b or "").encode())


# --------------------------------------------------------------- formatting --

def html_escape(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def format_count(value: int | float | None) -> str:
    if value is None:
        return "0"
    value = float(value)
    if value >= 1_000_000_000:
        return "{:.1f}B".format(value / 1_000_000_000).replace(".0B", "B")
    if value >= 1_000_000:
        return "{:.1f}M".format(value / 1_000_000).replace(".0M", "M")
    if value >= 1_000:
        return "{:.1f}K".format(value / 1_000).replace(".0K", "K")
    return str(int(value))


def format_duration(ms: int | float | None) -> str:
    if not ms or ms < 0:
        return "0s"
    seconds = ms / 1000.0
    if seconds < 1:
        return "{}ms".format(int(ms))
    if seconds < 60:
        return "{:.1f}s".format(seconds)
    minutes = seconds / 60
    if minutes < 60:
        return "{:.0f}m".format(minutes)
    return "{:.1f}h".format(minutes / 60)


def format_bytes(size: int | float | None) -> str:
    if not size:
        return "0 B"
    size = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            text = "{:.1f} {}".format(size, unit)
            return text.replace(".0 ", " ")
        size /= 1024
    return "{:.1f} TB".format(size)


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def truncate(text: str, limit: int = 160) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def chunks(items: Iterable[Any], size: int) -> Iterable[list[Any]]:
    bucket: list[Any] = []
    for item in items:
        bucket.append(item)
        if len(bucket) >= size:
            yield bucket
            bucket = []
    if bucket:
        yield bucket


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
