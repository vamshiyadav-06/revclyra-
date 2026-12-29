"""Single-server deployment kit (deploy-ready): .env.production.example, the egress proxy service and
scripts/{preflight,backup,deploy,smoke_test}.sh. Pure file checks plus `bash -n`: no Docker or network."""

import importlib.util
import ipaddress
import re
import shutil
import subprocess

import pytest
import yaml

from backend.app.config import ROOT_DIR, Settings, security_settings_errors

SHORT_TEMPLATE = ROOT_DIR / ".env.production.example"
FULL_TEMPLATE = ROOT_DIR / ".env.example"
PROD_COMPOSE = ROOT_DIR / "docker-compose.prod.yml"
PROXY_DIR = ROOT_DIR / "docker" / "egress-proxy"
SCRIPTS = ROOT_DIR / "scripts"
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.MULTILINE)
SECRET_KEYS = ("JWT_SECRET", "ADMIN_API_KEY", "SUPER_ADMIN_EMAIL", "SUPER_ADMIN_PASSWORD", "GROQ_API_KEY",
               "GEMINI_API_KEY", "OPENROUTER_API_KEY", "WEB_SEARCH_API_KEY", "REDIS_PASSWORD", "MFA_ENCRYPTION_KEY")
NEW_SCRIPTS = ("preflight.sh", "backup.sh", "deploy.sh", "rollback.sh", "smoke_test.sh")

_spec = importlib.util.spec_from_file_location("validate_env", SCRIPTS / "production" / "validate_env.py")
validate_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(validate_env)


def _pairs(path):
    return ASSIGNMENT.findall(path.read_text(encoding="utf-8"))


def _values(path):
    return {key: value.strip() for key, value in _pairs(path)}


def _compose():
    return yaml.safe_load(PROD_COMPOSE.read_text(encoding="utf-8"))


def _compose_variables():
    return set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", PROD_COMPOSE.read_text(encoding="utf-8")))


def _script(name):
    return (SCRIPTS / name).read_text(encoding="utf-8")


def _code(text):
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


# --- .gitignore ------------------------------------------------------------------------------------------

@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
@pytest.mark.parametrize("path, ignored", [
    (".env", True), (".env.production", True), (".env.local", True),
    (".env.example", False), (".env.production.example", False),
])
def test_real_env_files_are_ignored_and_templates_are_tracked(path, ignored):
    result = subprocess.run(["git", "-C", str(ROOT_DIR), "check-ignore", "-q", "--no-index", path])
    assert (result.returncode == 0) is ignored


# --- .env.production.example -----------------------------------------------------------------------------

def test_short_template_has_no_duplicate_keys():
    keys = [key for key, _ in _pairs(SHORT_TEMPLATE)]
    assert len(keys) == len(set(keys))


def test_short_template_uses_only_names_from_the_full_template():
    # One vocabulary: a renamed or misspelled setting in the short file would be silently ignored.
    assert set(_values(SHORT_TEMPLATE)) - set(_values(FULL_TEMPLATE)) == set()


def test_short_template_covers_compose_and_validator_requirements():
    keys = set(_values(SHORT_TEMPLATE))
    assert _compose_variables() <= keys
    assert set(validate_env.REQUIRED) <= keys
    used = _compose_variables() | set(Settings.model_fields) | {"COMPOSE_FILE"}
    assert [key for key in keys if key not in used] == []


def test_short_template_ships_no_secrets():
    values = _values(SHORT_TEMPLATE)
    assert {key: values[key] for key in SECRET_KEYS if values.get(key)} == {}


def test_untouched_short_template_is_refused_without_printing_values(capsys):
    assert validate_env.main([str(SHORT_TEMPLATE)]) == 1
    out = capsys.readouterr().out
    assert "ENV CHECK FAILED" in out and "change-me" not in out


def test_env_check_refuses_any_admin_key_without_printing_it():
    errors, _ = validate_env.check({"ADMIN_API_KEY": "Zq8" * 16})
    assert any("ADMIN_API_KEY must be empty" in error for error in errors)
    assert not any("Zq8" in error for error in errors)


def test_staging_env_generator_no_longer_creates_an_admin_key():
    assert "'ADMIN_API_KEY'" not in _script("staging/init-env.sh")


def test_short_template_production_defaults():
    values = _values(SHORT_TEMPLATE)
    assert values["ENVIRONMENT"] == "production"
    assert values["ALLOWED_ORIGINS"] == f"https://{values['APP_DOMAIN']}"
    assert values["OUTBOUND_HTTP_PROXY_URL"] == "http://egress-proxy:3128"
    assert values["SSRF_REQUIRE_PROXY"] == "True"
    assert values["REGISTRATION_ENABLED"] == "False"
    assert "ADMIN_API_KEY" in values and not values["ADMIN_API_KEY"]
    assert values["PARSER_PROCESS_ISOLATION"] == values["PARSER_REQUIRE_OS_SANDBOX"] == "True"


