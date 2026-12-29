# Accepted risks: first production deployment

**Decision:** for the first deployment, the owner accepts every finding in [AUDIT_REPORT.md](AUDIT_REPORT.md) (audit of commit `973347e`,
2026-12-05). They will be fixed later. This file lists the High findings and the key Medium findings, each with
one line on the danger and one on the fix to make later.

> ## ⚠ Rollback after a schema change does NOT work
> An older application image refuses to start against a database that a newer release has migrated (OPS-01).
> **Take a database backup before every deployment.** `scripts/deploy.sh` does this automatically, before it
> migrates. If a release that changed the schema must be undone, restore that backup (RUNBOOK.md section 7).
> Writes made after the backup are lost.

## High

| ID | Danger | Fix later |
| --- | --- | --- |
| OPS-01 | Switching back to the previous image crash-loops after any release that added a migration, so an incident turns into an outage. | Let the app start against a newer additive schema (expand/contract migrations). **Status 2026-12-29:** `scripts/rollback.sh` refuses an incompatible release instead of starting it, and "restore backup + previous release" is rehearsed (RUNBOOK.md section 7). |
| OPS-02 | Backups stay on the same server. The minimal backup is not encrypted and holds secrets in plain text. Losing the server loses the data and the MFA key. | Encrypted, mandatory off-host backups (`scripts/production/backup.sh` + `BACKUP_UPLOAD_CMD`), secrets escrow, a rehearsed restore with an agreed RPO/RTO. |
| SEC-01 | Anyone who knows an e-mail address can lock that account for good with 5 wrong passwords, including the super-admin. | Time-limited lock with backoff, counted per e-mail and IP together. Recovery today: an admin unlock key, or `backend/scripts/unlock_admin.py` on the server. |
| BIL-01 | RFP generation skips the token balance check and costs at most 1 token per run, so it gives free, expensive LLM usage. | Balance check plus per-section charging. **Status 2026-12-28:** the owner enabled the feature in both templates (`DOCUMENT_DISCOVERY_ENABLED=True`). **Mitigation now:** set provider and per-user limits in Admin > LLM resources & quotas, or set the flag to `False`. |
| PERF-01 | Every API process holds the whole document corpus in memory, so a large corpus can run the backend out of memory. | Query pgvector and full-text search in the database. **Mitigation now:** watch backend memory (`docker stats`) as documents grow. |
| OPS-05 | Document parsing works only on Linux kernel 6.2+ with Landlock. Any other host fails closed. | Not a code defect. Keep the host on Ubuntu 24.04 (kernel 6.8); `scripts/preflight.sh` checks it. |

## Key Medium

| ID | Danger | Fix later |
| --- | --- | --- |
| SEC-02 | `POST /api/rag/query` returns grounding scores and source types to regular users. | Return only the public fields, plus a regression test. |
| SEC-03 | A compromised parser child can send signals (`tkill`/`tgkill`) to the API process and kill it. | Deny those syscalls, or run the parser under a separate UID. |
| SEC-04 | Admin MFA is optional, and `X-Admin-Key` skips user identity and MFA. | Require MFA for admins. **Mitigation now:** leave `ADMIN_API_KEY` empty and enrol MFA for the admin. |
| SEC-05 | A `.env` with `ENVIRONMENT` other than `production` silently switches off the production protections. | Hard-code `ENVIRONMENT: production` in `docker-compose.prod.yml`. `validate_env.py` already refuses other values. |
| SEC-06 | Licensed PDFs remain in git history, and the historical secret-scan candidates are not triaged. | Owner triage, credential rotation, then a `git filter-repo` history rewrite. |
| DEP-02 | Container images were not rescanned for OS vulnerabilities. A previous scan found critical items in the PostgreSQL image. | Run Trivy on the built images and record an accept/fix decision for each. |
| BIL-03/04/05 | Disconnects, unmetered model calls and missing idempotency keys let answers run free or be charged twice. | Detached streams, metering for every model call, an `Idempotency-Key` on message sends. |
| REL-01 | A short Tavily outage is cached as "no results" for one hour. | Do not cache errors. Bound the cache. |
| REL-02 | Admin "ingest all" running alongside the queue can duplicate chunks. | Route it through the queue, plus a unique index on `(document_id, chunk_index)`. |
| PERF-06 | Caches and access-group changes are per process. Scaling out would leak documents across access groups. | **Keep one API process** (the default) until invalidation is shared. |
| OPS-03 | No metrics, alerting or access logs. Users notice failures first. | An external uptime probe on `/health` with alerts, plus access logs and basic metrics. |
| SEC-08 | **Fixed in code 2026-12-28.** The backend has no direct internet route, and the LLM and Tavily SDKs now use the egress proxy too. | Confirm on the server: `preflight --check-providers` (part of `scripts/deploy.sh`) must pass. |

## Additional notes from the deployment work

- The minimal `scripts/backup.sh` covers the database and `.env` only. Uploaded documents are included only with
  `--with-documents`. Generated files are not backed up.
- Every shell script that is run directly is stored in git with the executable bit since 2026-12-29. `bash <script>` also works.
- The new deployment kit was not run against Docker before release. See "Status of this kit" in
  DEPLOYMENT_PLAN.md.

## Sign-off

| Role | Name | Date |
| --- | --- | --- |
| Owner accepting these risks | | |

## DEP-PIL-01: Pillow CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9), patched build

- **Status:** accepted by the owner on 2026-12-23. This is a scoped audit exception, not an unfixed risk.
- **Installed (Linux image and CI):** `pillow==13.0.0+revclyra.1`, wheel SHA-256
  `9a5e1636cfff5fa21b0e103211239a8e9ac6a266cc882f0ae450d21be52e1603`. This is the official 13.0.0 wheel with
  `PIL._imagingmath` rebuilt with upstream fix commit `f1d7ae1` (`backend/vendor/pillow/README.md`).
- **Why an exception:** no fixed Pillow release exists. pip-audit compares versions, so it reports the advisory
  for the base release 13.0.0 even though the installed build carries the fix.
- **Evidence:** the advisory's crash input kills the official wheel (SIGFPE) and returns upstream's expected values
  with the patched one. Pillow's own suite, including upstream's new `test_binary_int32_min`, passes on it.
- **Scope, enforced by `scripts/security/audit_requirements.py --run-pip-audit`:** only advisory
  `GHSA-rr9w-vmjp-9cg9` is ignored. The audit fails instead when the lock does not pin exactly this version with
  exactly this one hash, when the vendored wheel's SHA-256 differs, or after the review date. Every other Pillow
  advisory and every other package is still audited strictly.
- **Not covered:** Windows development installs keep the official Pillow 13.0.0 (the patched wheel is Linux-only).
- **Review by 2027-03-31, or earlier when Pillow releases the fix:** then pin the release from PyPI, delete
  `backend/vendor/`, the `--find-links` options and this exception (`PATCHED_BUILD_EXCEPTIONS`).
## Dependency advisories without a fixed release

CI's dependency audit (`.github/workflows/ci.yml`, job `dependency-security`) ignores only the advisories listed here. Each one has no fixed release; remove its `--ignore-vuln` and this row as soon as one ships.

| Advisory | Package | Danger | Why it is accepted, and the fix |
| --- | --- | --- | --- |
| CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9, published 2026-12-22) | Pillow 13.0.0 (latest release) | `ImageMath` integer divide/modulo of `INT32_MIN` by `-1` crashes the process. | Reachable only by calling `ImageMath`; neither the app (`Image`/`ImageOps` only) nor any installed package does. CVSS 4.0 local, high complexity, availability only. Upgrade Pillow when a fixed release is published. |
