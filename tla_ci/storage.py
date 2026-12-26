"""The local database is the only job queue. One transaction reserves each slot."""

import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = None  # Initialized by the process entry point before opening the database.
ID = r"\d{8}-\d{6}-[0-9a-f]{4}"
WHEEL = r"[a-zA-Z0-9_.+!-]+\.whl"
LIMITS = {"build": 3, "ci": 1}


@contextmanager
def db(write=False):
    con = sqlite3.connect(ROOT / "state/ci.sqlite3", timeout=30)
    try:
        con.execute("PRAGMA foreign_keys=ON")
        if write:
            con.execute("BEGIN IMMEDIATE")
        yield con
        con.commit()
    finally:
        con.close()


def init():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    for directory in ("state", "runs"):
        (ROOT / directory).mkdir(mode=0o700, parents=True, exist_ok=True)
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS runs(
            id TEXT PRIMARY KEY, started REAL NOT NULL, queue TEXT NOT NULL,
            status TEXT NOT NULL, slot INTEGER, data TEXT NOT NULL,
            CHECK(slot IS NULL OR (queue='build' AND slot BETWEEN 0 AND 2)
                  OR (queue='ci' AND slot=0)), UNIQUE(queue,slot));
        CREATE INDEX IF NOT EXISTS pending ON runs(queue,status,started);
        CREATE TABLE IF NOT EXISTS results(
            seq INTEGER PRIMARY KEY, run_id TEXT REFERENCES runs(id), node TEXT,
            result TEXT, data TEXT);
        CREATE INDEX IF NOT EXISTS by_run ON results(run_id,seq);
        CREATE INDEX IF NOT EXISTS by_node ON results(node,run_id);
        CREATE TABLE IF NOT EXISTS artifacts(
            build_id TEXT PRIMARY KEY REFERENCES runs(id), filename TEXT, sha256 TEXT, size INTEGER);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
        CREATE VIEW IF NOT EXISTS builds AS
            SELECT * FROM runs WHERE json_extract(data,'$.build_id') IS NULL;
        CREATE VIEW IF NOT EXISTS cases AS SELECT DISTINCT node FROM results;
        CREATE VIEW IF NOT EXISTS diagnostics AS
            SELECT run_id,node,json_extract(data,'$.category') AS category,
                   json_extract(data,'$.evidence') AS evidence FROM results WHERE result IN ('failed','error');
        """)


def folder(run_id):
    if not re.fullmatch(ID, run_id):
        raise ValueError("无效任务编号")
    return ROOT / "runs" / run_id


def put(con, run):
    con.execute(
        """INSERT INTO runs VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                   queue=excluded.queue,status=excluded.status,slot=excluded.slot,data=excluded.data""",
        (run["id"], run["started"], run["queue"], run["status"], run.get("slot"), json.dumps(run)),
    )


def result(con, run_id, row):
    con.execute(
        "INSERT INTO results(run_id,node,result,data) VALUES(?,?,?,?)",
        (run_id, row["id"], row["result"], json.dumps(row)),
    )


def history():
    with db() as con:
        return [json.loads(r[0]) for r in con.execute("SELECT data FROM runs ORDER BY started DESC")]


def get(run_id):
    with db() as con:
        row = con.execute("SELECT data FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise ValueError("找不到任务")
        return json.loads(row[0])


def records(run_id):
    with db() as con:
        return [
            json.loads(r[0])
            for r in con.execute("SELECT data FROM results WHERE run_id=? ORDER BY seq", (run_id,))
        ]


def selected(cfg, names=None):
    catalog = cfg["suites"]
    if names is None:
        names = [s["name"] for s in catalog if s.get("default", False)] or [catalog[0]["name"]]
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise ValueError("请至少选择一个回归套件")
    suites = [s for s in catalog if s["name"] in names]
    if len(suites) != len(names):
        raise ValueError("套件不存在或重复")
    groups = [s["group"] for s in suites if s.get("group")]
    if len(set(groups)) != len(groups):
        raise ValueError("同一互斥组只能选择一个套件")
    return suites


def suite_key(run):
    return sorted(s["name"] for s in run["inputs"])


def suite_spec(run):
    # Compare the actual selection, not display metadata or defaults.
    ignore = {"label", "description", "group", "default"}
    return {s["name"]: {k: v for k, v in s.items() if k not in ignore} for s in run["inputs"]}


def daily_selection():
    with db() as con:
        row = con.execute("SELECT value FROM settings WHERE key='daily_suites'").fetchone()
        return json.loads(row[0]) if row else None


def daily(value=..., suites=None):
    with db(value is not ...) as con:
        if value is not ...:
            if value is not None and (
                not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)
            ):
                raise ValueError("时间应为 HH:MM")
            con.execute("INSERT OR REPLACE INTO settings VALUES('daily',?)", (value,))
            if suites is not None:
                con.execute(
                    "INSERT OR REPLACE INTO settings VALUES('daily_suites',?)", (json.dumps(suites),)
                )
        row = con.execute("SELECT value FROM settings WHERE key='daily'").fetchone()
        return row[0] if row else None


def limits(con=None):
    if con is None:
        with db() as connection:
            return limits(connection)
    row = con.execute("SELECT value FROM settings WHERE key='limits'").fetchone()
    return json.loads(row[0]) if row else LIMITS.copy()


def enqueue(trigger, cfg, options, actor=None):
    if not isinstance(options, dict):
        raise ValueError("无效构建选项")
    allowed = {"build_id", "case_path"} if "build_id" in options else {"ir_pr", "ta_pr", "test"}
    options = dict(options)
    names = options.pop("suites", None)
    if names is not None and options.get("test") is False:
        raise ValueError("仅出包无需指定套件")
    if set(options) - allowed:
        raise ValueError("无效构建选项")
    for key in ("ir_pr", "ta_pr"):
        val = options.get(key)
        if val is not None and (type(val) is not int or not 1 <= val <= 999999999):
            raise ValueError("PR 编号必须是正整数")
    if type(options.get("test", True)) is not bool:
        raise ValueError("无效任务类型")
    run_id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    run = dict(
        id=run_id,
        trigger=trigger,
        started=time.time(),
        status="queued",
        stage="queued",
        complete=False,
        counts={},
        suites={},
        steps={},
        device=cfg["runner"]["device"],
        branches={k: cfg["build"][k]["branch"] for k in ("ir", "ta")},
        queue="build",
        baseline=None,
        inputs=selected(cfg, names),
        **options,
    )
    run.setdefault("test", True)
    run["actor"] = actor or ("每日定时" if trigger == "daily" else None)
    if "build_id" in options:
        if not isinstance(options["build_id"], str):
            raise ValueError("请选择一个已有制品")
        source = get(options["build_id"])
        if not source.get("artifact") or source.get("build_id"):
            raise ValueError("制品不可用")
        for k in (
            "ir",
            "ta",
            "branches",
            "ir_pr",
            "ta_pr",
            "source",
            "compiler",
            "wheel",
            "digest",
            "artifact",
        ):
            if k in source:
                run[k] = source[k]
        if names is None and "case_path" not in options and source.get("test", True):
            run["inputs"] = source["inputs"]
        run.update(queue="ci", stage="waiting", experimental=source["trigger"] == "probe")
        if "case_path" in options:
            path = options["case_path"]
            choices = run["inputs"] if names else selected(cfg)
            if len(choices) != 1:
                raise ValueError("单文件复测需选择一个套件")
            suite = choices[0]
            if (
                suite.get("type", "pytest") != "pytest"
                or suite.get("perf")
                or "path" not in suite
                or "::" in suite["path"]
                or suite["path"].endswith(".py")
            ):
                raise ValueError("单文件复测需选择以目录为入口的 pytest 套件")
            if not isinstance(path, str) or not re.fullmatch(r"(?:[\w-]+/)*[\w-]+\.py", path):
                raise ValueError("请指定套件下的相对 Python 文件路径")
            run["inputs"] = [dict(suite, path=suite["path"] + "/" + path)]
    with db(True) as con:
        if trigger == "daily":
            today = run_id[:8]
            if con.execute(
                "SELECT 1 FROM settings WHERE key='last_daily' AND value=?", (today,)
            ).fetchone():
                return None
            con.execute("INSERT OR REPLACE INTO settings VALUES('last_daily',?)", (today,))
        folder(run_id).mkdir(mode=0o700)
        put(con, run)
    return run


def official(r):
    return (
        r["complete"]
        and r["trigger"] not in ("probe", "check")
        and not any(r.get(k) for k in ("ir_pr", "ta_pr", "experimental", "case_path"))
    )


def build_slots():
    # Prefer the mainline checkout for master and keep a warm PR tree when possible.
    with db() as con:
        head = con.execute(
            "SELECT data FROM runs WHERE queue='build' AND status='queued' ORDER BY started LIMIT 1"
        ).fetchone()
    if not head:
        return ()
    return (1, 2, 0) if json.loads(head[0]).get("ir_pr") else (0, 1, 2)


def reserve(queue, slot):
    if not 0 <= slot < LIMITS[queue]:
        raise ValueError("无效并发槽位")
    with db(True) as con:
        busy = {
            row[0]
            for row in con.execute("SELECT slot FROM runs WHERE queue=? AND slot IS NOT NULL", (queue,))
        }
        if slot in busy or len(busy) >= limits(con)[queue]:
            return None
        row = con.execute(
            "SELECT data FROM runs WHERE queue=? AND status='queued' ORDER BY started LIMIT 1", (queue,)
        ).fetchone()
        if not row:
            return None
        r = json.loads(row[0])
        if queue == "ci":
            previous = (
                json.loads(d)
                for (d,) in con.execute(
                    "SELECT data FROM runs WHERE status IN ('passed','failed') "
                    "ORDER BY json_extract(data,'$.ended') DESC"
                )
            )
            r["baseline"] = next(
                (
                    x["id"]
                    for x in previous
                    if official(x)
                    and suite_spec(x) == suite_spec(r)
                    and x.get("branches") == r.get("branches")
                ),
                None,
            )
        stage = "fetch" if queue == "build" else "transfer"
        r.update(status="running", stage=stage, slot=slot)
        r["steps"][stage] = time.time()
        put(con, r)
        return r


def recover(queue):
    # Called only after acquiring the exclusive worker process lock for this queue.
    with db(True) as con:
        for (data,) in con.execute(
            "SELECT data FROM runs WHERE queue=? AND status='running'", (queue,)
        ).fetchall():
            r = json.loads(data)
            r.update(
                status="error",
                ended=time.time(),
                slot=None,
                problem=dict(category="任务中断", hint="检查服务或中转连接后重试。", evidence=r["stage"]),
            )
            put(con, r)


def migrate(directory, cfg):
    """Import the legacy snapshot once. Keep logs and wheels outside SQLite."""
    import shutil

    from .pipeline import artifact

    for file in sorted(Path(directory).glob("*/run.json")):
        r = json.loads(file.read_text())
        run_id = r["id"]
        if file.parent.name != run_id or r["status"] == "running":
            raise ValueError("只能迁移已结束的任务")
        with db(True) as con:
            if con.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone():
                continue
            dest = folder(run_id)
            dest.mkdir(exist_ok=True)
            r.update(queue="ci" if r["suites"] else "build", inputs=selected(cfg), test=True)
            if r.get("wheel"):
                item = r["artifact"] = artifact(r)
            put(con, r)
            if r.get("wheel"):
                con.execute(
                    "INSERT INTO artifacts VALUES(?,?,?,?)",
                    (run_id, r["wheel"], item["sha256"], item["size"]),
                )
            shutil.copyfile(file.with_name("run.log"), dest / "run.log")
            cases = file.with_name("cases.jsonl")
            if cases.exists():
                with cases.open() as f:
                    for line in f:
                        result(con, run_id, json.loads(line))
            n = con.execute("SELECT count(*) FROM results WHERE run_id=?", (run_id,)).fetchone()[0]
            if n != sum(r["counts"].values()):
                raise ValueError("历史用例计数不一致")
            print(run_id, n)
