# Deployment Guide

Incident response and disaster recovery runbook: [docs/INCIDENT_RESPONSE_AND_RECOVERY.md](docs/INCIDENT_RESPONSE_AND_RECOVERY.md).

Verified deployment limits and open production gates: [docs/PRODUCTION_VERIFICATION_2026-12-04.md](docs/PRODUCTION_VERIFICATION_2026-12-04.md) and [docs/PRODUCTION_READINESS_FINAL_REPORT.md](docs/PRODUCTION_READINESS_FINAL_REPORT.md). The production deploy script requires a reviewed clean Git tree, uses a unique image tag for each build, and holds a host `flock` lock across the deployment. Review and approve the pending changes before committing; no commit or deployment is performed by this review. Keep previous image tags for rollback.

How to run Clyptus.AI (SAP BRIM Knowledge Assistant) on a Linux server with Docker, with HTTPS on your own domain.

- Local development (database in Docker, backend and frontend on your machine): **[SETUP.md](SETUP.md)**.
- Database access, backups and SQL examples: **[docker.md](docker.md)**.
- Owner decisions to settle before going live (secret rotation, knowledge-base licensing, approved LLM providers): **[HUMAN_ACTIONS.md](HUMAN_ACTIONS.md)**.

## Contents

1. [What gets deployed](#1-what-gets-deployed)
2. [What you need](#2-what-you-need)
3. [Prepare the server](#3-prepare-the-server)
4. [Get the code](#4-get-the-code)
5. [Create the `.env` file](#5-create-the-env-file)
6. [Start the stack](#6-start-the-stack)
7. [Load the knowledge base](#7-load-the-knowledge-base)
8. [Sign in and check the deployment](#8-sign-in-and-check-the-deployment)
9. [Day-to-day operations](#9-day-to-day-operations)
10. [Troubleshooting](#10-troubleshooting)
11. [Other ways to host it](#11-other-ways-to-host-it)
12. [Go-live checklist](#12-go-live-checklist)

---

## 1. What gets deployed

`docker-compose.prod.yml` runs these containers on one server (plus `redis` for shared rate limits):

```text
 Browser ──HTTPS──▶ web (Caddy, ports 80/443) ──▶ backend (FastAPI, :8000) ──▶ postgres (PostgreSQL 16 + pgvector)
                     ├─ serves the React app              ├─ runs DB migrations on start      └─ volume: pgdata
                     ├─ /api/* and /health → backend       └─ reads ./knowledge_base
                     └─ gets the HTTPS certificate (Let's Encrypt)
```

| Container | Built from | Published | Data kept in |
| --- | --- | --- | --- |
| `web` | `frontend/Dockerfile` + `frontend/Caddyfile` | ports 80 and 443 | volumes `caddy_data`, `caddy_config` (certificates) |
| `backend` | `backend/Dockerfile` | no (only reachable through `web`) | bind mount `./knowledge_base` (source documents, admin uploads) |
| `ingest-worker` | same image as `backend`, command `python -m backend.app.ingestion.worker` | no | bind mount `./knowledge_base`; its queue is in `pgdata` |
| `postgres` | `pgvector/pgvector:0.8.7-pg16` | no | volume `pgdata` (users, chats, documents, embeddings) |

The browser only ever talks to `https://<your domain>`: the app is served at `/` and the API at `/api`, so no CORS or API address has to be configured.

## 2. What you need

| Item | Minimum | Notes |
| --- | --- | --- |
| Linux server (VM) | 2 vCPU, **4 GB RAM**, 30 GB disk | 8 GB RAM recommended. Ubuntu 22.04/24.04 is assumed below. The backend loads PyTorch and an embedding model (about 1.5 GB RAM). |
| Domain name | one host name, e.g. `assistant.example.com` | A DNS **A** record (and **AAAA** if the server has IPv6) pointing at the server's public IP. |
| Open ports | 22 (SSH), **80** and **443** (TCP), 443/UDP optional | Port 80 is needed for the Let's Encrypt certificate. |
| LLM API key | at least one | Groq is the default provider: <https://console.groq.com/keys>. Gemini and OpenRouter are fallbacks. |
| Tavily API key | optional | Web search fallback and SAP images: <https://app.tavily.com>. |

The 4 GB minimum above is for a small baseline-model installation, not a BGE-M3 capacity guarantee. With BGE-M3 enabled, API and external ingestion processes each hold their own encoder plus MiniLM, retrieval matrices and metadata. Plan approximately 12–16 GB host RAM as an initial sizing estimate, then set container limits from measured peak resident memory under simultaneous chat and ingestion. Do not assume the default 3 GB API/worker limits fit a large BGE corpus. Retain free disk space for the image build, model cache, database/WAL, backups and temporary extraction; avoid building on a nearly full host.

Production startup requires enabled rate limits, a valid Redis URL, `SSRF_REQUIRE_PROXY=True` and an approved `OUTBOUND_HTTP_PROXY_URL`. Compose provides the backend's Redis URL and the outbound proxy (`egress-proxy`). All outbound HTTPS uses that proxy, including the Groq, Gemini, OpenRouter and Tavily SDKs; the backend has no direct internet route and no DNS for public names. Validate the route on the deployment host with `python -m backend.app.preflight --check-providers`. Provider configuration preflight recognizes `LLM_API_KEY` only as the legacy OpenRouter alias; it is not a Groq or Gemini credential.

## 3. Prepare the server

SSH into the server, then:

```sh
# Docker Engine + Compose plugin (official convenience script)
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"      # run docker without sudo; log out and back in afterwards

# Check (log in again first)
docker version
docker compose version               # must be v2.x

# Firewall (if ufw is enabled)
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443
```

On a cloud provider, also open ports 80 and 443 in the instance's security group / network firewall.

Check DNS before continuing; it must print the server's public IP:

```sh
getent hosts assistant.example.com
```

## 4. Get the code

```sh
sudo mkdir -p /opt/clyptus && sudo chown "$USER": /opt/clyptus
git clone https://github.com/vamshiyadav-06/SAP_chatbot.git /opt/clyptus/app
cd /opt/clyptus/app
```

All later commands run in this folder.

The backend container runs as user id `1000` and saves admin-uploaded documents into `./knowledge_base`. Make sure that user id can write there:

```sh
id -u                                   # if this prints 1000, nothing to do
sudo chown -R 1000:1000 knowledge_base  # otherwise (or set APP_UID in .env to your id)
```

## 5. Create the `.env` file

```sh
cp .env.example .env
chmod 600 .env
```

Generate one random value for **each** secret below (run the command once per value):

```sh
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Open `.env` (`nano .env`) and set:

| Setting | What to put there |
| --- | --- |
| `APP_DOMAIN` | your host name without `https://`, e.g. `assistant.example.com` |
| `ALLOWED_ORIGINS` | the same name with `https://`, e.g. `https://assistant.example.com` |
| `POSTGRES_PASSWORD` | a new random value (database superuser) |
| `SAP_BRIM_DB_PASSWORD` | a new random value (application database user) |
| `DATABASE_URL` | replace `change-me-app-password` with the **same** value as `SAP_BRIM_DB_PASSWORD`; keep `@postgres:5432` |
| `JWT_SECRET` | a new random value (signs login tokens; at least 32 characters) |
| `REDIS_PASSWORD` | a new random value, e.g. `openssl rand -hex 32` (protects the private Redis service that shares rate limits and login lockout between workers; `docker compose` refuses to start without it) |
| `SUPER_ADMIN_EMAIL`, `SUPER_ADMIN_PASSWORD` | your admin login (password 12-72 characters) |
| `GROQ_API_KEY` (and/or `GEMINI_API_KEY`, `OPENROUTER_API_KEY`) | at least one LLM key |
| `GROQ_API_KEY_FALLBACK_1` to `_3` (same for `GEMINI_` and `OPENROUTER_`) | optional extra keys for the worst case, see [Fallback API keys](#fallback-api-keys) |
| `WEB_SEARCH_API_KEY` | Tavily key, optional |
| `APP_UID` | only if `id -u` was not `1000` |
| `REGISTRATION_ENABLED` | `True` shows the Register button (open sign-up, no e-mail verification: anyone can use your LLM quota); `False` hides it and you create users with `backend/scripts/create_user.py`. It is built into the web image, so rebuild after changing it. |

Everything else can stay as it is. Notes:

- `.env` sets `COMPOSE_FILE=docker-compose.prod.yml`, so the plain `docker compose ...` commands in this guide use the production stack. Run them from the repository folder.
- The database passwords are applied **only when the database volume is created** (first start). Changing them later in `.env` does not change the database; see [Rotate secrets](#rotate-secrets).
- The backend refuses to start in production with an empty or short `JWT_SECRET`, a `change-me` database or admin password, or a `localhost`/wildcard `ALLOWED_ORIGINS`. The reason is printed in `docker compose logs backend`.
- `EMBEDDING_MODEL` must stay equal to the value used where the knowledge base was embedded (the template value matches the development template).

## 6. Start the stack

**If you will restore a backup in step 7 (option A), do that first and start the full stack afterwards.**

```sh
scripts/production/deploy.sh
```

The script refuses to continue unless `.env` is safe: it rejects template placeholders (including the database superuser password, which nothing else checks), a missing `ENVIRONMENT=production`, a mismatch between `ALLOWED_ORIGINS` and `APP_DOMAIN`, reused or short secrets, a `DATABASE_URL` password that differs from `SAP_BRIM_DB_PASSWORD`, and a missing LLM key. It then builds the images, starts the egress proxy, runs the backend preflight (`python -m backend.app.preflight --expect-production --check-db --check-parser --check-providers`) inside the new image, takes a verified backup (skipped only while the database has no tables), migrates the database, starts the new version, and waits for the health checks and the public smoke test. The preflight contacts the configured LLM providers through the proxy using free model-list calls, and stops the deployment when none of them can answer; `/health` and `/health/ready` never depend on a provider. It never deletes a volume. Run `python3 scripts/production/validate_env.py` on its own at any time to check `.env`.

(`docker compose up -d --build` still works, but skips all those checks; the compose file itself defaults the backend to `ENVIRONMENT=production` and closed sign-up.)

The first build downloads Python packages, PyTorch (CPU), the embedding model and the OCR models, and builds the React app. It takes about 10-20 minutes; later builds reuse the cache.

Check that everything runs:

```sh
docker compose ps                       # postgres "healthy", backend "healthy" (after up to 2 minutes), web "running"
docker compose logs -f backend          # wait for "SAP BRIM AI backend ready to accept requests."  (Ctrl+C to stop following)
curl https://assistant.example.com/health
# {"status":"healthy","database":{"status":"connected"}}
```

What happens on first start:

1. `postgres` creates the `sap_brim_ai` role and database with the `vector` extension (`docker/postgres/init`).
2. `backend` applies all database migrations (`alembic upgrade head`), creates the super admin from `.env`, then starts the API.
3. `web` obtains the HTTPS certificate for `APP_DOMAIN` (watch `docker compose logs web` if the site does not open).

## 7. Load the knowledge base

A new database contains no documents, so Scholar mode has nothing to retrieve until you do **one** of the following.

### Option A (recommended): restore a backup of an existing installation

This copies everything: documents, embeddings, source tiers, users and chats, so nothing has to be re-embedded.

**On the existing machine** (for example the development PC, with its database container running), make a backup as the application role, which exists on every installation:

```sh
docker exec sap_assistant_postgres pg_dump -U sap_brim_ai -d sap_brim_ai -Fc -f /tmp/sap_brim_ai.dump
docker cp sap_assistant_postgres:/tmp/sap_brim_ai.dump ./sap_brim_ai.dump
scp ./sap_brim_ai.dump <user>@<server>:/opt/clyptus/
```

Also copy documents that were uploaded through the admin portal and are not in Git: copy the existing `knowledge_base/documents/` folder into `/opt/clyptus/app/knowledge_base/documents/` on the server (for example with `scp -r` or `rsync`).

**On the server**, before the first full start (fresh `pgdata` volume):

```sh
docker compose up -d postgres                                   # database only; wait until "healthy" in: docker compose ps
docker compose cp /opt/clyptus/sap_brim_ai.dump postgres:/tmp/sap_brim_ai.dump
docker compose exec postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d sap_brim_ai --no-owner --role=sap_brim_ai --no-comments --exit-on-error /tmp/sap_brim_ai.dump'
docker compose exec postgres rm /tmp/sap_brim_ai.dump
docker compose up -d --build                                    # backend migrates the restored data to the current version
```

`pg_restore` prints nothing when it succeeds. It must run against the empty database created on first start; if it reports that objects already exist, the database is not empty: stop and check before going further. Users and admins from the backup can sign in with their existing passwords; `SUPER_ADMIN_EMAIL` only creates an admin if that e-mail does not exist yet.

### Option B: start empty and ingest the documents

1. Index every document in `knowledge_base/documents/` (PDF, TXT, MD); this is CPU-heavy and takes a while:

   ```sh
   docker compose exec backend python backend/app/ingestion/ingest.py
   ```

   Or upload files in the admin portal (**Document Manager & Ingestion**) and click **Process All Documents**.

2. Set each document's **source tier**. New documents start as `self_authored`, which retrieval skips (`INCLUDE_SELF_AUTHORED_DOCS=False`), so Scholar finds nothing until tiers are set. The admin UI has no tier control yet; use the API with an admin token:

   ```sh
   DOMAIN=https://assistant.example.com
   TOKEN=$(curl -s "$DOMAIN/api/auth/admin-login" -H 'Content-Type: application/json' \
     -d '{"email":"admin@your-company.com","password":"<admin password>"}' \
     | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')

   # list documents (id, filename, tier)
   curl -s "$DOMAIN/api/documents?page_size=200" -H "Authorization: Bearer $TOKEN"

   # classify one document
   curl -s -X PATCH "$DOMAIN/api/documents/<document_id>/tier" -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' -d '{"source_tier":"official_sap"}'
   ```

   Tiers: `official_sap`, `sap_partner_or_book`, `official_sap_domain`, `forum`, `self_authored`, `github_repo`, `unknown`. `HUMAN_ACTIONS.md` lists the project-generated documents that should stay `self_authored`.

## 8. Sign in and check the deployment

| Who | URL |
| --- | --- |
| Super admin | `https://<domain>/admin/login` |
| Individual users (sign up themselves) | `https://<domain>/login` |
| Organisation members | `https://<domain>/organisation/login` |

Smoke test after every deployment:

- [ ] `https://<domain>/health` returns `"healthy"`, and `http://<domain>` redirects to HTTPS.
- [ ] Admin login works, and the admin **Document Manager** lists the expected documents as processed.
- [ ] A **Sprint** question gets an answer that streams in word by word (if it arrives all at once at the end, see Troubleshooting).
- [ ] A **Scholar** question about a document in the knowledge base gets an answer.
- [ ] Sign-up, sign-in and sign-out work for a normal user.

The interactive API documentation (`/docs`) is switched off in production and is not forwarded by the web container.

## 9. Day-to-day operations

All commands run in `/opt/clyptus/app`.

### Status and logs

```sh
docker compose ps
docker compose logs -f backend          # or: web, postgres
docker compose logs --since 1h backend
```

Container logs are rotated automatically (5 files of 10 MB per container).

### Update to a new version

```sh
git pull
scripts/production/deploy.sh            # validates .env, preflights, backs up, then replaces the running version
docker compose ps                       # backend becomes "healthy" again after the migrations ran
```

`scripts/production/deploy.sh` is `scripts/deploy.sh` with the encrypted backup (it needs `BACKUP_ENCRYPTION_KEY_FILE`). It backs up, migrates, starts the new version, and records it in `.deploy/production-image-tag` only after the health and smoke checks pass. Exit statuses are listed in [RUNBOOK.md](RUNBOOK.md), section 9; the interface for Jenkins is in [docs/runbooks/JENKINS_DEPLOYMENT_CONTRACT.md](docs/runbooks/JENKINS_DEPLOYMENT_CONTRACT.md).

### Roll back

A release that fails its health or smoke checks is rolled back automatically, unless it migrated the database. To go back later:

```sh
bash scripts/rollback.sh                  # the release before the current one; refuses when the database schema does not match
```

An older release **cannot** start on a newer database schema, even if the migration only added tables: its start command fails on a revision
it does not know. After a migration, deploy a corrected version or restore the backup ([RUNBOOK.md](RUNBOOK.md), section 8).

Do not run `docker compose down -v` (it deletes the database volume).

### Backups

Back up the database daily and keep copies **off the server**. `scripts/production/backup.sh` writes a dump, reads it back completely, archives `knowledge_base/documents/` and the generated files, encrypts and signs the set together with its release and schema revision, optionally uploads it, and removes sets older than 14 days (never the newest one, nor those of the current release and later attempts). Files are `0600` in a `0700` directory.

```sh
scripts/production/backup.sh                                   # one backup now; the file must not be empty
BACKUP_UPLOAD_CMD='rclone copy "$1" remote:clyptus-backups'   scripts/production/install-backup-cron.sh                    # daily at 02:00, log in .deploy/backup.log
```

`BACKUP_UPLOAD_CMD` is run once per new file with the file as `$1` (any command: `rclone`, `rsync`, `aws s3 cp`). Without it the backup stays on the server and the script warns. Settings: `BACKUP_DIR` (default `/opt/clyptus/backups`), `BACKUP_KEEP_DAYS`.

**Prove the restore.** After the first backup and then monthly, run `scripts/production/restore-check.sh`: it loads the newest dump into a scratch database next to the live one, checks the schema revision, counts tables and users, and drops only that scratch database.

Also back up `.env` (it holds the only copy of your secrets) and `knowledge_base/documents/` (admin uploads). The backups contain user data and chat history: store them encrypted and with restricted access.

**Restore** a backup: follow [Option A](#option-a-recommended-restore-a-backup-of-an-existing-installation) on a fresh database. To restore over a running installation, restore into a new database next to it first and check it, as described in [docker.md §8](docker.md#8-backup-and-restore). Never delete the `pgdata` volume (`docker compose down -v`) without a verified backup.

### GitHub ingestion in production

GitHub knowledge ingestion cannot work in this stack: its crawler runs in `ingest-worker`, which deliberately has no route out. **Recommended for launch:** add this line to `.env` (neither template sets it to false):

```sh
GITHUB_INGESTION_ENABLED=false
```

Apply it to a running stack with `docker compose up -d --no-deps --no-build --force-recreate backend ingest-worker` (load `IMAGE_TAG` first: RUNBOOK.md, section 0). Admins then see that the feature is disabled, and starting, resuming or retrying a GitHub job answers 409. Repository URLs can still be stored, and an old job can still be stopped. Uploads, document processing, chat and the Knowledge monitor do not depend on it. Left on, a started job ends with failed links but harms nothing else.

### Data privacy and deletion

- Chats, messages, memories and account-owned attachments are private to the authenticated account and are removed by account deletion through their database cascades. Attachment cleanup is available through `ATTACHMENT_RETENTION_DAYS` (default 365 days); run the purge in dry-run mode first and use `--apply` only after the retention policy is approved.
- Uploaded knowledge-base documents remain available until an authorized document deletion. That operation removes the document, staged ingestion rows, chunks and embeddings, invalidates the retrieval cache and removes the stored source file. Ingestion tasks reference the document with cascading foreign keys, so a deleted document cannot be promoted by a retry.
- Generated exports are private to their owner, default to a 14-day TTL (`GENERATED_FILE_TTL_DAYS`), and are now removed during account deletion. The generated-file directory must be protected like the database volume.
- Application logs and audit records must not contain document contents, credentials or tokens. Set log retention according to the organisation's approved legal/security policy; no automatic deletion period is assumed for audit evidence.
- External LLM calls use the configured provider allowlist and bounded/redacted prompts. The data owner must approve provider retention and training terms before enabling a cloud provider or external vision processing (`VISION_EXTERNAL_ENABLED`).

Encrypted backups are a separate retention boundary: deleting a live record does not erase copies already present in retained backups. Keep the documented backup retention (14 days by default), restrict restore access, and after a privacy deletion restore only into an isolated environment unless the data owner approves a live recovery. Reapply the deletion decision after a restore when legally required.

### Rotate secrets

**Keys that were committed to Git (`685bb31`, Clyptus-Soft history) must be rotated.** That commit put the Groq, Google Gemini and OpenRouter API keys into `.env.example`. Create a **new** key at each provider's console, put it in the server `.env`, then delete (revoke) the old key there. Never reuse a value from Git, chat or a template. The history was not rewritten; removing it from Clyptus-Soft needs a force-push that only the repository owner should decide.

- **`JWT_SECRET`:** change it in `.env`, then `docker compose up -d backend`. Every user is signed out.
- **LLM / Tavily keys:** change them in `.env`, then `docker compose up -d backend`.
- **Database application password:** the database keeps its own copy, so change both:

  ```sh
  NEW='<new random value>'
  docker compose exec postgres sh -c "psql -U \"\$POSTGRES_USER\" -d postgres -c \"ALTER ROLE sap_brim_ai PASSWORD '$NEW'\""
  # then set SAP_BRIM_DB_PASSWORD and the password inside DATABASE_URL in .env to the same value, and:
  docker compose up -d backend
  ```

- **Admin password:** `docker compose exec backend python backend/scripts/set_admin_password.py admin@your-company.com` (prompts for the new password).

### Restart and stop

```sh
docker compose restart backend          # e.g. after editing .env: use "docker compose up -d backend" instead, which reloads .env
docker compose stop                     # stop everything; data is kept
docker compose up -d                    # start again
```

### Capacity

The backend runs **one** worker process on purpose: rate limits, login lockout and the Stop button for answers that keep generating after the browser leaves are tracked inside that process (`KNOWN_ISSUES.md` STREAM-001). For more capacity, give the server more CPU and RAM. Running several workers or replicas first needs `REDIS_URL` (shared rate limits) and the STREAM-001 fix.

**Many users at once.** The number of answers that run at the same time is bounded, so one burst of questions cannot take the service down:

| Setting (`.env`) | Default | Meaning |
| --- | --- | --- |
| `MAX_CONCURRENT_ANSWERS` | 16 | answers running at once (0 = no limit) |
| `ANSWER_QUEUE_MAX` / `ANSWER_QUEUE_WAIT_SECONDS` | 32 / 15 | how many more may wait for a slot, and for how long; everyone beyond that gets an immediate "busy, try again" (HTTP 503 with `Retry-After`) |
| `MAX_CONCURRENT_ANSWERS_PER_USER` | 3 | one user cannot take every slot (HTTP 429) |
| `DATABASE_POOL_SIZE` / `DATABASE_MAX_OVERFLOW` / `DATABASE_POOL_TIMEOUT` | 10 / 20 / 10 | database connections, and how long a request waits for one before a clean 503 |
| `THREADPOOL_SIZE` | 64 | threads for synchronous endpoints (framework default is 40) |
| `SHUTDOWN_DRAIN_SECONDS` | 25 | on stop or redeploy, running answers get this long to finish and be saved (`stop_grace_period` is 30 s) |
| `WEB_SEARCH_TIMEOUT_SECONDS` | 15 | per call to the web-search provider |

A slot lasts as long as the answer, including an answer that keeps generating after the browser left. Keep `MAX_CONCURRENT_ANSWERS + RAG_OPTIONAL_WORKER_LIMIT + 6 <= DATABASE_POOL_SIZE + DATABASE_MAX_OVERFLOW` (the optional retrieval workers of the RAG pipeline each hold one more connection, see "RAG stage flags"): each running answer can use a database connection, and sign-in and health checks need some left (the backend logs a `[CAPACITY]` warning at start if this is violated). `/health` has its own executor and a 3-second timeout, so a busy service still reports healthy and a stuck one reports unhealthy quickly instead of hanging. The limits are **per backend process**; with the single worker above they are the limits of the service.

These numbers are conservative defaults, not measured capacity. The provider quotas (Groq's free tier allows about 8,000 tokens a minute) usually limit throughput before the server does. Measure on staging with `scripts/staging/test-load.py` and the approved providers, then adjust.

### Document ingestion queue

"Process all documents" in Super Admin > Documents & ingestion puts the documents in a queue stored in PostgreSQL (migration `0021_ingestion_queue`). The `ingest-worker` container does the extraction, OCR and embedding, so the API container keeps answering chat questions at full speed. The backend container only adds documents to the queue and reports progress (`INGESTION_WORKER_MODE=external`).

- **Uploads of any size.** Admins can drop or pick whole folders, including subfolders. The browser sends them in batches of at most `UPLOAD_MAX_FILES_PER_REQUEST` files and `MAX_TOTAL_UPLOAD_BYTES` bytes, and the folder structure is kept under `knowledge_base/documents/`. A file whose content is already in the knowledge base is skipped as a duplicate.
- **Large documents.** PDFs are processed `INGESTION_SEGMENT_PAGES` pages at a time, with a checkpoint after each segment. Restarting either container, or pressing Pause and then Resume, continues at the next segment instead of starting over. A finished document becomes searchable all at once. A document being re-processed stays searchable in its old version until the new one is complete.
- **Balancing.** The worker runs `INGESTION_MAX_CONCURRENCY` documents at once (default 2). At most one of them is a "heavy" document (estimated from size, page count and OCR need), and the rest run smallest first. When free memory drops below `INGESTION_MIN_FREE_MEMORY_MB`, or the CPU load is too high, it processes one document at a time.
- **Failures.** A failing document is retried up to `INGESTION_MAX_ATTEMPTS` times with growing delays, and never stops the other documents. A document that crashes the worker each time is marked failed after its attempts are used up.
- **Status.** `docker compose logs -f ingest-worker` shows the worker's log. If the admin page says "No ingestion worker is running", start it with `docker compose up -d ingest-worker`. Queued work waits safely until then.
- **Sizing.** Each worker loads its own copy of the embedding model. Give it `INGEST_WORKER_CPUS` / `INGEST_WORKER_MEMORY` (default 2 CPUs and 3 GB). Raise `MAX_PDF_PAGES` (default 500) if you need larger PDFs; segments keep memory flat regardless.

### Monitoring and Redis

Point an uptime monitor at `https://<domain>/health` and alert on anything but HTTP 200. The endpoint returns 503 when the database or the Redis rate-limit store is unreachable.

#### Operations page, Prometheus and logs

The admin **System** page has an **Operations** card that needs nothing extra: questions in progress and in the last 15 and 60 minutes, retrieval time (p50 and p95), failing LLM providers, the ingestion queue, degraded (keyword-only) and unanswered questions, CPU and memory, recent server errors with their request ids, the latest weekly answer-quality evaluation (see [Weekly answer-quality evaluation](#weekly-answer-quality-evaluation)), and warnings when a check below fires. It shows warnings only while someone has the page open; for alerts that reach you, add Prometheus.

**Prometheus (optional).** The backend serves Prometheus text at `GET /metrics` when `METRICS_TOKEN` is set in `.env` (generate it with `openssl rand -hex 32`; empty turns `/metrics` off, and the backend refuses to start with a short value or one that reuses another secret). Only `Authorization: Bearer <METRICS_TOKEN>` gets an answer. Metric labels carry providers, models, stages, route templates and outcomes only, never users, chats, documents or question text.

- Run Prometheus on the compose `internal` network so it reaches `backend:8000` directly. Never publish `/metrics` through Caddy: the site forwards only `/api/*` and `/health`, and should stay that way.
- Mount `docker/monitoring/prometheus.yml` and `docker/monitoring/alerts.yml` in `/etc/prometheus/`, and a file holding only the token as `/etc/prometheus/metrics_token` (`chmod 600`).
- `docker/monitoring/alerts.yml` has the same checks as the Operations card (same names, thresholds and minimum volumes over 15 minutes; the two evaluation checks read the latest weekly run instead), plus `RevClyraBackendDown` when Prometheus cannot scrape at all. Check the file with `promtool check rules docker/monitoring/alerts.yml` before loading it.
- No Alertmanager is included: add an `alerting:` section and the delivery you use (e-mail, chat, paging) yourself.
- The ingestion worker exports no metrics of its own; the backend reports the queue from the database (tasks by status, the oldest waiting task, live workers, chunks indexed per hour).

**Logs.** In production (`docker-compose.prod.yml`) the backend and the ingestion worker write one JSON object per line (`LOG_FORMAT=json`): time, level, logger, message, `request_id` and `trace_id`. Read them with `docker compose logs backend | jq`. Every response carries an `X-Request-ID` header (a load balancer's own id of 8 to 64 letters, digits, `.`, `_` or `-` is kept), and a server error's response body names the same id, so a user's report can be matched to its log lines. The privacy filter still removes e-mail addresses, tokens and keys from every line, and question or document text is never logged.

If Redis stops after the backend started, rate limits and the login lockout keep working **per process** (the single backend worker) instead of failing every request; the backend logs `Shared rate-limit storage failed ... using per-process limits` once a minute and switches back by itself when Redis returns. Redis restarts on its own (`restart: unless-stopped`); `/health` stays 503 until it is back, which is what the alert is for.

### Weekly answer-quality evaluation

Once a week the server measures how well RevClyra answers SAP BRIM questions. The run sends the questions in `backend/evaluation/datasets/sap_brim_eval_v3.jsonl` (about 120: answerable, T-code, trap and unsupported questions) through the normal answering pipeline as a regular user. An LLM judge then checks each answer statement against the passages it cites. An answer is never judged by the provider that wrote it: the judge is Gemini by default, and an answer that came from Gemini (the answering chain falls back to it when Groq is limited) goes to a Groq judge instead; without a Groq key it stays unscored and is counted as self-judged. A run with more than 10 % of its questions unscored, or with any question that fell back to keyword-only retrieval, is not compared with the accepted run. It reports:

- search recall@10, official only for questions an SAP BRIM expert has validated (provisional until then);
- the share of unsupported claims and the citation correctness;
- required facts covered and forbidden claims made;
- T-code errors: wrong codes kept, correct codes removed;
- how many unsupported questions were refused or corrected;
- regressions against the accepted run.

The figures appear in the **Answer quality** panel of the Operations card and as `revclyra_eval_*` metrics on `/metrics`. Two checks warn: `RevClyraEvalRegression` (the latest run got worse than the accepted run) and `RevClyraEvalStale` (no run for more than 8 days, once a first run exists).

The evaluation tools are not in the backend image, so the run mounts this folder's `backend/evaluation` read-only into a one-off backend container. Add the job to the crontab of the user that runs `deploy.sh` (`crontab -e`). It runs on Mondays at 02:00, server time:

```cron
0 2 * * 1 cd /opt/clyptus/app && docker compose -f docker-compose.prod.yml run --rm -v /opt/clyptus/app/backend/evaluation:/app/backend/evaluation:ro backend python backend/evaluation/brim_eval.py --label weekly-$(date +\%F) --pause 5 >> "$HOME/revclyra-evaluation.log" 2>&1
```

- **Duration:** about 25-40 minutes for 120 questions, with a 5-second pause between questions for the provider limits.
- **Memory:** the one-off container loads the embedding model while it runs: about 2 GB on top of the running backend with BGE-M3. Keep that free on Monday nights.
- **Tokens:** each question costs about what a user's question costs (the summary reports the mean), plus one judge call. The run uses the same provider keys and quotas as users; on a free tier (see [Capacity](#capacity)) raise `--pause`. The judge needs `GEMINI_API_KEY`, and `GROQ_API_KEY` for answers Gemini wrote; without the Gemini key, add `--judge groq`, or `--judge none` for an unscored run. Judge calls share the providers' daily quotas with users: when a quota runs out mid-run the rest of the questions go unscored and the run is not compared. A label is never reused: a second run on the same day, or a run after an interrupted one, needs a new `--label`. The judge receives the question, the answer and the passages the model used: evaluation questions and knowledge-base text, never user chats.
- **Accepting a run:** the first run has nothing to compare with. Once its numbers look right, accept it as the baseline, and later runs report regressions against it:
  `docker compose -f docker-compose.prod.yml run --rm -v /opt/clyptus/app/backend/evaluation:/app/backend/evaluation:ro backend python backend/evaluation/brim_eval.py --accept-label weekly-2027-01-04`
- **Results** stay on the `evaluation_results` volume, in `/app/evaluation_results/brim_eval/<label>/`. `summary.json` holds the figures; `records.jsonl` holds the questions, answers and passages (admin-only). A label is never overwritten. `backup.sh` leaves them out: losing the volume loses only the history (run again and accept a new baseline).
- **Expert review:** the questions start as drafts checked against the knowledge base, not answers an expert has confirmed. To review them:
  1. On a development machine with the repository and its Python environment, run `python backend/evaluation/review/export_review.py --output review.xlsx`. It writes a spreadsheet for SAP BRIM experts: Approve, Fix or Reject each question, with the expert's name in the Reviewer column.
  2. Check the returned file with `python backend/evaluation/review/import_review.py --input review.xlsx --dry-run`.
  3. Run the same command without `--dry-run`, then commit and deploy the dataset.
  4. On the server, check its quotes against the knowledge base: `docker compose -f docker-compose.prod.yml run --rm -v /opt/clyptus/app/backend/evaluation:/app/backend/evaluation:ro backend python backend/evaluation/brim_dataset.py --check-sources`.

  A changed dataset is not compared with the accepted run until you accept a run made with it.

### Fallback API keys

Each provider can have up to three extra keys for the worst case: `GROQ_API_KEY_FALLBACK_1` to `_3`, `GEMINI_API_KEY_FALLBACK_1` to `_3`, `OPENROUTER_API_KEY_FALLBACK_1` to `_3`. The names are in `.env.example`; leave a value empty to leave that slot unused. Put a key in, run `docker compose up -d backend`, and it is used automatically; nothing else needs changing.

Order: the normal key first, then fallback 1, 2, 3. The next key is tried **only** when the key before it is rejected (401/403), out of credit (402) or out of quota (429). A problem that is not the key's fault (an empty reply, a too-long prompt) does not use up the other keys. A key that failed is skipped for a while (a rejected key for an hour, a rate limit for the provider's retry time) while the next key answers. Only when every key of a provider fails does the request move on to the next provider (Groq, then Gemini, then OpenRouter, then web search). A streamed answer never changes key after text was sent. Use a separate key for each slot, ideally from a separate account, since keys of one account share one quota. Key values are never logged. The OpenRouter tier also needs paid models in `LLM_OPENROUTER_MODELS` or `LLM_ALLOW_FREE_TIER=True`.

### RAG stage flags

The answer pipeline has seven switches for the staged-RAG changes (`docs/superpowers/specs/2026-11-14-rag-stage-architecture-design.md`, and, for the gap-closure round, a 2026-11-16 design document that is not in this repository). Set them in `.env`; a flag set to false restores the previous behavior of that stage, so the four default-on flags set to false give the pipeline as it was before, apart from the always-on pieces listed under "Gap-closure round" below.

| Setting (`.env`) | Default | Meaning |
| --- | --- | --- |
| `RAG_STAGE_TRACE_ENABLED` | True | per-stage timings in admin diagnostics and one log line (no query text; keyed by `query_hash`, the same fingerprint as the `answer_validation` line). Also tags every log record the answer emits while it runs with the question's trace id (`record.trace_id`; the record's message is never rewritten). Only the app's console formatter (`AppLogFormatter`, installed by `setup_logging`) renders it, as `... [INFO] trace=<id> <message>`; other handlers and formatters (uvicorn's, a file or JSON handler, test capture) show the bare message unless they use the attribute. The same id is `stage_trace.trace_id` in the admin diagnostics and never appears in a regular user's payload |
| `EVIDENCE_QUALITY_ENABLED` | True | de-duplicate, release-conflict penalty, missing aspects/identifiers, sufficiency verdict (needed by the next two) |
| `ADAPTIVE_RAG_ROUTER_ENABLED` | True | lightweight / hybrid / multi-hop retrieval mode. **Changed 2026-11-16:** with the router on, a simple SAP question runs one small probe retrieval whatever `SIMPLE_SAP_FAST_PATH_ENABLED` says (default False); a probe hit uses lightweight retrieval (fewer passages), a miss goes on to the full pipeline (one extra small retrieval). `False` restores the old behavior exactly |
| `CORRECTIVE_RETRIEVAL_ENABLED` | True | one deterministic follow-up retrieval round (needs `EVIDENCE_QUALITY_ENABLED`). **Changed 2026-11-16:** it now also fires on weak confidence or on a question part with no passage (before: only a named identifier or module missing from the passages), with keyword-variant follow-ups; retry passages are reranked against the original question and can raise a part's score (the single-part score and document match too), which can switch off a web fallback that fires today. The rerank boosts then come from the question, but `rerank_kb` adds them to each passage's retrieval score, which was computed for the follow-up query, so the follow-up's wording still has a small, nonzero effect on the score. `False` restores the old behavior |
| `THIN_EVIDENCE_POLICY_ENABLED` | **False** | the claim-based evidence policy (the name is historical and kept on purpose): requests without attachments or conversation memory are generated strictly, then the final claim verification decides: every part supported = answer as before; some parts supported = the supported, qualified and clarifying sentences (Markdown structure kept where it stays valid; a table whose header makes a failed claim or names an unverified SAP identifier or release is dropped whole) plus a note (the unanswered parts the user wrote, by name, for a multi-part question; otherwise that unverifiable statements were removed), billed as an answer by the stream handlers; none, or nothing left after trimming = a free "not enough in approved sources" reply (`source_type` `insufficient_evidence`, no guess). Only parts the user wrote count: a broad design or incident question is one part, its synthetic retrieval aspects never are. Exempt: requests with attachments, **including the chat's latest earlier attachment that `api/messages.py` re-sends on later questions in the same chat** (so after one upload the whole chat skips the policy; owner decision), and answers resting on conversation memory. The simple-SAP exemption is gone, but with `SIMPLE_SAP_FAST_PATH_ENABLED` on the router-off Path B (`ADAPTIVE_RAG_ROUTER_ENABLED=False`) and the mixed (emotional + technical) simple-SAP fast path still give an unverified, billed direct reply with the policy on (by spec). **Turn it on only after measuring it on a live corpus** (see "Known limits" below) |
| `CONTEXT_PACKING_FOR_GENERATION_ENABLED` | **False** | the prompt's evidence uses the context packer (order, near-duplicate removal, token budget) instead of today's bounding, only when the final context passes validation (see "Known limits"); otherwise today's bounding is used. Off = prompts byte-identical to before |
| `CROSS_ENCODER_RERANK_ENABLED` | False | optional cross-encoder reorder of the top reranked chunks (see below) |
| `RAG_OPTIONAL_STAGE_BUDGET_MS` | 3000 | time the optional stages (extra hop, corrective round) of one question share. A hard deadline since 2026-11-16: each optional retrieval and rerank runs in a worker thread and the pipeline stops waiting when the remaining budget is spent (the step is skipped; note `deadline_exceeded` in the trace); see "Known limits" for what a deadline cannot do |
| `RAG_OPTIONAL_WORKER_LIMIT` | 4 | process-wide cap on optional worker threads at once; no free slot skips the step (`worker_slots_busy` in the trace); 0 or less switches the optional steps off. Each worker holds its own database connection, so `MAX_CONCURRENT_ANSWERS + RAG_OPTIONAL_WORKER_LIMIT + 6` should stay within the pool size plus overflow (16 + 4 + 6 = 26 of 30 by default; `capacity.sizing_warning` warns at startup, it does not enforce) |
| `RAG_LIGHTWEIGHT_TOP_K` | 10 | candidates retrieved on the lightweight path |
| `RAG_MAX_EXTRA_HOPS` / `RAG_MAX_HOP_QUERIES` | 1 / 3 | extra retrieval rounds, and queries across them |
| `RAG_MAX_CORRECTIVE_ROUNDS` | 1 | corrective rounds per question (at most 3 follow-up queries in total) |
| `CROSS_ENCODER_MODEL` / `CROSS_ENCODER_CANDIDATES` | `cross-encoder/ms-marco-MiniLM-L-6-v2` / 20 | model name, and how many top chunks it reorders |

None of this has been run against a database, a live provider or a Docker image, and no latency or answer-quality figure has been measured. Everything below was verified with offline fake-based tests only (`python -m pytest ... -m "not live"`); the PostgreSQL-dependent checks are listed as blocked in `docs/engineering-memory/NEXT_SESSION.md`.

**Gap-closure round (2026-11-16, uncommitted; owner to confirm).**
- Migration `0018_document_sap_release` runs automatically when the backend starts (`alembic upgrade head`). It adds two nullable columns to `documents` (`sap_release`, `release_checked_at`), is additive and idempotent, changes no data and is covered by the usual "restore the backup" rollback. It was exercised on in-memory SQLite only; running it on PostgreSQL is unverified. A document gets a release only when ingestion examines it (new or re-indexed documents, and unchanged documents once, on the next ingestion run, which also rebuilds the retrieval cache): nothing is backfilled until ingestion runs. Release detection is explicit-only (a file name naming exactly one release, or a "Release:/Version:/Applies to:/Valid for:" line near the start of the text); anything else, including two different releases, stays NULL ("unknown"). Its hit rate on real documents is unmeasured and many real documents will stay NULL. The stored release feeds only the evidence-quality release-conflict penalty (x0.85, never drops a passage) and is never in a citation or public payload.
- Default-behavior changes now live with the default flags (each is switched back by its flag; **their latency and quality effect is unmeasured**): (1) with the router on, every simple SAP question pays one probe retrieval, and a hit takes the lightweight path (`ADAPTIVE_RAG_ROUTER_ENABLED=False`); (2) the corrective round fires on weak confidence or an uncovered part and can spend up to the shared 3 s with up to 3 more retrievals (`CORRECTIVE_RETRIEVAL_ENABLED=False`); (3) optional steps use worker threads, their own database sessions, a hard deadline and a process-wide worker cap, and an error in an extra hop is now skipped instead of failing the answer (both flags); (4) corrective retry passages can raise a single-part score or the document match score, so a single-part answer can lose a web fallback that fires today when the retry reranks well; (5) once ingestion has backfilled releases, every chunk of a release-labelled document is penalised x0.85 on a release-qualified question asking for another release (`EVIDENCE_QUALITY_ENABLED`, default True), even when the chunk's own text names the asked release (the stored release wins over the text), and a generic "ECC 6.0" question conflicts with a stored `ecc6.0ehp8`; whether to prefix-match ECC releases is an owner decision, and the effect is unmeasured.
- The trace id wrapper is a pass-through when `RAG_STAGE_TRACE_ENABLED` is off.

**Known limits of the gap-closure round.**
- The deadline cannot kill a thread. An abandoned retrieval or rerank runs on until it ends (its result is dropped; its slot and database session stay held), and a call blocked in a database driver, in the cold index build or in a model load cannot be cancelled. A worker also holds `RetrievalService._cache_lock` while it checks out its own pooled connection: with a full pool it can wait up to `DATABASE_POOL_TIMEOUT` while request threads wait on the same lock, a process-wide retrieval stall that no deadline bounds (only the startup sizing warning mentions it). The real driver/cold-index behavior has not been run (PostgreSQL down).
- Claim policy (`THIN_EVIDENCE_POLICY_ENABLED`): "addresses" is a lexical term-overlap test (an answer sentence addresses a question part when it shares at least `MIN_SHARED_TERMS = 2` content terms and at least `MIN_TERM_FRACTION = 0.4` of the part's terms; no stemming beyond plural folding, so "configured" does not match "configure": it fails safe but costs recall; an unrelated sentence that happens to share two of five terms still counts). A genuine clarifying question is preserved and keeps today's billing (billed, not free; owner to confirm). The gap note is appended after the re-verification (it is never itself verified). With the policy on, strong-confidence requests also run strict mode, i.e. one extra metered repair call; unmeasured. An empty model reply becomes the abstain under the policy. Because a broad design or incident question is now one part (its synthetic retrieval aspects no longer count, final fix wave), a long question needs one supported sentence that shares 40% of its content terms: long single-part questions may abstain where they used to come out partial; measure the abstain rate before enabling the policy.
- Billing (pre-existing, `api/` untouched): `FREE_SOURCE_TYPES` (the free abstain) is applied by the **stream** chat handlers only. The non-stream Scholar handler meters and charges nothing at all, so a partial or full answer there is not billed either (owner decision whether it should be). The non-stream path also does not translate the abstain or partial-note text, and `/api/rag` shows `source_type`/`grounding_score` to non-admins.
- Context packing (`CONTEXT_PACKING_FOR_GENERATION_ENABLED`): the packer's 1,500 to 3,000 token budget and the 0.6761 threshold mean it will often fall back (usage rate, quality and latency unmeasured). A packed context is never sent cut (a `MAX_PROMPT_CHARS` trim or a provider-side cut makes the prompt fall back to today's bounding), but the privacy redaction (emails, IBANs, phone and 10-digit numbers) still rewrites text after validation (it cannot change an `[E#]` id but can change label text). `stream_answer` builds its prompt twice, so the packer and validator run twice per streamed answer. Non-knowledge-base items come first, so many web/attached items can crowd out the packer's best passages.
- Not built: the stage E LLM query rewrite for corrective retrieval remains deferred (the corrective round is deterministic only).
- `backend/evaluation/answer_quality_evaluator.py` (uncommitted owner file) still does not count `insufficient_evidence` as a refusal, so refusal scoring of the new abstain through that evaluator is wrong until the owner updates it.

**Known limits (final review, 2026-11-15).**
- (Superseded 2026-11-16 by the gap-closure round above.) The extra hop still never raises a part's score. The corrective round now reranks its retry passages against the original question and can raise a part's score (and the single-part score and document match score), which can switch off a web fallback that fires today.
- The abstain only fires when no document is visible to the user, the corpus or chunk cache is empty, and web search finds nothing, because `hybrid_search` has no relevance floor. For a question the knowledge base does not cover but a populated corpus, the default outcome is a strict answer built from the off-topic passages plus one repair call plus the "could not be confirmed" notice, and it is metered. A relevance floor for "usable evidence" was deliberately not added (it needs measurement on a live corpus; owner decision). [Superseded 2026-11-16 (Task 3, claim policy): with `THIN_EVIDENCE_POLICY_ENABLED` on, requests without attachments or memory are generated strictly whatever the retrieval confidence (no dependence on `EVIDENCE_QUALITY_ENABLED` or a thin verdict), no route is exempted inside the pipeline (the simple-SAP exemption is gone; with `SIMPLE_SAP_FAST_PATH_ENABLED` on, the router-off Path B and the mixed simple-SAP fast path still give an unverified billed direct reply, corrected in the final fix wave), and the free abstain also fires when the final claim verification supports no question part, so an off-topic populated corpus can end in the abstain; a partial answer is billed.]
- `THIN_EVIDENCE_POLICY_ENABLED` is **off by default** (changed from on on 2026-11-16, after the final review) and now governs the claim-based policy: with it on, requests are generated strictly with one extra metered repair call, and the outcome (full, partial billed, or free abstain) follows the final claim verification. The blast radius is unmeasured, so measure how many questions end partial or abstained, and what that costs, on a live corpus before setting it to True. With it off, nothing changes and the abstain never happens.
- For a single-part question the confidence is recomputed after a corrective round from the merged passages, whose `rerank_score` values come from the follow-up query (identifier bonuses), so it can rise and make the evidence count as sufficient. It cannot switch off the approved web search when the first-round document match was below `DOCUMENT_MATCH_THRESHOLD`; the only effect is leniency (Reference mode instead of strict mode, when the policy is on). Whether to rescore corrective passages against the original question is an open owner decision. [Superseded 2026-11-16 (Task 7): the corrective round now reranks its retry passages against the original question and a single-part retry can raise the document match score, so it CAN switch off a web fallback that fires today; the leniency described here is not the only effect]
- A question that uses conversation memory (`historical_memory`) is never thin and never abstained.
- Test hygiene: during the final review a flags-forced-on run of a legacy test made one live Groq call, because `test_reference_mode::test_pipeline_publishes_the_experts_answer_without_notice_or_web_retry` never stubs `repair_answer` under the strict path. Fixed on 2026-11-16: `backend/tests/conftest.py` now blanks every provider and web-search key (and removes them from the process environment) before any service is imported, so no test can reach a live provider; `test_no_live_provider_keys.py` pins it. Tests that need a key set a sentinel with `monkeypatch`.

**Cross-encoder (owner action).** The flag stays off until the model is in the image. The backend loads it with `HF_HUB_OFFLINE=1` semantics (`local_files_only=True`) and never downloads at request time, so bake `cross-encoder/ms-marco-MiniLM-L-6-v2` into the backend image (download it during the image build into the Hugging Face cache the container user reads, and set `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` in the container). If the model cannot be loaded, the reranker keeps its old order and logs one warning, but **a failed load is remembered for the life of the process**: after baking the model, restart the backend (`docker compose up -d --force-recreate backend`) before expecting it to work. Inference runs synchronously on the request thread and its latency is unmeasured: measure it on the real corpus before enabling the flag. When enabled it runs on EVERY `rerank_kb` call (each question part, the extra hop, the corrective round, the restriction-scope retrieval and the simple-question probe): up to about 15 calls of 20 pairs for a multi-part question; that latency is unmeasured too. A model that returns a different number of scores than candidates counts as an inference failure (old order kept, one warning).

### Dependencies

`backend/requirements.txt` lists the direct dependencies; `backend/requirements.lock` pins every package (Linux, Python 3.12) with hashes and is what the backend image and CI install (`pip install --require-hashes --no-deps --only-binary :all: --find-links backend/vendor/wheels --extra-index-url https://download.pytorch.org/whl/cpu -r backend/requirements.lock`; `--find-links` supplies the vendored, security-patched Pillow build, see `backend/vendor/pillow/README.md`). It uses the CPU-only PyTorch build.

CI additionally installs the hashed test packages in `backend/requirements-test.lock`. Local development uses `backend/requirements-dev.txt`. Keep the test lock aligned with the runtime pins when regenerating either lock.

After changing `requirements.txt`, regenerate the lock **on Linux with Python 3.12** so its `# via` comments and hashes are rebuilt. From the repository root, in the backend's base image (`docker run --rm -v "$PWD:/w" -w /w python:3.12.16-slim-trixie`, after `pip install pip-tools==7.5.2`), run `pip-compile --allow-unsafe --strip-extras --generate-hashes --no-emit-find-links --no-emit-index-url --find-links backend/vendor/wheels --extra-index-url https://download.pytorch.org/whl/cpu -o backend/requirements.lock backend/requirements.txt`. Never regenerate it on Windows or macOS: the resolver then drops Linux-only packages (uvloop), adds Windows-only ones (colorama), and replaces `torch +cpu` with a different build. Without `--find-links backend/vendor/wheels` it also falls back to the vulnerable PyPI `pillow==13.0.0`. Without `--strip-extras` the lock gets `name[extra]==` lines that the audit converter rejects. On 2026-12-23 this command reproduced the previous lock's 125 versions and hash sets exactly, then raised only pypdf to 7.2.0 (CVE-2026-150312 / GHSA-vxwm-8m4v-3m2w, `requirements.txt` floor `pypdf>=7.2.0`). Since then the lock is in pip-compile layout. CI audits it with `scripts/security/audit_requirements.py --run-pip-audit`: strict pip-audit, ignoring only the Pillow advisory GHSA-rr9w-vmjp-9cg9, and only while the lock pins the reviewed patched wheel by its exact SHA-256 (ACCEPTED_RISKS.md DEP-PIL-01). Check the result before committing: `backend/tests/test_deployment_config.py` requires every name in `requirements.txt` to be pinned in the lock and no `nvidia-*` or known-vulnerable packages, and CI runs `pip check` on the installed lock.

The 2026-12-07 security refresh used uv 0.11.8 to resolve all 123 packages for `--python-version 3.12 --python-platform x86_64-unknown-linux-gnu --torch-backend cpu --generate-hashes --only-binary :all:`. Existing releases were supplied as constraints, changing only filelock from 4.2.8 to 4.3.0. The resolver normalized the equivalent soupsieve version 4.0.0 to 4.0 and completed previously missing distribution hashes and dependency annotations. `requirements.txt` now enforces `filelock>=4.3.0`; the dependency-audit regression checks that floor in both source requirements and the audited lock. Never suppress the advisory scan to work around an outdated pin.

The 2026-12-22 security refresh (CVE-2026-145808 / GHSA-p9cj-vqc4-6qf6) used the same uv command with every other existing release as a constraint: transformers 5.22.1 -> 5.25.1, plus its new required dependencies kernels 0.19.3 and tomlkit 0.15.3; no other version or hash changed. `requirements.txt` enforces `transformers>=5.25.0` and the dependency-audit regression checks that floor. Pillow 13.0.0 is affected by CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9 (ImageMath integer divide/modulo) and no fixed release existed on PyPI at that date. The lock therefore pins `pillow==13.0.0+revclyra.1`: the official wheel with only `PIL._imagingmath` rebuilt from the official sdist plus the upstream fix commit, built reproducibly by `backend/vendor/pillow/build.sh` (details and verification in `backend/vendor/pillow/README.md`). The audit maps that build back to `13.0.0` on purpose, so it still lists this advisory: a version-based scanner cannot see a backported fix. Since 2026-12-23 that single advisory is an owner-approved, hash-gated exception (see the paragraph above); nothing else is ignored. The audit input keeps every lock hash, so pip-audit runs without `--no-deps` (and without its hashing warning) and fails on any unhashed pin.
The 2026-12-23 refresh moved pypdf 6.21.4 -> 7.4.2 and transformers 5.22.1 -> 5.25.1 (which adds `kernels` and `tomlkit`), with floors `pypdf>=7.2.0` and `transformers>=5.25.0` in `requirements.txt` (the first fixed releases). `scripts/security/audit_requirements.py` keeps the lock hashes in the derived audit input, so pip-audit runs `--disable-pip --strict` without `--no-deps`. Pillow CVE-2026-137940 has no fixed release yet (13.1.0 is scheduled); CI ignores only that advisory, recorded in `ACCEPTED_RISKS.md`, until Pillow is upgraded.

## 10. Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `docker compose` complains `Set POSTGRES_PASSWORD in .env` / `Set APP_DOMAIN in .env` | `.env` is missing or the value is empty. Run commands from the repository folder; check `.env`. |
| `docker compose ps` lists only a `postgres` service named `sap_assistant_postgres` | `.env` does not set `COMPOSE_FILE=docker-compose.prod.yml`, so the development file was used. Add the line, or use `docker compose -f docker-compose.prod.yml ...`. |
| backend keeps restarting, log says `INSECURE CONFIGURATION` | Fix the setting named in the message (`JWT_SECRET`, a `change-me` password, `SUPER_ADMIN_*`), then `docker compose up -d backend`. |
| backend log: `Production requires explicit public ALLOWED_ORIGINS` | Set `ALLOWED_ORIGINS=https://<your domain>` (no localhost, no `*`). |
| backend log: `password authentication failed for user "sap_brim_ai"` | `DATABASE_URL` password differs from the one the database was created with. Use the original value, or change it in the database ([Rotate secrets](#rotate-secrets)). |
| The site does not open / certificate errors | `docker compose logs web`: DNS must point at this server and ports 80 and 443 must be reachable from the internet. Let's Encrypt limits retries; fix DNS/firewall first, then `docker compose restart web`. |
| `502 Bad Gateway` on `/api/...` | The backend is still starting (model loading, migrations) or has stopped: `docker compose ps`, `docker compose logs backend`. |
| API requests answer `{"detail":"HTTPS is required."}` | A request reached the backend without passing through `web`, or `TRUSTED_PROXIES` was overridden. Use the domain over HTTPS; do not publish the backend port. |
| Every answer says the assistant is unavailable | No working LLM key: check `GROQ_API_KEY` / `GEMINI_API_KEY` / `OPENROUTER_API_KEY` and the backend log (`missing_api_key`, `auth_error`, `rate_limited`). |
| Scholar finds nothing although documents are processed | Source tiers are still `self_authored` ([Option B step 2](#option-b-start-empty-and-ingest-the-documents)), or `EMBEDDING_MODEL` differs from the one the vectors were made with (re-ingest or restore the matching value, then rebuild). |
| Admin upload fails with a permission error | `./knowledge_base` is not writable by `APP_UID` (default 1000): `sudo chown -R 1000:1000 knowledge_base`. |
| Answers appear only at the end instead of streaming | Something between the browser and the server buffers responses (a CDN or corporate proxy). Disable buffering for `/api/`; Caddy itself flushes immediately. |
| The build fails while installing packages | Retry `docker compose build --no-cache backend`; check free disk space (`df -h`, at least 10 GB free for the build). |

## 11. Other ways to host it

- **Behind an Nginx on the same server that owns ports 80/443 and the certificate:** set these in `.env` (everything else, including `APP_DOMAIN`, stays as it is), then run `scripts/preflight.sh` and `scripts/deploy.sh` as usual:

  ```sh
  COMPOSE_FILE=docker-compose.prod.yml:docker-compose.nginx.yml
  HTTP_PORT=8085
  WEB_BIND=127.0.0.1
  ```

  Caddy then serves plain HTTP on `127.0.0.1:8085` only and requests no certificate. Nginx server block (replace the name and certificate paths):

  ```nginx
  server {
      listen 443 ssl;
      server_name assistant.example.com;
      ssl_certificate     /etc/letsencrypt/live/assistant.example.com/fullchain.pem;
      ssl_certificate_key /etc/letsencrypt/live/assistant.example.com/privkey.pem;

      client_max_body_size 101m;             # the backend's own upload limit; Nginx allows only 1m by default

      location / {
          proxy_pass http://127.0.0.1:8085;
          proxy_http_version 1.1;
          proxy_set_header Host $host;
          proxy_set_header X-Forwarded-For $remote_addr;   # replaces whatever the visitor sent
          proxy_set_header X-Forwarded-Proto https;
          proxy_set_header X-Forwarded-Host $host;
          proxy_buffering off;               # answers are streamed
          proxy_read_timeout 300s;
      }
  }
  server {
      listen 80;
      server_name assistant.example.com;
      return 301 https://$host$request_uri;
  }
  ```

  `docker-compose.nginx.yml` uses the subnet `172.29.252.0/24`; set `EDGE_SUBNET` and `EDGE_GATEWAY` only if it clashes with another network. To change the mode of a running installation, run `docker compose down` (**without** `-v`) with the old setting first.
- **Frontend on a static host (CDN), API elsewhere:** build the frontend with `VITE_API_BASE_URL=https://api.example.com/api` (see `frontend/.env.example`), serve `frontend/dist/` with an `index.html` fallback for unknown paths, and add the frontend's origin to the backend's `ALLOWED_ORIGINS`.
- **Without Docker:** follow [SETUP.md §15](SETUP.md#15-deploying-to-a-server) (Python 3.12 virtual environment, `uvicorn` behind your own HTTPS proxy, PostgreSQL 16 with pgvector).

## 12. Go-live checklist

- [ ] All secrets in `.env` are new random values; no value from a template, chat or old commit is reused. Keys that were ever committed to Git are revoked (`HUMAN_ACTIONS.md`).
- [ ] `ENVIRONMENT=production`, `ALLOWED_ORIGINS=https://<domain>`, `APP_DOMAIN=<domain>`.
- [ ] `.env` is `chmod 600` and backed up somewhere safe.
- [ ] The knowledge base is loaded and source tiers are set (Scholar answers from documents).
- [ ] `scripts/production/deploy.sh` passed (env check, preflight).
- [ ] A daily database backup runs with `BACKUP_UPLOAD_CMD` set (copies off the server), and `scripts/production/restore-check.sh` has succeeded once.
- [ ] An uptime monitor alerts on `/health`.
- [ ] Someone checks the Operations card on the admin System page, or Prometheus scrapes `/metrics` with `METRICS_TOKEN` and delivers the `docker/monitoring/alerts.yml` alerts to a person (see "Monitoring and Redis").
- [ ] `.env` is not inside a cloud-synced folder (OneDrive, Dropbox, iCloud) and no `.env*.bak` copies exist.
- [ ] Ports 80 and 443 are open; nothing else is published (PostgreSQL and the backend are internal).
- [ ] The smoke test in [section 8](#8-sign-in-and-check-the-deployment) passes.
- [ ] Owner decisions in `HUMAN_ACTIONS.md` (knowledge-base licensing, approved LLM providers) are settled.
# Production verification follow-up (2026-12-04)

Use [the verification report](docs/PRODUCTION_VERIFICATION_2026-12-04.md),
[deployment checklist](docs/runbooks/PRODUCTION_DEPLOYMENT_CHECKLIST.md),
[rollback runbook](docs/runbooks/PRODUCTION_ROLLBACK.md) and
[disaster recovery guide](docs/runbooks/DISASTER_RECOVERY.md) for the latest gates.
This review does not authorize a deployment. Keep one API process/replica.

Production parser children require Linux Landlock ABI >= 3 and libseccomp2; deployment
preflight now exercises the sandbox with synthetic text. Windows development retains
the previous parser path by default. Do not disable required production containment to
bypass a failed preflight. Ingestion/PostgreSQL use a separate internal network; the
public proxy cannot directly access PostgreSQL. Backend and worker have process limits.

Optional TOTP enrollment is available in Settings after provisioning a dedicated
`MFA_ENCRYPTION_KEY` in managed secrets. Enabling/disabling MFA revokes existing sessions.
Store recovery codes securely and back up the MFA key separately. Enroll privileged
accounts before production exposure; mandatory enrollment is an operational gate.
Never roll back to a pre-MFA application while keeping enrolled users publicly exposed.

Backups now include an authenticated manifest covering all three encrypted archives;
restore verification runs before decryption and rejects unsigned legacy sets. Host
Python 3.12+ is required for the manifest utility. Use a random backup key of at least
32 bytes outside the backup directory. Coordinate database/files snapshots or quiesce
writes; sequential dump/tar is not a consistent live-write snapshot.
