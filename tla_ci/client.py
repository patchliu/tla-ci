"""Command-line client. Each deployment profile has its own session."""

import getpass
import json
import os
import sys
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from .config import config, profile


def client(args):
    base = f"http://127.0.0.1:{config()['web']['port']}/api/"
    session = profile().with_name(profile().name + ".session")
    http = build_opener(ProxyHandler({}))

    def request(path, data=None):
        headers = {"X-TLA-CI": "1", "X-TLA-Client": "cli"}
        if path != "login":
            token = os.environ.get("TLA_CI_TOKEN")
            if not token and session.is_file():
                token = session.read_text().strip()
            if not token:
                sys.exit("请先执行 python -m tla_ci login")
            headers["Authorization"] = "Bearer " + token
        body = None if data is None else json.dumps(data).encode()
        try:
            with http.open(Request(base + path, body, headers), timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code == 401 and path != "login":
                sys.exit("登录已失效，请执行 python -m tla_ci login")
            sys.exit(json.load(exc).get("error", "请求失败"))

    if args.action == "login":
        os.umask(0o077)
        data = request("login", dict(name=input("用户名 ").strip(), password=getpass.getpass("密码 ")))
        session.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(
            os.open(session, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w"
        ) as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(data["token"])
        print("脚本登录成功，有效期 30 天")
        return
    if args.action == "logout":
        request("logout", {})
        if not os.environ.get("TLA_CI_TOKEN"):
            session.unlink(missing_ok=True)
        return
    if args.action == "status":
        print(json.dumps(request("runs")["runs"][:1], ensure_ascii=False, indent=2))
        return
    body = dict(ir_pr=args.ir_pr, ta_pr=args.ta_pr, test=not args.build_only)
    if args.build_id is not None:
        if args.ir_pr is not None or args.ta_pr is not None or args.build_only:
            sys.exit("已有制品无需指定 PR")
        body = {"build_id": args.build_id}
    if args.case_path is not None:
        if not args.build_id:
            sys.exit("单文件复测需指定 --build-id")
        body["case_path"] = args.case_path
    if args.suite:
        if args.build_only:
            sys.exit("--suite 不能与 --build-only 同时指定")
        body["suites"] = args.suite
    job = request("run", body)["id"]
    print(job, flush=True)
    if args.async_submit:
        return
    while True:
        runs = request("runs")["runs"]
        status = next(r["status"] for r in runs if r["id"] == job)
        if status not in ("queued", "running"):
            print(status)
            sys.exit({"passed": 0, "built": 0, "failed": 1, "error": 2}[status])
        time.sleep(5)
