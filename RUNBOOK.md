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

> **Warning:** Rolling back after a schema change does **not** work. Take a database backup before every
> deployment. `scripts/deploy.sh` does it automatically. Restoring that backup is the only way back.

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
- `image_tag.txt`
- `SHA256SUMS`

**Scheduled run.** Daily at 02:15 (DEPLOYMENT_PLAN.md step 11). Check that it runs:

```bash
tail -n 20 /opt/clyptus/backups/backup.log
```

**Retention.** 14 days by default. Set `BACKUP_KEEP_DAYS` to change it.

**Copy off the server.** The script does not do this. Copy the folders to another machine regularly (accepted risk OPS-02).

## 7. Restore a backup (UNTESTED: rehearse on a test server first)

This procedure never overwrites the live database. It restores into a new database, then swaps names. The old
database is kept as `sap_brim_ai_before_restore_<time>`, so you can investigate it.

```bash
cd /opt/clyptus/app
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
  -c "ALTER DATABASE sap_brim_ai RENAME TO sap_brim_ai_before_restore_$STAMP" \
  -c "ALTER DATABASE sap_brim_ai_restore RENAME TO sap_brim_ai"

# 4. Start the application image that matches the restored schema
export IMAGE_TAG="$(cat "$B/image_tag.txt")"
docker compose up -d --no-deps --no-build backend ingest-worker web
printf '%s\n' "$IMAGE_TAG" > .deploy/production-image-tag
bash scripts/smoke_test.sh
```

Notes:
- If `image_tag.txt` says `unknown`, use the tag that was running before the failed deployment. `docker image ls sap-brim-backend` lists them.
- If `.env` was lost, restore it from `env.backup`: `cp "$B/env.backup" .env && chmod 600 .env`.
- Delete `sap_brim_ai_before_restore_*` only after you have confirmed you no longer need it.

## 8. Rollback

1. Compare the database revision now with the one in the pre-deployment backup:

   ```bash
   docker compose exec -T postgres psql -U sap_brim_ai -d sap_brim_ai -tAc 'SELECT version_num FROM alembic_version'
   cat "$(ls -d /opt/clyptus/backups/minimal-* | tail -n 1)/alembic_revision.txt"
   ```

2. **Same revision** (the release had no migration). Switch the images back:

   ```bash
   export IMAGE_TAG=<previous tag, printed by deploy.sh or from image_tag.txt>
   docker compose up -d --no-deps --no-build backend ingest-worker web
   printf '%s\n' "$IMAGE_TAG" > .deploy/production-image-tag
   bash scripts/smoke_test.sh
   ```

3. **Different revision** (the release migrated the database). Switching images **will not work**: the old
   backend refuses to start against a newer schema. Use section 7 with the pre-deployment backup.
   - Writes made since that backup are lost.

## 9. If the deployment fails

`scripts/deploy.sh` prints the step it reached (`==> n/9`).

| Failed at | State of the system | What to do |
| --- | --- | --- |
| 1 Pull | Nothing changed | Fix git access or local changes (`git status`). Rerun. |
| 2 Validate `.env` | Nothing changed | Fix the listed `.env` names. Rerun. |
| 3 Release tag | Nothing changed | The tree is not clean. `git status`; commit or remove local changes. |
| 4 Build | Nothing changed; old version still serving | Read the build error. Check disk space (`df -h`) and outbound internet. Rerun. |
| 5 Start DB/Redis/proxy | Old app still serving | `docker compose ps`; `docker compose logs postgres redis egress-proxy`. |
| 6 Preflight | Old app still serving | The message names the setting or check. A "parser sandbox" failure means a kernel or Docker issue (`bash scripts/preflight.sh`). For "no configured LLM provider can answer", see "AI providers cannot be reached" below. |
| 7 Backup | Old app still serving; DB not migrated | Fix the cause (disk space, postgres). **Do not skip the backup.** Rerun. |
| 8 Migrate | DB unchanged (one transaction); old app still serving | Read the alembic error. Report it to the developers. Do not edit the database by hand. |
| 9 Start / health | New app containers unhealthy; DB already migrated | `docker compose logs --tail=200 backend`. If not fixable quickly: section 8, Rollback. |
| Smoke test | App running, a check failed | See the table below. |

**Smoke test failures**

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
