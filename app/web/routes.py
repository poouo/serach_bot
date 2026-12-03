"""Server-rendered admin pages."""

from __future__ import annotations

import json
import math
import platform
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from ..config import RUNTIME_SETTING_META
from ..utils import channel_url, message_url, preview_url, truncate
from ..version import __version__
from .templating import media_label, status_text

GROUP_DEFS = [
    (
        "crawl",
        "抓取与调度",
        "控制公开频道预览抓取的频率与并发，过低可能触发 Telegram 限流。",
        [
            "crawl_enabled",
            "crawl_concurrency",
            "crawl_delay_ms",
            "crawl_interval_seconds",
            "crawl_timeout_seconds",
            "crawl_backfill_pages",
            "crawl_pages_per_run",
            "crawl_history_pages_per_run",
            "crawl_max_backoff_seconds",
            "crawl_auto_disable_after_errors",
        ],
    ),
    (
        "data",
        "索引与数据",
        "频道发现、消息保留和全局屏蔽词。屏蔽词会同时影响 Bot 与 Web 搜索。",
        [
            "discovery_enabled",
            "discovery_auto_approve",
            "discovery_min_mentions",
            "discovery_min_subscribers",
            "discovery_daily_limit",
            "retention_days",
            "analytics_enabled",
            "global_exclude_words",
        ],
    ),
    (
        "bot",
        "搜索与 Bot",
        "搜索结果条数、限流和关键词订阅提醒。",
        [
            "search_page_size",
            "bot_result_page_size",
            "bot_rate_limit_per_minute",
            "bot_alerts_enabled",
            "bot_alert_max_per_day",
            "blocked_search_terms",
            "web_search_page_size",
            "max_search_query_length",
            "cross_channel_dedupe",
            "content_dedupe_enabled",
            "content_dedupe_min_chars",
            "content_dedupe_cross_channel_only",
            "content_dedupe_delete_duplicates",
        ],
    ),
]

CHANNEL_STATUSES = ["all", "ok", "pending", "error", "private", "notfound", "paused"]


