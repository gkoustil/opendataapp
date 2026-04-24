from __future__ import annotations

import argparse
import getpass
import sys

from .db import create_app_user, get_app_user_by_username, init_db
from .models import AppUser
from .security import hash_password


def _prompt_if_missing(value: str | None, prompt_text: str) -> str:
    if value and value.strip():
        return value.strip()
    return input(prompt_text).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a superadmin user.")
    parser.add_argument("--username", help="Superadmin username")
    parser.add_argument("--password", help="Superadmin password (optional; if not set, prompts securely)")
    args = parser.parse_args()

    init_db()

    username = _prompt_if_missing(args.username, "Username: ")
    password = args.password or getpass.getpass("Password: ")

    if not username:
        print("Username is required.", file=sys.stderr)
        return 1
    if not password or len(password) < 8:
        print("Password must be at least 8 characters.", file=sys.stderr)
        return 1

    if get_app_user_by_username(username):
        print(f"User '{username}' already exists.", file=sys.stderr)
        return 1

    user_id = create_app_user(
        AppUser(
            username=username,
            password_hash=hash_password(password),
            is_superadmin=True,
            is_active=True,
        )
    )
    print(f"Superadmin created successfully (id={user_id}, username={username}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
