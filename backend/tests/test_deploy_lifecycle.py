"""scripts/deploy.sh, scripts/rollback.sh and the backup scripts, run for real in a throwaway repository against a fake
`docker` and `curl`: exit status, release records, and what is (not) started after every kind of failure."""
import json
import os
import shutil
import signal
import subprocess
import sys
import time

import pytest

from backend.app.config import ROOT_DIR

sys.path.insert(0, str(ROOT_DIR / "scripts" / "production"))
import release_state  # noqa: E402

needs_linux = pytest.mark.skipif(
    sys.platform != "linux" or not all(shutil.which(t) for t in ("bash", "git", "flock", "openssl")),
    reason="the deployment scripts need Linux with bash, git, flock and openssl")

# State of the pretended server, in $FAKE: schema, running (release tag), images/<tag> (schema head + behaviour), calls.
FAKE_DOCKER = r'''#!/usr/bin/env bash
echo "$*" >> "$FAKE/calls"
behaviour() { sed -n 2p "$FAKE/images/$1" 2>/dev/null; }
case "$1" in
  image) tag="${!#}"; tag="${tag##*:}"; [[ -f "$FAKE/images/$tag" ]] && cat "$FAKE/id-$tag" 2>/dev/null || { [[ -f "$FAKE/images/$tag" ]] && echo "sha256:$tag"; }; exit ;;
  run) for a in "$@"; do [[ "$a" == sap-brim-backend:* ]] && echo "$(sed -n 1p "$FAKE/images/${a##*:}") (head)"; done; exit 0 ;;
esac
shift
while [[ "$1" == -* ]]; do shift 2; done
command="$1"; shift
running="$(cat "$FAKE/running" 2>/dev/null)"
case "$command $*" in
  build*) [[ "$(cat BEHAVIOUR)" == hang ]] && { touch "$FAKE/hanging"; sleep 60; }
          [[ "$(cat BEHAVIOUR)" == build ]] && exit 17
          cat SCHEMA BEHAVIOUR > "$FAKE/images/$IMAGE_TAG" ;;
  up*backend*) echo "$IMAGE_TAG" > "$FAKE/running" ;;
  "ps --format {{.Health}}"*) printf 'healthy\nhealthy\nhealthy\n' ;;
  "ps --format {{.Service}}"*) health=healthy; [[ "$(behaviour "$running")" == unhealthy || -f "$FAKE/all-unhealthy" ]] && health=unhealthy
          for s in backend ingest-worker web; do echo "$s sap-brim-x:$running $health"; done ;;
  "ps --status running --services"*) echo postgres; [[ -z "$running" ]] || echo backend ;;
  "ps --status running --format"*) [[ -z "$running" ]] || echo "sap-brim-backend:$running" ;;
  run*preflight*) [[ "$(cat BEHAVIOUR)" != preflight ]] ;;
  run*alembic*) [[ "$(cat BEHAVIOUR)" != migrate ]] && cat SCHEMA > "$FAKE/schema" ;;
  exec*pg_dump*) case "$(cat BEHAVIOUR)" in backup-empty) ;; backup-cut) echo "half a du" ;; backup-exit) echo DUMP; exit 1 ;; *) echo DUMP ;; esac ;;
  exec*"pg_restore --list"*) exit 0 ;;
  exec*pg_restore*) grep -qx DUMP ;;
  exec*to_regclass*) if [[ -s "$FAKE/schema" ]]; then echo "true 40"; else echo "false 0"; fi ;;
  exec*string_agg*) cat "$FAKE/schema" ;;
  *generated_files*) tar -czf - -T /dev/null ;;
esac
'''
FAKE_CURL = r'''#!/usr/bin/env bash
url="${!#}"; body=/dev/null
while (( $# )); do [[ "$1" == -o ]] && body="$2"; shift; done
running="$(cat "$FAKE/running")"
[[ "$(sed -n 2p "$FAKE/images/$running")" == smoke ]] && { printf 502; exit; }
case "$url" in
  */health) echo '{"status":"healthy"}' > "$body"; printf 200 ;;
  http://*) printf '308 https://app.test/' ;;
  */login) echo '<div id="root">' > "$body"; printf 200 ;;
  */api/auth/me) printf 401 ;;
esac
'''
ENV = """ENVIRONMENT=production
APP_DOMAIN=app.test
ALLOWED_ORIGINS=https://app.test
POSTGRES_PASSWORD=synthetic-superuser-pass
SAP_BRIM_DB_PASSWORD=synthetic-app-pass
DATABASE_URL=postgresql://sap_brim_ai:synthetic-app-pass@postgres:5432/sap_brim_ai
REDIS_PASSWORD=synthetic-redis-pass
JWT_SECRET=synthetic-jwt-secret-0123456789abcdef
SUPER_ADMIN_EMAIL=admin@app.test
SUPER_ADMIN_PASSWORD=synthetic-admin-pass
GROQ_API_KEY=synthetic-provider-key
"""
SECRETS = [line.split("=", 1)[1] for line in ENV.splitlines() if "PASSWORD" in line or "SECRET" in line or "KEY" in line]


