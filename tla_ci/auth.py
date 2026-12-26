"""Account and audit storage for the local deployment."""

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time

from . import storage as store

USERNAME = r"[a-zA-Z0-9][a-zA-Z0-9._-]{1,39}"
HASH_SLOTS = threading.BoundedSemaphore(2)
WEB_LIFE = 12 * 3600
CLI_LIFE = 30 * 86400


class Denied(Exception):
    def __init__(self, message="请先登录", code=401):
        self.code = code
        super().__init__(message)


def init():
    with store.db(True) as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS accounts(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password TEXT NOT NULL, admin INTEGER NOT NULL, active INTEGER DEFAULT 1,
            temporary INTEGER DEFAULT 1, created INTEGER NOT NULL, last_login INTEGER);
        CREATE TABLE IF NOT EXISTS sessions(
            digest TEXT PRIMARY KEY, account INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            expires INTEGER NOT NULL, client TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS by_account ON sessions(account);
        CREATE TABLE IF NOT EXISTS audit(
            id INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT NOT NULL, kind TEXT NOT NULL,
            action TEXT NOT NULL, target TEXT NOT NULL, status INTEGER NOT NULL, client TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS audit_recent ON audit(actor,action,at);
        CREATE INDEX IF NOT EXISTS audit_kind ON audit(kind,id);
        """)


def audit(actor, kind, action, target="", status=200, client="网页", con=None):
    if con is None:
        with store.db(True) as db:
            return audit(actor, kind, action, target, status, client, db)
    now = int(time.time())
    if kind == "访问" and action in ("任务列表", "回归详情", "管理数据"):
        # Coalesce dashboard polls without losing individual user operations.
        if con.execute(
            """SELECT 1 FROM audit WHERE actor=? AND action=? AND target=?
                          AND client=? AND status=? AND at>? LIMIT 1""",
            (actor, action, target, client, status, now - 300),
        ).fetchone():
            return
    con.execute(
        "INSERT INTO audit(at,actor,kind,action,target,status,client) VALUES(?,?,?,?,?,?,?)",
        (now, actor, kind, action, target[:300], status, client),
    )


def events(kind, actor, before):
    if kind not in ("", "操作", "访问") or len(actor) > 40 or not 0 <= before < 2**63:
        raise ValueError("无效筛选条件")
    with store.db() as con:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            """SELECT * FROM audit WHERE (?='' OR kind=?) AND (?='' OR actor=? COLLATE NOCASE)
                              AND (?=0 OR id<?) ORDER BY id DESC LIMIT 51""",
            (kind, kind, actor, actor, before, before),
        ).fetchall()
    return dict(events=[dict(r) for r in rows[:50]], more=len(rows) > 50)


def password_hash(password, salt=None):
    if not isinstance(password, str) or not 6 <= len(password) <= 256 or not password.strip():
        raise ValueError("密码需要 6 至 256 个字符")
    salt = salt or secrets.token_hex(16)
    with HASH_SLOTS:
        key = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt),
            n=131072,
            r=8,
            p=1,
            maxmem=256 * 1024 * 1024,
            dklen=32,
        )
    return salt + "$" + key.hex()


def verify(password, stored):
    try:
        candidate = password_hash(password, stored.split("$")[0] if stored else None)
    except ValueError:
        return False
    return bool(stored) and hmac.compare_digest(candidate, stored)


def validate_name(name):
    if not isinstance(name, str) or not re.fullmatch(USERNAME, name):
        raise ValueError("用户名为 2 至 40 位字母、数字、点、下划线或短横线，首位为字母或数字")
    return name


def add(con, name, password, admin):
    validate_name(name)
    if type(admin) is not bool:
        raise ValueError("无效角色")
    try:
        con.execute(
            "INSERT INTO accounts(name,password,admin,created) VALUES(?,?,?,?)",
            (name, password, admin, int(time.time())),
        )
    except sqlite3.IntegrityError:
        raise ValueError("用户名已存在") from None


def bootstrap():
    password = secrets.token_urlsafe(20)
    encoded = password_hash(password)
    with store.db(True) as con:
        if con.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
            raise ValueError("已有账号，不能重复初始化")
        add(con, "admin", encoded, True)
        audit("系统", "操作", "初始化管理员", "admin", client="local", con=con)
    return password


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def issue(con, user_id, client, temporary):
    token = secrets.token_urlsafe(32)
    life = 900 if temporary else CLI_LIFE if client == "脚本" else WEB_LIFE
    now = int(time.time())
    con.execute("DELETE FROM sessions WHERE expires<=?", (now,))
    con.execute("INSERT INTO sessions VALUES(?,?,?,?)", (digest(token), user_id, now + life, client))
    return token, life


def login(name, password, client):
    # Keep errors identical for unknown users, disabled accounts and bad passwords.
    name = validate_name(name)
    with store.db() as con:
        attempts = con.execute(
            """SELECT count(*) FROM audit WHERE actor=? COLLATE NOCASE
                                 AND action='登录' AND status=401 AND at>?""",
            (name, time.time() - 300),
        ).fetchone()[0]
        if attempts >= 6:
            raise Denied("尝试次数过多，请 5 分钟后重试", 429)
        row = con.execute("SELECT id,password FROM accounts WHERE name=? AND active=1", (name,)).fetchone()
    if not verify(password, row[1] if row else None):
        raise Denied("用户名或密码错误")
    with store.db(True) as con:
        current = con.execute(
            "SELECT temporary FROM accounts WHERE id=? AND active=1 AND password=?", row
        ).fetchone()
        if not current:
            raise Denied("用户名或密码错误")
        if current[0] and client == "脚本":
            raise Denied("请先在网页更改初始密码", 403)
        con.execute("UPDATE accounts SET last_login=? WHERE id=?", (int(time.time()), row[0]))
        return issue(con, row[0], client, current[0])


def identity(token, client, con=None):
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    if con is None:
        with store.db() as db:
            return identity(token, client, db)
    row = con.execute(
        """SELECT id,name,admin,temporary FROM sessions JOIN accounts ON account=id
                         WHERE digest=? AND expires>? AND active=1 AND client=?""",
        (digest(token), time.time(), client),
    ).fetchone()
    return dict(id=row[0], name=row[1], admin=bool(row[2]), temporary=bool(row[3])) if row else None


def require(token, client, admin=False, temporary=False, con=None):
    user = identity(token, client, con)
    if not user:
        raise Denied()
    if not temporary and user["temporary"]:
        raise Denied("请先更改初始密码", 403)
    if admin and (not user["admin"] or client != "网页"):
        raise Denied("仅管理员可用", 403)
    return user


def logout(token):
    with store.db(True) as con:
        con.execute("DELETE FROM sessions WHERE digest=?", (digest(token),))


def change_password(token, client, old, new):
    with store.db() as con:
        user = require(token, client, temporary=True, con=con)
        (stored,) = con.execute("SELECT password FROM accounts WHERE id=?", (user["id"],)).fetchone()
    if not verify(old, stored):
        raise Denied("当前密码不正确", 403)
    if old == new:
        raise ValueError("请设置不同的新密码")
    encoded = password_hash(new)
    with store.db(True) as con:
        require(token, client, temporary=True, con=con)
        con.execute("UPDATE accounts SET password=?,temporary=0 WHERE id=?", (encoded, user["id"]))
        con.execute("DELETE FROM sessions WHERE account=?", (user["id"],))
        return issue(con, user["id"], client, False)


def accounts():
    with store.db() as con:
        con.row_factory = sqlite3.Row
        return [
            dict(r)
            for r in con.execute("""SELECT id,name,admin,active,temporary,created,last_login
                                               FROM accounts ORDER BY admin DESC,id""")
        ]


def manage(token, data):
    op = data.get("op")
    if op not in ("add", "reset", "enable", "disable", "delete"):
        raise ValueError("无效账号操作")
    encoded = password_hash(data.get("password")) if op in ("add", "reset") else None
    with store.db(True) as con:
        admin = require(token, "网页", admin=True, con=con)
        return update_account(con, data, encoded, admin["id"])


def update_account(con, data, encoded, actor_id=None):
    """Apply an authorized change in the caller's write transaction."""
    op = data["op"]
    if op == "add":
        name = data["name"]
        add(con, name, encoded, data.get("admin", False))
        return name + (" · 管理员" if data.get("admin") else " · 普通用户")
    uid = data.get("id")
    if type(uid) is not int or not 0 < uid < 2**63:
        raise ValueError("无效账号")
    if uid == actor_id:
        raise ValueError("不能对当前管理员执行此操作")
    row = con.execute("SELECT name FROM accounts WHERE id=?", (uid,)).fetchone()
    if not row:
        raise ValueError("账号不存在")
    if (
        op in ("delete", "disable")
        and con.execute("SELECT 1 FROM accounts WHERE admin=1 AND active=1 AND id!=?", (uid,)).fetchone()
        is None
    ):
        raise ValueError("保留至少一个启用的管理员")
    if op == "delete":
        con.execute("DELETE FROM accounts WHERE id=?", (uid,))
    elif op == "reset":
        con.execute("UPDATE accounts SET password=?,temporary=1 WHERE id=?", (encoded, uid))
    elif op in ("enable", "disable"):
        con.execute("UPDATE accounts SET active=? WHERE id=?", (op == "enable", uid))
    else:
        raise ValueError("无效账号操作")
    con.execute("DELETE FROM sessions WHERE account=?", (uid,))
    return row[0]


def configure_limits(token, data):
    if set(data) != set(store.LIMITS) or any(
        type(data[k]) is not int or not 0 <= data[k] <= cap for k, cap in store.LIMITS.items()
    ):
        raise ValueError("出包范围为 0–3，回归范围为 0–1")
    with store.db(True) as con:
        require(token, "网页", admin=True, con=con)
        prior = store.limits(con)
        con.execute("INSERT OR REPLACE INTO settings VALUES('limits',?)", (json.dumps(data),))
    return f"出包 {prior['build']} → {data['build']}，回归 {prior['ci']} → {data['ci']}"
