#!/usr/bin/env bash
# Server prerequisites check for ONE Ubuntu 24.04 production host. READ-ONLY: it changes nothing.
#
#   scripts/preflight.sh            # run from the repository folder, as the deploy user (not root)
#
# Prints PASS or FAIL for each item (SKIP when an item cannot be checked without root or before .env
# exists). Exit status 0 when nothing FAILED, 1 otherwise.
# The parser sandbox is also tested INSIDE the built image by scripts/deploy.sh (preflight --check-parser);
# that in-container test is the authoritative one.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
# shellcheck source=scripts/production/common.sh
. scripts/production/common.sh

# Thresholds. Memory: the container limits in docker-compose.prod.yml add up to about 7.6 GiB.
MIN_MEM_KIB=$((7500 * 1024))            # "8 GB" VMs report about 7.6-7.8 GiB
MIN_CPUS=2
MIN_DOCKER_FREE_GB=40                   # images (PyTorch, models), build cache, database, logs
MIN_REPO_FREE_GB=10                     # documents and local backups
MIN_KERNEL_MAJOR=6
MIN_KERNEL_MINOR=2
MIN_LANDLOCK_ABI=3
MIN_DOCKER_MAJOR=24

fails=0
pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; fails=$((fails + 1)); }
skip() { printf 'SKIP  %s\n' "$*"; }
info() { printf '      %s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }
env_value() {  # value of KEY from .env, without quotes; empty when absent
  [[ -f .env ]] || return 0
  sed -n "s/^$1=//p" .env | tail -n 1 | sed -e "s/^['\"]//" -e "s/['\"]\$//"
}

echo "== Operating system and kernel"
if [[ -r /etc/os-release ]]; then
  # shellcheck source=/dev/null
  . /etc/os-release
  if [[ "${ID:-}" == "ubuntu" && "${VERSION_ID:-}" == "24.04" ]]; then
    pass "OS is Ubuntu 24.04"
  else
    fail "OS is ${PRETTY_NAME:-unknown}; this plan targets Ubuntu 24.04"
  fi
else
  fail "cannot read /etc/os-release"
fi

arch="$(uname -m)"
case "$arch" in
  x86_64|aarch64) pass "CPU architecture $arch is supported" ;;
  *) fail "CPU architecture $arch is not supported by the parser sandbox (x86_64 or aarch64)" ;;
esac

kernel="$(uname -r)"
k_major="${kernel%%.*}"; k_rest="${kernel#*.}"; k_minor="${k_rest%%[.-]*}"
if [[ "$k_major" =~ ^[0-9]+$ && "$k_minor" =~ ^[0-9]+$ ]] && \
   (( k_major > MIN_KERNEL_MAJOR || (k_major == MIN_KERNEL_MAJOR && k_minor >= MIN_KERNEL_MINOR) )); then
  pass "kernel $kernel is ${MIN_KERNEL_MAJOR}.${MIN_KERNEL_MINOR} or newer"
else
  fail "kernel $kernel is older than ${MIN_KERNEL_MAJOR}.${MIN_KERNEL_MINOR} (document parsing needs Landlock ABI ${MIN_LANDLOCK_ABI})"
fi

if [[ -r /sys/kernel/security/lsm ]] && grep -qw landlock /sys/kernel/security/lsm; then
  pass "Landlock security module is enabled"
elif [[ -r /sys/kernel/security/lsm ]]; then
  fail "Landlock is not in the active security modules ($(cat /sys/kernel/security/lsm))"
else
  skip "cannot read /sys/kernel/security/lsm (the ABI check below still runs)"
fi

if have python3; then
  # landlock_create_ruleset(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION) returns the ABI version. Syscall 444
  # on both x86_64 and aarch64. It only queries the kernel; nothing is restricted.
  abi="$(python3 -c 'import ctypes; l=ctypes.CDLL(None, use_errno=True); l.syscall.restype=ctypes.c_long; print(l.syscall(444, None, 0, 1))' 2>/dev/null || echo -1)"
  if [[ "$abi" =~ ^[0-9]+$ ]] && (( abi >= MIN_LANDLOCK_ABI )); then
    pass "Landlock ABI is $abi (needs ${MIN_LANDLOCK_ABI}+)"
  else
    fail "Landlock ABI is ${abi} (needs ${MIN_LANDLOCK_ABI}+)"
  fi
else
  fail "python3 is missing (needed for this check and for the deploy scripts)"
fi

