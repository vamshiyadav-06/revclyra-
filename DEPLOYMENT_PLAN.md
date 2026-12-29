# Deployment plan: one Ubuntu 24.04 server

From a fresh server to a running system. Every command is exact. Replace only the values in `<ANGLE_BRACKETS>`.

- Operations after go-live: [RUNBOOK.md](RUNBOOK.md).
- Risks accepted for this first deployment: [ACCEPTED_RISKS.md](ACCEPTED_RISKS.md).
- Long reference guide with more background: [DEPLOYMENT.md](DEPLOYMENT.md).

> **Warning:** Rolling back after a schema change does **not** work. Take a database backup before every
> deployment. `scripts/deploy.sh` does this for you (step 7 of 10).

## Status of this kit

What was checked on the authoring machine (Windows):

- Shell syntax (`bash -n`) and `shellcheck`: clean for all new scripts.
- `validate_env.py`:
  - rejects the untouched `.env.production.example`;
  - accepts a correctly filled copy.
- The deployment unit tests (one unrelated test could not run in the scratch environment; see the handover).
- A **local production-stack test** on Docker Desktop (WSL2), as a separate Compose project with its own
  settings file and volumes, domain `revclyra.internal` with Caddy's internal CA:
  - all five images built, including the new `egress-proxy` image;
  - postgres, redis and egress-proxy started healthy;
  - `preflight.py --expect-production --check-db --check-parser` passed;
  - `scripts/backup.sh` wrote a dump that `pg_restore --list` reads back, with checksums;
  - `alembic upgrade head` on an empty database reached `0025_user_mfa`;
  - backend, ingest-worker and web started healthy;
  - `scripts/smoke_test.sh` passed (health, HTTP to HTTPS redirect, `/login`, `/api/auth/me` returns 401);
  - the egress proxy let through `help.sap.com` and refused `example.org`, `169.254.169.254` and plain HTTP (403).

What was **not** tested, and still needs a first run on the server:
- Ubuntu 24.04 itself, `scripts/preflight.sh` on a real server, and the firewall.
- Let's Encrypt with a real domain (the local test used Caddy's internal CA).
- The smoke test's optional sign-in check.

Tested on 2026-12-29 in disposable stacks with the real images and synthetic data: `scripts/deploy.sh` end to end, its failure and
rollback paths, and the restore procedure.

## Placeholders used below

| Placeholder | Meaning |
| --- | --- |
| `<SERVER_IP>` | Public IPv4 address of the server |
| `<APP_DOMAIN>` | Host name users open, e.g. the one you own; no `https://` |
| `<DEPLOY_USER>` | Your normal (non-root) Linux user on the server |
| `<REPO_URL>` | Git URL of this repository |
| `<BRANCH>` | Branch to deploy (`deploy-ready` until it is merged) |
| `<BACKUP_HOST>` | Another machine for off-server backup copies (optional but strongly advised) |

---

## Step 1: Server and DNS (outside the server)

1. Create an Ubuntu 24.04 LTS server: x86_64 or arm64, **minimum 2 vCPU, 8 GB RAM, 60 GB disk**.
   4 vCPU and 16 GB RAM are recommended.
2. In the cloud firewall or security group, allow inbound **TCP 22, 80, 443** and **UDP 443**.
3. At your DNS provider, create an **A record**: `<APP_DOMAIN>` → `<SERVER_IP>`.
   - Add an AAAA record only if the server has IPv6.
   - Let's Encrypt needs this record before the first start.

## Step 2: Base packages and Docker (changes the server)

SSH in as `<DEPLOY_USER>` (a sudo user, not root):

```bash
ssh <DEPLOY_USER>@<SERVER_IP>

sudo apt-get update && sudo apt-get -y upgrade
sudo apt-get install -y ca-certificates curl git python3 util-linux openssl cron iproute2

# Docker Engine + Compose plugin from Docker's official apt repository
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# Run docker without sudo. Log out and back in afterwards.
sudo usermod -aG docker "$USER"
exit
```

Log in again and check:

```bash
ssh <DEPLOY_USER>@<SERVER_IP>
docker version        # Server version 24 or newer
docker compose version   # v2.x
uname -r              # 6.8 or newer on Ubuntu 24.04 (6.2 is the minimum)
timedatectl           # "System clock synchronized: yes"
```

## Step 3: Host firewall (changes the server)

