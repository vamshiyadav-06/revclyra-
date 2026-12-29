"""scripts/production: the .env validator and the structure of the deploy / backup scripts (no Docker needed)."""

import importlib.util
import re
import shutil
import subprocess

import pytest

from backend.app.config import ROOT_DIR
from scripts.production import release_id

SCRIPTS = ROOT_DIR / "scripts" / "production"
_spec = importlib.util.spec_from_file_location("validate_env", SCRIPTS / "validate_env.py")
validate_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(validate_env)


def _good():
    return {
        "ENVIRONMENT": "production",
        "APP_DOMAIN": "assistant.acme.org",
        "ALLOWED_ORIGINS": "https://assistant.acme.org",
        "POSTGRES_PASSWORD": "p" * 24,
        "SAP_BRIM_DB_PASSWORD": "q" * 24,
        "DATABASE_URL": "postgresql://sap_brim_ai:" + "q" * 24 + "@postgres:5432/sap_brim_ai",
        "REDIS_PASSWORD": "r" * 32,
        "JWT_SECRET": "j" * 48,
        "SUPER_ADMIN_EMAIL": "admin@acme.org",
        "SUPER_ADMIN_PASSWORD": "a-private-admin-password",
        "GROQ_API_KEY": "key",
        "WEB_FALLBACK_ENABLED": "False",
    }


def test_a_complete_production_env_passes():
    errors, _ = validate_env.check(_good())
    assert errors == []


@pytest.mark.parametrize("change, expected", [
    ({"POSTGRES_PASSWORD": "change-me-superuser-password"}, "POSTGRES_PASSWORD still holds a template placeholder"),
    ({"SAP_BRIM_DB_PASSWORD": "change-me-app-password"}, "SAP_BRIM_DB_PASSWORD still holds a template placeholder"),
    ({"ENVIRONMENT": "development"}, "ENVIRONMENT must be set to production"),
    ({"ENVIRONMENT": ""}, "ENVIRONMENT must be set to production"),
    ({"APP_DOMAIN": "assistant.example.com", "ALLOWED_ORIGINS": "https://assistant.example.com"}, "APP_DOMAIN still holds"),
    ({"ALLOWED_ORIGINS": "https://other.acme.org"}, "ALLOWED_ORIGINS must be exactly"),
    ({"JWT_SECRET": "short"}, "JWT_SECRET must be at least 32"),
    ({"REDIS_PASSWORD": ""}, "REDIS_PASSWORD is empty"),
    ({"REDIS_PASSWORD": "has/slash:colon"}, "REDIS_PASSWORD may only contain"),
    ({"POSTGRES_PASSWORD": "q" * 24}, "a value is reused"),
    ({"DATABASE_URL": "postgresql://sap_brim_ai:other@postgres:5432/sap_brim_ai"}, "differs from SAP_BRIM_DB_PASSWORD"),
    ({"DATABASE_URL": "postgresql://sap_brim_ai:" + "q" * 24 + "@localhost:5432/x"}, "host must be 'postgres'"),
    ({"GROQ_API_KEY": ""}, "no LLM provider key"),
    ({"COMPOSE_FILE": "docker-compose.nginx.yml"}, "COMPOSE_FILE must be"),
    ({"COMPOSE_FILE": "docker-compose.yml"}, "COMPOSE_FILE must be"),
])
def test_unsafe_env_is_rejected(change, expected):
    errors, _ = validate_env.check({**_good(), **change})
    assert any(expected in error for error in errors), errors


def test_a_loopback_bind_is_normal_behind_a_host_nginx():
    nginx = {"COMPOSE_FILE": "docker-compose.prod.yml:docker-compose.nginx.yml", "WEB_BIND": "127.0.0.1"}
    errors, warnings = validate_env.check({**_good(), **nginx})
    assert errors == [] and not any("WEB_BIND" in w for w in warnings)
    errors, _ = validate_env.check({**_good(), **nginx, "WEB_BIND": "0.0.0.0"})
    assert any("WEB_BIND must be 127.0.0.1" in e for e in errors)  # plain HTTP must never be public


def test_url_encoded_database_password_is_accepted():
    password = "pa:ss/w@rd"
    values = {**_good(), "SAP_BRIM_DB_PASSWORD": password,
              "DATABASE_URL": "postgresql://sap_brim_ai:pa%3Ass%2Fw%40rd@postgres:5432/sap_brim_ai"}
    assert validate_env.check(values)[0] == []


