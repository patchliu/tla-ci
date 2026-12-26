"""The execution agent owns transfers and device monitoring."""

import shlex
import subprocess
import sys
import threading

from .protocol import receive, send
from .transport import SSH, execute, probe


def monitor(stop, cfg, job, output):
    while not stop.is_set():
        sample = probe(cfg, job)
        if not stop.is_set():
            send(output, machine=sample)
        if stop.wait(15):
            break


def relay_command(cfg):
    if cfg["runner"]["mode"] != "bridge":
        return [sys.executable, "-u", "-m", "tla_ci", "relay"]
    # The remote ssh command starts in the build user's home directory.
    root = cfg["bridge"]["checkout"].removeprefix("~/")
    path = cfg["bridge"]["config"].removeprefix("~/")
    command = f"export TLA_CI_CONFIG={shlex.quote(path)}; "
    if not path.startswith("/"):
        command += 'export TLA_CI_CONFIG="$HOME/$TLA_CI_CONFIG"; '
    command += f"cd {shlex.quote(root)} && exec .venv/bin/python -u -m tla_ci relay"
    return ["ssh", "-T", *SSH, cfg["build"]["host"], command]


def agent(cfg):
    cmd = relay_command(cfg)
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        while True:
            message = receive(proc.stdout)
            if message.get("check"):
                send(proc.stdin, machine=probe(cfg))
            else:
                stop = threading.Event()
                sampler = threading.Thread(
                    target=monitor, args=(stop, cfg, message["task"], proc.stdin), daemon=True
                )
                sampler.start()
                result = dict(finished=True)
                try:
                    execute(message["task"], message["source"], cfg, proc.stdin)
                except Exception as exc:
                    result = dict(error=str(exc))
                finally:
                    stop.set()
                    sampler.join()
                send(proc.stdin, **result)