@pytest.mark.parametrize("template", [SHORT_TEMPLATE, FULL_TEMPLATE], ids=["short", "full"])
def test_templates_enable_the_features_the_owner_runs(template):
    # Owner decision 2026-12-28: RFP generation and Knowledge Intelligence ship switched on.
    values = _values(template)
    assert values["DOCUMENT_DISCOVERY_ENABLED"] == "True"
    assert values["KI_ENABLED"] == "True"


def test_full_template_never_switches_off_a_feature_that_is_on_by_default():
    # .env.example must not silently disable something the code enables. A fresh interpreter without the
    # developer's environment is not needed: the defaults are read from the source text.
    source = (ROOT_DIR / "backend" / "app" / "config.py").read_text(encoding="utf-8")
    on = re.findall(r'^    ([A-Z0-9_]+): bool = os\.getenv\("\1", "True"\)', source, re.MULTILINE)
    assert len(on) > 20
    values = _values(FULL_TEMPLATE)
    assert [key for key in on if values.get(key, "True").lower() not in ("true", "1")] == []


def test_completed_short_template_passes_the_startup_checks():
    values = _values(SHORT_TEMPLATE)
    settings = Settings(_env_file=None, **{
        **values,
        "JWT_SECRET": "x" * 48,
        "DATABASE_URL": values["DATABASE_URL"].replace("change-me-app-password", "Q2v8_private-db-pass"),
        "SUPER_ADMIN_EMAIL": "admin@assistant.acme-test.org",
        "SUPER_ADMIN_PASSWORD": "a-private-admin-password",
        "REDIS_URL": "redis://:test-only@redis:6379/0",
    })
    assert security_settings_errors(settings) == []


# --- egress proxy ----------------------------------------------------------------------------------------

def test_both_templates_point_at_the_bundled_egress_proxy():
    for template in (SHORT_TEMPLATE, FULL_TEMPLATE):
        assert _values(template)["OUTBOUND_HTTP_PROXY_URL"] == "http://egress-proxy:3128"
    assert re.search(r"^http_port 3128$", (PROXY_DIR / "squid.conf").read_text(encoding="utf-8"), re.MULTILINE)


def test_egress_proxy_service_is_private_hardened_and_only_reachable_by_the_backend():
    compose = _compose()
    services, networks = compose["services"], compose["networks"]
    proxy = services["egress-proxy"]
    assert proxy["build"]["context"] == "./docker/egress-proxy"
    assert "ports" not in proxy
    assert proxy["cap_drop"] == ["ALL"] and "no-new-privileges:true" in proxy["security_opt"]
    assert proxy["restart"] == "unless-stopped" and proxy["healthcheck"]["test"]
    assert proxy["deploy"]["resources"]["limits"]["memory"]
    assert set(proxy["networks"]) == {"egress_clients", "egress"}
    assert networks["egress_clients"]["internal"] is True
    assert "internal" not in (networks["egress"] or {})
    clients = {name for name, svc in services.items() if "egress_clients" in svc.get("networks", [])}
    assert clients == {"backend", "egress-proxy"}
    assert services["backend"]["depends_on"]["egress-proxy"]["condition"] == "service_healthy"


def test_egress_proxy_image_is_pinned_non_root_and_validated_at_build():
    dockerfile = (PROXY_DIR / "Dockerfile").read_text(encoding="utf-8")
    backend_base = re.search(r"^FROM (\S+)", (ROOT_DIR / "backend" / "Dockerfile").read_text(encoding="utf-8"), re.MULTILINE)
    proxy_base = re.findall(r"^FROM (\S+)", dockerfile, re.MULTILINE)
    assert proxy_base == [backend_base.group(1)] and "@sha256:" in proxy_base[0]
    assert re.search(r"^USER proxy$", dockerfile, re.MULTILINE)
    assert "squid -k parse" in dockerfile


