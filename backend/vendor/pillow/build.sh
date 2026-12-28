#!/usr/bin/env bash
# Reproducible build of the patched Pillow wheel pinned in backend/requirements.lock.
#
# Pillow 13.0.0 (the latest release) is affected by CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9; the upstream fix
# (commit f1d7ae1, PR #10641) is not released yet. The fix changes only src/_imagingmath.c, which builds the
# self-contained module PIL._imagingmath (links libm/libc only). This script therefore takes the OFFICIAL PyPI
# wheel and replaces only that module with one compiled from the official sdist plus the verbatim upstream patch,
# with the same compiler image upstream used (cibuildwheel 4.3.1's pinned manylinux_2_28 image). Every other file
# keeps upstream's bytes. The result is labelled with a PEP 440 local version (13.0.0+revclyra.1) so it is never
# mistaken for the upstream artifact.
#
# Run from the repository root (output: backend/vendor/wheels/):
#   docker run --rm -v "$PWD/backend/vendor:/vendor" \
#     quay.io/pypa/manylinux_2_28_x86_64@sha256:4131ddd7acb9c6c966af02fe7e71edc51e078c2d41f475966697676430bfa2ae \
#     bash /vendor/pillow/build.sh
# The wheel is byte-for-byte reproducible: rerunning must give the SHA-256 recorded in requirements.lock.
set -euo pipefail

BASE_VERSION=13.0.0
LOCAL_LABEL=revclyra.1
TAG=cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64
SDIST_URL=https://files.pythonhosted.org/packages/ce/a4/9cc30690a394a8305e8be4c9036aa16d0dfddadd09079860b582f562496d/pillow-13.0.0.tar.gz
SDIST_SHA256=cdcd1ba258178f7356d74170c9a81ba4eab6a5d55748bc402a5a2a6fe6be3510
WHEEL_URL=https://files.pythonhosted.org/packages/e6/99/fdf65cc539e266ab93546c261bdf98411fe165c6e4e13f9dbf597097192b/pillow-13.0.0-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl
WHEEL_SHA256=42d63be3af4f9b951b199b0a9d23365d37ab14687e6d77b74940432c8515c4ca
PATCH=/vendor/pillow/CVE-2026-137940-f1d7ae1.patch
PATCH_SHA256=f54824ffdc1b8a24769c98a1c9d4b990af35a4d92fc96c9259e5f8a9a1569be9
OUT=/vendor/wheels
PY=/opt/python/cp312-cp312/bin/python
MODULE=PIL/_imagingmath.cpython-312-x86_64-linux-gnu.so

[ "$(gcc -dumpfullversion)" = "14.2.1" ] || { echo "unexpected compiler; use the pinned manylinux image" >&2; exit 1; }
work=$(mktemp -d)
cd "$work"
curl -fsSL -o sdist.tar.gz "$SDIST_URL"
curl -fsSL -o upstream.whl "$WHEEL_URL"
echo "$SDIST_SHA256  sdist.tar.gz" | sha256sum -c -
echo "$WHEEL_SHA256  upstream.whl" | sha256sum -c -
echo "$PATCH_SHA256  $PATCH" | sha256sum -c -

# Upstream compiled in /project with Python's sysconfig flags (setuptools build_ext); the same path keeps the
# debug information identical too.
compile() {  # $1 = source tree, $2 = output .so
    (cd "$1" && gcc -pthread -fno-strict-overflow -Wsign-compare -DNDEBUG -g -O3 -Wall -fPIC \
        -I"$($PY -c 'import sysconfig; print(sysconfig.get_paths()["include"])')" \
        -c src/_imagingmath.c -o "$work/m.o")
    gcc -pthread -shared "$work/m.o" -lm -o "$2"
}
sections() { for s in .text .rodata .data .dynsym; do objcopy -O binary --only-section=$s "$1" "$work/s.bin"; sha256sum < "$work/s.bin"; done; }

