"""Audit every production pin, including the official CPU torch build and the vendored patched Pillow build."""
import datetime
import hashlib
import re
import zipfile

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from backend.app.config import ROOT_DIR
from scripts.security import audit_requirements
from scripts.security.audit_requirements import accepted_advisories, advisory_requirements, main

H1, H2 = "--hash=sha256:" + "a" * 64, "--hash=sha256:" + "b" * 64
VENDOR = ROOT_DIR / "backend/vendor"


def _audited(lock: str) -> list[Requirement]:
    return [Requirement(line.split(" --hash=")[0]) for line in advisory_requirements(lock).splitlines()
            if not line.startswith("#")]


def test_real_production_lock_is_audited_without_changing_installation_pins():
    path = ROOT_DIR / "backend/requirements.lock"
    original = path.read_bytes()
    result = advisory_requirements(original.decode("utf-8"))
    assert re.search(r"^torch==2\.15\.0 --hash=sha256:", result, re.MULTILINE)
    assert re.search(r"^sentence-transformers==6\.2\.0 --hash=sha256:", result, re.MULTILINE)
    # The patched Pillow is audited as its upstream base release, so upstream advisories still apply to it.
    assert re.search(r"^pillow==13\.0\.0 --hash=sha256:", result, re.MULTILINE)
    assert "\ntorch==2.15.0 --hash=sha256:" in result
    assert "\nsentence-transformers==6.2.0 --hash=sha256:" in result
    expected = sum(1 for line in original.decode().splitlines() if line and not line[0].isspace() and "==" in line)
    assert sum(1 for line in result.splitlines() if "==" in line) == expected
    assert all("--hash=sha256:" in line for line in result.splitlines() if "==" in line)
    assert path.read_bytes() == original


# Packages with a known advisory fixed by an upgrade: the floor in requirements.txt and the locked pin must
# both exclude every affected release.
SECURITY_FLOORS = [
    ("filelock", "4.3.0", "4.2.8"),       # CVE-2026-144334 and related
    ("pypdf", "7.2.0", "6.21.4"),         # CVE-2026-150312 / GHSA-vxwm-8m4v-3m2w
    ("transformers", "5.25.0", "5.22.1"),  # CVE-2026-145808 / GHSA-p9cj-vqc4-6qf6
]


@pytest.mark.parametrize("name, fixed, vulnerable", SECURITY_FLOORS)
def test_security_floor_is_enforced_in_requirements_lock_and_audit(name, fixed, vulnerable):
    requirements = (ROOT_DIR / "backend/requirements.txt").read_text(encoding="utf-8")
    direct = [Requirement(line) for line in requirements.splitlines() if line.strip() and not line.startswith("#")]
    floor = next(requirement for requirement in direct if requirement.name.lower() == name)
    assert Version(fixed) in floor.specifier
    assert Version(vulnerable) not in floor.specifier
    assert Version(fixed + "rc1") not in floor.specifier
    lock = (ROOT_DIR / "backend/requirements.lock").read_text(encoding="utf-8")
    audited = [Requirement(line.split()[0]) for line in advisory_requirements(lock).splitlines() if not line.startswith("#")]
    pin = next(requirement for requirement in audited if requirement.name.lower() == name)
    version = Version(next(iter(pin.specifier)).version)
    assert version >= Version(fixed) and not version.is_prerelease
    assert version in floor.specifier


def _pin(spec: str, *hashes: str) -> str:
    return " \\\n    ".join((spec, *hashes)) + "\n"


