"""Assemble build and device scripts with only the selected test adapters."""

import re
import shlex
from pathlib import Path

from .config import NAME, matches

PAYLOAD = Path(__file__).parent / "payload"


def build_script(suites):
    script = (PAYLOAD / "build.sh").read_text()
    for suite in suites:
        name = suite["name"]
        if "repo" in suite or "archive" in suite:
            continue
        paths = [suite["path"], *suite.get("inputs", [])]
        script += f"""cd "$root"
mkdir "$out/cases/{name}"
git -C ta archive HEAD -- {shlex.join(paths)} | tar -xf - -C "$out/cases/{name}"
"""
    return script + (PAYLOAD / "package.sh").read_text()


def test_script(suites, extras=None):
    script = (PAYLOAD / "test.sh").read_text()
    for name, digest in (extras or {}).items():
        if not matches(NAME, name) or name == "cases" or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid suite archive")
        script += f"echo '{digest}  {name}.tgz' | sha256sum -c -\ntar -xzf {name}.tgz\n"
    script += "cat > ci_plugin.py <<'PLUGIN'\n" + (PAYLOAD / "ci_plugin.py").read_text() + "\nPLUGIN\n"
    for suite in suites:
        name = suite["name"]
        if not all(matches(NAME, key) for key in (name, suite.get("archive", name))):
            raise ValueError("Invalid suite archive name")
        if suite.get("perf"):
            path = shlex.quote("cases/" + suite["archive"] + "/" + suite["path"].split("::")[0])
            script += f"cat > {path} <<'PERF'\n" + (PAYLOAD / "perf_cases.py").read_text() + "\nPERF\n"
        archive = suite.get("archive", name)
        include = int(suite.get("include_blacklist", False))
        limit = int(suite.get("case_timeout", 600))
        args = []
        for key, option in (("markers", "-m"), ("keyword", "-k")):
            if suite.get(key):
                args.extend([option, suite[key]])
        args.extend(["--", suite["path"]])
        script += f"""echo '@@ suite {name}'
rc=0
(cd "cases/{archive}" && export PYTHONPATH="$PWD/src:$PWD:$PYTHONPATH" && \
    CI_CASE_TIMEOUT={limit} CI_INCLUDE_BLACKLIST={include} TLA_RUN_PERF=0 \
    FLASH_TLA_TEST_PIPELINE={int(suite.get("pipeline", False))} python -u -m pytest -p ci_plugin \
    --continue-on-collection-errors --tb=short -q --disable-warnings --color=no {shlex.join(args)}) || rc=$?
echo "@@ exit $rc"
"""
    return script
