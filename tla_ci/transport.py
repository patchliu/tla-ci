"""Transfer verified inputs and run the same device script in each topology."""

import re
import shlex
import subprocess
from pathlib import Path

from . import machines, storage
from .config import PATH, matches
from .pipeline import run_command
from .protocol import send
from .scripts import test_script

SSH = ["-oBatchMode=yes", "-oConnectTimeout=25", "-oServerAliveInterval=30", "-oServerAliveCountMax=5"]


def device_command(runner, script, *args):
    cmd = ["bash", "-c", script, "ci", *map(str, args)]
    if runner["mode"] == "local":
        return cmd
    return ["ssh", *SSH, runner["host"], shlex.join(cmd)]


def device_path(runner, key):
    path = runner[key]
    if runner["mode"] == "local":
        return str(Path(path).expanduser())
    # SSH and SFTP both start in the remote account's home directory.
    return path.removeprefix("~/")


def probe(cfg, job=None):
    runner = cfg["runner"]
    device = job["device"] if job else runner["device"]
    script = "LC_ALL=C npu-smi info || exit 1"
    if job:
        if not re.fullmatch(storage.ID, job["id"]):
            raise ValueError("Invalid job")
        script += '; stat -c "wheel-bytes=%s" "$1"/runs/"$2"/*.whl 2>/dev/null || true'
    command = device_command(runner, script, device_path(runner, "work_dir"), job["id"] if job else "")
    try:
        proc = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=12
        )
        if proc.returncode == 0:
            sample = machines.parse_device(proc.stdout, device)
            size = re.search(r"^wheel-bytes=(\d+)$", proc.stdout, re.MULTILINE)
            if size and job:
                sample.update(job=job["id"], transferred=int(size[1]))
            return sample
    except (subprocess.TimeoutExpired, OSError):
        pass
    return dict(device=device, online=False)


def transfer(cfg, source, target, files):
    runner = cfg["runner"]
    dest = f"{device_path(runner, 'work_dir')}/runs/{target}"
    paths = [f"{source}/{path}" for path in files]
    if runner["mode"] == "local":
        if Path(dest).resolve() == (Path(source) / target).resolve():
            raise ValueError("runner.work_dir must differ from data_dir")
        return ["cp", *paths, dest + "/"]
    cmd = ["scp", *SSH]
    if runner["mode"] == "bridge":
        cmd.append("-3")
        paths = [cfg["build"]["host"] + ":" + path for path in paths]
    return [*cmd, *paths, runner["host"] + ":" + dest + "/"]


def execute(data, source, cfg, output):
    runner = cfg["runner"]
    target = data["id"]
    origin = data.get("build_id", target)
    if (
        not all(re.fullmatch(storage.ID, s) for s in (origin, target))
        or not matches(PATH, source)
        or not source.startswith("/")
    ):
        raise ValueError("Invalid job path")
    if not re.fullmatch(storage.WHEEL, data["wheel"]) or not re.fullmatch("[a-f0-9]{64}", data["digest"]):
        raise ValueError("Invalid artifact")
    if data["device"] != runner["device"]:
        raise ValueError("Device changed after submission")
    names = [data["wheel"], "cases.tgz", "SHA256SUMS", "compiler.sha"]
    extras = data.get("extras", {})
    files = [f"{origin}/{name}" for name in names] + [f"{target}/{name}.tgz" for name in extras]
    script = test_script(data["inputs"], extras)

    def run(cmd):
        run_command(cmd, runner["timeout_seconds"], lambda line: send(output, line=line))

    base = device_path(runner, "work_dir")
    copy = transfer(cfg, source, target, files)
    run(device_command(runner, 'umask 077; mkdir -p "$1/runs" && mkdir "$1/runs/$2"', base, target))
    run(copy)
    send(output, line="@@ stage verify\n")
    run(
        device_command(
            runner,
            script,
            target,
            device_path(runner, "python_bin"),
            device_path(runner, "cann"),
            data["device"],
            data["digest"],
            base,
        )
    )
