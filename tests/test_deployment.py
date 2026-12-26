"""Exercise operator commands, isolated profiles and a real local agent without an NPU."""

import http.client
import io
import json
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from tla_ci import agent, auth, config, pipeline, relay, storage, transport


def cli(path, *args, password=None, check=True):
    return subprocess.run(
        [sys.executable, "-m", "tla_ci", "--config", str(path), *args],
        capture_output=True,
        text=True,
        input=password,
        timeout=20,
        check=check,
    )


def deployment(tmp_path, name):
    path = tmp_path / (name + ".yaml")
    cli(path, "init")
    assert path.stat().st_mode & 0o077 == 0
    cfg = config.load(path)
    cfg["data_dir"] = str(tmp_path / name)
    cfg["runner"].update(mode="local", work_dir=str(tmp_path / (name + "-device")))
    cfg["build"]["ta"]["branch"] = "stable"
    path.write_text(yaml.safe_dump(cfg))
    return path, cfg


@pytest.mark.parametrize(
    "key,value",
    [
        ("web.port", True),
        ("build.jobs", 0),
        ("runner.mode", "unknown"),
        ("runner.device", -1),
        ("web.https_hosts", ["*"]),
        ("runner.work_dir", "~/../tmp"),
        ("build.ir.repo", "https://user@example.org/repo"),
        ("build.password", "not-allowed"),
        ("build.ta.pr_ref", "refs/pull/main"),
        ("runner.python_bin", "bin/python"),
    ],
)
def test_invalid_profile(key, value):
    cfg = config.load(config.EXAMPLE)
    section = cfg
    *parts, last = key.split(".")
    for name in parts:
        section = section[name]
    section[last] = value
    with pytest.raises(ValueError):
        config.validate(cfg)


def test_suite_validation():
    cfg = config.load(config.EXAMPLE)
    for invalid in [
        {"path": "../tests"},
        {"inputs": ["/abs"]},
        {"archive": "missing"},
        {"case_timeout": True},
    ]:
        with pytest.raises(ValueError):
            config.validate_suites([dict(cfg["suites"][0], **invalid)])


def test_profiles_and_recovery(tmp_path, monkeypatch):
    path, cfg = deployment(tmp_path, "first")
    other, _ = deployment(tmp_path, "second")
    assert cli(path, "init", check=False).returncode != 0
    assert cli(path, "check").returncode == 0
    secret = secrets.token_urlsafe(20)
    result = cli(path, "user", "add", "operator", "--admin", "--password-stdin", password=secret)
    assert secret not in result.stdout + result.stderr
    assert "operator" not in cli(other, "user", "list").stdout
    assert "operator\tadmin" in cli(path, "user", "list").stdout
    monkeypatch.setattr(storage, "ROOT", Path(cfg["data_dir"]))
    token, _ = auth.login("operator", secret, "网页")
    assert auth.identity(token, "网页")["temporary"]
    assert cli(path, "user", "disable", "operator", check=False).returncode != 0
    assert cli(path, "user", "delete", "operator", check=False).returncode != 0
    updated = secrets.token_urlsafe(20)
    cli(path, "user", "reset", "operator", "--password-stdin", password=updated)
    assert auth.identity(token, "网页") is None
    with pytest.raises(auth.Denied):
        auth.login("operator", secret, "网页")
    auth.login("operator", updated, "网页")
    cli(path, "user", "add", "member", "--password-stdin", password=secret)
    cli(path, "user", "disable", "member")
    with pytest.raises(auth.Denied):
        auth.login("member", secret, "网页")
    cli(path, "user", "enable", "member")
    cli(path, "user", "delete", "member")
    assert "member" not in cli(path, "user", "list").stdout
    audit = json.dumps(auth.events("", "", 0))
    assert secret not in audit and updated not in audit and "local reset" in audit


@pytest.mark.parametrize("mode", ["local", "ssh", "bridge"])
def test_transport_modes(mode):
    cfg = config.load(config.EXAMPLE)
    runner = cfg["runner"]
    runner["mode"] = mode
    job = "20000101-000000-aaaa"
    args = transport.transfer(cfg, "/srv/build/runs", job, [job + "/test.whl"])
    assert (args[0] == "cp") == (mode == "local")
    assert ("-3" in args) == (mode == "bridge")
    assert ("builder:" in args[-2]) == (mode == "bridge")
    assert (agent.relay_command(cfg)[0] == "ssh") == (mode == "bridge")
    assert (transport.device_command(runner, "true")[0] == "ssh") == (mode != "local")
    if mode == "bridge":
        subprocess.run(["bash", "-n", "-c", agent.relay_command(cfg)[-1]], check=True)