def test_squid_allows_only_https_tunnels_to_allowlisted_public_hosts():
    conf = _code((PROXY_DIR / "squid.conf").read_text(encoding="utf-8"))
    rules = re.findall(r"^http_access .+$", conf, re.MULTILINE)
    assert rules[-1] == "http_access deny all"
    assert [rule for rule in rules if " allow " in f" {rule} "] == ["http_access allow CONNECT allowed_domains"]
    for required in ("http_access deny !CONNECT", "http_access deny CONNECT !SSL_ports",
                     "http_access deny private_destinations"):
        assert rules.index(required) < rules.index("http_access allow CONNECT allowed_domains")
    # A name that is not approved is refused before the address rule makes Squid look it up.
    assert rules.index("http_access deny !allowed_domains") < rules.index("http_access deny private_destinations")
    assert re.search(r"^acl allowed_domains dstdomain -n ", conf, re.MULTILINE)
    assert "cache deny all" in conf


def test_squid_refuses_every_address_the_application_would_refuse():
    # The backend has no DNS for public names, so Squid alone decides on the address behind an approved name.
    from backend.app.security.url_policy import _is_safe_ip

    conf = _code((PROXY_DIR / "squid.conf").read_text(encoding="utf-8"))
    ranges = [ipaddress.ip_network(value) for line in re.findall(r"^acl private_destinations dst (.+)$", conf, re.MULTILINE)
              for value in line.split()]

    def refused(address):
        return any(ipaddress.ip_address(address) in network for network in ranges)

    samples = [f"{first}.{second}.{last}" for first in range(256) for second in range(256) for last in ("0.1", "255.254")]
    samples += ["192.0.0.1", "192.0.2.1", "198.51.100.1", "203.0.113.1", "255.255.255.255", "169.254.169.254",
                "::1", "fc00::1", "fd12::1", "fe80::1", "ff02::1", "64:ff9b:1::1", "100::1", "2001::1",
                "2001:db8::1", "2002:a00:1::1", "3fff::1"]
    assert [address for address in samples if not _is_safe_ip(address) and not refused(address)] == []
    for public in ("8.8.8.8", "104.18.2.115", "172.217.16.202", "2606:4700::6812:273", "2a00:1450:4001:82a::200a"):
        assert _is_safe_ip(public) and not refused(public)


def test_proxy_allowlist_covers_every_configured_outbound_domain():
    allowed = set((PROXY_DIR / "allowed_domains.txt").read_text(encoding="utf-8").split())
    for template in (SHORT_TEMPLATE, FULL_TEMPLATE):
        configured = set(_values(template)["SSRF_ALLOWED_DOMAINS"].split(","))
        assert configured <= allowed, configured - allowed


# --- restart policies, health checks and log rotation ----------------------------------------------------

def test_every_service_restarts_rotates_logs_and_has_a_health_check():
    services = _compose()["services"]
    backend_dockerfile = (ROOT_DIR / "backend" / "Dockerfile").read_text(encoding="utf-8")
    for name, service in services.items():
        assert service["restart"] == "unless-stopped", name
        assert service["logging"]["driver"] == "json-file", name
        assert service["logging"]["options"]["max-size"] and service["logging"]["options"]["max-file"], name
        # The backend's health check is in its image (HEALTHCHECK); deploy scripts also poll /health.
        assert "healthcheck" in service or (name == "backend" and "HEALTHCHECK" in backend_dockerfile), name


# --- scripts ---------------------------------------------------------------------------------------------

@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
@pytest.mark.parametrize("name", NEW_SCRIPTS)
def test_new_shell_scripts_parse(name):
    result = subprocess.run([shutil.which("bash"), "-n"], input=_script(name).encode("utf-8"), capture_output=True)
    assert result.returncode == 0, result.stderr.decode(errors="replace")


@pytest.mark.parametrize("name", NEW_SCRIPTS)
def test_new_scripts_never_delete_volumes(name):
    code = _code(_script(name))
    assert not re.search(r"\bdown\b[^\n]*(\s-v\b|--volumes)", code)
    assert "volume rm" not in code and "docker volume" not in code and "prune" not in code


def test_deploy_pulls_builds_backs_up_then_migrates_before_starting():
    script = _code(_script("deploy.sh"))
    script = script[script.index("main() {"):]
    markers = ("git pull --ff-only", "validate_env.py", "release_id.py", '"${COMPOSE[@]}" build',
               "up -d --no-deps --no-build egress-proxy", "--expect-production --check-db --check-parser --check-providers",
               "scripts/backup.sh", "alembic -c backend/alembic.ini upgrade head",
               'up -d --no-deps --no-build "${APP_SERVICES[@]}"', "wait_smoke", "scripts/smoke_test.sh", "state publish")
    positions = [script.index(marker) for marker in markers]
    assert positions == sorted(positions)
    assert "up -d --no-recreate postgres redis" in script
    assert "flock -n 9" in script and ".deploy/production-deploy.lock" in script