def create_web_router(ctx) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    renderer = _make_renderer(ctx)

    def login_redirect(request: Request) -> RedirectResponse:
        target = request.url.path
        if request.url.query:
            target += "?" + request.url.query
        return RedirectResponse("/login?next=" + quote(target, safe=""), status_code=303)

    def admin_or_redirect(request: Request):
        admin = ctx.auth.session_admin(request)
        if not admin:
            return None, login_redirect(request)
        return admin, None

    # ------------------------------------------------------------------ auth

    @router.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        if ctx.auth.session_admin(request):
            return RedirectResponse("/", status_code=303)
        csrf = ctx.auth.ensure_csrf(request)
        nxt = request.query_params.get("next", "/")
        return renderer(
            request,
            "login.html",
            status_code=200,
            login_page=True,
            error=None,
            next=nxt,
            csrf_token=csrf,
        )

    @router.post("/login", response_class=HTMLResponse)
    async def login_submit(request: Request):
        form = await request.form()
        csrf = str(form.get("csrf_token") or "")
        if not ctx.auth.verify_csrf(request, csrf):
            csrf = ctx.auth.ensure_csrf(request)
            return renderer(
                request,
                "login.html",
                status_code=400,
                login_page=True,
                error="页面已过期，请重试",
                next=str(form.get("next") or "/"),
                csrf_token=csrf,
            )
        ip = ctx.auth.client_ip(request)
        ok, message = ctx.auth.authenticate(
            str(form.get("username") or ""), str(form.get("password") or ""), ip
        )
        if not ok:
            csrf = ctx.auth.ensure_csrf(request)
            return renderer(
                request,
                "login.html",
                status_code=401,
                login_page=True,
                error=message,
                next=str(form.get("next") or "/"),
                csrf_token=csrf,
            )
        ctx.auth.create_session(request, str(form.get("username") or "").strip())
        nxt = str(form.get("next") or "/")
        if not nxt.startswith("/") or nxt.startswith("//"):
            nxt = "/"
        ctx.repo.audit.add(str(form.get("username") or "").strip(), "login", detail="", ip=ip)
        return RedirectResponse(nxt, status_code=303)

    @router.get("/logout")
    @router.post("/logout")
    def logout(request: Request):
        admin = ctx.auth.session_admin(request)
        if admin:
            ctx.repo.audit.add(admin, "logout", ip=ctx.auth.client_ip(request))
        ctx.auth.logout(request)
        return RedirectResponse("/login", status_code=303)

    # ------------------------------------------------------------- dashboard

    @router.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        stats = ctx.repo.dashboard()
        tz = _zone(ctx.settings.display_tz)
        offset = int(datetime.now(tz).utcoffset().total_seconds()) if datetime.now(tz).utcoffset() else 0
        chart_days = ctx.repo.messages.counts_by_day(14, offset)
        crawl_logs = [_decorate_crawl_log(row) for row in ctx.repo.crawl_logs.recent(limit=8)]
        recent_messages = []
        for row in ctx.repo.messages.recent(8):
            item = dict(row)
            item["url"] = message_url(item["channel_username"], item["msg_id"])
            item["text"] = truncate(item.get("text") or "", 160)
            item["media_type_label"] = media_label(item.get("media_type"))
            recent_messages.append(item)
        top_queries = ctx.search.top_queries(7, 8)
        return renderer(
            request,
            "dashboard.html",
            admin_username=admin,
            page_title="仪表盘",
            stats=stats,
            chart_days=chart_days,
            chart_json=json.dumps(chart_days, ensure_ascii=False),
            recent_crawls=crawl_logs,
            recent_messages=recent_messages,
            top_queries=top_queries,
            crawl_status=ctx.crawl.status(),
            bot_status=_bot_status(ctx),
        )

    @router.get("/channels", response_class=HTMLResponse)
    def channels_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        params = request.query_params
        q = (params.get("q") or "").strip()
        status_filter = params.get("status") or "all"
        enabled_filter = params.get("enabled") or "all"
        sort = params.get("sort") or "priority"
        page = _int(params.get("page"), 1)
        per_page = 20
        tag_filter = (params.get("tag") or "").strip()
        enabled = None
        if enabled_filter == "enabled":
            enabled = True
        elif enabled_filter == "disabled":
            enabled = False
        rows = ctx.repo.channels.list(
            q=q or None,
            status=None if status_filter == "all" else status_filter,
            enabled=enabled,
            tag=tag_filter or None,
            sort=sort,
            limit=per_page,
            offset=(page - 1) * per_page,
        )
        total = ctx.repo.channels.count(
            q=q or None,
            status=None if status_filter == "all" else status_filter,
            enabled=enabled,
            tag=tag_filter or None,
        )
        channels = [_decorate_channel(ctx, row) for row in rows]
        all_channels = ctx.repo.channels.all()
        tag_set: set[str] = set()
        for channel in all_channels:
            for tag in (channel.get("tags") or "").split(","):
                tag = tag.strip()
                if tag:
                    tag_set.add(tag)
        pages = max(1, math.ceil(total / per_page))
        return renderer(
            request,
            "channels.html",
            admin_username=admin,
            page_title="频道管理",
            page_subtitle="管理参与索引的公开频道，支持批量导入、抓取与健康状态监控",
            channels=channels,
            total=total,
            page=page,
            pages=pages,
            per_page=per_page,
            q=q,
            status_filter=status_filter,
            enabled_filter=enabled_filter,
            sort=sort,
            stats=ctx.repo.channels.stats(),
            crawl_status=ctx.crawl.status(),
            tag_options=sorted(tag_set),
            tag_filter=params.get("tag") or "",
            filter_qs=_filter_qs(request, "page"),
        )

    @router.get("/channels/{channel_id}", response_class=HTMLResponse)
    def channel_detail(request: Request, channel_id: int):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        channel = ctx.repo.channels.get(channel_id)
        if not channel:
            return renderer(
                request, "error.html", status_code=404, admin_username=admin, code=404, message="频道不存在或已被删除"
            )
        decorated = _decorate_channel(ctx, channel)
        page = _int(request.query_params.get("page"), 1)
        per_page = 30
        total_messages = ctx.repo.messages.count(channel_id)
        pages = max(1, math.ceil(total_messages / per_page))
        messages = []
        for row in ctx.repo.messages.recent(per_page, channel_id=channel_id, offset=(page - 1) * per_page):
            item = dict(row)
            item["url"] = message_url(channel["username"], item["msg_id"])
            item["media_type_label"] = media_label(item.get("media_type"))
            messages.append(item)
        crawl_logs = [_decorate_crawl_log(row) for row in ctx.repo.crawl_logs.recent(limit=20, channel_id=channel_id)]
        channel_stats = {
            "messages": total_messages,
            "crawl_logs": len(crawl_logs),
            "avg_duration": int(
                ctx.db.scalar(
                    "SELECT COALESCE(AVG(duration_ms),0) FROM crawl_logs WHERE channel_id = ? AND status='ok'",
                    (channel_id,),
                    default=0,
                )
                or 0
            ),
        }
        return renderer(
            request,
            "channel_detail.html",
            admin_username=admin,
            page_title="频道详情",
            page_subtitle="@" + channel["username"],
            channel=decorated,
            messages=messages,
            total_messages=total_messages,
            page=page,
            pages=pages,
            per_page=per_page,
            crawl_logs=crawl_logs,
            channel_stats=channel_stats,
            filter_qs=_filter_qs(request, "page"),
            crawl_status=ctx.crawl.status(),
        )

    # ---------------------------------------------------------------- search

    @router.get("/search", response_class=HTMLResponse)
    def search_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        params = request.query_params
        q = (params.get("q") or "").strip()
        channel_filter = (params.get("channel") or "").strip()
        media_filter = (params.get("type") or "").strip()
        sort = params.get("sort") or "relevance"
        page = _int(params.get("page"), 1)
        per_page = ctx.runtime.get_int("web_search_page_size", 20)
        per_page = max(5, min(per_page, 100))
        result: dict[str, Any] = {
            "items": [],
            "total": 0,
            "page": page,
            "pages": 1,
            "per_page": per_page,
            "took_ms": 0,
            "errors": [],
        }
        has_query = bool(q or channel_filter or media_filter)
        if has_query:
            result = ctx.search.search(
                q,
                page=page,
                per_page=per_page,
                sort=sort if sort in {"relevance", "newest", "oldest"} else None,
                channel=channel_filter or None,
                media=media_filter or None,
                source="web",
            )
        channels = ctx.repo.channels.list(limit=200, sort="messages")
        channel_options = [{"username": row["username"], "title": row["title"]} for row in channels]
        return renderer(
            request,
            "search.html",
            admin_username=admin,
            page_title="搜索索引",
            page_subtitle="在全部公开频道索引中检索，支持字段过滤和精确短语",
            q=q,
            items=result["items"],
            total=result["total"],
            page=result["page"],
            pages=result["pages"],
            per_page=result["per_page"],
            took_ms=result["took_ms"],
            sort=sort,
            channel_filter=channel_filter,
            media_filter=media_filter,
            errors=result["errors"],
            has_query=has_query,
            channels=channel_options,
            top_queries=ctx.search.top_queries(7, 10),
            filter_qs=_filter_qs(request, "page"),
        )

    # ------------------------------------------------------------- discovery

    @router.get("/discovery", response_class=HTMLResponse)
    def discovery_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        params = request.query_params
        status_filter = params.get("status") or "new"
        q = (params.get("q") or "").strip()
        page = _int(params.get("page"), 1)
        per_page = 20
        rows = ctx.repo.discoveries.list(
            status=None if status_filter == "all" else status_filter,
            limit=per_page,
            offset=(page - 1) * per_page,
            q=q or None,
        )
        total = ctx.repo.discoveries.count(None if status_filter == "all" else status_filter)
        existing = {row["username"].lower() for row in ctx.repo.channels.all()}
        items = []
        for row in rows:
            item = dict(row)
            item["in_library"] = item["username"].lower() in existing
            item["preview_url"] = preview_url(item["username"])
            items.append(item)
        counts = {
            "new": ctx.repo.discoveries.count("new"),
            "added": ctx.repo.discoveries.count("added"),
            "ignored": ctx.repo.discoveries.count("ignored"),
        }
        counts["all"] = sum(counts.values())
        pages = max(1, math.ceil(total / per_page))
        return renderer(
            request,
            "discovery.html",
            admin_username=admin,
            page_title="频道发现",
            page_subtitle="从已索引消息中挖掘出的新公开频道，确认后加入抓取队列",
            items=items,
            counts=counts,
            total=total,
            page=page,
            pages=pages,
            q=q,
            status_filter=status_filter,
            filter_qs=_filter_qs(request, "page"),
        )

    # ----------------------------------------------------------------- users

    @router.get("/users", response_class=HTMLResponse)
    def users_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        params = request.query_params
        q = (params.get("q") or "").strip()
        page = _int(params.get("page"), 1)
        per_page = 30
        rows = ctx.repo.users.list(q=q or None, limit=per_page, offset=(page - 1) * per_page)
        total = ctx.repo.users.count()
        pages = max(1, math.ceil(total / per_page))
        return renderer(
            request,
            "users.html",
            admin_username=admin,
            page_title="Bot 用户",
            page_subtitle="查看使用搜索机器人的 Telegram 用户与偏好设置",
            users=rows,
            total=total,
            page=page,
            pages=pages,
            q=q,
            stats={"total": total, "active_7d": ctx.repo.users.active_count(7)},
            filter_qs=_filter_qs(request, "page"),
        )

    # ------------------------------------------------------------------ logs

    @router.get("/logs", response_class=HTMLResponse)
    def logs_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        params = request.query_params
        tab = params.get("tab") or "crawl"
        status_filter = params.get("status") or "all"
        crawl_logs = [
            _decorate_crawl_log(row)
            for row in ctx.repo.crawl_logs.recent(
                limit=100, status=None if status_filter == "all" else status_filter
            )
        ]
        search_logs = ctx.repo.search_logs.recent(100)
        audit_logs = ctx.repo.audit.recent(100)
        summary = ctx.repo.crawl_logs.summary(int(time.time()) - 86400)
        return renderer(
            request,
            "logs.html",
            admin_username=admin,
            page_title="日志与监控",
            page_subtitle="抓取任务、搜索请求与管理操作记录",
            tab=tab,
            status_filter=status_filter,
            crawl_logs=crawl_logs,
            search_logs=search_logs,
            audit_logs=audit_logs,
            crawl_summary=summary,
        )

    # --------------------------------------------------------------- content

    @router.get("/content", response_class=HTMLResponse)
    def content_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        params = request.query_params
        q = (params.get("q") or "").strip()
        channel_filter = (params.get("channel") or "").strip()
        media_filter = (params.get("media") or "all").strip()
        hidden_filter = (params.get("hidden") or "all").strip()
        date_from_raw = (params.get("date_from") or "").strip()
        date_to_raw = (params.get("date_to") or "").strip()
        page = _int(params.get("page"), 1)
        per_page = 25
        hidden = None
        if hidden_filter == "hidden":
            hidden = True
        elif hidden_filter == "visible":
            hidden = False
        date_from = _date_ts(date_from_raw, tz_name=ctx.settings.display_tz)
        date_to = _date_ts(date_to_raw, end=True, tz_name=ctx.settings.display_tz)
        messages = ctx.repo.messages.list_admin(
            q=q or None,
            channel=channel_filter or None,
            media=None if media_filter in {"", "all"} else media_filter,
            hidden=hidden,
            date_from=date_from,
            date_to=date_to,
            limit=per_page,
            offset=(page - 1) * per_page,
        )
        for item in messages:
            item["url"] = message_url(item["channel_username"], item["msg_id"])
            item["media_type_label"] = media_label(item.get("media_type"))
        total = ctx.repo.messages.count_admin(
            q=q or None,
            channel=channel_filter or None,
            media=None if media_filter in {"", "all"} else media_filter,
            hidden=hidden,
            date_from=date_from,
            date_to=date_to,
        )
        pages = max(1, math.ceil(total / per_page))
        total_all = ctx.repo.messages.count_admin()
        hidden_count = ctx.repo.messages.count_admin(hidden=True)
        channel_options = [
            {"username": row["username"], "title": row["title"]}
            for row in ctx.repo.channels.list(limit=500, sort="messages")
        ]
        return renderer(
            request,
            "content.html",
            admin_username=admin,
            page_title="内容管理",
            page_subtitle="查看、筛选、隐藏或删除已抓取的数据，支持按规则批量清理",
            messages=messages,
            total=total,
            page=page,
            pages=pages,
            per_page=per_page,
            q=q,
            channel_filter=channel_filter,
            media_filter=media_filter,
            hidden_filter=hidden_filter,
            date_from=date_from_raw,
            date_to=date_to_raw,
            channels=channel_options,
            stats={"total": total_all, "hidden": hidden_count, "visible": max(0, total_all - hidden_count)},
            filter_qs=_filter_qs(request, "page"),
        )

    @router.get("/filters", response_class=HTMLResponse)
    def filters_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        rules = []
        for row in ctx.repo.content_rules.list():
            item = dict(row)
            item["match_type_label"] = "正则" if item["match_type"] == "regex" else "关键词"
            item["action_label"] = "丢弃" if item["action"] == "reject" else "隐藏"
            rules.append(item)
        total_all = ctx.repo.messages.count_admin()
        hidden_count = ctx.repo.messages.count_admin(hidden=True)
        stats = {
            "total": len(rules),
            "enabled": sum(1 for rule in rules if rule.get("enabled")),
            "reject": sum(1 for rule in rules if rule.get("action") == "reject"),
            "hide": sum(1 for rule in rules if rule.get("action") == "hide"),
        }
        return renderer(
            request,
            "filters.html",
            admin_username=admin,
            page_title="过滤规则",
            page_subtitle="抓取时丢弃或隐藏违规内容，也可对已有数据批量应用",
            rules=rules,
            stats=stats,
            content_stats={"total": total_all, "hidden": hidden_count},
        )

    # -------------------------------------------------------------- settings

    @router.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        tab_meta = {
            "crawl": "抓取参数、调度频率与内容保留策略，保存后立即生效",
            "bot": "Telegram Bot Token、Webhook 与运行状态",
            "mtproto": "可选 MTProto 用户账号采集源与登录",
            "tokens": "创建和管理第三方系统使用的 API 令牌",
            "system": "运行时环境、访问地址与部署信息",
        }
        active_tab = str(request.query_params.get("tab") or "crawl").lower()
        if active_tab not in tab_meta:
            active_tab = "crawl"
        current = ctx.runtime.all()
        current.pop("bot_token", None)
        current.pop("bot_webhook_secret", None)
        current.pop("mtproto_api_hash", None)
        current.pop("mtproto_session", None)
        groups = []
        for key, title, desc, keys in GROUP_DEFS:
            items = []
            for setting_key in keys:
                meta = RUNTIME_SETTING_META.get(setting_key, {})
                items.append(
                    {
                        "key": setting_key,
                        "label": meta.get("label", setting_key),
                        "type": meta.get("type", "text"),
                        "help": meta.get("help", ""),
                        "min": meta.get("min", ""),
                        "max": meta.get("max", ""),
                        "value": current.get(setting_key, ""),
                    }
                )
            groups.append({"key": key, "title": title, "desc": desc, "items": items})
        current_base_url = str(ctx.runtime.get("base_url", "") or "").strip()
        server = {
            "version": __version__,
            "python": platform.python_version(),
            "database": "PostgreSQL",
            "data_dir": str(ctx.settings.data_dir),
            "db_size": ctx.db.size_bytes(),
            "base_url": current_base_url,
            "webhook_suggested_url": (current_base_url.rstrip("/") + "/telegram/webhook") if current_base_url else "",
            "display_tz": ctx.settings.display_tz,
            "started_at": ctx.started_at,
            "uptime": int(time.time()) - ctx.started_at,
            "fts": "PostgreSQL 全文检索（tsvector/GIN）已启用",
        }
        return renderer(
            request,
            "settings.html",
            admin_username=admin,
            page_title="系统设置",
            page_subtitle=tab_meta[active_tab],
            active_tab=active_tab,
            setting_groups=groups,
            settings=current,
            bot_status=_bot_status(ctx),
            mtproto_status=ctx.mtproto.status() if ctx.mtproto is not None else {},
            tokens=ctx.repo.api_tokens.list(),
            server=server,
            crawl_status=ctx.crawl.status(),
        )

    # ------------------------------------------------------------------ backup

    @router.get("/backup", response_class=HTMLResponse)
    def backup_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        backups = []
        try:
            for entry in sorted(
                ctx.settings.backup_dir.glob("*.sql"), key=lambda item: item.stat().st_mtime, reverse=True
            )[:20]:
                stat = entry.stat()
                backups.append({"name": entry.name, "size": stat.st_size, "created_at": int(stat.st_mtime)})
        except OSError:
            pass
        integrity = ctx.db.integrity_check()
        db_info = {
            "size": ctx.db.size_bytes(),
            "counts": ctx.repo.db.table_counts(),
            "integrity": integrity,
            "path": ctx.settings.db_host + ":" + str(ctx.settings.db_port) + "/" + ctx.settings.db_name,
            "engine": "PostgreSQL",
        }
        return renderer(
            request,
            "backup.html",
            admin_username=admin,
            page_title="备份与导出",
            page_subtitle="数据库快照、JSONL 导出、频道导入与索引维护",
            db_info=db_info,
            backups=backups,
            crawl_status=ctx.crawl.status(),
        )

    # ----------------------------------------------------------------- account

    @router.get("/account", response_class=HTMLResponse)
    def account_page(request: Request):
        admin, redirect = admin_or_redirect(request)
        if redirect:
            return redirect
        admin_row = ctx.repo.admins.get(admin) or {}
        return renderer(
            request,
            "account.html",
            admin_username=admin,
            page_title="账户设置",
            page_subtitle="修改管理员密码与查看登录信息",
            admin=admin_row,
            message=request.query_params.get("msg"),
            level=request.query_params.get("level") or "info",
        )

    @router.post("/account/password", response_class=HTMLResponse)
    async def account_password(request: Request):
        admin = ctx.auth.session_admin(request)
        if not admin:
            return login_redirect(request)
        form = await request.form()
        csrf = str(form.get("csrf_token") or "")
        if not ctx.auth.verify_csrf(request, csrf):
            return RedirectResponse("/account?msg=CSRF校验失败，请重试&level=error", status_code=303)
        ok, message = ctx.auth.change_password(
            admin,
            str(form.get("current_password") or ""),
            str(form.get("new_password") or ""),
        )
        if ok:
            ctx.repo.audit.add(admin, "change_password", ip=ctx.auth.client_ip(request))
            return RedirectResponse("/account?msg=" + quote(message) + "&level=success", status_code=303)
        return RedirectResponse("/account?msg=" + quote(message) + "&level=error", status_code=303)

    return router


