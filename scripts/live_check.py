"""Live end-to-end crawl check against t.me (uses network, dev utility only)."""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import RuntimeSettings, Settings
from app.crawler.service import CrawlService
from app.db import Database
from app.repositories import Repo
from app.search import SearchService


async def main() -> int:
    data_dir = Path(tempfile.mkdtemp(prefix="tgsearch-live-"))
    settings = Settings(
        data_dir=data_dir,
        secret_key="live-check",
        bot_enabled=False,
        crawl_delay_ms=600,
        crawl_timeout_seconds=25,
        crawl_retries=2,
        display_tz="Asia/Shanghai",
    )
    db = Database(settings.database_dsn, min_size=1, max_size=4)
    db.init()
    repo = Repo(db)
    runtime = RuntimeSettings(db)
    runtime.update(
        {
            "crawl_delay_ms": "600",
            "crawl_backfill_pages": "2",
            "crawl_pages_per_run": "2",
            "crawl_history_pages_per_run": "0",
        }
    )
    username = sys.argv[1] if len(sys.argv) > 1 else "telegram"
    channel, _ = repo.channels.add(username, title="", next_crawl_at=0)
    service = CrawlService(settings=settings, db=db, repo=repo, runtime=runtime)
    outcome = await service.crawl_channel(channel["id"], mode="initial")
    print("outcome:", outcome)
    updated = repo.channels.get(channel["id"])
    print(
        "channel:",
        updated["title"],
        "subs=",
        updated["subscribers"],
        "messages=",
        updated["message_count"],
        "status=",
        updated["status"],
        "err=",
        updated["last_error"],
    )
    for message in repo.messages.recent(3):
        print("recent:", message["msg_id"], message["posted_at"], (message["text"] or "")[:70].replace("\n", " "))
    search = SearchService(db, runtime, display_tz="Asia/Shanghai")
    for query in ["Telegram", "bot", "频道"]:
        result = search.search(query, per_page=5)
        print(
            "search",
            repr(query),
            "total=",
            result["total"],
            "took=",
            result["took_ms"],
            "hits=",
            [item["msg_id"] for item in result["items"]],
        )
    await service.client.aclose()
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
