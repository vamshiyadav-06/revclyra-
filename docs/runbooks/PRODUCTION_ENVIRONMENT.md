# Production environment configuration

The canonical complete template is [`.env.example`](../../.env.example), for
`docker-compose.prod.yml` on Linux. Copy it to the repository-root `.env` on the
approved host; never put real values in the template or commit `.env`.
The private local `.env` was not modified by this cleanup.

```bash
cp .env.example .env
chmod 600 .env
```

Replace the required values **before** validating or starting containers:

| Setting | What to supply |
| --- | --- |
| `APP_DOMAIN` | Your actual public DNS hostname, without a scheme/path |
| `ALLOWED_ORIGINS` | Exactly `https://<APP_DOMAIN>` |
| `POSTGRES_PASSWORD` | Separate new bootstrap database password |
| `SAP_BRIM_DB_PASSWORD` | Separate application database password |
| `DATABASE_URL` | `postgresql://sap_brim_ai:<same-app-password>@postgres:5432/sap_brim_ai` |
| `JWT_SECRET` | Separate random signing secret, at least 32 characters |
| `REDIS_PASSWORD` | Separate URL-safe random Redis password |
| `SUPER_ADMIN_EMAIL` / `SUPER_ADMIN_PASSWORD` | Approved administrator email / separate strong password |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, or `OPENROUTER_API_KEY` | At least one approved provider key, with its provider in `LLM_ALLOWED_PROVIDERS` |
| `OUTBOUND_HTTP_PROXY_URL` | Reachable approved HTTP(S) egress proxy; Compose does not provision it |
| `MFA_ENCRYPTION_KEY` | Separate Fernet key for authenticator enrollment; protect/back up separately and enroll privileged accounts before exposure |

Generate each password/signing secret independently on the deployment host or through
your secret manager. This prints a new value locally; do not paste its output into
Git, CI logs or issue trackers:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Generate a distinct Fernet key with Python's standard library:

```bash
python3 -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

Changing bootstrap environment passwords does not rotate existing database roles or
existing administrator passwords. For a restored installation, use its provisioned
credentials and an approved rotation procedure. Do not replace an enrolled installation's
MFA key with a newly generated key. Preserve JWT issuer/audience and plan session
invalidation when rotating signing secrets.

## Existing embedding compatibility

The example matches this project's established BGE-M3 deployment:

```dotenv
EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2
EMBEDDING_DIM=384
RAG_DENSE_EMBEDDING_PROFILE=bge_m3
EMBEDDING_ALLOW_REMOTE_DOWNLOAD=False
```

The first two settings preserve existing legacy/core vectors. Dense retrieval uses
the separate **1024-dimensional BGE-M3 sidecars**, with revision
`5617a9f61b028005a4858fdac845db406aefb181` pinned in `embedding_profiles.py`.
Do not set the legacy dimension to 1024 or re-embed existing documents to use this
template. For a different restored installation, preserve its recorded model/profile
and sidecar provenance. Copying the example performs no database activation/backfill.

Both required model profiles are provisioned during the image build. Runtime cache
loading stays offline; missing required files should be repaired during an approved
build/provisioning step. Resource caps use the previously tested 5 GiB allowances
for API and ingestion worker, not a minimum or throughput guarantee. The host needs
room for both services, PostgreSQL, Redis, Caddy and the OS; size/load-test the target
before deployment. Keep one API process/replica.

## Compose-provided values and optional services

- Leave `REDIS_URL` empty in the copied template: Compose injects the authenticated
  private service URL. It also sets `DATABASE_URL`, trusted Caddy IP, migration mode,
  the ingestion worker mode and generated-file storage.
- `SSRF_REQUIRE_PROXY=True`, production parser isolation and the OS sandbox remain
  required. The Linux host must support Landlock ABI >= 3 and libseccomp2.
- Keep public registration closed unless explicitly approved. Keep `ADMIN_API_KEY`
  empty unless legacy scripted administration is needed and restricted.
- Web fallback defaults off in this template. To enable it, supply
  `WEB_SEARCH_API_KEY`, approve its egress and set `WEB_FALLBACK_ENABLED=True`.
- RFP discovery remains opt-in through `DOCUMENT_DISCOVERY_ENABLED`; enable it only
  after validating the complete approved generation/export workflow.
- Backup encryption/MFA keys and off-host backup credentials belong in separately
  protected operator configuration. See [disaster recovery](DISASTER_RECOVERY.md).

## Validation and release

After filling the private file, these checks prepare an approved staging release:

```bash
python3 scripts/production/validate_env.py .env
docker compose -f docker-compose.prod.yml config --quiet
docker compose -f docker-compose.prod.yml build
```

When the approved database and Redis services are healthy, run preflight **inside
Compose**, where the runtime URLs and production settings are injected:

```bash
docker compose -f docker-compose.prod.yml run --rm --no-deps backend \
  python -m backend.app.preflight --expect-production --check-db --check-parser
```

Configuration validation does not establish public TLS renewal, firewall/egress
enforcement, provider quota, model capacity, backup recovery or alert delivery.
Resolve the [production verification gates](../PRODUCTION_VERIFICATION_2026-12-04.md)
and follow the [deployment checklist](PRODUCTION_DEPLOYMENT_CHECKLIST.md) before
any separately approved rollout. This branch push does not deploy the application.

Temporary test outputs, caches and container/image export archives are local artifacts,
not release inputs. Backend/frontend regression sources and test locks remain in Git
for CI. Backend tests are excluded from its build context; frontend test/E2E sources
are now excluded from its production build context, and the final web image receives
only compiled assets and Caddy configuration.
