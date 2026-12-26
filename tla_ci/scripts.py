"""Assemble build and device scripts with only the selected test adapters."""

import re
import shlex
from pathlib import Path

from .config import NAME, matches, targets, validate_entry

PAYLOAD = Path(__file__).parent / "payload"


def build_script(suites, selected=None):
    script = (PAYLOAD / "build.sh").read_text()
    return script + archive_script(suites, selected) + (PAYLOAD / "package.sh").read_text()


def archive_script(suites, selected=None):
    script = ""
    required = {s.get("archive", s["name"]) for s in (suites if selected is None else selected)}
    for suite in suites:
        name = suite["name"]
        if "repo" in suite or "archive" in suite:
            continue
        # Pytest node IDs select tests, but Git archives only the underlying files.
        paths = dict.fromkeys([t.split("::", 1)[0] for t in targets(suite)] + suite.get("inputs", []))
        archive = f"""mkdir "$out/cases/{name}"
git -C ta archive HEAD -- {shlex.join(paths)} | tar -xf - -C "$out/cases/{name}"
"""
        script += 'cd "$root"\n'
        if name in required:
            script += archive
        else:
            # Keep other available suites for replay, without requiring paths from other branches.
            check = " && ".join(
                f"git -C ta cat-file -e {shlex.quote('HEAD:' + path)} 2>/dev/null" for path in paths
            )
            script += f"""if {check}; then
{archive}else
    echo "Optional snapshot unavailable: {name}"
fi
"""
    return script


def test_script(suites, extras=None):
    script = (PAYLOAD / "test.sh").read_text()
    for name, digest in (extras or {}).items():
        if not matches(NAME, name) or name == "cases" or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid suite archive")
        script += f"echo '{digest}  {name}.tgz' | sha256sum -c -\ntar -xzf {name}.tgz\n"
    return script + suite_script(suites)


def suite_script(suites):
    """Run against an unpacked cases/ tree in the prepared device environment."""
    script = "ci_root=$PWD\n"
    for name in ("ci_plugin", "entry"):
        script += f"cat > {name}.py <<'PAYLOAD'\n" + (PAYLOAD / f"{name}.py").read_text() + "\nPAYLOAD\n"
    for suite in suites:
        validate_entry(suite)
        name = suite["name"]
        if not all(matches(NAME, key) for key in (name, suite.get("archive", name))):
            raise ValueError("Invalid suite archive name")
        if suite.get("perf"):
            path = shlex.quote("cases/" + suite["archive"] + "/" + suite["path"].split("::")[0])
            script += f"cat > {path} <<'PERF'\n" + (PAYLOAD / "perf_cases.py").read_text() + "\nPERF\n"
        archive = suite.get("archive", name)
        include = int(suite.get("include_blacklist", False))
        limit = int(suite.get("case_timeout", 600))
        kind = suite.get("type", "pytest")
        if kind == "pytest":
            args = []
            for key, option in (("markers", "-m"), ("keyword", "-k")):
                if suite.get(key):
                    args.extend([option, suite[key]])
            args.extend(["--", *targets(suite)])
            command = (
                "python -u -m pytest -p ci_plugin --continue-on-collection-errors "
                "--tb=short -q --disable-warnings --color=no " + shlex.join(args)
            )
        else:
            command = 'python -u "$ci_root/entry.py" ' + shlex.join(
                [kind, suite["path"], *suite.get("args", [])]
            )
        script += f"""echo '@@ suite {name}'
rc=0
(
    cd "cases/{archive}" || exit 2
    export PYTHONPATH="$PWD/src:$PWD:$ci_root:${{PYTHONPATH:-}}"
    export CI_CASE_TIMEOUT={limit} CI_INCLUDE_BLACKLIST={include} TLA_RUN_PERF=0
    export FLASH_TLA_TEST_PIPELINE={int(suite.get("pipeline", False))}
    {command}
) || rc=$?
echo "@@ exit $rc"
"""
    return script
