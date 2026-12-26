"""Run inside the TA snapshot with its own inputs and precision checks."""

import os
import re
import subprocess
import time
from statistics import median

import pytest


def exclusive():
    device = os.environ["ASCEND_RT_VISIBLE_DEVICES"]
    proc = subprocess.run(["npu-smi", "info"], capture_output=True, text=True, timeout=20)
    pids = set(re.findall(rf"^\|\s*{re.escape(device)}\s*\|\s*(\d+)\s*\|", proc.stdout, re.MULTILINE))
    assert not pids - {str(os.getpid())}, "NPU busy during profiling"
    return proc.returncode == 0 and pids == {str(os.getpid())}


def measure(torch, call, record_property):
    for _ in range(5):
        call()
    torch.npu.synchronize()
    verified = exclusive()
    timings, wall = [], []
    start, end = (torch.npu.Event(enable_timing=True) for _ in range(2))
    for _ in range(3):
        for _ in range(20):
            start.record()
            call()
            end.record()
            end.synchronize()
            timings.append(start.elapsed_time(end) * 1000)
        for _ in range(10):
            begin = time.perf_counter_ns()
            call()
            torch.npu.synchronize()
            wall.append((time.perf_counter_ns() - begin) / 1000)
        verified = exclusive() and verified
    assert min(timings) > 0
    record_property(
        "ci_metrics",
        dict(
            device_us=median(timings),
            wall_us=median(wall),
            samples=len(timings),
            exclusive=verified,
            method="event_v1",
        ),
    )


@pytest.mark.parametrize("heads", [16, 32, 64, 128])
def test_dsa(npu_runtime, heads, record_property):
    from pathlib import Path

    from kernels.dsa import test_dsa as dsa
    from kernels.utils import load_kernel, passed

    dsa.torch, dsa.torch_npu = npu_runtime
    kernel = load_kernel(Path(dsa.__file__).with_name("dsa_kernel.py"))
    with dsa.accuracy_case(kernel, heads, dsa.SEED, "normal", "tla") as (calls, checks):
        assert passed(checks), checks
        measure(dsa.torch, calls["tla"], record_property)


@pytest.mark.parametrize("case,family", [("full", "normal"), ("ragged", "peaked")])
def test_mla(npu_runtime, case, family, record_property):
    from pathlib import Path

    from kernels.mla import test_mla as mla
    from kernels.utils import load_kernel

    kernel = load_kernel(Path(mla.__file__).with_name("mla.py"))
    call = mla._prepare(kernel, case, family, 1103)
    measure(npu_runtime[0], call, record_property)
