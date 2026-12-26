"""Entry point for CLI clients, operators and long-running services."""

import argparse
import fcntl
import os
import sys
import time
from pathlib import Path

import yaml

from . import accounts, auth, client, server, storage, worker
from .config import config, initialize, profile, targets


def parse_args():
    parser = argparse.ArgumentParser(prog="python -m tla_ci")
    parser.add_argument("--config", type=Path, help="Deployment YAML (or TLA_CI_CONFIG)")
    commands = parser.add_subparsers(dest="action", required=True)
    for action, help_text in [
        ("init", "Create a private deployment YAML without overwriting an existing file"),
        ("suites", "List enabled suites and their entry points"),
        ("check", "Validate the YAML without connecting to any host"),
        ("serve", "Run the HTTP server on loopback"),
        ("worker", "Run the build queue and scheduler"),
        ("agent", "Run device tests locally, via SSH, or from a bridge"),
        ("relay", "Internal queue protocol on the build host"),
        ("login", "Create a local CLI session"),
        ("logout", "Revoke the CLI session"),
        ("status", "Report the most recent job"),
    ]:
        commands.add_parser(action, help=help_text)
    commands.add_parser("doctor", help="Check the configured runtime dependencies").add_argument(
        "role", choices=["build", "runner"]
    )
    commands.add_parser("migrate", help="Import legacy run snapshots").add_argument("directory", type=Path)
    accounts.register(commands.add_parser("user", help="Manage accounts in the local database"))
    run = commands.add_parser("run", help="Submit a build or replay an existing wheel")
    run.add_argument("--ir-pr", type=int)
    run.add_argument("--ta-pr", type=int)
    run.add_argument("--build-only", action="store_true")
    run.add_argument("--build-id")
    run.add_argument("--suite", action="append")
    run.add_argument("--case-path")
    run.add_argument("--async-submit", action="store_true")
    return parser.parse_args()


def main():
    args = parse_args()
    os.umask(0o077)
    if args.config:
        os.environ["TLA_CI_CONFIG"] = str(args.config.expanduser().resolve())
    if args.action == "init":
        print(initialize())
        return
    cfg = config()
    if args.action == "suites":
        from .storage import selected

        defaults = selected(cfg)
        for suite in cfg["suites"]:
            flag = "*" if suite in defaults else " "
            print(f"{flag} {suite['name']} [{suite.get('type', 'pytest')}] {suite.get('label', '')}")
            for target in targets(suite):
                print(f"    {target}")
            for key in ("markers", "keyword"):
                if suite.get(key):
                    print(f"    {key} = {suite[key]}")
        return
    if args.action == "check":
        print(f"{profile()} OK ({len(cfg['suites'])} suites, {cfg['runner']['mode']})")
        return
    if args.action in ("login", "logout", "run", "status"):
        return client.client(args)
    if args.action == "doctor":
        from .doctor import check

        return check(cfg, args.role)
    if args.action == "agent":
        from .agent import agent

        return agent(cfg)
    os.environ["TZ"] = "Asia/Shanghai"
    time.tzset()
    storage.ROOT = Path(cfg["data_dir"]).expanduser().resolve()
    storage.init()
    if args.action in ("user", "serve"):
        auth.init()
    if args.action == "user":
        return accounts.run(args)
    with (storage.ROOT / "state" / (args.action + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "serve":
            server.serve(cfg["web"])
        elif args.action == "worker":
            worker.workers()
        elif args.action == "relay":
            from .relay import relay

            relay()
        elif args.action == "migrate":
            storage.migrate(args.directory, cfg)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, yaml.YAMLError) as error:
        sys.exit(str(error))