class Server:
    def __init__(self, root):
        self.repo, self.fake, self.backups = root / "app", root / "fake", root / "backups"
        shutil.copytree(ROOT_DIR / "scripts", self.repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        (self.fake / "images").mkdir(parents=True)
        (self.fake / "bin").mkdir()
        for name, text in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL)):
            (self.fake / "bin" / name).write_text(text)
            (self.fake / "bin" / name).chmod(0o755)
        (self.repo / "docker-compose.prod.yml").write_text("services: {}\n")
        (self.repo / ".gitignore").write_text(".env\n.deploy/\n__pycache__/\n")
        (self.repo / ".env").write_text(ENV)
        (self.repo / ".env").chmod(0o600)
        self.environment = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("SMOKE_", "BACKUP_", "DEPLOY_", "APP_", "IMAGE_"))},
            "PATH": f"{self.fake / 'bin'}:{os.environ['PATH']}", "FAKE": str(self.fake), "BACKUP_DIR": str(self.backups),
            "DEPLOY_HEALTH_TIMEOUT": "0", "DEPLOY_SMOKE_ATTEMPTS": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.test", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.test"}
        self.git("init", "-q")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.environment, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, schema="rev_1", behaviour="good"):
        (self.repo / "SCHEMA").write_text(schema + "\n")
        (self.repo / "BEHAVIOUR").write_text(behaviour + "\n")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "release")
        return self.git("rev-parse", "HEAD")

    def run(self, script, *args, **environment):
        result = subprocess.run(["bash", f"scripts/{script}", *args], cwd=self.repo, capture_output=True, text=True,
                                env={**self.environment, **environment}, timeout=60)
        result.log = result.stdout + result.stderr
        assert not [s for s in SECRETS if s in result.log], "a secret reached the log"
        return result

    def deploy(self, *args, **environment):
        return self.run("deploy.sh", *(args or ("--no-pull",)), **environment)

    def _read(self, path):
        return path.read_text().strip() if path.is_file() else ""

    running = property(lambda self: self._read(self.fake / "running"))
    schema = property(lambda self: self._read(self.fake / "schema"))
    current = property(lambda self: self._read(self.repo / ".deploy" / "production-image-tag"))
    calls = property(lambda self: self._read(self.fake / "calls"))

    @property
    def last(self):
        return release_state.State(self.repo / ".deploy").records()[-1]


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


@pytest.fixture
def deployed(server):
    server.commit()
    result = server.deploy()
    assert result.returncode == 0, result.log
    (server.fake / "calls").unlink()
    return server


@needs_linux
def test_a_first_deployment_is_recorded_with_its_commit_images_schema_and_backup(server):
    commit = server.commit()
    result = server.deploy()
    assert result.returncode == 0, result.log
    record = server.last
    assert server.current == server.running == record["release"]
    assert record["status"] == "succeeded" and record["commit"] == commit and record["previous_release"] == ""
    assert (record["schema_before"], record["schema_after"]) == ("empty", "rev_1")
    assert record["image_backend"] == f"sha256:{record['release']}"
    backup = server.backups / os.path.basename(record["backup"])
    assert (backup / "before_release.txt").read_text().strip() == record["release"]
    assert backup.stat().st_mode & 0o777 == 0o700
    assert {p.stat().st_mode & 0o777 for p in backup.iterdir()} == {0o600}
    assert (server.repo / ".deploy" / "production-image-tag").stat().st_mode & 0o777 == 0o600


