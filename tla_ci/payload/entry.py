"""Run one script as one CI case. Script output cannot emit protocol events."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path


def emit(**row):
    print("@@ event", json.dumps(row), flush=True)


def run(kind, path, *args):
    start = time.monotonic()
    emit(collected=1)
    emit(current=path)
    result = "error"
    tail = ""
    timeout = int(os.environ["CI_CASE_TIMEOUT"])
    expired = threading.Event()
    try:
        entry = Path(path).resolve(strict=True)
        if not entry.is_relative_to(Path.cwd()) or not entry.is_file():
            raise ValueError("Script must be a file in the case snapshot")
        command = [sys.executable, "-u"] if kind == "python" else ["bash"]
        with subprocess.Popen(
            [*command, str(entry), *args],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        ) as process:

            def stop():
                expired.set()
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

            timer = threading.Timer(timeout, stop)
            if timeout:
                timer.start()
            try:
                for line in process.stdout:
                    print("|", line.rstrip("\n"), flush=True)
                    tail = (tail + line)[-8000:]
                code = process.wait()
            finally:
                timer.cancel()
            if expired.is_set():
                tail += f"\nTimeout expired after {timeout}s"
            elif code < 0:
                tail += f"\nTerminated by signal {-code}"
            else:
                result = "failed" if code else "passed"
                if code:
                    tail += f"\nScript exited {code}"
    except (OSError, ValueError) as error:
        tail = str(error)
    emit(
        node=path,
        result=result,
        seconds=time.monotonic() - start,
        detail=tail if result != "passed" else "",
    )
    return {"passed": 0, "failed": 1, "error": 2}[result]


if __name__ == "__main__":
    sys.exit(run(*sys.argv[1:]))
