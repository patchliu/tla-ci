import hashlib
import http.client
import json
import os
import secrets
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from tla_ci import auth, config, diagnostics, machines, scripts
from tla_ci import pipeline as ci
from tla_ci import server as service
from tla_ci import storage as store


class Checks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(store, "ROOT", Path(tmp.name), create=True))
        profile = Path(tmp.name) / "test.yaml"
        profile.write_text(
            config.EXAMPLE.read_text().replace("repo: null", "repo: https://example.org/tests.git")
        )
        self.enterContext(patch.dict(os.environ, TLA_CI_CONFIG=str(profile)))
        store.init()
        self.cfg = ci.config()

    def test_cases(self):
        rows = [
            {"id": str(i), "result": result}
            for i, result in enumerate(["failed", "error", "passed", "failed", "failed"])
        ]
        before = [
            {"id": str(i), "result": result}
            for i, result in enumerate(["passed", "failed", "error", "skipped"])
        ]
        self.assertEqual(
            [r["change"] for r in diagnostics.changes(rows, before)],
            ["新增失败", "持续失败", "已恢复", "无可比结果", "无可比结果"],
        )

    def test_device_cascade(self):
        rows = [
            dict(id=str(i), suite=suite, result="failed", detail="error code:507014")
            for i, suite in enumerate(["a", "a", "b"])
        ]
        result = diagnostics.changes(rows, [dict(id="1", result="passed")])
        self.assertEqual([r["category"] for r in result], ["AI Core 超时", "疑似连带超时", "AI Core 超时"])
        self.assertEqual(result[1]["change"], "需独立复测")
        self.assertNotIn("change", diagnostics.changes([dict(id="1", result="passed")], rows)[0])

    def test_diagnosis(self):
        for log, expected in [
            ("ModuleNotFoundError: torch", "依赖或 ABI"),
            ("AssertionError: Mismatched elements", "精度偏差"),
            ("No space left on device", "磁盘空间不足"),
            (
                "error: no matching member function\nbuilder.cc:5:2: note: TritonOpBuilder::create<mlir::hivm::Op,\n"
                "Ops.h.inc:42:1: note: candidate requires 4 arguments, but 3 were provided\n"
                "static Op create(int x, ::mlir::UnitAttr attr);",
                "TA 与 NPU-IR 接口不匹配",
            ),
            ("error: failed to legalize", "编译失败"),
        ]:
            self.assertEqual(diagnostics.diagnose(log)["category"], expected)

    def test_obs_revision(self):
        # Exercise the same shell and manifest parser as the build job without networking.
        script = (scripts.PAYLOAD / "build.sh").read_text()
        selector = script[script.index("url=$5") : script.index('    echo "@@ source build"')]
        selector += '    echo "@@ source build"\nfi\n'
        for revision, expected in [
            ("a" * 40, "OBS"),
            ("b" * 40, "build"),
            ("a" * 8, "build"),
            ("", "build"),
        ]:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "manifest.xml").write_text(
                    f'<manifest><project name="Ascend/AscendNPU-IR" reversion="{revision}"/></manifest>'
                )
                (root / "bin").mkdir()
                (root / "lib").mkdir()
                for name in ("bishengir-compile", "bishengir-opt"):
                    (root / "bin" / name).touch(mode=0o755)
                with tarfile.open(root / "obs.tgz", "w:gz") as archive:
                    for name in ("manifest.xml", "bin", "lib"):
                        archive.add(root / name, arcname=name)
                cmd = "set -e; curl(){ test -f obs.tgz; }; out=$PWD; rev=$1; set -- x x x x True\n"
                proc = subprocess.run(
                    ["bash", "-c", cmd + selector, "test", "a" * 40],
                    text=True,
                    capture_output=True,
                    cwd=root,
                    check=True,
                    env=dict(os.environ, PATH=str(Path(sys.executable).parent) + ":" + os.environ["PATH"]),
                )
                self.assertIn("@@ source " + expected, proc.stdout)

    def test_concurrency_and_restart(self):
        for _ in range(8):
            store.enqueue("web", self.cfg, {})
        with ThreadPoolExecutor(12) as pool:
            attempts = list(pool.map(lambda slot: store.reserve("build", slot), [0, 1, 2] * 4))
        claimed = [r for r in attempts if r]
        self.assertEqual(len(claimed), 3)
        with store.db(True) as con:
            for r in claimed:
                r.update(queue="ci", status="queued", slot=None)
                store.put(con, r)
        with ThreadPoolExecutor(8) as pool:
            attempts = list(pool.map(lambda _: store.reserve("ci", 0), range(8)))
        self.assertEqual(sum(bool(r) for r in attempts), 1)
        self.assertTrue(store.reserve("build", 1))
        store.recover("build")
        self.assertEqual(sum(r["status"] == "error" for r in store.history()), 1)
        self.assertFalse(store.reserve("ci", 0))
        store.recover("ci")
        self.assertTrue(store.reserve("ci", 0))
        self.assertRaises(ValueError, store.reserve, "build", 3)
        self.assertRaises(ValueError, store.reserve, "ci", 1)

    def test_retest(self):
        run = store.enqueue("web", self.cfg, {"ir_pr": 101, "ta_pr": 202, "test": False})
        self.assertRaises(ValueError, store.enqueue, "web", self.cfg, {"build_id": run["id"]})
        run.update(artifact={"size": 42}, status="built", wheel="ta.whl", digest="123")
        with store.db(True) as con:
            store.put(con, run)
        child = store.enqueue("web", self.cfg, {"build_id": run["id"]})
        self.assertEqual(child["queue"], "ci")
        self.assertEqual(child["ir_pr"], 101)
        self.assertEqual(child["ta_pr"], 202)
        self.assertEqual(child["digest"], run["digest"])
        self.assertNotEqual(child["id"], run["id"])
        self.assertFalse(store.official(dict(child, complete=True)))

    def test_relay_uses_job_snapshot(self):
        task = store.enqueue("web", self.cfg, {})
        task.update(queue="ci", status="running", slot=0)

        def playback(job):
            job.line("@@ suite tla_ut\n")
            job.line('@@ event {"collected": 1}\n')
            job.line('@@ event {"node":"one","result":"passed"}\n')
            job.line("@@ exit 0\n")

        with patch.object(ci, "config", side_effect=ValueError("unavailable settings")):
            run = ci.Run(task)
            run.run(playback)
            self.assertEqual(run.data["status"], "passed")

    def test_artifact(self):
        run = store.enqueue("web", self.cfg, {"test": False})
        run["wheel"] = "triton.whl"
        folder = store.folder(run["id"])
        sums = []
        for name in (run["wheel"], "cases.tgz", "compiler.sha"):
            (folder / name).write_bytes(name.encode())
            sums.append(hashlib.sha256(name.encode()).hexdigest() + "  " + name)
        manifest = ("\n".join(sums) + "\n").encode()
        (folder / "SHA256SUMS").write_bytes(manifest)
        run["digest"] = hashlib.sha256(manifest).hexdigest()
        self.assertEqual(ci.artifact(run), dict(size=len(run["wheel"]), sha256=sums[0][:64]))
        (folder / "cases.tgz").write_bytes(b"changed")
        self.assertRaisesRegex(ValueError, "cases.tgz SHA256 mismatch", ci.artifact, run)
        (folder / "SHA256SUMS").write_bytes(b"changed")
        self.assertRaisesRegex(ValueError, "Manifest SHA256 mismatch", ci.artifact, run)

    def test_daily(self):
        self.assertTrue(store.enqueue("daily", self.cfg, {}))
        self.assertIsNone(store.enqueue("daily", self.cfg, {}))
        self.assertEqual(len(store.history()), 1)

    def test_suite_selection(self):
        default = store.enqueue("web", self.cfg, {})
        self.assertEqual(store.suite_key(default), ["tla_ut"])
        for names in ([], ["x"], ["dsa_perf"] * 2, ["tla_ut", "tla_accuracy"], "mla_perf", [True]):
            self.assertRaises(ValueError, store.enqueue, "web", self.cfg, {"suites": names})
        self.assertRaises(
            ValueError, store.enqueue, "web", self.cfg, {"test": False, "suites": ["mla_perf"]}
        )
        source = store.enqueue("web", self.cfg, {"test": False})
        source.update(artifact=dict(size=12), wheel="ta.whl", digest="123", status="built")
        with store.db(True) as con:
            store.put(con, source)
        opts = {"build_id": source["id"], "suites": ["mla_perf", "dsa_perf"]}
        known = store.enqueue("web", self.cfg, opts)
        self.assertEqual(store.suite_key(known), ["dsa_perf", "mla_perf"])
        self.assertEqual(known["queue"], "ci")
        self.assertRaises(ValueError, store.enqueue, "web", self.cfg, dict(opts, case_path="f.py"))
        narrow = store.enqueue("web", self.cfg, dict(opts, suites=["tla_kernels"], case_path="test_api.py"))
        self.assertEqual(narrow["inputs"][0]["path"], "tests/test_api.py")
        self.assertNotIn("tla_kernels", scripts.build_script(self.cfg["suites"]))
        script = scripts.test_script(known["inputs"])
        self.assertIn("test_ci_perf.py::test_dsa", script)
        self.assertIn("test_ci_perf.py::test_mla", script)
        self.assertNotIn("tla_kernels", script)
        self.assertIn("-k test_run", scripts.test_script(store.selected(self.cfg, ["tla_accuracy"])))

    def test_matching_baseline(self):
        for i, names in enumerate((["dsa_perf"], ["mla_perf"], ["dsa_perf"])):
            old = store.enqueue("web", self.cfg, {"suites": names})
            old.update(status="passed", complete=True, ended=i, ta_pr=1 if i == 2 else None)
            if not i:
                expected = old["id"]
            with store.db(True) as con:
                store.put(con, old)
        new = store.enqueue("web", self.cfg, {"suites": ["dsa_perf"]})
        new.update(queue="ci")
        with store.db(True) as con:
            store.put(con, new)
        self.assertEqual(store.reserve("ci", 0)["baseline"], expected)

    def test_extra_snapshot(self):
        repo = store.ROOT / "example"
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)

        def commit(text):
            (repo / "sample").write_text(text)
            subprocess.run(["git", "add", "sample"], cwd=repo, check=True)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=CI",
                    "-c",
                    "user.email=test@example.org",
                    "commit",
                    "-q",
                    "-m",
                    "example",
                ],
                cwd=repo,
                check=True,
            )

        commit("first")
        original = store.enqueue("web", self.cfg, {"test": False})
        original.update(status="built", artifact={"size": 42})
        with store.db(True) as con:
            store.put(con, original)
        for version in ("first", "second"):
            if version == "second":
                commit("second")
            replay = store.enqueue("web", self.cfg, {"build_id": original["id"], "suites": ["tla_kernels"]})
            replay["inputs"][0]["repo"] = str(repo)
            job = ci.Run(replay)
            with job.path.open("w") as job.log:
                job.prepare_extras()
            self.assertEqual(len(job.data["suite-tla_kernels"]), 40)
            with tarfile.open(job.folder / "tla_kernels.tgz") as archive:
                self.assertEqual(archive.extractfile("cases/tla_kernels/sample").read(), b"first")
            self.assertIn(
                job.data["extras"]["tla_kernels"], scripts.test_script(replay["inputs"], replay["extras"])
            )

    def test_metrics(self):
        run = store.enqueue("web", self.cfg, {"suites": ["mla_perf"]})
        run.update(queue="ci", status="running")
        job = ci.Run(run)
        job.update("suite", "mla_perf")
        job.update("event", json.dumps(dict(collected=1)))
        job.update("event", json.dumps(dict(node="test_mla", result="passed", metrics=dict(device_us=10))))
        job.update("exit", "0")
        job.finish_tests()
        self.assertEqual(store.get(run["id"])["suites"]["mla_perf"]["metrics"]["test_mla"]["device_us"], 10)
        run["suites"]["mla_perf"]["metrics"].clear()
        self.assertRaises(RuntimeError, job.finish_tests)

    def test_slot_preference(self):
        self.assertEqual(store.build_slots(), ())
        store.enqueue("web", self.cfg, {"ir_pr": 101})
        store.enqueue("web", self.cfg, {"ta_pr": 202})
        self.assertEqual(store.build_slots(), (1, 2, 0))
        self.assertEqual(store.reserve("build", 1)["ir_pr"], 101)
        self.assertEqual(store.build_slots(), (0, 1, 2))

    def test_scoped_replay(self):
        source = store.enqueue("web", self.cfg, {"test": False})
        source.update(artifact={"size": 42}, status="built", wheel="ta.whl", digest="123")
        with store.db(True) as con:
            store.put(con, source)
        opts = {"build_id": source["id"]}
        for path in ("../a.py", "/a.py", "", "a;ls.py", True):
            self.assertRaises(ValueError, store.enqueue, "web", self.cfg, dict(opts, case_path=path))
        child = store.enqueue("web", self.cfg, dict(opts, case_path="cube/allocation.py"))
        self.assertTrue(child["inputs"][0]["path"].endswith("tla_ut/cube/allocation.py"))
        self.assertFalse(store.official(dict(child, complete=True)))
        self.assertEqual(store.enqueue("web", self.cfg, opts)["inputs"], source["inputs"])

    def server(self):
        auth.init()
        server = ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
        server.web = dict(self.cfg["web"], https_hosts=["ci.example.org", "ci.example.org:8443"])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def call(path, data=None, expected=200, cookie=None, headers=None, method=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
            h = {"Host": "127.0.0.1:8765", **(headers if headers is not None else {"X-TLA-CI": "1"})}
            if cookie:
                h["Cookie"] = cookie
            conn.request(
                method or ("GET" if data is None else "POST"),
                path,
                None if data is None else json.dumps(data),
                h,
            )
            res = conn.getresponse()
            raw = res.read()
            payload = (
                json.loads(raw)
                if raw and res.getheader("Content-Type", "").startswith("application/json")
                else raw
            )
            conn.close()
            self.assertEqual(res.status, expected, (path, res.status, expected))
            return payload, res.getheader("Set-Cookie", "").split(";")[0]

        return call

    def test_http(self):
        call = self.server()
        password = auth.bootstrap()
        _, initial = call("/api/login", {"name": "admin", "password": password})
        _, cookie = call(
            "/api/password", {"old": password, "new": secrets.token_urlsafe(18)}, cookie=initial
        )

        def post(url, data, expected, headers=None):
            call(url, data, expected, cookie, headers)

        post("/api/run", {}, 403, {})
        post("/api/run", {}, 403, {"X-TLA-CI": "1", "Origin": "http://example.com"})
        post("/api/schedule", {"daily": "25:15"}, 400)
        post("/api/schedule", {"daily": "03:00"}, 200)
        self.assertEqual(store.daily(), "03:00")
        post("/api/schedule", {"daily": "12:00", "suites": []}, 400)
        self.assertEqual(store.daily(), "03:00")
        post("/api/schedule", {"daily": "03:10", "suites": ["mla_perf", "tla_accuracy"]}, 200)
        self.assertEqual(store.daily_selection(), ["tla_accuracy", "mla_perf"])
        post("/api/schedule", {"daily": None}, 200)
        post("/api/run", {}, 202)
        self.assertEqual(store.history()[0]["trigger"], "web")
        self.assertEqual(store.history()[0]["actor"], "admin")
        for options in ({"ir_pr": 1}, {"ta_pr": 2}, {"ir_pr": 1, "ta_pr": 2, "test": False}):
            post("/api/run", options, 202)
        for options in ({"ir_pr": -1}, {"ta_pr": True}, {"ir_pr": "master"}, {"unknown": "yes"}):
            post("/api/run", options, 400)

    def test_six_digit_password(self):
        call = self.server()
        previous = auth.bootstrap()
        _, first = call("/api/login", {"name": "admin", "password": previous})
        for invalid in ("12345", "      ", "x" * 257, None):
            call("/api/password", {"old": previous, "new": invalid}, 400, first)
        password = f"0{secrets.randbelow(100000):05d}"
        member_pw = f"{secrets.randbelow(1000000):06d}"
        _, session = call("/api/password", {"old": previous, "new": password}, cookie=first)
        call("/api/logout", {}, cookie=session)
        with patch.object(auth.time, "time", return_value=2000000000):
            _, session = call("/api/login", {"name": "admin", "password": password})
            call("/api/admin", cookie=session)
            self.assertFalse(call("/api/me", cookie=session)[0]["user"]["temporary"])
            call("/api/admin/users", dict(op="add", name="tester", password=member_pw), cookie=session)
            call("/api/login", dict(name="tester", password=member_pw))

    def test_accounts(self):
        call = self.server()
        temp = auth.bootstrap()
        self.assertRaises(ValueError, auth.bootstrap)
        for path in (
            "/api/runs",
            "/api/admin",
            "/api/20000101-000000-abcd/log",
            "/api/20000101-000000-abcd/wheel",
            "/api/20000101-000000-abcd/detail",
        ):
            call(path, expected=401)
        call("/api/20000101-000000-abcd/wheel", expected=401, method="HEAD")
        call("/api/run", {}, 401)
        _, first = call("/api/login", {"name": "admin", "password": temp})
        call("/api/runs", expected=403, cookie=first)
        call("/api/admin", expected=403, cookie=first)
        _, admin = call("/api/password", {"old": temp, "new": secrets.token_urlsafe(18)}, cookie=first)
        call("/api/runs", expected=401, cookie=first)
        call("/api/login", {"name": "admin", "password": temp}, 401)
        call("/api/admin/users", {"op": "delete", "id": 1}, 400, admin)
        member = dict(name="tester", password=secrets.token_urlsafe(18))
        call("/api/admin/users", dict(op="add", **member), cookie=admin)
        call("/api/admin/users", dict(op="add", **member), 400, admin)
        _, first = call("/api/login", member)
        _, user = call(
            "/api/password", {"old": member["password"], "new": secrets.token_urlsafe(18)}, cookie=first
        )
        for path in ("/admin", "/api/admin"):
            call(path, expected=403, cookie=user)
        for path in ("/api/admin/users", "/api/admin/limits", "/api/schedule"):
            call(path, {}, 403, user)
        call("/api/run", {"test": False}, 202, user)
        self.assertEqual(store.history()[0]["actor"], "tester")
        call("/api/admin/users", {"op": "disable", "id": 2}, cookie=admin)
        call("/api/runs", expected=401, cookie=user)
        call("/api/admin/users", {"op": "enable", "id": 2}, cookie=admin)
        call("/api/admin/users", {"op": "reset", "id": 2, "password": member["password"]}, cookie=admin)
        _, temp_session = call("/api/login", member)
        call("/api/runs", expected=403, cookie=temp_session)
        call("/api/admin/users", {"op": "delete", "id": 2}, cookie=admin)
        call("/api/logout", {}, 401, temp_session)
        result, _ = call("/api/admin", cookie=admin)
        self.assertEqual([u["name"] for u in result["users"]], ["admin"])
        self.assertIn("删除账号", [e["action"] for e in result["events"]])
        self.assertNotIn(member["password"], json.dumps(result))
        self.assertNotIn(temp, json.dumps(result))
        self.assertNotIn(admin.split("=")[1], json.dumps(result))
        call("/api/logout", {}, cookie=admin)
        call("/api/runs", expected=401, cookie=admin)

    def test_script_login(self):
        call = self.server()
        initial = auth.bootstrap()
        data = {"name": "admin", "password": initial}
        token, _ = auth.login("admin", initial, "网页")
        data["password"] = secrets.token_urlsafe(18)
        auth.change_password(token, "网页", initial, data["password"])
        result, _ = call("/api/login", data, headers={"X-TLA-CI": "1", "X-TLA-Client": "cli"})
        headers = {"X-TLA-CI": "1", "Authorization": "Bearer " + result["token"]}
        call("/api/run", {}, 202, headers=headers)
        self.assertEqual(store.history()[0]["trigger"], "cli")
        call("/api/admin", expected=403, headers=headers)
        call("/api/logout", {}, headers=headers)
        call("/api/runs", expected=401, headers=headers)

    def test_limits(self):
        call = self.server()
        initial = auth.bootstrap()
        token, _ = auth.login("admin", initial, "网页")
        token, _ = auth.change_password(token, "网页", initial, secrets.token_urlsafe(18))
        cookie = "tla_session=" + token
        for invalid in (dict(build=4, ci=1), dict(build=1, ci=2), dict(build=True, ci=1), dict(build=1)):
            call("/api/admin/limits", invalid, 400, cookie)
        for _ in range(5):
            store.enqueue("web", self.cfg, {})
        items = [store.reserve("build", slot) for slot in (1, 2)]
        call("/api/admin/limits", dict(build=1, ci=0), cookie=cookie)
        self.assertIsNone(store.reserve("build", 0))
        self.assertTrue(all(store.get(r["id"])["status"] == "running" for r in items))
        with store.db(True) as con:
            for r in items:
                r.update(queue="ci", status="queued", slot=None)
                store.put(con, r)
        self.assertIsNone(store.reserve("ci", 0))
        self.assertTrue(store.reserve("build", 2))
        self.assertIsNone(store.reserve("build", 1))
        call("/api/admin/limits", store.LIMITS, cookie=cookie)
        self.assertTrue(store.reserve("ci", 0))
        self.assertTrue(store.reserve("build", 1))

    def test_machine_sample(self):
        text = """| 0 | AscendTest | Alarm | 183 62 0 / 0 |
| | | 0000:01:00.0 | 20 0 / 0 100 / 16384 |
| 2 | AscendTest | OK | 268.2 65 0 / 0 |
| | | 0000:02:00.0 | 15 0 / 0 2048 / 16384 |"""
        sample = machines.parse_device(text, 2)
        self.assertEqual(sample["utilization"], 15)
        self.assertEqual(sample["used"], 2048)
        self.assertEqual(sample["total"], 16384)
        self.assertEqual(sample["health"], "OK")
        self.assertTrue(machines.parse_device(text, 4)["unavailable"])
        machines.save("runner", sample)
        self.assertEqual(machines.latest()["runner"]["device"], 2)

    def test_private_https(self):
        call = self.server()
        initial = auth.bootstrap()
        for host in ["ci.example.org", "ci.example.org:8443"]:
            headers = {"Host": host, "Origin": "https://" + host, "X-TLA-CI": "1"}
            _, cookie = call("/api/login", {"name": "admin", "password": initial}, headers=headers)
            self.assertTrue(cookie.startswith("__Host-tla_session="))
            me, _ = call("/api/me", cookie=cookie, headers=headers)
            self.assertEqual(me["user"]["name"], "admin")
            call("/api/logout", {}, 403, cookie, dict(headers, Origin="http://" + host))
            call("/api/logout", {}, 200, cookie, headers)
        call("/api/me", expected=403, headers={"Host": "untrusted.example"})

    def test_live_run(self):
        call = self.server()
        initial = auth.bootstrap()
        token, _ = auth.login("admin", initial, "网页")
        token, _ = auth.change_password(token, "网页", initial, secrets.token_urlsafe(18))
        cookie = "tla_session=" + token
        run = store.enqueue("web", self.cfg, {})
        run.update(queue="ci", status="running", slot=0)
        job = ci.Run(run)
        job.update("suite", "tla_ut")
        job.update("event", json.dumps({"current": "test_run"}))
        job.path.write_text("x" * 9999 + "log end")
        machines.save("builder", {"cpu": 50})
        data, _ = call("/api/runs", cookie=cookie)
        self.assertEqual(data["machines"]["builder"]["cpu"], 50)
        self.assertEqual(data["runs"][0]["suites"]["tla_ut"]["current"], "test_run")
        tail = data["tails"][run["id"]]
        self.assertEqual(len(tail), 8000)
        job.update("event", json.dumps({"node": "test_run", "result": "passed"}))
        self.assertEqual(store.get(run["id"])["suites"]["tla_ut"]["last"]["node"], "test_run")
        self.assertTrue(tail.endswith("log end"))
        path = "/api/" + run["id"] + "/tail"
        call(path, expected=401)
        self.assertEqual(call(path, cookie=cookie)[0]["tail"], tail)

    def test_login_cooldown(self):
        call = self.server()
        for _ in range(6):
            call("/api/login", {"name": "member", "password": ""}, 401)
        call("/api/login", {"name": "MEMBER", "password": ""}, 429)

    def test_scripts(self):
        suites = ci.config()["suites"] + [
            dict(name="extra", repo="https://example.org/tla.git", branch="main", path="tests")
        ]
        for script in (scripts.build_script(suites), scripts.test_script(suites)):
            subprocess.run(["bash", "-n"], input=script, text=True, check=True)
        self.assertIn("extra", scripts.test_script(suites))
        self.assertNotIn("example.org", scripts.build_script(suites))

    def test_pytest_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "blacklist.py").write_text("BLACKLIST = {'test_ci_sample.py'}")
            (root / "conftest.py").write_text(
                "from blacklist import BLACKLIST\n"
                "def pytest_ignore_collect(collection_path):\n    return collection_path.name in BLACKLIST\n"
            )
            (root / "test_ci_sample.py").write_text(
                "import pytest\ndef test_pass(): pass\ndef test_skip(): pytest.skip('later')\n"
                "def test_fail(): assert False\n"
            )
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-p", "ci_plugin", "-q", "--", "."],
                cwd=root,
                capture_output=True,
                text=True,
                env=dict(
                    os.environ,
                    CI_INCLUDE_BLACKLIST="1",
                    PYTHONPATH=str(scripts.PAYLOAD),
                    PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                ),
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            run = ci.Run(store.enqueue("web", self.cfg, {}))
            run.update("suite", "sample")
            for line in proc.stdout.splitlines():
                if line.startswith("@@ event "):
                    run.update("event", line[9:])
            self.assertEqual(run.data["counts"], {"passed": 1, "skipped": 1, "failed": 1}, proc.stdout)
            self.assertTrue(all(r["listed"] for r in store.records(run.data["id"])))

    def test_accuracy_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "test_sample.py").write_text(
                "def test_run(): pass\ndef test_run_vector(): pass\n"
                "def test_runtime_offset(): assert False\ndef test_compile(): assert False\n"
            )
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-p", "ci_plugin", "-k", "test_run", "-q"],
                cwd=tmp,
                capture_output=True,
                text=True,
                env=dict(os.environ, PYTHONPATH=str(scripts.PAYLOAD), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"),
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn('@@ event {"collected": 2}', proc.stdout)

    def test_stalled_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "test_stuck.py").write_text("import time\ndef test_stuck(): time.sleep(30)\n")
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-p", "ci_plugin", "-q"],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=8,
                env=dict(
                    os.environ,
                    CI_CASE_TIMEOUT="1",
                    PYTHONPATH=str(scripts.PAYLOAD),
                    PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                ),
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("test_stuck.py::test_stuck", proc.stdout)
            self.assertEqual(diagnostics.diagnose(proc.stderr)["category"], "执行超时")

    def test_incomplete(self):
        for code, collected, status in [
            (0, 1, "passed"),
            (1, 1, "failed"),
            (0, 0, "error"),
            (1, 2, "error"),
            (5, 0, "error"),
        ]:
            with self.subTest(code=code, collected=collected):
                job = ci.Run(store.enqueue("web", self.cfg, {}))
                job.data.update(wheel="a.whl", digest="123")
                job.update("suite", "tla_ut")
                job.update("event", json.dumps(dict(collected=collected)))
                if collected:
                    job.update(
                        "event",
                        json.dumps(dict(node="one", result="failed" if code else "passed", detail="")),
                    )
                job.update("exit", str(code))
                job.run(lambda _: None)
                self.assertEqual(job.data["status"], status)


if __name__ == "__main__":
    unittest.main()
