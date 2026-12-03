"""Admin JSON API and public search API."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from psycopg.conninfo import conninfo_to_dict

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ..config import RUNTIME_DEFAULTS, RUNTIME_SETTING_META
from ..content_dedupe import apply_existing_dedupe
from ..crawler.mtproto import MTProtoError
from ..search_guard import BlockedSearchError
from ..utils import (
    channel_url,
    hash_api_token,
    message_url,
    new_api_token,
    normalize_username,
)
from .auth import require_admin_api, require_csrf, require_public_token

logger = logging.getLogger("tgsearch.web.api")


class ChannelsAddPayload(BaseModel):
    usernames: str | list[str] = ""
    tags: str = ""
    interval_seconds: int | None = None
    priority: int = 50
    crawl_now: bool = True
    source: str = "manual"


class BulkChannelsPayload(BaseModel):
    ids: list[int] = Field(default_factory=list)
    action: str


class ChannelUpdatePayload(BaseModel):
    enabled: bool | None = None
    tags: str | None = None
    priority: int | None = None
    interval_seconds: int | None = None


class CrawlPayload(BaseModel):
    mode: str = "auto"


class DiscoveryPayload(BaseModel):
    usernames: list[str] = Field(default_factory=list)
    action: str = "approve"


class BulkMessagesPayload(BaseModel):
    ids: list[int] = Field(default_factory=list)
    action: str = "hide"


class PurgeMessagesPayload(BaseModel):
    q: str | None = None
    channel: str | None = None
    media: str | None = None
    hidden: bool | str | None = None
    date_from: str | None = None
    date_to: str | None = None
    action: str = "delete"
    confirm: bool = False


class ContentRulePayload(BaseModel):
    name: str = ""
    pattern: str
    match_type: str = "keyword"
    action: str = "reject"
    enabled: bool = True


class ContentRuleUpdatePayload(BaseModel):
    name: str | None = None
    pattern: str | None = None
    match_type: str | None = None
    action: str | None = None
    enabled: bool | None = None


class BlockUserPayload(BaseModel):
    blocked: bool = True


AD_PRESET_NAME = "常见广告关键词（预设）"
AD_PRESET_PATTERN = (
    "加微信|加微|加V|加v|VX|vx|返佣|招商|代理|博彩|赌场|下注|刷单|兼职|"
    "引流|私聊我|点击链接|扫码|优惠券|推广|广告合作|商务合作"
)


class SettingsPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class SiteConfigPayload(BaseModel):
    base_url: str = ""


class MTProtoConfigPayload(BaseModel):
    api_id: int | None = None
    api_hash: str | None = None
    phone: str | None = None
    enabled: bool = False
    crawl_source: str = "auto"


class MTProtoVerifyPayload(BaseModel):
    code: str = ""
    password: str = ""


class ContentRulePresetPayload(BaseModel):
    action: str = "hide"


class SettingsResetPayload(BaseModel):
    keys: list[str] | None = None


class BotConfigPayload(BaseModel):
    token: str = ""
    username: str = ""
    enabled: bool = True
    clear_token: bool = False
    webhook_url: str | None = None
    webhook_secret: str | None = None
    clear_webhook_secret: bool = False


class TokenPayload(BaseModel):
    name: str = "API Token"


class MaintenancePayload(BaseModel):
    action: str


def create_api_router(ctx) -> APIRouter:
    admin_router = APIRouter(prefix="/api/admin", tags=["admin"])
    public_router = APIRouter(prefix="/api/v1", tags=["public"])

    def audit(request: Request, admin: str, action: str, target: str = "", detail: str = "") -> None:
        try:
            ctx.repo.audit.add(admin, action, target, detail, ctx.auth.client_ip(request))
        except Exception:
            pass

    def get_channel_or_404(channel_id: int) -> dict[str, Any]:
        channel = ctx.repo.channels.get(channel_id)
        if not channel:
            raise HTTPException(status_code=404, detail="频道不存在")
        return channel

    # -------------------------------------------------------------- dashboard

    @admin_router.get("/dashboard")
    def dashboard(request: Request, admin: str = Depends(require_admin_api)):
        stats = ctx.repo.dashboard()
        return {
            "stats": stats,
            "crawl": ctx.crawl.status() if ctx.crawl else {},
            "bot": _safe_bot_status(ctx),
            "server_time": int(time.time()),
        }

    @admin_router.get("/crawl-status")
    def crawl_status(request: Request, admin: str = Depends(require_admin_api)):
        return ctx.crawl.status() if ctx.crawl else {}

    # --------------------------------------------------------------- channels

    @admin_router.get("/channels")
    def list_channels(
        request: Request,
        admin: str = Depends(require_admin_api),
        q: str | None = None,
        status: str | None = None,
        enabled: str | None = None,
        sort: str = "priority",
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ):
        enabled_filter = None
        if enabled in {"1", "true", "enabled"}:
            enabled_filter = True
        elif enabled in {"0", "false", "disabled"}:
            enabled_filter = False
        status_filter = None if not status or status == "all" else status
        rows = ctx.repo.channels.list(
            q=q or None,
            status=status_filter,
            enabled=enabled_filter,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        return {
            "total": ctx.repo.channels.count(q=q or None, status=status_filter, enabled=enabled_filter),
            "stats": ctx.repo.channels.stats(),
            "channels": rows,
            "crawl": ctx.crawl.status() if ctx.crawl else {},
        }

    @admin_router.post("/channels")
    async def add_channels(
        payload: ChannelsAddPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        raw = payload.usernames
        if isinstance(raw, list):
            raw = "\n".join(str(item) for item in raw)
        names = _extract_names(raw)
        if not names:
            raise HTTPException(status_code=400, detail="请输入至少一个有效的公开频道用户名或链接")
        if len(names) > 500:
            raise HTTPException(status_code=400, detail="单次最多导入 500 个频道")
        tags = _sanitize_tags(payload.tags)
        interval = _sanitize_interval(payload.interval_seconds)
        priority = max(0, min(100, int(payload.priority)))
        added: list[str] = []
        existing: list[str] = []
        now = int(time.time())
        for name in names:
            channel, created = ctx.repo.channels.add(
                name,
                tags=tags,
                source=payload.source if payload.source in {"manual", "import", "discovery"} else "manual",
                priority=priority,
                interval_seconds=interval,
                next_crawl_at=now,
            )
            if not channel:
                continue
            if created:
                added.append(name)
                if payload.crawl_now:
                    ctx.crawl.request_crawl(channel["id"], "initial")
            else:
                existing.append(name)
        audit(request, admin, "channels.add", detail=json.dumps({"added": added, "existing": existing}, ensure_ascii=False))
        return {"added": added, "existing": existing, "count": len(added)}

    @admin_router.post("/channels/import")
    async def import_channels(
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        try:
            form = await request.form()
        except Exception:
            raise HTTPException(status_code=400, detail="表单解析失败")
        text_parts: list[str] = []
        text_field = form.get("text")
        if text_field:
            text_parts.append(str(text_field))
        upload = form.get("file")
        if upload is not None and hasattr(upload, "read"):
            raw = await upload.read()
            try:
                text_parts.append(raw.decode("utf-8"))
            except UnicodeDecodeError:
                text_parts.append(raw.decode("gb18030", "ignore"))
        names = _extract_names("\n".join(text_parts))
        if not names:
            raise HTTPException(status_code=400, detail="没有解析到有效频道")
        added: list[str] = []
        now = int(time.time())
        for name in names[:1000]:
            channel, created = ctx.repo.channels.add(name, source="import", next_crawl_at=now)
            if channel and created:
                added.append(name)
        audit(request, admin, "channels.import", detail=str(len(added)))
        return {"added": added, "count": len(added)}

    @admin_router.post("/channels/bulk")
    async def bulk_channels(
        payload: BulkChannelsPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        ids = [int(item) for item in payload.ids][:500]
        action = payload.action
        if not ids:
            raise HTTPException(status_code=400, detail="请选择频道")
        now = int(time.time())
        affected = 0
        for channel_id in ids:
            channel = ctx.repo.channels.get(channel_id)
            if not channel:
                continue
            if action == "enable":
                ctx.repo.channels.set_enabled(channel_id, True)
                ctx.repo.channels.update(channel_id, next_crawl_at=now)
                affected += 1
            elif action == "disable":
                ctx.repo.channels.set_enabled(channel_id, False)
                affected += 1
            elif action == "delete":
                ctx.repo.channels.delete(channel_id)
                affected += 1
            elif action == "crawl":
                if ctx.crawl.request_crawl(channel_id, "auto"):
                    affected += 1
            else:
                raise HTTPException(status_code=400, detail="未知操作")
        audit(request, admin, "channels.bulk", detail=json.dumps({"action": action, "ids": ids}))
        return {"affected": affected}

    @admin_router.post("/channels/{channel_id}/update")
    def update_channel(
        channel_id: int,
        payload: ChannelUpdatePayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        get_channel_or_404(channel_id)
        updates: dict[str, Any] = {}
        if payload.enabled is not None:
            updates["enabled"] = 1 if payload.enabled else 0
            if payload.enabled:
                updates["status"] = "pending"
                updates["next_crawl_at"] = int(time.time())
            else:
                updates["status"] = "paused"
        if payload.tags is not None:
            updates["tags"] = _sanitize_tags(payload.tags)
        if payload.priority is not None:
            updates["priority"] = max(0, min(100, int(payload.priority)))
        if payload.interval_seconds is not None:
            updates["interval_seconds"] = _sanitize_interval(payload.interval_seconds)
        if updates:
            ctx.repo.channels.update(channel_id, **updates)
            audit(request, admin, "channels.update", str(channel_id), json.dumps(updates, ensure_ascii=False))
        return {"channel": ctx.repo.channels.get(channel_id)}

    @admin_router.delete("/channels/{channel_id}")
    def delete_channel(
        channel_id: int,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        channel = get_channel_or_404(channel_id)
        ctx.repo.channels.delete(channel_id)
        audit(request, admin, "channels.delete", channel["username"])
        return {"deleted": True}

    @admin_router.post("/channels/{channel_id}/crawl")
    async def crawl_channel(
        channel_id: int,
        payload: CrawlPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        channel = get_channel_or_404(channel_id)
        mode = payload.mode if payload.mode in {"auto", "initial", "history"} else "auto"
        if not ctx.crawl.request_crawl(channel_id, mode):
            raise HTTPException(status_code=409, detail="该频道正在抓取中，请稍后再试")
        audit(request, admin, "channels.crawl", channel["username"], mode)
        return {"accepted": True, "mode": mode}

    # ------------------------------------------------------------ discoveries

    @admin_router.post("/discoveries/{username}/approve")
    async def approve_discovery(
        username: str,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        normalized = normalize_username(username)
        if not normalized:
            raise HTTPException(status_code=400, detail="无效的频道名")
        now = int(time.time())
        channel, created = ctx.repo.channels.add(normalized, source="discovery", next_crawl_at=now)
        if not channel:
            raise HTTPException(status_code=400, detail="添加频道失败")
        ctx.repo.discoveries.set_status(normalized, "added", channel["id"])
        if created:
            ctx.crawl.request_crawl(channel["id"], "initial")
        audit(request, admin, "discovery.approve", normalized)
        return {"channel_id": channel["id"], "created": created}

    @admin_router.post("/discoveries/{username}/ignore")
    def ignore_discovery(
        username: str,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        normalized = normalize_username(username) or username
        ctx.repo.discoveries.set_status(normalized, "ignored")
        audit(request, admin, "discovery.ignore", normalized)
        return {"ignored": True}

    @admin_router.post("/discoveries/bulk")
    async def bulk_discoveries(
        payload: DiscoveryPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        usernames = [normalize_username(item) for item in payload.usernames][:500]
        usernames = [item for item in usernames if item]
        if not usernames:
            raise HTTPException(status_code=400, detail="请选择频道")
        now = int(time.time())
        affected = 0
        for name in usernames:
            if payload.action == "approve":
                channel, created = ctx.repo.channels.add(name, source="discovery", next_crawl_at=now)
                if channel:
                    ctx.repo.discoveries.set_status(name, "added", channel["id"])
                    if created:
                        ctx.crawl.request_crawl(channel["id"], "initial")
                    affected += 1
            elif payload.action == "ignore":
                ctx.repo.discoveries.set_status(name, "ignored")
                affected += 1
            else:
                raise HTTPException(status_code=400, detail="未知操作")
        audit(request, admin, "discovery.bulk", detail=json.dumps({"action": payload.action, "count": affected}))
        return {"affected": affected}

    # --------------------------------------------------------------- messages

    @admin_router.post("/messages/{message_pk}/delete")
    def delete_message(
        message_pk: int,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        message = ctx.repo.messages.get(message_pk)
        if not message:
            raise HTTPException(status_code=404, detail="消息不存在")
        ctx.repo.messages.delete(message_pk)
        ctx.repo.channels.refresh_counts(message["channel_id"])
        audit(request, admin, "message.delete", str(message_pk))
        return {"deleted": True}

    # ------------------------------------------------------ content management

    @admin_router.post("/messages/bulk")
    def bulk_messages(
        payload: BulkMessagesPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        ids = [int(item) for item in payload.ids][:1000]
        if not ids:
            raise HTTPException(status_code=400, detail="请选择消息")
        action = payload.action
        if action == "delete":
            affected = ctx.repo.messages.bulk_delete(ids)
        elif action in {"hide", "unhide"}:
            affected = ctx.repo.messages.bulk_set_hidden(ids, action == "hide")
        else:
            raise HTTPException(status_code=400, detail="未知操作")
        audit(request, admin, "messages.bulk", detail=json.dumps({"action": action, "count": affected}))
        return {"affected": affected, "action": action}

    @admin_router.post("/messages/purge")
    def purge_messages(
        payload: PurgeMessagesPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        if not payload.confirm:
            raise HTTPException(status_code=400, detail="危险操作需要二次确认")
        if payload.action not in {"delete", "hide", "unhide"}:
            raise HTTPException(status_code=400, detail="未知操作")
        date_from = _parse_date_arg(ctx, payload.date_from)
        date_to = _parse_date_arg(ctx, payload.date_to, end=True)
        media = None
        if payload.media and payload.media.strip().lower() not in {"", "all"}:
            media = payload.media.strip()
        hidden: bool | None = None
        if isinstance(payload.hidden, bool):
            hidden = payload.hidden
        elif isinstance(payload.hidden, str):
            lowered = payload.hidden.strip().lower()
            if lowered in {"hidden", "1", "true"}:
                hidden = True
            elif lowered in {"visible", "0", "false"}:
                hidden = False
        affected = ctx.repo.messages.purge(
            action=payload.action,
            q=payload.q or None,
            channel=payload.channel or None,
            media=media,
            hidden=hidden,
            date_from=date_from,
            date_to=date_to,
        )
        audit(
            request,
            admin,
            "messages.purge",
            detail=json.dumps({"action": payload.action, "affected": affected}, ensure_ascii=False),
        )
        return {"affected": affected, "action": payload.action}

    @admin_router.get("/content/rules")
    def list_content_rules(request: Request, admin: str = Depends(require_admin_api)):
        return {"rules": ctx.repo.content_rules.list()}

    @admin_router.post("/content/rules")
    def create_content_rule(
        payload: ContentRulePayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        pattern = (payload.pattern or "").strip()
        if not pattern:
            raise HTTPException(status_code=400, detail="规则内容不能为空")
        if len(pattern) > 300:
            raise HTTPException(status_code=400, detail="规则内容过长（最多 300 字）")
        match_type = payload.match_type if payload.match_type in {"keyword", "regex"} else "keyword"
        action = payload.action if payload.action in {"reject", "hide"} else "reject"
        if match_type == "regex":
            try:
                re.compile(pattern)
            except re.error as exc:
                raise HTTPException(status_code=400, detail="正则表达式无效: %s" % exc)
        rule_id = ctx.repo.content_rules.add(
            name=(payload.name or pattern)[:80],
            pattern=pattern,
            match_type=match_type,
            action=action,
            enabled=payload.enabled,
        )
        ctx.content_filter.invalidate()
        audit(request, admin, "content_rule.create", str(rule_id), pattern)
        return {"id": rule_id, "rule": ctx.repo.content_rules.get(rule_id)}

    @admin_router.post("/content/dedupe")
    def dedupe_existing_content(
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        stats = apply_existing_dedupe(
            ctx.db,
            delete_duplicates=ctx.runtime.get_bool("content_dedupe_delete_duplicates", False),
            cross_channel_only=ctx.runtime.get_bool("content_dedupe_cross_channel_only", True),
            min_chars=ctx.runtime.get_int("content_dedupe_min_chars", 20),
        )
        audit(
            request,
            admin,
            "content.dedupe",
            detail="scanned=%s,duplicates=%s,hidden=%s,deleted=%s"
            % (stats["scanned"], stats["duplicates"], stats["hidden"], stats["deleted"]),
        )
        return {"ok": True, **stats}

    @admin_router.post("/content/rules/preset")
    def create_content_rule_preset(
        payload: ContentRulePresetPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        action = payload.action if payload.action in {"hide", "reject"} else "hide"
        existing = next(
            (rule for rule in ctx.repo.content_rules.list() if rule.get("pattern") == AD_PRESET_PATTERN),
            None,
        )
        if existing:
            ctx.repo.content_rules.update(
                int(existing["id"]),
                name=AD_PRESET_NAME,
                match_type="keyword",
                action=action,
                enabled=1,
            )
            rule_id = int(existing["id"])
            created = False
        else:
            rule_id = ctx.repo.content_rules.add(
                name=AD_PRESET_NAME,
                pattern=AD_PRESET_PATTERN,
                match_type="keyword",
                action=action,
                enabled=True,
            )
            created = True
        ctx.content_filter.invalidate()
        audit(
            request,
            admin,
            "content_rule.preset",
            str(rule_id),
            "action=%s,created=%s" % (action, created),
        )
        return {
            "id": rule_id,
            "created": created,
            "rule": ctx.repo.content_rules.get(rule_id),
        }

    @admin_router.patch("/content/rules/{rule_id}")
    def update_content_rule(
        rule_id: int,
        payload: ContentRuleUpdatePayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        rule = ctx.repo.content_rules.get(rule_id)
        if not rule:
            raise HTTPException(status_code=404, detail="规则不存在")
        updates: dict[str, Any] = {}
        if payload.name is not None:
            updates["name"] = payload.name[:80]
        if payload.pattern is not None:
            pattern = payload.pattern.strip()
            if not pattern:
                raise HTTPException(status_code=400, detail="规则内容不能为空")
            updates["pattern"] = pattern[:300]
        if payload.match_type is not None:
            if payload.match_type not in {"keyword", "regex"}:
                raise HTTPException(status_code=400, detail="未知匹配方式")
            updates["match_type"] = payload.match_type
        if payload.action is not None:
            if payload.action not in {"reject", "hide"}:
                raise HTTPException(status_code=400, detail="未知动作")
            updates["action"] = payload.action
        if payload.enabled is not None:
            updates["enabled"] = 1 if payload.enabled else 0
        if str(updates.get("match_type", rule.get("match_type"))) == "regex":
            try:
                re.compile(updates.get("pattern", rule.get("pattern")))
            except re.error as exc:
                raise HTTPException(status_code=400, detail="正则表达式无效: %s" % exc)
        ctx.repo.content_rules.update(rule_id, **updates)
        ctx.content_filter.invalidate()
        audit(request, admin, "content_rule.update", str(rule_id), json.dumps(updates, ensure_ascii=False))
        return {"rule": ctx.repo.content_rules.get(rule_id)}

    @admin_router.delete("/content/rules/{rule_id}")
    def delete_content_rule(
        rule_id: int,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        if not ctx.repo.content_rules.delete(rule_id):
            raise HTTPException(status_code=404, detail="规则不存在")
        ctx.content_filter.invalidate()
        audit(request, admin, "content_rule.delete", str(rule_id))
        return {"deleted": True}

    # ------------------------------------------------------------------ users

    @admin_router.post("/users/{telegram_id}/block")
    def block_user(
        telegram_id: int,
        payload: BlockUserPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        ctx.repo.users.set_blocked(telegram_id, payload.blocked)
        audit(request, admin, "user.block", str(telegram_id), "blocked" if payload.blocked else "unblocked")
        return {"blocked": payload.blocked}

    # --------------------------------------------------------------- settings

    def public_runtime() -> dict[str, str]:
        values = ctx.runtime.all()
        values.pop("bot_token", None)
        values.pop("bot_webhook_secret", None)
        values.pop("mtproto_api_hash", None)
        values.pop("mtproto_session", None)
        return values

    @admin_router.post("/settings")
    def update_settings(
        payload: SettingsPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        cleaned: dict[str, str] = {}
        for key, raw in payload.values.items():
            if key not in RUNTIME_DEFAULTS:
                continue
            meta = RUNTIME_SETTING_META.get(key, {})
            value_type = meta.get("type", "text")
            if value_type == "int":
                try:
                    number = int(str(raw).strip())
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="参数 %s 需要整数" % key)
                minimum = int(meta.get("min", -10 ** 9))
                maximum = int(meta.get("max", 10 ** 9))
                cleaned[key] = str(max(minimum, min(maximum, number)))
            elif value_type == "bool":
                truthy = raw is True or str(raw).strip().lower() in {"1", "true", "yes", "on"}
                cleaned[key] = "1" if truthy else "0"
            else:
                cleaned[key] = str(raw)[:4000]
        if cleaned:
            ctx.runtime.update(cleaned)
            audit(request, admin, "settings.update", detail=",".join(cleaned.keys()))
        return {"values": public_runtime()}

    @admin_router.post("/settings/reset")
    def reset_settings(
        payload: SettingsResetPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        keys = payload.keys or list(RUNTIME_DEFAULTS.keys())
        keys = [key for key in keys if key in RUNTIME_DEFAULTS]
        ctx.runtime.reset(keys)
        audit(request, admin, "settings.reset", detail=",".join(keys))
        return {"values": public_runtime()}

    @admin_router.post("/site")
    def update_site_config(
        payload: SiteConfigPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        raw = str(payload.base_url or "").strip().rstrip("/")
        if raw:
            parsed = urlsplit(raw)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise HTTPException(status_code=400, detail="访问地址必须是 http(s) URL")
            if parsed.query or parsed.fragment:
                raise HTTPException(status_code=400, detail="访问地址不能包含查询参数或片段")
        ctx.runtime.update({"base_url": raw})
        ctx.settings.base_url = raw
        audit(request, admin, "site.configure", detail=raw)
        return {
            "base_url": raw,
            "webhook_url": (raw + "/telegram/webhook") if raw else "",
        }

    @admin_router.get("/mtproto")
    def mtproto_status(
        request: Request,
        admin: str = Depends(require_admin_api),
    ):
        return {"status": ctx.mtproto.status()}

    @admin_router.post("/mtproto/check")
    async def mtproto_check(
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        status = await ctx.mtproto.check()
        audit(request, admin, "mtproto.check", detail="connected=%s" % bool(status.get("connected")))
        return {"status": status}

    def _normalize_mtproto_phone(raw: str) -> str:
        value = re.sub(r"[^0-9+]", "", str(raw or ""))
        if value.startswith("00"):
            value = "+" + value[2:]
        digits = value.lstrip("+")
        if digits and not digits.isdigit():
            raise HTTPException(status_code=400, detail="手机号格式不正确，请使用国际格式，例如 +8613800000000")
        if digits and not (6 <= len(digits) <= 20):
            raise HTTPException(status_code=400, detail="手机号长度不正确")
        return ("+" if value.startswith("+") else "") + digits

    @admin_router.post("/mtproto/config")
    async def update_mtproto_config(
        payload: MTProtoConfigPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        current_api_id = ctx.runtime.get_int("mtproto_api_id", 0)
        current_api_hash = str(ctx.runtime.get("mtproto_api_hash", "") or "").strip()
        current_phone = str(ctx.runtime.get("mtproto_phone", "") or "").strip()
        api_id = current_api_id if payload.api_id is None else int(payload.api_id)
        if api_id < 0:
            raise HTTPException(status_code=400, detail="API ID 不正确")
        api_hash = current_api_hash if payload.api_hash in (None, "") else str(payload.api_hash).strip()
        if api_hash and not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
            raise HTTPException(status_code=400, detail="API Hash 应为 32 位十六进制字符串")
        phone = current_phone if payload.phone in (None, "") else _normalize_mtproto_phone(str(payload.phone))
        source = str(payload.crawl_source or "auto").lower()
        if source not in {"auto", "web", "mtproto"}:
            raise HTTPException(status_code=400, detail="采集方式不正确")
        changed = (api_id, api_hash, phone) != (current_api_id, current_api_hash, current_phone)
        ctx.runtime.update(
            {
                "mtproto_api_id": str(api_id) if api_id else "",
                "mtproto_api_hash": api_hash,
                "mtproto_phone": phone,
                "mtproto_enabled": "1" if payload.enabled else "0",
                "crawl_source": source,
            }
        )
        if changed:
            await ctx.mtproto.reset_session()
            ctx.runtime.update({"mtproto_session": ""})
        audit(
            request,
            admin,
            "mtproto.configure",
            detail="enabled=%s,source=%s,configured=%s" % (payload.enabled, source, bool(api_id and api_hash and phone)),
        )
        return {"status": ctx.mtproto.status()}

    @admin_router.post("/mtproto/login/start")
    async def mtproto_login_start(
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        try:
            status = await ctx.mtproto.start_login(ctx.mtproto.api_id, ctx.mtproto.api_hash, ctx.mtproto.phone)
        except MTProtoError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        audit(request, admin, "mtproto.login_start", detail="code_sent")
        return {"status": status}

    @admin_router.post("/mtproto/login/verify")
    async def mtproto_login_verify(
        payload: MTProtoVerifyPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        code = "".join(ch for ch in str(payload.code or "") if ch.isdigit())
        if not code:
            raise HTTPException(status_code=400, detail="请输入验证码")
        try:
            status = await ctx.mtproto.verify_login(code, str(payload.password or ""))
        except MTProtoError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        audit(request, admin, "mtproto.login", detail="ok" if status.get("status") == "logged_in" else str(status.get("status")))
        return {"status": status}

    @admin_router.post("/mtproto/logout")
    async def mtproto_logout(
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        status = await ctx.mtproto.logout()
        audit(request, admin, "mtproto.logout")
        return {"status": status}

    @admin_router.post("/bot")
    async def update_bot_config(
        payload: BotConfigPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        current_token = str(ctx.runtime.get("bot_token", "") or "").strip()
        token = str(payload.token or "").strip()
        if token:
            if not re.match(r"^[0-9]+:[A-Za-z0-9_-]+$", token):
                raise HTTPException(status_code=400, detail="Bot Token 格式不正确")
        elif payload.clear_token:
            token = ""
        else:
            token = current_token

        username = str(payload.username or "").strip().lstrip("@")
        if username and not re.match(r"^[A-Za-z][A-Za-z0-9_]{2,31}$", username):
            raise HTTPException(status_code=400, detail="Bot 用户名格式不正确")
        enabled = bool(payload.enabled)

        current_webhook_url = str(ctx.runtime.get("bot_webhook_url", "") or "").strip()
        if payload.webhook_url is None:
            webhook_url = current_webhook_url
        else:
            webhook_url = str(payload.webhook_url).strip()
            if webhook_url:
                parsed = urlsplit(webhook_url)
                if parsed.scheme != "https" or not parsed.netloc:
                    raise HTTPException(status_code=400, detail="Webhook 地址必须是公网 HTTPS URL")
                if len(webhook_url) > 512:
                    raise HTTPException(status_code=400, detail="Webhook 地址过长")
        current_secret = str(ctx.runtime.get("bot_webhook_secret", "") or "").strip()
        if payload.clear_webhook_secret:
            webhook_secret = ""
        elif payload.webhook_secret:
            webhook_secret = str(payload.webhook_secret).strip()
            if not re.match(r"^[A-Za-z0-9_-]{1,256}$", webhook_secret):
                raise HTTPException(status_code=400, detail="Webhook Secret 只能包含字母、数字、_ 和 -")
        else:
            webhook_secret = current_secret

        ctx.runtime.update(
            {
                "bot_token": token,
                "bot_username": username,
                "bot_enabled": "1" if enabled else "0",
                "bot_webhook_url": webhook_url,
                "bot_webhook_secret": webhook_secret,
            }
        )
        status: dict[str, Any] = {}
        bot = ctx.bot
        if bot is not None:
            try:
                status = await bot.reload()
            except Exception:
                logger.exception("Telegram bot reload failed after admin config update")
                try:
                    status = bot.status()
                except Exception:
                    status = {}
        audit(
            request,
            admin,
            "bot.configure",
            detail="enabled=%s,configured=%s" % (enabled, bool(token)),
        )
        return {
            "ok": True,
            "status": status,
            "configured": bool(token),
            "enabled": enabled,
            "webhook_configured": bool(webhook_url),
            "webhook_secret_configured": bool(webhook_secret),
        }

    # ----------------------------------------------------------------- tokens

    @admin_router.get("/tokens")
    def list_tokens(request: Request, admin: str = Depends(require_admin_api)):
        rows = ctx.repo.api_tokens.list()
        for row in rows:
            row.pop("token_hash", None)
        return {"tokens": rows}

    @admin_router.post("/tokens")
    def create_token(
        payload: TokenPayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        name = (payload.name or "API Token").strip()[:60] or "API Token"
        token = new_api_token()
        token_id = ctx.repo.api_tokens.create(name, hash_api_token(token), token[:12] + "...")
        audit(request, admin, "token.create", name)
        return {"id": token_id, "token": token, "name": name}

    @admin_router.delete("/tokens/{token_id}")
    def delete_token(
        token_id: int,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        ctx.repo.api_tokens.delete(token_id)
        audit(request, admin, "token.delete", str(token_id))
        return {"deleted": True}

    # ------------------------------------------------------------- maintenance

    @admin_router.post("/maintenance")
    async def maintenance(
        payload: MaintenancePayload,
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        result = await asyncio.to_thread(_run_maintenance, ctx, payload.action)
        audit(request, admin, "maintenance." + payload.action, detail=json.dumps(result, ensure_ascii=False))
        return result

    @admin_router.post("/logs/search/clear")
    def clear_search_logs(
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        deleted = ctx.repo.search_logs.clear()
        audit(request, admin, "logs.clear_search", detail=str(deleted))
        return {"deleted": deleted}

    # ------------------------------------------------------------ backup/export

    @admin_router.post("/backup/create")
    async def create_backup(
        request: Request,
        admin: str = Depends(require_admin_api),
        _csrf: None = Depends(require_csrf),
    ):
        path = await asyncio.to_thread(_create_backup, ctx)
        audit(request, admin, "backup.create", path.name)
        return {
            "name": path.name,
            "size": path.stat().st_size,
            "download_url": "/api/admin/backup/download?name=" + path.name,
        }

    @admin_router.get("/backup/download")
    async def download_backup(request: Request, name: str | None = None, admin: str = Depends(require_admin_api)):
        if name:
            safe_name = Path(name).name
            path = ctx.settings.backup_dir / safe_name
            if not path.exists() or not path.name.endswith(".sql"):
                raise HTTPException(status_code=404, detail="备份文件不存在")
        else:
            path = await asyncio.to_thread(_create_backup, ctx)
        return FileResponse(str(path), filename=path.name, media_type="application/octet-stream")

    @admin_router.get("/export/channels")
    def export_channels(request: Request, admin: str = Depends(require_admin_api)):
        data = ctx.repo.channels.export()
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        audit(request, admin, "export.channels", detail=str(len(data)))
        filename = "tgsearch-channels-" + time.strftime("%Y%m%d") + ".json"
        return Response(
            payload,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + filename + '"'},
        )

    @admin_router.get("/export/messages")
    def export_messages(
        request: Request,
        admin: str = Depends(require_admin_api),
        limit: int = Query(10000, ge=1, le=200000),
        channel: str | None = None,
    ):
        audit(request, admin, "export.messages", detail=str(limit))

        def rows():
            where: list[str] = []
            params: list[Any] = []
            if channel:
                where.append("lower(c.username) = lower(?)")
                params.append(channel.lstrip("@"))
            sql = (
                "SELECT m.id, m.msg_id, m.posted_at, m.text, m.media_type, m.media_url, "
                "m.link_url, m.views, m.forwards, c.username AS channel_username, c.title AS channel_title "
                "FROM messages m JOIN channels c ON c.id = m.channel_id"
            )
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY m.id ASC LIMIT ?"
            params.append(limit)
            for row in ctx.db.iter_rows(sql, params, batch_size=500):
                item = dict(row)
                item["url"] = message_url(item["channel_username"], item["msg_id"])
                yield json.dumps(item, ensure_ascii=False) + "\n"

        filename = "tgsearch-messages-" + time.strftime("%Y%m%d") + ".jsonl"
        return StreamingResponse(
            rows(),
            media_type="application/x-ndjson; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="' + filename + '"'},
        )

    # ---------------------------------------------------------------- public

    @public_router.get("/search")
    def public_search(
        request: Request,
        q: str = Query("", max_length=256),
        page: int = Query(1, ge=1),
        per_page: int = Query(20, ge=1, le=50),
        sort: str | None = None,
        channel: str | None = None,
        media: str | None = None,
        token: dict = Depends(require_public_token),
    ):
        if not q.strip() and not channel and not media:
            raise HTTPException(status_code=400, detail="缺少查询参数 q")
        try:
            result = ctx.search.search(
                q,
                page=page,
                per_page=per_page,
                sort=sort if sort in {"relevance", "newest", "oldest"} else None,
                channel=channel,
                media=media,
                source="api",
            )
        except BlockedSearchError:
            raise HTTPException(status_code=403, detail="该搜索词已被管理员屏蔽")
        items = []
        for item in result["items"]:
            snippet = _strip_tags(item.get("snippet_html") or "")
            items.append(
                {
                    "id": item["id"],
                    "msg_id": item["msg_id"],
                    "channel": {
                        "username": item["channel_username"],
                        "title": item["channel_title"],
                    },
                    "posted_at": item["posted_at"],
                    "text": item.get("text") or "",
                    "snippet": snippet,
                    "media_type": item.get("media_type"),
                    "media_url": item.get("media_url"),
                    "views": item.get("views"),
                    "forwards": item.get("forwards"),
                    "url": item["url"],
                }
            )
        return {
            "query": q,
            "total": result["total"],
            "page": result["page"],
            "pages": result["pages"],
            "per_page": result["per_page"],
            "took_ms": result["took_ms"],
            "sort": result["sort"],
            "errors": result["errors"],
            "items": items,
        }

    @public_router.get("/channels")
    def public_channels(
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
        token: dict = Depends(require_public_token),
    ):
        rows = ctx.repo.channels.list(limit=limit, offset=offset, sort="messages")
        channels = []
        for row in rows:
            channels.append(
                {
                    "username": row["username"],
                    "title": row["title"],
                    "subscribers": row["subscribers"],
                    "message_count": row["message_count"],
                    "tags": [tag.strip() for tag in (row["tags"] or "").split(",") if tag.strip()],
                    "status": row["status"],
                    "last_crawl_at": row["last_crawl_at"],
                    "url": channel_url(row["username"]),
                }
            )
        return {"total": ctx.repo.channels.count(), "channels": channels}

    @public_router.get("/stats")
    def public_stats(request: Request, token: dict = Depends(require_public_token)):
        counts = ctx.db.table_counts()
        return {
            "messages": counts.get("messages", 0),
            "channels": counts.get("channels", 0),
            "users": counts.get("users", 0),
            "crawl": ctx.repo.crawl_logs.summary(int(time.time()) - 86400),
            "server_time": int(time.time()),
        }

    return admin_router, public_router


# ------------------------------------------------------------------ helpers


def _safe_bot_status(ctx) -> dict[str, Any]:
    try:
        status = ctx.bot.status() if ctx.bot else {}
    except Exception:
        status = {}
    return status or {}


def _extract_names(raw: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for line in re.split(r"[\n,;]+", raw or ""):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        for part in parts:
            normalized = normalize_username(part)
            if normalized and normalized.lower() not in seen:
                seen.add(normalized.lower())
                names.append(normalized)
    return names


def _sanitize_tags(value: str | None) -> str:
    tags: list[str] = []
    seen: set[str] = set()
    for tag in re.split(r"[,，\s]+", value or ""):
        tag = tag.strip()[:24]
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return ",".join(tags[:20])


def _sanitize_interval(value: int | None) -> int | None:
    if value is None:
        return None
    return max(60, min(86400, int(value)))


def _strip_tags(value: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", value or ""))


def _run_maintenance(ctx, action: str) -> dict[str, Any]:
    if action == "optimize":
        ctx.db.analyze()
        ctx.db.optimize_fts()
        return {"ok": True, "action": action}
    if action == "rebuild_fts":
        ctx.db.rebuild_fts()
        return {"ok": True, "action": action}
    if action == "purge_logs":
        now = int(time.time())
        crawl = ctx.db.execute("DELETE FROM crawl_logs WHERE started_at < ?", (now - 30 * 86400,)).rowcount
        search = ctx.db.execute("DELETE FROM search_logs WHERE created_at < ?", (now - 180 * 86400,)).rowcount
        return {"ok": True, "action": action, "crawl_logs": crawl, "search_logs": search}
    if action == "apply_retention":
        days = ctx.runtime.get_int("retention_days", 0)
        if days <= 0:
            return {"ok": True, "action": action, "deleted": 0, "note": "未启用消息保留策略"}
        deleted = ctx.repo.messages.delete_older_than(int(time.time()) - days * 86400)
        return {"ok": True, "action": action, "deleted": deleted}
    if action == "checkpoint":
        ctx.db.analyze()
        return {"ok": True, "action": action, "result": "PostgreSQL 自动检查点，已刷新统计信息"}
    if action == "vacuum":
        ctx.db.vacuum()
        return {"ok": True, "action": action}
    if action == "backup":
        path = _create_backup(ctx)
        return {"ok": True, "action": action, "name": path.name, "size": path.stat().st_size}
    if action == "apply_content_rules":
        return _apply_content_rules(ctx)
    raise HTTPException(status_code=400, detail="未知维护操作")


def _parse_date_arg(ctx, value: str | None, *, end: bool = False) -> int | None:
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        tz = ZoneInfo(ctx.settings.display_tz)
    except Exception:
        tz = ZoneInfo("UTC")
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            parsed = datetime.strptime(raw, fmt).replace(tzinfo=tz)
            timestamp = int(parsed.timestamp())
            return timestamp + 86400 if end else timestamp
        except ValueError:
            continue
    return None


def _apply_content_rules(ctx, *, max_messages: int = 100000) -> dict[str, Any]:
    rules = ctx.content_filter.rules(force=True)
    if not rules:
        return {"ok": True, "action": "apply_content_rules", "scanned": 0, "deleted": 0, "hidden": 0, "note": "没有启用的规则"}
    scanned = 0
    deleted = 0
    hidden = 0
    last_id = 0
    touched_channels: set[int] = set()
    while scanned < max_messages:
        rows = ctx.db.query(
            "SELECT id, channel_id, text, link_title, link_description, hidden FROM messages "
            "WHERE id > ? ORDER BY id ASC LIMIT 500",
            (last_id,),
        )
        if not rows:
            break
        delete_ids: list[int] = []
        hide_ids: list[int] = []
        for row in rows:
            verdict = ctx.content_filter.check(
                row.get("text") or "", row.get("link_title") or "", row.get("link_description") or ""
            )
            if verdict.action == "reject":
                delete_ids.append(int(row["id"]))
                touched_channels.add(int(row["channel_id"]))
            elif verdict.action == "hide" and not row.get("hidden"):
                hide_ids.append(int(row["id"]))
                touched_channels.add(int(row["channel_id"]))
        if delete_ids:
            placeholders = ",".join("?" for _ in delete_ids)
            ctx.db.execute("DELETE FROM messages WHERE id IN (" + placeholders + ")", delete_ids)
            deleted += len(delete_ids)
        if hide_ids:
            placeholders = ",".join("?" for _ in hide_ids)
            ctx.db.execute("UPDATE messages SET hidden = 1 WHERE id IN (" + placeholders + ")", hide_ids)
            hidden += len(hide_ids)
        scanned += len(rows)
        last_id = int(rows[-1]["id"])
    for channel_id in touched_channels:
        ctx.repo.channels.refresh_counts(channel_id)
    return {
        "ok": True,
        "action": "apply_content_rules",
        "scanned": scanned,
        "deleted": deleted,
        "hidden": hidden,
    }


def _create_backup(ctx) -> Path:
    dump_binary = shutil.which("pg_dump")
    if not dump_binary:
        raise RuntimeError("pg_dump 未安装，无法创建 PostgreSQL 备份")
    ctx.settings.ensure_dirs()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    destination = ctx.settings.backup_dir / ("tgsearch-" + stamp + ".sql")
    suffix = 1
    while destination.exists():
        destination = ctx.settings.backup_dir / ("tgsearch-" + stamp + "-" + str(suffix) + ".sql")
        suffix += 1
    params = conninfo_to_dict(ctx.settings.database_dsn)
    env = os.environ.copy()
    if params.get("password"):
        env["PGPASSWORD"] = str(params["password"])
    command = [
        dump_binary,
        "--no-owner",
        "--no-privileges",
        "--clean",
        "--if-exists",
        "-h",
        str(params.get("host") or "127.0.0.1"),
        "-p",
        str(params.get("port") or 5432),
        "-U",
        str(params.get("user") or "tgsearch"),
        "-d",
        str(params.get("dbname") or "tgsearch"),
        "-f",
        str(destination),
    ]
    subprocess.run(command, check=True, env=env, capture_output=True, timeout=900)
    return destination
