#!/usr/bin/env bash
# Post-deployment smoke test over the PUBLIC HTTPS address. Read-only for the application: it creates no
# data, and the optional sign-in check makes exactly ONE login attempt.
#
#   scripts/smoke_test.sh                     # domain from APP_DOMAIN in .env
#   scripts/smoke_test.sh assistant.yourco.tld
#   SMOKE_RESOLVE_IP=203.0.113.10 scripts/smoke_test.sh   # test before DNS has propagated
#   SMOKE_CA_FILE=/path/root.crt scripts/smoke_test.sh    # trust a private CA (local test with Caddy's internal CA)
#
# Optional sign-in check (a real, existing NON-admin account without MFA):
#   SMOKE_EMAIL=user@yourco.tld SMOKE_PASSWORD='...' scripts/smoke_test.sh
# WARNING: 5 wrong passwords lock an account until an admin unlocks it (accepted risk SEC-01).
#
# Prints PASS or FAIL per check. Exit status 0 only when every check passed.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

domain="${1:-${APP_DOMAIN:-}}"
if [[ -z "$domain" && -f .env ]]; then
  domain="$(sed -n 's/^APP_DOMAIN=//p' .env | tail -n 1 | tr -d "'\"")"
fi
[[ -n "$domain" ]] || { echo "Usage: scripts/smoke_test.sh <domain>   (or set APP_DOMAIN in .env)" >&2; exit 64; }
base="https://$domain"

curl_opts=(-sS --max-time 20)
if [[ -n "${SMOKE_RESOLVE_IP:-}" ]]; then
  curl_opts+=(--resolve "$domain:443:$SMOKE_RESOLVE_IP" --resolve "$domain:80:$SMOKE_RESOLVE_IP")
fi
# Certificates are always verified; this only adds a trusted CA (never use -k/--insecure here).
if [[ -n "${SMOKE_CA_FILE:-}" ]]; then
  [[ -r "$SMOKE_CA_FILE" ]] || { echo "SMOKE_CA_FILE is not readable: $SMOKE_CA_FILE" >&2; exit 64; }
  curl_opts+=(--cacert "$SMOKE_CA_FILE")
  # Windows curl (Schannel) also demands a revocation check, which a private CA cannot answer. The chain is
  # still verified against SMOKE_CA_FILE. Linux curl (OpenSSL) never takes this branch.
  if curl -V 2>/dev/null | grep -qi schannel; then curl_opts+=(--ssl-no-revoke); fi
fi
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
fails=0
pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; fails=$((fails + 1)); }
# fetch URL [curl args...] -> sets $code, body in $tmp/body. A TLS or connection error gives code 000.
fetch() {
  local url="$1"; shift
  code="$(curl "${curl_opts[@]}" -o "$tmp/body" -w '%{http_code}' "$@" "$url" 2>"$tmp/err")" || code="000"
}

echo "Smoke test for $base"

# 1. Health endpoint over HTTPS (also proves the certificate is valid: curl verifies it).
fetch "$base/health"
if [[ "$code" == "200" ]] && grep -q '"status":"healthy"' "$tmp/body"; then
  pass "GET /health -> 200 healthy (valid HTTPS certificate)"
elif [[ "$code" == "000" ]]; then
  fail "GET /health -> no HTTPS connection: $(head -c 200 "$tmp/err")"
else
  fail "GET /health -> HTTP $code: $(head -c 200 "$tmp/body")"
fi

# 2. Plain HTTP is redirected to HTTPS.
redirect="$(curl "${curl_opts[@]}" -o /dev/null -w '%{http_code} %{redirect_url}' "http://$domain/" 2>/dev/null)" || redirect="000 (no connection)"
if [[ "$redirect" =~ ^30[178]\ https:// ]]; then
  pass "http:// redirects to https:// ($redirect)"
else
  fail "http:// does not redirect to https:// (got: $redirect)"
fi

# 3. Login page (React app served by Caddy).
fetch "$base/login"
if [[ "$code" == "200" ]] && grep -q 'id="root"' "$tmp/body"; then
  pass "GET /login -> 200, web app served"
else
  fail "GET /login -> HTTP $code (web app not served)"
fi

# 4. One API call through Caddy to the backend: without a token it must answer 401 (not 404/502).
fetch "$base/api/auth/me"
if [[ "$code" == "401" ]]; then
  pass "GET /api/auth/me without a token -> 401 (API reachable, authentication enforced)"
else
  fail "GET /api/auth/me without a token -> HTTP $code (expected 401)"
fi

# 5. Optional: one real sign-in, then an authenticated API call.
if [[ -n "${SMOKE_EMAIL:-}" && -n "${SMOKE_PASSWORD:-}" ]]; then
  payload="$(SMOKE_EMAIL="$SMOKE_EMAIL" SMOKE_PASSWORD="$SMOKE_PASSWORD" python3 -c 'import json,os; print(json.dumps({"email": os.environ["SMOKE_EMAIL"], "password": os.environ["SMOKE_PASSWORD"]}))')"
  fetch "$base/api/auth/login" -X POST -H 'Content-Type: application/json' --data-binary @- <<<"$payload"
  if [[ "$code" == "200" ]]; then
    # The header goes through a private temp file so the token never appears in the process list.
    python3 -c 'import json,sys; print("Authorization: Bearer " + json.load(open(sys.argv[1]))["access_token"])' \
      "$tmp/body" > "$tmp/auth-header" 2>/dev/null || : > "$tmp/auth-header"
    fetch "$base/api/auth/me" -H "@$tmp/auth-header"
    if [[ "$code" == "200" ]]; then pass "sign-in and GET /api/auth/me -> 200"; else fail "signed in, but GET /api/auth/me -> HTTP $code"; fi
  else
    fail "POST /api/auth/login -> HTTP $code (check the account; do NOT retry repeatedly: lockout after 5 failures)"
  fi
  unset payload
else
  echo "SKIP  sign-in check (set SMOKE_EMAIL and SMOKE_PASSWORD to enable)"
fi

echo
if (( fails == 0 )); then echo "SMOKE TEST PASSED"; exit 0; fi
echo "SMOKE TEST FAILED: $fails check(s)"
exit 1
