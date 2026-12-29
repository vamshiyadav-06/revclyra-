# Runbook: Clyptus.AI on one Ubuntu server

Everything runs in `/opt/clyptus/app` as the deploy user. Containers:

| Service | Role |
| --- | --- |
| `web` | Caddy: HTTPS on ports 80/443, the React app, proxy to `/api` |
| `backend` | FastAPI API (one process) |
| `ingest-worker` | Document ingestion queue |
| `postgres` | PostgreSQL 16 + pgvector (data volume `pgdata`) |
| `redis` | Rate limits and login lockout (no persistence) |
| `egress-proxy` | Squid allowlist proxy for outbound HTTPS |

> **Warning:** Rolling back after a schema change does **not** work. `scripts/deploy.sh` therefore takes a verified database
> backup before every migration. The ways forward are a corrected release, or restoring that backup (section 8).

> **Never** run `docker compose down -v` or `docker volume rm`. That deletes the database.

## 0. Before any command

Images are tagged per release. Load the current tag first, or Compose looks for a non-existent `latest` image:

```bash
cd /opt/clyptus/app
export IMAGE_TAG="$(cat .deploy/production-image-tag)"
```

## 1. Status

```bash
docker compose ps                         # every service "running"; healthy where a health check exists
curl -fsS https://<APP_DOMAIN>/health     # {"status":"healthy","database":{"status":"connected"}}
bash scripts/smoke_test.sh                # PASS/FAIL per check
```

## 2. Start

```bash
docker compose start                      # starts the existing containers again, in dependency order
docker compose ps
```

Use `start`, not `up`:
- `start` reuses the existing containers.
- `up` may recreate PostgreSQL and Redis from a newer image. The deploy scripts deliberately avoid that.

After a server reboot nothing is needed: containers restart by themselves (`restart: unless-stopped`).
The exception is containers you stopped by hand before the reboot.

If containers were removed (for example `docker compose down` without `-v`), recreate them with
`docker compose up -d --no-build`. The data volumes are kept.

## 3. Stop

```bash
docker compose stop                       # stops containers; all data stays
```

To stop the application only and keep the database running (needed for a restore):

```bash
docker compose stop web backend ingest-worker
```

## 4. Restart

```bash
docker compose restart backend            # one service
docker compose restart                    # everything
```

After changing `.env`, recreate instead, because a restart does not reload `.env`:

```bash
docker compose up -d --no-deps --no-build --force-recreate backend ingest-worker
```

## 5. Logs

```bash
docker compose logs -f --tail=200 backend      # API (Ctrl+C stops following)
docker compose logs --tail=200 ingest-worker
docker compose logs --tail=200 web             # HTTPS certificate problems show here
docker compose logs --tail=200 egress-proxy    # TCP_DENIED = a blocked outbound host
docker compose logs --since 1h postgres
```

Logs rotate automatically: 10 MB × 5 files per container. Access logs are off (accepted risk OPS-03).

## 6. Backup

**Manual run.** Always do this before risky work:

```bash
bash scripts/backup.sh                    # database + .env
bash scripts/backup.sh --with-documents   # also knowledge_base/documents
ls -l /opt/clyptus/backups/
```

**What a backup contains.** Each folder `minimal-<UTC time>/` holds:
- `sap_brim_ai.dump`
- `env.backup` (secrets in plain text)
- `alembic_revision.txt`
- `image_tag.txt`: the release that was running
- `before_release.txt`: only for a backup made by a deployment, the release about to be installed
- `SHA256SUMS`

The script reads the whole dump back before it reports success. `pg_restore --list` alone is not proof: it also accepts a cut-off dump.

**Scheduled run.** Daily at 02:15 (DEPLOYMENT_PLAN.md step 11). Check that it runs:

```bash
tail -n 20 /opt/clyptus/backups/backup.log
```

**Retention.** 14 days by default. Set `BACKUP_KEEP_DAYS` to change it. Always kept, however old: the newest complete backup, and
the backups of the current release and of every deployment attempt after it.

**Copy off the server.** The script does not do this. Copy the folders to another machine regularly (accepted risk OPS-02).

## 7. Restore a backup

Rehearsed on 2026-12-29 with synthetic data in a disposable stack, never on the production server. **Every write since the backup is
lost.** The live database is not overwritten: the backup goes into a new database, then the names are swapped. The old database is kept as
`sap_brim_ai_before_restore_<time>`.

