# Disaster recovery

The local synthetic recovery evidence is in `../PRODUCTION_VERIFICATION_2026-12-04.md`.
It does not certify a production backup, production RPO/RTO or provider recovery.

## Backup prerequisites

- Agree RPO/RTO, retention, recovery ownership and the off-host destination.
- Keep the encryption key and MFA key in separately protected recoverable storage.
  A database dump contains encrypted MFA seeds; losing the MFA key prevents enrolled
  sign-in. Never include either key in the archive set or its manifest.
- Quiesce writers or coordinate database and file-system snapshots. Sequential pg_dump
  and tar alone do not guarantee consistency while uploads/ingestion/exports modify files.
- With approved access, run `scripts/production/backup.sh`. The set comprises encrypted
  database, source-document and generated-file archives plus `backup-<stamp>.manifest.json`.
  The script validates archive structure and authenticates ciphertext using a separate
  domain-derived HMAC key. The manifest also records the running release and the schema revision
  (`verify` prints them). Upload the manifest and all three archives; monitor upload failures.
- Use host Python 3.12+ for the standard-library manifest utility. Restrict backup
  directory/key permissions, alert on stale/failed backups and independently verify retention.

## Isolated restoration

1. Use a new recovery host/project/database and fresh storage locations. Block public
   traffic and outbound provider calls; do not attach production writable volumes.
2. Fetch one complete matching set and retrieve its key through the approved secret
   workflow. Authenticate **before** decrypting:

   ```bash
   python3 scripts/production/backup_manifest.py verify \
     --key-file /secure/backup.key --manifest /recovery/backup-<stamp>.manifest.json \
     /recovery/sap_brim_ai-<stamp>.dump.enc \
     /recovery/documents-<stamp>.tgz.enc /recovery/generated-files-<stamp>.tgz.enc
   ```

   Abort on missing files, wrong keys, mismatched timestamps or authentication errors.
   Do not bypass verification for legacy unsigned sets. Validate those separately with
   known provenance in a restricted recovery environment before creating an authenticated set.
3. Decrypt to a private temporary location with the existing AES-256-CBC/PBKDF2 format.
   Use `pg_restore --list`, then restore with `--exit-on-error --no-owner` into the
   new empty PostgreSQL database, with matching pgvector extension/version and role grants.
4. Extract documents/generated files into new private directories. Reject absolute paths,
   traversal, unsafe symlinks and unexpected archive members. Restore correct APP_UID ownership.
5. Compare schema/migration head, counts, vector dimensions/provenance, selected vector
   and document hashes, ACLs/tenant relationships and approved RFP state. Do not re-embed.
   Compare the restored migration revision with the source backup's revision; revisions
   include underscores and are not necessarily hexadecimal hashes.
6. Provision the same validated model snapshots offline, JWT/MFA/provider configuration
   and required production controls through managed secrets. Run database/parser preflight.
7. Test authentication/MFA recovery, historical chats, retrieval rankings, ingestion
   checkpoints/leases, generated-document downloads and all service health checks.
   Ingestion must resume from durable checkpoints without exposing staged chunks.
8. Record observed elapsed restoration, data age and every verification result. Obtain
   explicit cutover approval before changing connection strings, routing or public DNS.
   Retain the original database, backup set and failed deployment for investigation.

`scripts/production/restore-check.sh` is an existing same-server rehearsal that creates
and drops only its own scratch database; it is not an isolated-host disaster recovery
plan and was not executed against production in this review. Prefer a separate recovery
environment. `scripts/staging/test-recovery.sh` retains its recovery database and dump.

## Alerts and exercises

Page the on-call engineer for unhealthy API/database/Redis/worker, sustained 5xx or provider
failure, exhausted answer/ingestion capacity, falling disk/RAM headroom, missing backup
manifests, backup age beyond RPO, failed off-host replication and certificate expiry.
Do not enable a dashboard without alert routing and a tested notification destination.
Collect sanitized structured ingestion events and private admin health/capacity statistics;
never expose tenant retrieval diagnostics in public metrics. Rehearse crashes, database
outages, interrupted exports, recovery and rollback on the target staging topology.
