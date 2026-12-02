"""FastAPI application wiring: database, crawler, bot, admin panel and APIs."""

from __future__ import annotations

import logging
import logging.handlers
import os
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from .config import RUNTIME_DEFAULTS, RuntimeSettings, load_settings
from .content_filter import ContentFilter
from .context import AppContext
from .crawler.mtproto import MTProtoAccount
from .crawler.service import CrawlService
from .db import Database
from .repositories import Repo
from .search import SearchService
from .services.maintenance import MaintenanceService
from .utils import normalize_username
from .version import __version__
from .web.api import create_api_router
from .web.auth import AuthService
from .web.routes import create_web_router
from .web.templating import build_templates

logger = logging.getLogger("tgsearch")


def setup_logging(settings) -> None:
    root = logging.getLogger()
    if getattr(root, "_tgsearch_configured", False):
        return
    level = getattr(logging, settings.log_level, logging.INFO)
    root.setLevel(level)
    formatter = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root.addHandler(console)
    try:
        file_handler = logging.handlers.RotatingFileHandler(
            str(settings.log_dir / "app.log"), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        logger.warning("Cannot open log file in %s", settings.log_dir)
    root._tgsearch_configured = True  # type: ignore[attr-defined]
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)


def _seed_channels(ctx: AppContext) -> None:
    raw = ctx.settings.seed_channels
    if not raw:
        return
    if ctx.repo.channels.count() > 0:
        return
    names: list[str] = []
    for token in raw.replace(";", ",").split(","):
        token = token.strip()
        if not token:
            continue
        name = normalize_username(token)
        if name and name.lower() not in {item.lower() for item in names}:
            names.append(name)
    now = int(time.time())
    for name in names:
        ctx.repo.channels.add(name, source="seed", next_crawl_at=now)
    if names:
        logger.info("Seeded %s channels from SEED_CHANNELS", len(names))


