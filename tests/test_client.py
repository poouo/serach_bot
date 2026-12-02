"""Offline tests for app.crawler.client.

Every request is served by httpx.MockTransport; the suite never opens a socket.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx

from app.crawler.client import USER_AGENTS, TelegramPreviewClient, _parse_retry_after


class SleepRecorder:
    """Async stand-in for asyncio.sleep that records backoff delays."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def make_client(handler, *, retries: int = 3, **kwargs):
    recorder = SleepRecorder()
    client = TelegramPreviewClient(
        transport=httpx.MockTransport(handler),
        retries=retries,
        sleep=recorder,
        **kwargs,
    )
    return client, recorder


def text_response(text: str = "<html>preview</html>", status: int = 200) -> httpx.Response:
    return httpx.Response(status, text=text, headers={"content-type": "text/html; charset=utf-8"})


# ---------------------------------------------------------------------------
# Successful fetches
# ---------------------------------------------------------------------------


async def test_fetch_success() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return text_response("<html>channel preview</html>")

    client, recorder = make_client(handler)
    try:
        page = await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert page.status == 200
    assert page.error is None
    assert page.attempts == 1
    assert page.html == "<html>channel preview</html>"
    assert page.url == "https://t.me/s/telegram"
    assert recorder.delays == []
    assert len(seen) == 1
    assert str(seen[0].url) == "https://t.me/s/telegram"
    assert seen[0].headers["accept-language"].startswith("zh-CN")
    assert "en" in seen[0].headers["accept-language"]


async def test_before_cursor_is_sent_as_query_parameter() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return text_response()

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("@telegram", before=441)
    finally:
        await client.aclose()

    assert page.status == 200
    assert str(seen[0].url) == "https://t.me/s/telegram?before=441"
    assert page.attempts == 1


async def test_username_normalisation_in_url() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return text_response()

    client, _ = make_client(handler)
    try:
        await client.fetch_channel_page("https://t.me/SomeChannel")
    finally:
        await client.aclose()

    assert seen == ["https://t.me/s/SomeChannel"]


# ---------------------------------------------------------------------------
# Retries
# ---------------------------------------------------------------------------


async def test_429_then_success_uses_retry_after() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"})
        return text_response("<html>after retry</html>")

    client, recorder = make_client(handler)
    try:
        page = await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert calls["n"] == 2
    assert page.attempts >= 2
    assert page.error is None
    assert page.html == "<html>after retry</html>"
    assert recorder.delays == [0.0]


async def test_429_without_retry_after_uses_exponential_backoff() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429)
        return text_response()

    client, recorder = make_client(handler)
    try:
        page = await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert page.attempts == 3
    assert page.error is None
    assert recorder.delays == [1.0, 2.0]


async def test_500_is_retried_then_succeeds() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503)
        return text_response()

    client, recorder = make_client(handler)
    try:
        page = await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert page.attempts == 2
    assert page.error is None
    assert recorder.delays == [1.0]


async def test_retries_exhausted_on_500() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(500)

    client, recorder = make_client(handler, retries=3)
    try:
        page = await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert calls["n"] == 3
    assert page.attempts == 3
    assert page.status == 500
    assert page.error == "http_500"
    assert page.html == ""
    assert recorder.delays == [1.0, 2.0]


async def test_retries_exhausted_on_429() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "2"})

    client, recorder = make_client(handler, retries=3)
    try:
        page = await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert page.attempts == 3
    assert page.status == 429
    assert page.error == "rate_limited"
    assert page.retry_after == 2.0
    assert recorder.delays == [2.0, 2.0]


async def test_timeout_is_retried_then_reported() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ReadTimeout("timed out")

    client, recorder = make_client(handler, retries=2)
    try:
        page = await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert calls["n"] == 2
    assert page.attempts == 2
    assert page.status == 0
    assert page.error == "timeout"
    assert page.retry_after is None
    assert recorder.delays == [1.0]


async def test_network_error_is_retried_then_reported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    client, _ = make_client(handler, retries=2)
    try:
        page = await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert page.attempts == 2
    assert page.status == 0
    assert page.error == "network"