@needs_linux
def test_an_update_and_a_repeated_deployment_keep_the_previous_release_identifiable(deployed):
    first = deployed.current
    for _ in range(2):  # the same commit twice: a new tag each time, never overwriting an image
        before = deployed.current
        assert deployed.deploy().returncode == 0
        assert deployed.last["previous_release"] == before != deployed.current
    second_to_last = deployed.last["previous_release"]
    result = deployed.run("rollback.sh")
    assert result.returncode == 0, result.log
    assert deployed.running == deployed.current == second_to_last != first


@needs_linux
@pytest.mark.parametrize("behaviour", ["build", "preflight", "backup-exit", "backup-empty", "backup-cut", "migrate"])
def test_a_failure_before_the_start_leaves_the_running_release_and_database_alone(deployed, behaviour):
    before = deployed.current
    deployed.commit(schema="rev_2", behaviour=behaviour)
    result = deployed.deploy()
    assert result.returncode == 1, result.log
    assert deployed.current == deployed.running == before and deployed.schema == "rev_1"
    record = deployed.last
    assert record["status"] == "failed" and record["rollback"] == "not_needed"
    assert record["failed_step"] == behaviour.split("-")[0] and record["previous_release"] == before
    assert ("upgrade head" in deployed.calls) == (behaviour == "migrate")
    assert not list(deployed.backups.glob("*.partial"))


@needs_linux
@pytest.mark.parametrize("behaviour, step", [("unhealthy", "health"), ("smoke", "smoke")])
def test_a_bad_release_without_a_migration_is_rolled_back_and_still_fails(deployed, behaviour, step):
    before = deployed.current
    deployed.commit(behaviour=behaviour)
    result = deployed.deploy()
    assert result.returncode == 20, result.log
    assert deployed.running == deployed.current == before
    record = deployed.last
    assert (record["status"], record["failed_step"], record["rollback"]) == ("failed", step, "restored")
    assert f"-f .deploy/releases/{before}.compose.yml up" in deployed.calls  # its own Compose file


@needs_linux
def test_every_step_uses_the_host_nginx_overlay_when_env_selects_it(server):
    (server.repo / "docker-compose.nginx.yml").write_text("services: {}\n")
    with (server.repo / ".env").open("a") as env:
        env.write("COMPOSE_FILE=docker-compose.prod.yml:docker-compose.nginx.yml\n")
    server.commit()
    assert server.deploy().returncode == 0
    before = server.current
    server.commit(behaviour="unhealthy")
    result = server.deploy()
    assert result.returncode == 20 and server.running == before, result.log  # rolled back
    calls = [call for call in server.calls.splitlines() if call.startswith("compose ")]
    assert any(f"-f .deploy/releases/{before}.compose.yml -f .deploy/releases/{before}.nginx.yml up" in c for c in calls)
    assert all(".nginx.yml" in call or "docker-compose.nginx.yml" in call for call in calls)


@needs_linux
@pytest.mark.parametrize("behaviour", ["unhealthy", "smoke"])
def test_a_bad_release_with_a_migration_is_not_rolled_back(deployed, behaviour):
    before, state_backup = deployed.current, deployed.last["backup"]
    time.sleep(1)  # backup folders are named by the second
    deployed.commit(schema="rev_2", behaviour=behaviour)
    result = deployed.deploy()
    assert result.returncode == 21, result.log
    record = deployed.last
    assert deployed.running == record["release"] != before  # the old image was never started on the new schema
    assert deployed.current == before and deployed.schema == "rev_2"
    assert (record["rollback"], record["schema_before"], record["schema_after"]) == ("refused", "rev_1", "rev_2")
    assert f"  {record['backup']}  " in result.log and f"<== fits {before}" in result.log
    assert state_backup not in result.log and "EVERY WRITE SINCE THAT BACKUP IS LOST" in result.log
    assert "downgrade" not in deployed.calls and "pg_restore -U" not in deployed.calls
    refused = deployed.run("rollback.sh", "--to", before)
    assert refused.returncode == 21 and deployed.running == record["release"]


@needs_linux
def test_a_failed_rollback_and_a_failed_first_deployment_have_their_own_exit_status(deployed, tmp_path):
    deployed.commit()
    (deployed.fake / "all-unhealthy").touch()
    before = deployed.current
    result = deployed.deploy()
    assert result.returncode == 22 and deployed.last["rollback"] == "failed" and deployed.current == before, result.log

    fresh = Server(tmp_path / "fresh")
    fresh.commit(behaviour="unhealthy")
    result = fresh.deploy()
    assert result.returncode == 21 and fresh.current == "" and "no earlier release" in result.log


