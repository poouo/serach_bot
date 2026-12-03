"""Application configuration.

Environment variables are the bootstrap source of truth. A subset of tunables
lives in the settings database table so they can be edited from the web panel at
runtime (see RuntimeSettings).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from dotenv import load_dotenv

from .utils import new_secret_key

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# First-run admin password, used only when the admins table is still empty.
# It is stored as a hash in PostgreSQL after bootstrap; change it in the admin
# panel and later container recreations will keep the database value.
DEFAULT_ADMIN_PASSWORD = "123456789"

# Tunables stored in the database and editable from the admin UI.
RUNTIME_DEFAULTS: dict[str, str] = {
    "crawl_enabled": "1",
    "crawl_concurrency": "2",
    "crawl_delay_ms": "1000",
    "crawl_interval_seconds": "900",
    "crawl_timeout_seconds": "20",
    "crawl_backfill_pages": "15",
    "crawl_pages_per_run": "8",
    "crawl_history_pages_per_run": "1",
    "crawl_max_backoff_seconds": "21600",
    "crawl_auto_disable_after_errors": "20",
    "discovery_enabled": "1",
    "discovery_auto_approve": "0",
    "discovery_min_mentions": "3",
    "discovery_min_subscribers": "0",
    "discovery_daily_limit": "20",
    "retention_days": "0",
    "analytics_enabled": "1",
    "search_page_size": "10",
    "bot_result_page_size": "5",
    "bot_rate_limit_per_minute": "15",
    "bot_alerts_enabled": "1",
    "bot_alert_max_per_day": "20",
    "global_exclude_words": "",
    "blocked_search_terms": "",
    "web_search_page_size": "20",
    "max_search_query_length": "128",
    "cross_channel_dedupe": "1",
    "content_dedupe_enabled": "0",
    "content_dedupe_min_chars": "20",
    "content_dedupe_cross_channel_only": "1",
    "content_dedupe_delete_duplicates": "0",
}

RUNTIME_SETTING_META: dict[str, dict[str, str]] = {
    "crawl_enabled": {"type": "bool", "label": "启用抓取调度", "help": "关闭后只保留手动抓取"},
    "crawl_concurrency": {"type": "int", "label": "抓取并发数", "min": "1", "max": "8"},
    "crawl_delay_ms": {"type": "int", "label": "请求间隔(毫秒)", "min": "0", "max": "30000"},
    "crawl_interval_seconds": {"type": "int", "label": "默认抓取周期(秒)", "min": "60", "max": "86400"},
    "crawl_timeout_seconds": {"type": "int", "label": "请求超时(秒)", "min": "5", "max": "120"},
    "crawl_backfill_pages": {"type": "int", "label": "添加频道时回填页数", "min": "0", "max": "200"},
    "crawl_pages_per_run": {"type": "int", "label": "单次增量抓取最大页数", "min": "1", "max": "50"},
    "crawl_history_pages_per_run": {"type": "int", "label": "每轮额外历史回填页数", "min": "0", "max": "20"},
    "crawl_max_backoff_seconds": {"type": "int", "label": "错误最大退避(秒)", "min": "60", "max": "604800"},
    "crawl_auto_disable_after_errors": {"type": "int", "label": "连续错误自动停用阈值", "min": "1", "max": "1000"},
    "discovery_enabled": {"type": "bool", "label": "频道发现(从消息中挖掘)"},
    "discovery_auto_approve": {
        "type": "bool",
        "label": "自动添加发现频道(递归发现)",
        "help": "开启后，被提及次数达到阈值的公开频道会自动加入抓取队列；新频道继续产生发现，形成递归。建议配合每日上限使用。",
    },
    "discovery_min_mentions": {"type": "int", "label": "自动添加所需被提及次数", "min": "1", "max": "100"},
    "discovery_min_subscribers": {"type": "int", "label": "自动添加最低订阅数(0=不限)", "min": "0", "max": "100000000"},
    "discovery_daily_limit": {"type": "int", "label": "每天自动添加上限", "min": "0", "max": "500"},
    "retention_days": {"type": "int", "label": "消息保留天数(0=永久)", "min": "0", "max": "3650"},
    "analytics_enabled": {"type": "bool", "label": "记录搜索统计"},
    "search_page_size": {"type": "int", "label": "默认每页结果数", "min": "1", "max": "20"},
    "bot_result_page_size": {"type": "int", "label": "Bot 每页结果数", "min": "1", "max": "20"},
    "bot_rate_limit_per_minute": {"type": "int", "label": "Bot 用户每分钟搜索次数", "min": "1", "max": "120"},
    "bot_alerts_enabled": {"type": "bool", "label": "启用关键词订阅提醒"},
    "bot_alert_max_per_day": {"type": "int", "label": "每用户每日提醒上限", "min": "1", "max": "100"},
    "global_exclude_words": {"type": "text", "label": "结果过滤屏蔽词(每行一个)"},
    "blocked_search_terms": {
        "type": "text",
        "label": "搜索词屏蔽(每行一个)",
        "help": "命中这些词的 Bot/内联/公开 API 搜索会被直接拒绝；支持 re: 正则和 exact: 精确匹配，每行一个。Web 管理后台不受影响，便于审核。",
    },
    "web_search_page_size": {"type": "int", "label": "Web 搜索每页结果数", "min": "5", "max": "100"},
    "max_search_query_length": {"type": "int", "label": "搜索词最大长度", "min": "16", "max": "512"},
    "cross_channel_dedupe": {
        "type": "bool",
        "label": "跨频道内容去重",
        "help": "开启后，正文、媒体和链接完全相同的消息只展示一条；内容有任何差异都不会合并。后台内容管理仍保留全部原始记录。",
    },
    "content_dedupe_enabled": {
        "type": "bool",
        "label": "收录时整理重复内容",
        "help": "开启后，抓取入库时按规范化正文指纹识别重复内容；默认只隐藏重复项，不删除原始记录。",
    },
    "content_dedupe_min_chars": {
        "type": "int",
        "label": "参与整理的最短正文长度",
        "help": "太短的消息（如“ok”“收到”）不参与去重，避免误伤。",
        "min": "1",
        "max": "500",
    },
    "content_dedupe_cross_channel_only": {
        "type": "bool",
        "label": "仅整理跨频道重复",
        "help": "开启后只隐藏出现在不同频道的重复内容；同一频道内的重复消息保留。",
    },
    "content_dedupe_delete_duplicates": {
        "type": "bool",
        "label": "整理时直接删除重复消息",
        "help": "关闭时只隐藏重复消息（推荐）；开启后会从数据库删除重复记录，历史整理同样生效。",
    },
}


def _env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


def _env_path(name: str, default: Path) -> Path:
    raw = _env_str(name)
    if not raw:
        return default
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (BASE_DIR / path).resolve()
    return path


@dataclass(slots=True)
class Settings:
    app_name: str = "TG Search"
    base_dir: Path = field(default_factory=lambda: BASE_DIR)
    data_dir: Path = field(default_factory=lambda: BASE_DIR / "data")
    host: str = "0.0.0.0"
    port: int = 8080
    base_url: str = ""
    secret_key: str = ""
    admin_username: str = "admin"
    admin_password: str = DEFAULT_ADMIN_PASSWORD
    session_max_age: int = 12 * 3600
    display_tz: str = "Asia/Shanghai"
    log_level: str = "INFO"

    bot_token: str = ""
    bot_username: str = ""
    bot_enabled: bool = True
    bot_webhook_url: str = ""
    bot_webhook_secret: str = ""

    crawl_enabled: bool = True
    crawl_concurrency: int = 2
    crawl_delay_ms: int = 1000
    crawl_interval_seconds: int = 900
    crawl_timeout_seconds: int = 20
    crawl_retries: int = 3
    crawl_backfill_pages: int = 15
    crawl_pages_per_run: int = 8
    crawl_history_pages_per_run: int = 1
    crawl_proxy: str = ""
    crawl_user_agent: str = DEFAULT_USER_AGENT
    crawl_source: str = "auto"

    mtproto_api_id: int = 0
    mtproto_api_hash: str = ""
    mtproto_phone: str = ""
    mtproto_session: str = ""
    mtproto_enabled: bool = False

    database_url: str = ""
    db_host: str = "127.0.0.1"
    db_port: int = 55432
    db_name: str = "tgsearch"
    db_user: str = "tgsearch"
    db_password: str = ""
    db_sslmode: str = ""
    db_pool_min: int = 1
    db_pool_max: int = 10
    db_connect_timeout: int = 60

    seed_channels: str = ""
    trust_proxy_headers: bool = False

    @property
    def database_dsn(self) -> str:
        if self.database_url:
            return self.database_url
        from urllib.parse import quote

        auth = quote(self.db_user, safe="")
        if self.db_password:
            auth += ":" + quote(self.db_password, safe="")
        dsn = "postgresql://" + auth + "@" + self.db_host + ":" + str(self.db_port) + "/" + quote(self.db_name, safe="")
        if self.db_sslmode:
            dsn += "?sslmode=" + quote(self.db_sslmode, safe="")
        return dsn

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def is_https(self) -> bool:
        return self.base_url.lower().startswith("https://")

    @property
    def bot_active(self) -> bool:
        return bool(self.bot_enabled and self.bot_token)

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.backup_dir, self.log_dir):
            path.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    """Build settings from environment variables, generating a stable secret key."""
    data_dir = _env_path("DATA_DIR", BASE_DIR / "data")
    data_dir.mkdir(parents=True, exist_ok=True)

    secret_key = _env_str("SECRET_KEY")
    if not secret_key:
        secret_file = data_dir / ".secret_key"
        if secret_file.exists():
            secret_key = secret_file.read_text(encoding="utf-8").strip()
        if not secret_key:
            secret_key = new_secret_key()
            try:
                secret_file.write_text(secret_key, encoding="utf-8")
                os.chmod(secret_file, 0o600)
            except OSError:
                logging.getLogger(__name__).warning("Unable to persist SECRET_KEY; using ephemeral key")

    settings = Settings(
        app_name=_env_str("APP_NAME", "TG Search") or "TG Search",
        base_dir=BASE_DIR,
        data_dir=data_dir,
        host=_env_str("HOST", "0.0.0.0") or "0.0.0.0",
        port=_env_int("PORT", 8080),
        base_url=_env_str("BASE_URL"),
        secret_key=secret_key,
        admin_username=_env_str("ADMIN_USERNAME", "admin") or "admin",
        admin_password=_env_str("ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD) or DEFAULT_ADMIN_PASSWORD,
        session_max_age=_env_int("SESSION_MAX_AGE", 12 * 3600),
        display_tz=_env_str("DISPLAY_TZ", "Asia/Shanghai") or "Asia/Shanghai",
        log_level=_env_str("LOG_LEVEL", "INFO").upper(),
        bot_token=_env_str("BOT_TOKEN"),
        bot_username=_env_str("BOT_USERNAME").lstrip("@"),
        bot_enabled=_env_bool("BOT_ENABLED", True),
        bot_webhook_url=_env_str("BOT_WEBHOOK_URL"),
        bot_webhook_secret=_env_str("BOT_WEBHOOK_SECRET"),
        crawl_enabled=_env_bool("CRAWL_ENABLED", True),
        crawl_concurrency=_env_int("CRAWL_CONCURRENCY", 2),
        crawl_delay_ms=_env_int("CRAWL_DELAY_MS", 1000),
        crawl_interval_seconds=_env_int("CRAWL_INTERVAL_SECONDS", 900),
        crawl_timeout_seconds=_env_int("CRAWL_TIMEOUT_SECONDS", 20),
        crawl_retries=_env_int("CRAWL_RETRIES", 3),
        crawl_backfill_pages=_env_int("CRAWL_BACKFILL_PAGES", 15),
        crawl_pages_per_run=_env_int("CRAWL_PAGES_PER_RUN", 8),
        crawl_history_pages_per_run=_env_int("CRAWL_HISTORY_PAGES_PER_RUN", 1),
        crawl_proxy=_env_str("CRAWL_PROXY"),
        crawl_user_agent=_env_str("CRAWL_USER_AGENT") or DEFAULT_USER_AGENT,
        crawl_source=(_env_str("CRAWL_SOURCE", "auto") or "auto").lower(),
        mtproto_api_id=_env_int("MTPROTO_API_ID", 0),
        mtproto_api_hash=_env_str("MTPROTO_API_HASH"),
        mtproto_phone=_env_str("MTPROTO_PHONE"),
        mtproto_session=_env_str("MTPROTO_SESSION"),
        mtproto_enabled=_env_bool("MTPROTO_ENABLED", False),
        database_url=_env_str("DATABASE_URL"),
        db_host=_env_str("DB_HOST", "127.0.0.1") or "127.0.0.1",
        db_port=_env_int("DB_PORT", 55432),
        db_name=_env_str("DB_NAME", "tgsearch") or "tgsearch",
        db_user=_env_str("DB_USER", "tgsearch") or "tgsearch",
        db_password=_env_str("DB_PASSWORD"),
        db_sslmode=_env_str("DB_SSLMODE"),
        db_pool_min=_env_int("DB_POOL_MIN", 1),
        db_pool_max=_env_int("DB_POOL_MAX", 10),
        db_connect_timeout=_env_int("DB_CONNECT_TIMEOUT", 60),
        seed_channels=_env_str("SEED_CHANNELS"),
        trust_proxy_headers=_env_bool("TRUST_PROXY_HEADERS", False),
    )
    settings.ensure_dirs()
    return settings


class RuntimeSettings:
    """Database-backed tunables with a small in-process cache."""

    def __init__(self, db, defaults: dict[str, str] | None = None) -> None:
        self._db = db
        self._defaults = dict(defaults or RUNTIME_DEFAULTS)
        self._cache: dict[str, str] | None = None
        self._lock = threading.Lock()

    def _load(self) -> dict[str, str]:
        values = dict(self._defaults)
        try:
            rows = self._db.query("SELECT key, value FROM settings")
        except Exception:  # pragma: no cover - table not ready yet
            rows = []
        for row in rows:
            values[row["key"]] = row["value"]
        return values

    def all(self) -> dict[str, str]:
        with self._lock:
            if self._cache is None:
                self._cache = self._load()
            return dict(self._cache)

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None

    def get(self, key: str, default: str | None = None) -> str:
        value = self.all().get(key)
        if value is not None:
            return value
        if default is not None:
            return default
        return self._defaults.get(key, "")

    def get_int(self, key: str, default: int | None = None) -> int:
        try:
            return int(str(self.get(key)).strip())
        except (TypeError, ValueError):
            if default is not None:
                return default
            try:
                return int(self._defaults.get(key, "0"))
            except ValueError:
                return 0

    def get_bool(self, key: str, default: bool | None = None) -> bool:
        raw = self.all().get(key)
        if raw is None:
            return bool(default)
        return str(raw).strip().lower() in {"1", "true", "yes", "on", "y"}

    def get_words(self, key: str) -> list[str]:
        raw = self.all().get(key, "") or ""
        return [line.strip() for line in raw.replace(",", "\n").splitlines() if line.strip()]

    def update(self, values: dict[str, str], db=None) -> None:
        db = db or self._db
        now = int(time.time())
        with db.transaction() as conn:
            for key, value in values.items():
                conn.execute(
                    "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, str(value), now),
                )
        self.invalidate()

    def reset(self, keys: Iterable[str]) -> None:
        keys = list(keys)
        if not keys:
            return
        placeholders = ",".join("?" for _ in keys)
        self._db.execute("DELETE FROM settings WHERE key IN (" + placeholders + ")", keys)
        self.invalidate()
