"""Application context shared by routers and background services."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .config import RuntimeSettings, Settings
from .db import Database
from .repositories import Repo
from .search import SearchService


@dataclass
class AppContext:
    settings: Settings
    db: Database
    repo: Repo
    runtime: RuntimeSettings
    search: SearchService
    auth: Any
    templates: Any
    started_at: int = field(default_factory=lambda: int(time.time()))
    crawl: Any = None
    bot: Any = None
    mtproto: Any = None
    maintenance: Any = None
    content_filter: Any = None
