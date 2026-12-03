"""HTTP smoke tests for admin pages and APIs."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from tests.conftest import TEST_DATABASE_URL


def _make_settings(tmp_path) -> Settings:
    return Settings(
        app_name="TG Search Test",
        data_dir=tmp_path / "data",
        secret_key="test-secret-key",
        admin_username="admin",
        admin_password="test-password-123",
        bot_enabled=False,
        bot_token="",
        crawl_enabled=False,
        database_url=TEST_DATABASE_URL,
    )


def _csrf_from(html_text: str) -> str:
    match = re.search(r'name="csrf-token" content="([^"]+)"', html_text)
    if match:
        return match.group(1)
    match = re.search(r'name="csrf_token" value="([^"]+)"', html_text)
    assert match, "csrf token not found"
    return match.group(1)


@pytest.fixture()
def client(tmp_path, db):
    from app.main import create_app

    settings = _make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def test_login_page_does_not_expose_bootstrap_hints(client):
    html = client.get("/login").text
    assert "initial_admin_password" not in html
    assert "首次启动" not in html
    assert "随机密码" not in html


def test_login_required_and_login(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (303, 307, 302)
    assert response.headers["location"].startswith("/login")

    login_page = client.get("/login")
    assert login_page.status_code == 200
    csrf = _csrf_from(login_page.text)
    response = client.post(
        "/login",
        data={"username": "admin", "password": "test-password-123", "csrf_token": csrf, "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    dashboard = client.get("/")
    assert dashboard.status_code == 200
    assert "仪表盘" in dashboard.text


def test_admin_api_add_channel_and_search(client):
    client.get("/login")
    login_page = client.get("/login")
    csrf = _csrf_from(login_page.text)
    client.post(
        "/login",
        data={"username": "admin", "password": "test-password-123", "csrf_token": csrf, "next": "/"},
        follow_redirects=True,
    )
    dashboard = client.get("/")
    csrf = _csrf_from(dashboard.text)
    headers = {"X-CSRF-Token": csrf}
    added = client.post(
        "/api/admin/channels",
        json={"usernames": "demo_channel", "crawl_now": False, "tags": "test"},
        headers=headers,
    )
    assert added.status_code == 200, added.text
    assert added.json()["added"] == ["demo_channel"]

    # Insert a message directly through the app context and search it.
    ctx = client.app.state.ctx
    channel = ctx.repo.channels.get_by_username("demo_channel")
    item = ctx.repo.messages.prepare(
        msg_id=1,
        posted_at=1796000000,
        text="测试消息：人工智能与机器学习",
        html="<b>测试消息：人工智能与机器学习</b>",
    )
    ctx.repo.messages.upsert_many(channel["id"], [item])

    search_page = client.get("/search", params={"q": "人工智能"})
    assert search_page.status_code == 200
    assert "人工智能" in search_page.text

    token_response = client.post("/api/admin/tokens", json={"name": "test-token"}, headers=headers)
    assert token_response.status_code == 200
    token = token_response.json()["token"]
    public = client.get("/api/v1/search", params={"q": "人工智能", "token": token})
    assert public.status_code == 200, public.text
    payload = public.json()
    assert payload["total"] == 1
    assert payload["items"][0]["channel"]["username"] == "demo_channel"

    # Drop the session cookie: the admin API must reject anonymous callers.
    client.cookies.clear()
    unauthenticated = client.get("/api/admin/dashboard")
    assert unauthenticated.status_code == 401



def _login(client) -> str:
    login_page = client.get("/login")
    csrf = _csrf_from(login_page.text)
    client.post(
        "/login",
        data={"username": "admin", "password": "test-password-123", "csrf_token": csrf, "next": "/"},
        follow_redirects=True,
    )
    dashboard = client.get("/")
    return _csrf_from(dashboard.text)


def test_bot_config_can_be_saved_from_admin_panel(client):
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}
    ctx = client.app.state.ctx

    class FakeBot:
        def __init__(self):
            self.reloads = 0

        async def reload(self):
            self.reloads += 1
            return self.status()

        def status(self):
            return {
                "configured": bool(ctx.runtime.get("bot_token")),
                "enabled": ctx.runtime.get_bool("bot_enabled", True),
                "running": bool(ctx.runtime.get("bot_token")),
                "username": ctx.runtime.get("bot_username", ""),
                "mode": "polling",
                "last_error": "",
            }

    fake = FakeBot()
    ctx.bot = fake
    site = client.post(
        "/api/admin/site",
        json={"base_url": "https://search.example.com/"},
        headers=headers,
    )
    assert site.status_code == 200, site.text
    site_data = site.json()
    assert site_data["base_url"] == "https://search.example.com"
    assert site_data["webhook_url"] == "https://search.example.com/telegram/webhook"
    assert ctx.runtime.get("base_url") == "https://search.example.com"
    assert ctx.settings.base_url == "https://search.example.com"

    token = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
    secret = "webhook_secret_123"
    response = client.post(
        "/api/admin/bot",
        json={
            "token": token,
            "username": "my_search_bot",
            "enabled": True,
            "webhook_url": site_data["webhook_url"],
            "webhook_secret": secret,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert fake.reloads == 1
    assert ctx.runtime.get("bot_token") == token
    assert ctx.runtime.get("bot_username") == "my_search_bot"
    assert ctx.runtime.get_bool("bot_enabled") is True
    assert ctx.runtime.get("bot_webhook_url") == site_data["webhook_url"]
    assert ctx.runtime.get("bot_webhook_secret") == secret
    assert token not in response.text
    assert secret not in response.text

    settings_page = client.get("/settings?tab=bot")
    assert settings_page.status_code == 200
    assert "Bot 配置" in settings_page.text
    assert site_data["webhook_url"] in settings_page.text
    assert "使用访问地址生成" in settings_page.text
    assert token not in settings_page.text
    assert secret not in settings_page.text

    cleared = client.post(
        "/api/admin/bot",
        json={"clear_token": True, "enabled": False},
        headers=headers,
    )
    assert cleared.status_code == 200, cleared.text
    assert ctx.runtime.get("bot_token") == ""
    assert ctx.runtime.get_bool("bot_enabled") is False
    assert ctx.runtime.get("bot_webhook_url") == site_data["webhook_url"]
    assert fake.reloads == 2

    cleared_webhook = client.post(
        "/api/admin/bot",
        json={"webhook_url": "", "clear_webhook_secret": True, "enabled": False},
        headers=headers,
    )
    assert cleared_webhook.status_code == 200, cleared_webhook.text
    assert ctx.runtime.get("bot_webhook_url") == ""
    assert ctx.runtime.get("bot_webhook_secret") == ""
    assert fake.reloads == 3


def test_mtproto_config_can_be_saved_without_exposing_secrets(client):
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}
    ctx = client.app.state.ctx
    api_hash = "abcdef0123456789abcdef0123456789"
    response = client.post(
        "/api/admin/mtproto/config",
        json={
            "api_id": 1234567,
            "api_hash": api_hash,
            "phone": "+8613800000000",
            "enabled": True,
            "crawl_source": "auto",
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert ctx.runtime.get("mtproto_api_id") == "1234567"
    assert ctx.runtime.get("mtproto_api_hash") == api_hash
    assert ctx.runtime.get("mtproto_phone") == "+8613800000000"
    assert ctx.runtime.get_bool("mtproto_enabled") is True
    assert ctx.runtime.get("crawl_source") == "auto"
    assert api_hash not in response.text
    assert "+8613800000000" not in response.text
    assert "*" in response.text and "0000" in response.text

    page = client.get("/settings?tab=mtproto")
    assert page.status_code == 200
    assert "Telegram 用户账号（MTProto）" in page.text
    assert "用户 API" in page.text
    assert api_hash not in page.text
    assert "+8613800000000" not in page.text

    # Changing credentials invalidates the stored login session.
    ctx.runtime.update({"mtproto_session": "fake-session-string"})
    changed = client.post(
        "/api/admin/mtproto/config",
        json={"api_id": 1234567, "api_hash": "0" * 32, "phone": "+8613800000001", "enabled": False, "crawl_source": "web"},
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    assert ctx.runtime.get("mtproto_session") == ""
    assert ctx.runtime.get("crawl_source") == "web"
    assert ctx.runtime.get_bool("mtproto_enabled") is False

    invalid = client.post(
        "/api/admin/mtproto/config",
        json={"api_id": 1, "api_hash": "not-a-hash"},
        headers=headers,
    )
    assert invalid.status_code == 400
    invalid_source = client.post(
        "/api/admin/mtproto/config",
        json={"crawl_source": "invalid"},
        headers=headers,
    )
    assert invalid_source.status_code == 400


def test_mtproto_login_requires_saved_configuration(client):
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}
    status = client.get("/api/admin/mtproto")
    assert status.status_code == 200
    assert status.json()["status"]["configured"] is False
    start = client.post("/api/admin/mtproto/login/start", headers=headers)
    assert start.status_code == 400
    assert "请先" in start.text


def test_content_management_pages_and_rules(client):
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}
    ctx = client.app.state.ctx
    channel, _ = ctx.repo.channels.add("content_demo", title="内容测试", next_crawl_at=0)
    items = []
    for index, text in enumerate(
        [
            "人工智能测试消息",
            "广告：加微信领取课程",
            "普通新闻消息",
        ]
    ):
        items.append(
            ctx.repo.messages.prepare(
                msg_id=index + 1,
                posted_at=1796000000 + index,
                text=text,
                html="<b>" + text + "</b>",
            )
        )
    ctx.repo.messages.upsert_many(channel["id"], items)

    page = client.get("/content")
    assert page.status_code == 200
    assert "内容管理" in page.text
    assert "人工智能测试消息" in page.text
    filters_page = client.get("/filters")
    assert filters_page.status_code == 200
    assert "过滤规则" in filters_page.text

    # Hide messages matching the current filters (frontend sends "all" values).
    hidden = client.post(
        "/api/admin/messages/purge",
        json={"q": "", "channel": "", "media": "all", "hidden": "all", "date_from": "", "date_to": "", "action": "hide", "confirm": True},
        headers=headers,
    )
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["affected"] == 3
    assert client.get("/api/v1/search", params={"q": "人工智能"}).status_code == 401

    # Create a reject rule and apply it retroactively.
    rule = client.post(
        "/api/admin/content/rules",
        json={"name": "广告", "pattern": "广告", "match_type": "keyword", "action": "reject"},
        headers=headers,
    )
    assert rule.status_code == 200, rule.text
    applied = client.post("/api/admin/maintenance", json={"action": "apply_content_rules"}, headers=headers)
    assert applied.status_code == 200, applied.text
    assert applied.json()["deleted"] == 1

    # CSRF is required for mutations.
    rejected = client.post("/api/admin/content/rules", json={"pattern": "x"})
    assert rejected.status_code == 403



def test_blocked_search_terms_for_public_api(client):
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}
    saved = client.post(
        "/api/admin/settings",
        json={"values": {"blocked_search_terms": "广告\nre:加\\s*微信"}},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text

    token_response = client.post("/api/admin/tokens", json={"name": "blocked-test"}, headers=headers)
    assert token_response.status_code == 200
    token = token_response.json()["token"]

    blocked = client.get("/api/v1/search", params={"q": "广告", "token": token})
    assert blocked.status_code == 403
    assert "屏蔽" in blocked.json()["detail"]

    allowed = client.get("/api/v1/search", params={"q": "正常内容", "token": token})
    assert allowed.status_code == 200

    # The admin console bypasses query blocking and still renders settings.
    page = client.get("/search", params={"q": "广告"})
    assert page.status_code == 200
    settings = client.get("/settings")
    assert settings.status_code == 200
    assert "搜索词屏蔽" in settings.text


def test_settings_tabs_render_separate_sections(client):
    _login(client)
    crawl = client.get("/settings")
    assert crawl.status_code == 200
    assert 'id="crawl-settings"' in crawl.text
    assert 'id="bot"' not in crawl.text
    assert 'id="tokens"' not in crawl.text
    bot = client.get("/settings?tab=bot")
    assert bot.status_code == 200
    assert 'id="bot"' in bot.text
    assert 'id="crawl-settings"' not in bot.text
    system = client.get("/settings?tab=system")
    assert system.status_code == 200
    assert 'id="system-info"' in system.text
    assert 'id="mtproto"' not in system.text
    invalid = client.get("/settings?tab=does-not-exist")
    assert invalid.status_code == 200
    assert 'id="crawl-settings"' in invalid.text


def test_ad_filter_preset_is_idempotent(client):
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}
    ctx = client.app.state.ctx
    first = client.post("/api/admin/content/rules/preset", json={"action": "hide"}, headers=headers)
    assert first.status_code == 200, first.text
    data = first.json()
    assert data["created"] is True
    assert data["rule"]["pattern"]
    assert data["rule"]["action"] == "hide"
    rule_id = data["id"]
    second = client.post("/api/admin/content/rules/preset", json={"action": "reject"}, headers=headers)
    assert second.status_code == 200, second.text
    assert second.json()["created"] is False
    assert second.json()["id"] == rule_id
    assert ctx.repo.content_rules.get(rule_id)["action"] == "reject"
    assert len(ctx.repo.content_rules.list()) == 1
    assert ctx.content_filter.matches_any("加微信领取课程") is True


def test_content_dedupe_endpoint_hides_existing_duplicates(client):
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}
    ctx = client.app.state.ctx
    first, _ = ctx.repo.channels.add("dedupe_web_a")
    second, _ = ctx.repo.channels.add("dedupe_web_b")
    text = "这是一段足够长的跨频道重复内容用于整理测试"
    for channel, msg_id in ((first, 1), (second, 1)):
        ctx.repo.messages.upsert_many(
            channel["id"],
            [ctx.repo.messages.prepare(msg_id=msg_id, posted_at=1796000000, text=text, html=text)],
        )
    response = client.post("/api/admin/content/dedupe", json={}, headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["scanned"] == 2
    assert data["duplicates"] == 1
    assert data["hidden"] == 1
    assert ctx.repo.messages.get_by_channel_msg(second["id"], 1)["hidden"] == 1


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "database" in data
