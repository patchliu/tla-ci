"""Web UI and authenticated JSON API. Listen on loopback behind an optional TLS proxy."""

import fcntl
import json
import os
import re
import shutil
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import auth, machines
from . import storage as store
from .config import ROOT, config
from .diagnostics import changes


def relay_online():
    with (store.ROOT / "state/relay.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def log_tail(run_id):
    try:
        with (store.folder(run_id) / "run.log").open("rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 8000))
            return f.read(8000).decode(errors="replace")
    except FileNotFoundError:
        return ""


WEB = ROOT / "web/dist"


def serve(web):
    if not (WEB / "index.html").is_file():
        raise ValueError("Build the UI first: npm --prefix web run build")
    with ThreadingHTTPServer(("127.0.0.1", web["port"]), Handler) as server:
        server.web = web
        server.serve_forever()


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def address_string(self):
        return "local"

    def send(self, data, mime="application/json", status=200):
        if mime == "application/json":
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        port = self.server.web["port"]
        return self.secure() or self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def secure(self):
        return self.headers.get("Host") in self.server.web["https_hosts"]

    def cookie_name(self):
        return "__Host-tla_session" if self.secure() else "tla_session"

    def session_cookie(self, token, life):
        secure = "; Secure" if self.secure() else ""
        return f"{self.cookie_name()}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={life}{secure}"

    def log_message(self, *args):
        # Never copy request lines, credentials or query strings to systemd logs.
        pass

    def session(self):
        self.client = "网页"
        self.token = ""
        if self.headers.get("Authorization"):
            self.client = "脚本"
            self.token = self.headers["Authorization"].removeprefix("Bearer ")
        else:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except CookieError:
                pass
            if self.cookie_name() in cookie:
                self.token = cookie[self.cookie_name()].value
        self.actor, self.target, self.action = "访客", "", ""
        self.kind = "操作" if self.command == "POST" else "访问"

    def send_response(self, code, message=None):
        if getattr(self, "action", ""):
            auth.audit(self.actor, self.kind, self.action, self.target, code, self.client)
        super().send_response(code, message)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        if hasattr(self, "cookie"):
            self.send_header("Set-Cookie", self.cookie)

    def signed_in(self, credentials):
        token, life = credentials
        if self.client == "脚本":
            return self.send({"token": token, "expires_in": life})
        self.cookie = self.session_cookie(token, life)
        self.send({"ok": True})

    def authenticated(self, admin=False, temporary=False):
        user = auth.identity(self.token, self.client)
        if user:
            self.actor = user["name"]
        if not user:
            raise auth.Denied()
        if user["temporary"] and not temporary:
            raise auth.Denied("请先更改初始密码", 403)
        if admin and (not user["admin"] or self.client != "网页"):
            raise auth.Denied("仅管理员可用", 403)
        return user

    def do_POST(self):
        self.session()
        host = self.headers.get("Host", "")
        origin = ("https://" if self.secure() else "http://") + host
        self.action = {
            "/api/login": "登录",
            "/api/logout": "退出",
            "/api/password": "修改密码",
            "/api/run": "提交任务",
            "/api/schedule": "定时设置",
            "/api/admin/users": "账号管理",
            "/api/admin/limits": "并发设置",
        }.get(self.path, "未知操作")
        if (
            not self.valid_host()
            or self.headers.get("X-TLA-CI") != "1"
            or self.headers.get("Origin", origin) != origin
        ):
            return self.send({"error": "请求来源不受信任"}, status=403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 8192:
                raise ValueError("无效请求长度")
            data = json.loads(self.rfile.read(size)) if size else {}
            if not isinstance(data, dict):
                raise ValueError("无效请求")
            if self.path == "/api/login":
                self.actor = auth.validate_name(data.get("name"))
                if self.headers.get("X-TLA-Client") == "cli" and not self.headers.get("Origin"):
                    self.client = "脚本"
                else:
                    self.client = "网页"
                return self.signed_in(auth.login(self.actor, data.get("password"), self.client))
            self.authenticated(
                admin=self.path.startswith("/api/admin/") or self.path == "/api/schedule",
                temporary=self.path in ("/api/password", "/api/logout"),
            )
            if self.path == "/api/logout":
                auth.logout(self.token)
                self.cookie = self.session_cookie("", 0)
                return self.send({"ok": True})
            if self.path == "/api/password":
                return self.signed_in(
                    auth.change_password(self.token, self.client, data.get("old"), data.get("new"))
                )
            if self.path == "/api/admin/users":
                self.action = {
                    "add": "添加账号",
                    "reset": "重置密码",
                    "delete": "删除账号",
                    "enable": "启用账号",
                    "disable": "停用账号",
                }.get(data.get("op"), "账号管理")
                self.target = auth.manage(self.token, data)
                return self.send({"ok": True})
            if self.path == "/api/admin/limits":
                self.target = auth.configure_limits(self.token, data)
                return self.send({"ok": True})
            if self.path == "/api/schedule":
                names = None
                if data["daily"] is not None:
                    names = [s["name"] for s in store.selected(config(), data.get("suites"))]
                result = store.daily(data["daily"], names)
                self.target = result + " · " + ", ".join(names) if result else "关闭定时"
                return self.send({"daily": result})
            if self.path != "/api/run":
                return self.send({"error": "找不到接口"}, status=404)
            trigger = "cli" if self.client == "脚本" else "web"
            task = store.enqueue(trigger, config(), data, actor=self.actor)
            self.action = "复测" if task.get("build_id") else "出包并回归" if task["test"] else "仅出包"
            self.target = task["id"] + (" · " + ", ".join(store.suite_key(task)) if task["test"] else "")
            self.send({"id": task["id"]}, status=202)
        except auth.Denied as exc:
            self.send({"error": str(exc)}, status=exc.code)
        except (KeyError, TypeError, UnicodeError, json.JSONDecodeError):
            self.send({"error": "请求格式无效"}, status=400)
        except ValueError as exc:
            self.send({"error": str(exc)}, status=400)

    def download(self, run):
        if "artifact" not in run:
            return self.send_error(404)
        origin = run.get("build_id", run["id"])
        with store.db() as con:
            row = con.execute(
                "SELECT filename,size,sha256 FROM artifacts WHERE build_id=?", (origin,)
            ).fetchone()
        if not row or not re.fullmatch(store.WHEEL, row[0]):
            return self.send_error(404)
        name, size, digest = row
        path = store.folder(origin) / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size != size:
            return self.send_error(410)
        with path.open("rb") as f:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(size))
            self.send_header("X-Checksum-SHA256", digest)
            self.end_headers()
            if self.command != "HEAD":
                shutil.copyfileobj(f, self.wfile, 1024 * 1024)

    def do_HEAD(self):
        if not self.path.endswith("/wheel"):
            return self.send_error(405)
        self.do_GET()

    def do_GET(self):
        self.session()
        if not self.valid_host():
            return self.send_error(403)
        path = urlsplit(self.path).path
        if re.fullmatch(r"/assets/[A-Za-z0-9_-]+\.(js|css)", path):
            asset = WEB / path[1:]
            if not asset.is_file():
                return self.send_error(404)
            return self.send(asset.read_bytes(), "text/css" if path.endswith(".css") else "text/javascript")
        self.action = {
            "/": "回归中心",
            "/account": "账号页面",
            "/admin": "管理页面",
            "/api/runs": "任务列表",
            "/api/admin": "管理数据",
        }.get(path, "")
        match = re.fullmatch(rf"/api/({store.ID})/(detail|log|wheel|tail)", path)
        if match:
            self.action = {
                "tail": "回归详情",
                "detail": "回归详情",
                "log": "查看日志",
                "wheel": "下载制品",
            }[match[2]]
            self.target = match[1]
        try:
            if path in ("/", "/account", "/admin"):
                user = auth.identity(self.token, self.client)
                if user:
                    self.actor = user["name"]
                if path == "/account" or not user or user["temporary"]:
                    self.action = "账号页面" if user else "登录页面"
                elif path == "/admin":
                    self.authenticated(admin=True)
                return self.send((WEB / "index.html").read_bytes(), "text/html")
            if path == "/api/me":
                return self.send({"user": auth.identity(self.token, self.client)})
            user = self.authenticated(admin=path.startswith("/api/admin"))
            if path == "/api/admin":
                args = parse_qs(urlsplit(self.path).query, max_num_fields=4)
                filters = {k: vals[0] for k, vals in args.items()}
                events = auth.events(
                    filters.get("kind", ""), filters.get("actor", ""), int(filters.get("before", 0))
                )
                return self.send(
                    dict(
                        user=user, users=auth.accounts(), limits=store.limits(), caps=store.LIMITS, **events
                    )
                )
        except auth.Denied as exc:
            return self.send({"error": str(exc)}, status=exc.code)
        except ValueError:
            return self.send({"error": "无效筛选条件"}, status=400)
        if path == "/api/runs":
            cfg = config()
            runs = store.history()
            return self.send(
                dict(
                    runs=runs,
                    machines=machines.latest(),
                    relay=relay_online(),
                    tails={r["id"]: log_tail(r["id"]) for r in runs if r["status"] == "running"},
                    daily=store.daily(),
                    limits=store.limits(),
                    user=user,
                    suites=[s["name"] for s in cfg["suites"]],
                    catalog=[
                        {
                            k: s[k]
                            for k in (
                                "name",
                                "label",
                                "group",
                                "description",
                                "type",
                                "path",
                                "targets",
                                "keyword",
                                "markers",
                            )
                            if k in s
                        }
                        for s in cfg["suites"]
                    ],
                    defaults=[s["name"] for s in store.selected(cfg)],
                    daily_suites=store.daily_selection(),
                    builder=cfg["build"]["host"],
                    runner=cfg["runner"]["host"],
                    mode=cfg["runner"]["mode"],
                    branches={k: cfg["build"][k]["branch"] for k in ("ir", "ta")},
                )
            )
        if not match:
            return self.send_error(404)
        try:
            run = store.get(match[1])
        except ValueError:
            return self.send_error(404)
        if match[2] == "wheel":
            return self.download(run)
        log = store.folder(match[1]) / "run.log"
        if match[2] == "log":
            if not log.exists():
                return self.send(b"", "text/plain")
            with log.open("rb") as stream:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                return shutil.copyfileobj(stream, self.wfile)
        tail = log_tail(match[1])
        if match[2] == "tail":
            return self.send({"tail": tail})
        previous = store.records(run["baseline"]) if run["baseline"] else []
        self.send(dict(run=run, cases=changes(store.records(match[1]), previous), tail=tail))
