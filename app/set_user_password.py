from __future__ import annotations

import argparse
import getpass
import sys

from .db import get_app_user_by_username, init_db, update_app_user_password
from .security import hash_password


def main() -> int:
    parser = argparse.ArgumentParser(description="Set or reset an existing user's password.")
    parser.add_argument("--username", required=True, help="Username to update")
    parser.add_argument("--password", help="New password (if omitted, prompts securely)")
    args = parser.parse_args()

    init_db()
    username = args.username.strip()
    user = get_app_user_by_username(username)
    if not user:
        print(f"User '{username}' not found.", file=sys.stderr)
        return 1

    password = args.password or getpass.getpass("New password: ")
    if not password or len(password) < 8:
        print("Password must be at least 8 characters.", file=sys.stderr)
        return 1

    ok = update_app_user_password(username, hash_password(password))
    if not ok:
        print("Password update failed.", file=sys.stderr)
        return 1

    print(f"Password updated successfully for '{username}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
