"""HTTP client for the anonymous t.me public channel preview pages.

The crawler only touches the preview that Telegram serves to visitors without
an account: GET https://t.me/s/<username> (optionally with a before=<msg_id>
cursor).  Requests are anonymous, so the client rotates a small pool of real
browser User-Agent strings and never follows HTTP redirects automatically --
redirects are what Telegram uses to tell us apart:

* /s/<username> 302 -> /<username>      the preview is not public (private)
* /s/<username> 404                     the channel does not exist
* /s/<username> 429 / 5xx / timeout     retried with backoff

The result is always a FetchPage; no exception escapes fetch_channel_page().
"""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urljoin, urlsplit

import httpx

from ..utils import normalize_username
from .models import FetchPage

#: Real browser User-Agent strings used in rotation when none is configured.
USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Safari/605.1.15",
)

_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
_ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"
_TG_HOSTS = frozenset(
    {"t.me", "www.t.me", "telegram.me", "www.telegram.me", "telegram.dog", "www.telegram.dog"}
)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_RETRYABLE_TIMEOUT_ERRORS = (httpx.TimeoutException, asyncio.TimeoutError, TimeoutError)
_MAX_BACKOFF = 30.0


def _parse_retry_after(value):
    """Parse a Retry-After header (delay-seconds or HTTP-date) into seconds."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        delta = (parsed - datetime.now(timezone.utc)).total_seconds()
    except (OverflowError, ValueError):
        return None
    return max(0.0, delta)


class TelegramPreviewClient:
    """Async client for https://t.me/s/<username> preview pages."""

    def __init__(
        self,
        user_agent=None,
        proxy=None,
        timeout=20.0,
        retries=3,
        base_url="https://t.me",
        *,
        transport=None,
        sleep=None,
    ) -> None:
        self.base_url = str(base_url or "https://t.me").rstrip("/")
        self.user_agent = str(user_agent).strip() if user_agent else None
        self.timeout = float(timeout) if timeout is not None else 20.0
        try:
            self.retries = max(1, int(retries))
        except (TypeError, ValueError):
            self.retries = 3
        self._sleep = sleep or asyncio.sleep
        self._retry_backoff = 1.0
        self._client = self._build_client(proxy=proxy, transport=transport)

    # ------------------------------------------------------------- lifecycle

    def _build_client(self, *, proxy=None, transport=None) -> httpx.AsyncClient:
        headers = {"Accept": _ACCEPT, "Accept-Language": _ACCEPT_LANGUAGE}
        kwargs = {
            "headers": headers,
            "follow_redirects": False,
            "timeout": self.timeout,
        }
        if transport is not None:
            kwargs["transport"] = transport
        if proxy:
            # httpx renamed proxies= to proxy= in 0.26; keep both spellings.
            try:
                return httpx.AsyncClient(proxy=proxy, **kwargs)
            except TypeError:
                return httpx.AsyncClient(proxies=proxy, **kwargs)
        return httpx.AsyncClient(**kwargs)

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    # ---------------------------------------------------------------- public

    async def fetch_channel_page(self, username, before=None) -> FetchPage:
        """Fetch one preview page (optionally older than the before message id).

        Never raises: all failures are reported through FetchPage.error with a
        short machine-readable code (rate_limited, http_500, timeout, network,
        private, not_found, invalid_redirect, invalid_username).
        """
        name = self._normalize_username(username)
        if not name:
            return FetchPage(status=0, url="", html="", error="invalid_username", attempts=1)
        url = self.base_url + "/s/" + quote(name, safe="")
        params = {}
        if before is not None:
            try:
                params["before"] = int(before)
            except (TypeError, ValueError):
                params = {}
        return await self._fetch(url, params)

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _normalize_username(username):
        name = normalize_username(username)
        if name:
            return name
        candidate = str(username or "").strip().lstrip("@").strip("/")
        if not candidate:
            return None
        if any(char in candidate for char in ("/", "?", "#", "\\", " ")):
            return None
        return candidate

    def _request_headers(self):
        return {
            "User-Agent": self.user_agent or random.choice(USER_AGENTS),
            "Accept": _ACCEPT,
            "Accept-Language": _ACCEPT_LANGUAGE,
        }

    def _backoff(self, attempt: int) -> float:
        return min(_MAX_BACKOFF, self._retry_backoff * (2 ** max(0, attempt - 1)))

    async def _wait(self, delay) -> None:
        try:
            seconds = max(0.0, float(delay))
        except (TypeError, ValueError):
            seconds = 0.0
        await self._sleep(seconds)

    async def _fetch(self, url: str, params) -> FetchPage:
        attempts = 0
        last_status = 0
        last_error = "network"
        last_retry_after = None
        while attempts < self.retries:
            attempts += 1
            try:
                response = await self._client.get(
                    url, params=params or None, headers=self._request_headers()
                )
            except httpx.InvalidURL:
                # httpx resolves the Location header even with
                # follow_redirects=False; a malformed target (about:blank,
                # invalid URL) must never be retried or treated as success.
                return FetchPage(
                    status=0,
                    url=url,
                    html="",
                    error="invalid_redirect",
                    attempts=attempts,
                )
            except _RETRYABLE_TIMEOUT_ERRORS:
                last_status = 0
                last_error = "timeout"
                if attempts < self.retries:
                    await self._wait(self._backoff(attempts))
                    continue
                break
            except (httpx.HTTPError, OSError):
                last_status = 0
                last_error = "network"
                if attempts < self.retries:
                    await self._wait(self._backoff(attempts))
                    continue
                break
            except Exception:  # pragma: no cover - unexpected transport failure
                last_status = 0
                last_error = "network"
                if attempts < self.retries:
                    await self._wait(self._backoff(attempts))
                    continue
                break

            status = int(response.status_code)
            last_status = status

            if status == 200:
                return FetchPage(
                    status=200,
                    url=str(response.url),
                    html=response.text or "",
                    error=None,
                    attempts=attempts,
                )

            if status == 429:
                retry_after = _parse_retry_after(response.headers.get("retry-after"))
                last_retry_after = retry_after
                last_error = "rate_limited"
                if attempts < self.retries:
                    await self._wait(retry_after if retry_after is not None else self._backoff(attempts))
                    continue
                break

            if 500 <= status <= 599:
                last_error = "http_%d" % status
                if attempts < self.retries:
                    await self._wait(self._backoff(attempts))
                    continue
                break

            if status in _REDIRECT_STATUSES:
                error = self._classify_redirect(response)
                return FetchPage(
                    status=status,
                    url=str(response.url),
                    html="",
                    error=error,
                    attempts=attempts,
                )

            if status == 404:
                return FetchPage(
                    status=404, url=str(response.url), html="", error="not_found", attempts=attempts
                )

            if 400 <= status < 500:
                return FetchPage(
                    status=status,
                    url=str(response.url),
                    html="",
                    error="http_%d" % status,
                    attempts=attempts,
                )

            # Unexpected status (1xx / non-200 2xx / unhandled 3xx): never treat
            # it as a successful preview page.
            return FetchPage(
                status=status,
                url=str(response.url),
                html="",
                error="http_%d" % status,
                attempts=attempts,
            )

        return FetchPage(
            status=last_status,
            url=url,
            html="",
            error=last_error,
            retry_after=last_retry_after,
            attempts=attempts,
        )

    def _classify_redirect(self, response) -> str:
        """Map an unfollowed redirect target to a short crawler error code."""
        location = str(response.headers.get("location") or "").strip()
        if not location:
            return "invalid_redirect"
        try:
            target = urljoin(str(response.url), location)
            parts = urlsplit(target)
        except ValueError:
            return "invalid_redirect"
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        if scheme not in ("http", "https") or not host:
            # about:blank and other non-HTTP redirects must never count as success.
            return "invalid_redirect"
        path = parts.path or "/"
        if host in _TG_HOSTS:
            if path.startswith("/s/"):
                # Redirect within the preview namespace is unexpected/looping.
                return "invalid_redirect"
            if path.startswith("/joinchat") or path.startswith("/+"):
                return "private"
            segment = path.strip("/").split("/")[0]
            if segment:
                # Public t.me/<username> page: the /s/ preview is not available
                # for anonymous visitors (private channel or restricted content).
                return "private"
            return "not_found"
        if host == "telegram.org" or host.endswith(".telegram.org"):
            # Telegram sends unknown channels to its homepage.
            return "not_found"
        return "invalid_redirect"


__all__ = ["TelegramPreviewClient", "USER_AGENTS"]
