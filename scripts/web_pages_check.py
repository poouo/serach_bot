"""Render every admin page with sample data and exercise the admin JSON API."""

import os, re, sys, tempfile, time
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="tgsearch-pages-")
os.environ["BOT_ENABLED"] = "0"
os.environ["CRAWL_ENABLED"] = "0"
os.environ["ADMIN_PASSWORD"] = "pages-check-password"
os.environ["CRAWL_DELAY_MS"] = "0"
sys.path.insert(0, os.getcwd())

from fastapi.testclient import TestClient
from app.main import app


def csrf_from(html):
    m = re.search(r'name="csrf-token" content="([^"]+)"', html) or re.search(r'name="csrf_token" value="([^"]+)"', html)
    return m.group(1) if m else ""


with TestClient(app) as client:
    ctx = client.app.state.ctx
    login_page = client.get("/login")
    csrf = csrf_from(login_page.text)
    resp = client.post("/login", data={"username": "admin", "password": "pages-check-password", "csrf_token": csrf}, follow_redirects=True)
    print("login:", resp.status_code, len(resp.text))
    csrf = csrf_from(resp.text)
    headers = {"X-CSRF-Token": csrf}

    # Seed data through repositories
    channel, _ = ctx.repo.channels.add("technews", title="科技新闻", tags="tech,news", subscribers=12000, next_crawl_at=0)
    now = int(time.time())
    items = []
    for index, text in enumerate([
        "人工智能正在改变世界，机器学习和深度学习是热门话题。",
        "OpenAI releases GPT-5 with better reasoning",
        "广告：点击链接购买课程",
    ]):
        items.append(ctx.repo.messages.prepare(msg_id=index + 1, posted_at=now - index * 3600, text=text, html="<b>" + text + "</b>", views=1000 * (index + 1), media_type="photo" if index == 2 else None))
    ctx.repo.messages.upsert_many(channel["id"], items)
    ctx.repo.channels.refresh_counts(channel["id"])
    ctx.repo.users.touch(777, username="tester", first_name="Tester")
    ctx.repo.discoveries.record(["newchannel"], source_channel_id=channel["id"], source_username="technews")
    ctx.repo.content_rules.add(name="广告", pattern="广告", action="reject")
    ctx.repo.saved_searches.add(777, "人工智能")

    pages = [
        "/", "/channels", "/channels/%d" % channel["id"], "/search?q=人工智能",
        "/search", "/discovery", "/users", "/logs", "/logs?tab=search", "/logs?tab=audit",
        "/settings", "/backup", "/account", "/content", "/filters", "/nope-404",
    ]
    for path in pages:
        try:
            response = client.get(path)
            print("PAGE", path, response.status_code, len(response.text))
        except Exception as exc:
            print("PAGE", path, "EXCEPTION", type(exc).__name__, str(exc)[:300])

    # Admin API checks
    api_checks = [
        ("GET", "/api/admin/dashboard", None),
        ("POST", "/api/admin/channels", {"usernames": "api_channel", "crawl_now": False}),
        ("POST", "/api/admin/channels/%d/update" % channel["id"], {"tags": "tech,api", "priority": 80, "interval_seconds": 600}),
        ("POST", "/api/admin/content/rules", {"name": "垃圾", "pattern": "垃圾", "match_type": "keyword", "action": "hide"}),
        ("POST", "/api/admin/messages/bulk", {"ids": [items and 1], "action": "hide"}),
        ("POST", "/api/admin/messages/purge", {"q": "广告", "action": "delete", "confirm": True}),
        ("POST", "/api/admin/maintenance", {"action": "apply_content_rules"}),
        ("POST", "/api/admin/backup/create", {}),
        ("GET", "/api/admin/export/channels", None),
        ("GET", "/api/admin/export/messages?limit=10", None),
        ("GET", "/api/admin/content/rules", None),
        ("POST", "/api/admin/settings", {"values": {"crawl_delay_ms": 1500, "crawl_concurrency": 1}}),
        ("POST", "/api/admin/settings/reset", {"keys": ["crawl_delay_ms"]}),
        ("POST", "/api/admin/tokens", {"name": "smoke"}),
    ]
    token = ""
    for method, path, body in api_checks:
        kwargs = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        response = client.request(method, path, **kwargs)
        print("API", method, path, response.status_code, str(response.text)[:160].replace("\n", " "))
        if path == "/api/admin/tokens" and response.status_code == 200:
            token = response.json().get("token", "")

    if token:
        for path in ("/api/v1/search?q=人工智能&token=" + token, "/api/v1/channels?token=" + token, "/api/v1/stats?token=" + token):
            response = client.get(path)
            print("PUBLIC", path.split("?")[0], response.status_code, str(response.text)[:160].replace("\n", " "))
