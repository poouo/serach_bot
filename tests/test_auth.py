"""Authentication, password hashing and CSRF helpers."""

from __future__ import annotations

from app.config import Settings
from tests.conftest import TEST_DATABASE_URL
from app.utils import hash_api_token, hash_password, new_api_token, verify_password
from app.web.auth import AuthService


def _settings(tmp_path) -> Settings:
    return Settings(
        app_name="TG Search Test",
        data_dir=tmp_path,
        secret_key="test-secret",
        admin_username="admin",
        admin_password="super-secret-password",
        bot_enabled=False,
        database_url=TEST_DATABASE_URL,
    )


def test_password_hash_roundtrip():
    stored = hash_password("hello-world-123")
    assert stored.startswith("scrypt$")
    assert verify_password("hello-world-123", stored) is True
    assert verify_password("wrong", stored) is False
    assert verify_password("hello-world-123", "garbage") is False


def test_bootstrap_creates_admin(tmp_path, repo):
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    auth = AuthService(settings, repo)
    assert auth.bootstrap() is None
    admin = repo.admins.get("admin")
    assert admin is not None
    assert verify_password("super-secret-password", admin["password_hash"])


def test_authenticate_and_lockout(tmp_path, repo):
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    auth = AuthService(settings, repo)
    auth.bootstrap()
    ok, message = auth.authenticate("admin", "super-secret-password", "127.0.0.1")
    assert ok is True
    assert message == ""
    ok, _ = auth.authenticate("admin", "wrong", "10.0.0.1")
    assert ok is False
    for _ in range(10):
        auth.authenticate("admin", "wrong", "10.0.0.2")
    remaining = auth.login_locked("10.0.0.2")
    assert remaining > 0
    blocked, message = auth.authenticate("admin", "super-secret-password", "10.0.0.2")
    assert blocked is False
    assert "尝试次数过多" in message


def test_default_admin_password_and_database_change(tmp_path, repo):
    settings = _settings(tmp_path)
    settings.admin_password = ""
    settings.ensure_dirs()
    auth = AuthService(settings, repo)
    auth.bootstrap()
    admin = repo.admins.get("admin")
    assert admin is not None
    assert verify_password("123456789", admin["password_hash"])
    assert auth.authenticate("admin", "123456789", "127.0.0.1")[0] is True

    changed, _ = auth.change_password("admin", "123456789", "new-password-456")
    assert changed is True
    stored = repo.admins.get("admin")
    assert verify_password("new-password-456", stored["password_hash"])
    assert verify_password("123456789", stored["password_hash"]) is False
    assert auth.authenticate("admin", "123456789", "127.0.0.1")[0] is False
    assert auth.authenticate("admin", "new-password-456", "127.0.0.1")[0] is True


def test_change_password(tmp_path, repo):
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    auth = AuthService(settings, repo)
    auth.bootstrap()
    ok, message = auth.change_password("admin", "super-secret-password", "new-password-456")
    assert ok is True
    assert "密码已更新" in message
    ok, _ = auth.change_password("admin", "new-password-456", "short")
    assert ok is False
    ok, _ = auth.change_password("admin", "bad-current", "new-password-789")
    assert ok is False
    assert auth.authenticate("admin", "new-password-456", "1.2.3.4")[0] is True


def test_api_tokens():
    token = new_api_token()
    assert token.startswith("tgs_")
    assert hash_api_token(token) != token
    assert len(hash_api_token(token)) == 64