# ---------------------------------------------------------------- helpers


def _make_renderer(ctx):
    cache: dict[str, Any] = {"ts": 0.0, "nav": {}}

    def nav_badges() -> dict[str, int]:
        now = time.time()
        if now - cache["ts"] > 15:
            cache["nav"] = {
                "channels": ctx.repo.channels.count(),
                "discoveries": ctx.repo.discoveries.count("new"),
                "users": ctx.repo.users.count(),
            }
            cache["ts"] = now
        return dict(cache["nav"])

    def render(request: Request, template: str, *, status_code: int = 200, **context: Any):
        admin = context.get("admin_username")
        if admin is None:
            admin = ctx.auth.session_admin(request)
        context.setdefault("admin_username", admin)
        context.setdefault("csrf_token", ctx.auth.ensure_csrf(request))
        context.setdefault("current_path", request.url.path)
        context.setdefault(
            "crawl_status",
            {"active": 0, "pending": 0, "queued_tasks": 0, "crawl_enabled": ctx.runtime.get_bool("crawl_enabled", True)},
        )
        context.setdefault("nav_badges", nav_badges())
        context.setdefault("now_ts", int(time.time()))
        context.setdefault("bot_active", bool(str(ctx.runtime.get("bot_token", "") or "").strip()))
        context.setdefault("flash", None)
        return ctx.templates.TemplateResponse(request, template, context, status_code=status_code)

    return render


