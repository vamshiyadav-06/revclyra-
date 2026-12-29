# Production deployment checklist

This is an operator gate, not evidence that deployment occurred. Read
`../PRODUCTION_VERIFICATION_2026-12-04.md` and resolve its NO-GO conditions first.
No deployment, commit or push is authorized by this document.

## Before approval

- Record the approved public domain, DNS, Linux host, CPU/RAM, disk and backup destination.
  Use the exact production lock and BGE-M3 revision
  `5617a9f61b028005a4858fdac845db406aefb181`; retain existing profile activation and vectors.
- Keep one API process/replica. Redis shares counters; it does not distribute answer
  cancellation, admission, caches or local document storage. Do not enable replicas.
- Budget model memory from measurements on the target corpus. The Compose 3 GB service
  defaults are not a capacity certification for BGE-M3 plus concurrent ingestion.
- Resolve host/system-drive pressure even when Docker/model storage uses D:.
- Store a private `.env` with mode 0600 or provision equivalent managed secrets.
  Confirm historical credential revocation/rotation with the account owners.
  Do not paste credentials into tickets, commands, reports or CI artifacts.
- Provision a separate `MFA_ENCRYPTION_KEY` (Fernet format) through the secret manager.
  Back it up separately; test enrolled administrator and organisation-owner sign-in
  and a one-use recovery code before exposing the service. Enrollment is opt-in;
  administrative enrollment is an operational release requirement, not automatic enforcement.
- Verify outbound provider/proxy allowlists and deny private/link-local/metadata destinations
  at the host/network boundary. `SSRF_REQUIRE_PROXY` is application policy, not a firewall.
  The current Compose application network permits outbound traffic.
- Verify TLS 1.2/1.3, renewal, HTTPS redirect, secure refresh cookies, CSRF, exact CORS,
  HSTS, CSP, public registration policy and no direct API/Redis/PostgreSQL publication.
- Complete real provider/corpus quality evaluation, RFP approval/export, browser and sustained
  mixed load tests. Record p95/p99, throughput, errors, CPU, RSS, connections and queue depth.
- Restore a matching authenticated backup set in isolation, including documents,
  generated files, model/profile provenance, ingestion checkpoints and the separate MFA key.
  Obtain agreed RPO/RTO and verify off-host retention and alert delivery.
- Before a separately approved PostgreSQL/Redis image upgrade, check built-in service
  UID ownership on existing volumes. The hardened images run as `postgres`/`redis`
  without privilege switching. Fresh and existing synthetic volumes passed locally;
  do not recursively change production ownership or recreate stateful services blindly.

## Prepare the reviewed release

Only after approval to commit/push, review the full pending diff and obtain a clean
reviewed commit. `release_id.py` deliberately refuses dirty source. Preserve previous
image tags/digests and the database backup; never overwrite a rollback tag.

On the isolated staging host, with synthetic/test data and the intended production configuration:

```bash
python3 scripts/production/validate_env.py .env
docker compose -f docker-compose.prod.yml config --quiet
docker compose -f docker-compose.prod.yml build
docker compose -f docker-compose.prod.yml run --rm --no-deps backend \
  python -m backend.app.preflight --expect-production --check-db --check-parser --check-providers
```

The database, Redis and egress proxy must already be healthy for preflight. Linux parser containment
requires Landlock ABI >= 3 and libseccomp2. An unsupported kernel fails closed;
do not disable the containment controls to make deployment pass.

Scan the final image digests, run locked Linux regressions and the complete staging
workflow, then rehearse restart, provider/database failure and rollback. Source audits
do not replace an operating-system/container scan. Cache-only runtime must load both
required embedding profiles without Hub access. Controlled model downloads occur in
the build/provisioning window, not every request.

## Approved rollout

Quiesce writes for a consistent database/files backup or use a coordinated storage
snapshot. Configure a readable random backup key of at least 32 bytes outside the
backup directory and an off-host upload command. Authenticate all three encrypted
archives with their matching manifest. Existing legacy sets require separate isolated
validation; the new restore path intentionally refuses unsigned sets.

Only after explicit deployment approval, run `scripts/production/deploy.sh` on the
approved host. It validates configuration, serializes releases, builds unique tags,
preflights database/parser, backs up, migrates and starts the stack, then requires every
application container to be healthy and the public HTTPS smoke test to pass (RUNBOOK.md, section 9).
Application releases preserve existing PostgreSQL/Redis containers with `--no-recreate`;
stateful image upgrades need their own backed-up approval and recovery procedure.

Record the release tag/digests, migration head, smoke results, backup ID and incident
contact. Watch errors, latency, connection/answer/ingestion saturation, host disk/RAM,
certificate expiry and backup age continuously. Use the rollback runbook on a failed gate.