def test_unfilled_template_is_rejected_and_values_are_never_printed(tmp_path, capsys):
    template = ROOT_DIR / ".env.example"
    assert validate_env.main([str(template)]) == 1
    out = capsys.readouterr().out
    assert "ENV CHECK FAILED" in out and "change-me" not in out


def test_open_sign_up_and_closed_bind_only_warn():
    errors, warnings = validate_env.check({**_good(), "REGISTRATION_ENABLED": "True", "WEB_BIND": "127.0.0.1"})
    assert errors == []
    assert any("REGISTRATION_ENABLED" in w for w in warnings) and any("WEB_BIND" in w for w in warnings)


SHELL_SCRIPTS = ["deploy.sh", "backup.sh", "restore-check.sh", "install-backup-cron.sh", "common.sh", "../deploy.sh",
                 "../rollback.sh", "../backup.sh", "../smoke_test.sh", "../preflight.sh"]


def _text(name):
    return (SCRIPTS / name).read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
@pytest.mark.parametrize("name", SHELL_SCRIPTS)
def test_shell_scripts_parse(name):
    # Script text goes in on stdin, so the check does not depend on how this bash maps Windows paths.
    # Execute the same interpreter the availability check finds. On Windows a bare name can select
    # the System32 WSL shim even when a working Git Bash appears first on PATH.
    result = subprocess.run([shutil.which("bash"), "-n"], input=_text(name).encode("utf-8"), capture_output=True)
    assert result.returncode == 0, result.stderr.decode(errors="replace")


def test_there_is_one_deployment_procedure():
    code = [line for line in _text("deploy.sh").splitlines() if line and not line.startswith("#")]
    assert code == ["set -euo pipefail",
                    'exec bash "$(dirname "$0")/../deploy.sh" --no-pull --backup encrypted "$@"']


def test_deploy_validates_preflights_and_backs_up_before_replacing_anything():
    script = _text("../deploy.sh")
    script = script[script.index("main() {"):]
    order = [script.index(marker) for marker in (
        "validate_env.py", '"${COMPOSE[@]}" build', "--expect-production --check-db",
        "bash scripts/backup.sh", "bash scripts/production/backup.sh", "alembic.ini upgrade head",
        '"${COMPOSE[@]}" up -d --no-deps --no-build "${APP_SERVICES[@]}"', "wait_healthy", "wait_smoke", "state publish")]
    assert order == sorted(order)


@pytest.mark.parametrize("name", SHELL_SCRIPTS)
def test_scripts_never_delete_volumes(name):
    script = "\n".join(line for line in _text(name).splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"\bdown\b[^\n]*(\s-v\b|--volumes)", script)
    assert "volume rm" not in script and "docker volume" not in script


def test_backup_verifies_the_dump_and_restore_check_only_drops_its_scratch_database():
    backup = _text("backup.sh")
    # A table of contents ("pg_restore --list") can be read from a cut-off dump: the whole dump must be read.
    assert "pg_restore -f /dev/null" in _text("common.sh")
    assert backup.index('verify_dump "$plain_dump"') < backup.index("openssl enc -aes-256-cbc")
    assert 'verify_dump "$work/sap_brim_ai.dump"' in _text("../backup.sh")
    assert "BACKUP_ENCRYPTION_KEY_FILE" in backup and "generated-files" in backup
    assert "tar -tzf" in backup
    restore = _text("restore-check.sh")
    assert "openssl enc -d -aes-256-cbc" in restore
    assert "documents-$stamp.tgz.enc" in restore and "generated-files-$stamp.tgz.enc" in restore
    assert 'scratch="restore_check_' in restore
    assert [m for m in re.findall(r"dropdb[^\n]*", restore) if "$scratch" not in m] == []
    assert restore.index('backup_manifest.py verify') < restore.index('openssl enc -d')
    assert 'backup_manifest.py sign' in backup
    assert '"$generated" "$manifest"' in backup


def test_restore_rehearsals_create_pgvector_as_superuser_before_restoring_as_the_app_role():
    # Gate drill 2026-12-10: pg_restore --role=sap_brim_ai failed on "CREATE EXTENSION vector" (superuser only),
    # so every rehearsal into a fresh scratch database failed. The extension must exist first.
    for text in (_text("restore-check.sh"), (ROOT_DIR / "scripts/staging/test-recovery.sh").read_text(encoding="utf-8")):
        create = text.index("CREATE EXTENSION IF NOT EXISTS vector")
        assert create < text.index("--role=sap_brim_ai")
        line = text[text.rfind("\n", 0, create):text.index("\n", create)]
        assert "POSTGRES_USER" in line and "ON_ERROR_STOP=1" in line


