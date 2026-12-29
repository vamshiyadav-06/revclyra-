#!/usr/bin/env bash
# Checks that built production images hold what they need to start: bash scripts/check_images.sh <image tag>
# No network, database, secrets or published ports; every container is removed again. Used by CI (job "images").
set -euo pipefail
tag="${1:?usage: check_images.sh <image tag>}"
run=(docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges:true)

echo "backend: API and ingestion worker import, the baked model loads offline, unprivileged user"
"${run[@]}" -i -e ENVIRONMENT=development -e DATABASE_URL=postgresql://check:check@127.0.0.1:1/check \
  "sap-brim-backend:$tag" python - <<'PY'
import importlib.util
import os

import backend.app.ingestion.healthcheck
import backend.app.ingestion.worker
import backend.app.main
from backend.app.services.embedding_service import embedding_service

vector = embedding_service.embed_batch(["SAP Convergent Invoicing"])[0]
assert len(vector) == 384, len(vector)
assert os.getuid() != 0, "the backend must not run as root"
assert not os.access("/app/backend", os.W_OK), "the application code must be read-only"
for folder in ("knowledge_base", "generated_files", "evaluation_results"):
    assert os.access(f"/app/{folder}", os.W_OK), f"/app/{folder} must be writable"
assert importlib.util.find_spec("pytest") is None, "test dependencies must stay out of the image"
print("ok")
PY

echo "web: the built app and a valid Caddy configuration for both access modes, with and without a host Nginx"
for mode in "open https" "basic_auth https" "open http" "basic_auth http"; do
  # The hash is made on the spot; a failing validation must end the script, so nothing is piped.
  "${run[@]}" --cap-add NET_BIND_SERVICE -e APP_DOMAIN=ci.invalid -e ACCESS_MODE="${mode% *}" \
    -e CADDY_SCHEME="${mode#* }" -e NGINX_IP=172.29.252.1 -e STAGING_BASIC_AUTH_USER=check \
    "sap-brim-web:$tag" sh -ec 'test -s /srv/index.html; ls /srv/assets/*.js >/dev/null
      STAGING_BASIC_AUTH_HASH="$(caddy hash-password --plaintext check)"; export STAGING_BASIC_AUTH_HASH
      caddy validate --config /etc/caddy/Caddyfile'
done

echo "postgres, redis, egress-proxy: programs start as their unprivileged users"
"${run[@]}" "sap-brim-postgres:$tag" sh -ec 'test "$(id -u)" != 0; postgres --version; ls "$(pg_config --sharedir)/extension/vector.control"'
"${run[@]}" "sap-brim-redis:$tag" sh -ec 'test "$(id -u)" != 0; redis-server --version'
"${run[@]}" "sap-brim-egress-proxy:$tag" sh -ec 'test "$(id -u)" != 0; squid -k parse -f /etc/squid/squid.conf 2>/dev/null; squid -v | head -1'
echo "IMAGE CHECK PASSED"
