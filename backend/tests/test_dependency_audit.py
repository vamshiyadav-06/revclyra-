"""Audit every production pin, including the official CPU torch build."""
import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from backend.app.config import ROOT_DIR
from scripts.security.audit_requirements import advisory_requirements, main


def test_real_production_lock_is_audited_without_changing_installation_pins():
    path = ROOT_DIR / "backend/requirements.lock"
    original = path.read_bytes()
    result = advisory_requirements(original.decode("utf-8"))
    assert "torch==2.15.0\n" in result
    assert "sentence-transformers==6.2.0\n" in result
    expected = sum(1 for line in original.decode().splitlines() if line and not line[0].isspace() and "==" in line)
    assert sum(1 for line in result.splitlines() if "==" in line) == expected
    assert path.read_bytes() == original


def test_filelock_security_floor_is_enforced_in_requirements_lock_and_audit():
    requirements = (ROOT_DIR / "backend/requirements.txt").read_text(encoding="utf-8")
    direct = [Requirement(line) for line in requirements.splitlines() if line and not line.startswith("#")]
    filelock = next(requirement for requirement in direct if requirement.name == "filelock")
    assert Version("4.3.0") in filelock.specifier
    assert Version("4.2.8") not in filelock.specifier
    assert Version("4.3.0rc1") not in filelock.specifier
    lock = (ROOT_DIR / "backend/requirements.lock").read_text(encoding="utf-8")
    audited = [Requirement(line) for line in advisory_requirements(lock).splitlines() if not line.startswith("#")]
    pin = next(requirement for requirement in audited if requirement.name == "filelock")
    version = Version(next(iter(pin.specifier)).version)
    assert version >= Version("4.3.0") and not version.is_prerelease
    assert version in filelock.specifier


@pytest.mark.parametrize("text", [
    "", "torch>=2.15", "--index-url https://private.test/", "-r other.txt",
    "package @ https://private.test/build.whl", "custom==1.0+unreviewed", "torch==2.15.0+other",
    "a==1\na==2", "a==1; python_version<'3.12'",
])
def test_unpinned_or_unrecognized_inputs_fail_instead_of_skipping_packages(text):
    with pytest.raises(ValueError):
        advisory_requirements(text)


def test_cli_writes_only_derived_advisory_input(tmp_path):
    source, target = tmp_path / "lock", tmp_path / "audit.txt"
    source.write_text("torch==2.15.0+cpu\nrequests==2.34.0\n")
    main([str(source), str(target)])
    assert "NEVER install" in target.read_text()
    assert "torch==2.15.0\n" in target.read_text()
    assert "+cpu" in source.read_text()
