# Executed on the build host, with no local compiler sources transferred.
set -eo pipefail
umask 077
run=$1
expand_home() { case "$1" in "~/"*) printf '%s/%s' "$HOME" "${1:2}" ;; *) printf '%s' "$1" ;; esac; }
python_bin=$(expand_home "$2")
test -x "$python_bin/python"
export PATH="$python_bin:$PATH" GIT_TERMINAL_PROMPT=0 MAX_JOBS=$4 CMAKE_BUILD_PARALLEL_LEVEL=$4
cann=$(expand_home "$3")
base=${11}
root="$base/slots/$6"
if [[ $6 == 0 ]]; then root="$base"; fi
out="$base/runs/$run"
mkdir -p "$root"
mkdir -p "$out/cases"
cd "$root"
exec 9>build.lock
flock -w 7200 9 || { echo "Build slot busy"; exit 75; }
trap 'echo "build.sh failed at line $LINENO" >&2' ERR

fetch() {
    local dir=$1 url=$2 branch=$3 expected=${4:-}
    if [[ ! -d $dir/.git && -d $base/$dir/.git && $root != "$base" ]]; then
        git clone -qn --local --no-hardlinks "$base/$dir" "$dir"
    fi
    if [[ ! -d $dir/.git ]]; then git init -q "$dir"; fi
    git -C "$dir" fetch --no-tags --no-recurse-submodules "$url" "$branch"
    if [[ -n $expected && $(git -C "$dir" rev-parse FETCH_HEAD) != "$expected" ]]; then
        echo "PR head changed while fetching $dir" >&2
        exit 1
    fi
    git -C "$dir" checkout -q --detach FETCH_HEAD
    git -C "$dir" diff --quiet --ignore-submodules=all HEAD --
    echo "@@ $dir $(git -C "$dir" rev-parse HEAD)"
}

fetch ir "${12}" "$7" "$8"
# setup.py patches tracked sources. Recover only the CI checkout.
if [[ -f ta/.git/tla-ci-patched ]]; then
    (cd ta && python restore_sources.py && unlink .git/tla-ci-patched)
fi
fetch ta "${13}" "$9" "${10}"
rev=$(git -C ir rev-parse HEAD)
plugin=third_party/ascend/AscendNPU-IR
git -C ta config "submodule.$plugin.update" none
if [[ ! -d ta/$plugin/.git ]]; then git clone -qn --local --no-hardlinks ir "ta/$plugin"; fi
git -C "ta/$plugin" fetch -q --no-tags "$root/ir" HEAD
git -C "ta/$plugin" checkout -q --detach "$rev"
git -C "ta/$plugin" diff --quiet HEAD --
echo "@@ stage compiler"
url=$5
payload="$out/payload"
mkdir "$payload"
if [[ -n $url ]] && curl -fsSL --retry 2 --max-time 180 "$url" -o "$out/obs.tgz"; then
    obs=$(python - "$out/obs.tgz" <<'PY' || echo invalid
import sys, tarfile, xml.etree.ElementTree as ET
with tarfile.open(sys.argv[1]) as archive:
    manifest, = (f for f in archive if f.name in ('manifest.xml', './manifest.xml'))
    project, = ET.parse(archive.extractfile(manifest)).findall("./project[@name='Ascend/AscendNPU-IR']")
    print(project.get('reversion', 'invalid'))
PY
)
    echo "@@ obs $obs"
    if [[ $obs == "$rev" ]]; then
        tar -xzf "$out/obs.tgz" -C "$payload" --no-same-owner
    fi
    unlink "$out/obs.tgz"
fi
if [[ -x $payload/bin/bishengir-compile && -x $payload/bin/bishengir-opt && -d $payload/lib ]]; then
    echo "@@ source OBS"
else
    echo "@@ source build"
    (
        cd ir
        git submodule sync
        git submodule update --init --depth 1
        git submodule status | tee "$out/submodules"
        if grep -q '^[^ ]' "$out/submodules"; then exit 1; fi
        git submodule foreach 'git diff --quiet HEAD --'
        source "$cann/set_env.sh"
        export PATH="$python_bin:$PATH"
        # Keep Ninja objects for incremental builds, collect a fresh install.
        if [[ -d build/install ]]; then mv build/install "$out/old-install"; fi
        bash build-tools/build.sh --build-type=Release -o "$PWD/build" -t -j "$MAX_JOBS" \
            --bisheng-compiler="$cann/bin" --cxx-compiler=clang++ --add-cmake-options -DLLVM_ENABLE_LLD=ON \
            --build-triton --build-torch-mlir --build-shmem-template --bishengir-publish ON
        test -x build/install/bin/bishengir-compile
        test -x build/install/bin/bishengir-opt
        test -x build/install/bin/hivmc
        compgen -G 'build/install/lib/*.bc' >/dev/null
        mv build/install "$out/source"
        ln "$out/source/bin/hivmc" "$out/source/bin/hivmc-a5"
    )
    payload="$out/source"
fi

echo "@@ stage wheel"
cd ta
# Avoid setuptools including Python modules removed since the previous build.
python - <<'PY'
import pathlib, shutil
for folder in pathlib.Path('build').glob('lib.*'):
    shutil.rmtree(folder)
PY
export TRITON_BUILD_NPUIR=OFF TRITON_ASCEND_BISHENGIR_PATH="$payload"
export TRITON_BUILD_PROTON=OFF TRITON_BUILD_TD=OFF
touch .git/tla-ci-patched
trap 'python restore_sources.py && unlink .git/tla-ci-patched' EXIT
python setup.py bdist_wheel --dist-dir "$out"
trap - EXIT
python restore_sources.py
unlink .git/tla-ci-patched
# Resolve native extension symbols before transferring a large wheel.
python - <<'PYTHON'
import ctypes
from pathlib import Path
import subprocess

library, = Path("build").glob("lib.*/triton/_C/libtriton.so")
try:
    ctypes.PyDLL(str(library))
except OSError as exc:
    subprocess.run(["c++filt"], input=str(exc), text=True)
    raise
PYTHON
test "$(git -C "$plugin" rev-parse HEAD)" = "$rev"
git -C "$plugin" diff --quiet HEAD --
git diff --quiet --ignore-submodules=all HEAD --
cd "$out"
set -- *.whl
test "$#" = 1
test -f "$1"
sha256sum "$payload/bin/bishengir-compile" | cut -d' ' -f1 > compiler.sha
echo "@@ wheel $1"
echo "@@ compiler $(cat compiler.sha)"
echo "@@ stage cases"
