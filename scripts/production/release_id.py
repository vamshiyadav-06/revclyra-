"""Create a unique production image tag from reviewed, clean Git source.

Even rebuilding the same commit can use a new OS base layer. Never overwrite the
tag of the running image, which must remain available for rollback.
"""
import re
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
    return result.stdout.strip()


def create_release_tag(root: Path) -> str:
    if _git(root, "status", "--porcelain=v1", "--untracked-files=normal"):
        raise ValueError("Deployment refused: review and commit source changes before building a production release.")
    commit = _git(root, "rev-parse", "--verify", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise ValueError("Deployment refused: the source commit could not be verified.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"prod-{commit[:12]}-{stamp}-{secrets.token_hex(4)}"


def main() -> int:
    try:
        print(create_release_tag(Path(__file__).resolve().parents[2]))
        return 0
    except (ValueError, subprocess.CalledProcessError, OSError) as exc:
        # Git output can contain local paths; do not echo it into deployment logs.
        print(str(exc) if isinstance(exc, ValueError) else "Deployment refused: Git source could not be inspected.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
