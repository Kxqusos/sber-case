"""Operator-only account provisioning. No public registration or password in argv."""

import argparse
import getpass
import sys
from pathlib import Path

from sqlalchemy import text

from app import auth
from app.db import engine
from app.http import USER


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("set")
    create.add_argument("username")
    create.add_argument("--name", required=True)
    commands.add_parser("disable").add_argument("username")
    commands.add_parser("bootstrap")
    commands.add_parser("check")
    args = parser.parse_args()
    if auth.mode != "password":
        parser.error("Нужен режим AUTH_MODE=password.")
    try:
        with engine.begin() as db:
            if args.action == "bootstrap":
                if not db.scalar(text("SELECT EXISTS(SELECT FROM accounts)")):
                    encoded = Path("/run/secrets/auth-initial").read_text().strip()
                    auth._save_account(db, "demo", encoded, USER["display_name"], initial=True)
            elif args.action == "check":
                if not db.scalar(text("SELECT EXISTS(SELECT FROM accounts WHERE active)")):
                    parser.error("Нет активных пользователей.")
            elif args.action == "disable":
                auth.disable(db, args.username)
            else:
                password = (
                    getpass.getpass("Пароль: ")
                    if sys.stdin.isatty()
                    else sys.stdin.readline().rstrip("\r\n")
                )
                auth.set_password(db, args.username, password, args.name)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