def _zone(name: str):
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def _date_ts(value: str | None, *, end: bool = False, tz_name: str = "Asia/Shanghai") -> int | None:
    if not value:
        return None
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("UTC")
    parsed = None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            parsed = datetime.strptime(value.strip(), fmt).replace(tzinfo=tz)
            break
        except ValueError:
            continue
    if parsed is None:
        return None
    timestamp = int(parsed.timestamp())
    return timestamp + 86400 if end else timestamp


def _int(value: Any, default: int) -> int:
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def _filter_qs(request: Request, *exclude: str) -> str:
    pairs = [(key, value) for key, value in request.query_params.multi_items() if key not in exclude and value != ""]
    return urlencode(pairs)


def _bot_status(ctx) -> dict[str, Any]:
    status: dict[str, Any] = {}
    if ctx.bot is not None:
        try:
            status = ctx.bot.status() or {}
        except Exception:
            status = {}
    if not isinstance(status, dict):
        status = {}
    token = str(ctx.runtime.get("bot_token", "") or "").strip()
    enabled = bool(status.get("enabled", ctx.runtime.get_bool("bot_enabled", True)))
    base = {
        "configured": bool(status.get("configured", bool(token))),
        "enabled": enabled,
        "running": bool(status.get("running")),
        "username": str(status.get("username") or ctx.runtime.get("bot_username", "") or ""),
        "webhook_url": str(status.get("webhook_url") or ctx.runtime.get("bot_webhook_url", "") or ""),
        "webhook_secret_configured": bool(
            status.get("webhook_secret_configured")
            or str(ctx.runtime.get("bot_webhook_secret", "") or "").strip()
        ),
        "mode": str(status.get("mode") or "disabled"),
        "last_error": str(status.get("last_error") or ""),
        "note": "",
    }
    if not base["configured"]:
        base["note"] = "还没有配置 Bot Token。保存后会自动启动 Bot，无需重建容器。"
    elif not base["enabled"]:
        base["note"] = "Bot 已停用；打开启用开关并保存即可启动。"
    elif not base["running"]:
        base["note"] = "Bot 已配置但当前未运行。" + (
            " 错误：" + base["last_error"] if base["last_error"] else " 请检查 Token 是否有效或稍后重试。"
        )
    return base


def _decorate_channel(ctx, channel: dict[str, Any]) -> dict[str, Any]:
    item = dict(channel)
    item["url"] = channel_url(item["username"])
    item["preview_url"] = preview_url(item["username"])
    item["status_label"] = status_text(item.get("status"))
    item["busy"] = ctx.crawl.is_busy(item["id"])
    item["interval_value"] = item.get("interval_seconds") or ctx.runtime.get_int("crawl_interval_seconds", 900)
    item["tag_list"] = [tag.strip() for tag in (item.get("tags") or "").split(",") if tag.strip()]
    item["initial"] = (item.get("title") or item["username"])[:1].upper()
    return item


def _decorate_crawl_log(row: dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    item["status_label"] = status_text(item.get("status"))
    item["channel_url"] = "https://t.me/" + (item.get("channel_username") or "")
    return item
