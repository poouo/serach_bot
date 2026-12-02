"""End-to-end HTTP test against a running server (real crawler + admin UI)."""

from __future__ import annotations

import json
import re
import sys
import time

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787"


def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    if match:
        return match.group(1)
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    return match.group(1) if match else ""


def main() -> int:
    client = httpx.Client(base_url=BASE, timeout=90.0, follow_redirects=False)
    for _ in range(60):
        try:
            if client.get("/healthz").status_code == 200:
                break
        except Exception:
            time.sleep(1)
    else:
        print("server did not become ready")
        return 1
    print("health ok")

    login_page = client.get("/login")
    csrf = csrf_from(login_page.text)
    response = client.post(
        "/login",
        data={"username": "admin", "password": "e2e-test-password", "csrf_token": csrf, "next": "/"},
        follow_redirects=False,
    )
    print("login:", response.status_code)
    dashboard = client.get("/")
    print("dashboard:", dashboard.status_code, len(dashboard.text))
    csrf = csrf_from(dashboard.text)
    headers = {"X-CSRF-Token": csrf}

    added = client.post(
        "/api/admin/channels",
        json={"usernames": "telegram", "crawl_now": True, "tags": "e2e,news", "priority": 80},
        headers=headers,
    )
    print("add channel:", added.status_code, added.text[:200])

    channel = {}
    deadline = time.time() + 120
    while time.time() < deadline:
        listing = client.get("/api/admin/channels", params={"q": "telegram"}).json()
        channel = (listing.get("channels") or [{}])[0]
        if channel.get("message_count", 0) >= 20 and not listing.get("crawl", {}).get("active"):
            break
        time.sleep(2)
    print(
        "channel:",
        channel.get("username"),
        "messages=",
        channel.get("message_count"),
        "status=",
        channel.get("status"),
        "title=",
        channel.get("title"),
    )

    token_response = client.post("/api/admin/tokens", json={"name": "e2e"}, headers=headers)
    token = token_response.json().get("token", "")
    print("token:", token_response.status_code, bool(token))

    public_search = client.get("/api/v1/search", params={"q": "Telegram", "per_page": 5, "token": token})
    print("public search:", public_search.status_code, json.dumps(public_search.json(), ensure_ascii=False)[:400])

    for path in ("/", "/channels", "/content", "/filters", "/search?q=Telegram", "/discovery", "/users", "/logs", "/settings", "/backup", "/account"):
        page = client.get(path)
        print("page", path, page.status_code, len(page.text))

    rule = client.post(
        "/api/admin/content/rules",
        json={"name": "E2E bot-to-bot", "pattern": "Bot-to-Bot", "match_type": "keyword", "action": "reject"},
        headers=headers,
    )
    print("create rule:", rule.status_code, rule.text[:200])
    applied = client.post("/api/admin/maintenance", json={"action": "apply_content_rules"}, headers=headers)
    print("apply rules:", applied.status_code, applied.text[:300])
    filters_page = client.get("/filters")
    print("filters page after rule:", filters_page.status_code, "E2E bot-to-bot" in filters_page.text)

    content_page = client.get("/content", params={"q": "Telegram"})
    print("content page:", content_page.status_code, len(content_page.text))

    settings = client.post(
        "/api/admin/settings",
        json={"values": {"crawl_delay_ms": 800, "crawl_concurrency": 1, "retention_days": 0}},
        headers=headers,
    )
    print("settings update:", settings.status_code, settings.json()["values"]["crawl_delay_ms"])

    webhook = client.post("/telegram/webhook", json={})
    print("webhook without config:", webhook.status_code)

    backup = client.post("/api/admin/backup/create", headers=headers)
    print("backup:", backup.status_code, backup.text[:160])

    health = client.get("/healthz").json()
    print("health database:", health.get("database"))
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
