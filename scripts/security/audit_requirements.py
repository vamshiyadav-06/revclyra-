"""Create advisory-lookup input from the production lock without resolving/installing, and run pip-audit on it.

PyPI advisories use upstream release versions. The only local builds in the lock
are mapped explicitly back to their upstream release, so they are audited against
every upstream advisory: the official torch +cpu wheel, and the vendored Pillow
build carrying the unreleased upstream fix for CVE-2026-137940 (backend/vendor/pillow/).
A backported fix is NOT hidden by this mapping: the audit keeps reporting upstream
advisories for the base release. Unknown local builds fail rather than silently
escaping the audit.

Every pin keeps its hashes, so pip-audit treats the file as fully pre-resolved
(`--disable-pip` without `--no-deps`) and fails on any pin without a hash.
The installation lock is unchanged.

`--run-pip-audit` runs pip-audit in strict mode. The only advisory it may ignore is one listed in
PATCHED_BUILD_EXCEPTIONS, and only while the lock pins that exact patched build with that exact wheel
hash, the vendored wheel file has that hash, and the review date has not passed. Otherwise it fails.
"""
import argparse
import datetime
import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*)==([^\s;\\]+)\s*\\?")
_HASH = re.compile(r"--hash=(sha256:[0-9a-f]{64})\s*\\?")
# package -> the only local version label accepted for it (mapped to the upstream release it is built from).
LOCAL_BUILDS = {"torch": "+cpu", "pillow": "+revclyra.1"}
# Owner-approved (ACCEPTED_RISKS.md, DEP-PIL-01): the vendored build contains upstream fix f1d7ae1 for this one
# advisory; pip-audit cannot see a backport because it compares versions. Remove when Pillow releases the fix.
PATCHED_BUILD_EXCEPTIONS = {
    "pillow": {
        "version": "13.0.0+revclyra.1",
        "sha256": "9a5e1636cfff5fa21b0e103211239a8e9ac6a266cc882f0ae450d21be52e1603",
        "wheel": "backend/vendor/wheels/pillow-13.0.0+revclyra.1-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl",
        "advisory": "GHSA-rr9w-vmjp-9cg9",  # CVE-2026-137940
        "review_by": datetime.date(2027, 3, 31),
    },
}


def _lock_pins(text: str) -> dict[str, tuple[str, list[str]]]:
    """name -> (version exactly as locked, sha256 hashes); rejects anything that is not a hashed exact pin."""
    pins: dict[str, tuple[str, list[str]]] = {}
    current = None
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        hashed = _HASH.fullmatch(line)
        if hashed:
            if current is None:
                raise ValueError(f"Hash without a package pin at line {number}.")
            pins[current][1].append(hashed.group(1))
            continue
        match = _PIN.fullmatch(line)
        if match is None:
            raise ValueError(f"Unsupported production lock entry at line {number}; exact pins are required.")
        name, version = match.groups()
        name = re.sub(r"[-_.]+", "-", name).lower()
        if "+" in version:
            label = LOCAL_BUILDS.get(name)
            if label is None or not version.endswith(label) or version.count("+") != 1:
                raise ValueError(f"Unsupported local build at line {number}; an explicit advisory mapping is required.")
        if name in pins:
            raise ValueError(f"Duplicate production lock package at line {number}.")
        pins[name] = (version, [])
        current = name
    if not pins:
        raise ValueError("Production dependency lock is empty.")
    unhashed = [name for name, (_, hashes) in pins.items() if not hashes]
    if unhashed:
        raise ValueError(f"Every pin needs a hash; missing for: {', '.join(unhashed)}.")
    return pins


def advisory_requirements(text: str) -> str:
    pins = _lock_pins(text)
    header = ("# Advisory lookup only; NEVER install this derived file. Local builds map to their upstream release: "
              + ", ".join(f"{name} {label}" for name, label in LOCAL_BUILDS.items()) + ".\n")
    return header + "".join(f"{name}=={version.split('+')[0]} " + " ".join(f"--hash={h}" for h in hashes) + "\n"
                            for name, (version, hashes) in pins.items())


def accepted_advisories(text: str, root: Path = ROOT, today: datetime.date | None = None) -> list[str]:
    """Advisory IDs pip-audit may ignore for this lock. Raises if a patched build is locked but unverifiable."""
    today = today or datetime.date.today()
    pins = _lock_pins(text)
    accepted = []
    for name, rule in PATCHED_BUILD_EXCEPTIONS.items():
        version, hashes = pins.get(name, (None, []))
        if version != rule["version"]:
            continue  # the patched build is not locked, so its exception does not apply
        if hashes != [f"sha256:{rule['sha256']}"]:
            raise ValueError(f"{name} {version}: the lock must pin exactly the reviewed wheel hash {rule['sha256']}.")
        wheel = root / rule["wheel"]
        if not wheel.is_file() or hashlib.sha256(wheel.read_bytes()).hexdigest() != rule["sha256"]:
            raise ValueError(f"{name} {version}: {rule['wheel']} is missing or is not the reviewed wheel.")
        if today > rule["review_by"]:
            raise ValueError(f"{name} {version}: exception for {rule['advisory']} expired on {rule['review_by']}; "
                             "re-review it (ACCEPTED_RISKS.md) or pin a fixed release.")
        accepted.append(rule["advisory"])
    return accepted


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lock", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--run-pip-audit", action="store_true",
                        help="then run strict pip-audit on the output; ignores only verified patched-build advisories")
    args = parser.parse_args(argv)
    text = args.lock.read_text(encoding="utf-8")
    args.output.write_text(advisory_requirements(text), encoding="utf-8", newline="\n")
    if not args.run_pip_audit:
        return 0
    command = [sys.executable, "-m", "pip_audit", "--disable-pip", "--strict", "--progress-spinner", "off",
               "-r", str(args.output)]
    for advisory in accepted_advisories(text):
        print(f"Accepted (verified patched build, see ACCEPTED_RISKS.md): {advisory}", flush=True)
        command += ["--ignore-vuln", advisory]
    return subprocess.call(command)


if __name__ == "__main__":
    sys.exit(main())