```bash
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw allow 443/udp
sudo ufw enable
sudo ufw status
```

Ports that Docker publishes (only 80 and 443 here) bypass `ufw` rules. PostgreSQL, Redis, the backend and the
egress proxy publish **no** ports, so they are not reachable from outside.

## Step 4: Folders and code (changes the server)

```bash
sudo mkdir -p /opt/clyptus/backups
sudo chown -R "$USER": /opt/clyptus
chmod 700 /opt/clyptus/backups

git clone <REPO_URL> /opt/clyptus/app
cd /opt/clyptus/app
git checkout <BRANCH>

mkdir -p knowledge_base/documents
id -u                                        # note this number; it is APP_UID in step 5
sudo chown -R "$(id -u)":"$(id -g)" knowledge_base
```

All later commands run in `/opt/clyptus/app`.

## Step 5: Secrets and `.env`

### 5.1 Generate the secrets yourself

Run each command once. Paste each output into `.env`. Every value must be different.

| Setting | Command |
| --- | --- |
| `POSTGRES_PASSWORD` | `openssl rand -hex 32` |
| `SAP_BRIM_DB_PASSWORD` | `openssl rand -hex 32` |
| `DATABASE_URL` password part | **the same value** as `SAP_BRIM_DB_PASSWORD` |
| `REDIS_PASSWORD` | `openssl rand -hex 32` (hex only) |
| `JWT_SECRET` | `openssl rand -hex 48` |
| `SUPER_ADMIN_PASSWORD` | `openssl rand -base64 18` (24 characters; store it in your password manager) |
| `MFA_ENCRYPTION_KEY` | `openssl rand -base64 32 \| tr '+/' '-_'` (a valid Fernet key) |
| `ADMIN_API_KEY` | leave **empty** |

You obtain these yourself. They are not generated:
- `SUPER_ADMIN_EMAIL`: your admin e-mail address.
- At least one LLM key: `GROQ_API_KEY`, `GEMINI_API_KEY` or `OPENROUTER_API_KEY`, from the provider's console.
- `WEB_SEARCH_API_KEY` (optional): a Tavily key. Without it, set `WEB_FALLBACK_ENABLED=False`.

### 5.2 Create and check `.env`

```bash
cp .env.production.example .env
chmod 600 .env
nano .env      # set APP_DOMAIN, ALLOWED_ORIGINS, APP_UID and every value from 5.1
python3 scripts/production/validate_env.py .env    # must end with: ENV CHECK PASSED
```

### 5.3 Keep an offline copy of the secrets

Copy `.env` into your password manager or another safe place **now**.
- Losing `MFA_ENCRYPTION_KEY` locks out every user who enrolled an authenticator.
- Losing the database passwords makes a backup hard to restore.

## Step 6: Prerequisites check (read-only)

```bash
bash scripts/preflight.sh
```

Every line must read `PASS`. A few lines may read `SKIP`, for example `ufw` without passwordless sudo; check those by hand.
Fix each `FAIL`, then run the script again.

## Step 7: Egress proxy (nothing to provide)

The backend refuses to start in production without an outbound proxy. This kit adds one to the compose
stack, so you do not need to provide anything.

- **Service:** `egress-proxy` (Squid), built from `docker/egress-proxy/`.
- **Address:** `.env` already contains `OUTBOUND_HTTP_PROXY_URL=http://egress-proxy:3128` and
  `SSRF_REQUIRE_PROXY=True`.
- **Policy:** it only opens HTTPS tunnels (port 443) to the host names in
  `docker/egress-proxy/allowed_domains.txt`. It refuses private and metadata addresses. It caches nothing.
- **Reach:** it publishes no port. Only the backend can reach it, through the internal `egress_clients`
  network.
- **Changing the allowlist:** edit `allowed_domains.txt` and `SSRF_ALLOWED_DOMAINS` together, then
  redeploy (step 8).

**Alternative:** if your company has its own outbound proxy, set `OUTBOUND_HTTP_PROXY_URL=http://<host>:<port>`
in `.env`. The bundled proxy then still runs, but nothing uses it. Your proxy must:

- be reachable from the backend's internal Docker networks, with an `http://` address (Gemini cannot use any other);
- allow HTTPS tunnels to every host in `allowed_domains.txt`;
- refuse private, loopback, link-local and metadata addresses itself. The backend has no DNS for public names,
  so it cannot check the address behind a name.

