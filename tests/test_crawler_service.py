"""Crawler orchestration tests using a fake HTTP client and real parser fixtures."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.config import Settings
from app.crawler.models import FetchPage, ParsedChannel, ParsedMessage
from app.crawler.mtproto import MTProtoError
from app.crawler.service import CrawlService
from app.repositories import Repo
from app.search import SearchService
from tests.conftest import TEST_DATABASE_URL, add_message

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class FakeClient:
    """Returns a canned fixture page and records requests."""

    def __init__(self, html: str) -> None:
        self.html = html
        self.calls: list[tuple[str, int | None]] = []
        self.closed = False

    async def fetch_channel_page(self, username: str, before: int | None = None) -> FetchPage:
        self.calls.append((username, before))
        return FetchPage(status=200, url="https://t.me/s/" + username, html=self.html)

    async def aclose(self) -> None:
        self.closed = True


class ErrorClient(FakeClient):
    def __init__(self, error: str) -> None:
        super().__init__("")
        self.error = error

    async def fetch_channel_page(self, username: str, before: int | None = None) -> FetchPage:
        self.calls.append((username, before))
        return FetchPage(status=429 if self.error == "rate_limited" else 500, error=self.error)


@pytest.fixture()
def settings(tmp_path):
    return Settings(
        app_name="TG Search Test",
        data_dir=tmp_path,
        secret_key="test",
        bot_enabled=False,
        crawl_enabled=False,
        crawl_delay_ms=0,
        display_tz="Asia/Shanghai",
        database_url=TEST_DATABASE_URL,
    )


@pytest.fixture()
def repo(db):
    return Repo(db)


def _service(db, repo, runtime, settings, client, alerts=None, mtproto=None) -> CrawlService:
    async def alert_callback(channel, messages):
        if alerts is not None:
            alerts.append((channel["username"], len(messages)))

    return CrawlService(
        settings=settings,
        db=db,
        repo=repo,
        runtime=runtime,
        client=client,
        alert_callback=alert_callback,
        mtproto=mtproto,
    )


class FakeMTProto:
    configured = True
    session_configured = True

    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, int | None]] = []

    async def fetch_channel_page(self, username: str, *, limit: int = 20, before: int | None = None) -> ParsedChannel:
        self.calls.append((username, before))
        if self.error:
            raise MTProtoError(self.error, "fake mtproto failure")
        return ParsedChannel(
            username=username,
            title="MTProto channel",
            is_public=True,
            messages=[ParsedMessage(msg_id=101, posted_at=1796000000, text="from mtproto")],
            next_before=None,
        )


@pytest.mark.asyncio
async def test_mtproto_source_is_used_when_enabled(db, repo, runtime, settings):
    runtime.update({"crawl_source": "auto", "mtproto_enabled": "1", "crawl_delay_ms": "0"})
    client = FakeClient("")
    mtproto = FakeMTProto()
    service = _service(db, repo, runtime, settings, client, mtproto=mtproto)
    parsed = await service._fetch_parsed("demo")
    assert parsed.title == "MTProto channel"
    assert mtproto.calls == [("demo", None)]
    assert client.calls == []


@pytest.mark.asyncio
async def test_auto_mtproto_failure_falls_back_to_web(db, repo, runtime, settings):
    runtime.update({"crawl_source": "auto", "mtproto_enabled": "1", "crawl_delay_ms": "0"})
    client = FakeClient((FIXTURES / "channel_telegram.html").read_text(encoding="utf-8"))
    mtproto = FakeMTProto("unauthorized")
    service = _service(db, repo, runtime, settings, client, mtproto=mtproto)
    parsed = await service._fetch_parsed("telegram")
    assert parsed.is_public
    assert client.calls == [("telegram", None)]
    assert mtproto.calls == [("telegram", None)]

@pytest.mark.asyncio
async def test_auto_discovery_adds_public_candidate(db, repo, runtime, settings):
    runtime.update(
        {
            "discovery_enabled": "1",
            "discovery_auto_approve": "1",
            "discovery_min_mentions": "2",
            "discovery_min_subscribers": "0",
            "discovery_daily_limit": "5",
            "crawl_delay_ms": "0",
        }
    )
    source, _ = repo.channels.add("source_channel", next_crawl_at=0)
    repo.discoveries.record(["new_channel"], source_channel_id=source["id"], source_username="source_channel")
    # One mention is below the threshold.
    service = _service(
        db,
        repo,
        runtime,
        settings,
        FakeClient((FIXTURES / "channel_telegram.html").read_text(encoding="utf-8")),
    )
    assert await service._auto_approve_discoveries() == 0
    repo.discoveries.record(["new_channel"], source_channel_id=source["id"], source_username="source_channel")
    added = await service._auto_approve_discoveries()
    assert added == 1
    channel = repo.channels.get_by_username("new_channel")
    assert channel is not None
    assert channel["source"] == "discovery"
    discovery = next(item for item in repo.discoveries.list(status="all") if item["username"] == "new_channel")
    assert discovery["status"] == "added"
    assert discovery["channel_id"] == channel["id"]


@pytest.mark.asyncio
async def test_auto_discovery_is_disabled_by_default(db, repo, runtime, settings):
    source, _ = repo.channels.add("source_channel", next_crawl_at=0)
    repo.discoveries.record(["new_channel"], source_channel_id=source["id"], source_username="source_channel")
    service = _service(
        db,
        repo,
        runtime,
        settings,
        FakeClient((FIXTURES / "channel_telegram.html").read_text(encoding="utf-8")),
    )
    assert await service._auto_approve_discoveries() == 0
    assert repo.channels.get_by_username("new_channel") is None


def test_discovery_collects_link_and_forward_sources():
    from app.crawler.models import ParsedChannel, ParsedMessage
    from app.crawler.service import CrawlService

    dummy = CrawlService.__new__(CrawlService)
    dummy.runtime = type("R", (), {"get_bool": lambda self, key, default=False: True})()
    parsed = ParsedChannel(
        username="source",
        is_public=True,
        messages=[
            ParsedMessage(
                msg_id=1,
                posted_at=1,
                text="正文没有频道名",
                link_url="https://t.me/from_link",
                forwarded_from="@from_forward",
            )
        ],
    )
    candidates = dummy._collect_candidates(parsed)
    assert "from_link" in candidates
    assert "from_forward" in candidates

@pytest.mark.asyncio
async def test_ingestion_hides_cross_channel_duplicate(db, repo, runtime, settings):
    runtime.update(
        {
            "content_dedupe_enabled": "1",
            "content_dedupe_min_chars": "3",
            "content_dedupe_cross_channel_only": "1",
            "content_dedupe_delete_duplicates": "0",
        }
    )
    first, _ = repo.channels.add("dedupe_existing")
    second, _ = repo.channels.add("dedupe_target")
    text = "这是跨频道重复内容"
    add_message(repo, first["id"], 1, text)
    service = _service(
        db,
        repo,
        runtime,
        settings,
        FakeClient(""),
    )
    service._persist_messages(
        second["id"],
        [
            ParsedMessage(
                msg_id=1,
                posted_at=int(time.time()),
                text=text,
                html=text,
            )
        ],
    )
    inserted = repo.messages.get_by_channel_msg(second["id"], 1)
    assert inserted is not None
    assert inserted["hidden"] == 1
    assert inserted["duplicate_of"] == repo.messages.get_by_channel_msg(first["id"], 1)["id"]


@pytest.mark.asyncio
async def test_ingestion_can_delete_cross_channel_duplicate(db, repo, runtime, settings):
    runtime.update(
        {
            "content_dedupe_enabled": "1",
            "content_dedupe_min_chars": "3",
            "content_dedupe_cross_channel_only": "1",
            "content_dedupe_delete_duplicates": "1",
        }
    )
    first, _ = repo.channels.add("dedupe_existing_delete")
    second, _ = repo.channels.add("dedupe_target_delete")
    text = "这是准备删除的重复内容"
    add_message(repo, first["id"], 1, text)
    service = _service(db, repo, runtime, settings, FakeClient(""))
    result = service._persist_messages(
        second["id"],
        [ParsedMessage(msg_id=1, posted_at=int(time.time()), text=text, html=text)],
    )
    assert result["filtered"] == 1
    assert repo.messages.get_by_channel_msg(second["id"], 1) is None


@pytest.mark.asyncio
async def test_initial_crawl_persists_messages(db, repo, runtime, settings):
    runtime.update({"crawl_delay_ms": "0", "crawl_backfill_pages": "1", "crawl_pages_per_run": "1"})
    channel, _ = repo.channels.add("telegram", next_crawl_at=0)
    alerts: list = []
    client = FakeClient((FIXTURES / "channel_telegram.html").read_text(encoding="utf-8"))
    service = _service(db, repo, runtime, settings, client, alerts)
    outcome = await service.crawl_channel(channel["id"], mode="initial")
    assert outcome.status == "ok"
    assert outcome.messages_new == 20
    assert outcome.pages == 1
    assert repo.messages.count(channel["id"]) == 20
    updated = repo.channels.get(channel["id"])
    assert updated["status"] == "ok"
    assert updated["message_count"] == 20
    assert updated["title"] == "Telegram News"
    assert updated["subscribers"] == 9020000
    assert alerts and alerts[0][1] == 20
    # Search the freshly indexed content.
    search = SearchService(db, runtime, display_tz="Asia/Shanghai")
    assert search.search("Telegram", per_page=5)["total"] >= 1


@pytest.mark.asyncio
async def test_incremental_crawl_stops_on_known_messages(db, repo, runtime, settings):
    runtime.update(
        {
            "crawl_delay_ms": "0",
            "crawl_backfill_pages": "1",
            "crawl_pages_per_run": "5",
            "crawl_history_pages_per_run": "0",
        }
    )
    channel, _ = repo.channels.add("telegram", next_crawl_at=0)
    client = FakeClient((FIXTURES / "channel_telegram.html").read_text(encoding="utf-8"))
    service = _service(db, repo, runtime, settings, client)
    await service.crawl_channel(channel["id"], mode="initial")
    second = await service.crawl_channel(channel["id"], mode="auto")
    assert second.status == "ok"
    assert second.messages_new == 0
    assert second.pages == 1
    assert len(client.calls) == 2


@pytest.mark.asyncio
async def test_private_channel_gets_disabled(db, repo, runtime, settings):
    runtime.update({"crawl_delay_ms": "0"})
    channel, _ = repo.channels.add("secret_channel", next_crawl_at=0)
    client = FakeClient((FIXTURES / "channel_notfound.html").read_text(encoding="utf-8"))
    service = _service(db, repo, runtime, settings, client)
    outcome = await service.crawl_channel(channel["id"], mode="auto")
    assert outcome.status == "notfound"
    updated = repo.channels.get(channel["id"])
    assert updated["enabled"] == 0
    assert updated["status"] == "notfound"


@pytest.mark.asyncio
async def test_rate_limit_sets_backoff(db, repo, runtime, settings):
    runtime.update({"crawl_delay_ms": "0"})
    channel, _ = repo.channels.add("rate_limited_channel", next_crawl_at=0)
    client = ErrorClient("rate_limited")
    service = _service(db, repo, runtime, settings, client)
    outcome = await service.crawl_channel(channel["id"], mode="auto")
    assert outcome.status == "error"
    updated = repo.channels.get(channel["id"])
    assert updated["error_count"] == 1
    assert updated["next_crawl_at"] is not None
    assert updated["next_crawl_at"] > int(time.time())
    logs = repo.crawl_logs.recent(limit=1)
    assert logs[0]["status"] == "error"


@pytest.mark.asyncio
async def test_scheduler_dispatches_due_channels(db, repo, runtime, settings):
    runtime.update({"crawl_delay_ms": "0", "crawl_concurrency": "1", "crawl_backfill_pages": "1"})
    channel, _ = repo.channels.add("telegram", next_crawl_at=0)
    client = FakeClient((FIXTURES / "channel_telegram.html").read_text(encoding="utf-8"))
    service = _service(db, repo, runtime, settings, client)
    await service.start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            if repo.messages.count(channel["id"]) >= 20:
                break
            await __import__("asyncio").sleep(0.2)
        assert repo.messages.count(channel["id"]) == 20
    finally:
        await service.stop()
    assert client.closed is True
