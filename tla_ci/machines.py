"""Low-frequency host samples. Keep only the latest reading per host."""

import json
import os
import re
import time
from pathlib import Path

from . import storage as store


def save(host, value):
    with store.db(True) as con:
        con.execute(
            "INSERT OR REPLACE INTO settings VALUES(?,?)",
            ("machine_" + host, json.dumps(dict(value, at=time.time()))),
        )


def latest():
    with store.db() as con:
        return {
            key[8:]: json.loads(value)
            for key, value in con.execute(
                "SELECT key,value FROM settings WHERE key IN ('machine_builder','machine_runner')"
            )
        }


def sample_builder(previous):
    fields = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    total, idle = sum(fields), fields[3] + fields[4]
    mem = {
        s[0].rstrip(":"): int(s[1])
        for s in (line.split() for line in Path("/proc/meminfo").read_text().splitlines())
        if s[0] in ("MemTotal:", "MemAvailable:")
    }
    cpu = None
    if previous and total > previous[0]:
        cpu = round(100 * (1 - (idle - previous[1]) / (total - previous[0])))
    save(
        "builder",
        dict(
            cpu=cpu,
            cores=os.cpu_count(),
            load=round(os.getloadavg()[0], 1),
            used=round((mem["MemTotal"] - mem["MemAvailable"]) / 1024),
            total=round(mem["MemTotal"] / 1024),
        ),
    )
    return total, idle


def parse_device(text, device):
    lines = text.splitlines()
    for index, line in enumerate(lines[:-1]):
        columns = [field.strip() for field in line.split("|")]
        if len(columns) < 6 or columns[1] != str(device) or not columns[2].startswith("Ascend"):
            continue
        detail = lines[index + 1].split("|")
        if len(detail) < 5:
            continue
        match = re.fullmatch(r"\s*(\d+)\s+\d+\s*/\s*\d+\s+(\d+)\s*/\s*(\d+)\s*", detail[-2])
        if match:
            utilization, used, capacity = map(int, match.groups())
            return dict(
                device=device,
                chip=columns[2],
                health=columns[3],
                utilization=utilization,
                used=used,
                total=capacity,
                online=True,
            )
    return dict(device=device, online=True, unavailable=True)
