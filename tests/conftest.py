"""Shared pytest fixtures for the TG Search test suite.

Tests run against a real PostgreSQL database. Set TEST_DATABASE_URL to point at
an empty test database (CI uses a postgres service container, locally the
default is the non-standard 55432 port used by the development instance).
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://tgsearch:tgsearch@127.0.0.1:55432/tgsearch_test",
)

# Make sure importing app.main during tests never writes into the real data dir.
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="tgsearch-test-"))
os.environ.setdefault("BOT_ENABLED", "0")
os.environ.setdefault("TGSEARCH_NO_GLOBAL_APP", "1")
os.environ.setdefault("DATABASE_URL", TEST_DATABASE_URL)
os.environ.setdefault("DB_HOST", "127.0.0.1")
os.environ.setdefault("DB_PORT", "55432")
os.environ.setdefault("DB_NAME", "tgsearch_test")
os.environ.setdefault("DB_USER", "tgsearch")
os.environ.setdefault("DB_PASSWORD", "tgsearch")

import pytest  # noqa: E402

from app.config import RuntimeSettings  # noqa: E402
from app.db import Database  # noqa: E402
from app.repositories import Repo  # noqa: E402
from app.search import SearchService  # noqa: E402

TRUNCATE_SQL = (
    "TRUNCATE channels, messages, users, discoveries, search_logs, crawl_logs, "
    "settings, content_rules, admins, api_tokens, saved_searches, audit_logs "
    "RESTART IDENTITY CASCADE"
)


@pytest.fixture(scope="session")
def pg_database():
    database = Database(TEST_DATABASE_URL, min_size=1, max_size=8)
    database.init()
    try:
        yield database
    finally:
        database.close()


@pytest.fixture()
def db(pg_database):
    pg_database.execute(TRUNCATE_SQL)
    yield pg_database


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