def test_ci_audit_ignores_only_advisories_recorded_as_accepted_risks():
    workflow = (ROOT_DIR / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    audit = workflow[workflow.index("dependency-security:"):workflow.index("\n  backend:")]
    assert "--strict" in audit
    ignored = re.findall(r"--ignore-vuln\s+(\S+)", audit)
    assert len(ignored) == len(set(ignored)) <= 1, "each ignore needs a recorded reason; keep the list short"
    risks = (ROOT_DIR / "ACCEPTED_RISKS.md").read_text(encoding="utf-8")
    section = risks[risks.index("## Dependency advisories without a fixed release"):]
    for advisory in ignored:
        assert f"| {advisory} " in section
    # The npm audit has no exceptions.
    assert "npm audit --omit=dev --audit-level=high\n" in workflow.replace("\r\n", "\n")


@pytest.mark.parametrize("text", [
    "", "torch>=2.15", "--index-url https://private.test/", "-r other.txt",
    "package @ https://private.test/build.whl", _pin("custom==1.0+unreviewed", H1), _pin("torch==2.15.0+other", H1),
    _pin("pillow==13.0.0+other", H1), _pin("pillow==13.0.0+cpu", H1), _pin("torch==2.15.0+cpu+revclyra.1", H1),
    _pin("a==1", H1) + _pin("a==2", H2), "a==1; python_version<'3.12'",
    # An unhashed pin would let pip-audit fall back to partial (--no-deps) checking.
    "requests==2.34.0", _pin("torch==2.15.0+cpu", H1) + "requests==2.34.0\n", H1,
])
def test_unpinned_unhashed_or_unrecognized_inputs_fail_instead_of_skipping_packages(text):
    with pytest.raises(ValueError):
        advisory_requirements(text)


def test_cli_writes_only_derived_advisory_input_with_hashes(tmp_path):
    source, target = tmp_path / "lock", tmp_path / "audit.txt"
    source.write_text(f"torch==2.15.0+cpu \\\n    {H1} \\\n    {H2}\npillow==13.0.0+revclyra.1 \\\n    {H1}\n"
                      f"requests==2.34.0 \\\n    {H2}\n")
    main([str(source), str(target)])
    derived = target.read_text()
    assert "NEVER install" in derived
    assert f"torch==2.15.0 {H1} {H2}\n" in derived
    assert f"pillow==13.0.0 {H1}\n" in derived
    assert f"requests==2.34.0 {H2}\n" in derived
    assert "+cpu" in source.read_text()


def test_vendored_pillow_wheel_is_the_locked_build_with_the_upstream_fix():
    lock = (ROOT_DIR / "backend/requirements.lock").read_text(encoding="utf-8").replace("\r\n", "\n")
    entry = re.search(r"^pillow==(\S+) \\\n((?:    --hash=sha256:\w+(?: \\)?\n)+)", lock, re.MULTILINE)
    assert entry and entry.group(1) == "13.0.0+revclyra.1"
    wheels = list((VENDOR / "wheels").glob("pillow-13.0.0+revclyra.1-*.whl"))
    assert len(wheels) == 1
    digest = hashlib.sha256(wheels[0].read_bytes()).hexdigest()
    assert re.findall(r"sha256:(\w+)", entry.group(2)) == [digest]

    patch = (VENDOR / "pillow/CVE-2026-137940-f1d7ae1.patch").read_bytes()
    recipe = (VENDOR / "pillow/build.sh").read_text(encoding="utf-8")
    assert f"PATCH_SHA256={hashlib.sha256(patch).hexdigest()}" in recipe
    assert patch.startswith(b"From f1d7ae17507a9131ee5f7599dd045a6ef4d40e08 ")
    # The fix itself: INT32_MIN / -1 and INT32_MIN % -1 no longer reach the trapping C operators.
    assert b"((v2) == -1 && (v1) == INT32_MIN) ? INT32_MIN : (v1) / (v2)" in patch
    assert b"((v2) == 0 || (v2) == -1) ? 0 : (v1) % (v2)" in patch

    with zipfile.ZipFile(wheels[0]) as wheel:
        metadata = wheel.read("pillow-13.0.0+revclyra.1.dist-info/METADATA").decode()
        provenance = wheel.read("pillow-13.0.0+revclyra.1.dist-info/REVCLYRA_PATCHES").decode()
    assert "\nVersion: 13.0.0+revclyra.1\n" in metadata
    assert "f1d7ae17507a9131ee5f7599dd045a6ef4d40e08" in provenance and "CVE-2026-137940" in provenance


PILLOW = audit_requirements.PATCHED_BUILD_EXCEPTIONS["pillow"]
PILLOW_PIN = _pin(f"pillow=={PILLOW['version']}", f"--hash=sha256:{PILLOW['sha256']}")
BEFORE_REVIEW = PILLOW["review_by"]


def test_pillow_exception_is_one_advisory_for_the_reviewed_wheel_only():
    lock = (ROOT_DIR / "backend/requirements.lock").read_text(encoding="utf-8")
    assert accepted_advisories(lock, today=BEFORE_REVIEW) == ["GHSA-rr9w-vmjp-9cg9"]
    # Upstream Pillow (or any other build) gets no exception, so the advisory fails the audit again.
    assert accepted_advisories(_pin("pillow==13.0.0", H1), today=BEFORE_REVIEW) == []
    assert accepted_advisories(_pin("requests==2.34.0", H1), today=BEFORE_REVIEW) == []


@pytest.mark.parametrize("lock", [
    _pin(f"pillow=={PILLOW['version']}", H1),  # a different wheel hash
    _pin(f"pillow=={PILLOW['version']}", f"--hash=sha256:{PILLOW['sha256']}", H1),  # an extra accepted wheel
])
def test_pillow_exception_fails_when_the_locked_hash_is_not_exactly_the_reviewed_wheel(lock):
    with pytest.raises(ValueError, match="reviewed wheel hash"):
        accepted_advisories(lock, today=BEFORE_REVIEW)


@pytest.mark.parametrize("content", [None, b"not the reviewed wheel"])
def test_pillow_exception_fails_when_the_vendored_wheel_is_missing_or_changed(tmp_path, content):
    if content is not None:
        wheel = tmp_path / PILLOW["wheel"]
        wheel.parent.mkdir(parents=True)
        wheel.write_bytes(content)
    with pytest.raises(ValueError, match="not the reviewed wheel"):
        accepted_advisories(PILLOW_PIN, root=tmp_path, today=BEFORE_REVIEW)


def test_pillow_exception_expires_at_its_review_date():
    with pytest.raises(ValueError, match="expired"):
        accepted_advisories(PILLOW_PIN, today=BEFORE_REVIEW + datetime.timedelta(days=1))


def test_run_pip_audit_stays_strict_and_ignores_only_the_verified_advisory(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(audit_requirements.subprocess, "call", lambda command: calls.append(command) or 1)
    monkeypatch.setattr(audit_requirements.datetime, "date", type("D", (datetime.date,), {
        "today": classmethod(lambda cls: BEFORE_REVIEW)}))
    assert main(["--run-pip-audit", str(ROOT_DIR / "backend/requirements.lock"), str(tmp_path / "audit.txt")]) == 1
    (command,) = calls
    assert command[1:7] == ["-m", "pip_audit", "--disable-pip", "--strict", "--progress-spinner", "off"]
    assert "--no-deps" not in command
    assert [command[i + 1] for i, arg in enumerate(command) if arg == "--ignore-vuln"] == ["GHSA-rr9w-vmjp-9cg9"]


HASH_A, HASH_B = "--hash=sha256:" + "a" * 64, "--hash=sha256:" + "b" * 64


def test_cli_writes_only_derived_advisory_input(tmp_path):
    source, target = tmp_path / "lock", tmp_path / "audit.txt"
    source.write_text(f"torch==2.15.0+cpu \\\n    {HASH_A} \\\n    {HASH_B}\nrequests==2.34.0 \\\n    {HASH_B}\n")
    main([str(source), str(target)])
    assert "NEVER install" in target.read_text()
    assert f"torch==2.15.0 {HASH_A} {HASH_B}\n" in target.read_text()
    assert f"requests==2.34.0 {HASH_B}\n" in target.read_text()
    assert "+cpu" in source.read_text()


@pytest.mark.parametrize("text", [
    "requests==2.34.0\n",  # unhashed pin: pip-audit could not run without --no-deps
    f"{HASH_A}\nrequests==2.34.0 \\\n    {HASH_B}\n",  # hash before any pin
    f"a==1 \\\n    {HASH_A}\nb==2\n",  # one hashed, one not
])
def test_every_audited_pin_must_carry_its_lock_hashes(text):
    with pytest.raises(ValueError):
        advisory_requirements(text)