@pytest.mark.skipif(shutil.which('bash') is None, reason='bash not available')
def test_staging_recovery_compares_non_hexadecimal_migration_revisions():
    text = (ROOT_DIR / 'scripts/staging/test-recovery.sh').read_text(encoding='utf-8')
    result = subprocess.run([shutil.which('bash'), '-n'], input=text.encode(), capture_output=True)
    assert result.returncode == 0
    # Execute the actual comparison expression for present-day migration IDs.
    statement = next(line.strip() for line in text.splitlines() if 'test "$source_revision"' in line)
    import os
    environment = {**os.environ, 'source_revision': '0025_user_mfa', 'restored_revision': '0025_user_mfa'}
    assert subprocess.run([shutil.which('bash'), '-c', statement], env=environment).returncode == 0
    environment['restored_revision'] = '0024_document_source_path_unique'
    assert subprocess.run([shutil.which('bash'), '-c', statement], env=environment).returncode != 0


def test_staging_deploy_still_demands_its_locked_down_settings():
    script = (ROOT_DIR / "scripts" / "staging" / "deploy.sh").read_text(encoding="utf-8")
    for expected in ("'COMPOSE_PROJECT_NAME': 'sap_brim_staging'", "'REGISTRATION_ENABLED': 'False'",
                     "'ACCESS_MODE': 'basic_auth'", "'WEB_BIND': '127.0.0.1'"):
        assert expected in script


def test_rebuilding_the_same_clean_commit_keeps_distinct_rollback_tags(monkeypatch, tmp_path):
    calls = []

    def git(root, *args):
        calls.append(args)
        return "" if args[0] == "status" else "a" * 40

    monkeypatch.setattr(release_id, "_git", git)
    first, second = release_id.create_release_tag(tmp_path), release_id.create_release_tag(tmp_path)
    assert first != second
    assert re.fullmatch(r"prod-a{12}-\d{8}T\d{6}Z-[0-9a-f]{8}", first)
    assert all("--untracked-files=normal" in args for args in calls if args[0] == "status")


@pytest.mark.parametrize("status", [" M backend/app/main.py", "?? backend/app/new_service.py"])
def test_dirty_or_untracked_source_is_refused_before_image_build(monkeypatch, tmp_path, status):
    monkeypatch.setattr(release_id, "_git", lambda *args: status)
    with pytest.raises(ValueError, match="review and commit"):
        release_id.create_release_tag(tmp_path)


def test_production_deploy_uses_a_lock_before_building_or_replacing_images():
    script = _text("../deploy.sh")
    assert script.index("flock -n 9") < script.index("python3 scripts/production/release_id.py") < script.index('"${COMPOSE[@]}" build')


def test_application_rollback_does_not_replace_database_or_redis():
    script = _text("../rollback.sh")
    assert re.findall(r"\bup -d[^\n|]*", script) == ['up -d --no-deps --no-build "${services[@]}" ']
    assert re.findall(r"services=\(([^\n]*)\)", script) == ['"${APP_SERVICES[@]}"', 'egress-proxy "${services[@]}"']
    assert "APP_SERVICES=(backend ingest-worker web)" in _text("common.sh")


def test_nothing_downgrades_or_restores_a_database_automatically():
    for name in ("common.sh", "../deploy.sh", "../rollback.sh"):
        code = "\n".join(line for line in _text(name).splitlines() if not line.lstrip().startswith("#"))
        assert not re.search(r"alembic[^\n]*downgrade|pg_restore (?!-f /dev/null)|dropdb|DROP |ALTER ", code), name


def test_application_deploy_preserves_existing_stateful_containers_before_backup():
    commands = [line.strip() for line in _text('../deploy.sh').splitlines()
                if line.strip().startswith('"${COMPOSE[@]}" up ')]
    assert commands == [
        '"${COMPOSE[@]}" up -d --no-recreate postgres redis',
        # Stateless outbound proxy; replacing it never touches data.
        '"${COMPOSE[@]}" up -d --no-deps --no-build egress-proxy',
        '"${COMPOSE[@]}" up -d --no-deps --no-build "${APP_SERVICES[@]}"',
    ]
