#!/usr/bin/env python
"""Insert demo channels and messages (no network) for UI preview or testing."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import load_settings
from app.db import Database
from app.repositories import Repo

DEMO_CHANNELS = [
    ("tech_daily", "科技日报", "每日科技新闻与产品动态", "科技,资讯", 128000),
    ("ai_frontier", "AI 前沿", "人工智能、大模型与论文速递", "AI,科技", 86000),
    ("movie_club", "电影放映室", "影讯、影评与资源索引", "影视", 52000),
]

DEMO_MESSAGES = {
    "tech_daily": [
        "人工智能正在改变内容生产方式，本周多款大模型发布新版本。",
        "开源项目推荐：一个轻量级的本地搜索引擎，支持中文分词与增量索引。",
        "苹果发布新一代芯片，能效比提升明显。",
        "如何用 Docker 在一台小主机上部署全套开发环境？",
        "科技早报：机器人、卫星互联网与新能源的最新进展。",
        "Python 3.13 正式版发布，性能与交互式解释器均有改进。",
    ],
    "ai_frontier": [
        "论文速递：一种新的长上下文注意力机制，在检索任务上表现突出。",
        "大模型推理成本持续下降，中小企业开始自建私有化部署。",
        "多模态模型新进展：统一理解图像、音频与文本。",
        "开源社区发布中文高质量指令数据集，覆盖多个垂直领域。",
        "讨论：RAG 与长上下文，哪个更适合企业知识库？",
    ],
    "movie_club": [
        "本周院线新片口碑汇总，附观影指南。",
        "经典科幻电影重映，4K 修复版值得去电影院看。",
        "导演访谈：如何用有限预算拍出有质感的类型片。",
        "电影原声推荐：值得循环播放的十张 OST。",
    ],
}

HASHTAGS = "科技,AI,电影,资源"


def main() -> int:
    settings = load_settings()
    db = Database(settings.database_dsn, min_size=1, max_size=4)
    db.init()
    repo = Repo(db)
    now = int(time.time())
    inserted = 0
    for username, title, description, tags, subscribers in DEMO_CHANNELS:
        channel, created = repo.channels.add(
            username,
            title=title,
            description=description,
            subscribers=subscribers,
            tags=tags,
            source="demo",
            next_crawl_at=now + 3600,
        )
        channel_id = channel["id"]
        for offset, text in enumerate(DEMO_MESSAGES.get(username, [])):
            item = repo.messages.prepare(
                msg_id=1000 + offset,
                posted_at=now - offset * 3600,
                text=text + " #" + HASHTAGS.split(",")[offset % 4],
                html="<b>" + text + "</b> <i>#" + HASHTAGS.split(",")[offset % 4] + "</i>",
                views=1000 + offset * 137,
                media_type="photo" if offset == 2 else None,
                media_url=None,
            )
            result = repo.messages.upsert_many(channel_id, [item])
            inserted += result["new"]
        repo.channels.refresh_counts(channel_id)
    db.close()
    print("Demo data inserted: %s channels, %s messages" % (len(DEMO_CHANNELS), inserted))
    print("Admin UI: http://127.0.0.1:8080/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