echo "== CPU, memory, disk"
cpus="$(nproc 2>/dev/null || echo 0)"
if (( cpus >= MIN_CPUS )); then pass "$cpus CPUs (minimum $MIN_CPUS; 4 recommended)"; else fail "$cpus CPUs (minimum $MIN_CPUS)"; fi

mem_kib="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
mem_gib="$(awk -v k="$mem_kib" 'BEGIN {printf "%.1f", k/1048576}')"
if (( mem_kib >= MIN_MEM_KIB )); then
  pass "memory ${mem_gib} GiB (minimum 8 GB; 16 GB recommended for large document sets)"
else
  fail "memory ${mem_gib} GiB; the container limits need about 8 GB (or lower *_MEMORY values in .env)"
fi

free_gb() { df -P -BG "$1" 2>/dev/null | awk 'NR==2 {gsub("G","",$4); print $4}'; }
docker_root="/var/lib/docker"
if have docker && docker info >/dev/null 2>&1; then
  docker_root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)"
fi
probe="$docker_root"; [[ -d "$probe" ]] || probe="/"
dfree="$(free_gb "$probe")"
if [[ "$dfree" =~ ^[0-9]+$ ]] && (( dfree >= MIN_DOCKER_FREE_GB )); then
  pass "${dfree} GB free for Docker ($probe; minimum ${MIN_DOCKER_FREE_GB} GB)"
else
  fail "${dfree:-?} GB free for Docker ($probe); need ${MIN_DOCKER_FREE_GB} GB"
fi
rfree="$(free_gb .)"
if [[ "$rfree" =~ ^[0-9]+$ ]] && (( rfree >= MIN_REPO_FREE_GB )); then
  pass "${rfree} GB free in the repository folder (documents, local backups; minimum ${MIN_REPO_FREE_GB} GB)"
else
  fail "${rfree:-?} GB free in the repository folder; need ${MIN_REPO_FREE_GB} GB"
fi

echo "== Docker"
if have docker; then
  dver="$(docker version --format '{{.Server.Version}}' 2>/dev/null || true)"
  if [[ -z "$dver" ]]; then
    fail "Docker daemon not reachable as $(id -un) (is it running? is this user in the docker group?)"
  elif (( ${dver%%.*} >= MIN_DOCKER_MAJOR )); then
    pass "Docker Engine $dver (minimum ${MIN_DOCKER_MAJOR})"
  else
    fail "Docker Engine $dver is older than ${MIN_DOCKER_MAJOR}"
  fi
  cver="$(docker compose version --short 2>/dev/null || true)"
  cmajor="${cver#v}"; cmajor="${cmajor%%.*}"
  if [[ "$cmajor" =~ ^[0-9]+$ ]] && (( cmajor >= 2 )); then
    pass "Docker Compose v${cver#v} (plugin, v2 or newer)"
  else
    fail "Docker Compose plugin v2 or newer missing (got: ${cver:-none})"
  fi
else
  fail "docker is not installed"
  fail "Docker Compose v2 is not installed"
fi

echo "== Tools used by the deploy and backup scripts"
for tool in git python3 flock openssl curl ss crontab; do
  if have "$tool"; then pass "$tool installed"; else fail "$tool missing"; fi
done
if have systemctl && systemctl is-active --quiet cron 2>/dev/null; then
  pass "cron service is running"
else
  fail "cron service is not running (needed for scheduled backups)"
