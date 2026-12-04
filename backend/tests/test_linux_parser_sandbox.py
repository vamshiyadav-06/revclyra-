"""Interpreter layouts must not weaken parser containment or prevent imports."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap

import pytest


def test_python_library_paths_include_only_interpreter_libraries(monkeypatch, tmp_path):
    from backend.app.services import linux_parser_sandbox as sandbox

    prefix = tmp_path / "hostedtoolcache/Python/3.12.16/x64"
    stdlib = prefix / "lib/python3.12"
    packages = stdlib / "site-packages"
    unrelated = tmp_path / "private-user-directory"
    monkeypatch.setenv("PYTHONPATH", str(unrelated))
    monkeypatch.syspath_prepend(str(unrelated))
    monkeypatch.setattr(sandbox.sysconfig, "get_paths", lambda: {
        "stdlib": str(stdlib), "platstdlib": str(stdlib),
        "purelib": str(packages), "platlib": str(packages),
        "data": str(prefix), "scripts": str(prefix / "bin"),
        "include": str(prefix / "include"),
    })
    assert sandbox._python_library_paths() == (stdlib.resolve(), packages.resolve())


@pytest.fixture
def linux_runtime_path():
    # Windows bind mounts used to export local test evidence do not provide
    # native Linux Landlock semantics. Keep the policy probe on Linux storage.
    with tempfile.TemporaryDirectory(prefix="revclyra-sandbox-test-", dir="/tmp") as folder:
        yield Path(folder)


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux Landlock/seccomp")
def test_sandbox_reads_managed_python_libraries_but_denies_sibling_secrets(linux_runtime_path):
    # Model setup-python's /opt tool cache using a private library outside /usr.
    # Override only the trusted interpreter installation metadata in the probe;
    # no document/request input selects the filesystem allowlist.
    runtime = linux_runtime_path / "managed-python"
    library = runtime / "lib/python3.12/site-packages"
    library.mkdir(parents=True)
    (library / "parser_runtime_fixture.py").write_text("VALUE = 'runtime import succeeded'\n")
    secret = runtime / "private.env"
    secret.write_text("synthetic unrelated secret")
    work = linux_runtime_path / "work"
    work.mkdir()
    script = textwrap.dedent("""
        import json, socket, sys, sysconfig
        from pathlib import Path
        root, library, secret, work = map(Path, sys.argv[1:])
        sys.path.insert(0, str(root))
        from backend.app.services.linux_parser_sandbox import apply_sandbox
        actual_paths = sysconfig.get_paths()
        actual_paths['purelib'] = actual_paths['platlib'] = str(library)
        sysconfig.get_paths = lambda: actual_paths
        sys.path.insert(0, str(library))
        apply_sandbox(work, root, 512, 10)
        from parser_runtime_fixture import VALUE
        assert VALUE == 'runtime import succeeded'
        checks = {}
        for name, action in [
            ('secret_read', lambda: secret.read_bytes()),
            ('runtime_write', lambda: (library / 'forbidden.txt').write_text('forbidden')),
            ('network', socket.socket),
        ]:
            try:
                action()
            except PermissionError:
                checks[name] = 'denied'
            else:
                raise AssertionError(name + ' escaped the sandbox')
        (work / 'allowed.txt').write_text('allowed')
        print(json.dumps({'runtime_import': True, 'work_write': True, **checks}))
    """)
    root = Path(__file__).resolve().parents[2]
    response = subprocess.run([sys.executable, "-I", "-c", script, str(root), str(library),
                               str(secret), str(work)], capture_output=True, text=True,
                              timeout=20, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    # Keep assertions private: the output consists only of synthetic data and
    # this probe's own error, never a user document or deployment environment.
    assert response.returncode == 0, response.stderr
    assert json.loads(response.stdout) == {
        "runtime_import": True, "work_write": True,
        "secret_read": "denied", "runtime_write": "denied", "network": "denied",
    }
