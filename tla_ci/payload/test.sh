set -eo pipefail
umask 077
# Resolve relative SSH paths before switching to the per-job directory.
case "$2" in /*) python_bin=$2 ;; *) python_bin=$PWD/$2 ;; esac
case "$3" in /*) cann=$3 ;; *) cann=$PWD/$3 ;; esac
test -x "$python_bin/python"
cd "$6/runs/$1"
exec 9>../../device-"$4".lock
flock -n 9 || { echo "NPU busy"; exit 75; }
echo "$5  SHA256SUMS" | sha256sum -c -
sha256sum -c SHA256SUMS
tar -xzf cases.tgz
source "$cann/set_env.sh"
export PATH="$python_bin:$PATH"
export PYTHONNOUSERSITE=1 ASCEND_RT_VISIBLE_DEVICES="$4" TRITON_CACHE_DIR="$PWD/cache" TLA_TEST_STAGE=run
unset PYTEST_ADDOPTS TRITON_NPU_COMPILER_PATH
python -m pip install --no-index --no-deps --target "$PWD/site" ./*.whl
export PYTHONPATH="$PWD/site:$PWD:${PYTHONPATH:-}"
export PATH="$PWD/site/triton/backends/ascend/bishengir/bin:$PATH"
python - <<'PY'
import hashlib
from pathlib import Path
import torch, torch_npu, triton
from triton.backends.ascend.utils import _get_npucompiler_path
base = Path.cwd() / 'site/triton'
compiler = Path(_get_npucompiler_path()[0]).resolve()
print('Triton', triton.__file__, 'NPU-IR', compiler)
if Path(triton.__file__).resolve().parent != base or not compiler.is_relative_to(base):
    raise SystemExit('Wrong wheel import path')
if hashlib.file_digest(compiler.open('rb'), 'sha256').hexdigest() != Path('compiler.sha').read_text().strip():
    raise SystemExit('Compiler SHA256 mismatch')
if not torch.npu.is_available() or torch.npu.device_count() != 1:
    raise SystemExit('NPU unavailable or device isolation failed')
torch.npu.set_device(0)
print('@@ chip', torch.npu.get_device_name(0))
PY
echo '@@ stage tests'
