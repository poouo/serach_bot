r"""Offline UI preview generator for the TG Search admin panel.

Renders every Jinja2 template with representative sample context (matching the
real route contexts in app/web/routes.py) into data/ui_preview/*.html, so the
templates can be checked without starting the server.

Usage:
    $env:PYTHONIOENCODING='utf-8'
    .\.venv\Scripts\python.exe scripts/ui_preview.py [page ...]

Exit code 1 when any template fails to render.
"""

from __future__ import annotations

import json
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TEMPLATE_DIR = ROOT / "app" / "web" / "templates"
OUT_DIR = ROOT / "data" / "ui_preview"

from app.version import __version__ as VERSION  # noqa: E402

APP_NAME = "TG Search"
DISPLAY_TZ = "Asia/Shanghai"

MEDIA_LABELS = {
    "photo": "图片",
    "video": "视频",
    "document": "文件",
    "audio": "音频",
    "voice": "语音",
    "sticker": "贴纸",
    "poll": "投票",
    "location": "位置",
    "contact": "联系人",
    "link": "链接",
    "text": "文本",
}
STATUS_LABELS = {
    "pending": "待抓取",
    "ok": "正常",
    "error": "异常",
    "paused": "已暂停",
    "private": "非公开",
    "notfound": "不存在",
    "running": "进行中",
    "success": "成功",
    "failed": "失败",
    "cancelled": "已取消",
    "added": "已添加",
    "ignored": "已忽略",
    "new": "待处理",
    "skipped": "跳过",
}


def media_label(value: str | None) -> str:
    if not value:
        return "文本"
    return MEDIA_LABELS.get(value, value)


def status_text(value: str | None) -> str:
    if not value:
        return "未知"
    return STATUS_LABELS.get(value, value)


