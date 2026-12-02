"""Cross-platform resource checks for the ingestion worker: memory, CPU load, container limits, and chat activity.

Every probe returns None when the platform does not report the value; the guard then skips that check instead of
blocking ingestion. Inside a container, cgroup v2/v1 memory and CPU limits are respected because host /proc/meminfo
and os.cpu_count() report the host rather than the container quota.
"""

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from backend.app.config import settings

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore

logger = logging.getLogger(__name__)

LOW_MEMORY = "LOW_MEMORY"
HIGH_CPU = "HIGH_CPU"
CHAT_BUSY = "CHAT_BUSY"

# Prime psutil.cpu_percent once so subsequent non-blocking calls return meaningful deltas.
if psutil is not None:
    try:
        psutil.cpu_percent(interval=None)
        psutil.Process(os.getpid()).cpu_percent(interval=None)
    except Exception:
        pass


def _cgroup_available_mb() -> Optional[float]:
    # cgroup v2
    limit_file = Path("/sys/fs/cgroup/memory.max")
    usage_file = Path("/sys/fs/cgroup/memory.current")
    try:
        raw_limit = limit_file.read_text().strip()
        if raw_limit != "max":
            return max(0.0, (int(raw_limit) - int(usage_file.read_text().strip())) / (1024 * 1024))
    except (OSError, ValueError):
        pass
    # cgroup v1
    v1_limit = Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    v1_usage = Path("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    try:
        limit_val = int(v1_limit.read_text().strip())
        # Ignore kernel sentinel "unlimited" values (typically >= 2^60).
        if 0 < limit_val < (1 << 50):
            return max(0.0, (limit_val - int(v1_usage.read_text().strip())) / (1024 * 1024))
    except (OSError, ValueError):
        pass
    return None


def _meminfo_available_mb() -> Optional[float]:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _windows_available_mb() -> Optional[float]:
    if os.name != "nt":
        return None
    try:
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return status.ullAvailPhys / (1024 * 1024)
    except Exception:
        return None


def _psutil_available_mb() -> Optional[float]:
    if psutil is None:
        return None
    try:
        return psutil.virtual_memory().available / (1024 * 1024)
    except Exception:
        return None


def available_memory_mb() -> Optional[float]:
    for probe in (_cgroup_available_mb, _meminfo_available_mb, _windows_available_mb, _psutil_available_mb):
        value = probe()
        if value is not None:
            return value
    return None


def cgroup_cpu_quota_cores() -> Optional[float]:
    """Effective CPU cores granted by cgroup v2/v1 quota, or None when unconstrained / non-container."""
    # cgroup v2: "quota period" or "max period"
    try:
        parts = Path("/sys/fs/cgroup/cpu.max").read_text().strip().split()
        if len(parts) == 2 and parts[0] != "max":
            quota, period = int(parts[0]), int(parts[1])
            if quota > 0 and period > 0:
                return quota / period
    except (OSError, ValueError):
        pass
    # cgroup v1
    try:
        quota = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text().strip())
        period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text().strip())
        if quota > 0 and period > 0:
            return quota / period
    except (OSError, ValueError):
        pass
    return None


def effective_cpu_cores(logical: bool = True) -> int:
    """Host or container-quota core count, always >= 1."""
    quota = cgroup_cpu_quota_cores()
    if quota is not None:
        return max(1, int(round(quota)))
    if psutil is not None:
        try:
            count = psutil.cpu_count(logical=logical)
            if count:
                return max(1, int(count))
        except Exception:
            pass
    return max(1, os.cpu_count() or 1)


def system_cpu_utilization() -> Optional[float]:
    """System-wide CPU utilization as a 0.0-1.0+ fraction per core via psutil."""
    if psutil is None:
        return None
    try:
        pct = psutil.cpu_percent(interval=None)
        return max(0.0, float(pct) / 100.0)
    except Exception:
        return None


def process_cpu_utilization() -> Optional[float]:
    """Current process CPU utilization normalized by logical cores (0.0-1.0+)."""
    if psutil is None:
        return None
    try:
        raw_pct = float(psutil.Process(os.getpid()).cpu_percent(interval=None))
        cores = max(1, effective_cpu_cores(logical=True))
        return max(0.0, raw_pct / (100.0 * cores))
    except Exception:
        return None


def cpu_load_per_core() -> Optional[float]:
    """Normalized CPU load per effective core.

    Uses os.getloadavg() on POSIX when available, and falls back to psutil system CPU utilization
    on Windows (where os.getloadavg does not exist) or when INGESTION_USE_PSUTIL_CPU is enabled.
    """
    if hasattr(os, "getloadavg") and not getattr(settings, "INGESTION_USE_PSUTIL_CPU", False):
        try:
            return os.getloadavg()[0] / float(effective_cpu_cores(logical=True))
        except OSError:
            pass
    if getattr(settings, "INGESTION_USE_PSUTIL_CPU", True):
        util = system_cpu_utilization()
        if util is not None:
            return util
    if hasattr(os, "getloadavg"):
        try:
            return os.getloadavg()[0] / float(effective_cpu_cores(logical=True))
        except OSError:
            return None
    return None


def active_chat_answers() -> int:
    """Answers currently generating in this process (only meaningful when the worker is embedded in the API)."""
    try:
        from backend.app.services.capacity import answer_bulkhead
        return int(answer_bulkhead.stats().get("active", 0))
    except Exception:
        return 0


def throttle_reason(embedded: bool) -> Optional[str]:
    """Why the worker should not start more work right now, or None."""
    memory = available_memory_mb()
    if memory is not None and memory < settings.INGESTION_MIN_FREE_MEMORY_MB:
        return LOW_MEMORY
    load = cpu_load_per_core()
    if load is not None and load > settings.INGESTION_MAX_CPU_LOAD:
        return HIGH_CPU
    if embedded and settings.INGESTION_YIELD_TO_CHAT and active_chat_answers() > 0:
        return CHAT_BUSY
    return None


def resource_snapshot() -> Dict[str, Any]:
    """Diagnostic snapshot distinguishing process vs system CPU, available RAM, and container limits."""
    return {
        "available_memory_mb": available_memory_mb(),
        "system_cpu_utilization": system_cpu_utilization(),
        "process_cpu_utilization": process_cpu_utilization(),
        "cpu_load_per_core": cpu_load_per_core(),
        "logical_cores": effective_cpu_cores(logical=True),
        "physical_cores": effective_cpu_cores(logical=False),
        "cgroup_cpu_quota_cores": cgroup_cpu_quota_cores(),
    }