**AI providers use this proxy too:** Groq, Gemini, OpenRouter and Tavily have no other route out. A host missing
from the allowlist makes that provider unreachable. Step 6 of `scripts/deploy.sh` (preflight) contacts the
configured LLM providers through the proxy, free of charge, and stops the deployment if none can answer.

## Step 8: First deployment, including the first database migration (changes the server)

```bash
bash scripts/deploy.sh --no-pull
```

What it does, in order:

1. Pull the source (skipped with `--no-pull`).
2. Validate `.env`.
3. Create a release tag. This requires a clean git tree.
4. Build all images. The first build takes 10–20 minutes.
5. Start PostgreSQL, Redis and the egress proxy.
   - On a new volume, PostgreSQL creates the `sap_brim_ai` role and database and the `vector` extension.
6. Run the backend preflight inside the new image. It checks the settings, the database connection and the
   parser sandbox.
7. Back up the database and `.env`.
   - On the first run, the database is empty and the revision is "unknown".
8. **Migrate:** `alembic upgrade head`.
   - All migrations run in one transaction behind a lock.
   - If one fails, the database is left unchanged.
9. Start the backend, the ingest worker and the web container (Caddy, HTTPS), and wait until all three are healthy.
10. Run the smoke test. It is repeated for up to 3 minutes, because the first certificate takes time. Only then is the release recorded.

It ends with `DEPLOYMENT SUCCEEDED: <tag>` or a clear failure message. See RUNBOOK.md, "If the deployment fails".

**The first migration by hand.** If you prefer to run the migration separately, these are the same commands
the script runs:

```bash
export IMAGE_TAG=manual-$(date -u +%Y%m%dT%H%M%SZ)
docker compose build
docker compose up -d postgres redis egress-proxy
docker compose ps                                   # wait until all three are "healthy"
docker compose run --rm --no-deps backend python -m alembic -c backend/alembic.ini upgrade head
docker compose run --rm --no-deps backend python -m alembic -c backend/alembic.ini current
#   expected: 0033_merge_main_staged (head)
docker compose up -d --no-deps --no-build backend ingest-worker web
printf '%s\n' "$IMAGE_TAG" > .deploy/production-image-tag
```

Plain `docker compose` uses `docker-compose.prod.yml`, because `.env` sets `COMPOSE_FILE`.

## Step 9: Smoke test

```bash
bash scripts/smoke_test.sh
```

It checks:
- `https://<APP_DOMAIN>/health` (and that the certificate is valid);
- the HTTP→HTTPS redirect;
- the `/login` page;
- one API call: `/api/auth/me` without a token must return 401.

To also test a real sign-in, use an existing non-admin account without MFA. This makes exactly one login attempt:

```bash
SMOKE_EMAIL='<user e-mail>' SMOKE_PASSWORD='<password>' bash scripts/smoke_test.sh
```

## Step 10: First sign-in and content

1. Open `https://<APP_DOMAIN>/admin/login` and sign in with `SUPER_ADMIN_EMAIL` / `SUPER_ADMIN_PASSWORD`.
2. Enrol an authenticator app for the admin. MFA is optional in the code (accepted risk SEC-04), but strongly
   advised.
3. Load the knowledge base: DEPLOYMENT.md section 7, "Load the knowledge base". Then set the document tiers.

## Step 11: Scheduled backup (changes the server)

```bash
crontab -e
```

Add this line. It runs a daily backup at 02:15 server time:

```cron
15 2 * * * cd /opt/clyptus/app && BACKUP_DIR=/opt/clyptus/backups bash scripts/backup.sh >> /opt/clyptus/backups/backup.log 2>&1
```

Copy the backups off the server (accepted risk OPS-02: the script keeps them only locally). Example, from
`<BACKUP_HOST>`:

```bash
rsync -a --chmod=D700,F600 <DEPLOY_USER>@<SERVER_IP>:/opt/clyptus/backups/ /secure/path/clyptus-backups/
```

## Step 12: Later updates

```bash
cd /opt/clyptus/app
bash scripts/deploy.sh          # pulls <BRANCH>, backs up, migrates, starts, smoke-tests
```

If the new release fails its checks, the previous one is restored automatically, unless the update migrated the database. Before an update
with a new migration, read RUNBOOK.md, "Rollback": the only way back is then restoring the pre-deployment backup.
