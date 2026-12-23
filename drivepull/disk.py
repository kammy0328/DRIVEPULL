"""저장 드라이브 여유 공간 계산."""
from __future__ import annotations

import os
import shutil
import sys
from typing import Iterable, Optional


def existing_parent(path: str) -> str:
    p = os.path.abspath(path)
    while not os.path.isdir(p):
        up = os.path.dirname(p)
        if up == p:
            break
        p = up
    return p


def drive_key(path: str) -> str:
    """같은 드라이브인지 비교하는 값."""
    if sys.platform == "win32":
        return os.path.splitdrive(os.path.abspath(path))[0].upper()
    try:
        return str(os.stat(existing_parent(path)).st_dev)
    except OSError:
        return "?"


def free_bytes(path: str) -> Optional[int]:
    try:
        return shutil.disk_usage(existing_parent(path)).free
    except OSError:
        return None


def allocated(path: str) -> int:
    """파일이 실제로 차지하는 크기 (sparse 파일은 받은 만큼만)."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            fn = k32.GetCompressedFileSizeW
            fn.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
            fn.restype = wintypes.DWORD
            hi = wintypes.DWORD(0)
            ctypes.set_last_error(0)
            lo = fn(path, ctypes.byref(hi))
            if lo == 0xFFFFFFFF and ctypes.get_last_error():
                return 0
            return (hi.value << 32) + lo
        return os.stat(path).st_blocks * 512
    except (OSError, AttributeError):
        return 0


def need_bytes(task) -> int:
    """이 작업을 끝내려면 앞으로 더 필요한 디스크 공간."""
    if not task.size:
        return 0
    return max(0, task.size - allocated(task.part_path))


def shortage(new_tasks: Iterable, pending_tasks: Iterable = ()) -> list[tuple[str, int, int]]:
    """공간이 모자란 드라이브 목록 [(경로, 필요, 남음)]. 이미 받고 있는 작업이 쓸 공간도 합친다."""
    need: dict[str, int] = {}
    where: dict[str, str] = {}
    for t in new_tasks:
        k = drive_key(t.dest)
        need[k] = need.get(k, 0) + need_bytes(t)
        where.setdefault(k, t.dest)
    for t in pending_tasks:
        k = drive_key(t.dest)
        if k in need:
            need[k] += need_bytes(t)
    out = []
    for k, n in need.items():
        free = free_bytes(where[k])
        if free is not None and n > free:
            label = k if sys.platform == "win32" else existing_parent(where[k])
            out.append((label, n, free))
    return out


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u in ("B", "KB") else f"{n:.1f} {u}"
        n /= 1024
    return ""
