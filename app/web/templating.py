"""Jinja2 environment setup and shared display helpers."""

from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates

from ..utils import format_bytes, format_count, format_duration
from ..version import __version__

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


def build_templates(settings) -> Jinja2Templates:
    try:
        tz = ZoneInfo(settings.display_tz)
    except Exception:
        tz = ZoneInfo("UTC")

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
        if delta < 0:
            return "刚刚"
        if delta < 60:
            return "刚刚"
        if delta < 3600:
            return str(delta // 60) + " 分钟前"
        if delta < 86400:
            return str(delta // 3600) + " 小时前"
        if delta < 86400 * 30:
            return str(delta // 86400) + " 天前"
        return fmt_date(ts)

    def fmt_ms(value) -> str:
        return format_duration(value)

    def pct(part, total) -> float:
        try:
            if not total:
                return 0.0
            return round(float(part) / float(total) * 100, 1)
        except (TypeError, ValueError, ZeroDivisionError):
            return 0.0

    templates = Jinja2Templates(directory=str(settings.base_dir / "app" / "web" / "templates"))
    templates.env.globals.update(
        app_name=settings.app_name,
        version=__version__,
        media_label=media_label,
        status_text=status_text,
        fmt_dt=fmt_dt,
        fmt_date=fmt_date,
        ago=ago,
        fmt_count=format_count,
        fmt_bytes=format_bytes,
        fmt_ms=fmt_ms,
        pct=pct,
        display_tz=settings.display_tz,
        now_ts=int(time.time()),
    )
    return templates
