#!/usr/bin/env python
"""Reset (or create) an admin password.

Usage:
    python scripts/reset_password.py --username admin --password new-password
    python scripts/reset_password.py --random
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import load_settings
from app.db import Database
from app.repositories import Repo
from app.utils import hash_password


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset TG Search admin password")
    parser.add_argument("--username", default="", help="admin username (default from ADMIN_USERNAME)")
    parser.add_argument("--password", default="", help="new password")
    parser.add_argument("--random", action="store_true", help="generate a random password")
    args = parser.parse_args()

    settings = load_settings()
    username = (args.username or settings.admin_username).strip()
    password = args.password
    if args.random or not password:
        password = secrets.token_urlsafe(12)
    if len(password) < 8:
        print("password must be at least 8 characters")
        return 2

    db = Database(settings.database_dsn, min_size=1, max_size=4)
    db.init()
    repo = Repo(db)
    admin = repo.admins.get(username)
    if admin:
        repo.admins.set_password(admin["username"], hash_password(password))
        action = "updated"
    else:
        repo.admins.ensure(username, hash_password(password))
        action = "created"
    db.close()
    print("Admin %s %s" % (username, action))
    print("New password: %s" % password)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