def create_app(settings=None) -> FastAPI:
    settings = settings or load_settings()
    settings.ensure_dirs()
    setup_logging(settings)

    db = Database(
        settings.database_dsn,
        min_size=settings.db_pool_min,
        max_size=settings.db_pool_max,
        connect_timeout=settings.db_connect_timeout,
    )
    db.init()
    repo = Repo(db)
    runtime_defaults = dict(RUNTIME_DEFAULTS)
    runtime_defaults.update(
        {
            "crawl_enabled": "1" if settings.crawl_enabled else "0",
            "crawl_concurrency": str(settings.crawl_concurrency),
            "crawl_delay_ms": str(settings.crawl_delay_ms),
            "crawl_interval_seconds": str(settings.crawl_interval_seconds),
            "crawl_timeout_seconds": str(settings.crawl_timeout_seconds),
            "crawl_backfill_pages": str(settings.crawl_backfill_pages),
            "crawl_pages_per_run": str(settings.crawl_pages_per_run),
            "crawl_history_pages_per_run": str(settings.crawl_history_pages_per_run),
            "bot_token": settings.bot_token,
            "bot_username": settings.bot_username,
            "bot_enabled": "1" if settings.bot_enabled else "0",
            "bot_webhook_url": settings.bot_webhook_url,
            "bot_webhook_secret": settings.bot_webhook_secret,
            "base_url": settings.base_url,
            "crawl_source": (settings.crawl_source or "auto").lower(),
            "mtproto_api_id": str(settings.mtproto_api_id) if settings.mtproto_api_id else "",
            "mtproto_api_hash": settings.mtproto_api_hash,
            "mtproto_phone": settings.mtproto_phone,
            "mtproto_session": settings.mtproto_session,
            "mtproto_enabled": "1" if settings.mtproto_enabled else "0",
        }
    )
    runtime = RuntimeSettings(db, runtime_defaults)
    # The access URL can be changed from the admin panel after first boot. Apply
    # the persisted value to the live Settings object before middleware/bot setup.
    settings.base_url = str(runtime.get("base_url", settings.base_url) or "")
    search = SearchService(db, runtime, display_tz=settings.display_tz)
    mtproto = MTProtoAccount(settings, runtime)
    auth = AuthService(settings, repo)
    auth.bootstrap()
    content_filter = ContentFilter(repo)
    templates = build_templates(settings)
    ctx = AppContext(
        settings=settings,
        db=db,
        repo=repo,
        runtime=runtime,
        search=search,
        auth=auth,
        templates=templates,
        content_filter=content_filter,
        mtproto=mtproto,
    )
    ctx.started_at = int(time.time())

    admin_router, public_router = create_api_router(ctx)
    web_router = create_web_router(ctx)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        crawl: CrawlService | None = None
        bot = None
        maintenance: MaintenanceService | None = None
        try:
            crawl = CrawlService(
                settings=settings,
                db=db,
                repo=repo,
                runtime=runtime,
                content_filter=content_filter,
                mtproto=ctx.mtproto,
            )
            ctx.crawl = crawl
            try:
                from .bot.service import BotService

                bot = BotService(
                    settings=settings,
                    db=db,
                    repo=repo,
                    runtime=runtime,
                    search_service=search,
                )
            except Exception:
                logger.exception("Telegram bot failed to initialize; continuing without it")
                bot = None
            ctx.bot = bot
            if bot is not None:
                crawl.alert_callback = bot.notify_new_messages
                try:
                    await bot.start()
                except Exception:
                    logger.exception("Telegram bot failed to start; continuing with the admin config available")
            
            await crawl.start()
            maintenance = MaintenanceService(settings=settings, db=db, repo=repo, runtime=runtime)
            ctx.maintenance = maintenance
            await maintenance.start()
            _seed_channels(ctx)
            logger.info(
                "TG Search %s ready (data=%s, db=postgresql, bot=%s)",
                __version__,
                settings.data_dir,
                bool(bot and getattr(bot, "status", lambda: {})().get("running")),
            )
            yield
        finally:
            logger.info("Shutting down TG Search")
            if maintenance is not None:
                await maintenance.stop()
            if crawl is not None:
                await crawl.stop()
            if bot is not None:
                try:
                    await bot.stop()
                except Exception:
                    logger.exception("Error while stopping Telegram bot")
            try:
                await ctx.mtproto.close()
            except Exception:
                logger.debug("Error while closing MTProto client", exc_info=True)
            db.close()

    app = FastAPI(
        title=settings.app_name,
        description=(
            "默认通过 t.me/s 公开预览建立 PostgreSQL 全文索引，可选 MTProto 用户账号采集。"
            "提供 Telegram Bot、Web 后台与 REST API。"
        ),
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
        openapi_url="/openapi.json",
        debug=False,
    )
    app.state.ctx = ctx

    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie="tgsearch_session",
        max_age=settings.session_max_age,
        same_site="lax",
        https_only=settings.is_https,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=86400")
        if request.url.path.startswith("/docs"):
            csp = (
                "default-src 'self'; img-src 'self' data: https:; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
            )
        else:
            csp = (
                "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; "
                "script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
            )
        response.headers.setdefault("Content-Security-Policy", csp)
        if settings.is_https:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    static_dir = settings.base_dir / "app" / "web" / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    app.include_router(admin_router)
    app.include_router(public_router)
    app.include_router(web_router)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        current: AppContext = app.state.ctx
        counts = current.db.table_counts()
        return {
            "status": "ok",
            "version": __version__,
            "uptime": int(time.time()) - current.started_at,
            "database": {
                "engine": "postgresql",
                "messages": counts.get("messages", 0),
                "channels": counts.get("channels", 0),
                "connected": current.db.ping(),
            },
            "crawl": current.crawl.status() if current.crawl else {},
            "bot": _bot_health(current),
        }

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return RedirectResponse("/static/favicon.svg", status_code=307)

    @app.post("/telegram/webhook", include_in_schema=False)
    async def telegram_webhook(request: Request):
        current: AppContext = app.state.ctx
        if not str(current.runtime.get("bot_webhook_url", "") or "").strip():
            raise HTTPException(status_code=404, detail="webhook disabled")
        secret = str(current.runtime.get("bot_webhook_secret", "") or "").strip()
        if secret and request.headers.get("x-telegram-bot-api-secret-token", "") != secret:
            raise HTTPException(status_code=403, detail="invalid webhook secret")
        if current.bot is None or not getattr(current.bot, "running", False):
            raise HTTPException(status_code=503, detail="bot not running")
        try:
            payload = await request.json()
            await current.bot.feed_update(payload)
        except Exception:
            logger.exception("Failed to process Telegram webhook update")
        return {"ok": True}

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        state: AppContext = app.state.ctx
        return state.templates.TemplateResponse(
            request,
            "error.html",
            {
                "code": exc.status_code,
                "message": exc.detail if isinstance(exc.detail, str) else "请求处理失败",
                "admin_username": state.auth.session_admin(request),
                "current_path": request.url.path,
                "csrf_token": state.auth.ensure_csrf(request),
                "crawl_status": {},
                "nav_badges": {},
                "now_ts": int(time.time()),
                "bot_active": bool(str(state.runtime.get("bot_token", "") or "").strip()),
            },
            status_code=exc.status_code,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "请求参数错误", "errors": exc.errors()}, status_code=422)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled error while serving %s", request.url.path)
        if request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"detail": "服务器内部错误"}, status_code=500)
        state: AppContext = app.state.ctx
        try:
            return state.templates.TemplateResponse(
                request,
                "error.html",
                {
                    "code": 500,
                    "message": "服务器内部错误，请查看日志",
                    "admin_username": state.auth.session_admin(request),
                    "current_path": request.url.path,
                    "csrf_token": state.auth.ensure_csrf(request),
                    "crawl_status": {},
                    "nav_badges": {},
                    "now_ts": int(time.time()),
                    "bot_active": bool(str(state.runtime.get("bot_token", "") or "").strip()),
                },
                status_code=500,
            )
        except Exception:
            return JSONResponse({"detail": "服务器内部错误"}, status_code=500)

    return app


def _bot_health(ctx: AppContext) -> dict[str, Any]:
    if ctx.bot is None:
        return {"configured": bool(ctx.settings.bot_token), "running": False}
    try:
        status = ctx.bot.status() or {}
    except Exception:
        status = {}
    status.setdefault("configured", bool(ctx.settings.bot_token))
    return status


if os.environ.get("TGSEARCH_NO_GLOBAL_APP") == "1":
    # Tests import create_app and build isolated applications; skip the
    # module-level production app so it does not touch the test database.
    app = None  # type: ignore[assignment]
else:
    app = create_app()
