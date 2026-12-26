"""Build and test runners for the scheduler."""

import hashlib
import json
import os
import re
import signal
import subprocess
import threading
import time
import urllib.request

from . import storage as store
from .config import config
from .diagnostics import diagnose
from .scripts import build_script


def resolve(src, pr):
    if not pr:
        return "refs/heads/" + src["branch"], ""
    ref = src["pr_ref"].format(pr=pr)
    if "pr_api" not in src:
        return ref, ""
    with urllib.request.urlopen(src["pr_api"] + "/" + str(pr), timeout=30) as response:
        sha = json.load(response)["head"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Invalid PR SHA")
    return ref, sha


def artifact(data):
    folder = store.folder(data["id"])
    name = data["wheel"]
    if not re.fullmatch(store.WHEEL, name):
        raise ValueError("Invalid wheel name")
    wheel = folder / name
    manifest = folder / "SHA256SUMS"
    files = [name, "cases.tgz", "compiler.sha"]
    if any((folder / f).is_symlink() for f in files + ["SHA256SUMS"]):
        raise ValueError("Invalid artifact path")
    if hashlib.sha256(manifest.read_bytes()).hexdigest() != data["digest"]:
        raise ValueError("Manifest SHA256 mismatch")
    sums = {line[66:]: line[:64] for line in manifest.read_text().splitlines()}
    if set(sums) != set(files):
        raise ValueError("Unexpected manifest")
    for f in files:
        with (folder / f).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sums[f]:
                raise ValueError(f"{f} SHA256 mismatch")
    return dict(sha256=sums[name], size=wheel.stat().st_size)


def run_command(command, seconds, callback):
    with subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        errors="replace",
        start_new_session=True,
    ) as proc:

        def terminate():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        timer = threading.Timer(seconds, terminate)
        timer.start()
        try:
            for line in proc.stdout:
                callback(line)
            if proc.wait():
                if not timer.is_alive():
                    raise RuntimeError("timeout expired")
                raise RuntimeError(f"{command[0]} exited {proc.returncode}")
        finally:
            timer.cancel()
            if proc.poll() is None:
                terminate()