```bash
cd /opt/clyptus/app
export IMAGE_TAG="$(cat .deploy/production-image-tag)"
B=/opt/clyptus/backups/minimal-<TIMESTAMP>          # the backup to restore
(cd "$B" && sha256sum -c SHA256SUMS)                # every line must say OK
cat "$B/alembic_revision.txt" "$B/image_tag.txt"

# Read the superuser name from .env (default sap_assistant)
PGSU="$(sed -n 's/^POSTGRES_USER=//p' .env)"; PGSU="${PGSU:-sap_assistant}"
PGDB="$(sed -n 's/^POSTGRES_DB=//p' .env)"; PGDB="${PGDB:-sap_assistant}"

# 1. Stop the application (database keeps running)
docker compose stop web backend ingest-worker

# 2. Restore into a NEW database (as the superuser, so the vector extension and ownership restore correctly)
docker compose exec -T postgres createdb -U "$PGSU" -O sap_brim_ai sap_brim_ai_restore
docker compose exec -T postgres pg_restore -U "$PGSU" -d sap_brim_ai_restore --exit-on-error < "$B/sap_brim_ai.dump"

# 3. Swap: keep the current database under a new name, give the restored one the live name
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
docker compose exec -T postgres psql -U "$PGSU" -d "$PGDB" -v ON_ERROR_STOP=1 \
  -c "ALTER DATABASE sap_brim_ai RENAME TO \"sap_brim_ai_before_restore_$STAMP\"" \
  -c "ALTER DATABASE sap_brim_ai_restore RENAME TO sap_brim_ai"

# 4. Start the release that matches the restored schema. This checks the match, health and the smoke test, and records the release.
bash scripts/rollback.sh --to "$(cat "$B/image_tag.txt")"
```

Notes:
- Stop at the first error. Until step 3 the live database is unchanged: `docker compose start backend ingest-worker web` returns to it.
- If step 4 says that the release cannot start on this schema, or `image_tag.txt` says `unknown`, choose another release:
  `docker image ls sap-brim-backend`.
- Uploaded documents and generated files are not in this backup (`--with-documents` adds the documents). Files changed since the backup stay
  as they are.
- If `.env` was lost, restore it from `env.backup`: `cp "$B/env.backup" .env && chmod 600 .env`.
- Delete `sap_brim_ai_before_restore_*` only after you have confirmed you no longer need it.
- **Encrypted backup** (`scripts/production/backup.sh`): authenticate and decrypt it first, as described in
  `docs/runbooks/DISASTER_RECOVERY.md`. Its release and schema are in the manifest. Then use the decrypted dump in step 2.
  `bash scripts/production/restore-check.sh` rehearses such a restore next to the live database.

## 8. Rollback

A failed deployment without a migration is rolled back automatically (exit status 20). To go back later by hand:

```bash
bash scripts/rollback.sh                  # the release before the current one
bash scripts/rollback.sh --to <tag>       # a specific release
```

It starts a release only when its image expects exactly the current database schema, then repeats the health and smoke checks. PostgreSQL
and Redis are not touched. `.env` is not versioned: undo a setting that the new release needed by hand.

| Exit status | Meaning |
| --- | --- |
| 0 | Restored, verified and recorded as the current release |
| 21 | **Refused, nothing changed.** Usually the database has been migrated since |
| 22 | Started, but not healthy or the smoke test failed |
| 75 | A deployment is running |

**After a migration** the old release cannot start: its start command fails on a schema revision it does not know. Nothing is restored or
downgraded automatically. Choose:

| | A. Fix forward (preferred) | B. Restore the backup |
| --- | --- | --- |
| Data | Nothing is lost | **Every write since the backup is lost**: chats, uploads, accounts, settings |
| When | The cause is understood and can be corrected quickly | The migration damaged data, or no fix is in sight |
| How | Commit the correction, wait for CI, then `bash scripts/deploy.sh --commit <sha>` | Section 7, with the backup that the deployment printed |

- While deciding, stop further writes: `docker compose stop web backend ingest-worker`.
- The failed deployment prints the backup and its time. They are also in `.deploy/releases/<tag>.json` (`backup`, `backup_at`,
  `schema_before`, `schema_after`).
- After several failed attempts, use the backup marked `<== fits`: the newest one that the last successful release can run on.
- Never run `alembic downgrade` in production: some downgrades drop tables or change balances.

## 9. If the deployment fails

`scripts/deploy.sh` prints the step it reached (`==> n/10`) and ends with an exit status:

