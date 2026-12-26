"""Run the actual snapshot and test scripts on a small, hardware-independent repository."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tla_ci import config, pipeline, scripts, storage


@pytest.fixture
def instance(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "ROOT", tmp_path / "data")
    storage.init()
    return config.load(config.EXAMPLE)


def test_directory_and_listing(tmp_path, instance):
    path = tmp_path / "test.yaml"
    path.write_text(yaml.safe_dump(dict(instance, suite_dir="suites.d")))
    directory = tmp_path / "suites.d"
    with pytest.raises(ValueError, match="suite_dir"):
        config.load(path)
    directory.mkdir()
    (directory / "b.yml").write_text("name: smoke\ntype: bash\npath: run.sh\n")
    (directory / "a.yaml").write_text("name: focused\narchive: tla_ut\ntargets: [tests/a.py, tests/b.py]\n")
    (directory / "other.txt").write_text("ignored")
    result = subprocess.run(
        [sys.executable, "-m", "tla_ci", "--config", str(path), "suites"],
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.index("focused [pytest]") < result.stdout.index("smoke [bash]")
    assert "tests/b.py" in result.stdout
    (directory / "duplicate.yaml").write_text("name: tla_ut\npath: tests\n")
    with pytest.raises(ValueError, match="suite name"):
        config.load(path)


@pytest.mark.parametrize(
    "entry",
    [
        {"targets": []},
        {"targets": ["t.py", "t.py"]},
        {"targets": ["t.py", "../a.py"]},
        {"path": "t.py", "targets": ["t.py"]},
        {"path": "run.py", "type": "command"},
        {"type": "python", "path": "run.py", "markers": "smoke"},
        {"type": "bash", "path": "run.sh", "args": "--check"},
        {"type": "bash", "path": "run.sh", "args": ["x\ny"]},
        {"type": "python", "path": "../x.py"},
        {"path": "test.py", "args": ["--bad"]},
    ],
)
def test_invalid_entries(entry):
    with pytest.raises(ValueError):
        config.validate_suites([dict(entry, name="bad")])


def run_snapshot(root, cfg, files, names):
    repo = root / "ta"
    repo.mkdir()
    for name, content in files.items():
        file = repo / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(content)
    for cmd in [
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=CI", "-c", "user.email=test@example.org", "commit", "-qm", "fixture"],
    ]:
        subprocess.run(["git", *cmd], cwd=repo, check=True)
    task = storage.enqueue("cli", cfg, {"suites": names})
    task.update(queue="ci")
    job = pipeline.Run(task)
    (job.folder / "cases").mkdir()
    script = 'set -eo pipefail\nroot="$1"\nout="$2"\n' + scripts.archive_script(
        cfg["suites"], task["inputs"]
    )
    script += 'cd "$out"\n' + scripts.suite_script(task["inputs"])
    proc = subprocess.run(
        ["bash", "-c", script, "ci", str(root), str(job.folder)],
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
        env=dict(
            os.environ,
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
            PATH=str(Path(sys.executable).parent) + ":" + os.environ["PATH"],
        ),
    )

    def replay(run):
        for line in proc.stdout.splitlines(keepends=True):
            run.line(line)

    job.run(replay)
    return job, storage.records(task["id"])


def test_selected_targets_and_script_args(tmp_path, instance):
    # The two remaining nodes deliberately fail if the selection broadens.
    cfg = config.validate(
        dict(
            instance,
            suites=[
                dict(
                    name="subset",
                    targets=["tests/test_a.py::test_item[small]", "tests/test_b.py::test_run"],
                ),
                dict(
                    name="python_check", type="python", path="ci/check.py", args=["a b", "$HOME", "one;two"]
                ),
                dict(name="shell_check", type="bash", path="ci/run.sh", args=["a b"]),
                dict(name="not_selected", type="bash", path="ci/other.sh"),
                dict(name="other_branch", type="python", path="missing.py"),
            ],
        )
    )
    job, rows = run_snapshot(
        tmp_path,
        cfg,
        {
            "tests/test_a.py": """import pytest

@pytest.mark.parametrize("x", ["small","large"])
def test_item(x):
    assert x == "small"
""",
            "tests/test_b.py": "def test_run(): pass\ndef test_extra(): assert False\n",
            "ci/check.py": "import sys\nassert sys.argv[1:]==['a b','$HOME','one;two']\nprint('@@ suite unrelated')\n",
            "ci/run.sh": 'test "$1" = "a b"\n',
            "ci/other.sh": "exit 99\n",
        },
        ["shell_check", "subset", "python_check"],
    )
    assert job.data["status"] == "passed", job.path.read_text()
    assert job.data["counts"] == {"passed": 4}
    assert [r["id"] for r in rows] == [
        "subset/tests/test_a.py::test_item[small]",
        "subset/tests/test_b.py::test_run",
        "python_check/ci/check.py",
        "shell_check/ci/run.sh",
    ]
    assert set(job.data["suites"]) == {"subset", "python_check", "shell_check"}


@pytest.mark.parametrize(
    ("body", "result", "status", "message"),
    [
        ("echo 'check failed'; exit 11", "failed", "failed", "check failed"),
        ("sleep 10", "error", "error", "Timeout expired"),
    ],
)
def test_script_failure_and_timeout(tmp_path, instance, body, result, status, message):
    cfg = config.validate(
        dict(
            instance,
            suites=[
                dict(name="check", type="bash", path="run.sh", case_timeout=1),
                dict(name="next", type="python", path="pass.py"),
            ],
        )
    )
    job, rows = run_snapshot(tmp_path, cfg, {"run.sh": body, "pass.py": "print('ok')"}, ["check", "next"])
    assert job.data["status"] == status
    assert [r["result"] for r in rows] == [result, "passed"]
    assert message in rows[0]["detail"]


def test_snapshot_and_baseline(instance):
    suite = dict(name="custom", archive="tla_ut", targets=["test_one.py"])
    instance["suites"].append(suite)
    first = storage.enqueue("web", instance, {"suites": ["custom"]})
    first.update(complete=True, status="passed", ended=1, artifact={"size": 1})
    with storage.db(True) as db:
        storage.put(db, first)
    suite["targets"] = ["test_two.py"]
    replay = storage.enqueue("cli", instance, {"build_id": first["id"]})
    assert replay["inputs"][0]["targets"] == ["test_one.py"]
    assert storage.reserve("ci", 0)["baseline"] == first["id"]
    storage.recover("ci")
    current = storage.enqueue("web", instance, {"build_id": first["id"], "suites": ["custom"]})
    assert current["inputs"][0]["targets"] == ["test_two.py"]
    assert storage.reserve("ci", 0)["baseline"] is None
    with pytest.raises(ValueError, match="pytest"):
        storage.enqueue(
            "web", instance, {"build_id": first["id"], "suites": ["custom"], "case_path": "file.py"}
        )
