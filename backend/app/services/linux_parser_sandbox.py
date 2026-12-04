"""Fail-closed Linux parser containment: rlimits, Landlock and seccomp.

No privileges, daemon, Docker socket or network service is required. Run only in
the disposable child, before opening untrusted documents. Linux ABI >= 3 is
required so file truncation can be denied outside the private task directory.
"""
import ctypes
import errno
import os
from pathlib import Path
import platform
import sysconfig


def _python_library_paths():
    """Read only this interpreter's libraries, including managed/venv installs.

    setup-python places its runtime outside /usr. Use interpreter installation
    metadata, never request input, PYTHONPATH or arbitrary sys.path entries;
    granting an entire tool-cache, home or repository would expose other files.
    """
    paths = sysconfig.get_paths()
    return tuple(dict.fromkeys(Path(paths[name]).resolve()
                               for name in ("stdlib", "platstdlib", "purelib", "platlib")))


def apply_sandbox(work: Path, code_root: Path, memory_mb: int, cpu_seconds: int):
    if platform.system() != "Linux" or platform.machine() not in {"x86_64", "aarch64"}:
        raise RuntimeError("Required Linux parser sandbox is unavailable")
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (memory_mb * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (24 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise RuntimeError("Parser no-new-privileges control failed")

    # Landlock syscall numbers are shared on supported x86_64 and aarch64 Linux.
    create, add, restrict = 444, 445, 446
    abi = libc.syscall(create, 0, 0, 1)
    if abi < 3:
        raise RuntimeError("Linux Landlock ABI >= 3 is required for parser isolation")

    class Ruleset(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    class Beneath(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    handled = (1 << 15) - 1
    read = (1 << 2) | (1 << 3)  # READ_FILE | READ_DIR
    writable = read | (1 << 1) | (1 << 4) | (1 << 5) | (1 << 7) | (1 << 8) | (1 << 14)
    attr = Ruleset(handled)
    fd = libc.syscall(create, ctypes.byref(attr), ctypes.sizeof(attr), 0)
    if fd < 0:
        raise RuntimeError("Parser filesystem ruleset creation failed")
    try:
        paths = [(p, read) for p in [Path("/usr"), Path("/lib"), Path("/lib64"),
                 code_root / "backend/app", code_root / "backend/__init__.py",
                 Path("/etc/ld.so.cache"), Path("/etc/localtime"), Path("/etc/fonts"),
                 Path("/proc/self"), Path("/sys/devices/system/cpu"), Path("/dev/urandom")]]
        paths += [(path, read) for path in _python_library_paths()]
        paths += [(work, writable), (Path("/dev/null"), (1 << 2) | (1 << 1))]
        for path, access in paths:
            if not path.exists():
                continue
            if not path.is_dir():
                access &= ~(1 << 3)
            parent = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = Beneath(access, parent)
                if libc.syscall(add, fd, 1, ctypes.byref(rule), 0) != 0:
                    raise RuntimeError("Parser filesystem rule failed")
            finally:
                os.close(parent)
        if libc.syscall(restrict, fd, 0) != 0:
            raise RuntimeError("Parser filesystem restriction failed")
    finally:
        os.close(fd)

    library = ctypes.CDLL("libseccomp.so.2")
    library.seccomp_init.argtypes = [ctypes.c_uint32]
    library.seccomp_init.restype = ctypes.c_void_p
    library.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    library.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    library.seccomp_load.argtypes = [ctypes.c_void_p]
    library.seccomp_release.argtypes = [ctypes.c_void_p]
    context = library.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not context:
        raise RuntimeError("Parser syscall policy allocation failed")
    try:
        for syscall in ["socket", "socketpair", "connect", "bind", "listen", "accept", "accept4",
                        "execve", "execveat", "fork", "vfork", "ptrace", "process_vm_readv", "process_vm_writev",
                        "mount", "umount2", "unshare", "setns", "bpf", "keyctl", "kill",
                        "pidfd_open", "pidfd_getfd", "pidfd_send_signal", "process_madvise",
                        "io_uring_setup", "io_uring_register", "io_uring_enter"]:
            number = library.seccomp_syscall_resolve_name(syscall.encode())
            if number >= 0 and library.seccomp_rule_add(context, 0x00050000 | errno.EPERM, number, 0) != 0:
                raise RuntimeError("Parser syscall restriction failed")
        # Keep native-library threads, but prohibit creating additional processes.
        # clone3 cannot inspect the pointed-to flags; ENOSYS lets pthread fall back
        # to clone, whose flags can be filtered by seccomp.
        number = library.seccomp_syscall_resolve_name(b"clone3")
        if number >= 0 and library.seccomp_rule_add(context, 0x00050000 | errno.ENOSYS, number, 0) != 0:
            raise RuntimeError("Parser process restriction failed")
        class Comparison(ctypes.Structure):
            _fields_ = [("arg", ctypes.c_uint), ("op", ctypes.c_int),
                        ("datum_a", ctypes.c_uint64), ("datum_b", ctypes.c_uint64)]
        number = library.seccomp_syscall_resolve_name(b"clone")
        no_thread_flag = Comparison(0, 7, 0x10000, 0)  # SCMP_CMP_MASKED_EQ, CLONE_THREAD
        if number >= 0 and library.seccomp_rule_add(context, 0x00050000 | errno.EPERM, number, 1, no_thread_flag) != 0:
            raise RuntimeError("Parser process restriction failed")
        if library.seccomp_load(context) != 0:
            raise RuntimeError("Parser syscall policy could not be installed")
    finally:
        library.seccomp_release(context)