rm -rf /project && mkdir /project
tar -xzf sdist.tar.gz -C /project --strip-components=1
mkdir upstream && (cd upstream && $PY -m zipfile -e ../upstream.whl .)

# 1. Toolchain check: the UNPATCHED source must reproduce upstream's module (code, data, symbols).
compile /project reference.so
if [ "$(sections reference.so)" != "$(sections "upstream/$MODULE")" ]; then
    echo "toolchain does not reproduce upstream PIL._imagingmath; refusing to build" >&2; exit 1
fi
echo "reference build reproduces upstream PIL._imagingmath"

# 2. Apply the verbatim upstream fix (it also adds upstream's regression test to the sdist's Tests/).
(cd /project && patch -p1 --forward < "$PATCH")
compile /project patched.so
[ "$(sections patched.so)" != "$(sections reference.so)" ] || { echo "patch changed nothing" >&2; exit 1; }

# 3. Rebuild the wheel: upstream entries in upstream order and timestamps, patched module, new version label.
mkdir -p "$OUT"
$PY - "$work/upstream.whl" "$work/patched.so" "$OUT" "$BASE_VERSION" "$LOCAL_LABEL" "$TAG" "$PATCH_SHA256" "$WHEEL_SHA256" <<'EOF'
import base64, hashlib, sys, zipfile
src, so_path, out, base, label, tag, patch_sha, wheel_sha = sys.argv[1:]
version = f"{base}+{label}"
old_info, new_info = f"pillow-{base}.dist-info/", f"pillow-{version}.dist-info/"
module = "PIL/_imagingmath.cpython-312-x86_64-linux-gnu.so"
provenance = (
    f"Patched build of Pillow {base} (local version {version}).\n"
    f"Base wheel: pillow-{base}-{tag}.whl sha256={wheel_sha} (PyPI)\n"
    "Changed file: PIL/_imagingmath.cpython-312-x86_64-linux-gnu.so, rebuilt from the PyPI sdist with\n"
    f"upstream commit f1d7ae17507a9131ee5f7599dd045a6ef4d40e08 (PR #10641) applied, patch sha256={patch_sha}.\n"
    "Fixes: CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9. Recipe: backend/vendor/pillow/build.sh (RevClyra).\n"
).encode()
target = f"{out}/pillow-{version}-{tag}.whl"
records = []
with zipfile.ZipFile(src) as zin, zipfile.ZipFile(target, "w") as zout:
    def write(info, name, data):
        new = zipfile.ZipInfo(name, date_time=info.date_time)
        new.external_attr, new.compress_type, new.create_system = info.external_attr, info.compress_type, 3
        zout.writestr(new, data, compresslevel=9)
        if not name.endswith(("/RECORD", "/")):  # RECORD lists files only, not directory entries
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            records.append(f"{name},sha256={digest},{len(data)}")
    replaced = 0
    for info in zin.infolist():
        name, data = info.filename, zin.read(info)
        if name == module:
            data, replaced = open(so_path, "rb").read(), replaced + 1
        if name.startswith(old_info):
            name = new_info + name[len(old_info):]
            if name.endswith("/METADATA"):
                assert data.count(f"\nVersion: {base}\n".encode()) == 1
                data = data.replace(f"\nVersion: {base}\n".encode(), f"\nVersion: {version}\n".encode())
            if name.endswith("/RECORD"):
                record_info = info
                continue
        write(info, name, data)
    assert replaced == 1, "module not found in upstream wheel"
    write(record_info, new_info + "REVCLYRA_PATCHES", provenance)
    write(record_info, new_info + "RECORD", ("\n".join(records + [new_info + "RECORD,,"]) + "\n").encode())
print(target)
EOF
wheel="$OUT/pillow-$BASE_VERSION+$LOCAL_LABEL-$TAG.whl"
auditwheel show "$wheel" | grep -q 'manylinux_2_28_x86_64' || { echo "wheel is not manylinux_2_28 compatible" >&2; exit 1; }
sha256sum "$wheel"
