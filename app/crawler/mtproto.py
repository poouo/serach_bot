"""Optional MTProto user-account client for channel ingestion.

The default crawler is anonymous and only reads the public t.me/s preview.
This module adds an *optional* source that logs in with a real Telegram user
account (api_id/api_hash + phone code) via Telethon and fetches channel history
over MTProto.

Security notes:
- The account session is stored in the admin runtime settings table and can
  read/write that Telegram account. Only enable it on a trusted server.
- Telegram may limit or restrict accounts that automate message fetching.
- The session and api_hash are never returned by the admin API.
"""

from __future__ import annotations

import asyncio
import html
import logging
import time
from typing import Any

from .models import ParsedChannel, ParsedMessage

logger = logging.getLogger("tgsearch.mtproto")

try:  # pragma: no cover - import availability is exercised by the app dependency
    from telethon import TelegramClient
    from telethon.errors import (
        FloodWaitError,
        PasswordHashInvalidError,
        PhoneCodeExpiredError,
        PhoneCodeInvalidError,
        SessionPasswordNeededError,
    )
    from telethon.sessions import StringSession
except Exception:  # pragma: no cover
    TelegramClient = None  # type: ignore[assignment]
    StringSession = None  # type: ignore[assignment]


class MTProtoError(Exception):
    """A user-visible MTProto failure with a stable kind."""

    def __init__(self, kind: str, message: str = "") -> None:
        super().__init__(message or kind)
        self.kind = kind


def _mask_phone(value: str) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if not digits:
        return ""
    if len(digits) <= 4:
        return "*" * len(digits)
    return "+" + "*" * max(0, len(digits) - 4) + digits[-4:]


def _media_kind(message: Any) -> str | None:
    for attr, kind in (
        ("photo", "photo"),
        ("video", "video"),
        ("video_note", "video"),
        ("voice", "voice"),
        ("audio", "audio"),
        ("sticker", "sticker"),
        ("poll", "poll"),
        ("geo", "location"),
        ("geo_live", "location"),
        ("contact", "contact"),
        ("document", "document"),
        ("web_preview", "link"),
    ):
        try:
            if getattr(message, attr, None):
                return kind
        except Exception:
            continue
    return None


def message_to_parsed(message: Any, username: str) -> ParsedMessage | None:
    """Convert a Telethon message into the crawler's ParsedMessage shape."""
    if getattr(message, "action", None):
        return None  # service messages (joins, pins, title changes, ...)
    text = str(getattr(message, "message", "") or getattr(message, "text", "") or "")
    media_type = _media_kind(message)
    if not text and not media_type:
        return None
    link_url = None
    link_title = None
    link_description = None
    preview = getattr(message, "web_preview", None)
    if preview is not None:
        link_url = str(getattr(preview, "url", "") or "") or None
        link_title = str(getattr(preview, "title", "") or "") or None
        link_description = str(getattr(preview, "description", "") or "") or None
    reply_to = getattr(message, "reply_to_msg_id", None)
    if not reply_to:
        reply = getattr(message, "reply_to", None)
        if reply is not None:
            reply_to = getattr(reply, "reply_to_msg_id", None) or getattr(reply, "reply_to_top_id", None)
    forwarded_from = None
    forward = getattr(message, "forward", None) or getattr(message, "fwd_from", None)
    if forward is not None:
        forwarded_from = (
            str(getattr(forward, "from_name", "") or "")
            or str(getattr(forward, "channel_post", "") or "")
            or str(getattr(forward, "from_id", "") or "")
        ) or None
    replies = getattr(message, "replies", None)
    reply_count = None
    if replies is not None:
        try:
            reply_count = int(getattr(replies, "replies", 0) or 0)
        except (TypeError, ValueError):
            reply_count = None
    duration_seconds = None
    for attr in ("video", "voice", "audio"):
        media = getattr(message, attr, None)
        try:
            value = int(getattr(media, "duration", 0) or 0) if media is not None else 0
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            duration_seconds = value
            break
    edited = getattr(message, "edit_date", None)
    date = getattr(message, "date", None)
    posted_at = int(date.timestamp()) if date is not None else int(time.time())
    return ParsedMessage(
        msg_id=int(getattr(message, "id", 0) or 0),
        posted_at=posted_at,
        text=text,
        html=html.escape(text).replace("\n", "<br>"),
        media_type=media_type,
        media_url=None,
        thumb_url=None,
        duration_seconds=duration_seconds,
        link_url=link_url,
        link_title=link_title,
        link_description=link_description,
        link_image=None,
        views=getattr(message, "views", None),
        forwards=getattr(message, "forwards", None),
        replies=reply_count,
        reply_to_msg_id=int(reply_to) if reply_to else None,
        forwarded_from=forwarded_from,
        is_pinned=bool(getattr(message, "pinned", False)),
        edited_at=int(edited.timestamp()) if edited is not None else None,
    )