def build_environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=False,
        lstrip_blocks=False,
    )
    tz = ZoneInfo(DISPLAY_TZ)

    def fmt_dt(ts, with_year: bool = False) -> str:
        if not ts:
            return "—"
        try:
            dt = datetime.fromtimestamp(int(ts), tz=tz)
        except (OverflowError, OSError, ValueError):
            return "—"
        return dt.strftime("%Y-%m-%d %H:%M" if with_year else "%m-%d %H:%M")

    def fmt_date(ts) -> str:
        if not ts:
            return "—"
        try:
            return datetime.fromtimestamp(int(ts), tz=tz).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return "—"

    def ago(ts) -> str:
        if not ts:
            return "—"
        delta = int(time.time()) - int(ts)
        if delta < 60:
            return "刚刚"
        if delta < 3600:
            return str(delta // 60) + " 分钟前"
        if delta < 86400:
            return str(delta // 3600) + " 小时前"
        if delta < 86400 * 30:
            return str(delta // 86400) + " 天前"
        return fmt_date(ts)

    def fmt_count(value) -> str:
        if value is None:
            return "0"
        value = float(value)
        if value >= 1_000_000_000:
            return ("%.1fB" % (value / 1_000_000_000)).replace(".0B", "B")
        if value >= 1_000_000:
            return ("%.1fM" % (value / 1_000_000)).replace(".0M", "M")
        if value >= 1_000:
            return ("%.1fK" % (value / 1_000)).replace(".0K", "K")
        return str(int(value))

    def fmt_bytes(size) -> str:
        if not size:
            return "0 B"
        size = float(size)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024 or unit == "TB":
                return ("%.1f %s" % (size, unit)).replace(".0 ", " ")
            size /= 1024
        return "%.1f TB" % size

    def fmt_duration(ms) -> str:
        if not ms or ms < 0:
            return "0s"
        seconds = ms / 1000.0
        if seconds < 1:
            return "%dms" % int(ms)
        if seconds < 60:
            return "%.1fs" % seconds
        minutes = seconds / 60
        if minutes < 60:
            return "%.0fm" % minutes
        return "%.1fh" % (minutes / 60)

    def pct(part, total) -> float:
        try:
            if not total:
                return 0.0
            return round(float(part) / float(total) * 100, 1)
        except (TypeError, ValueError, ZeroDivisionError):
            return 0.0

    env.globals.update(
        app_name=APP_NAME,
        version=VERSION,
        media_label=media_label,
        status_text=status_text,
        fmt_dt=fmt_dt,
        fmt_date=fmt_date,
        ago=ago,
        fmt_count=fmt_count,
        fmt_bytes=fmt_bytes,
        fmt_ms=fmt_duration,
        pct=pct,
        display_tz=DISPLAY_TZ,
        now_ts=int(time.time()),
    )
    return env


NOW = int(time.time())


def ts(minutes: int = 0, days: int = 0) -> int:
    return NOW - minutes * 60 - days * 86400


def common_context(path: str = "/") -> dict:
    return {
        "csrf_token": "preview-csrf-token",
        "current_path": path,
        "admin_username": "admin",
        "bot_active": True,
        "nav_badges": {"channels": 42, "discoveries": 7, "users": 128},
        "crawl_status": {
            "active": 1,
            "pending": 5,
            "queued_tasks": 2,
            "crawl_enabled": True,
        },
        "now_ts": NOW,
        "display_tz": DISPLAY_TZ,
    }


def channel_row(idx: int = 1, **overrides) -> dict:
    usernames = ["durov", "telegram", "tgsearch_lab", "ai_daily", "dev_news", "photo_world"]
    username = usernames[(idx - 1) % len(usernames)]
    statuses = ["ok", "ok", "error", "pending", "paused", "ok"]
    status = statuses[(idx - 1) % len(statuses)]
    tags = ["新闻,国际", "官方", "工具,搜索", "AI,科技", "开发,资讯", "摄影,图片"][(idx - 1) % 6]
    row = {
        "id": idx,
        "username": username,
        "title": ["Telegram 官方频道", "Telegram", "TG Search 实验室", "AI 每日观察", "开发者资讯", "摄影世界"][(idx - 1) % 6],
        "description": "这是一个用于展示 UI 的示例频道描述，内容来自公开频道预览页。",
        "avatar_url": "",
        "subscribers": [1200000, 980000, 45000, 12000, 8300, 210000][(idx - 1) % 6],
        "enabled": 1 if status != "paused" else 0,
        "priority": 80 - idx * 7,
        "interval_seconds": [900, 1800, 3600, 7200, 900, 600][(idx - 1) % 6],
        "tags": tags,
        "tag_list": [tag for tag in tags.split(",") if tag],
        "source": ["manual", "manual", "discovery", "import", "manual", "discovery"][(idx - 1) % 6],
        "status": status,
        "status_label": status_text(status),
        "last_error": "请求超时（示例错误，仅用于预览）" if status == "error" else "",
        "error_count": 3 if status == "error" else 0,
        "success_count": 10 + idx,
        "last_crawl_at": ts(minutes=8 * idx),
        "next_crawl_at": ts(minutes=-12 * idx),
        "last_duration_ms": 820 + idx * 160,
        "message_count": 1800 * idx,
        "newest_msg_id": 98000 + idx,
        "oldest_msg_id": 1200 + idx,
        "backfill_done": 1 if idx % 2 == 0 else 0,
        "created_at": ts(days=30 + idx),
        "updated_at": ts(minutes=5 * idx),
        "busy": idx == 3,
        "url": "https://t.me/" + username,
        "preview_url": "https://t.me/s/" + username,
        "interval_value": 900,
        "initial": username[:1].upper(),
    }
    row.update(overrides)
    return row


def message_row(idx: int = 1, hidden: int = 0, **overrides) -> dict:
    media_types = ["text", "photo", "video", "document", "link"]
    media_type = media_types[(idx - 1) % len(media_types)]
    row = {
        "id": 1000 + idx,
        "channel_id": idx,
        "msg_id": 90000 + idx,
        "posted_at": ts(minutes=30 * idx),
        "text": "示例消息 #%d：这是一条用于预览界面的中文消息，包含 #Telegram 与搜索关键词 <script>，模板应当对其进行 HTML 转义。" % idx,
        "html": "<p>示例消息</p>",
        "search_tokens": "",
        "media_type": media_type,
        "media_type_label": media_label(media_type),
        "media_url": "",
        "thumb_url": "",
        "link_url": "https://example.com/article/%d" % idx if media_type == "link" else None,
        "link_title": "示例链接标题" if media_type == "link" else None,
        "link_description": None,
        "link_image": None,
        "views": 1200 * idx + 35,
        "forwards": 40 * idx + 3,
        "replies": idx,
        "reply_to_msg_id": None,
        "forwarded_from": None,
        "hashtags": "Telegram,搜索",
        "mentions": "",
        "reactions": "",
        "is_pinned": 1 if idx == 2 else 0,
        "edited_at": None,
        "ingested_at": ts(minutes=25 * idx),
        "hidden": hidden,
        "channel_username": ["durov", "tgsearch_lab", "ai_daily", "dev_news", "photo_world"][(idx - 1) % 5],
        "channel_title": ["Telegram", "TG Search 实验室", "AI 每日观察", "开发者资讯", "摄影世界"][(idx - 1) % 5],
        "channel_avatar": "",
        "url": "https://t.me/durov/" + str(90000 + idx),
        "snippet_html": "这是一条 <mark>搜索</mark> 结果摘要，命中关键词 <mark>Telegram</mark>，其余文本正常显示。",
    }
    row.update(overrides)
    return row


def crawl_log(idx: int = 1, status: str = "ok", **overrides) -> dict:
    row = {
        "id": idx,
        "channel_id": idx,
        "channel_username": ["durov", "telegram", "tgsearch_lab", "ai_daily", "dev_news"][(idx - 1) % 5],
        "channel_url": "https://t.me/durov",
        "started_at": ts(minutes=12 * idx),
        "finished_at": ts(minutes=12 * idx - 1),
        "status": status,
        "status_label": status_text(status),
        "pages": 3 + idx,
        "messages_new": 12 * idx,
        "messages_updated": idx,
        "duration_ms": 830 + idx * 210,
        "error": "抓取失败：预览页返回 429（示例错误）" if status == "error" else "",
    }
    row.update(overrides)
    return row


def dashboard_stats() -> dict:
    return {
        "channels": {"total": 42, "enabled": 38, "ok": 31, "error": 4, "private": 2, "pending": 3, "paused": 4, "notfound": 1},
        "messages": 128450,
        "messages_today": 2340,
        "messages_week": 15680,
        "users": 128,
        "active_users": 37,
        "discoveries": 7,
        "search_today": 486,
        "crawl": {"total": 214, "ok": 198, "error": 12, "running": 4, "new_messages": 5230, "avg_ms": 1240},
        "due_channels": 5,
        "db_size": 24641536,
        "media": [
            {"media_type": "text", "c": 88000},
            {"media_type": "photo", "c": 24300},
            {"media_type": "video", "c": 7600},
            {"media_type": "document", "c": 4300},
            {"media_type": "link", "c": 3120},
            {"media_type": "audio", "c": 1130},
        ],
        "top_channels": [channel_row(idx) for idx in range(1, 7)],
        "counts": {"channels": 42, "messages": 128450, "users": 128, "discoveries": 7, "search_logs": 3200, "audit_logs": 512},
    }


def chart_days() -> list[dict]:
    values = [120, 168, 142, 210, 240, 198, 176, 265, 288, 240, 310, 342, 298, 360]
    days = []
    for index, count in enumerate(values):
        day = datetime.fromtimestamp(NOW - (len(values) - 1 - index) * 86400, tz=ZoneInfo(DISPLAY_TZ))
        days.append({"day": day.strftime("%Y-%m-%d"), "count": count})
    return days


def top_queries() -> list[dict]:
    return [
        {"query": "AI 模型", "hits": 42, "last_at": ts(minutes=12)},
        {"query": "Telegram 搜索", "hits": 35, "last_at": ts(minutes=48)},
        {"query": "开源项目", "hits": 27, "last_at": ts(minutes=90)},
        {"query": "教程", "hits": 19, "last_at": ts(minutes=240)},
        {"query": "招聘", "hits": 12, "last_at": ts(days=1)},
    ]


def sample_contexts() -> dict[str, dict]:
    base = common_context
    contexts: dict[str, dict] = {}

    contexts["login"] = {
        **base("/login"),
        "error": None,
        "next": "/",
    }
    contexts["login_error"] = {
        **base("/login"),
        "error": "用户名或密码错误，请重试（示例错误提示）",
        "next": "/channels",
    }

    contexts["dashboard"] = {
        **base("/"),
        "stats": dashboard_stats(),
        "chart_days": chart_days(),
        "chart_json": json.dumps(chart_days(), ensure_ascii=False),
        "top_queries": top_queries(),
        "recent_crawls": [crawl_log(idx, "ok" if idx != 2 else "error") for idx in range(1, 9)],
        "recent_messages": [message_row(idx) for idx in range(1, 9)],
    }

    contexts["channels"] = {
        **base("/channels"),
        "channels": [channel_row(idx) for idx in range(1, 7)],
        "total": 42,
        "page": 2,
        "pages": 3,
        "per_page": 20,
        "q": "search",
        "status_filter": "all",
        "enabled_filter": "enabled",
        "sort": "priority",
        "stats": {"total": 42, "enabled": 38, "ok": 31, "error": 4, "private": 2, "pending": 3, "paused": 4, "notfound": 1},
        "tag_options": ["AI", "工具", "开发", "新闻", "搜索", "摄影"],
        "tag_filter": "工具",
        "filter_qs": "q=search&enabled=enabled&sort=priority",
    }

    contexts["channel_detail"] = {
        **base("/channels/3"),
        "channel": channel_row(3, description="示例频道说明，用于展示频道详情页头部与信息区。"),
        "messages": [message_row(idx) for idx in range(1, 7)],
        "total_messages": 3400,
        "page": 2,
        "pages": 5,
        "per_page": 30,
        "crawl_logs": [crawl_log(idx, "ok" if idx != 3 else "error") for idx in range(1, 9)],
        "channel_stats": {"messages": 3400, "crawl_logs": 8, "avg_duration": 1240},
        "filter_qs": "",
    }

    contexts["search"] = {
        **base("/search"),
        "q": "Telegram 搜索",
        "items": [message_row(idx) for idx in range(1, 6)],
        "total": 128,
        "page": 2,
        "pages": 7,
        "per_page": 20,
        "took_ms": 46,
        "sort": "newest",
        "channel_filter": "tgsearch_lab",
        "media_filter": "photo",
        "errors": ["顶部已忽略部分筛选条件：views:>abc"],
        "has_query": True,
        "channels": [{"username": row["username"], "title": row["title"]} for row in (channel_row(idx) for idx in range(1, 5))],
        "top_queries": top_queries(),
        "filter_qs": "q=Telegram&type=photo",
    }

    discovery_titles = ["频道发现样例 A", "频道发现样例 B", "频道发现样例 C", "频道发现样例 D", "频道发现样例 E"]
    contexts["discovery"] = {
        **base("/discovery"),
        "items": [
            {
                "username": "discovered_%d" % idx,
                "title": discovery_titles[idx - 1],
                "subscribers": 12000 * idx if idx != 4 else None,
                "source_channel_id": idx,
                "source_username": ["durov", "tgsearch_lab", "ai_daily", "dev_news", "photo_world"][idx - 1],
                "seen_count": idx * 3,
                "first_seen_at": ts(days=idx + 2),
                "last_seen_at": ts(minutes=idx * 37),
                "status": ["new", "new", "added", "ignored", "new"][idx - 1],
                "in_library": idx == 3,
                "preview_url": "https://t.me/s/discovered_%d" % idx,
            }
            for idx in range(1, 6)
        ],
        "counts": {"new": 7, "added": 12, "ignored": 3, "all": 22},
        "total": 22,
        "page": 1,
        "pages": 2,
        "q": "",
        "status_filter": "new",
        "filter_qs": "status=new",
    }

    contexts["users"] = {
        **base("/users"),
        "users": [
            {
                "telegram_id": 100200300 + idx,
                "username": "user_%d" % idx if idx % 2 else "",
                "first_name": ["张小明", "Alice", "李华", "Bob", "王芳"][idx - 1],
                "language": ["zh", "en", "zh", "en", "zh"][idx - 1],
                "results_per_page": [5, 10, 5, 8, 5][idx - 1],
                "hide_nsfw": idx % 2,
                "is_blocked": 1 if idx == 4 else 0,
                "search_count": 12 * idx,
                "created_at": ts(days=20 + idx),
                "last_seen_at": ts(minutes=idx * 18),
            }
            for idx in range(1, 6)
        ],
        "total": 128,
        "page": 1,
        "pages": 5,
        "q": "",
        "stats": {"total": 128, "active_7d": 37},
        "filter_qs": "",
    }

    contexts["logs"] = {
        **base("/logs"),
        "tab": "search",
        "status_filter": "all",
        "crawl_logs": [crawl_log(idx, "ok" if idx % 3 else "error") for idx in range(1, 8)],
        "search_logs": [
            {
                "id": idx,
                "query": ["AI 模型", "Telegram 搜索", "开源项目", "教程"][idx - 1],
                "source": ["web", "bot", "api", "web"][idx - 1],
                "results": 40 * idx,
                "latency_ms": 32 * idx,
                "user_id": 100200300 + idx if idx % 2 else None,
                "created_at": ts(minutes=idx * 7),
            }
            for idx in range(1, 5)
        ],
        "audit_logs": [
            {
                "id": idx,
                "admin": "admin",
                "action": ["login", "channels.add", "settings.update", "backup.create"][idx - 1],
                "target": ["", "durov", "", ""][idx - 1],
                "detail": "示例审计详情",
                "ip": "127.0.0.1",
                "created_at": ts(minutes=idx * 25),
            }
            for idx in range(1, 5)
        ],
        "crawl_summary": {"total": 214, "ok": 198, "error": 12, "running": 4, "new_messages": 5230, "avg_ms": 1240},
    }
    contexts["logs_audit"] = {**contexts["logs"], "tab": "audit", "status_filter": "ok"}
    contexts["logs_crawl"] = {**contexts["logs"], "tab": "crawl", "status_filter": "error"}

    contexts["content"] = {
        **base("/content"),
        "messages": [message_row(idx, hidden=1 if idx in (2, 5) else 0) for idx in range(1, 6)],
        "total": 86,
        "page": 2,
        "pages": 4,
        "per_page": 25,
        "q": "搜索",
        "channel_filter": "tgsearch_lab",
        "media_filter": "photo",
        "hidden_filter": "all",
        "date_from": "2026-11-01",
        "date_to": "2026-12-02",
        "channels": [{"username": row["username"], "title": row["title"]} for row in (channel_row(idx) for idx in range(1, 5))],
        "stats": {"total": 128450, "hidden": 3210, "visible": 125240},
        "filter_qs": "q=搜索&media=photo",
    }

    contexts["filters"] = {
        **base("/filters"),
        "rules": [
            {
                "id": 1,
                "name": "拦截加微信广告",
                "pattern": "加微信|代理加微|返佣",
                "match_type": "keyword",
                "match_type_label": "关键词",
                "action": "reject",
                "action_label": "丢弃",
                "enabled": 1,
                "hit_count": 128,
                "created_at": ts(days=18),
                "updated_at": ts(days=2),
            },
            {
                "id": 2,
                "name": "隐藏外链推广",
                "pattern": "(?i)(bit\\.ly|t\\.cn)",
                "match_type": "regex",
                "match_type_label": "正则",
                "action": "hide",
                "action_label": "隐藏",
                "enabled": 1,
                "hit_count": 46,
                "created_at": ts(days=9),
                "updated_at": ts(days=1),
            },
            {
                "id": 3,
                "name": "旧规则（已停用）",
                "pattern": "示例关键词",
                "match_type": "keyword",
                "match_type_label": "关键词",
                "action": "hide",
                "action_label": "隐藏",
                "enabled": 0,
                "hit_count": 0,
                "created_at": ts(days=40),
                "updated_at": ts(days=40),
            },
        ],
        "stats": {"total": 3, "enabled": 2, "reject": 1, "hide": 2},
        "content_stats": {"total": 128450, "hidden": 3210},
    }

    contexts["settings"] = {
        **base("/settings"),
        "setting_groups": [
            {
                "key": "crawl",
                "title": "抓取调度",
                "desc": "控制抓取频率、并发与退避策略，保存后立即生效。",
                "items": [
                    {"key": "crawl_enabled", "label": "启用抓取调度", "type": "bool", "help": "关闭后只保留手动抓取", "min": "", "max": "", "value": "1"},
                    {"key": "crawl_concurrency", "label": "抓取并发数", "type": "int", "help": "", "min": "1", "max": "8", "value": "2"},
                    {"key": "crawl_delay_ms", "label": "请求间隔(毫秒)", "type": "int", "help": "", "min": "0", "max": "30000", "value": "1000"},
                    {"key": "crawl_interval_seconds", "label": "默认抓取周期(秒)", "type": "int", "help": "", "min": "60", "max": "86400", "value": "900"},
                    {"key": "global_exclude_words", "label": "全局屏蔽词(每行一个)", "type": "text", "help": "命中的消息不会进入索引", "min": "", "max": "", "value": "示例屏蔽词\nspam"},
                ],
            },
            {
                "key": "search",
                "title": "搜索与索引",
                "desc": "搜索结果分页与检索限制。",
                "items": [
                    {"key": "web_search_page_size", "label": "Web 搜索每页结果数", "type": "int", "help": "", "min": "5", "max": "100", "value": "20"},
                    {"key": "analytics_enabled", "label": "记录搜索统计", "type": "bool", "help": "", "min": "", "max": "", "value": "0"},
                    {"key": "max_search_query_length", "label": "搜索词最大长度", "type": "int", "help": "", "min": "16", "max": "512", "value": "128"},
                ],
            },
        ],
        "settings": {"crawl_enabled": "1", "crawl_concurrency": "2"},
        "bot_status": {
            "configured": True,
            "enabled": True,
            "running": True,
            "username": "tgsearch_demo_bot",
            "webhook_url": "https://tgsearch.example.com/telegram/webhook",
            "webhook_secret_configured": True,
            "mode": "webhook",
            "note": "",
        },
        "tokens": [
            {"id": 1, "name": "内部搜索服务", "prefix": "tgs_abc12345...", "created_at": ts(days=12), "last_used_at": ts(minutes=40), "request_count": 1820, "enabled": 1},
            {"id": 2, "name": "离线导出脚本", "prefix": "tgs_def67890...", "created_at": ts(days=3), "last_used_at": None, "request_count": 0, "enabled": 0},
        ],
        "server": {
            "version": VERSION,
            "python": "3.13.0",
            "database": "PostgreSQL 15",
            "data_dir": "E:\\tg_search_bot\\data",
            "db_size": 24641536,
            "base_url": "https://tgsearch.example.com",
            "webhook_suggested_url": "https://tgsearch.example.com/telegram/webhook",
            "display_tz": DISPLAY_TZ,
            "started_at": ts(days=3),
            "uptime": 3 * 86400 + 4 * 3600 + 12 * 60,
            "fts": "PostgreSQL tsvector/GIN 已启用",
        },
    }

    contexts["backup"] = {
        **base("/backup"),
        "db_info": {
            "size": 24641536,
            "counts": {"channels": 42, "messages": 128450, "users": 128, "discoveries": 22},
            "integrity": "ok",
            "path": "tgsearch-db:5432/tgsearch",
            "engine": "PostgreSQL",
        },
        "backups": [
            {"name": "tgsearch-20261202-113000.sql", "size": 24576000, "created_at": ts(minutes=20)},
            {"name": "tgsearch-20261201-220000.sql", "size": 24123392, "created_at": ts(days=1)},
            {"name": "tgsearch-20261130-120000.sql", "size": 23900000, "created_at": ts(days=2)},
        ],
    }

    contexts["account"] = {
        **base("/account"),
        "admin": {
            "username": "admin",
            "password_hash": "scrypt$...",
            "created_at": ts(days=90),
            "updated_at": ts(days=1),
            "last_login_at": ts(minutes=45),
        },
        "message": "密码已更新",
        "level": "success",
    }

    contexts["error"] = {
        **base("/missing"),
        "code": 404,
        "message": "频道不存在或已被删除（示例错误页面）",
    }

    return contexts


PAGES: list[tuple[str, str]] = [
    ("login_error", "login.html"),
    ("dashboard", "dashboard.html"),
    ("channels", "channels.html"),
    ("channel_detail", "channel_detail.html"),
    ("search", "search.html"),
    ("discovery", "discovery.html"),
    ("users", "users.html"),
    ("settings", "settings.html"),
    ("logs", "logs.html"),
    ("logs_crawl", "logs.html"),
    ("logs_audit", "logs.html"),
    ("backup", "backup.html"),
    ("account", "account.html"),
    ("content", "content.html"),
    ("filters", "filters.html"),
    ("login", "login.html"),
    ("error", "error.html"),
]


def main(argv: list[str]) -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    env = build_environment()
    contexts = sample_contexts()
    wanted = [name for name in argv if name and not name.startswith("-")]
    selected = [
        (name, template)
        for name, template in PAGES
        if not wanted or name in wanted or template in wanted
    ]
    if not selected:
        print("没有匹配的页面，可用页面：")
        print(", ".join(name for name, _ in PAGES))
        return 2

    failures = 0
    total_bytes = 0
    for name, template in selected:
        context = contexts.get(name, exact_context_for(name, contexts, template))
        try:
            html = env.get_template(template).render(**context)
        except Exception as exc:  # noqa: BLE001 - preview tool reports everything
            failures += 1
            print("FAIL  %-14s %-22s %s: %s" % (name, template, type(exc).__name__, exc))
            traceback.print_exc()
            continue
        output_path = OUT_DIR / (name + ".html")
        output_path.write_text(html, encoding="utf-8")
        size = len(html.encode("utf-8"))
        total_bytes += size
        print("OK    %-14s %-22s %7d bytes -> %s" % (name, template, size, output_path.relative_to(ROOT)))

    print("-" * 72)
    print("%d 个预览渲染完成，%d 个失败，总计 %d bytes" % (len(selected), failures, total_bytes))
    if failures:
        print("请检查上方错误堆栈并修复模板。")
        return 1
    return 0


def exact_context_for(name: str, contexts: dict[str, dict], template: str) -> dict:
    """Fallback for custom page names: reuse the base context of the template."""
    for page_name, page_context in contexts.items():
        if name in page_name:
            return page_context
    return common_context("/" + template.replace(".html", ""))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))