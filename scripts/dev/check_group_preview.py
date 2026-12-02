"""Try a few public group usernames against t.me previews (dev check)."""

import sys
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"

candidates = [
    "python",
    "linux",
    "ubuntu",
    "programming",
    "machinelearning",
    "telegram",
    "durov",
    "tgbeta",
]

for name in candidates:
    url = "https://t.me/s/" + name
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=25) as response:
            final_url = response.geturl()
            html = response.read().decode("utf-8", "replace")
        print("=" * 30, name)
        print("status", getattr(response, "status", "?"), "final", final_url, "len", len(html))
        for marker in ("tgme_channel_history", "tgme_widget_message", "tgme_page_title", "Join Group", "Preview channel", "tgme_page_extra", "subscribers", "members"):
            print(" ", marker, html.count(marker))
        index = html.find("tgme_page_title")
        print("title snippet:", html[index:index + 300].replace("\n", " ") if index >= 0 else "none")
    except Exception as exc:
        print("=" * 30, name, "ERROR", repr(exc))
