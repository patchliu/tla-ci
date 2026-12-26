"""Operator commands for the owner of the local database. No HTTP session needed."""

import getpass
import os
import sys

from . import auth, storage


def register(parser):
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("list")
    for operation in ("add", "reset", "enable", "disable", "delete"):
        sub = commands.add_parser(operation)
        sub.add_argument("name")
        if operation == "add":
            sub.add_argument("--admin", action="store_true")
        if operation in ("add", "reset"):
            sub.add_argument(
                "--password-stdin", action="store_true", help="Read one temporary password from stdin"
            )


def read_password(args):
    if args.password_stdin:
        if sys.stdin.isatty():
            raise ValueError("Pipe the password or use the hidden prompt")
        return sys.stdin.readline().rstrip("\r\n")
    password = getpass.getpass("临时密码: ")
    if password != getpass.getpass("再次输入: "):
        raise ValueError("密码不一致")
    return password


def run(args):
    if args.op == "list":
        for row in auth.accounts():
            print(
                row["name"],
                "admin" if row["admin"] else "user",
                "active" if row["active"] else "disabled",
                "temporary" if row["temporary"] else "ready",
                sep="\t",
            )
        return
    name = auth.validate_name(args.name)
    data = dict(op=args.op, name=name, admin=getattr(args, "admin", False))
    encoded = auth.password_hash(read_password(args)) if args.op in ("add", "reset") else None
    with storage.db(True) as con:
        if args.op == "add":
            if (
                not data["admin"]
                and not con.execute("SELECT 1 FROM accounts WHERE active=1 AND admin=1").fetchone()
            ):
                raise ValueError("Create an administrator first with --admin")
        else:
            row = con.execute("SELECT id FROM accounts WHERE name=?", (name,)).fetchone()
            if not row:
                raise ValueError("账号不存在")
            data["id"] = row[0]
        target = auth.update_account(con, data, encoded)
        auth.audit(f"uid:{os.getuid()}", "操作", "local " + args.op, target, client="local", con=con)
    print(args.op, target)
