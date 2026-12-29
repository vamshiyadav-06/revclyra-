"""Release records of scripts/deploy.sh and scripts/rollback.sh, and backup retention (stdlib only).

.deploy/production-image-tag     the last release that passed every check; only ever replaced atomically
.deploy/releases/<tag>.json      one record per deployment attempt: commit, images, schema revisions, backup, outcome

Records hold no secrets. The callers hold the deployment lock (begin/set/finish) or the backup lock (expire-backups).
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")  # Docker's tag grammar, so also a safe file name
CURRENT = "production-image-tag"
PLAIN_SET = re.compile(r"minimal-[0-9TZ]+")
ENCRYPTED_FILE = re.compile(r"(?:sap_brim_ai-(.+)\.dump\.enc|documents-(.+)\.tgz\.enc|generated-files-(.+)\.tgz\.enc"
                            r"|backup-(.+)\.manifest\.json)(?:\.partial)?")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # records are ordered by it


def write_atomic(path, text):
    """Readers see the old or the new content, never a partial file, also after a crash or power loss."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # created 0600
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    if os.name == "posix":
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


class State:
    def __init__(self, root):
        self.root = Path(root)
        self.releases = self.root / "releases"

    def current(self):
        path = self.root / CURRENT
        return path.read_text(encoding="utf-8").strip() if path.is_file() else ""

    def _path(self, release):
        if not TAG.fullmatch(release):
            raise ValueError("Invalid release tag.")
        return self.releases / f"{release}.json"

    def load(self, release):
        path = self._path(release)
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def save(self, record):
        self.releases.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_atomic(self._path(record["release"]), json.dumps(record, indent=2, sort_keys=True) + "\n")

    def records(self):
        found = [json.loads(p.read_text(encoding="utf-8")) for p in self.releases.glob("*.json")]
        return sorted(found, key=lambda r: (r.get("started_at", ""), r["release"]))

    def begin(self, release, commit):
        """Start a record. An attempt still "in_progress" was killed: the lock proves that it no longer runs."""
        interrupted = []
        for record in self.records():
            if record.get("status") != "in_progress":
                continue
            # Killed between publishing the tag and closing the record: that release had passed every check.
            record["status"] = "succeeded" if record["release"] == self.current() else "interrupted"
            record["finished_at"] = _now()
            self.save(record)
            if record["status"] == "interrupted":
                interrupted.append(record)
        self.save({"release": release, "commit": commit, "status": "in_progress", "step": "build",
                   "started_at": _now(), "previous_release": self.current()})
        return interrupted

    def update(self, release, values):
        record = self.load(release)
        if not record:
            raise ValueError("Unknown release.")
        record.update(values)
        self.save(record)

    def publish(self, release):
        """The one write that makes a release the current one."""
        self._path(release)
        write_atomic(self.root / CURRENT, release + "\n")

    def unresolved_backups(self):
        """Records whose backup must not expire: the current release and every later attempt."""
        records, current = self.records(), self.current()
        start = next((i for i, r in enumerate(records) if r["release"] == current), 0)
        return [r for r in records[start:] if r.get("backup")]

    def recovery_choices(self):
        """(record, fits) for the backups of the attempts after the current release, oldest first. Only the newest one
        with the schema of the current release fits it. The backup made before the current release was installed is
        left out: it lacks everything that was written while that release was running."""
        current = self.current()
        later = [r for r in self.unresolved_backups() if r["release"] != current]
        schema = self.load(current).get("schema_after") if current else None
        fitting = [r for r in later if schema and r.get("schema_before") == schema]
        return [(record, bool(fitting) and record is fitting[-1]) for record in later]


def _backup_sets(folder):
    """{set name: (paths, complete)}. A set is complete only when its last-written file exists: the backup scripts
    create SHA256SUMS or the manifest after every check has passed."""
    sets = {}
    for path in folder.iterdir():
        if path.is_dir() and not path.is_symlink() and PLAIN_SET.fullmatch(path.name):
            sets[path.name] = ([path], (path / "SHA256SUMS").is_file())
            continue
        match = ENCRYPTED_FILE.fullmatch(path.name)
        if match and path.is_file():
            stamp = next(group for group in match.groups() if group)
            paths, complete = sets.get(f"backup-{stamp}", ([], False))
            sets[f"backup-{stamp}"] = (paths + [path], complete or path.name.endswith(".manifest.json"))
    return sets


def expire_backups(state, folder, keep_days):
    """Remove expired sets of the backup scripts, whole sets only. Kept whatever their age: the newest complete set of
    each kind and every set a release record since the current release refers to."""
    folder = Path(folder)
    protected = {Path(record["backup"]).name for record in state.unresolved_backups()}
    protected |= {name.removesuffix(".manifest.json") for name in protected}
    sets = _backup_sets(folder)
    age = {name: max(p.stat().st_mtime for p in paths) for name, (paths, _) in sets.items()}
    for prefix in ("minimal-", "backup-"):
        complete = [name for name, (_, ok) in sets.items() if ok and name.startswith(prefix)]
        if complete:
            protected.add(max(complete, key=lambda name: (age[name], name)))
    limit = time.time() - keep_days * 86400
    removed = []
    for name, (paths, _) in sorted(sets.items()):
        if name in protected or age[name] >= limit:
            continue
        for path in paths:
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        removed.append(name)
    return removed


def _pairs(values):
    pairs = dict(value.split("=", 1) for value in values)
    return {key: {"true": True, "false": False}.get(value, value) for key, value in pairs.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", default=".deploy")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("begin")
    command.add_argument("release")
    command.add_argument("commit")
    for name in ("set", "finish"):
        command = commands.add_parser(name)
        command.add_argument("release")
        command.add_argument("values", nargs="*", metavar="key=value")
    command = commands.add_parser("get")
    command.add_argument("release")
    command.add_argument("key")
    commands.add_parser("publish").add_argument("release")
    commands.add_parser("recovery-backups")
    command = commands.add_parser("expire-backups")
    command.add_argument("folder")
    command.add_argument("keep_days", type=int)
    args = parser.parse_args()
    state = State(args.dir)
    try:
        if args.command == "begin":
            for record in state.begin(args.release, args.commit):
                print(f"WARN: deployment {record['release']} was interrupted at step '{record.get('step')}' "
                      f"(schema before: {record.get('schema_before', 'not recorded')}, backup: {record.get('backup', 'none')}).")
        elif args.command in ("set", "finish"):
            values = _pairs(args.values)
            if args.command == "finish":
                values["finished_at"] = _now()
            state.update(args.release, values)
        elif args.command == "get":
            print(state.load(args.release).get(args.key, ""))
        elif args.command == "publish":
            state.publish(args.release)
        elif args.command == "recovery-backups":
            for record, fits in state.recovery_choices():
                print(f"  {record['backup']}  (started {record.get('backup_at', 'unknown')}, "
                      f"schema {record.get('schema_before', 'unknown')})" + (f"  <== fits {state.current()}" if fits else ""))
        elif args.keep_days < 1:
            raise ValueError("Retention must be at least one day.")
        else:
            for name in expire_backups(state, args.folder, args.keep_days):
                print(f"Expired backup removed: {name}")
    except (OSError, ValueError, KeyError) as exc:
        print(f"Release state error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