class MTProtoAccount:
    """Login and message-fetch lifecycle for one optional user account."""

    def __init__(self, settings, runtime) -> None:
        self.settings = settings
        self.runtime = runtime
        self._client: Any = None
        self._pending_client: Any = None
        self._pending_phone: str = ""
        self._pending_code_hash: str = ""
        self._pending_at: float = 0.0
        self._account_username: str = ""
        self._account_name: str = ""
        self._last_error: str = ""
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ settings
    @property
    def api_id(self) -> int:
        try:
            return int(self.runtime.get("mtproto_api_id", "0") or 0)
        except (TypeError, ValueError):
            return 0

    @property
    def api_hash(self) -> str:
        return str(self.runtime.get("mtproto_api_hash", "") or "").strip()

    @property
    def phone(self) -> str:
        return str(self.runtime.get("mtproto_phone", "") or "").strip()

    @property
    def session_string(self) -> str:
        return str(self.runtime.get("mtproto_session", "") or "").strip()

    @property
    def enabled_setting(self) -> bool:
        return self.runtime.get_bool("mtproto_enabled", False)

    @property
    def source_setting(self) -> str:
        value = str(self.runtime.get("crawl_source", "auto") or "auto").lower()
        return value if value in {"auto", "web", "mtproto"} else "auto"

    @property
    def configured(self) -> bool:
        return bool(self.api_id and self.api_hash and self.phone)

    @property
    def session_configured(self) -> bool:
        return bool(self.session_string)

    def _status(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "enabled": self.enabled_setting,
            "source": self.source_setting,
            "api_id": self.api_id,
            "phone": _mask_phone(self.phone),
            "session_configured": self.session_configured,
            "connected": bool(self._client and getattr(self._client, "is_connected", lambda: False)()),
            "authorized": bool(self._account_username),
            "account": ("@" + self._account_username) if self._account_username else self._account_name,
            "last_error": self._last_error,
        }

    def status(self) -> dict[str, Any]:
        return self._status()

    # ------------------------------------------------------------- clients
    def _require_dependency(self) -> None:
        if TelegramClient is None:
            raise MTProtoError("dependency_missing", "服务端缺少 telethon 依赖，请更新镜像")

    def _new_client(self, session: str = "") -> Any:
        self._require_dependency()
        assert TelegramClient is not None
        assert StringSession is not None
        return TelegramClient(
            StringSession(session or ""),
            int(self.api_id),
            self.api_hash,
            device_model="TG Search",
            system_version="1.0",
            app_version="1.5",
            connection_retries=2,
            request_retries=2,
            timeout=20,
        )

    async def _ensure_client(self) -> Any:
        if not self.configured:
            raise MTProtoError("not_configured", "请先配置 API ID、API Hash 和手机号")
        if not self.session_configured:
            raise MTProtoError("not_logged_in", "请先在后台登录 Telegram 用户账号")
        async with self._lock:
            if self._client is not None:
                try:
                    if self._client.is_connected():
                        if not await self._client.is_user_authorized():
                            raise MTProtoError("unauthorized", "Telegram 登录会话已失效，请重新登录")
                        return self._client
                except MTProtoError:
                    raise
                except Exception:
                    self._client = None
            client = self._new_client(self.session_string)
            try:
                await client.connect()
                if not await client.is_user_authorized():
                    await client.disconnect()
                    self._client = None
                    raise MTProtoError("unauthorized", "Telegram 登录会话已失效，请重新登录")
                self._client = client
                try:
                    me = await client.get_me()
                    if me is not None:
                        self._account_username = str(getattr(me, "username", "") or "")
                        self._account_name = " ".join(
                            part for part in (getattr(me, "first_name", ""), getattr(me, "last_name", "")) if part
                        )
                except Exception:
                    logger.debug("Could not read MTProto account profile", exc_info=True)
                return client
            except MTProtoError:
                raise
            except Exception as exc:
                try:
                    await client.disconnect()
                except Exception:
                    pass
                self._client = None
                self._last_error = str(exc)
                raise MTProtoError("connect_failed", "连接 Telegram 失败：%s" % exc)

    async def close(self) -> None:
        for client in (self._client, self._pending_client):
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
        self._client = None
        self._pending_client = None
        self._pending_phone = ""
        self._pending_code_hash = ""
        self._pending_at = 0.0
        self._account_username = ""
        self._account_name = ""

    async def reset_session(self) -> None:
        """Drop the local session and any in-progress login (does not log out remotely)."""
        await self.close()
        self.runtime.update({"mtproto_session": ""})
        self._last_error = ""

    async def check(self) -> dict[str, Any]:
        try:
            await self._ensure_client()
            self._last_error = ""
        except MTProtoError as exc:
            self._last_error = str(exc)
        return self._status()

    # -------------------------------------------------------------- login
    async def start_login(self, api_id: int, api_hash: str, phone: str) -> dict[str, Any]:
        async with self._lock:
            self._require_dependency()
            if not (int(api_id) > 0 and str(api_hash or "").strip() and str(phone or "").strip()):
                raise MTProtoError("not_configured", "请先在用户 API 配置中填写 API ID、API Hash 和手机号并保存")
            if self._pending_client is not None:
                try:
                    await self._pending_client.disconnect()
                except Exception:
                    pass
            self.runtime.update(
                {
                    "mtproto_api_id": str(api_id),
                    "mtproto_api_hash": api_hash,
                    "mtproto_phone": phone,
                }
            )
            # Config changes and a previous session cannot be mixed.
            await self.reset_session()
            client = None
            try:
                client = self._new_client("")
                await client.connect()
                sent = await client.send_code_request(phone)
                self._pending_client = client
                self._pending_phone = phone
                self._pending_code_hash = str(getattr(sent, "phone_code_hash", "") or "")
                self._pending_at = time.time()
                self._last_error = ""
                logger.info("MTProto login code requested for %s", _mask_phone(phone))
                return self._status() | {"status": "code_sent"}
            except FloodWaitError as exc:
                if client is not None:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
                raise MTProtoError("rate_limited", "请求验证码过于频繁，请 %s 秒后重试" % getattr(exc, "seconds", 60))
            except Exception as exc:
                if client is not None:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
                self._last_error = str(exc)
                raise MTProtoError("login_failed", "发送验证码失败：%s" % exc)

    async def verify_login(self, code: str, password: str = "") -> dict[str, Any]:
        async with self._lock:
            client = self._pending_client
            if client is None:
                raise MTProtoError("no_pending_login", "请先点击发送验证码")
            if time.time() - self._pending_at > 600:
                await self.reset_session()
                raise MTProtoError("code_expired", "验证码会话已过期，请重新发送验证码")
            try:
                user = await client.sign_in(
                    phone=self._pending_phone,
                    code=code,
                    phone_code_hash=self._pending_code_hash,
                )
            except SessionPasswordNeededError:
                if not password:
                    return self._status() | {"status": "password_required"}
                try:
                    user = await client.sign_in(password=password)
                except PasswordHashInvalidError:
                    self._last_error = "两步验证密码错误"
                    raise MTProtoError("password_invalid", self._last_error)
                except Exception as exc:
                    self._last_error = str(exc)
                    raise MTProtoError("login_failed", "两步验证失败：%s" % exc)
            except PhoneCodeInvalidError:
                self._last_error = "验证码错误"
                raise MTProtoError("code_invalid", self._last_error)
            except PhoneCodeExpiredError:
                await self.reset_session()
                self._last_error = "验证码已过期"
                raise MTProtoError("code_expired", self._last_error)
            except FloodWaitError as exc:
                raise MTProtoError("rate_limited", "操作过于频繁，请 %s 秒后重试" % getattr(exc, "seconds", 60))
            except Exception as exc:
                self._last_error = str(exc)
                raise MTProtoError("login_failed", "登录失败：%s" % exc)
            if user is not None:
                self._account_username = str(getattr(user, "username", "") or "")
                self._account_name = " ".join(
                    part for part in (getattr(user, "first_name", ""), getattr(user, "last_name", "")) if part
                )
            self.runtime.update({"mtproto_session": str(client.session.save())})
            self._client = client
            self._pending_client = None
            self._pending_phone = ""
            self._pending_code_hash = ""
            self._last_error = ""
            logger.info("MTProto user account logged in")
            return self._status() | {"status": "logged_in"}

    async def logout(self) -> dict[str, Any]:
        client = self._client or self._pending_client
        created = False
        if client is None and self.session_configured and self.configured:
            # The app may have restarted since login. Reconnect once so the
            # remote Telegram session is revoked, not just forgotten locally.
            try:
                client = self._new_client(self.session_string)
                await client.connect()
                created = True
            except Exception:
                client = None
                logger.debug("Could not reconnect MTProto session for logout", exc_info=True)
        if client is not None:
            try:
                if await client.is_user_authorized():
                    await client.log_out()
            except Exception:
                logger.debug("MTProto remote logout failed", exc_info=True)
            try:
                await client.disconnect()
            except Exception:
                pass
        await self.close()
        self.runtime.update({"mtproto_session": ""})
        self._last_error = ""
        if created:
            logger.info("MTProto user account logged out")
        return self._status()

    # --------------------------------------------------------------- fetch
    async def fetch_channel_page(
        self, username: str, *, limit: int = 20, before: int | None = None
    ) -> ParsedChannel:
        client = await self._ensure_client()
        try:
            entity = await client.get_entity(username)
        except FloodWaitError as exc:
            raise MTProtoError("rate_limited", "Telegram FloodWait %s 秒" % getattr(exc, "seconds", 60))
        except Exception as exc:
            raise MTProtoError("not_found", "无法读取频道 @%s：%s" % (username, exc))
        title = str(getattr(entity, "title", "") or "")
        channel_username = str(getattr(entity, "username", "") or username)
        kwargs: dict[str, Any] = {"limit": max(1, min(int(limit), 100))}
        if before:
            kwargs["max_id"] = int(before)
        try:
            messages = await client.get_messages(entity, **kwargs)
        except FloodWaitError as exc:
            raise MTProtoError("rate_limited", "Telegram FloodWait %s 秒" % getattr(exc, "seconds", 60))
        except Exception as exc:
            raise MTProtoError("fetch_failed", "读取频道消息失败：%s" % exc)
        parsed: list[ParsedMessage] = []
        raw_ids: list[int] = []
        for message in messages or []:
            msg_id = int(getattr(message, "id", 0) or 0)
            if msg_id:
                raw_ids.append(msg_id)
            item = message_to_parsed(message, channel_username)
            if item is not None and item.msg_id:
                parsed.append(item)
        next_before = min(raw_ids) if raw_ids and len(messages or []) >= kwargs["limit"] else None
        return ParsedChannel(
            username=channel_username,
            title=title,
            description="",
            avatar_url="",
            subscribers=getattr(entity, "participants_count", None),
            is_public=True,
            available=True,
            messages=parsed,
            next_before=next_before,
        )
