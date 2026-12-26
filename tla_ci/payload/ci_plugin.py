"""Emit one record per pytest node, including setup/teardown failures."""

import faulthandler
import json
import os
import sys

import pytest

# Keep the original stderr descriptor before pytest redirects it for each test.
trace_fd = os.dup(sys.__stderr__.fileno())
pending = {}
excluded = set()
limit = int(os.environ.get("CI_CASE_TIMEOUT", "600"))


def emit(**record):
    # Capture from the terminal stream even when pytest captures test output.
    print("\n@@ event", json.dumps(record, ensure_ascii=False), file=sys.__stdout__, flush=True)


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    if os.environ.get("CI_INCLUDE_BLACKLIST") == "1" and "blacklist" in sys.modules:
        blacklist = sys.modules["blacklist"].BLACKLIST
        excluded.update(blacklist)
        blacklist.clear()
        emit(enabled=sorted(excluded))


def pytest_collection_modifyitems(config, items):
    # pytest -k is a substring search and also matches test_runtime_*.
    if config.option.keyword != "test_run":
        return
    keep, excluded_items = [], []
    for item in items:
        name = getattr(item, "originalname", None) or item.name
        if name == "test_run" or name.startswith("test_run_"):
            keep.append(item)
        else:
            excluded_items.append(item)
    if excluded_items:
        config.hook.pytest_deselected(items=excluded_items)
        items[:] = keep


def pytest_collection_finish(session):
    emit(collected=len(session.items))


def pytest_collectreport(report):
    if report.failed:
        emit(node=report.nodeid or "collection", result="error", detail=str(report.longrepr)[-12000:])


def pytest_runtest_logstart(nodeid, location):
    emit(current=nodeid)
    if limit > 0:
        # Native device calls can block Python signal handlers indefinitely.
        faulthandler.dump_traceback_later(limit, exit=True, file=trace_fd)


def pytest_runtest_logfinish(nodeid, location):
    if limit > 0:
        faulthandler.cancel_dump_traceback_later()


def pytest_runtest_logreport(report):
    node = report.nodeid
    path = "/" + node.split("::")[0]
    rec = pending.setdefault(
        node,
        dict(node=node, seconds=0, result="passed", listed=any(path.endswith("/" + f) for f in excluded)),
    )
    rec["seconds"] += report.duration
    if report.when == "call" and report.passed:
        metrics = dict(report.user_properties).get("ci_metrics")
        if metrics:
            rec["metrics"] = metrics
    if report.failed:
        rec.update(
            result="failed" if report.when == "call" else "error", detail=str(report.longrepr)[-12000:]
        )
    elif report.skipped and rec["result"] == "passed":
        rec.update(result="skipped", detail=str(report.longrepr)[-1500:])
    if report.when == "teardown":
        emit(**pending.pop(node))


def pytest_unconfigure(config):
    os.close(trace_fd)
