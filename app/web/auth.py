"""Admin authentication, sessions, CSRF and API token checks."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from typing import Any

from fastapi import HTTPException, Request

from ..utils import constant_time_equals, csrf_token, hash_password, new_api_token, hash_api_token, verify_password

logger = logging.getLogger("tgsearch.auth")

LOGIN_WINDOW_SECONDS = 900
LOGIN_MAX_ATTEMPTS = 10
MIN_PASSWORD_LENGTH = 8

ONBOARD_MSG = (
    "首次启动已生成管理员密码，保存在 %s，或查看容器日志。登录后请立即在「账户」页修改密码。"
)


class AuthService:
    def __init__(self, settings, repo) -> None:
        self.settings = settings
        self.repo = repo
        self._attempts: dict[str, list[float]] = {}
        self._attempts_lock = threading.Lock()

    # ---------------------------------------------------------- bootstrap

    def bootstrap(self) -> str | None:
        """Create the first admin account. Returns the generated password if any."""
        admin = self.repo.admins.get(self.settings.admin_username)
        if admin is not None:
            return None
        password = self.settings.admin_password or secrets.token_urlsafe(12)
        self.repo.admins.ensure(self.settings.admin_username, hash_password(password))
        generated = None if self.settings.admin_password else password
        if generated:
            try:
                path = self.settings.initial_password_file
                path.write_text(generated + "\n", encoding="utf-8")
                try:
                    path.chmod(0o600)
                except OSError:
                    pass
            except OSError:
                logger.warning("Could not write initial admin password file")
            logger.warning(ONBOARD_MSG, self.settings.initial_password_file)
            logger.warning("Initial admin username: %s", self.settings.admin_username)
            logger.warning("Initial admin password: %s", generated)
        return generated

    # ------------------------------------------------------------- login

    def _attempts_for(self, ip: str) -> list[float]:
        now = time.time()
        with self._attempts_lock:
            attempts = [stamp for stamp in self._attempts.get(ip, []) if now - stamp < LOGIN_WINDOW_SECONDS]
            self._attempts[ip] = attempts
            return attempts

    def _record_failure(self, ip: str) -> None:
        with self._attempts_lock:
            self._attempts.setdefault(ip, []).append(time.time())

    def _clear_failures(self, ip: str) -> None:
        with self._attempts_lock:
            self._attempts.pop(ip, None)

    def client_ip(self, request: Request) -> str:
        if self.settings.trust_proxy_headers:
            forwarded = request.headers.get("x-forwarded-for", "")
            if forwarded:
                return forwarded.split(",")[0].strip()
            real_ip = request.headers.get("x-real-ip")
            if real_ip:
                return real_ip.strip()
        return request.client.host if request.client else "unknown"

    def login_locked(self, ip: str) -> int:
        attempts = self._attempts_for(ip)
        if len(attempts) >= LOGIN_MAX_ATTEMPTS:
            oldest = min(attempts)
            return max(0, int(LOGIN_WINDOW_SECONDS - (time.time() - oldest)))
        return 0

    def authenticate(self, username: str, password: str, ip: str) -> tuple[bool, str]:
        remaining = self.login_locked(ip)
        if remaining:
            return False, "尝试次数过多，请 %s 秒后再试" % remaining
        admin = self.repo.admins.get((username or "").strip())
        if admin is None or not verify_password(password or "", admin["password_hash"]):
            self._record_failure(ip)
            return False, "用户名或密码错误"
        self._clear_failures(ip)
        self.repo.admins.touch_login(admin["username"])
        return True, ""

    def create_session(self, request: Request, username: str) -> None:
        request.session.clear()
        request.session["admin"] = username
        request.session["csrf"] = csrf_token()
        request.session["issued_at"] = int(time.time())

    def session_admin(self, request: Request) -> str | None:
        username = request.session.get("admin")
        if not username:
            return None
        admin = self.repo.admins.get(username)
        if admin is None:
            request.session.clear()
            return None
        return admin["username"]

    def logout(self, request: Request) -> None:
        request.session.clear()

    def ensure_csrf(self, request: Request) -> str:
        token = request.session.get("csrf")
        if not token:
            token = csrf_token()
            request.session["csrf"] = token
        return token

    def verify_csrf(self, request: Request, provided: str | None) -> bool:
        expected = request.session.get("csrf") or ""
        return bool(expected and provided and constant_time_equals(expected, provided))

    def change_password(self, username: str, current: str, new: str) -> tuple[bool, str]:
        admin = self.repo.admins.get(username)
        if admin is None:
            return False, "账户不存在"
        if not verify_password(current or "", admin["password_hash"]):
            return False, "当前密码不正确"
        if len(new or "") < MIN_PASSWORD_LENGTH:
            return False, "新密码至少需要 %s 位" % MIN_PASSWORD_LENGTH
        self.repo.admins.set_password(admin["username"], hash_password(new))
        return True, "密码已更新"

    # --------------------------------------------------------- API tokens

    @staticmethod
    def issue_api_token(name: str) -> str:
        return new_api_token()

    def verify_api_token(self, raw: str) -> dict[str, Any] | None:
        if not raw:
            return None
        return self.repo.api_tokens.verify(hash_api_token(raw))

    def api_token_from_request(self, request: Request) -> str:
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            return auth_header[7:].strip()
        api_key = request.headers.get("x-api-key")
        if api_key:
            return api_key.strip()
        return request.query_params.get("token", "").strip()


def require_admin_api(request: Request) -> str:
    state = request.app.state.ctx
    username = state.auth.session_admin(request)
    if not username:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return username


def require_csrf(request: Request) -> None:
    state = request.app.state.ctx
    provided = request.headers.get("x-csrf-token") or request.query_params.get("csrf")
    if not state.auth.verify_csrf(request, provided):
        raise HTTPException(status_code=403, detail="CSRF 校验失败，请刷新页面后重试")


def require_public_token(request: Request) -> dict[str, Any]:
    state = request.app.state.ctx
    raw = state.auth.api_token_from_request(request)
    token_row = state.auth.verify_api_token(raw)
    if token_row is None:
        raise HTTPException(status_code=401, detail="无效的 API Token")
    return token_row
