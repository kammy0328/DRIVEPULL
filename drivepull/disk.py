"""저장 드라이브 여유 공간 계산."""
from __future__ import annotations

import os
import shutil
import sys
from typing import Callable, Iterable, Optional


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


def is_network_path(path: str) -> bool:
    """NAS 같은 네트워크 위치인지 (\\\\서버\\공유 경로, 네트워크 드라이브로 연결한 드라이브 문자)."""
    if not path:
        return False
    if sys.platform == "darwin":
        from . import mac
        try:
            return not mac.mount_of(path)[2]
        except Exception:  # noqa: BLE001
            return False
    if sys.platform != "win32":
        return False
    ap = os.path.abspath(path)
    if ap.startswith("\\\\"):
        return not ap.startswith("\\\\?\\") or ap.upper().startswith("\\\\?\\UNC\\")
    try:
        import ctypes
        return ctypes.windll.kernel32.GetDriveTypeW(os.path.splitdrive(ap)[0] + "\\") == 4      # DRIVE_REMOTE
    except Exception:  # noqa: BLE001
        return False


def volume_missing(path: str) -> bool:
    """외장 디스크나 NAS 가 빠져 있는지 (맥). Windows 는 오류 번호로 구분한다 (engine.really_missing)."""
    if sys.platform != "darwin" or not path:
        return False
    from . import mac
    try:
        return mac.volume_missing(path)
    except Exception:  # noqa: BLE001
        return False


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


def need_bytes(task, started: Callable = lambda t: True) -> int:
    """이 작업을 끝내려면 앞으로 더 필요한 디스크 공간."""
    if not task.size:
        return 0
    from .engine import fs_path
    return max(0, task.size - (allocated(fs_path(task.part_path)) if started(task) else 0))


def shortage(new_tasks: Iterable, pending_tasks: Iterable = (),
             started: Callable = lambda t: True) -> list[tuple[str, int, int]]:
    """공간이 모자란 드라이브 목록 [(경로, 필요, 남음)]. 이미 받고 있는 작업이 쓸 공간도 합친다.
    started(작업): 받다 만 파일이 디스크에 있는지. 없는 게 확실하면 파일마다 물어보지 않는다 (NAS 에서 느림)."""
    need: dict[str, int] = {}
    where: dict[str, str] = {}
    keys: dict[str, str] = {}

    def key(path: str) -> str:
        """같은 폴더는 한 번만 확인 (맥·리눅스는 확인할 때마다 디스크에 물어봐서, 파일이 많으면 NAS 에서 느림)."""
        d = os.path.dirname(path)
        if d not in keys:
            keys[d] = drive_key(d)
        return keys[d]

    def parts(t):
        """(경로, 필요한 공간). 임시 폴더를 거치는 작업은 임시 폴더에 받을 만큼, 저장 위치에 파일 전체만큼."""
        if getattr(t, "stage", ""):
            return [(os.path.join(t.stage, "x"), need_bytes(t, started)), (t.dest, t.size or 0)]
        return [(t.dest, need_bytes(t, started))]

    for t in new_tasks:
        for path, n in parts(t):
            k = key(path)
            need[k] = need.get(k, 0) + n
            where.setdefault(k, path)
    for t in pending_tasks:
        for path, n in parts(t):
            k = key(path)
            if k in need:
                need[k] += n
    out = []
    for k, n in need.items():
        free = free_bytes(where[k])
        if free is not None and n > free:
            label = k if sys.platform == "win32" else _volume_name(where[k])
            out.append((label, n, free))
    return out


def _volume_name(path: str) -> str:
    if sys.platform != "darwin":
        return existing_parent(path)
    from . import mac
    try:
        root = mac.mount_of(path)[0]
    except Exception:  # noqa: BLE001
        return existing_parent(path)
    return root[len("/Volumes/"):] if root.startswith("/Volumes/") else "맥 디스크"


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u in ("B", "KB") else f"{n:.1f} {u}"
        n /= 1024
    return ""
