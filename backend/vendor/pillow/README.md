# Patched Pillow 13.0.0 (CVE-2026-137940)

`backend/vendor/wheels/pillow-13.0.0+revclyra.1-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl` is
pinned in `backend/requirements.lock` instead of the PyPI release `pillow==13.0.0`.

**Why:** Pillow 13.0.0, the latest release, is affected by CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9: ImageMath integer
divide and modulo of `INT32_MIN` by `-1` raise a hardware divide exception and kill the process (`SIGFPE`). The
input can come from a crafted 32-bit signed TIFF. Upstream fixed it in commit
`f1d7ae17507a9131ee5f7599dd045a6ef4d40e08` (PR #10641, merged to `main` on 2026-11-27), but has not released it yet.

**What changed relative to the PyPI wheel** (`sha256:42d63be3...c4ca`): only
`PIL/_imagingmath.cpython-312-x86_64-linux-gnu.so`, rebuilt from the PyPI sdist (`sha256:cdcd1ba2...3510`) with
the verbatim upstream commit (`CVE-2026-137940-f1d7ae1.patch`) applied. The fix lives entirely in
`src/_imagingmath.c`, a self-contained module that links only `libm`/`libc`. The other 141 wheel entries keep
upstream's bytes. `METADATA` carries the PEP 440 local version `13.0.0+revclyra.1`, the regenerated `RECORD` lists
every file's hash, and `REVCLYRA_PATCHES` records this provenance.

**How it is built** (`build.sh`, in the manylinux_2_28 image cibuildwheel 4.3.1 pins, the one upstream used for
13.0.0 with GCC 14.2.1):

1. Download the PyPI sdist and wheel, then verify their SHA-256 and the patch's SHA-256.
2. Compile the **unpatched** module with Python's sysconfig flags in `/project`. The build stops unless its code,
   data and symbol sections are identical to upstream's module.
3. Apply the patch, compile again, and replace that one file in the wheel. The rest of the wheel keeps upstream
   order and timestamps.

```
docker run --rm -v "$PWD/backend/vendor:/vendor" \
  quay.io/pypa/manylinux_2_28_x86_64@sha256:4131ddd7acb9c6c966af02fe7e71edc51e078c2d41f475966697676430bfa2ae \
  bash /vendor/pillow/build.sh
```

The output is byte-for-byte reproducible. Two independent builds gave
`sha256:9a5e1636cfff5fa21b0e103211239a8e9ac6a266cc882f0ae450d21be52e1603`, the hash in the lock.

**Verified (2026-12-22):**
- The advisory PoC and the crafted-TIFF path crash the official wheel (`SIGFPE`, exit 136). The patched wheel returns
  upstream's expected values (`%` gives 0, `/` gives `INT32_MIN`).
- Pillow's own suite, including upstream's new `test_binary_int32_min`, gives 5398 passed against the patched wheel.
  The same test crashes the process on the official wheel.

**Audit:** `scripts/security/audit_requirements.py` maps `+revclyra.1` back to `13.0.0`, so pip-audit still checks
this build against every upstream Pillow advisory. It therefore still lists CVE-2026-137940. A version-based scanner
cannot see a backported fix. `--run-pip-audit` ignores that one advisory (GHSA-rr9w-vmjp-9cg9) only while the lock pins this
wheel by its exact SHA-256 and the vendored file still has it, until the review date (ACCEPTED_RISKS.md DEP-PIL-01).

**Remove this when** Pillow releases a version containing the fix: pin that release from PyPI and delete
`backend/vendor/` (wheel, recipe, patch), the `--find-links` options in `backend/Dockerfile` and the CI backend job,
and the `pillow` entries in `LOCAL_BUILDS` and `PATCHED_BUILD_EXCEPTIONS`.