def test_local_transfer_replay(tmp_path):
    _, cfg = deployment(tmp_path, "local")
    target, original = "20000101-000000-aaaa", "20000101-000000-bbbb"
    source = tmp_path / "runs"
    for name in (original, target):
        (source / name).mkdir(parents=True)
    for name in ("test.whl", "compiler.sha", "cases.tgz", "SHA256SUMS"):
        (source / original / name).write_text(name)
    (source / target / "tests.tgz").write_text("external")
    job = dict(
        id=target,
        build_id=original,
        wheel="test.whl",
        device=0,
        digest="a" * 64,
        inputs=[],
        extras={"tests": "b" * 64},
    )
    # Only substitute the hardware-dependent final script.
    from unittest.mock import patch

    output = io.StringIO()
    with patch.object(transport, "test_script", return_value='cd "$6/runs/$1" && cat tests.tgz'):
        transport.execute(job, str(source), cfg, output)
    assert "external" in output.getvalue()
    dest = Path(cfg["runner"]["work_dir"]) / "runs" / target
    assert (dest / "test.whl").read_text() == "test.whl"


def test_relay_events(tmp_path, monkeypatch):
    _, cfg = deployment(tmp_path, "relay")
    monkeypatch.setattr(storage, "ROOT", Path(cfg["data_dir"]))
    storage.init()
    task = storage.enqueue("web", cfg, {})
    assert task["branches"]["ta"] == "stable"
    assert pipeline.resolve(cfg["build"]["ta"], None) == ("refs/heads/stable", "")
    job = pipeline.Run(task)
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"line":"@@ stage verify\\n"}\n{"finished":true}\n'))
    with job.path.open("w") as job.log:
        relay.collect(job)
    assert json.loads(output.getvalue())["source"] == str(storage.ROOT / "runs")
    assert storage.get(task["id"])["stage"] == "verify"


def test_fresh_web_service(tmp_path):
    path, cfg = deployment(tmp_path, "http")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cfg["web"]["port"] = port
    cfg["suites"].append(dict(name="custom", type="python", path="tools/run.py", args=["--fast"]))
    path.write_text(yaml.safe_dump(cfg))
    pw = secrets.token_urlsafe(18)
    cli(path, "user", "add", "owner", "--admin", "--password-stdin", password=pw)
    proc = subprocess.Popen([sys.executable, "-m", "tla_ci", "--config", str(path), "serve"])

    def request(url, data=None, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(
                "GET" if data is None else "POST",
                url,
                None if data is None else json.dumps(data),
                {"Cookie": cookie, "X-TLA-CI": "1", "Origin": f"http://127.0.0.1:{port}"},
            )
            response = conn.getresponse()
            body = response.read()
            assert 200 <= response.status < 300
            return body, response.getheader("Set-Cookie", "").split(";")[0]
        finally:
            conn.close()

    try:
        for _ in range(80):
            if proc.poll() is not None:
                pytest.fail("Web service exited")
            try:
                html, _ = request("/")
                break
            except ConnectionRefusedError:
                time.sleep(0.05)
        else:
            pytest.fail("Web service did not start")
        assert b"/assets/" in html
        _, temp = request("/api/login", dict(name="owner", password=pw))
        _, cookie = request("/api/password", dict(old=pw, new=secrets.token_urlsafe(16)), temp)
        request("/api/run", {"test": False}, cookie)
        data = json.loads(request("/api/runs", cookie=cookie)[0])
        assert data["mode"] == "local"
        assert data["runs"][0]["branches"]["ta"] == "stable"
        assert data["runs"][0]["actor"] == "owner"
        assert data["catalog"][-1] == {"name": "custom", "type": "python", "path": "tools/run.py"}
        request("/api/schedule", {"daily": "05:15", "suites": ["custom"]}, cookie)
        request("/api/run", {"suites": ["custom"]}, cookie)
        updated = json.loads(request("/api/runs", cookie=cookie)[0])
        assert updated["daily_suites"] == ["custom"]
        assert updated["runs"][0]["inputs"] == [cfg["suites"][-1]]
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.mark.parametrize("role", ["build", "runner"])
def test_doctor_runs_in_configured_environment(tmp_path, role):
    path, cfg = deployment(tmp_path, "doctor")
    (tmp_path / "set_env.sh").write_text("export TEST_SETUP=1\n")
    cfg[role].update(
        python_bin=str(Path(sys.executable).parent),
        cann=str(tmp_path),
        commands=["bash"],
        packages=["PyYAML==" + yaml.__version__],
    )
    path.write_text(yaml.safe_dump(cfg))
    assert cli(path, "doctor", role).returncode == 0
    cfg[role]["packages"] = ["PyYAML==0.0"]
    path.write_text(yaml.safe_dump(cfg))
    assert cli(path, "doctor", role, check=False).returncode != 0
