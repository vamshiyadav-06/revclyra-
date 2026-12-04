"""Create advisory-lookup input from the production lock without resolving/installing.

PyPI advisories use the upstream torch release, not its official +cpu wheel
suffix. Only that explicitly supported suffix is mapped; unknown local builds
fail rather than silently escaping the audit. The installation lock is unchanged.
"""
import argparse
import re
from pathlib import Path

_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*)==([^\s;\\]+)\s*\\?")
_HASH = re.compile(r"--hash=sha256:[0-9a-f]{64}\s*\\?")


def advisory_requirements(text: str) -> str:
    pins = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or _HASH.fullmatch(line):
            continue
        match = _PIN.fullmatch(line)
        if match is None:
            raise ValueError(f"Unsupported production lock entry at line {number}; exact pins are required.")
        name, version = match.groups()
        name = re.sub(r"[-_.]+", "-", name).lower()
        if "+" in version:
            if name != "torch" or not version.endswith("+cpu"):
                raise ValueError(f"Unsupported local build at line {number}; an explicit advisory mapping is required.")
            version = version.removesuffix("+cpu")
        if name in pins:
            raise ValueError(f"Duplicate production lock package at line {number}.")
        pins[name] = version
    if not pins:
        raise ValueError("Production dependency lock is empty.")
    header = "# Advisory lookup only; NEVER install this derived file. torch +cpu maps to its upstream release.\n"
    return header + "".join(f"{name}=={version}\n" for name, version in pins.items())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lock", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    result = advisory_requirements(args.lock.read_text(encoding="utf-8"))
    args.output.write_text(result, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
