"""Load a single deployment profile, independent of the working directory."""

import os
import re
from functools import cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config/example.yaml"
DEFAULT = Path.home() / ".config/tla-ci/config.yaml"
NAME = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
URL = r"https://[\w.-]+(?::\d+)?/[\w./+-]+"
REPO = rf"{URL}|git@[\w.-]+:[\w./+-]+"
PATH = r"(?:~)?/[\w./+-]+"
BRANCH = r"[\w][\w./-]*"


def profile():
    return Path(os.getenv("TLA_CI_CONFIG", str(DEFAULT))).expanduser().resolve()


def initialize():
    path = profile()
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with path.open("xb") as f:
        f.write(EXAMPLE.read_bytes())
    return path


def require(condition, key):
    if not condition:
        raise ValueError(f"Invalid or missing configuration: {key}")


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) and ".." not in value.split("/")


def fields(obj, label, required, optional=""):
    keys = set(required.split())
    require(isinstance(obj, dict) and keys <= obj.keys() <= keys.union(optional.split()), label)


def number(n, key, minimum=1, maximum=None):
    require(type(n) is int and n >= minimum and (maximum is None or n <= maximum), key)


def validate_suites(suites):
    require(isinstance(suites, list) and suites, "suites")
    archives, names, groups = set(), set(), set()
    for s in suites:
        fields(
            s,
            "suites[]",
            "name path",
            "label description default group include_blacklist inputs "
            "archive keyword repo branch markers pipeline perf case_timeout",
        )
        name = s["name"]
        require(matches(NAME, name) and name not in names and name != "cases", "suite name")
        names.add(name)
        require(isinstance(s.get("inputs", []), list), f"{name}.inputs")
        for path in [s["path"], *s.get("inputs", [])]:
            require(matches(r"[\w.][\w.\-/]*(?:::[\w.-]+)*", path), f"{name}.path")
        for k in ("default", "include_blacklist", "pipeline"):
            require(type(s.get(k, False)) is bool, f"{name}.{k}")
        for k in ("label", "description", "group", "markers", "keyword", "archive"):
            require(isinstance(s.get(k, ""), str), f"{name}.{k}")
        if s.get("default") and s.get("group"):
            require(s["group"] not in groups, "conflicting default suites")
            groups.add(s["group"])
        number(s.get("case_timeout", 600), f"{name}.case_timeout", 0)
        if "repo" in s and s["repo"] is None:
            require(not s.get("default") and "archive" not in s, f"{name}.repo")
            continue
        if "repo" in s:
            require(
                matches(REPO, s["repo"]) and matches(BRANCH, s.get("branch")) and "archive" not in s,
                f"{name}.repo",
            )
        elif "archive" not in s:
            archives.add(name)
        if "perf" in s:
            require(s["perf"] in ("dsa", "mla") and s.get("archive") == "tla_ut", f"{name}.perf")
    for s in suites:
        require("archive" not in s or s["archive"] in archives, "unknown suite archive")


def validate(cfg):
    fields(cfg, "root", "data_dir web build runner bridge suites")
    require(matches(PATH, cfg["data_dir"]), "data_dir")
    web, build, runner, bridge = (cfg[k] for k in ("web", "build", "runner", "bridge"))
    fields(web, "web", "port https_hosts")
    number(web["port"], "web.port", 1, 65535)
    require(isinstance(web["https_hosts"], list), "web.https_hosts")
    for host in web["https_hosts"]:
        require(
            matches(r"[a-z0-9][a-z0-9.-]*(?::\d{1,5})?", host)
            and (":" not in host or 1 <= int(host.split(":")[1]) <= 65535)
            and host.split(":")[0] not in ("localhost", "127.0.0.1"),
            "web.https_hosts",
        )
    common = "host python_bin cann timeout_seconds commands packages"
    fields(build, "build", common + " jobs ir ta obs_url")
    fields(runner, "runner", common + " mode work_dir device")
    fields(bridge, "bridge", "checkout config")
    for role in ("build", "runner"):
        section = cfg[role]
        require(matches(NAME, section["host"]), role + ".host")
        number(section["timeout_seconds"], role + ".timeout_seconds")
        for key, pattern in (("commands", r"[\w][\w+.\-]*"), ("packages", r"[\w][\w.-]*(?:==[\w.+-]+)?")):
            require(
                isinstance(section[key], list) and all(matches(pattern, item) for item in section[key]),
                role + "." + key,
            )
        for k in ("python_bin", "cann"):
            require(matches(PATH, section[k]), role + "." + k)
    for key in bridge:
        require(matches(PATH, bridge[key]), "bridge." + key)
    require(matches(PATH, runner["work_dir"]), "runner.work_dir")
    require(runner["mode"] in ("local", "ssh", "bridge"), "runner.mode")
    if runner["mode"] == "local":
        require(
            Path(runner["work_dir"]).expanduser().resolve() != Path(cfg["data_dir"]).expanduser().resolve(),
            "runner.work_dir must differ from data_dir",
        )
    number(runner["device"], "runner.device", 0)
    number(build["jobs"], "build.jobs")
    require(build["obs_url"] is None or matches(URL, build["obs_url"]), "build.obs_url")
    for key in ("ir", "ta"):
        src = build[key]
        fields(src, "build." + key, "repo branch pr_ref", "pr_api")
        require(matches(REPO, src["repo"]) and matches(BRANCH, src["branch"]), key + ".repo/branch")
        require(matches(r"refs/[\w./-]+\{pr\}[\w./-]*", src["pr_ref"]), key + ".pr_ref")
        require("pr_api" not in src or matches(URL, src["pr_api"]), key + ".pr_api")
    validate_suites(cfg["suites"])
    enabled = [s for s in cfg["suites"] if s.get("repo", True) is not None]
    require(enabled, "no enabled suites")
    return dict(cfg, suites=enabled)


def load(path):
    return validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


@cache
def _deployment(path):
    # Every process uses a stable profile until explicitly restarted.
    return load(path)


def config():
    return _deployment(profile())