| Exit status | Production now | What to do |
| --- | --- | --- |
| 1 | The previous release, untouched | Fix the cause (table below). Rerun. |
| 20 | The previous release, restored and verified | Read the log below. Fix the release, then deploy it. |
| 21 | The new, failing release; database migrated | Section 8, "After a migration". On a first deployment: fix the cause and rerun. |
| 22 | Not verified | `docker compose ps`; the log below; section 1. |
| 75 | Unchanged | Another deployment or rollback is running. Wait. |

The record of every attempt is `.deploy/releases/<tag>.json`. Container states and logs of a failed release are in
`.deploy/releases/<tag>.log`; they can hold user data.

If the script itself was killed (server restart, `kill -9`), run it again: it reports the interrupted attempt and its backup.

| Failed at | State of the system | What to do |
| --- | --- | --- |
| 1 Source | Nothing changed | Fix git access or local changes (`git status`). |
| 2 Validate `.env` | Nothing changed | Fix the listed `.env` names. |
| 3 Release tag | Nothing changed | The tree is not clean. `git status`; commit or remove local changes. |
| 4 Build | Old version still serving | Read the build error. Check disk space (`df -h`) and outbound internet. |
| 5 Start DB/Redis/proxy | Old app still serving | `docker compose ps`; `docker compose logs postgres redis egress-proxy`. |
| 6 Preflight | Old app still serving | The message names the setting or check. A "parser sandbox" failure means a kernel or Docker issue (`bash scripts/preflight.sh`). For "no configured LLM provider can answer", see "AI providers cannot be reached" below. |
| 7 Backup | Old app still serving; DB not migrated | Fix the cause (disk space, postgres, backup key). **Do not skip the backup.** |
| 8 Migrate | DB unchanged (one transaction); old app still serving | Read the alembic error. Report it to the developers. Do not edit the database by hand. |
| 9 Start / health | See the exit status | The log named above. |
| 10 Smoke test | See the exit status | See the table below. |

**Smoke test failures.** The test runs on the server against the public address. If the server cannot reach its own public address (NAT), deploy
with `SMOKE_RESOLVE_IP=127.0.0.1`; otherwise a healthy release is rolled back.

| Failing check | Usual cause | Check |
| --- | --- | --- |
| `/health` no HTTPS connection | DNS not pointing here, ports 80/443 blocked, certificate not issued yet | `docker compose logs web`; `getent hosts <APP_DOMAIN>`; cloud firewall |
| `/health` 503 | Database or Redis down | `docker compose ps`; `docker compose logs postgres redis backend` |
| No HTTP→HTTPS redirect | Port 80 blocked | Cloud firewall / `ufw status` |
| `/login` not 200 | `web` container down | `docker compose logs web` |
| `/api/auth/me` not 401 (502/504) | Backend down or starting | `docker compose logs backend` |

## 10. Common tasks

**A user or admin is locked out** after 5 wrong passwords (accepted risk SEC-01). The lock does not expire.
- An admin can issue an unlock key in the admin UI (Admin › System).
- If the only admin is locked out, run:

```bash
docker compose exec backend python backend/scripts/unlock_admin.py <admin e-mail>
docker compose exec backend python backend/scripts/set_admin_password.py <admin e-mail>   # optional new password
```

**AI providers cannot be reached.** Every answer is "unavailable", or the preflight stops the deployment. Check from the
new image (free of charge, never prints a key):

```bash
docker compose run --rm --no-deps backend python -m backend.app.preflight --check-providers
```

| Message | Meaning | Action |
| --- | --- | --- |
| no connection | The proxy is down, refuses the host, or cannot resolve it | `docker compose logs egress-proxy`: `TCP_DENIED/403` = not in the allowlist; `503` = server DNS or firewall |
| no reply in time | The connection opened but stayed silent | Retry; check the server's firewall |
| API key rejected / no credit left | The provider refused the key | Fix the key or the account |
| throttled | The provider limits this key for now | Wait. This alone does not stop a deployment |
| provider outage | The provider returned a server error | Check the provider's status page, then retry |

One LLM provider that can answer is enough; the others are only warnings, as is Tavily.

**An outbound web fetch is blocked.** `docker compose logs egress-proxy` shows `TCP_DENIED/403 ... <host>`. To allow the host:
1. Add it to both `docker/egress-proxy/allowed_domains.txt` and `SSRF_ALLOWED_DOMAINS` in `.env`.
2. Commit the change.
3. Run `bash scripts/deploy.sh`.

**Disk space.**
- `df -h`
- `docker system df`
- Old release images stay on disk (accepted risk OPS-07). Remove one specific old tag only when you no longer need it for rollback:
  `docker image rm sap-brim-backend:<old tag> sap-brim-web:<old tag>`.
