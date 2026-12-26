"""Builder side of the device queue. Only the relay writes job results."""

import json
import select
import sys
import time

from . import machines
from . import storage as store
from .pipeline import Run
from .protocol import receive, send


def collect(job):
    send(sys.stdout, task=job.data, source=str(store.ROOT / "runs"))
    for line in sys.stdin:
        event = json.loads(line)
        if "machine" in event:
            machines.save("runner", event["machine"])
            continue
        if "error" in event:
            raise RuntimeError(event["error"])
        if event.get("finished"):
            return
        job.line(event["line"])
    raise EOFError("中转连接已断开")


def relay():
    """Only reserve when the agent can reach the runner."""
    store.recover("ci")
    next_probe = 0
    while True:
        with store.db() as con:
            pending = (
                store.limits(con)["ci"]
                and con.execute("SELECT 1 FROM runs WHERE queue='ci' AND status='queued'").fetchone()
            )
        if pending or time.monotonic() >= next_probe:
            send(sys.stdout, check=True)
            sample = receive(sys.stdin)["machine"]
            machines.save("runner", sample)
            next_probe = time.monotonic() + 60
            if pending and sample.get("online"):
                data = store.reserve("ci", 0)
                if data:
                    Run(data).run(collect)
                    continue
        # No unsolicited input is expected. EOF releases the relay lock on disconnect.
        if select.select([sys.stdin], [], [], 10)[0]:
            return
