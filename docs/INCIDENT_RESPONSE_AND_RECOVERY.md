# Clyra incident response and disaster recovery

This runbook is for the production operator and incident commander. It does not contain credentials. Do not run recovery commands against production until the incident commander confirms the target, backup and rollback plan.

## Roles and severity

| Severity | Example | Response |
|---|---|---|
| P1 | Confirmed credential/data compromise, database loss, or public service outage | Incident commander immediately; security, database and deployment operators engaged; preserve evidence and notify the data owner |
| P2 | Suspected unauthorized access, malware upload, repeated admin abuse, or material degradation | Security and application owners investigate the same business day; contain before normal deployment |
| P3 | Isolated failed login burst, worker failure, or recoverable dependency outage | On-call operator investigates during the support window and records the event |
| P4 | Low-risk defect or informational alert | Triage in the normal engineering queue |

The incident commander owns containment and the go/no-go decision. The security owner owns evidence, access review and notifications. The database operator owns backup/restore. The deployment operator owns image rollback and health checks. The data owner approves customer communications and recovery targets. Record timestamps in UTC and keep the incident log access-restricted.

## First response

1. Open an incident record with the UTC start time, reporter, severity and affected service. Do not copy passwords, tokens, document contents or API responses into it.
2. Preserve `docker compose logs`, Caddy access/error logs, PostgreSQL/Redis logs and application audit events before rotating or deleting anything. Hash exported evidence and restrict it to incident responders.
3. Contain without destroying evidence: disable the affected account, revoke its refresh sessions, stop public access at the reverse proxy if necessary, and pause ingestion for suspected malicious files. Do not run `down -v`, drop the live database, delete volumes or overwrite backups.
4. If a credential may be exposed, revoke it at its provider immediately and follow the rotation checklist below. Treat all sessions as compromised until token/session revocation is confirmed.
5. Check `/health`, database connectivity, Redis availability, recent audit events, failed-login bursts, admin actions, document access/deletion events and provider usage. Record findings without sensitive values.
6. Escalate P1/P2 incidents to the security and data owners; make legal/customer notifications according to the organisation's incident policy.

## Credential compromise and rotation

Rotate in a controlled maintenance window, keeping the previous value available only until the new value is verified:

1. Revoke and replace exposed Groq, Gemini, OpenRouter, Tavily and other provider keys at their provider consoles; check usage and spending logs.
2. Replace `JWT_SECRET`, `ADMIN_API_KEY`, super-admin credentials, `REDIS_PASSWORD`, database passwords and the backup-encryption key as applicable. Never put values in Git, tickets or chat.
3. For `JWT_SECRET`, expect existing access tokens to become invalid; revoke refresh-token families and require sign-in again. Verify an old token is rejected.
4. For PostgreSQL, change the application role password with an administrative connection, update the protected server `.env`, run the production preflight, and verify the application role—not the superuser—can connect. Keep the backup key separate from backup files.
5. For Redis, coordinate the password change across the Redis service, backend and worker; verify rate limiting and `/health` before reopening traffic.
6. For a compromised backup key, treat every backup as exposed, create a new key, re-encrypt required retained backups through an approved process, and restrict/delete old copies only after the incident commander approves.
7. Confirm the old provider keys, passwords and sessions are rejected. Record only credential names, rotation time and verification result.

## Backup, RPO and RTO

The existing `scripts/production/backup.sh` creates encrypted PostgreSQL, uploaded-document and generated-file archives. It validates the dump/archive before encryption, uses a separate key, restricts the backup directory to `0700` and files to `0600`, and supports off-server upload through `BACKUP_UPLOAD_CMD`. Install the daily cron job with `scripts/production/install-backup-cron.sh`; off-server encrypted copies are required for server-loss recovery.

Proposed targets for owner approval:

- **RPO: 24 hours** for database, embeddings, uploaded documents and generated files while the documented schedule is daily. Reduce the target only after a more frequent schedule and storage budget are approved.
- **RTO: 4 hours** for application recovery on an available host; **8 hours** for replacement-host recovery, including DNS/certificate and image preparation.

These are targets, not achieved measurements. The data owner must approve them and the operator must record actual backup age, restore duration and health-check time after every rehearsal.

## Recovery procedures

### Database and files

1. Provision an isolated host/project and fresh database/volumes. Never restore over the live volume during a test.
2. Set the protected backup key and decrypt the matching database, `documents` and `generated-files` archives.
3. Use the documented restore procedure in `DEPLOYMENT.md`; restore the PostgreSQL custom dump into the empty database, then restore the document and generated-file archives with ownership and permissions checked.
4. Run migrations only after the backup is verified. Check table/user/document counts, pgvector availability, document-file presence, generated-file metadata, authentication, retrieval and a harmless RAG query.
5. Keep the isolated result until the incident commander/data owner signs off. Do not delete the source backup or live data as part of the rehearsal.

Run `scripts/production/restore-check.sh` after the first backup and monthly. It restores the newest encrypted dump into a uniquely named scratch database, checks archive integrity and counts tables/users, then drops only that scratch database. It does not prove a full live cutover or customer-facing RAG recovery; those remain separate staging exercises.

### Redis and application

Redis contains rate-limit/lockout state and is not the system of record. Recreate only the Redis container with its configured password and verify backend/worker connectivity; expect transient rate-limit state loss and monitor authentication abuse during recovery.

For an application-only failure, use the previous image tag recorded in `.deploy/production-image-tag` and the rollback command printed by `scripts/production/deploy.sh`. Do not roll back across an incompatible database migration without restoring the pre-deployment backup into an isolated database first. The deployment script validates configuration, backs up before replacement, waits for health and never deletes volumes.

## Post-incident closure

Within five business days of containment, record the timeline, affected identities/data, root cause, evidence locations and rotations performed. Identify detection and containment gaps, assign corrective actions with owners/dates, and document whether RPO/RTO targets were met. Retain the incident record and evidence according to the organisation's legal and security-retention policy.

## Readiness status

The repository provides encrypted backup, off-server-upload, restore-check, health monitoring and image rollback mechanisms. Production cron installation, off-server copies, owner approval of the RPO/RTO targets, isolated restoration, full document-volume restoration and an end-to-end rollback rehearsal require operator execution and are not claimed by this document.
