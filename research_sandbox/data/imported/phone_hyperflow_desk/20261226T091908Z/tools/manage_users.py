#!/usr/bin/env python3
"""Interactive CLI to manage multi-user accounts & isolated PAPER wallets safely.

Passwords are read via `getpass.getpass()` (never passed on CLI args or hardcoded in git).
All created wallets are locked to PAPER mode (`live_enabled = 0`).

Examples:
  python3 hyperflow-desk/tools/manage_users.py init-family
  python3 hyperflow-desk/tools/manage_users.py add-user --username daughter --display "Daughter" --role member
  python3 hyperflow-desk/tools/manage_users.py list-users
  python3 hyperflow-desk/tools/manage_users.py reset-password --username admin
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.auth import AuthService  # noqa: E402


def _prompt_password(label: str) -> str:
    while True:
        p1 = getpass.getpass(f"{label} (min 8 chars): ")
        p2 = getpass.getpass("Confirm password: ")
        if p1 != p2:
            print("  Passwords do not match. Try again.")
            continue
        if len(p1) < 8:
            print("  Password must be at least 8 characters.")
            continue
        return p1


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage HyperFlow Desk users & isolated PAPER wallets.")
    parser.add_argument("--db", default=str(APP_DIR / "data" / "hyperflow.sqlite3"))
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-family", help="Interactively create admin (you) + 2 family members (PAPER only).")

    p_add = sub.add_parser("add-user")
    p_add.add_argument("--username", required=True)
    p_add.add_argument("--display", default="")
    p_add.add_argument("--role", choices=("admin", "member"), default="member")
    p_add.add_argument("--balance", type=float, default=1000.0)

    sub.add_parser("list-users")

    p_pw = sub.add_parser("reset-password")
    p_pw.add_argument("--username", required=True)

    p_act = sub.add_parser("set-active")
    p_act.add_argument("--user-id", type=int, required=True)
    p_act.add_argument("--active", choices=("1", "0"), required=True)

    p_w = sub.add_parser("create-wallet")
    p_w.add_argument("--user-id", type=int, required=True)
    p_w.add_argument("--name", required=True)
    p_w.add_argument("--balance", type=float, default=1000.0)

    args = parser.parse_args()
    auth = AuthService(args.db)
    try:
        if args.cmd == "init-family":
            print("=== HyperFlow Family Setup (PAPER ONLY — live_enabled=false) ===")
            for default_u, default_d, role in (
                ("admin", "Owner (Admin)", "admin"),
                ("daughter", "Daughter", "member"),
                ("son", "Son", "member"),
            ):
                u = input(f"Username for {role} [{default_u}]: ").strip() or default_u
                d = input(f"Display name [{default_d}]: ").strip() or default_d
                bal_s = input("Initial PAPER balance USDT [1000]: ").strip() or "1000"
                pw = _prompt_password(f"Password for {u}")
                created = auth.create_user(
                    username=u,
                    display_name=d,
                    password=pw,
                    role=role,
                    initial_wallet_usdt=float(bal_s),
                    actor="init-family",
                )
                print(f"  [OK] Created {created['username']} ({created['role']}) with isolated PAPER wallet.")
            return 0

        if args.cmd == "add-user":
            pw = _prompt_password(f"Password for {args.username}")
            u = auth.create_user(
                username=args.username,
                display_name=args.display or args.username,
                password=pw,
                role=args.role,
                initial_wallet_usdt=args.balance,
                actor="cli",
            )
            print(json.dumps(u, ensure_ascii=False, indent=2))
            return 0

        if args.cmd == "list-users":
            print(json.dumps(auth.list_users(), ensure_ascii=False, indent=2))
            return 0

        if args.cmd == "reset-password":
            pw = _prompt_password(f"New password for {args.username}")
            auth.reset_password(args.username, pw, actor="cli")
            print(f"[OK] Password reset and old sessions revoked for {args.username}.")
            return 0

        if args.cmd == "set-active":
            u = auth.set_user_active(args.user_id, args.active == "1", actor="cli")
            print(json.dumps(u, ensure_ascii=False, indent=2))
            return 0

        if args.cmd == "create-wallet":
            w = auth.create_paper_wallet(
                user_id=args.user_id,
                wallet_name=args.name,
                initial_balance_usdt=args.balance,
                actor="cli",
            )
            print(json.dumps(w, ensure_ascii=False, indent=2))
            return 0
    finally:
        auth.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