class Run:
    def __init__(self, data):
        self.data = data
        self.folder = store.folder(data["id"])
        self.path = self.folder / "run.log"

    def save(self, row=None):
        with store.db(True) as con:
            store.put(con, self.data)
            if row:
                store.result(con, self.data["id"], row)

    def update(self, key, value):
        data = self.data
        case = None
        if key == "stage":
            data["steps"][value] = time.time()
        if key == "suite":
            data["suites"][value] = {}
        if key in ("exit", "event"):
            suite = data["suite"]
            group = data["suites"][suite]
            if key == "exit":
                group["exit"] = int(value)
            else:
                row = json.loads(value)
                if "node" in row:
                    row["id"] = suite + "/" + row["node"]
                    row["suite"] = suite
                    result = row["result"]
                    if result in ("failed", "error"):
                        row.update(diagnose(row["detail"]))
                    if "metrics" in row:
                        group.setdefault("metrics", {})[row["node"]] = row["metrics"]
                    group["last"] = dict(node=row["node"], result=result, seconds=row.get("seconds"))
                    case = row
                    for counts in (data["counts"], group):
                        counts[result] = counts.get(result, 0) + 1
                    group.pop("current", None)
                    group.pop("case_started", None)
                else:
                    if "current" in row:
                        group["case_started"] = time.time()
                    group.update(row)
        elif key in (
            "ir",
            "ta",
            "obs",
            "stage",
            "source",
            "wheel",
            "compiler",
            "digest",
            "chip",
            "suite",
        ) or key.startswith("suite-"):
            data[key] = value
        self.save(case)

    def line(self, text):
        self.log.write(text)
        if text.startswith("@@ "):
            _, key, value = text.rstrip().split(" ", 2)
            if (
                self.data["queue"] == "ci"
                and key not in ("event", "stage", "suite", "exit", "chip")
                and not key.startswith("suite-")
            ):
                return
            self.update(key, value)

    def build(self):
        cfg, data = config(), self.data
        build = cfg["build"]
        if "branches" in data and any(build[k]["branch"] != data["branches"][k] for k in ("ir", "ta")):
            raise ValueError("Build branches changed after submission. Submit a new job.")
        args = [
            data["id"],
            build["python_bin"],
            build["cann"],
            build["jobs"],
            build["obs_url"] or "",
            data["slot"],
            *resolve(build["ir"], data.get("ir_pr")),
            *resolve(build["ta"], data.get("ta_pr")),
            store.ROOT,
            build["ir"]["repo"],
            build["ta"]["repo"],
        ]
        run_command(
            [
                "bash",
                "-c",
                build_script(cfg["suites"], data["inputs"] if data["test"] else []),
                "ci",
                *map(str, args),
            ],
            build["timeout_seconds"],
            self.line,
        )
        item = artifact(data)
        data.update(artifact=item, slot=None, ended=time.time(), status="built")
        if data["test"]:
            data.update(queue="ci", status="queued", stage="waiting")
            data.pop("ended")
        with store.db(True) as con:
            store.put(con, data)
            con.execute(
                "INSERT INTO artifacts VALUES(?,?,?,?)",
                (data["id"], data["wheel"], item["sha256"], item["size"]),
            )

    def prepare_extras(self):
        # The CI slot serializes the first snapshot of each external repo for a wheel.
        source = store.folder(self.data.get("build_id", self.data["id"]))
        for suite in self.data["inputs"]:
            if "repo" not in suite:
                continue
            name = suite["name"]
            key = hashlib.sha256(json.dumps([name, suite["repo"], suite["branch"]]).encode()).hexdigest()
            cache = source / ("snapshot-" + key)
            cache.mkdir(exist_ok=True)
            dest = self.folder / (name + ".tgz")
            cmd = """set -eo pipefail
export GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND="ssh -oBatchMode=yes -oConnectTimeout=25"
cd "$1"
if [[ ! -f revision ]]; then
    git init --bare -q repo
    git -C repo fetch --depth=1 --no-tags "$2" "refs/heads/$3"
    git -C repo rev-parse FETCH_HEAD > revision.tmp
    mv revision.tmp revision
fi
rev=$(cat revision)
echo "@@ suite-$4 $rev"
git -C repo archive --format=tar.gz --prefix="cases/$4/" "$rev" > "$5"
"""
            run_command(
                ["bash", "-c", cmd, "ci", str(cache), suite["repo"], suite["branch"], name, str(dest)],
                300,
                self.line,
            )
            with dest.open("rb") as f:
                self.data.setdefault("extras", {})[name] = hashlib.file_digest(f, "sha256").hexdigest()
            self.save()

    def finish_tests(self):
        data = self.data
        for suite in data["inputs"]:
            group = data["suites"][suite["name"]]
            total = sum(group.get(k, 0) for k in ("passed", "skipped", "failed"))
            if suite.get("perf") and (
                group.get("skipped") or len(group.get("metrics", {})) != group.get("passed", 0)
            ):
                raise RuntimeError(f"{suite['name']} missing performance samples")
            if (
                group["exit"] not in (0, 1)
                or group.get("error")
                or not group.get("collected")
                or total != group["collected"]
                or total == group.get("skipped", 0)
                or (group["exit"] == 1 and not group.get("failed"))
            ):
                raise RuntimeError(f"{suite['name']} incomplete: {group}")
        data.update(
            complete=True,
            status="failed" if data["counts"].get("failed") else "passed",
            ended=time.time(),
            slot=None,
        )
        self.save()

    def run(self, relay=None):
        with self.path.open("a", buffering=1) as self.log:
            try:
                if relay is None:
                    self.build()
                else:
                    self.prepare_extras()
                    relay(self)
                    self.finish_tests()
            except Exception as exc:
                print(str(exc), file=self.log)
                with self.path.open("rb") as f:
                    f.seek(max(0, self.path.stat().st_size - 512000))
                    problem = diagnose(f.read().decode(errors="replace"))
                self.data.update(status="error", slot=None, problem=problem, ended=time.time())
                self.save()
