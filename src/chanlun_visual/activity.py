"""跨模块共享的运行状态：最近一次 HTTP 请求时间与进程常驻内存。

用途：自动重启（扫描结束后回收内存）需要判断「有没有人在用」，
以及「内存是不是真的涨上去了」。两个信号都放在这里，避免 api 与
private_ext 互相 import 造成循环依赖。
"""

from __future__ import annotations

import ctypes
import sys
import time
from typing import Optional

_last_request = time.monotonic()


def touch() -> None:
    """记录一次 HTTP 请求（由 api 中间件调用）。"""
    global _last_request
    _last_request = time.monotonic()


def idle_seconds() -> float:
    """距最近一次 HTTP 请求的秒数。"""
    return time.monotonic() - _last_request


if sys.platform == "win32":

    class _ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]


def rss_mb() -> Optional[float]:
    """当前进程常驻内存（MB）；取不到时返回 None。"""
    if sys.platform == "win32":
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            handle = kernel32.GetCurrentProcess()
            for lib_name, func_name in (
                ("psapi", "GetProcessMemoryInfo"),
                ("kernel32", "K32GetProcessMemoryInfo"),
            ):
                try:
                    lib = ctypes.WinDLL(lib_name, use_last_error=True)
                    func = getattr(lib, func_name)
                except (OSError, AttributeError):
                    continue
                func.argtypes = [
                    ctypes.c_void_p,
                    ctypes.POINTER(_ProcessMemoryCounters),
                    ctypes.c_ulong,
                ]
                func.restype = ctypes.c_int
                if func(handle, ctypes.byref(counters), counters.cb):
                    return counters.WorkingSetSize / 1048576
        except Exception:  # noqa: BLE001 - 探测失败按未知处理
            return None
        return None
    try:
        with open("/proc/self/statm", encoding="ascii") as handle:
            return int(handle.read().split()[1]) * 4096 / 1048576
    except Exception:  # noqa: BLE001
        return None
