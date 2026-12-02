"""Shared pytest fixtures for the TG Search test suite."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Make sure importing app.main during tests never writes into the real data dir.
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="tgsearch-test-"))
os.environ.setdefault("BOT_ENABLED", "0")

import pytest  # noqa: E402

from app.config import RuntimeSettings  # noqa: E402
from app.db import Database  # noqa: E402
from app.repositories import Repo  # noqa: E402
from app.search import SearchService  # noqa: E402


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    database.init()
    yield database
    database.close()


@pytest.fixture()
def runtime(db):
    return RuntimeSettings(db)


@pytest.fixture()
def repo(db):
    return Repo(db)


@pytest.fixture()
def search(db, runtime):
    return SearchService(db, runtime, display_tz="Asia/Shanghai")


@pytest.fixture()
def sample_channel(repo):
    channel, _created = repo.channels.add(
        "technews",
        title="科技新闻",
        tags="tech,news",
        subscribers=120000,
        next_crawl_at=0,
    )
    return channel


def add_message(repo, channel_id: int, msg_id: int, text: str, *, posted_at: int | None = None, **kwargs):
    import time as _time

    item = repo.messages.prepare(
        msg_id=msg_id,
        posted_at=posted_at if posted_at is not None else int(_time.time()) - msg_id * 60,
        text=text,
        html="<b>" + text + "</b>",
        **kwargs,
    )
    return repo.messages.upsert_many(channel_id, [item])
