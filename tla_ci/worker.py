"""Build queue and daily schedule."""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import machines
from . import storage as store
from .config import config
from .pipeline import Run


def workers():
    store.recover("build")
    live = {}
    previous = None
    next_probe = 0
    daily_checked = None
    with ThreadPoolExecutor(max_workers=store.LIMITS["build"]) as pool:
        while True:
            try:
                if time.monotonic() >= next_probe:
                    next_probe = time.monotonic() + 14
                    try:
                        previous = machines.sample_builder(previous)
                    except (OSError, ValueError, KeyError) as exc:
                        print("Machine status unavailable", exc, file=sys.stderr, flush=True)
                daily = store.daily()
                today = time.strftime("%Y%m%d")
                if daily and daily_checked != today and time.strftime("%H:%M") >= daily:
                    try:
                        store.enqueue("daily", config(), {"suites": store.daily_selection()})
                    except ValueError as error:
                        # A removed suite must not starve unrelated queued builds.
                        print("Daily suite selection invalid:", error, file=sys.stderr, flush=True)
                    daily_checked = today
                for slot in store.build_slots():
                    if slot in live:
                        if not live[slot].done():
                            continue
                        live.pop(slot).result()
                    task = store.reserve("build", slot)
                    if task:
                        live[slot] = pool.submit(Run(task).run)
            except Exception as exc:
                print(exc, file=sys.stderr, flush=True)
            time.sleep(2)
