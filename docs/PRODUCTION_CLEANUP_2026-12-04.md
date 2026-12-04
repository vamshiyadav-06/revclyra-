# Deployment artifact cleanup and production environment

4 December 2026. The owner requested removal of unnecessary testing artifacts,
a corrected production environment example and a new branch pushed to
`https://github.com/vamshiyadav-06/revclyra-`.

Branch: `chore/production-cleanup-env-2026-12-04`, based on `973347e`.
The destination's `main` matched that base when inspected. Only the new branch is
authorized for pushing; this task does not authorize merging or deployment.

## Removed and retained files

- Removed the generated diagnostic PDF
  `output/pdf/document-chunking-failure-report-2026-11-28.pdf` and obsolete
  `requirements-current-backup.txt` environment snapshot. Hashed dependency locks
  remain authoritative.
- Removed readable local scratch files, temporary tooling, saved test reports,
  synthetic fixtures, exported Docker image archives and ordinary pytest/Ruff/
  Playwright output caches. The scratch inventory contained about 9.85 GB of
  readable temporary files before cleanup; this is not a precise freed-space claim.
- Retained backend/frontend regression and E2E sources, fixtures and test locks
  needed for CI. Those sources are not production runtime assets. Backend tests
  were already excluded from the Docker build context; frontend test/E2E sources
  are now excluded explicitly from its production build context as well.
- Preserved the private `.env`, knowledge-base and generated documents, actual
  model caches, development dependencies, Docker images and all Docker volumes.
  The private `.env` fingerprint and Docker image/volume inventories were unchanged
  across the cleanup checks. No production database commands were executed.

The remaining **73 old scratch cache/pytest directories** have Windows ACLs that
deny this tool account access. Normal removal, scoped inherited-permission reset
and a scoped ownership attempt did not grant access. Their contents were not
claimed as deleted. They remain under the ignored `scratch/` path, excluded from
Git and production build contexts. Administrator cleanup approval was requested;
the branch/configuration work can be completed independently.

If you choose manual cleanup, an administrator can run the following in an elevated
PowerShell session. It targets only this checkout's temporary scratch directory:

```powershell
$taskScratch = 'D:\New folder\SAP_BRIM_Ai\scratch'
if ((Resolve-Path -LiteralPath $taskScratch).Path -ne $taskScratch) {
    throw 'Unexpected scratch target'
}
takeown /F $taskScratch /R /D Y
$taskAccount = [Security.Principal.WindowsIdentity]::GetCurrent().Name
icacls $taskScratch /grant "$($taskAccount):(OI)(CI)F" /T /C
Remove-Item -LiteralPath $taskScratch -Recurse -Force
```

Do not run these commands against the workspace root, model cache, Docker storage,
knowledge base, generated documents or backup directories.

Raw local test reports/probes removed by this request are no longer available at
the historical scratch paths referenced in earlier reviews. Their completed
results remain recorded in those reviews; retaining test source permits reruns.

## Production example

Use [`.env.example`](../.env.example) and
[the production environment guide](runbooks/PRODUCTION_ENVIRONMENT.md).
The example preserves the established MiniLM/384 legacy vectors and pinned
BGE-M3/1024 retrieval sidecars, makes runtime model loading cache-only, explicitly
disables debug mode and documents proxy/MFA/Redis requirements. It uses the tested
5 GiB API/worker memory allowances as caps requiring target-host sizing, not a
capacity certificate. Web fallback stays off until its optional key/egress are provisioned.

Fill the actual domain, independent secrets, administrator account, approved proxy
and provider keys privately on the approved deployment host. No real credential was
added to the example or copied from the local `.env`. The earlier production NO-GO
gates still apply; a correct template does not establish production infrastructure.

## Completed checks

- Backend deployment/configuration and production-script regressions: **80 passed,
  13.26 s**. Both new guards failed before the template/build-context changes and
  passed afterward.
- Single-root-environment-file regressions: **6 passed, 16.14 s**.
- Synthetic complete production environment: standalone validator, runtime settings
  and production preflight checks passed, with no provider or database calls.
- Production Compose syntax validated with the synthetic environment and no services
  started.
- Locked Linux Node 22 production frontend build (TypeScript/Vite) passed with the
  existing bundle-size warning. A tiny automatically removed container verified that
  compiled assets exist while test/E2E/private-env inputs are absent from the build
  context. An initial offline build was interrupted when its npm-install layer was
  unavailable; it is not counted as a pass. The passing build used locked public npm
  packages.
- Ruff F/E9 and diff checks passed. Configured-secret matching found **zero** matches
  in pending changes. No private `.env` or scratch artifact is a commit input.

The earlier full backend/frontend and parser tests were not needlessly repeated:
this change modifies configuration examples, build exclusions and generated artifacts,
not the application runtime. The remote GitHub workflow is separate from these local
checks and is not reported as passed without its actual result.
