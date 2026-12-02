import os, sys, json
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.crawler.parser import parse_channel_page

for name in ("channel_telegram.html", "channel_durov.html", "channel_notfound.html"):
    html = Path("tests/fixtures", name).read_text(encoding="utf-8")
    username = "telegram" if "telegram" in name else "durov" if "durov" in name else "nope"
    result = parse_channel_page(html, username)
    print("=" * 20, name)
    print("public", result.is_public, "available", result.available, "error", result.error,
          "title", result.title, "subs", result.subscribers, "next", result.next_before)
    print("messages", len(result.messages), "counters", result.counters)
    if result.messages:
        m = result.messages[0]
        print("first:", m.msg_id, m.posted_at, repr(m.text[:60]), "media", m.media_type,
              "views", m.views, "reply", m.reply_to_msg_id, "fwd", m.forwarded_from)
    media = {}
    for m in result.messages:
        media[m.media_type] = media.get(m.media_type, 0) + 1
    print("media types", media)
