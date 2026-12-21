from __future__ import annotations

import ctypes
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ResourcePlan:
    cpu_count: int
    total_memory_gb: float | None
    available_memory_gb: float | None
    cpu_threads: int
    worker_count: int
    worker_source: str
    max_workers: int
    estimated_worker_memory_gb: float


def build_resource_plan() -> ResourcePlan:
    cpu_count = os.cpu_count() or 4
    total_memory_gb, available_memory_gb = _memory_gb()
    cpu_threads = _configured_int("VSO_CPU_THREADS") or _auto_cpu_threads(cpu_count)
    max_workers = max(1, _configured_int("VSO_MAX_WORKERS") or _auto_max_workers(cpu_count))
    estimated_worker_memory_gb = max(1.0, _configured_float("VSO_ESTIMATED_WORKER_GB") or 1.6)

    forced_workers = _configured_int("VSO_WORKERS")
    if forced_workers:
        worker_count = max(1, min(forced_workers, max_workers))
        worker_source = "manual"
    else:
        worker_count = _auto_worker_count(
            cpu_count=cpu_count,
            cpu_threads=cpu_threads,
            max_workers=max_workers,
            available_memory_gb=available_memory_gb,
            total_memory_gb=total_memory_gb,
            estimated_worker_memory_gb=estimated_worker_memory_gb,
        )
        worker_source = "auto"

    return ResourcePlan(
        cpu_count=cpu_count,
        total_memory_gb=total_memory_gb,
        available_memory_gb=available_memory_gb,
        cpu_threads=cpu_threads,
        worker_count=worker_count,
        worker_source=worker_source,
        max_workers=max_workers,
        estimated_worker_memory_gb=estimated_worker_memory_gb,
    )


def _auto_cpu_threads(cpu_count: int) -> int:
    # PaddleOCR + OpenBLAS 在 Apple Silicon 上 OMP>1 会触发 numpy astype 段错误
    # （PaddleOCR 官方 issue #16249 / 自身警告 "OMP_NUM_THREADS set to 4, not 1 ... It will fail"）。
    # 单进程只用 1 线程，速度靠 sharded.py 的【多进程时间分片】补回（见 app/shard.py）。
    return 1


def _auto_max_workers(cpu_count: int) -> int:
    if cpu_count >= 20:
        return 3
    if cpu_count >= 12:
        return 2
    return 1


def _auto_worker_count(
    cpu_count: int,
    cpu_threads: int,
    max_workers: int,
    available_memory_gb: float | None,
    total_memory_gb: float | None,
    estimated_worker_memory_gb: float,
) -> int:
    by_cpu = max(1, cpu_count // max(4, min(cpu_threads, 8)))
    by_memory = max_workers
    memory_basis = available_memory_gb if available_memory_gb is not None else total_memory_gb
    if memory_basis is not None:
        reserve_gb = max(3.5, (total_memory_gb or memory_basis) * 0.15)
        usable_gb = max(0.0, memory_basis - reserve_gb)
        by_memory = max(1, int(usable_gb // estimated_worker_memory_gb))
    return max(1, min(max_workers, by_cpu, by_memory))


def _configured_int(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    try:
        return max(1, int(value))
    except ValueError:
        return None


def _configured_float(name: str) -> float | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    try:
        return max(0.1, float(value))
    except ValueError:
        return None


def _memory_gb() -> tuple[float | None, float | None]:
    if os.name == "nt":
        return _windows_memory_gb()
    ps = _psutil_memory_gb()
    if ps is not None:
        return ps
    return _posix_memory_gb()


def _psutil_memory_gb() -> "tuple[float, float] | None":
    # macOS 上 os.sysconf(SC_AVPHYS_PAGES) 不被支持，旧实现因此拿不到可用内存、
    # 内存自适应彻底失效。psutil.virtual_memory().available 在 mac 上准确。
    try:
        import psutil
    except Exception:
        return None
    try:
        vm = psutil.virtual_memory()
        return _bytes_to_gb(vm.total), _bytes_to_gb(vm.available)
    except Exception:
        return None


def _windows_memory_gb() -> tuple[float | None, float | None]:
    class MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatusEx()
    status.dwLength = ctypes.sizeof(MemoryStatusEx)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None, None
    return _bytes_to_gb(status.ullTotalPhys), _bytes_to_gb(status.ullAvailPhys)


def _posix_memory_gb() -> tuple[float | None, float | None]:
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        total_pages = os.sysconf("SC_PHYS_PAGES")
        available_pages = os.sysconf("SC_AVPHYS_PAGES")
    except (AttributeError, ValueError, OSError):
        return None, None
    return _bytes_to_gb(page_size * total_pages), _bytes_to_gb(page_size * available_pages)


def _bytes_to_gb(value: int | float) -> float:
    return round(float(value) / 1024**3, 2)
