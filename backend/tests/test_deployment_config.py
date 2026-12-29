"""Deployment configuration: the .env template, the production Docker stack and the startup guard
against template passwords. Pure file/settings checks: no database, network or Docker needed."""

import ipaddress
import os
import re
import shutil
import subprocess
import sys
from urllib.parse import urlparse

import pytest
import yaml

from backend.app.config import ROOT_DIR, Settings, security_settings_errors

PROD_TEMPLATE = ROOT_DIR / ".env.example"
PROD_COMPOSE = ROOT_DIR / "docker-compose.prod.yml"
BACKEND_DOCKERFILE = ROOT_DIR / "backend" / "Dockerfile"
FRONTEND_DOCKERFILE = ROOT_DIR / "frontend" / "Dockerfile"
CADDYFILE = ROOT_DIR / "frontend" / "Caddyfile"
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.MULTILINE)
SECRET_KEYS = ("JWT_SECRET", "ADMIN_API_KEY", "SUPER_ADMIN_EMAIL", "SUPER_ADMIN_PASSWORD", "GROQ_API_KEY",
               "GEMINI_API_KEY", "OPENROUTER_API_KEY", "WEB_SEARCH_API_KEY", "REDIS_PASSWORD")
PRIVATE_JWT = "x" * 48


def test_actions_use_verified_immutable_refs():
    expected = {
        'actions/checkout': '11d5960a326750d5838078e36cf38b85af677262',
        'actions/setup-python': 'a26af69be951a213d495a4c3e4e4022e16d87065',
        'actions/setup-node': '49933ea5288caeca8642d1e84afbd3f7d6820020',
        'actions/cache': '0057852bfaa89a56745cba8c7296529d2fc39830',
        'docker/setup-buildx-action': 'f87e5991a6d7451dcb8d9637bfbc97413f497069',
        'docker/bake-action': '59cb1203cd42bcefd40a1b6d73b589e48c86040e',
    }
    text = (ROOT_DIR / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    for action, sha in re.findall(r'uses:\s*([^@\s]+)@([^\s]+)', text):
        assert expected[action] == sha


def test_runtime_process_and_worker_health_are_bounded():
    services = yaml.safe_load(PROD_COMPOSE.read_text(encoding='utf-8'))['services']
    for name in ('backend', 'ingest-worker'):
        assert services[name]['pids_limit'] == 256
        assert services[name]['deploy']['resources']['limits']['pids'] == 256
    assert services['ingest-worker']['healthcheck']['test'] == ['CMD', 'python', '-m', 'backend.app.ingestion.healthcheck']
    text = BACKEND_DOCKERFILE.read_text(encoding='utf-8')
    assert 'libseccomp2' in text and '/app/generated_files' in text
    assert 'python:3.12.16-slim-trixie@sha256:' in text
    assert 'libglib2.0-0t64' in text
    assert 'a+rwX' not in text


def test_the_model_bake_step_runs_with_only_the_files_the_dockerfile_copies_for_it(tmp_path):
    # The step runs before the backend code is copied. An added backend.app import in one of these files once made
    # the production image impossible to build while every other test passed.
    copies = re.findall(r'^COPY (.+) /tmp/embedding/$', BACKEND_DOCKERFILE.read_text(encoding='utf-8'), re.MULTILINE)
    sources = [source for line in copies for source in line.split()]
    assert "backend/scripts/bake_embedding_models.py" in sources
    for source in sources:
        shutil.copy(ROOT_DIR / source, tmp_path)
    environment = {**os.environ, "PYTHONPATH": str(tmp_path)}
    result = subprocess.run([sys.executable, "-c", "import bake_embedding_models"], cwd=tmp_path, env=environment,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_ci_builds_every_production_image_without_publishing_or_secrets():
    text = (ROOT_DIR / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert workflow["permissions"] == {"contents": "read"} and "secrets." not in text
    job = workflow["jobs"]["images"]
    assert "permissions" not in job
    bake = next(step for step in job["steps"] if step.get("uses", "").startswith("docker/bake-action@"))
    options = bake["with"]
    # No target list: Bake builds every service of the Compose file that has a build section.
    assert options["files"] == "docker-compose.prod.yml" and options["source"] == "." and "targets" not in options
    assert "push" not in options and "type=registry" not in options["set"]
    built = {name for name, svc in yaml.safe_load(PROD_COMPOSE.read_text(encoding="utf-8"))["services"].items()
             if "build" in svc}
    assert set(re.findall(r"^(\S+)\.cache-from=", options["set"], re.MULTILINE)) == built
    # Pull requests read the cache but cannot write it.
    writes = [line for line in options["set"].splitlines() if "cache-to" in line]
    assert len(writes) == len(built) and all("github.event_name == 'push' &&" in line for line in writes)
    assert job["steps"][-1]["run"] == f"bash scripts/check_images.sh {job['env']['IMAGE_TAG']}"


def test_frontend_base_images_have_immutable_registry_manifest_digests():
    stages = re.findall(r'^FROM\s+(\S+)', FRONTEND_DOCKERFILE.read_text(encoding='utf-8'), re.MULTILINE)
    assert len(stages) == 2
    assert all(re.fullmatch(r'.+@sha256:[0-9a-f]{64}', stage) for stage in stages)


def test_ci_compose_validation_passes_its_template_to_both_service_env_files():
    workflow = yaml.safe_load((ROOT_DIR / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    command = workflow["jobs"]["compose"]["steps"][1]["run"]
    assert 'APP_ENV_FILE="$RUNNER_TEMP/ci.env" docker compose' in command
    assert '--env-file "$RUNNER_TEMP/ci.env"' in command
    services = yaml.safe_load(PROD_COMPOSE.read_text(encoding="utf-8"))["services"]
    for name in ("backend", "ingest-worker"):
        assert services[name]["env_file"] == "${APP_ENV_FILE:-.env}"


def _pairs(path):
    return ASSIGNMENT.findall(path.read_text(encoding="utf-8"))


def _values(path):
    return {key: value.strip() for key, value in _pairs(path)}


def _compose_variables(path):
    return set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", path.read_text(encoding="utf-8")))


def _settings_from(values, **overrides):
    """Settings built only from the template values (init arguments beat the process environment)."""
    return Settings(_env_file=None, **{**values, **overrides})


# --- production template -------------------------------------------------------------------------------

def test_production_template_has_no_duplicate_keys():
    keys = [key for key, _ in _pairs(PROD_TEMPLATE)]
    assert len(keys) == len(set(keys))


def test_production_template_covers_every_production_compose_variable():
    assert _compose_variables(PROD_COMPOSE) <= set(_values(PROD_TEMPLATE))


def test_every_production_template_key_is_used():
    # COMPOSE_FILE is read by the docker compose CLI itself.
    used = _compose_variables(PROD_COMPOSE) | set(Settings.model_fields) | {"COMPOSE_FILE"}
    assert [key for key in _values(PROD_TEMPLATE) if key not in used] == []


def test_production_env_selects_the_production_compose_file():
    assert _values(PROD_TEMPLATE)["COMPOSE_FILE"] == PROD_COMPOSE.name


def test_production_template_ships_no_secrets():
    values = _values(PROD_TEMPLATE)
    assert {key: values[key] for key in SECRET_KEYS if values.get(key)} == {}


def test_production_template_targets_the_compose_database_and_https_origin():
    values = _values(PROD_TEMPLATE)
    url = urlparse(values["DATABASE_URL"])
    assert (url.scheme, url.hostname, url.port, url.path) == ("postgresql", "postgres", 5432, "/sap_brim_ai")
    assert url.username == "sap_brim_ai"
    assert url.password == values["SAP_BRIM_DB_PASSWORD"]
    assert values["ENVIRONMENT"] == "production"
    assert values["ALLOWED_ORIGINS"] == f"https://{values['APP_DOMAIN']}"
    assert values["INCLUDE_SELF_AUTHORED_DOCS"] == "False"
    assert values["REGISTRATION_ENABLED"] == "False"
    assert values["LOGIN_MAX_FAILURES"] == "5"
    assert values["LOGIN_UNLOCK_KEY_TTL_MINUTES"] == "15"


def test_redis_has_no_host_port_published():
    compose = yaml.safe_load(PROD_COMPOSE.read_text(encoding="utf-8"))
    assert "ports" not in compose["services"]["redis"]


def test_untouched_production_template_is_refused_at_startup():
    values = _values(PROD_TEMPLATE)
    errors = " ".join(security_settings_errors(_settings_from(values)))
    assert "JWT_SECRET" in errors
    assert "DATABASE_URL still uses the template database password" in errors


def test_completed_production_template_passes_the_startup_checks():
    values = _values(PROD_TEMPLATE)
    settings = _settings_from(
        values,
        JWT_SECRET=PRIVATE_JWT,
        DATABASE_URL=values["DATABASE_URL"].replace("change-me-app-password", "Q2v8_private-db-pass"),
        SUPER_ADMIN_EMAIL="admin@assistant.example.com",
        SUPER_ADMIN_PASSWORD="a-private-admin-password",
        REDIS_URL="redis://:test-only@redis:6379/0",
        OUTBOUND_HTTP_PROXY_URL="http://approved-proxy.test:8080",
    )
    assert security_settings_errors(settings) == []
    origins = [origin.strip() for origin in settings.ALLOWED_ORIGINS.split(",")]
    assert all(origin.startswith("https://") and "localhost" not in origin for origin in origins)


# --- startup guard against template passwords ----------------------------------------------------------

@pytest.mark.parametrize("password", ["change-me-app-password", "CHANGE_ME", "changeme123"])
def test_production_refuses_a_template_database_password(password):
    settings = _settings_from({}, ENVIRONMENT="production", JWT_SECRET=PRIVATE_JWT,
                              DATABASE_URL=f"postgresql://sap_brim_ai:{password}@postgres:5432/sap_brim_ai")
    assert any("template database password" in error for error in security_settings_errors(settings))


def test_production_refuses_a_template_admin_password():
    settings = _settings_from({}, ENVIRONMENT="production", JWT_SECRET=PRIVATE_JWT,
                              DATABASE_URL="postgresql://sap_brim_ai:Q2v8_private@postgres:5432/sap_brim_ai",
                              SUPER_ADMIN_EMAIL="admin@example.com", SUPER_ADMIN_PASSWORD="change-me-admin-pass")
    assert any("SUPER_ADMIN_PASSWORD still uses a template value" in e for e in security_settings_errors(settings))


def test_development_keeps_accepting_the_template_database_password():
    settings = _settings_from({}, ENVIRONMENT="development", JWT_SECRET=PRIVATE_JWT, ADMIN_API_KEY="",
                              SUPER_ADMIN_EMAIL="", SUPER_ADMIN_PASSWORD="",
                              DATABASE_URL="postgresql://sap_brim_ai:change-me-app-password@127.0.0.1:5434/sap_brim_ai")
    assert security_settings_errors(settings) == []


# --- Docker stack ------------------------------------------------------------------------------------

def _compose():
    return yaml.safe_load(PROD_COMPOSE.read_text(encoding="utf-8"))


def test_only_the_web_container_is_published():
    services = _compose()["services"]
    # redis holds the shared rate-limit/lockout counters; like postgres and the backend it is internal only.
    assert set(services) == {"postgres", "redis", "backend", "ingest-worker", "web", "egress-proxy"}
    assert "ports" not in services["egress-proxy"]
    assert "ports" not in services["postgres"]
    assert "ports" not in services["redis"]
    assert "ports" not in services["backend"]
    assert "ports" not in services["ingest-worker"]
    assert services["web"]["ports"]


def test_ingestion_runs_in_its_own_worker_container_after_migrations():
    services = _compose()["services"]
    worker, backend = services["ingest-worker"], services["backend"]
    assert worker["image"] == backend["image"]
    assert worker["command"] == ["python", "-m", "backend.app.ingestion.worker"]
    assert worker["environment"]["INGESTION_WORKER_MODE"] == "external"
    assert backend["environment"]["INGESTION_WORKER_MODE"] == "external"  # the API only enqueues
    assert worker["environment"]["AUTO_MIGRATE"] == "False"
    assert worker["depends_on"]["backend"]["condition"] == "service_healthy"
    for key in ("POSTGRES_PASSWORD", "SAP_BRIM_DB_PASSWORD", "STAGING_BASIC_AUTH_HASH"):
        assert worker["environment"][key] == ""
    assert "no-new-privileges:true" in worker["security_opt"] and worker["cap_drop"] == ["ALL"]
    assert worker["networks"] == ["database"]
    assert _compose()["networks"]["database"]["internal"] is True
    assert services['postgres']['networks'] == ['database']
    assert 'database' not in services['web']['networks']
    assert 'database' in backend['networks']
    assert "./knowledge_base:/app/knowledge_base" in worker["volumes"]
    limits = worker["deploy"]["resources"]["limits"]
    assert limits["cpus"] and limits["memory"] and "healthcheck" in worker


def test_backend_trusts_only_the_single_caddy_address_and_does_not_auto_migrate_in_process():
    compose = _compose()
    backend = compose["services"]["backend"]
    assert backend["environment"]["AUTO_MIGRATE"] == "False"
    # Whole private ranges (10/8, 172.16/12, 192.168/16) would let any container on the network forge client IPs.
    trusted = backend["environment"]["TRUSTED_PROXIES"]
    assert "," not in trusted and "/" not in trusted
    default_ip = ipaddress.ip_address(re.search(r":-([0-9.]+)\}", trusted).group(1))
    subnet = ipaddress.ip_network(re.search(r":-([0-9./]+)\}", compose["networks"]["internal"]["ipam"]["config"][0]["subnet"]).group(1))
    assert default_ip.is_private and default_ip in subnet and subnet.prefixlen >= 24
    web_ip = compose["services"]["web"]["networks"]["internal"]["ipv4_address"]
    assert re.search(r":-([0-9.]+)\}", web_ip).group(1) == str(default_ip)
    assert backend["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert compose["services"]["web"]["depends_on"]["backend"]["condition"] == "service_healthy"
    assert "./knowledge_base:/app/knowledge_base" in backend["volumes"]


def test_database_volume_is_named_and_kept():
    compose = _compose()
    assert "pgdata:/var/lib/postgresql/data" in compose["services"]["postgres"]["volumes"]
    assert "pgdata" in compose["volumes"]


def test_backend_image_migrates_then_serves_one_worker_as_an_unprivileged_user():
    dockerfile = BACKEND_DOCKERFILE.read_text(encoding="utf-8")
    assert re.search(r"^USER app$", dockerfile, re.MULTILINE)
    command = dockerfile[dockerfile.index("CMD"):]
    assert command.index("alembic -c backend/alembic.ini upgrade head") < command.index("uvicorn backend.app.main:app")
    assert "--workers 1" in command
    assert "download.pytorch.org/whl/cpu" in dockerfile


def test_backend_image_runs_under_an_init_that_reaps_orphaned_processes():
    # LibreOffice (document previews) leaves orphaned helpers (gpgconf, gpg, soffice.bin after a timeout kill).
    # With uvicorn as PID 1 nobody reaps them: about five zombies per conversion until the pids limit is reached.
    dockerfile = BACKEND_DOCKERFILE.read_text(encoding="utf-8")
    install = dockerfile[dockerfile.index("apt-get install"):dockerfile.index("rm -rf /var/lib/apt/lists/*")]
    assert re.search(r"\btini\b", install)
    # -e 143: a graceful SIGTERM stop (uvicorn re-raises the signal) still exits 0.
    entrypoint = re.search(r'^ENTRYPOINT \["/usr/bin/tini", "-e", "143", "--"\]$', dockerfile, re.MULTILINE)
    assert entrypoint and entrypoint.start() < dockerfile.rindex("\nCMD ")


def test_backend_build_context_excludes_secrets_and_local_data():
    lines = [line.strip() for line in (ROOT_DIR / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    rules = [line for line in lines if line and not line.startswith("#")]
    assert rules[0] == "*" and "!backend/" in rules
    assert "backend/**/.env" in rules and "backend/**/.env.*" in rules
    assert not any(rule.startswith("!") and ".env" in rule for rule in rules)
    assert {"backend/tests/", "backend/requirements-dev.txt", "backend/requirements-test.lock"} <= set(rules)


def test_web_image_builds_the_app_and_proxies_the_api_with_streaming():
    dockerfile = FRONTEND_DOCKERFILE.read_text(encoding="utf-8")
    assert "npm ci" in dockerfile and "npm run build" in dockerfile
    assert 'FROM caddy:2.11.9-alpine' in dockerfile and 'RUN apk upgrade --no-cache' in dockerfile
    caddyfile = CADDYFILE.read_text(encoding="utf-8")
    api_block = caddyfile[caddyfile.index("handle /api/*"):caddyfile.index("handle /health")]
    assert "reverse_proxy backend:8000" in api_block and "flush_interval -1" in api_block
    assert "try_files {path} /index.html" in caddyfile
    assert "frame-ancestors 'none'" in caddyfile
    assert "import /etc/caddy/scheme/{$CADDY_SCHEME:https}.caddy" in caddyfile and "import site_tls" in caddyfile
    https = (CADDYFILE.parent / "caddy" / "scheme" / "https.caddy").read_text(encoding="utf-8")
    assert "protocols tls1.2 tls1.3" in https and "trusted_proxies" not in https
    assert "VITE_REGISTRATION_ENABLED" in dockerfile
    assert _compose()["services"]["web"]["build"]["args"]["VITE_REGISTRATION_ENABLED"] == "${REGISTRATION_ENABLED:-False}"


# --- staging gate and image pins ---------------------------------------------------------------

GATE = ROOT_DIR / "frontend" / "caddy" / "access" / "basic_auth.caddy"
LOCK = ROOT_DIR / "backend" / "requirements.lock"


def test_completed_template_passes_the_staging_preflight(monkeypatch):
    from backend.app.preflight import check_settings
    values = _values(PROD_TEMPLATE)
    values.pop("STAGING_BASIC_AUTH_HASH")
    monkeypatch.setenv("ACCESS_MODE", "basic_auth")
    monkeypatch.setenv("STAGING_BASIC_AUTH_USER", "staging")
    monkeypatch.setenv("STAGING_BASIC_AUTH_HASH", "bcrypt-hash")
    monkeypatch.setenv("WEB_BIND", "127.0.0.1")
    settings = _settings_from(
        values, JWT_SECRET=PRIVATE_JWT, OPENROUTER_API_KEY="staging-key",
        DATABASE_URL=values["DATABASE_URL"].replace("change-me-app-password", "Q2v8_private-db-pass"),
        SUPER_ADMIN_EMAIL="admin@staging.example.com", SUPER_ADMIN_PASSWORD="a-private-admin-password",
        REDIS_URL="redis://:test-only@redis:6379/0", OUTBOUND_HTTP_PROXY_URL="http://approved-proxy.test:8080",
    )
    report = check_settings(settings, expect_staging=True)
    assert not report.failed, report.lines


def test_staging_preflight_rejects_missing_gate_or_public_bind(monkeypatch):
    from backend.app.preflight import check_settings
    values = _values(PROD_TEMPLATE)
    settings = _settings_from(
        values,
        JWT_SECRET=PRIVATE_JWT,
        OPENROUTER_API_KEY="staging-key",
        DATABASE_URL=values["DATABASE_URL"].replace("change-me-app-password", "Q2v8_private-db-pass"),
        SUPER_ADMIN_EMAIL="admin@staging.example.com",
        SUPER_ADMIN_PASSWORD="a-private-admin-password",
    )
    monkeypatch.setenv("ACCESS_MODE", "open")
    monkeypatch.delenv("STAGING_BASIC_AUTH_USER", raising=False)
    monkeypatch.delenv("STAGING_BASIC_AUTH_HASH", raising=False)
    monkeypatch.setenv("WEB_BIND", "0.0.0.0")
    report = check_settings(settings, expect_staging=True)
    assert report.failed
    assert any("ACCESS_MODE" in line for line in report.lines)
    assert any("STAGING_BASIC_AUTH" in line for line in report.lines)
    assert any("WEB_BIND" in line for line in report.lines)


def test_staging_gate_covers_the_app_and_every_api_request():
    gate = GATE.read_text(encoding="utf-8")
    assert "basic_auth @staging_gate" in gate and "not path /health" in gate
    assert 'header Authorization "Bearer *"' not in gate
    assert not any(endpoint in gate for endpoint in (
        "/api/auth/register", "/api/auth/login", "/api/auth/admin-login", "/api/auth/refresh",
        "/api/org/auth/login", "/api/org/requests", "/api/org/activation/", "/api/shared/",
    ))
    caddyfile = CADDYFILE.read_text(encoding="utf-8")
    assert "import /etc/caddy/access/{$ACCESS_MODE:open}.caddy" in caddyfile
    web_env = _compose()["services"]["web"]["environment"]
    assert {"ACCESS_MODE", "STAGING_BASIC_AUTH_USER", "STAGING_BASIC_AUTH_HASH"} <= set(web_env)


def test_backend_container_gets_no_unneeded_secrets_and_drops_privileges():
    backend = _compose()["services"]["backend"]
    for key in ("POSTGRES_PASSWORD", "SAP_BRIM_DB_PASSWORD", "STAGING_BASIC_AUTH_HASH"):
        assert backend["environment"][key] == ""
    assert "no-new-privileges:true" in backend["security_opt"] and backend["cap_drop"] == ["ALL"]


def test_redis_is_private_password_protected_and_required_healthy_for_backend():
    compose = _compose()
    services = compose["services"]
    redis = services["redis"]
    backend = services["backend"]

    assert "ports" not in redis
    assert redis["networks"] == ["cache"]
    assert backend["networks"] == ["internal", "cache", "database", "egress_clients"]
    assert "--requirepass" in redis["command"]
    assert backend["environment"]["REDIS_URL"].startswith("redis://:")
    assert backend["depends_on"]["redis"]["condition"] == "service_healthy"
    assert compose["networks"]["cache"]["internal"] is True


def test_only_the_public_proxy_and_egress_proxy_have_an_outbound_route():
    # A non-internal Docker network has a default gateway. The backend must reach the internet only
    # through the allowlisting egress proxy, so every network it joins must be internal.
    compose = _compose()
    networks = {name: (cfg or {}) for name, cfg in compose["networks"].items()}
    routed = {name for name, cfg in networks.items() if cfg.get("internal") is not True}
    exposed = set()
    for name, svc in compose["services"].items():
        joined = svc.get("networks", [])
        joined = list(joined) if isinstance(joined, (list, dict)) else []
        if routed & set(joined):
            exposed.add(name)
    assert exposed == {"web", "egress-proxy"}
    assert set(compose["services"]["web"]["networks"]) == {"internal", "edge"}


def test_every_service_has_limits_healthchecks_and_pinned_images():
    services = _compose()["services"]
    for name in ("postgres", "redis", "backend", "web"):
        limits = services[name]["deploy"]["resources"]["limits"]
        assert limits["cpus"] and limits["memory"]
    assert "healthcheck" in services["postgres"] and "healthcheck" in services["redis"] and "healthcheck" in services["web"]
    assert "HEALTHCHECK" in BACKEND_DOCKERFILE.read_text(encoding="utf-8")
    assert services['postgres']['image'] == 'sap-brim-postgres:${IMAGE_TAG:-latest}'
    assert services['postgres']['build']['dockerfile'] == 'docker/postgres/Dockerfile'
    postgres_dockerfile = (ROOT_DIR / 'docker/postgres/Dockerfile').read_text(encoding='utf-8')
    assert re.search(r'^FROM pgvector/pgvector:0\.8\.7-pg16@sha256:[a-f0-9]{64}$', postgres_dockerfile, re.M)
    assert 'apt-get upgrade -y --no-install-recommends' in postgres_dockerfile
    assert services['redis']['image'] == 'sap-brim-redis:${IMAGE_TAG:-latest}'
    redis_dockerfile = (ROOT_DIR / 'docker/redis/Dockerfile').read_text(encoding='utf-8')
    assert re.search(r'^FROM redis:8\.4\.8-alpine@sha256:[a-f0-9]{64}$', redis_dockerfile, re.M)
    assert 'RUN apk upgrade --no-cache' in redis_dockerfile
    for name in ('postgres', 'redis'):
        assert services[name]['cap_drop'] == ['ALL']
        assert services[name]['security_opt'] == ['no-new-privileges:true']
        dockerfile = (ROOT_DIR / f'docker/{name}/Dockerfile').read_text(encoding='utf-8')
        assert f'USER {name}' in dockerfile
    for dockerfile in (BACKEND_DOCKERFILE, FRONTEND_DOCKERFILE):
        for image in re.findall(r"^FROM (\S+)", dockerfile.read_text(encoding="utf-8"), re.MULTILINE):
            assert re.search(r":\d+\.\d+\.\d+", image), f"{dockerfile.name}: {image} is not pinned"


def test_backend_image_installs_the_hashed_lock_without_unused_vulnerable_packages():
    dockerfile = BACKEND_DOCKERFILE.read_text(encoding="utf-8")
    assert "--require-hashes" in dockerfile and "requirements.lock" in dockerfile
    lock = LOCK.read_text(encoding="utf-8").lower()
    pinned = set(re.findall(r"^([a-z0-9_.\-]+)==", lock, re.MULTILINE))
    for banned in ("python-jose", "ecdsa", "passlib"):
        assert banned not in pinned
    assert not any(name.startswith("nvidia-") for name in pinned)
    wanted = re.findall(r"^([A-Za-z0-9_.\-]+)", (ROOT_DIR / "backend" / "requirements.txt").read_text(encoding="utf-8"),
                        re.MULTILINE)
    normalise = lambda n: re.sub(r"[-_.]+", "-", n.lower())
    assert {normalise(n) for n in wanted} <= {normalise(n) for n in pinned}


def test_pytest_installs_only_with_the_test_dependencies():
    runtime = LOCK.read_text(encoding="utf-8")
    test_lock = LOCK.with_name("requirements-test.lock").read_text(encoding="utf-8")
    for name in ("pytest", "iniconfig", "pluggy"):
        assert not re.search("^" + name + "==", runtime, re.MULTILINE)
        assert re.search("^" + name + "==", test_lock, re.MULTILINE)
    assert "backend/requirements-test.lock" in (ROOT_DIR / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "requirements-test.lock" not in BACKEND_DOCKERFILE.read_text(encoding="utf-8")


def test_windows_dev_launcher_allows_a_disposable_database_override():
    launcher = (ROOT_DIR / "scripts" / "dev" / "start-backend.ps1").read_text(encoding="utf-8")
    assert "[string]$DatabaseUrl" in launcher
    assert "SAP_BRIM_DEV_DATABASE_URL" in launcher
    assert "$env:DATABASE_URL = $DatabaseUrl" in launcher
    assert "production .env settings and its database are never modified" in launcher


def test_pytest_does_not_globally_hide_deprecation_future_or_user_warnings():
    pytest_config = (ROOT_DIR / "pytest.ini").read_text(encoding="utf-8")
    for warning in ("DeprecationWarning", "FutureWarning", "UserWarning"):
        assert f"ignore::{warning}" not in pytest_config
        assert f"default::{warning}" in pytest_config


def test_public_root_route_hides_service_name_version_and_docs_path_in_production(monkeypatch):
    from backend.app import main

    monkeypatch.setattr(main, "_production", True)
    assert main.root() == {"status": "running"}
    monkeypatch.setattr(main, "_production", False)
    assert "version" in main.root()


def _env_keys(path):
    return {line.split("=", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines()
            if "=" in line and not line.lstrip().startswith("#")}


def test_every_required_compose_variable_is_in_the_template():
    """docker-compose.prod.yml fails fast on `${VAR:?...}`; the template must list each such variable so an
    operator is told to fill it in (a missing key only surfaces at `docker compose up`)."""
    required = set(re.findall(r"\$\{(\w+):\?", PROD_COMPOSE.read_text(encoding="utf-8")))
    assert "REDIS_PASSWORD" in required
    missing = required - _env_keys(PROD_TEMPLATE)
    assert not missing, f".env.example lacks {sorted(missing)}"


def test_staging_env_initialiser_generates_the_redis_password():
    script = (ROOT_DIR / "scripts" / "staging" / "init-env.sh").read_text(encoding="utf-8")
    assert re.search(r"'REDIS_PASSWORD':\s*secrets\.token_hex\(", script)


def _load_yaml_rejecting_duplicate_keys(path):
    """PyYAML keeps the last of two equal keys without a word, but Docker Compose refuses the file."""
    class StrictLoader(yaml.SafeLoader):
        pass

    def construct(loader, node, deep=False):
        seen = set()
        for key_node, _value in node.value:
            key = loader.construct_object(key_node, deep=deep)
            assert key not in seen, f"duplicate key {key!r} at line {key_node.start_mark.line + 1}"
            seen.add(key)
        return yaml.SafeLoader.construct_mapping(loader, node, deep)

    StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct)
    # StrictLoader is a SafeLoader subclass; the custom constructor only detects duplicate keys and
    # delegates mapping construction to SafeLoader, which rejects Python object/apply tags.
    return yaml.load(path.read_text(encoding="utf-8"), Loader=StrictLoader)  # nosec B506


def test_compose_files_have_no_duplicate_keys():
    for name in ("docker-compose.prod.yml", "docker-compose.yml", "docker-compose.e2e.yml"):
        _load_yaml_rejecting_duplicate_keys(ROOT_DIR / name)


def test_e2e_overlay_leaves_the_stub_model_allowed_under_production_settings(monkeypatch):
    # Production .env sets LLM_ALLOW_FREE_TIER=False, which removes every ":free" model. The overlay must name
    # a stub model that survives that filter, or the fake-provider stack answers nothing (no_models_allowed).
    from backend.app.config import settings
    from backend.app.services.llm_service import LLMService

    env = yaml.safe_load((ROOT_DIR / "docker-compose.e2e.yml").read_text(encoding="utf-8"))["services"]["backend"]["environment"]
    assert env["LLM_ALLOWED_PROVIDERS"] == "openrouter"
    monkeypatch.setattr(settings, "LLM_ALLOW_FREE_TIER", False, raising=False)
    monkeypatch.setattr(settings, "LLM_OPENROUTER_MODELS", env.get("LLM_OPENROUTER_MODELS"), raising=False)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq", raising=False)
    assert LLMService._configured_models("openrouter", LLMService.OPENROUTER_MODELS) == ["stub/model"]


def test_strict_yaml_loader_rejects_python_object_tags(tmp_path):
    malicious = tmp_path / "unsafe.yml"
    malicious.write_text("value: !!python/object/apply:os.system ['echo unsafe']\n", encoding="utf-8")
    with pytest.raises(yaml.constructor.ConstructorError):
        _load_yaml_rejecting_duplicate_keys(malicious)


def test_backend_grace_period_outlasts_the_shutdown_drain():
    grace = _load_yaml_rejecting_duplicate_keys(PROD_COMPOSE)["services"]["backend"]["stop_grace_period"]
    seconds = int(re.fullmatch(r"(\d+)s", str(grace)).group(1))
    assert seconds > Settings().SHUTDOWN_DRAIN_SECONDS, "running answers would be killed before they are saved"


def test_backend_defaults_to_production_and_closed_sign_up_even_when_env_omits_them():
    env = _compose()["services"]["backend"]["environment"]
    assert env["ENVIRONMENT"] == "${ENVIRONMENT:-production}"
    assert env["REGISTRATION_ENABLED"] == "${REGISTRATION_ENABLED:-False}"


def test_web_container_drops_every_capability_but_port_binding():
    web = _compose()["services"]["web"]
    assert "no-new-privileges:true" in web["security_opt"]
    assert web["cap_drop"] == ["ALL"] and web["cap_add"] == ["NET_BIND_SERVICE"]