def test_existing_production_deploy_also_starts_the_egress_proxy():
    assert '/../deploy.sh" --no-pull --backup encrypted' in _code(_script("production/deploy.sh"))
    script = _code(_script("deploy.sh"))
    script = script[script.index("main() {"):]
    # Before the preflight: its AI provider check goes through this proxy.
    order = [script.index(marker) for marker in (
        "up -d --no-deps --no-build egress-proxy", "--check-parser --check-providers",
        'up -d --no-deps --no-build "${APP_SERVICES[@]}"')]
    assert order == sorted(order)


def test_staging_deploy_starts_the_egress_proxy_before_checking_the_providers():
    script = _code(_script("staging/deploy.sh"))
    order = [script.index(marker) for marker in (
        "--wait-timeout 60 egress-proxy", "--expect-staging --check-providers", "up -d --remove-orphans")]
    assert order == sorted(order)


def test_minimal_backup_dumps_verifies_and_copies_the_secrets_file_privately():
    script = _code(_script("backup.sh"))
    assert "pg_dump -U sap_brim_ai -d sap_brim_ai -Fc" in script and 'verify_dump "$work/sap_brim_ai.dump"' in script
    assert 'ENV_FILE="${APP_ENV_FILE:-.env}"' in script and 'cp "$ENV_FILE" "$work/env.backup"' in script
    assert "umask 077" in script and 'chmod 700 .deploy "$BACKUP_DIR"' in script
    assert 'db_revision > "$work/alembic_revision.txt"' in script and "flock -w" in script
    deletions = re.findall(r"find [^\n]*-exec rm -rf[^\n]*", script)
    assert deletions and all("-name 'minimal-*.partial'" in line for line in deletions)
    assert script.index("verify_dump") < script.index('mv -T "$work" "$final"')


def test_smoke_test_checks_health_login_page_and_one_api_call_with_a_single_login_attempt():
    script = _code(_script("smoke_test.sh"))
    for expected in ('"$base/health"', '"$base/login"', '"$base/api/auth/me"', '[[ "$code" == "401" ]]',
                     "SMOKE TEST PASSED", "SMOKE TEST FAILED"):
        assert expected in script
    assert script.count('"$base/api/auth/login"') == 1
    assert "-k " not in script and "--insecure" not in script  # certificate validity is part of the test


def test_compose_keeps_evaluation_results_on_a_volume():
    compose = _compose()
    backend = compose["services"]["backend"]
    assert backend["environment"]["EVALUATION_RESULTS_DIR"] == "/app/evaluation_results"
    assert "evaluation_results:/app/evaluation_results" in backend["volumes"]
    assert "evaluation_results" in compose["volumes"]
    # The image creates the folder for the app user, so a new named volume starts writable by APP_UID.
    dockerfile = (ROOT_DIR / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"mkdir -p [^&]*/app/evaluation_results", dockerfile)
    assert re.search(r"chown -R app:app [^&\n]*/app/evaluation_results", dockerfile)


def test_the_weekly_evaluation_mounts_its_runner_read_only():
    # The evaluation tools stay out of the image, so the documented weekly run mounts the checkout's copy.
    assert "backend/evaluation/" in (ROOT_DIR / ".dockerignore").read_text(encoding="utf-8").splitlines()
    guide = (ROOT_DIR / "DEPLOYMENT.md").read_text(encoding="utf-8")
    cron = next(line for line in guide.splitlines() if line.startswith("0 2 * * 1 "))
    assert "cd /opt/clyptus/app" in cron and "-f docker-compose.prod.yml run --rm" in cron
    assert "-v /opt/clyptus/app/backend/evaluation:/app/backend/evaluation:ro" in cron
    assert "backend/evaluation/brim_eval.py --label weekly-$(date +\\%F)" in cron


def test_preflight_checks_every_listed_prerequisite_read_only():
    script = _script("preflight.sh")
    for expected in ("MIN_KERNEL_MAJOR=6", "MIN_KERNEL_MINOR=2", "MIN_LANDLOCK_ABI=3", "/proc/meminfo",
                     "MIN_DOCKER_FREE_GB", "docker compose version", "for port in 80 443", "ufw status",
                     "validate_env.py", "PREFLIGHT PASSED", "PREFLIGHT FAILED"):
        assert expected in script
    code = _code(script)
    # Read-only: commands only appear inside quoted advice, never as executed steps.
    for line in code.splitlines():
        stripped = line.strip()
        for command in ("apt", "apt-get", "ufw allow", "chmod", "chown", "mkdir", "rm", "docker compose up", "systemctl start"):
            assert not stripped.startswith(command + " "), line
