# shellcheck shell=bash
# Shared by scripts/deploy.sh, scripts/rollback.sh and the backup scripts. Source it from the repository root.

COMPOSE=(docker compose -f docker-compose.prod.yml)
# Host-Nginx mode: COMPOSE_FILE in .env adds the overlay, for these scripts and for a plain `docker compose` alike.
grep -q '^COMPOSE_FILE=.*docker-compose\.nginx\.yml' .env 2>/dev/null && COMPOSE+=(-f docker-compose.nginx.yml)
nginx_mode() { [[ "${COMPOSE[*]}" == *docker-compose.nginx.yml ]]; }
APP_SERVICES=(backend ingest-worker web)
state() { python3 scripts/production/release_state.py "$@"; }
step() { printf '\n==> %s\n' "$*"; }

# Schema revision of the live database: the Alembic revision, "empty" (no tables yet) or "unversioned" (tables but no
# revision). Fails when the database cannot be asked, so that "unknown" is never mistaken for "unchanged".
db_revision() {
  local query=("${COMPOSE[@]}" exec -T postgres psql -U sap_brim_ai -d sap_brim_ai -v ON_ERROR_STOP=1 -tAc) found
  found="$("${query[@]}" "SELECT (to_regclass('public.alembic_version') IS NOT NULL)::text || ' ' || (SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public')" < /dev/null)" || return 1
  case "$found" in
    "false 0") echo empty; return ;;
    false\ *) echo unversioned; return ;;
    true\ *) ;;
    *) return 1 ;;
  esac
  found="$("${query[@]}" "SELECT string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version" < /dev/null)" || return 1
  echo "${found:-unversioned}"
}

# The only schema revision the backend image of a release can start with: its start command runs "alembic upgrade head",
# which fails on a revision the image does not know. Read from the image itself; no network, database or secret.
image_schema_head() {
  local heads
  heads="$(docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges:true \
    -e ENVIRONMENT=development -e DATABASE_URL=postgresql://check:check@127.0.0.1:1/check --entrypoint python \
    "sap-brim-backend:$1" -m alembic -c backend/alembic.ini heads 2>/dev/null)" || return 1
  heads="$(sed -n 's/ (head)$//p' <<<"$heads" | sort | paste -sd, -)"
  [[ -n "$heads" ]] && echo "$heads"
}

# The release whose backend is running now, else the last recorded one.
running_release() {
  local image
  image="$("${COMPOSE[@]}" ps --status running --format '{{.Image}}' backend 2>/dev/null | head -n 1)" || image=''
  if [[ "$image" == *:* ]]; then echo "${image##*:}"; else cat .deploy/production-image-tag 2>/dev/null || echo unknown; fi
}

# Reads the whole dump. "pg_restore --list" is not enough: it reads only the table of contents and accepts a cut-off file.
verify_dump() {
  [[ -s "$1" ]] || { echo "Backup failed: the dump is empty." >&2; exit 1; }
  "${COMPOSE[@]}" exec -T postgres pg_restore -f /dev/null < "$1" \
    || { echo "Backup failed: the dump is damaged or incomplete." >&2; exit 1; }
}

recovery_options() {
  local copies
  copies="$(state recovery-backups)"
  cat >&2 <<EOF

The earlier release cannot run on the migrated database. Nothing was downgraded or restored. Choose one (RUNBOOK.md, section 8):
  A. Fix forward (keeps all data): deploy a corrected commit on top of this schema.
  B. Restore the backup taken before the migration (marked below), then start the release that fits it.
     EVERY WRITE SINCE THAT BACKUP IS LOST: chats, uploads, accounts, settings.
     To stop further writes while deciding: docker compose stop web backend ingest-worker
Backups of the deployment attempts since the last successful release, oldest first:
${copies:-  none recorded}
EOF
}

# wait_healthy TAG: every application container runs that release and passes its health check.
wait_healthy() {
  local deadline=$((SECONDS + ${DEPLOY_HEALTH_TIMEOUT:-300})) status service ready
  while :; do
    status="$("${COMPOSE[@]}" ps --format '{{.Service}} {{.Image}} {{.Health}}' "${APP_SERVICES[@]}" 2>/dev/null)" || status=''
    ready=0
    for service in "${APP_SERVICES[@]}"; do
      grep -Eq "^$service [^ ]+:$1 healthy\$" <<<"$status" && ready=$((ready + 1))
    done
    (( ready == ${#APP_SERVICES[@]} )) && return 0
    if (( SECONDS >= deadline )); then
      echo "Not every application container became healthy with release $1:" >&2
      printf '%s\n' "$status" >&2
      return 1
    fi
    sleep 3
  done
}

# wait_smoke ATTEMPTS: repeats the public checks, because a first certificate can take minutes. The optional sign-in is
# never part of a repetition: wrong passwords lock the account.
wait_smoke() {
  local attempt output
  for ((attempt = 1; ; attempt++)); do
    if output="$(SMOKE_EMAIL='' SMOKE_PASSWORD='' bash scripts/smoke_test.sh 2>&1)"; then break; fi
    if (( attempt >= $1 )); then printf '%s\n' "$output" >&2; return 1; fi
    sleep 5
  done
  printf '%s\n' "$output"
}
