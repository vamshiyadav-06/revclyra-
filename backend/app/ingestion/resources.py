"""Resource checks for the ingestion worker: free memory, CPU load and (in embedded mode) running chat answers.

Every probe returns None when the platform does not report the value; the guard then skips that check instead of
blocking ingestion. Inside a container the cgroup memory limit is used, because /proc/meminfo shows the host.
"""

import logging
import os
from pathlib import Path
from typing import Optional

from backend.app.config import settings

logger = logging.getLogger(__name__)

LOW_MEMORY = "LOW_MEMORY"
HIGH_CPU = "HIGH_CPU"
CHAT_BUSY = "CHAT_BUSY"


def _cgroup_available_mb() -> Optional[float]:
    limit_file = Path("/sys/fs/cgroup/memory.max")
    usage_file = Path("/sys/fs/cgroup/memory.current")
    try:
        raw_limit = limit_file.read_text().strip()
        if raw_limit == "max":
            return None
        return (int(raw_limit) - int(usage_file.read_text().strip())) / (1024 * 1024)
    except (OSError, ValueError):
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


def available_memory_mb() -> Optional[float]:
    for probe in (_cgroup_available_mb, _meminfo_available_mb, _windows_available_mb):
        value = probe()
        if value is not None:
            return value
    return None


def cpu_load_per_core() -> Optional[float]:
    if not hasattr(os, "getloadavg"):
        return None
    try:
        return os.getloadavg()[0] / max(1, os.cpu_count() or 1)
    except OSError:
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
