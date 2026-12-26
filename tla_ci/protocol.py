"""Line-delimited JSON over the agent's local pipe or SSH connection."""

import json
import threading

_send_lock = threading.Lock()


def send(stream, **message):
    with _send_lock:
        print(json.dumps(message), file=stream, flush=True)


def receive(stream):
    line = stream.readline()
    if not line:
        raise EOFError("中转连接已断开")
    return json.loads(line)
