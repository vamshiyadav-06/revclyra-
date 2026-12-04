# Parser isolation CI regression fix

4 December 2026. The reported CI run completed with 2,544 passed, six parser
failures, ten skipped and eight deselected. This fix addresses those six failures;
the earlier production-readiness decision remains NO-GO for its separate release gates.

## Cause and reproduction

The Landlock filesystem policy assumed Python libraries lived beneath `/usr` or
`/lib`. GitHub Actions `setup-python` installs its managed Python runtime under
`/opt/hostedtoolcache/Python/<version>/x64`. After the parser child installed its
sandbox, lazy imports of standard-library/dependency modules outside the allowed
directories were denied. The worker returned its deliberately generic processing
failure. Plain text, image preprocessing, DOCX and PDF therefore failed at the
shared isolation boundary before their expected results could be returned.

This was reproduced locally with the unchanged parser and the same locked Linux
test image, copying the Python 3.12.16 executable and standard library to
`/opt/hostedtoolcache/Python/3.12.16/x64` inside a test-only container. Existing
locked site-packages were reused without downloading or changing dependencies.
The run reproduced **the exact six reported failing test names**, with **six
failed, one passed, two skipped in 10.58 s**. The ordinary `/usr/local` production
image had masked this interpreter-layout difference in the earlier validation.

The expected duplicate-key/division-by-zero database scenarios were not changed.

## Fix and preserved controls

`backend/app/services/linux_parser_sandbox.py` now derives the active interpreter's
`stdlib`, `platstdlib`, `purelib` and `platlib` directories from `sysconfig.get_paths()`.
Canonical paths are deduplicated and added with **read-only** Landlock access before
the restrictions are applied. No user-supplied path, `PYTHONPATH` or arbitrary
`sys.path` entry expands that allowlist. The entire tool-cache, runtime prefix,
repository and user home are not granted access by this change.

Network/process restrictions, required sandbox startup, CPU/address-space/RSS/time/
output limits, scrubbed parser environment and existing public error messages remain.
The fix does not disable sandboxing, skip the six failing cases, grant library writes
or increase resource limits. Embeddings, vectors, documents, migrations, production
configuration and dependency locks are unchanged.

`backend/tests/test_linux_parser_sandbox.py` adds focused regressions for:

- Exact interpreter-library path selection/deduplication, excluding broad prefix,
  script/include locations and injected search paths.
- Actual imports from a synthetic managed library under Linux containment, while
  sibling secrets, writes to the runtime library and network sockets remain denied;
  private task-directory writes still work.

The policy probe uses native Linux temporary storage. A first local probe on a
Windows-backed Docker evidence mount failed because it did not provide the native
filesystem behavior needed by that probe; it was corrected rather than counted as a
pass or worked around by weakening the production policy.

## Verification

The focused CI-layout run completed with **10 passed, one skipped in 23.16 s**,
including the six original failures, real cached OCR and both new regressions.
The skip is the existing Windows-only failure-mode test on Linux. OCR was explicitly
enabled for this focused run; no external OCR/model download was needed.

The full backend suite under the reproduced CI interpreter layout completed with
**2552 passed, 10 skipped, 8 deselected, 11 warnings in 194.67s (0:03:14)**, exit 0. It used the existing exact-lock sanitized test layer
plus read-only mounts of the changed sandbox and new test module. Live and external-corpus
checks were deselected. The full run uses the ordinary CI OCR opt-out; real cached OCR
was separately exercised by the focused run above. This is local Linux reproduction,
not a claim that the remote GitHub job has already passed.

Ruff F/E9 and changed-file syntax checks passed. Final diff checks and exact configured
secret matching are recorded with the handover. Frontend tests were not repeated for
this isolated backend filesystem-policy change.

Tests used only the existing synthetic PostgreSQL verification container/databases,
bounded Linux containers and D: evidence storage. Docker Desktop startup was approved
explicitly after automatic review identified its possible existing-container restart
side effect. No owner container start/stop, production SQL, production volume change,
commit, push or deployment was performed.

The synthetic PostgreSQL container started for these tests was stopped afterward.
No containers were running in the final Docker inventory. All volumes/images were
retained; Docker Desktop remains running. No owner container was explicitly started
or stopped.

The remote GitHub Actions job has not been rerun by this session. After reviewing the
diff, rerun the backend job against the approved source. Existing immutable production
images do not silently acquire source edits; a separately approved image rebuild is
needed when releasing this fix.

## Evidence

Ignored local evidence: `scratch/parser-six-before.log`,
`scratch/production-linux-evidence/parser-six-before.xml`,
`scratch/parser-prefix-verified.log`,
`scratch/production-linux-evidence/parser-prefix-verified.xml`,
`scratch/parser-prefix-full.log` and
`scratch/production-linux-evidence/parser-prefix-full.xml`.
The test-only interpreter-layout recipe is `scratch/Dockerfile.parser-prefix`.
Private test environment files are not report artifacts and must not be published.

Primary references: [GitHub's Python runner layout](https://docs.github.com/en/actions/tutorials/build-and-test-code/python),
[Python 3.12 installation-path API](https://docs.python.org/3.12/library/sysconfig.html),
and [the pinned setup-python implementation](https://github.com/actions/setup-python/blob/a26af69be951a213d495a4c3e4e4022e16d87065/src/find-python.ts).