async def test_single_attempt_when_retries_is_one() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(500)

    client, recorder = make_client(handler, retries=1)
    try:
        page = await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert calls["n"] == 1
    assert page.attempts == 1
    assert page.error == "http_500"
    assert recorder.delays == []


# ---------------------------------------------------------------------------
# Redirect classification / terminal errors
# ---------------------------------------------------------------------------


async def test_redirect_to_username_is_private() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(302, headers={"location": "https://t.me/privatechan"})

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("privatechan")
    finally:
        await client.aclose()

    assert calls["n"] == 1
    assert page.status == 302
    assert page.error == "private"
    assert page.html == ""


async def test_redirect_to_joinchat_is_private() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"location": "https://t.me/joinchat/AAAAAExyz"})

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("somegroup")
    finally:
        await client.aclose()

    assert page.status == 301
    assert page.error == "private"


async def test_relative_redirect_to_username_is_private() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/somechannel"})

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("somechannel")
    finally:
        await client.aclose()

    assert page.error == "private"


async def test_404_is_not_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("ghost")
    finally:
        await client.aclose()

    assert page.status == 404
    assert page.error == "not_found"
    assert page.html == ""


async def test_offsite_redirect_is_not_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://telegram.org/"})

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("ghost")
    finally:
        await client.aclose()

    assert page.error == "not_found"


async def test_about_blank_redirect_is_not_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "about:blank"})

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("ghost")
    finally:
        await client.aclose()

    assert page.error == "invalid_redirect"
    assert page.html == ""


async def test_unexpected_redirect_is_not_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"location": "https://example.com/elsewhere"})

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("ghost")
    finally:
        await client.aclose()

    assert page.error == "invalid_redirect"
    assert page.html == ""


async def test_other_4xx_is_reported_as_http_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("ghost")
    finally:
        await client.aclose()

    assert page.status == 403
    assert page.error == "http_403"


async def test_unexpected_2xx_is_not_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(204)

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("ghost")
    finally:
        await client.aclose()

    assert page.status == 204
    assert page.error == "http_204"
    assert page.html == ""


async def test_invalid_username_does_not_send_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("request must not be sent for an invalid username")

    client, _ = make_client(handler)
    try:
        page = await client.fetch_channel_page("bad name/with/slashes")
    finally:
        await client.aclose()

    assert page.error == "invalid_username"
    assert page.html == ""


# ---------------------------------------------------------------------------
# Headers / lifecycle / helpers
# ---------------------------------------------------------------------------


async def test_user_agent_rotation_and_custom_agent() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent"))
        return text_response()

    client, _ = make_client(handler)
    try:
        await client.fetch_channel_page("telegram")
        await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()

    assert len(seen) == 2
    assert all(agent in USER_AGENTS for agent in seen)
    assert len(USER_AGENTS) >= 3

    seen.clear()
    custom = "MyCrawler/1.0 (+https://example.com/bot)"
    client, _ = make_client(handler, user_agent=custom)
    try:
        await client.fetch_channel_page("telegram")
    finally:
        await client.aclose()
    assert seen == [custom]


async def test_aclose_closes_underlying_client() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return text_response()

    client, _ = make_client(handler)
    assert client._client.is_closed is False
    await client.aclose()
    assert client._client.is_closed is True


async def test_async_context_manager_closes_client() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return text_response()

    transport = httpx.MockTransport(handler)
    client = TelegramPreviewClient(transport=transport, sleep=SleepRecorder())
    async with client as entered:
        assert entered is client
        page = await client.fetch_channel_page("telegram")
        assert page.status == 200
    assert client._client.is_closed is True


def test_parse_retry_after_variants() -> None:
    assert _parse_retry_after("2") == 2.0
    assert _parse_retry_after("0") == 0.0
    assert _parse_retry_after(" 1.5 ") == 1.5
    assert _parse_retry_after(None) is None
    assert _parse_retry_after("") is None
    assert _parse_retry_after("not-a-date") is None

    future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=120), usegmt=True)
    assert _parse_retry_after(future) > 0
    past = format_datetime(datetime.now(timezone.utc) - timedelta(seconds=120), usegmt=True)
    assert _parse_retry_after(past) == 0.0