@needs_linux
def test_rollback_refuses_a_tag_that_was_overwritten(deployed):
    (deployed.fake / f"id-{deployed.current}").write_text("sha256:another-image\n")
    result = deployed.run("rollback.sh", "--to", deployed.current)
    assert result.returncode == 21 and "overwritten" in result.log


@needs_linux
def test_deployments_and_rollbacks_cannot_overlap(deployed):
    before = deployed.current
    lock = deployed.repo / ".deploy" / "production-deploy.lock"
    with subprocess.Popen(["flock", str(lock), "sh", "-c", "echo held; read _"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as holder:
        holder.stdout.readline()
        assert deployed.deploy().returncode == 75
        assert deployed.run("rollback.sh").returncode == 75
        assert deployed.run("production/deploy.sh").returncode == 75
        holder.communicate(b"\n")
    assert deployed.current == before and "up" not in deployed.calls.split()


@needs_linux
@pytest.mark.parametrize("how, status", [(signal.SIGTERM, "interrupted"), (signal.SIGKILL, "in_progress")])
def test_an_interrupted_deployment_is_recorded_and_the_next_one_works(deployed, how, status):
    before = deployed.current
    deployed.commit(behaviour="hang")
    process = subprocess.Popen(["bash", "scripts/deploy.sh", "--no-pull"], cwd=deployed.repo, env=deployed.environment,
                               start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while not (deployed.fake / "hanging").exists():
        assert process.poll() is None
        time.sleep(0.05)
    os.killpg(process.pid, how)
    code = process.wait(timeout=30)
    interrupted = deployed.last
    assert interrupted["status"] == status and deployed.current == deployed.running == before
    if how == signal.SIGTERM:
        assert code == 1 and interrupted["failed_step"] == "build"

    deployed.commit()
    result = deployed.deploy()
    assert result.returncode == 0, result.log
    assert release_state.State(deployed.repo / ".deploy").load(interrupted["release"])["status"] == "interrupted"
    assert ("was interrupted at step 'build'" in result.log) == (how == signal.SIGKILL)


@needs_linux
def test_an_exact_commit_is_deployed_with_its_own_scripts(deployed, tmp_path):
    old = deployed.git("rev-parse", "HEAD")
    script = deployed.repo / "scripts" / "deploy.sh"
    script.write_text(script.read_text().replace("Deploying commit $head.", "Deploying commit $head with new scripts."))
    new = deployed.commit()
    deployed.git("clone", "-q", "--bare", ".", str(tmp_path / "origin.git"))
    deployed.git("remote", "add", "origin", str(tmp_path / "origin.git"))
    deployed.git("checkout", "-q", "--detach", old)
    result = deployed.deploy("--commit", new)
    assert result.returncode == 0 and f"Deploying commit {new} with new scripts." in result.log, result.log
    assert deployed.last["commit"] == new
    assert deployed.deploy("--commit", new[:12]).returncode == 64
    assert deployed.deploy("--commit", "0" * 40).returncode == 1
    assert deployed.deploy("--backup", "none").returncode == 64


@needs_linux
def test_the_encrypted_deployment_backs_up_even_when_the_backend_is_down(deployed, tmp_path):
    key = tmp_path / "backup.key"
    key.write_text("synthetic-backup-key-0123456789abcdef")
    down = deployed.current
    (deployed.fake / "running").unlink()  # crashed release: the old script called this a first deployment
    result = deployed.run("production/deploy.sh", BACKUP_ENCRYPTION_KEY_FILE=str(key))
    assert result.returncode == 0, result.log
    manifest = deployed.last["backup"]
    details = json.loads(open(manifest, encoding="utf-8").read())["payload"]["details"]
    assert details["schema_revision"] == "rev_1" and details["release"] == down
    assert details["before_release"] == deployed.current
    assert {p.stat().st_mode & 0o777 for p in deployed.backups.glob("*.enc")} == {0o600}
    assert deployed.run("production/deploy.sh").returncode == 1  # no key: no backup, so no deployment


@needs_linux
def test_two_backups_at_the_same_moment_are_both_kept(deployed):
    clock = deployed.fake / "bin" / "date"  # a clock that stands still
    clock.write_text(f'#!/bin/sh\nexec {shutil.which("date")} -d "2026-01-01 00:00:00" "$@"\n')
    clock.chmod(0o755)
    before = len(list(deployed.backups.iterdir()))
    for _ in range(2):
        result = deployed.run("backup.sh")
        assert result.returncode == 0, result.log
    folders = list(deployed.backups.iterdir())
    assert len(folders) == before + 2 and all((folder / "SHA256SUMS").is_file() for folder in folders)
    assert all(release_state.PLAIN_SET.fullmatch(folder.name) for folder in folders)  # retention still finds them


# --- records and retention (every platform)

def _aged(path, days):
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))


def _plain(folder, name, days, complete=True):
    (folder / name).mkdir()
    if complete:
        (folder / name / "SHA256SUMS").write_text("x")
    _aged(folder / name, days)


def test_a_failed_write_keeps_the_previous_release_pointer(tmp_path, monkeypatch):
    state = release_state.State(tmp_path)
    state.publish("prod-1")

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(release_state.os, "replace", fail)
    with pytest.raises(OSError):
        state.publish("prod-2")
    assert state.current() == "prod-1" and [p.name for p in tmp_path.iterdir()] == ["production-image-tag"]
    with pytest.raises(ValueError):
        state.publish("../escape")


def test_retention_keeps_the_newest_complete_backup_however_old_it_is(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    _plain(folder, "minimal-20260101T000000Z", 90)
    _plain(folder, "minimal-20260201T000000Z", 60)
    _plain(folder, "minimal-20260301T000000Z", 30, complete=False)
    for stamp, days in (("2026-01-01-000000", 90), ("2026-02-01-000000", 60)):
        for name in (f"sap_brim_ai-{stamp}.dump.enc", f"documents-{stamp}.tgz.enc", f"generated-files-{stamp}.tgz.enc",
                     f"backup-{stamp}.manifest.json"):
            (folder / name).write_text("x")
            _aged(folder / name, days)
    (folder / "sap_brim_ai-2026-03-01-000000.dump.enc").write_text("no manifest: never completed")
    _aged(folder / "sap_brim_ai-2026-03-01-000000.dump.enc", 30)
    (folder / "someone-elses-file").write_text("x")
    _aged(folder / "someone-elses-file", 400)
    release_state.expire_backups(release_state.State(tmp_path), folder, 14)
    assert sorted(p.name for p in folder.iterdir()) == [
        "backup-2026-02-01-000000.manifest.json", "documents-2026-02-01-000000.tgz.enc",
        "generated-files-2026-02-01-000000.tgz.enc", "minimal-20260201T000000Z",
        "sap_brim_ai-2026-02-01-000000.dump.enc", "someone-elses-file"]


def test_retention_keeps_the_backups_that_an_unresolved_deployment_refers_to(tmp_path):
    folder, state = tmp_path / "backups", release_state.State(tmp_path)
    folder.mkdir()
    for day in (1, 2, 3, 4):
        _plain(folder, f"minimal-2026010{day}T000000Z", 60 - day)
    for number, status in ((1, "succeeded"), (2, "succeeded"), (3, "failed")):
        state.save({"release": f"prod-{number}", "status": status, "started_at": f"2026-01-0{number}",
                    "backup": f"/elsewhere/minimal-2026010{number}T000000Z"})
    state.publish("prod-2")
    assert release_state.expire_backups(state, folder, 14) == ["minimal-20260101T000000Z"]


def test_recovery_advice_marks_the_newest_backup_that_fits_the_last_good_release(tmp_path):
    state = release_state.State(tmp_path)
    for number, before, after in ((1, "empty", "rev_1"), (2, "rev_1", "rev_1"), (3, "rev_1", "rev_2"), (4, "rev_2", "rev_3")):
        state.save({"release": f"prod-{number}", "started_at": str(number), "backup": f"b{number}",
                    "schema_before": before, "schema_after": after})
    state.publish("prod-1")
    # Never b1: the empty database from before prod-1 was installed.
    assert [(r["backup"], fits) for r, fits in state.recovery_choices()] == [("b2", False), ("b3", True), ("b4", False)]


def test_scripts_that_are_run_directly_are_executable_in_git():
    listed = subprocess.run(["git", "ls-files", "-s", "scripts"], cwd=ROOT_DIR, capture_output=True, text=True)
    if listed.returncode or not listed.stdout:
        pytest.skip("not a Git checkout")
    modes = {line.split("\t")[1]: line.split()[0] for line in listed.stdout.splitlines()}
    sourced = {"scripts/production/common.sh"}
    assert [n for n, mode in modes.items() if n.endswith(".sh") and n not in sourced and mode != "100755"] == []
