"""Periodic housekeeping: retention, log pruning, FTS optimize and backups."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

logger = logging.getLogger("tgsearch.maintenance")

CRAWL_LOG_RETENTION_DAYS = 30
SEARCH_LOG_RETENTION_DAYS = 180
AUDIT_LOG_RETENTION_DAYS = 365
MAX_BACKUPS = 20


class MaintenanceService:
    def __init__(self, *, settings, db, repo, runtime) -> None:
        self.settings = settings
        self.db = db
        self.repo = repo
        self.runtime = runtime
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._last_retention = 0.0
        self._last_optimize = 0.0
        self._last_backup = 0.0

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._loop(), name="maintenance")
            logger.info("Maintenance service started")

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        # Give the crawler a moment to start before the first pass.
        await asyncio.sleep(20)
        while not self._stopping:
            try:
                await asyncio.to_thread(self.tick)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Maintenance tick failed")
            await asyncio.sleep(3600)

    def tick(self) -> None:
        now = time.time()
        retention_days = self.runtime.get_int("retention_days", 0)
        if retention_days > 0 and now - self._last_retention > 6 * 3600:
            cutoff = int(now) - retention_days * 86400
            deleted = self.repo.messages.delete_older_than(cutoff)
            self._last_retention = now
            if deleted:
                logger.info("Retention cleanup removed %s messages older than %s days", deleted, retention_days)
        if now - self._last_optimize > 24 * 3600:
            self.db.execute("PRAGMA optimize")
            self.db.optimize_fts()
            self._last_optimize = now
        cutoff_crawl = int(now) - CRAWL_LOG_RETENTION_DAYS * 86400
        self.db.execute("DELETE FROM crawl_logs WHERE started_at < ?", (cutoff_crawl,))
        cutoff_search = int(now) - SEARCH_LOG_RETENTION_DAYS * 86400
        self.db.execute("DELETE FROM search_logs WHERE created_at < ?", (cutoff_search,))
        cutoff_audit = int(now) - AUDIT_LOG_RETENTION_DAYS * 86400
        self.db.execute("DELETE FROM audit_logs WHERE created_at < ?", (cutoff_audit,))
        self._prune_backups()

    def _prune_backups(self) -> None:
        try:
            backups = sorted(
                Path(self.settings.backup_dir).glob("*.db"),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            return
        for stale in backups[MAX_BACKUPS:]:
            try:
                stale.unlink()
            except OSError:
                pass