fi
if have timedatectl && [[ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" == "yes" ]]; then
  pass "system clock is NTP-synchronised (needed for TLS and sign-in tokens)"
else
  fail "system clock is not NTP-synchronised (timedatectl)"
fi

echo "== Network ports and firewall"
stack_web_running=0
if have docker && grep -qx web <<<"$("${COMPOSE[@]}" ps --status running --services 2>/dev/null)"; then
  stack_web_running=1
fi
http_port="$(env_value HTTP_PORT)"; https_port="$(env_value HTTPS_PORT)"
if nginx_mode; then
  info "Mode: behind this server's Nginx (docker-compose.nginx.yml)"
  stack_ports=("${http_port:-8085}")
  for port in 80 443; do
    if ! have ss; then skip "port $port: ss missing"; continue; fi
    if [[ -n "$(ss -ltnH "sport = :$port" 2>/dev/null)" ]]; then
      pass "TCP port $port is served by the host (Nginx)"
    else
      fail "nothing listens on TCP port $port; in this mode the host's Nginx must serve it"
    fi
  done
else
  info "Mode: standalone (Caddy serves HTTPS itself)"
  stack_ports=("${http_port:-80}" "${https_port:-443}")
fi
for port in "${stack_ports[@]}"; do
  if ! have ss; then skip "port $port: ss missing"; continue; fi
  if [[ -z "$(ss -ltnH "sport = :$port" 2>/dev/null)" ]]; then
    pass "TCP port $port is free"
  elif (( stack_web_running )); then
    pass "TCP port $port is in use by this stack's web container"
  else
    fail "TCP port $port is already in use by another program (ss -ltnp 'sport = :$port' as root shows which)"
  fi
done
if have ufw && sudo -n true 2>/dev/null; then
  ufw_status="$(sudo -n ufw status 2>/dev/null || true)"
  if grep -q "Status: inactive" <<<"$ufw_status"; then
    pass "ufw is inactive (check the cloud provider firewall separately)"
  elif grep -Eq '^(80/tcp|80) +ALLOW' <<<"$ufw_status" && grep -Eq '^(443/tcp|443) +ALLOW' <<<"$ufw_status"; then
    pass "ufw allows 80 and 443"
  else
    fail "ufw is active but does not allow both 80/tcp and 443/tcp"
  fi
else
  skip "ufw status needs passwordless sudo; run: sudo ufw status"
fi
info "A cloud/provider firewall must also allow inbound TCP 22, 80, 443. This script cannot see it."

echo "== Outbound internet (image build and runtime APIs)"
if have curl; then
  for host in registry-1.docker.io pypi.org files.pythonhosted.org download.pytorch.org huggingface.co \
              registry.npmjs.org acme-v02.api.letsencrypt.org api.groq.com; do
    if curl -sS -o /dev/null --max-time 10 "https://$host/" 2>/dev/null; then
      pass "can reach https://$host"
    else
      fail "cannot reach https://$host (build or runtime will fail)"
    fi
  done
fi

echo "== Configuration (.env)"
if [[ ! -f .env ]]; then
  skip ".env not created yet (cp .env.production.example .env); re-run after filling it"
else
  mode="$(stat -c %a .env 2>/dev/null || echo '?')"
  if [[ "$mode" == "600" ]]; then pass ".env permissions are 600"; else fail ".env permissions are $mode (run: chmod 600 .env)"; fi
  if have python3 && python3 scripts/production/validate_env.py .env >/dev/null 2>&1; then
    pass ".env passes scripts/production/validate_env.py"
  else
    fail ".env fails validation (run: python3 scripts/production/validate_env.py .env)"
  fi
  if [[ -n "$(env_value OUTBOUND_HTTP_PROXY_URL)" && "$(env_value SSRF_REQUIRE_PROXY)" == "True" ]]; then
    pass "egress proxy is configured ($(env_value OUTBOUND_HTTP_PROXY_URL))"
  else
    fail "OUTBOUND_HTTP_PROXY_URL is empty or SSRF_REQUIRE_PROXY is not True (production will refuse to start)"
  fi
  domain="$(env_value APP_DOMAIN)"
  if [[ -n "$domain" ]]; then
    resolved="$(getent ahostsv4 "$domain" 2>/dev/null | awk 'NR==1 {print $1}')"
    if [[ -n "$resolved" ]]; then
      pass "DNS: $domain resolves to $resolved"
      local_ips="$(hostname -I 2>/dev/null || true)"
      if grep -qw -- "$resolved" <<<"$local_ips"; then
        info "$resolved is an address of this server."
      else
        info "$resolved is not a local interface address ($local_ips). That is normal behind cloud NAT;"
        info "otherwise fix the DNS A record before the first start (Let's Encrypt will fail)."
      fi
    else
      fail "DNS: $domain does not resolve (create the A record first)"
    fi
  fi
  uid="$(env_value APP_UID)"; uid="${uid:-1000}"
  if [[ -d knowledge_base ]]; then
    owner="$(stat -c %u knowledge_base)"
    if [[ "$owner" == "$uid" ]]; then pass "knowledge_base/ is owned by APP_UID $uid"; else fail "knowledge_base/ is owned by uid $owner, not APP_UID $uid (sudo chown -R $uid:$uid knowledge_base)"; fi
  else
    fail "knowledge_base/ folder is missing (mkdir -p knowledge_base/documents)"
  fi
fi

echo
if (( fails == 0 )); then
  echo "PREFLIGHT PASSED"
  exit 0
fi
echo "PREFLIGHT FAILED: $fails item(s)"
exit 1
