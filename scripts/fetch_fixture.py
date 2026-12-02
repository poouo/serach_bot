import sys, os, time, urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
out_dir = os.path.join(os.path.dirname(__file__), "..", "tests", "fixtures")
os.makedirs(out_dir, exist_ok=True)

targets = {
    "channel_telegram.html": "https://t.me/s/telegram",
    "channel_durov.html": "https://t.me/s/durov",
    "channel_media.html": "https://t.me/s/telegram",
    "channel_notfound.html": "https://t.me/s/this_channel_does_not_exist_zzz_999",
}
for name, url in targets.items():
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
            status = r.status
        html = data.decode("utf-8", "replace")
        path = os.path.join(out_dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        print(name, status, len(html), path)
    except Exception as e:
        print(name, "ERROR", repr(e))
    time.sleep(1)
