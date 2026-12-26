"""Check configured dependencies in the actual role environment, without installing them."""

import subprocess

from .transport import device_command

PROBE = r"""
set -e
resolve() { case "$1" in "~/"*) printf '%s/%s' "$HOME" "${1:2}" ;; *) printf '%s' "$1" ;; esac; }
python_bin=$(resolve "$1")
cann=$(resolve "$2")
shift 2
if [[ ! -f "$cann/set_env.sh" ]]; then echo "Missing $cann/set_env.sh" >&2; exit 1; fi
if [[ ! -x "$python_bin/python" ]]; then echo "Missing $python_bin/python" >&2; exit 1; fi
source "$cann/set_env.sh"
export PATH="$python_bin:$PATH"
python - "$@" <<'PYTHON'
import importlib.metadata
import shutil
import sys

failed = False
print("Python", sys.version.split()[0], sys.executable)
if sys.version_info < (3, 11):
    print("Python 3.11+ required")
    failed = True
for spec in sys.argv[1:]:
    kind, name = spec.split(":", 1)
    if kind == "command":
        found = shutil.which(name)
    else:
        package, _, expected = name.partition("==")
        try:
            found = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            found = None
        if expected and found != expected:
            failed = True
    print(name, found or "MISSING")
    if not found:
        failed = True
sys.exit(int(failed))
PYTHON
"""


def check(cfg, role):
    env = cfg[role]
    args = [env["python_bin"], env["cann"]]
    args.extend("command:" + tool for tool in env["commands"])
    args.extend("package:" + package for package in env["packages"])
    if role == "runner":
        cmd = device_command(env, PROBE, *args)
    else:
        cmd = ["bash", "-c", PROBE, "ci", *args]
    result = subprocess.run(cmd, timeout=90, stdin=subprocess.DEVNULL)
    if result.returncode:
        raise ValueError(f"{role} dependency check failed")
