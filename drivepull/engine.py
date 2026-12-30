"""멀티 커넥션 분할 다운로드 엔진.

- 파일 하나를 여러 구간으로 나눠 동시에 받는다 (HTTP Range).
- 먼저 끝난 연결은 남은 구간이 가장 큰 연결의 뒤쪽 절반을 가져가서 끝까지 속도를 유지한다.
- 구간 진행 상태를 <파일>.drivepull.json 에 주기적으로 저장해서 일시정지, 앱 종료, 네트워크 끊김 후에도 이어받는다.
"""
from __future__ import annotations

import errno
import heapq
import hashlib
import json
import os
import random
import sys
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import requests
from requests.adapters import HTTPAdapter

from .disk import volume_missing
from .log import log
from .store import save_json, typed

CHUNK = 1 << 20            # 1 MiB 단위로 읽기
MIN_SPLIT = 4 << 20        # 구간을 나눌 최소 크기
BLOCK = 64 << 20           # 빈 자리를 건너뛰어 쓸 수 없는 드라이브(exFAT 등)에서 앞에서부터 차례로 받는 조각의 크기
MAX_RETRY = 10
STATE_SAVE_INTERVAL = 1.0
AUTO_START = 8             # 자동 조절 시작 연결 수 (이전 고정 기본값과 같음)
TUNE_WINDOW = 2.0          # 속도 측정 간격(초)
TUNE_GAIN = 1.08           # 연결을 늘렸을 때 이만큼(8%) 이상 빨라져야 유지
TUNE_SETTLE = 1.5          # 새 연결이 첫 데이터를 받기까지 기다린 뒤 재기 시작(구글 응답 ~1초)
TUNE_FAST = 1.4            # 늘렸을 때 이만큼(40%) 이상 빨라지면 다음엔 두 배로 늘림
PART_SUFFIX = ".drivepull"
NET_WAITS = (20, 40, 60, 120, 300)   # 연결이 끊겼을 때 다시 시도하기까지 기다리는 시간(초)
SYNC_INTERVAL = 3.0        # NAS 에 받을 때: 이 간격으로 "여기까지는 NAS 에 확실히 적힘"을 확인하고 기록
REWIND = 16 << 20          # 저장 위치가 끊겼다가 이어받을 때 구간마다 이만큼은 다시 받음
SMALL_FILE = 32 << 20      # 이 크기까지는 "작은 파일": 나누지 않고 요청 하나로 받고, 큰 파일과 따로 여러 개를 동시에 받음
ANON_SMALL = 4             # 로그인 없이 받을 때 동시에 받는 작은 파일 수 (구글이 로그인 없는 요청을 더 쉽게 막음)
SETTLE = 60.0              # 저장한 지 이만큼(초) 지난 데이터는 디스크에 실제로 적혔다고 봄 (Windows 는 모아 뒀다가 몇 초 뒤에 씀)
RENAME_WAITS = (0.1, 0.2, 0.4, 0.8, 1.5, 2.0) if sys.platform == "win32" else ()   # 백신·탐색기가 파일을 잠깐 잡고 있을 때
STUCK = 10.0               # 저장이 이만큼(초) 끝나지 않으면 "저장 위치 응답 없음"으로 표시 (맥은 NAS 가 꺼지면 10분까지 붙잡혀 있음)
PER_CONN_RATE = 2 << 20    # 속도 제한 중에는 연결 하나가 최소 이만큼(초당 2MB)은 받도록 연결 수를 줄임


# ---------------------------------------------------------------- errors
class DownloadError(Exception):
    """재시도해도 해결되지 않는 오류."""


class QuotaExceeded(DownloadError):
    """구글의 다운로드 할당량 초과."""


class NetworkError(DownloadError):
    """인터넷이 끊기는 등 잠시 뒤 다시 하면 되는 오류. 받은 부분은 두고 자동으로 다시 시도한다."""


class StorageError(DownloadError):
    """저장 위치(NAS, 외장 디스크)에 잠깐 닿지 않음. 받은 부분은 두고 다시 연결되면 자동으로 이어받는다."""
    vague = False       # 끊긴 것 같지만 확실하지 않음


class NoRange(DownloadError):
    """서버가 구간 요청을 무시하고 파일 전체를 보냄: 연결 하나로 처음부터 받아야 함."""


class Corrupt(DownloadError):
    """다 받았는데 드라이브의 검사값과 다름 (받다가 손상됐거나, 목록을 읽은 뒤 드라이브의 파일이 바뀜)."""


class SourceChanged(DownloadError):
    """목록을 읽은 뒤 드라이브의 파일이 바뀜 (크기가 다름)."""

    def __init__(self, size: int):
        super().__init__("원본 파일이 바뀌었습니다")
        self.size = size


# 기다려도 해결되지 않는 저장 오류 (사람이 고쳐야 함)
_FULL_WIN = (39, 112, 1295)                     # 디스크 가득 참, 할당량 초과
_HARD_WIN = (5, 19, 82, 87, 123, 161, 183, 206, 267, 1314)   # 권한 없음, 쓰기 금지, 잘못된 이름, 너무 긴 경로 등
_HARD_ERRNO = (errno.EACCES, errno.EPERM, errno.EROFS, errno.ENAMETOOLONG, errno.ENOTDIR, errno.EISDIR,
               errno.EEXIST, errno.EINVAL, errno.ELOOP)


def storage_error(e: OSError, doing: str = "저장 위치에 쓸 수 없습니다", opened: bool = False) -> DownloadError:
    """파일을 읽고 쓰다 난 오류를 구분한다: 기다리면 되는 것(NAS 연결 끊김 등)은 StorageError, 아니면 DownloadError.
    opened: 이미 열어 둔 파일에 쓰다가 난 오류."""
    win = getattr(e, "winerror", None)
    if isinstance(e.filename, str) and volume_missing(e.filename):
        # 맥: 빠진 드라이브에 폴더를 만들려고 하면 "권한 없음"이라고 나온다
        return StorageError(f"저장 위치에 닿지 않습니다: {e}")
    if win in _FULL_WIN or e.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        return DownloadError("디스크 공간이 부족합니다")
    if win == 223 or e.errno == errno.EFBIG:
        return DownloadError("이 드라이브에는 이렇게 큰 파일을 저장할 수 없습니다 (FAT32 는 파일 하나에 4GB 까지)")
    # Windows 오류 번호가 있으면 그것만 본다. 파일을 열거나 쓸 때는 번호 없이 오는데, 그때는 NAS 끊김(59, 64, 1231 등)이
    # 모두 EINVAL(잘못된 인수)로, 장치가 준비 안 됨(21)은 EACCES(권한 없음)로 바뀌어서 온다. 열려 있던 파일에 쓰다가
    # 갑자기 권한이 없어지거나 이름이 잘못될 수는 없으므로 끊긴 것으로 보고, 계속되면 그때 오류로 바꾼다 (vague).
    vague = win is None and (opened or e.errno == errno.EINVAL)
    hard = win in _HARD_WIN if win is not None else e.errno in _HARD_ERRNO and not vague
    if hard:
        return DownloadError(f"{doing}: {e}")
    err = StorageError(f"저장 위치에 닿지 않습니다: {e}")
    err.vague = vague
    return err


def really_missing(path: str) -> bool:
    """파일이 정말 없는지. Windows 는 NAS 가 끊겨 있어도 "파일 없음"이라고 알려주므로 Windows 오류 번호로 구분한다
    (2 = 폴더는 있는데 파일이 없음, 3·53·67 = 경로에 닿지 않음). 맥은 드라이브가 연결돼 있는지를 본다."""
    if volume_missing(path):
        return False
    try:
        os.stat(fs_path(path))
    except FileNotFoundError as e:
        return getattr(e, "winerror", None) in (None, 2)
    except OSError:
        pass
    return False


def is_network_error(e: BaseException) -> bool:
    if isinstance(e, (NetworkError, TransientError, requests.RequestException)):
        return True
    # 로그인 토큰을 새로 받으려다 인터넷이 없어서 실패한 경우
    return type(e).__name__ == "TransportError" and (type(e).__module__ or "").startswith("google.auth")


class Throttled(NetworkError):
    """구글이 요청이 많다고 거절함 (429 등). 잠시 쉬었다가 자동으로 다시 받는다."""


def net_error(e: BaseException) -> NetworkError:
    """재시도 한도까지 실패한 원인을 구분해서 알려준다: 인터넷이 끊긴 것인지, 구글 서버가 거절·지연한 것인지."""
    if isinstance(e, requests.RequestException) or getattr(e, "conn", False):
        return NetworkError(f"연결이 끊겼습니다: {e}")
    if getattr(e, "throttle", False):
        return Throttled(f"구글 요청 제한: {e}")
    return NetworkError(f"구글 서버가 응답하지 않습니다: {e}")


class Pacer:
    """작은 파일을 동시에 몇 개 받을지, 새 파일을 지금 시작해도 되는지 정한다.

    구글이 요청이 많다고 거절하면(429, 안내 페이지 등):
      - 동시에 받는 작은 파일 수를 절반으로 줄이고
      - 잠깐(15초부터 두 배씩, 최대 5분) 새 파일을 시작하지 않는다. 받던 파일은 각자 기다렸다가 다시 시도한다.
    그 뒤 30초 동안 거절이 없으면 하나씩 다시 늘린다. 단, 거절당했던 개수까지는 30분 동안 다시 올리지 않는다.
    """
    START, TOP = 6, 10
    COOL = (15, 30, 60, 120, 300)
    STEP = 30.0
    FORGET = 1800.0

    def __init__(self):
        self.lock = threading.Lock()
        self.limit = self.START
        self.top = self.TOP
        self.hold_until = 0.0       # 이 시각(monotonic)까지는 새로 시작하지 않음
        self.streak = 0             # 연달아 걸린 횟수
        self.hits = 0               # 이번 실행에서 걸린 횟수
        self.last_hit = 0.0
        self._stepped = 0.0

    def hit(self, wait: float | None = None) -> None:
        now = time.monotonic()
        with self.lock:
            self.last_hit = now
            if now < self.hold_until:
                # 이미 쉬는 중: 줄이기 전에 보낸 요청들이 받은 거절이므로 한 번으로 침 (서버가 더 기다리라고 하면 그만큼은 늘림)
                self.hold_until = max(self.hold_until, now + min(wait or 0.0, 300.0))
                return
            self.top = max(1, self.limit - 1)
            self.limit = max(1, self.limit // 2)
            cool = self.COOL[min(self.streak, len(self.COOL) - 1)]
            self.streak += 1
            self.hits += 1
            self.hold_until = max(self.hold_until, now + max(cool, min(wait or 0.0, 300.0)))
            self._stepped = now
        log.warning("구글 요청 제한: 작은 파일 동시 %d개로 줄이고 %d초 쉼", self.limit, cool)

    def tick(self, now: float) -> None:
        with self.lock:
            if not self.last_hit:
                return
            quiet = now - self.last_hit
            if quiet > self.FORGET:
                self.top, self.streak = self.TOP, 0
            if now >= self.hold_until and self.limit < self.top and now - self._stepped >= self.STEP \
                    and quiet >= self.STEP:
                self.limit += 1
                self._stepped = now

    def cooling(self, now: float | None = None) -> float:
        """새로 시작하면 안 되는 남은 시간(초). 0 이면 시작해도 됨."""
        return max(0.0, self.hold_until - (time.monotonic() if now is None else now))

    @property
    def slowed(self) -> bool:
        return self.hits > 0 and (self.cooling() > 0 or self.limit < self.START)


class SessionPool:
    """작은 파일을 연달아 받을 때 구글과의 연결을 다시 쓴다 (파일마다 새로 연결하면 그만큼 느림).
    세션 하나는 한 번에 한 파일만 쓴다."""

    def __init__(self, keep: int = 12):
        self.keep = keep
        self.lock = threading.Lock()
        self.idle: list[requests.Session] = []

    def get(self) -> requests.Session:
        with self.lock:
            if self.idle:
                return self.idle.pop()
        return make_session()

    def put(self, sess: requests.Session) -> None:
        with self.lock:
            if len(self.idle) < self.keep:
                self.idle.append(sess)
                return
        sess.close()

    def close(self) -> None:
        with self.lock:
            idle, self.idle = self.idle, []
        for sess in idle:
            sess.close()


class RateLimiter:
    """전체 다운로드 속도 제한. 모든 연결이 같이 쓴다. rate() 가 0 이면 제한 없음."""

    BURST = 0.3     # 이만큼(초)은 모아서 한 번에 받아도 됨

    def __init__(self, rate: Callable[[], float]):
        self.rate = rate
        self.lock = threading.Lock()
        self.next = 0.0

    def take(self, n: int, stop: threading.Event) -> None:
        rate = self.rate()
        if rate <= 0 or n <= 0:
            return
        with self.lock:
            now = time.monotonic()
            at = max(self.next, now - self.BURST)
            self.next = at + n / rate
            wait = at - now
        if wait > 0:
            stop.wait(min(wait, 30.0))


class _WriteFailed(Exception):
    """받은 데이터를 파일에 쓰다가 난 오류 (네트워크 쪽 오류와 구분하려고 감싼다)."""

    def __init__(self, err: OSError, opened: bool = True):
        super().__init__(str(err))
        self.err = err
        self.opened = opened


class TransientError(Exception):
    """재시도할 만한 일시적 오류 (429, 5xx 등)."""

    def __init__(self, msg: str, wait: float | None = None, throttle: bool = False, conn: bool = False):
        super().__init__(msg)
        self.wait = wait
        self.throttle = throttle   # 구글 요청 제한 (자동 조절이 연결을 줄이는 신호)
        self.conn = conn           # 서버까지 가지도 못함 (인터넷 끊김)


@dataclass
class ProbeResult:
    size: Optional[int]
    supports_range: bool
    filename: Optional[str] = None


# ---------------------------------------------------------------- utils
def fs_path(p: str) -> str:
    """Windows 260자 경로 제한 우회."""
    if sys.platform == "win32":
        ap = os.path.abspath(p)
        if len(ap) >= 240 and not ap.startswith("\\\\?\\"):
            if ap.startswith("\\\\"):
                return "\\\\?\\UNC\\" + ap[2:]
            return "\\\\?\\" + ap
        return ap
    return p


def name_key(path: str) -> str:
    """같은 파일을 가리키는 경로인지 비교하는 값. Windows 와 맥은 대소문자를 구분하지 않고,
    맥은 한글을 풀어 쓴 이름(NFD)과 모아 쓴 이름(NFC)도 같은 파일로 본다."""
    if sys.platform == "darwin":
        return unicodedata.normalize("NFC", path).lower()
    return os.path.normcase(path)


def flush_file(fd: int, remote: bool = False) -> None:
    """지금까지 쓴 내용이 디스크에 실제로 적히게 한다. 맥의 fsync 는 디스크 안의 임시 기억 장치까지만 보내므로 전용 명령을 쓴다.
    내 맥의 디스크는 '이 뒤에 쓰는 것보다 먼저 적힘'만 보장하면 되고(빠름), NAS 는 끝까지 적히게 한다."""
    if sys.platform == "darwin":
        import fcntl
        for cmd in (51,) if remote else (85, 51):          # F_FULLFSYNC, F_BARRIERFSYNC
            try:
                fcntl.fcntl(fd, cmd)
                return
            except OSError as e:
                if e.errno not in (errno.ENOTSUP, errno.EINVAL, errno.ENOTTY, getattr(errno, "EOPNOTSUPP", -1)):
                    raise
    os.fsync(fd)


def write_all(fh, data) -> None:
    """data 를 끝까지 쓴다. 버퍼 없이 연 파일은 디스크가 거의 찼을 때 일부만 쓰고 오류 없이 돌아올 수 있는데,
    그걸 모르고 넘어가면 파일 중간이 0 으로 비게 된다."""
    n = fh.write(data)
    if n is None or n == len(data):
        return
    view = memoryview(data)
    while n < len(view):
        more = fh.write(view[n:])
        if not more:
            raise OSError(errno.EIO, "쓰지 못함")
        n += more


def _set_sparse(fh, on: bool = True) -> bool:
    """NTFS에서 큰 파일을 미리 잡을 때 0으로 채우는 지연을 없앤다 (Windows 전용)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        handle = msvcrt.get_osfhandle(fh.fileno())
        FSCTL_SET_SPARSE = 0x000900C4
        flag = ctypes.c_ubyte(1 if on else 0)
        ret = wintypes.DWORD(0)
        ok = ctypes.windll.kernel32.DeviceIoControl(
            wintypes.HANDLE(handle), FSCTL_SET_SPARSE, ctypes.byref(flag), 1, None, 0,
            ctypes.byref(ret), None)
        return bool(ok)
    except Exception:  # noqa: BLE001
        return False


def _win_set_eof(fh, size: int) -> bool:
    """SetFilePointerEx + SetEndOfFile 로 크기만 지정 (0 채우기 없음)."""
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
                                         ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
        k32.SetFilePointerEx.restype = wintypes.BOOL
        k32.SetEndOfFile.argtypes = [wintypes.HANDLE]
        k32.SetEndOfFile.restype = wintypes.BOOL
        h = wintypes.HANDLE(msvcrt.get_osfhandle(fh.fileno()))
        return bool(k32.SetFilePointerEx(h, size, None, 0)) and bool(k32.SetEndOfFile(h))
    except Exception:  # noqa: BLE001
        return False


def boot_time() -> float:
    """이 PC 가 켜진 시각. 다르면 그 사이에 PC 가 다시 켜진 것."""
    # 맥의 monotonic 은 잠자는 동안 멈춰 있어서, 잠들었다 깨기만 해도 다시 켜진 것처럼 보인다
    clock = getattr(time, "CLOCK_MONOTONIC_RAW", None) if sys.platform == "darwin" else None
    return time.time() - (time.clock_gettime(clock) if clock is not None else time.monotonic())


def replace_file(src: str, dst: str, move: Callable = os.replace) -> None:
    """이름 바꾸기 (폴더는 move=os.rename). Windows 는 방금 닫은 파일을 백신이나 탐색기가 잠깐 잡고 있으면 거절하므로 잠시 다시 해 본다."""
    for wait in RENAME_WAITS:
        try:
            move(fs_path(src), fs_path(dst))
            return
        except PermissionError:
            time.sleep(wait)
    move(fs_path(src), fs_path(dst))


def preallocate(path: str, size: int) -> bool:
    """받을 파일 크기만큼 미리 잡는다. 순간적으로 끝나면 True.

    Python 의 truncate() 는 Windows 에서 늘린 만큼 0을 실제로 써서 40GB면 수십 초가 걸린다.
    sparse 지정 후 SetEndOfFile 로 크기만 바꾼다.
    빈 자리를 건너뛰어 쓸 수 없는 드라이브(exFAT, HFS+, 종류를 모르는 NAS)면 False: 앞에서부터 받아야 한다.
    """
    if sys.platform == "darwin":
        from . import mac
        try:
            if mac.mount_of(path)[1] != "apfs":
                open(fs_path(path), "wb").close()       # HFS+ 는 크기를 늘리는 것만으로 0 을 다 채움 (2GB 에 10초)
                return False
        except OSError:
            raise
        except Exception:  # noqa: BLE001
            pass
    with open(fs_path(path), "wb") as f:
        if sys.platform == "win32":
            sparse = _set_sparse(f, True)
            if _win_set_eof(f, size):
                return sparse
        f.truncate(size)
        return True


HDD_MAX_CONNS = 4
_disk_cache: dict[str, Optional[bool]] = {}
disk_debug: dict[str, str] = {}   # 판별 실패 원인 (진단용)


def disk_is_hdd(path: str) -> Optional[bool]:
    """저장 위치가 HDD(탐색 지연 있는 디스크)면 True, SSD면 False, 모르면 None (네트워크 드라이브 등).

    Windows IOCTL_STORAGE_QUERY_PROPERTY / StorageDeviceSeekPenaltyProperty 사용 (관리자 권한 불필요).
    """
    if sys.platform == "darwin":
        from . import mac
        try:
            where, _, local = mac.mount_of(path)
            if where not in _disk_cache:
                ssd = mac.solid_state(path) if local else None
                _disk_cache[where] = None if ssd is None else not ssd
            return _disk_cache[where]
        except Exception as e:  # noqa: BLE001
            disk_debug[path] = repr(e)
            return None
    if sys.platform != "win32":
        return None
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if not drive or drive.startswith("\\\\"):
        return None
    key = drive.upper()
    if key in _disk_cache:
        return _disk_cache[key]
    result: Optional[bool] = None
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                        ctypes.c_void_p]
        k32.DeviceIoControl.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.CreateFileW(f"\\\\.\\{drive}", 0, 3, None, 3, 0, None)  # 접근 0, 읽기·쓰기 공유, OPEN_EXISTING
        if h and h != wintypes.HANDLE(-1).value:
            class Query(ctypes.Structure):
                _fields_ = [("PropertyId", wintypes.DWORD), ("QueryType", wintypes.DWORD),
                            ("AdditionalParameters", ctypes.c_ubyte * 1)]

            class SeekPenalty(ctypes.Structure):
                _fields_ = [("Version", wintypes.DWORD), ("Size", wintypes.DWORD),
                            ("IncursSeekPenalty", wintypes.BOOLEAN)]

            class Trim(ctypes.Structure):
                _fields_ = [("Version", wintypes.DWORD), ("Size", wintypes.DWORD),
                            ("TrimEnabled", wintypes.BOOLEAN)]

            ret = wintypes.DWORD(0)
            q = Query(7, 0)   # StorageDeviceSeekPenaltyProperty, PropertyStandardQuery
            out = SeekPenalty()
            if k32.DeviceIoControl(h, 0x2D1400, ctypes.byref(q), ctypes.sizeof(q),
                                   ctypes.byref(out), ctypes.sizeof(out), ctypes.byref(ret), None):
                result = bool(out.IncursSeekPenalty)
            else:
                disk_debug[key] = f"seek penalty 조회 실패 err={ctypes.get_last_error()}"
                q2 = Query(8, 0)   # StorageDeviceTrimProperty: TRIM 이 켜져 있으면 SSD
                tr = Trim()
                if k32.DeviceIoControl(h, 0x2D1400, ctypes.byref(q2), ctypes.sizeof(q2),
                                       ctypes.byref(tr), ctypes.sizeof(tr), ctypes.byref(ret), None) \
                        and tr.TrimEnabled:
                    result = False
                else:
                    disk_debug[key] += f", trim 조회 err={ctypes.get_last_error()}"
            k32.CloseHandle(h)
        else:
            disk_debug[key] = f"볼륨 열기 실패 err={ctypes.get_last_error()}"
    except Exception as e:  # noqa: BLE001
        disk_debug[key] = repr(e)
        result = None
    _disk_cache[key] = result
    return result


def _range_total(cr: str) -> Optional[int]:
    import re
    m = re.match(r"bytes \d+-\d+/(\d+)", cr or "")
    return int(m.group(1)) if m else None


def make_session() -> requests.Session:
    s = requests.Session()
    ad = HTTPAdapter(pool_connections=2, pool_maxsize=4, max_retries=0)
    s.mount("https://", ad)
    s.mount("http://", ad)
    s.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DRIVEPULL"
    return s


def human_size(n) -> str:
    if n is None:
        return "크기 모름"
    n = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u in ("B", "KB") else f"{n:.1f} {u}"
        n /= 1024
    return ""


def _move_new(src: str, dst: str) -> None:
    """이름을 바꾸되, 그 이름의 파일이 이미 있으면 덮어쓰지 않고 FileExistsError. (Windows 의 rename 이 원래 그렇게 동작함)"""
    if sys.platform == "darwin":
        from . import mac
        if mac.rename_new(src, dst):
            return
    if sys.platform != "win32" and os.path.exists(dst):
        raise FileExistsError(errno.EEXIST, "이미 있음", dst)
    os.rename(src, dst)


def place_file(src: str, dest: str) -> str:
    """다 받은 파일을 제자리에 놓고 그 경로를 돌려준다. 같은 이름이 있으면 번호를 붙이고, 있던 파일은 절대 덮어쓰지 않는다
    (NAS 가 끊긴 순간에 확인하면 "없음"으로 보여서, 확인만 믿으면 덮어쓸 수 있음)."""
    for _ in range(100):
        to = unique_path(dest)
        try:
            replace_file(src, to, _move_new)
            return to
        except FileExistsError:
            continue
    raise OSError(errno.EEXIST, "저장할 이름을 정하지 못함", dest)


def unique_path(path: str) -> str:
    if not os.path.exists(fs_path(path)):
        return path
    root, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(fs_path(f"{root} ({i}){ext}")):
        i += 1
    return f"{root} ({i}){ext}"


def md5_file(path: str, progress: Callable[[int], None] | None = None,
             stop: threading.Event | None = None) -> Optional[str]:
    h = hashlib.md5()
    done = 0
    with open(fs_path(path), "rb") as f:
        while True:
            if stop is not None and stop.is_set():
                return None
            b = f.read(8 << 20)
            if not b:
                break
            h.update(b)
            done += len(b)
            if progress:
                progress(done)
    return h.hexdigest()


# ---------------------------------------------------------------- task
STATUS_LABEL = {
    "queued": "대기",
    "starting": "연결 중",
    "downloading": "다운로드 중",
    "paused": "일시정지",
    "verifying": "검증 중",
    "moving": "저장 위치로 옮기는 중",
    "unzipping": "압축 푸는 중",
    "done": "완료",
    "skipped": "이미 있음",
    "error": "오류",
    "waiting": "구글 제한 대기",
    "offline": "연결 끊김",
    "canceled": "취소됨",
}
UNFINISHED = ("queued", "starting", "downloading", "paused", "verifying", "moving", "error", "waiting", "offline")
AFTER = ("verifying", "moving", "unzipping")   # 다 받은 뒤의 마무리: 다운로드 칸을 차지하지 않음
PARKED = ("waiting", "offline")      # 정해진 시각에 자동으로 다시 시도하는 상태


def left_bytes(t: "Task") -> int:
    """이 파일에 남은 양. 임시 폴더에서 옮기거나 압축을 푸는 중이면 그 작업의 남은 양."""
    if not t.size:
        return 0
    return max(0, t.size - (t.verify_bytes if t.status in ("moving", "unzipping") else t.done_bytes))


def eta(t: "Task") -> Optional[float]:
    """이 파일의 남은 시간(초). 모르면 None."""
    if t.status not in ("downloading", "starting", *AFTER) or not t.size or t.speed <= 1 or t.pace <= 1:
        return None
    return left_bytes(t) / t.pace


def total_eta(tasks: list["Task"]) -> Optional[float]:
    """전부 끝날 때까지 남은 시간(초). 지금 받는 파일은 각자의 남은 시간대로 끝나고, 끝난 자리에 다음 파일이 들어온다고 본다.
    (남은 용량 합계 ÷ 속도 합계로 하면, 작은 파일이 먼저 끝난 뒤에도 그 속도까지 큰 파일에 쓰는 셈이라
    전체가 파일 하나보다 먼저 끝나는 것으로 나온다)"""
    live = [t for t in tasks if t.status in ("downloading", "starting", *AFTER)]
    known = [t.pace for t in live if eta(t) is not None]
    if not known:
        return None
    usual = sum(known) / len(known)
    ends = [e if (e := eta(t)) is not None else left_bytes(t) / usual for t in live]
    rest = [left_bytes(t) / usual for t in tasks if t.status in ("queued", *PARKED)]
    if len(rest) > 2000:          # 아주 많으면 자리마다 고르게 나뉜다고 봐도 차이가 없음
        return max(max(ends), (sum(ends) + sum(rest)) / len(ends))
    heapq.heapify(ends)
    for sec in rest:
        heapq.heapreplace(ends, ends[0] + sec)
    return max(ends)


STATUSES = {*UNFINISHED, *AFTER, "done", "skipped", "canceled"}
LIMIT_WAITS = (10, 30, 60, 120)   # 구글 제한 시 재시도 대기(분)


@dataclass
class Task:
    name: str
    dest: str
    source: dict
    size: Optional[int] = None
    md5: Optional[str] = None
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "queued"
    done_bytes: int = 0
    error: str = ""
    note: str = ""
    retry_at: float = 0.0     # 구글 제한 대기 후 자동 재시도 시각 (epoch)
    limit_hits: int = 0
    net_hits: int = 0         # 연결 끊김으로 연달아 멈춘 횟수
    net_mark: int = 0         # 그때 받아둔 양 (그 뒤로 더 받았으면 횟수를 처음부터)
    verified: bool = False    # 다 받은 뒤 드라이브의 MD5 와 맞는지 확인함
    stage: str = ""           # 값이 있으면 이 폴더(내 PC)에 먼저 받고 다 받은 뒤 dest 로 옮김 (NAS 저장용)
    rewind: bool = False      # 저장 위치가 끊겨서 멈춤: 이어받을 때 구간마다 조금씩 다시 받음
    unzipped: str = ""        # zip 을 풀어 둔 폴더 (풀었을 때만)
    zip_removed: bool = False  # 다 풀고 확인한 뒤 zip 파일을 지움
    unzip_todo: bool = False  # 압축을 푸는 중에 앱이 꺼짐: 다음에 켜면 이어서 풂
    # 런타임 전용
    speed: float = 0.0
    pace: float = 0.0         # 남은 시간 계산용 속도: 최근 10초쯤의 평균 (순간 속도로 나누면 숫자가 계속 출렁임)
    pace_n: int = 0
    pace_moving: bool = False
    connections: int = 0
    verify_bytes: int = 0
    was_active: bool = False  # 지난번 앱이 꺼질 때 받는 중이었음 (다시 켜면 이어받기)
    disk_stuck: bool = False  # 저장 위치가 응답하지 않음
    disk_wait: float = 0.0    # 최근 몇 초 동안 연결들이 저장을 기다린 시간의 비율 (높으면 저장 위치가 병목)

    PERSIST = ("name", "dest", "source", "size", "md5", "uid", "status",
               "done_bytes", "error", "note", "retry_at", "limit_hits", "net_hits", "net_mark", "verified", "stage",
               "rewind", "unzipped", "zip_removed", "unzip_todo")

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.PERSIST}

    @classmethod
    def from_dict(cls, d: dict) -> "Task":
        t = cls(**{k: v for k, v in typed(cls, d).items() if k in cls.PERSIST})
        if not isinstance(t.source.get("id"), str) or not t.dest:
            raise TypeError("무엇을 어디에 받는지 알 수 없는 줄")
        if t.status not in STATUSES:
            t.status = "paused"
        if t.status == "unzipping":
            # 압축을 푸는 중에 앱이 갑자기 꺼짐: 파일은 다 받은 상태이므로 다시 받지 않고 압축만 다시 풂
            t.status = "done"
            t.unzip_todo = True
        if t.status in ("downloading", "starting", "queued", "offline") + AFTER:
            t.status = "paused"
            t.was_active = True
        return t

    @property
    def part_path(self) -> str:
        if self.stage:
            return os.path.join(self.stage, self.uid + PART_SUFFIX)
        return self.dest + PART_SUFFIX

    @property
    def state_path(self) -> str:
        return self.part_path + ".json"


# ---------------------------------------------------------------- segmented download
class _Seg:
    __slots__ = ("start", "end", "pos", "active")

    def __init__(self, start: int, end: int, pos: int | None = None):
        self.start = start
        self.end = end          # inclusive
        self.pos = start if pos is None else pos
        self.active = False

    @property
    def remaining(self) -> int:
        return max(0, self.end - self.pos + 1)


class SegmentedDownload:
    def __init__(self, task: Task, source, connections: int, stop: threading.Event,
                 status_cb: Callable[[str], None] | None = None,
                 auto: bool = False, start: int | None = None, limiter: RateLimiter | None = None,
                 small: bool = False, sessions: "SessionPool | None" = None,
                 on_throttle: Callable[[float | None], None] | None = None):
        self.task = task
        self.source = source
        self.small = small                  # 작은 파일이면 나누지 않고 요청 하나로 받음
        self.sessions = sessions
        self.on_throttle = on_throttle or (lambda wait: None)
        self._had_state = False
        self.connections = max(1, min(connections, getattr(source, "max_connections", connections)))
        self.min_split = getattr(source, "min_split", MIN_SPLIT)
        self.hdd = disk_is_hdd(task.part_path if task.stage else task.dest) is True
        if self.hdd and self.connections > HDD_MAX_CONNS:
            # HDD에 여러 위치를 동시에 쓰면 헤드가 왔다 갔다 해서 오히려 느려짐
            self.connections = HDD_MAX_CONNS
            task.note = f"HDD 감지: 연결 {HDD_MAX_CONNS}개로 제한"
        self.auto = auto
        self.limiter = limiter
        self._cap_seen = self.connections
        # 연결이 끊겨서 다시 시도하는 중이면 오래 붙잡지 않고 바로 "연결 끊김"으로 돌아감
        self.max_retry = MAX_RETRY if not task.net_hits else 3
        self.target = min(self.connections, max(1, start or AUTO_START)) if auto else self.connections
        self.best_target = self.target
        self.throttled = 0          # 429·요청 제한 응답 횟수
        self._retiring = 0
        self._tune_t = 0.0
        self._tune_c = 0
        self._tune_probe: Optional[tuple[int, float]] = None
        self._plateau_until = 0.0
        self._settle_until = 0.0
        self._best_rate = 0.0
        self._fast = True           # 처음엔 두 배씩 늘린다
        self.stop = stop                    # 밖에서 멈추라고 함 (일시정지, 취소, 앱 종료)
        self._abort = threading.Event()     # 안에서 난 오류로 모든 연결을 멈춤 (stop 과 섞이면 다른 방법으로 다시 받을 수 없음)
        self._marks: list[tuple[float, list]] = []     # (시각, 그때까지 받은 위치): 정전에 대비해 1분 전 위치를 함께 기록
        self._state_cost = 0.0
        self.known: Callable[[Task], bool] = lambda t: False   # 저장 위치의 파일이 전에 받은 그 파일이 맞는지 (기록으로 확인)
        self.comparing = False              # 이미 있는 파일과 내용을 비교하는 중 (다운로드 칸을 차지함)
        self.status_cb = status_cb or (lambda s: None)
        self.lock = threading.Lock()
        self.segs: list[_Seg] = []
        self.size: Optional[int] = None
        self.counter = 0            # 이번 세션에서 받은 바이트 (속도 계산용)
        self.moved = 0              # 임시 폴더에서 저장 위치로 옮긴 바이트
        self.net_time = 0.0         # 연결들이 데이터를 기다린 시간 합
        self.disk_time = 0.0        # 연결들이 저장을 기다린 시간 합
        self.storing: dict[int, float] = {}     # 지금 저장하는 중인 연결과 시작 시각
        self.fatal: Optional[BaseException] = None
        self.active_workers = 0
        self._single_done = 0
        self.skipped = False
        self._prefetch = None   # (구간, 시작 위치, 응답): 첫 요청 응답을 첫 구간에 그대로 사용
        # NAS 에 바로 받을 때는 Windows 가 아직 NAS 로 보내지 않은 데이터가 있을 수 있다. 그 상태에서 연결이 끊기면
        # 그 데이터는 사라지므로, "NAS 에 확실히 적힌 곳"까지만 진행 상태로 기록한다.
        # 외장 디스크도 같다: 뽑히는 순간 아직 적히지 않은 데이터가 사라진다.
        from .disk import is_external, is_network_path
        self.remote = is_network_path(task.part_path)
        self.sync = self.remote or is_external(task.part_path)
        self.blocks = False     # 앞에서부터 조각을 차례로 받음 (BLOCK)
        self._sync_fh = None
        self._sync_cost = 0.0
        self.syncs = 0          # NAS 에 적혔는지 확인한 횟수와 가장 오래 걸린 시간 (로그용)
        self.sync_max = 0.0
        self.lost = False       # 저장 오류가 났음: 이 뒤로는 진행 상태를 기록하지 않음 (마지막으로 확실한 기록에서 이어받음)
        self.manager_wake: Callable[[], None] = lambda: None
        self.space_check: Callable[[Task], None] = lambda t: None

    # ---- 진행률
    def done_bytes(self) -> int:
        if self.size is None or not self.segs:
            return self._single_done
        with self.lock:
            return sum(min(s.pos, s.end + 1) - s.start for s in self.segs)

    # ---- 상태 파일
    def _content_id(self) -> Optional[str]:
        """이어받기 기준 ID. 임시 사본은 원본과 내용이 같으므로 원본 ID 를 써서 받은 부분을 그대로 이어 씀."""
        s = self.task.source
        return s.get("copied_from") or s.get("id")

    def _load_state(self, size: int) -> bool:
        try:
            with open(fs_path(self.task.state_path), "r", encoding="utf-8") as f:
                self._had_state = True
                st = json.load(f)
        except ValueError:
            return False
        except FileNotFoundError as e:
            if really_missing(self.task.state_path):
                return False
            raise StorageError(f"저장 위치에 닿지 않습니다: {e}")
        except OSError as e:
            # 잠깐 못 읽는 것일 수 있다 (NAS 가 막 다시 붙는 중). 받은 부분을 버리고 처음부터 받지 않도록 다시 시도하게 함
            raise storage_error(e, "받던 파일의 기록을 읽을 수 없습니다")
        if not isinstance(st, dict) or st.get("size") != size or st.get("id") != self._content_id():
            return False
        safe = segs = st.get("segments")
        if not self.sync and not st.get("flushed") and "boot" in st:
            safe = st.get("old")
            if abs(st["boot"] - boot_time()) > 120:
                # 받는 도중에 PC 가 꺼졌다 켜짐 (정전, 블루스크린): 마지막에 받은 부분은 디스크에 적히지 않았을 수 있다.
                # 그대로 이어받으면 그 자리가 0 으로 채워진 채 남으므로, 확실히 적힌 1분 전 위치부터 다시 받는다.
                if not safe:
                    return False
                log.info("PC 가 갑자기 꺼졌던 파일: 마지막 1분치를 다시 받음: %s", self.task.name)
                segs = safe
        self.blocks = bool(st.get("blocks"))
        try:
            have = os.path.getsize(fs_path(self.task.part_path))
            if have != size and not self.blocks:
                return False
        except FileNotFoundError as e:
            if really_missing(self.task.part_path):
                return False
            raise StorageError(f"저장 위치에 닿지 않습니다: {e}")
        except OSError as e:
            raise storage_error(e, "받던 파일을 읽을 수 없습니다")
        try:
            self.segs = [_Seg(int(a), int(b), int(p)) for a, b, p in segs]
        except (TypeError, ValueError):
            self.segs = []
            return False
        if safe:
            self._marks = [(float("-inf"), [list(x) for x in safe])]
        if self.blocks:
            self.segs.sort(key=lambda sg: sg.start)
            for sg in self.segs:            # 파일이 받는 만큼 커지므로, 파일 크기보다 뒤는 적히지 못한 부분
                sg.pos = max(sg.start, min(sg.pos, have))
        if self.task.rewind:
            # 저장 위치가 끊겨서 멈췄던 파일: 끊기는 순간 적히지 못한 부분이 있을 수 있어서 구간 끝을 조금씩 다시 받음
            last = max((sg.start for sg in self.segs if sg.pos > sg.start), default=0)
            for sg in self.segs:
                # 조각이 많을 때 다 받은 지 오래된 조각까지 되돌리지는 않음
                if not self.blocks or sg.pos <= sg.end or last - sg.start <= 4 * BLOCK:
                    sg.pos = max(sg.start, sg.pos - REWIND)
        return True

    def _save_state(self, flushed: bool = False) -> None:
        """flushed: 지금까지 받은 게 디스크에 실제로 적힌 걸 확인했음 (멈출 때)."""
        if self.lost:
            return
        with self.lock:
            segs = [[s.start, s.end, min(s.pos, s.end + 1)] for s in self.segs]
        now = time.monotonic()
        if not self._marks or now - self._marks[-1][0] >= 10:
            self._marks.append((now, segs))
        while len(self._marks) > 1 and now - self._marks[1][0] >= SETTLE:
            self._marks.pop(0)
        old = self._marks[0][1] if now - self._marks[0][0] >= SETTLE else None
        if self._sync_fh is not None:
            began = time.monotonic()
            self.storing[0] = time.perf_counter()
            try:
                flush_file(self._sync_fh.fileno(), True)     # 여기까지 받은 건 NAS(외장 디스크)에 확실히 적힘
            except OSError as e:
                self.lost = True
                self._fail(storage_error(e, opened=True))
                return
            finally:
                self.storing.pop(0, None)
            self._sync_cost = time.monotonic() - began
            self.syncs += 1
            self.sync_max = max(self.sync_max, self._sync_cost)
        st = {"id": self._content_id(), "size": self.size, "segments": segs, "boot": boot_time(), "old": old}
        if flushed:
            st["flushed"] = True
        if self.blocks:
            st["blocks"] = True
        tmp = self.task.state_path + ".tmp"
        began = time.monotonic()
        try:
            with open(fs_path(tmp), "w", encoding="utf-8") as f:
                json.dump(st, f)
                if not self.remote:
                    f.flush()
                    flush_file(f.fileno())     # 이름만 바뀌고 내용이 안 적힌 채 정전되면 기록이 통째로 사라짐
            os.replace(fs_path(tmp), fs_path(self.task.state_path))
        except OSError:
            pass
        self._state_cost = time.monotonic() - began

    def _flush_part(self) -> bool:
        """받은 데이터를 디스크에 실제로 적게 한다."""
        try:
            with open(fs_path(self.task.part_path), "r+b") as f:
                flush_file(f.fileno(), self.sync)
            return True
        except OSError:
            return False

    def _clear_state(self) -> None:
        for p in (self.task.state_path, self.task.state_path + ".tmp"):
            try:
                os.remove(fs_path(p))
            except OSError:
                pass

    # ---- 구간 배분
    def _acquire(self) -> Optional[_Seg]:
        with self.lock:
            for s in self.segs:
                if not s.active and s.remaining > 0:
                    s.active = True
                    return s
            # 남은 게 가장 큰 활성 구간을 반으로 쪼개서 가져온다
            best = max((s for s in self.segs if s.active), key=lambda s: s.remaining, default=None)
            if best is None or best.remaining < 2 * self.min_split:
                return None
            mid = best.pos + best.remaining // 2
            new = _Seg(mid, best.end)
            best.end = mid - 1
            new.active = True
            self.segs.append(new)
            return new

    def _halted(self) -> bool:
        return self.stop.is_set() or self._abort.is_set()

    def _fail(self, e: BaseException) -> None:
        with self.lock:
            if self.fatal is None:
                self.fatal = e
        self._abort.set()

    def wait(self, sec: float) -> bool:
        """sec 초 기다린다. 그 사이에 멈추라고 하거나 다른 연결에서 오류가 나면 바로 돌아온다. 멈춰야 하면 True."""
        end = time.monotonic() + sec
        while not self._halted():
            left = end - time.monotonic()
            if left <= 0:
                return False
            self.stop.wait(min(0.2, left))
        return True

    def _should_retire(self) -> bool:
        """자동 조절로 목표 연결 수가 줄면 남는 연결은 지금 구간을 반납하고 빠진다."""
        cap = self._conn_cap()
        if not self.auto and cap >= self.connections:
            return False
        with self.lock:
            if self.active_workers - self._retiring > min(self.target, cap):
                self._retiring += 1
                return True
        return False

    def _conn_cap(self) -> int:
        """지금 쓸 수 있는 최대 연결 수. 속도 제한이 걸려 있으면 연결마다 쉬는 시간이 길어지지 않게 줄인다."""
        rate = self.limiter.rate() if self.limiter is not None else 0
        if rate <= 0:
            return self.connections
        return max(1, min(self.connections, int(rate // PER_CONN_RATE)))

    def _fetch(self, seg: _Seg, sess: requests.Session, fh) -> bool:
        """구간을 받는다. 연결을 줄여야 해서 중간에 빠지면 True."""
        attempt = 0
        retire = False
        me = threading.get_ident()
        try:
            while seg.remaining > 0 and not self._halted() and not retire:
                try:
                    resp = self._take_prefetch(seg) or self.source.open(sess, seg.pos, seg.end)
                    try:
                        if resp.status_code == 200:
                            raise NoRange("서버가 구간 다운로드를 지원하지 않습니다")
                        if resp.status_code != 206:
                            raise DownloadError(f"서버 응답 {resp.status_code}")
                        cr = resp.headers.get("Content-Range", "")
                        if not cr.startswith(f"bytes {seg.pos}-"):
                            raise TransientError(f"잘못된 Content-Range: {cr}")
                        total = _range_total(cr)
                        if total is not None and self.size is not None and total != self.size:
                            raise SourceChanged(total)
                        mark = time.perf_counter()
                        empty = True
                        for chunk in resp.iter_content(CHUNK):
                            got = time.perf_counter()
                            if self._halted():
                                break
                            if self._should_retire():
                                retire = True
                                break
                            if not chunk:
                                continue
                            empty = False
                            with self.lock:
                                allowed = seg.end - seg.pos + 1
                                pos = seg.pos
                            if allowed <= 0:
                                break
                            data = chunk[:allowed]
                            self.storing[me] = got
                            try:
                                fh.seek(pos)
                                write_all(fh, data)
                            except OSError as e:
                                raise _WriteFailed(e)
                            finally:
                                self.storing.pop(me, None)
                            wrote = time.perf_counter()
                            with self.lock:
                                seg.pos = min(seg.pos + len(data), seg.end + 1) if seg.pos == pos else seg.pos
                                self.counter += len(data)
                                self.net_time += got - mark
                                self.disk_time += wrote - got
                            attempt = 0
                            if self.limiter is not None:
                                self.limiter.take(len(data), self)
                            mark = time.perf_counter()
                        if empty and not retire and not self._halted() and seg.remaining > 0:
                            raise TransientError("빈 응답")      # 쉬지 않고 계속 다시 요청하지 않게
                    finally:
                        resp.close()
                except DownloadError as e:
                    self._fail(e)
                    return False
                except _WriteFailed as w:
                    # 저장 오류: 같은 파일 핸들로 다시 써 봐야 소용없다 (NAS 가 끊기면 핸들이 죽음).
                    # 공간 부족 같은 건 바로 오류, 연결 끊김 같은 건 잠시 뒤 파일을 다시 열어 이어받는다.
                    self.lost = True
                    self._fail(storage_error(w.err, opened=True))
                    return False
                except (TransientError, requests.RequestException, OSError) as e:
                    if getattr(e, "throttle", False):
                        with self.lock:
                            self.throttled += 1
                        self.on_throttle(getattr(e, "wait", None))
                    attempt += 1
                    if attempt > self.max_retry:
                        self._fail(net_error(e))
                        return False
                    self.wait(getattr(e, "wait", None) or min(30.0, 1.5 ** attempt) + random.random())
        finally:
            with self.lock:
                seg.active = False
        return retire

    def _take_prefetch(self, seg: _Seg):
        with self.lock:
            pf = self._prefetch
            if pf is not None and pf[0] is seg and seg.pos == pf[1]:
                self._prefetch = None
                return pf[2]
        return None

    def _worker(self) -> None:
        sess = make_session()
        try:
            fh = open(fs_path(self.task.part_path), "r+b", buffering=0)
        except OSError as e:
            self._fail(storage_error(e, "파일을 열 수 없습니다"))
            return
        with self.lock:
            self.active_workers += 1
        retired = False
        try:
            while not self._halted():
                if self._should_retire():
                    retired = True
                    return
                seg = self._acquire()
                if seg is None:
                    return
                if self._fetch(seg, sess, fh):
                    retired = True
                    return
        except BaseException as e:  # noqa: BLE001
            self._fail(DownloadError(f"내부 오류: {e!r}"))
        finally:
            with self.lock:
                self.active_workers -= 1
                if retired:
                    self._retiring -= 1
            fh.close()
            sess.close()

    # ---- 단일 스트림 (크기를 모르거나 Range 미지원)
    def _run_single(self, first=None) -> bool:
        sess = make_session()
        self._single_done = 0
        attempt = 0
        while True:
            try:
                resp, first = (first, None) if first is not None else (self.source.open(sess, None, None), None)
                try:
                    if resp.status_code >= 400:
                        raise TransientError(f"서버 응답 {resp.status_code}")
                    with open(fs_path(self.task.part_path), "wb") as fh:
                        for chunk in resp.iter_content(CHUNK):
                            if self._halted():
                                return False
                            fh.write(chunk)
                            self._single_done += len(chunk)
                            self.counter += len(chunk)
                            if self.limiter is not None:
                                self.limiter.take(len(chunk), self.stop)
                finally:
                    resp.close()
                self.size = self._single_done
                return True
            except DownloadError:
                raise
            except (TransientError, requests.RequestException) as e:
                attempt += 1
                if attempt > MAX_RETRY:
                    raise net_error(e)
                self._single_done = 0
                if self.stop.wait(min(30.0, 1.5 ** attempt)):
                    return False

    # ---- 작은 파일
    def _run_small(self) -> bool:
        """작은 파일을 요청 하나로 받는다. 진행 상태 파일을 만들지 않아서, 중간에 멈추면 다음엔 처음부터 받는다.

        파일마다 드는 고정 시간(구글 응답 대기, 파일·기록 만들기)을 줄이는 게 목적이라
        연결은 다시 쓰고(SessionPool), 검사값은 받으면서 같이 계산한다.
        """
        t = self.task
        size = self.size
        check = bool(t.md5 and t.source.get("verify", True))
        attempt = 0
        other = -1              # 지난번 응답이 알려준 다른 크기
        while True:
            sess = self.sessions.get() if self.sessions is not None else make_session()
            reuse = False
            self._single_done = 0
            h = hashlib.md5() if check else None
            try:
                resp = self.source.open(sess, None, None)
                try:
                    if resp.status_code not in (200, 206):
                        raise TransientError(f"서버 응답 {resp.status_code}")
                    cl = resp.headers.get("Content-Length", "")
                    if resp.status_code == 200 and cl.isdigit() and int(cl) != size \
                            and not resp.headers.get("Content-Encoding"):
                        if int(cl) == other:            # 다시 물어봐도 같은 크기: 드라이브의 파일이 바뀐 것
                            raise SourceChanged(other)
                        other = int(cl)
                        raise TransientError(f"크기가 다름 ({cl}/{size})")
                    try:
                        fh = open(fs_path(t.part_path), "wb")
                    except OSError as e:
                        raise _WriteFailed(e, opened=False)
                    with fh:
                        mark = time.perf_counter()
                        for chunk in resp.iter_content(CHUNK):
                            got = time.perf_counter()
                            if self._halted():
                                break
                            if not chunk:
                                continue
                            self.storing[1] = got
                            try:
                                fh.write(chunk)
                            except OSError as e:
                                raise _WriteFailed(e)
                            finally:
                                self.storing.pop(1, None)
                            wrote = time.perf_counter()
                            if h is not None:
                                h.update(chunk)
                            self._single_done += len(chunk)
                            self.counter += len(chunk)
                            self.net_time += got - mark
                            self.disk_time += wrote - got
                            if self.limiter is not None:
                                self.limiter.take(len(chunk), self.stop)
                            mark = time.perf_counter()
                finally:
                    resp.close()
                if self._halted():
                    self._drop_part()           # 멈춤: 받다 만 조각은 남기지 않음 (다음엔 처음부터)
                    self._single_done = 0
                    return False
                if self._single_done != size:
                    raise TransientError(f"받은 크기가 다름 ({self._single_done}/{size})")
                reuse = True
            except _WriteFailed as w:
                raise storage_error(w.err, opened=w.opened)      # 저장 쪽 오류: 공간 부족이면 오류, NAS 끊김이면 기다렸다가 다시
            except SourceChanged:
                raise
            except (TransientError, requests.RequestException, OSError) as e:
                self._single_done = 0
                if getattr(e, "throttle", False):
                    # 구글이 요청이 많다고 거절: 여기서 붙잡고 다시 두드리지 않고, 전체 속도를 줄인 뒤 나중에 다시 받음
                    self.on_throttle(getattr(e, "wait", None))
                    raise net_error(e)
                attempt += 1
                if attempt > min(self.max_retry, 4):
                    raise net_error(e)
                if self.stop.wait(getattr(e, "wait", None) or min(20.0, 1.5 ** attempt) + random.random()):
                    self._drop_part()
                    return False
                continue
            finally:
                if reuse and self.sessions is not None:
                    self.sessions.put(sess)
                else:
                    sess.close()
            return self._finish(h.hexdigest() if h is not None else None)

    # ---- 실행
    def run(self) -> bool:
        """완료하면 True, 일시정지로 멈추면 False, 실패하면 예외."""
        t = self.task
        if volume_missing(t.dest):
            raise StorageError("저장 위치에 닿지 않습니다: 드라이브가 연결되어 있지 않음")
        os.makedirs(fs_path(os.path.dirname(t.dest) or "."), exist_ok=True)
        if t.stage:
            try:
                os.makedirs(fs_path(t.stage), exist_ok=True)
            except OSError as e:
                if os.path.exists(fs_path(t.part_path)):
                    raise DownloadError(f"임시 폴더를 쓸 수 없습니다: {e}")
                t.stage = ""
                t.note = "임시 폴더를 쓸 수 없어 저장 위치에 바로 받음"
                log.warning("임시 폴더를 쓸 수 없음 (%s): %s", e, t.name)

        first = None
        size = t.size
        resumed = size is not None and self._load_state(size)
        if size is None:
            # 크기를 모르면 0번 바이트부터 요청하고, 그 응답을 첫 구간 다운로드로 그대로 쓴다
            first = self._first_request()
            if first is None:
                return False
            if first.status_code == 206:
                size = _range_total(first.headers.get("Content-Range", ""))
            if size is None or first.status_code != 206:
                cl = first.headers.get("Content-Length")
                if first.status_code == 200 and cl and cl.isdigit():
                    t.size = int(cl)
                t.note = "단일 연결 (서버가 구간 다운로드를 지원하지 않음)"
                self.status_cb("downloading")
                if not self._run_single(first):
                    return False
                return self._finish()
            t.size = size
        self.size = size

        # 같은 파일이 이미 받아져 있으면 건너뛴다
        if not resumed and not t.source.get("force") and os.path.exists(fs_path(t.dest)) \
                and not os.path.exists(fs_path(t.part_path)) \
                and os.path.getsize(fs_path(t.dest)) == size:
            same = self._same_as_existing()
            if same is None:                # 비교하는 중에 멈춤
                if first is not None:
                    first.close()
                return False
            if same:
                if first is not None:
                    first.close()
                self.skipped = True
                self._single_done = size
                return True

        if size == 0:
            if first is not None:
                first.close()
            open(fs_path(t.part_path), "wb").close()
            return self._finish()

        if resumed and self.done_bytes() >= size:
            return self._finish()           # 다 받아 둔 파일 (검증·옮기기만 남음)

        try:
            self.space_check(t)
        except DownloadError:
            if first is not None:
                first.close()
            raise

        if self.small and not resumed and first is None and size <= SMALL_FILE:
            if self._had_state:
                self._clear_state()
            self.status_cb("downloading")
            return self._run_small()

        if not resumed:
            self._clear_state()
            # exFAT·HFS+ 는 파일 뒤쪽에 먼저 쓰면 그 앞을 모두 0 으로 채우느라 한참 멈춘다 (2GB 에 6초, 40GB 면 몇 분).
            # 그런 드라이브에서는 파일을 크게 나누지 않고 앞에서부터 조각을 차례로 받는다.
            self.blocks = not preallocate(t.part_path, size)
            if self.blocks:
                step = max(BLOCK, -(-size // 4000))
                self.segs = [_Seg(a, min(size, a + step) - 1) for a in range(0, size, step)]
            else:
                n = max(1, min(self.connections, size // self.min_split or 1))
                step = size // n
                self.segs = [_Seg(i * step, size - 1 if i == n - 1 else (i + 1) * step - 1) for i in range(n)]
            self._save_state()
        if first is not None:
            seg0 = next((sg for sg in self.segs if sg.start == 0 and sg.remaining > 0 and sg.pos == 0), None)
            if seg0 is not None:
                self._prefetch = (seg0, 0, first)
            else:
                first.close()

        if self.task.rewind:
            self._save_state()          # 되돌린 위치를 먼저 기록해 두고 표시를 지움 (그 사이에 꺼져도 다시 되돌리지 않게)
            self.task.rewind = False

        if self.done_bytes() >= size:
            return self._finish()

        self.status_cb("downloading")
        workers: list[threading.Thread] = []
        self._cap_seen = self._conn_cap()
        try:
            if self.sync:
                self._sync_fh = open(fs_path(t.part_path), "r+b", buffering=0)
            self._spawn(workers, min(self.target, self._cap_seen))
            last_save = time.monotonic()
            while alive := [w for w in workers if w.is_alive()]:      # 한 번만 확인 (두 번 보면 그 사이에 다 끝나 있을 수 있음)
                alive[0].join(0.25)
                now = time.monotonic()
                if self.auto and not self._halted():
                    self._tune(now, workers)
                elif not self._halted():
                    self._follow_cap(workers)
                # NAS 는 확인(동기화)이 오래 걸리면 그만큼 드물게
                every = min(10.0, max(STATE_SAVE_INTERVAL, self._state_cost * 50)) if not self.sync \
                    else min(15.0, max(SYNC_INTERVAL, self._sync_cost * 10))
                if now - last_save >= every:
                    self._save_state()
                    last_save = time.monotonic()
            if self.sync or self.done_bytes() >= size:
                self._save_state()
            else:
                # 멈춤: 받은 걸 디스크에 다 적어 두고 그렇게 표시 (나중에 PC 를 껐다 켜도 여기서부터 이어받음)
                self._save_state(flushed=self._flush_part())
        finally:
            for w in workers:           # 저장 오류로 빠져나올 때도 연결이 파일을 놓을 때까지 기다림
                w.join(5)
            if self._sync_fh is not None:
                try:
                    self._sync_fh.close()
                except OSError:
                    pass
                self._sync_fh = None
            with self.lock:
                if self._prefetch is not None:
                    self._prefetch[2].close()
                    self._prefetch = None

        if isinstance(self.fatal, NoRange) and not self.stop.is_set():
            # 구간 요청을 무시하는 서버: 연결 하나로 처음부터 받는다
            self.fatal = None
            self._abort.clear()
            self._drop_part()
            self.segs = []
            t.note = "단일 연결 (서버가 구간 다운로드를 지원하지 않음)"
            if not self._run_single():
                return False
            if self._single_done != size:
                raise SourceChanged(self._single_done)
            return self._finish()
        if self.fatal is not None:
            raise self.fatal
        if self.done_bytes() < size:
            return False  # 일시정지
        return self._finish()

    def _same_as_existing(self) -> Optional[bool]:
        """저장 위치에 이름과 크기가 같은 파일이 있을 때, 정말 같은 파일인지. 멈추면 None.
        WAV, LUT, DPX·TIFF 는 내용이 달라도 크기가 똑같은 경우가 흔해서 크기만 보고 건너뛰면 예전 버전이 남는다."""
        t = self.task
        if not t.md5 or not t.source.get("verify", True) or self.known(t):
            return True                     # 비교할 검사값이 없거나, 전에 이 앱으로 받은 바로 그 파일
        self.comparing = True
        try:
            self.status_cb("verifying")
            t.verify_bytes = 0
            got = md5_file(t.dest, progress=lambda n: setattr(t, "verify_bytes", n), stop=self.stop)
        finally:
            self.comparing = False
        if got is None:
            return None
        if got.lower() == t.md5.lower():
            t.verified = True
            return True
        log.info("이름과 크기는 같지만 내용이 다른 파일이 있음, 새로 받음: %s", t.name)
        self.status_cb("starting")
        return False

    def _spawn(self, workers: list, n: int) -> None:
        for _ in range(max(0, n)):
            w = threading.Thread(target=self._worker, daemon=True)
            w.start()
            workers.append(w)

    def _follow_cap(self, workers: list) -> None:
        """연결 수 고정 모드: 속도 제한이 풀리거나 올라가면 줄였던 연결을 다시 늘린다."""
        cap = self._conn_cap()
        if cap > self._cap_seen:
            self._spawn(workers, cap - self._cap_seen)
        self._cap_seen = cap

    def _remaining(self) -> int:
        with self.lock:
            return sum(s.remaining for s in self.segs)

    def _tune(self, now: float, workers: list) -> None:
        """연결 수 자동 조절.

        AUTO_START 개로 시작해서 TUNE_WINDOW 초마다 속도를 잰다.
        - 처음엔 두 배씩 늘리다가, 늘려도 40% 미만으로 빨라지면 2~4개씩 늘린다.
        - 연결을 늘린 뒤 속도가 GAIN 이상 오르면 유지하고 더 늘려본다.
        - 거의 안 오르면 이전 개수로 되돌리고 잠시 멈췄다가 다시 시도한다 (회선 상태가 바뀔 수 있으니).
        - 구글이 요청을 제한(429 등)하면 바로 40% 줄이고 한동안 늘리지 않는다.
        """
        if self.counter == 0:
            self._tune_t = now   # 첫 데이터가 들어오기 전엔 재지 않음
            return
        if self._tune_t == 0.0 or now < self._settle_until:
            self._tune_t, self._tune_c = now, self.counter   # 새 연결이 자리 잡는 동안은 재지 않음
            with self.lock:
                self.throttled = 0   # 줄이기 전에 이미 보낸 요청의 제한 응답은 무시
            return
        dt = now - self._tune_t
        if dt < TUNE_WINDOW:
            return
        rate = (self.counter - self._tune_c) / dt
        self._tune_t, self._tune_c = now, self.counter
        with self.lock:
            throttled, self.throttled = self.throttled, 0
        if throttled:
            self.target = max(2, int(self.target * 0.6))
            self._tune_probe = None
            self._plateau_until = now + 60
            self._settle_until = now + TUNE_SETTLE
            self.best_target = min(self.best_target, self.target)
            return
        if self._tune_probe is not None:
            prev_target, prev_rate = self._tune_probe
            self._tune_probe = None
            if rate < prev_rate * TUNE_GAIN:
                self.target = prev_target        # 늘려도 별 차이 없음 → 되돌림
                self._plateau_until = now + 30
                self._fast = False
                return
            self._fast = self._fast and rate >= prev_rate * TUNE_FAST
        if rate >= self._best_rate * 0.95:
            self._best_rate = max(self._best_rate, rate)
            self.best_target = self.target
        possible = max(1, self._remaining() // self.min_split)
        cap = min(self._conn_cap(), possible)
        if self.target > self._conn_cap():
            self.target = self._conn_cap()      # 속도 제한이 걸림: 남는 연결은 알아서 빠짐
            self._tune_probe = None
        if now >= self._plateau_until and self.target < cap and self.active_workers >= self.target:
            step = self.target if self._fast else (2 if self.target < 8 else 4)
            self._tune_probe = (self.target, rate)
            new = min(cap, self.target + step)
            old, self.target = self.target, new     # 목표를 먼저 올려야 새 연결이 바로 빠지지 않음
            self._spawn(workers, new - old)
            self._settle_until = now + TUNE_SETTLE
            self._tune_t, self._tune_c = now, self.counter

    def _first_request(self):
        sess = make_session()
        attempt = 0
        while True:
            try:
                return self.source.open(sess, 0, None)
            except DownloadError:
                raise
            except (TransientError, requests.RequestException) as e:
                attempt += 1
                if attempt > 5:
                    raise net_error(e)
                if self.stop.wait(min(20.0, 2 ** attempt)):
                    return None

    def _finish(self, have_md5: str | None = None) -> bool:
        """have_md5: 받으면서 이미 계산한 검사값 (작은 파일). 있으면 파일을 다시 읽지 않는다."""
        t = self.task
        check = bool(t.md5 and t.source.get("verify", True))
        if t.stage:
            # 임시 폴더에 다 받음: 저장 위치로 옮기면서 검사값도 같이 계산 (파일을 한 번만 읽음)
            dest = self._move(unique_path(t.dest), check)
            if not dest:
                return False
        else:
            if check:
                if have_md5 is None:
                    self.status_cb("verifying")
                    self.manager_wake()
                    t.verify_bytes = 0
                    try:
                        got = md5_file(t.part_path, progress=lambda n: setattr(t, "verify_bytes", n), stop=self.stop)
                    except OSError as e:
                        raise storage_error(e, opened=True)
                else:
                    got = have_md5
                if got is None:
                    return False
                if got.lower() != t.md5.lower():
                    self._reset()
                    raise Corrupt("MD5 불일치: 파일이 손상되어 처음부터 다시 받아야 합니다")
                t.verified = True
            if sys.platform == "win32":
                try:
                    with open(fs_path(t.part_path), "r+b") as f:
                        _set_sparse(f, False)
                except OSError:
                    pass
            if self.size is not None and os.path.getsize(fs_path(t.part_path)) != self.size:
                self._reset()
                raise Corrupt("저장된 파일의 크기가 달라서 처음부터 다시 받아야 합니다")
            with open(fs_path(t.part_path), "r+b") as f:
                flush_file(f.fileno(), self.sync)     # 다 받았다고 하기 전에 저장 위치에 끝까지 적혔는지 확인 (작은 파일도: 1~몇 ms)
            dest = place_file(t.part_path, t.dest)
        if dest != t.dest:
            t.note = f"같은 이름이 있어 {os.path.basename(dest)} 로 저장"
            t.dest = dest
        self._clear_state()
        return True

    def _reset(self) -> None:
        """받은 걸 모두 버림: 다시 하면 처음부터."""
        self._drop_part()
        self.segs = []
        self._single_done = 0

    def _drop_part(self) -> None:
        try:
            os.remove(fs_path(self.task.part_path))
        except OSError:
            pass
        self._clear_state()

    def _move(self, dest: str, check: bool) -> str:
        """임시 폴더의 파일을 저장 위치로 옮기고 그 경로를 돌려준다. 멈추면 "" (임시 폴더의 파일은 그대로라 다시 하면 옮기기만 다시 함)."""
        t = self.task
        self.status_cb("moving")
        self.manager_wake()
        tmp = dest + PART_SUFFIX
        h = hashlib.md5() if check else None
        t.verify_bytes = 0
        stopped = False

        def drop_tmp() -> None:
            try:
                os.remove(fs_path(tmp))
            except OSError:
                pass

        try:
            with open(fs_path(t.part_path), "rb") as src, open(fs_path(tmp), "wb") as out:
                while True:
                    if self.stop.is_set():
                        stopped = True
                        break
                    b = src.read(8 << 20)
                    if not b:
                        break
                    if h is not None:
                        h.update(b)
                    try:
                        out.write(b)
                    except OSError as e:
                        raise _WriteFailed(e)
                    t.verify_bytes += len(b)
                    self.moved += len(b)
                if not stopped:
                    try:
                        out.flush()
                        flush_file(out.fileno(), True)  # 임시 폴더의 원본을 지우기 전에 저장 위치에 끝까지 적혔는지 확인
                    except OSError as e:
                        raise _WriteFailed(e)
            if stopped:
                drop_tmp()
                return ""
            if os.path.getsize(fs_path(tmp)) != os.path.getsize(fs_path(t.part_path)):
                raise OSError("옮긴 파일의 크기가 다름")
            if h is not None and h.hexdigest().lower() != t.md5.lower():
                drop_tmp()
                self._reset()
                raise Corrupt("MD5 불일치: 파일이 손상되어 처음부터 다시 받아야 합니다")
            dest = place_file(tmp, dest)
        except _WriteFailed as w:
            drop_tmp()
            raise storage_error(w.err, opened=True)
        except OSError as e:
            drop_tmp()
            err = storage_error(e)
            if isinstance(err, StorageError):
                raise err          # NAS 가 잠깐 끊김: 다시 연결되면 옮기기만 다시 함
            raise DownloadError(f"저장 위치로 옮기지 못했습니다. 받은 파일은 임시 폴더에 있어서 다시 시도하면 옮기기만 해요 ({e})")
        t.verified = h is not None
        try:
            os.remove(fs_path(t.part_path))
        except OSError:
            pass
        return dest


class _Job:
    """다운로드 없이 뒤처리(압축 풀기)만 하는 작업. 속도·진행 표시가 다운로드와 같은 값을 읽을 수 있게 모양만 맞춤."""
    counter = 0
    net_time = 0.0
    disk_time = 0.0
    active_workers = 0
    _retiring = 0

    def __init__(self, task: Task):
        self.task = task
        self.moved = 0

    def done_bytes(self) -> int:
        return self.task.size or 0


class Listing:
    """여러 파일이 저장 위치에 이미 있는지 (크기). 한 폴더에 여러 개를 저장할 땐 폴더를 한 번만 읽는다.
    NAS 는 파일마다 물어보면 왕복 시간이 쌓이고, 꺼져 있으면 파일마다 수십 초씩 기다리게 된다."""

    def __init__(self, paths):
        self.count: dict[str, int] = {}
        for p in paths:
            d = os.path.dirname(p)
            self.count[d] = self.count.get(d, 0) + 1
        self.dirs: dict[str, dict] = {}
        self.one: dict[str, Optional[int]] = {}
        self.dead: set[str] = set()         # 닿지 않는 드라이브

    def _gone(self, e: OSError, drive: str) -> None:
        if getattr(e, "winerror", None) in (53, 67):      # 폴더가 없는 게 아니라 NAS 에 닿지 않음
            self.dead.add(drive)

    def size(self, path: str) -> Optional[int]:
        """그 경로에 있는 파일의 크기. 없거나 알 수 없으면 None."""
        folder, name = os.path.split(path)
        drive = os.path.splitdrive(os.path.abspath(path))[0]
        if drive and drive in self.dead:
            return None
        if folder not in self.dirs and self.count.get(folder, 0) < 4:
            if path not in self.one:
                self.one[path] = None
                try:
                    self.one[path] = os.path.getsize(fs_path(path))
                except (FileNotFoundError, NotADirectoryError) as e:
                    self._gone(e, drive)
                except OSError:
                    self.dead.add(drive)
            return self.one[path]
        if folder not in self.dirs:
            got: dict[str, int] = {}
            try:
                with os.scandir(fs_path(folder or ".")) as it:
                    for e in it:
                        try:
                            got[name_key(e.name)] = e.stat().st_size
                        except OSError:
                            continue
            except (FileNotFoundError, NotADirectoryError) as e:
                self._gone(e, drive)
            except OSError:
                self.dead.add(drive)
            self.dirs[folder] = got
        return self.dirs[folder].get(name_key(name))


# ---------------------------------------------------------------- manager
class DownloadManager:
    """다운로드 큐. UI는 tasks 를 주기적으로 읽어서 화면을 갱신한다."""

    def __init__(self, settings, source_factory: Callable[[Task], object],
                 queue_path: Path | None = None,
                 quota_handler: Callable[[Task, object], object] | None = None):
        self.settings = settings
        self.source_factory = source_factory
        self.quota_handler = quota_handler
        self.queue_path = queue_path
        self.tasks: list[Task] = []
        self.lock = threading.RLock()
        self._running: dict[str, tuple[threading.Thread, threading.Event, list]] = {}
        self._space: dict[str, tuple[int, bool]] = {}      # 공간을 확인한 순서와, 자리를 받았는지
        self._space_turn = 0
        self._wiping: dict[str, int] = {}       # 임시 파일을 지우는 중인 저장 경로. 다 지울 때까지 같은 자리에 새로 받지 않는다
        self._wipers: list[threading.Thread] = []
        self._wipe_lock = threading.Lock()
        self._want: dict[str, str] = {}
        self.learned: int | None = None   # 자동 조절로 찾은 연결 수 (다음 파일 시작값)
        self.hold = False                 # True 인 동안은 새로 시작하지 않음 (앱 시작 직후 로그인 확인 전)
        self.interrupted: list[str] = []  # 지난번 앱이 꺼질 때 받는 중이던 작업
        self._urgent: set[str] = set()    # 먼저 받기: 동시 받기 수와 상관없이 바로 시작
        self._resume_next: set[str] = set()   # 앱을 끄는 순간 받고 있던 작업: 다음에 켜면 이어받게 저장
        self._small: set[str] = set()         # 지금 "작은 파일" 줄에서 받고 있는 작업
        self.pacer = Pacer()
        self.sessions = SessionPool()
        self._unzip_lock = threading.Lock()   # 압축은 한 번에 하나만 풂 (같은 디스크에서 여러 개를 풀면 더 느림)
        self._unzip_again: set[str] = set()   # 지난번에 압축을 풀다가 앱이 꺼진 작업: 켜지면 이어서 풂
        self.anonymous: Callable[[], bool] = lambda: False    # 로그인 없이 받는 중인지 (Service 가 알려줌)
        self.limiter = RateLimiter(lambda: max(0, int(getattr(self.settings, "speed_limit_mb", 0) or 0)) * 1e6)
        self.known: Callable[[Task], bool] = lambda t: False  # 저장 위치에 있는 파일이 전에 받은 바로 그 파일인지 (Service 가 알려줌)
        self._closing = False             # 앱을 끄는 중: 더는 새로 시작하지 않음
        self._quit = threading.Event()
        self._wake = threading.Event()
        self._dirty = False
        self._sched = threading.Thread(target=self._loop, daemon=True)
        self._sched.start()

    # ---- 큐 조작
    def add(self, tasks: list[Task]) -> int:
        """목록에 넣는다. 돌려주는 값: 새로 넣었거나 다시 시작시킨 개수."""
        n = 0
        again = []
        tasks = list(tasks)
        disk = Listing(t.dest for t in tasks)       # 폴더를 한 번씩만 읽음 (NAS 는 파일마다 물어보면 화면이 멈춤)
        for t in tasks:
            disk.size(t.dest)       # 잠그기 전에 미리 읽어 둠 (느린 NAS 를 읽는 동안 다른 다운로드가 멈추지 않게)
        with self.lock:
            # 저장 경로가 같은 작업 (Windows 는 대소문자를 구분하지 않음). 임시 파일을 같이 쓰게 되면 파일이 망가진다.
            taken = {name_key(t.dest): t for t in self.tasks if t.status not in ("done", "skipped")}
            got = {(name_key(t.dest), t.source.get("id")) for t in self.tasks
                   if t.status in ("done", "skipped")}
            for t in tasks:
                key = name_key(t.dest)
                other = taken.get(key)
                if other is None and (key, t.source.get("id")) in got and not t.source.get("force") \
                        and t.size is not None and disk.size(t.dest) == t.size:
                    continue         # 이미 다 받아서 목록에 있는 파일: 같은 줄을 또 만들지 않음
                if other is not None and other.source.get("id") == t.source.get("id"):
                    # 같은 파일을 또 추가함: 멈춰 있던 거면 다시 시작
                    if other.uid in self._running and self._want.get(other.uid) in ("remove", "cancel", "pause"):
                        self._want[other.uid] = "resume"     # 방금 삭제·취소·일시정지를 눌러서 멈추는 중: 멈추자마자 다시 받음
                        n += 1
                        continue
                    if other.status not in ("paused", "error", "canceled"):
                        continue
                    changed = (t.source.get("force") or t.size != other.size
                               or bool(t.md5 and other.md5 and t.md5 != other.md5))
                    if not changed:
                        again.append(other.uid)
                        n += 1
                        continue
                    # 그 사이 드라이브에서 내용이 바뀐 파일: 받던 건 버리고 새로 받음
                    self._wipe([other])
                    self.tasks.remove(other)
                    self._dropped(other)
                    del taken[key]
                    other = None
                if other is not None:
                    # 이름만 같은 다른 파일 (다른 폴더의 같은 이름 등): 번호를 붙여 따로 저장
                    root, ext = os.path.splitext(t.dest)
                    i = 1
                    while (name_key(f"{root} ({i}){ext}") in taken
                           or disk.size(f"{root} ({i}){ext}") is not None):
                        i += 1
                    t.dest = f"{root} ({i}){ext}"
                    t.note = f"같은 이름의 다른 파일이 받는 중이라 {os.path.basename(t.dest)} 로 저장"
                    key = name_key(t.dest)
                if not t.source.get("force") and t.size is not None and disk.size(t.dest) == t.size \
                        and (not t.md5 or not self.settings.verify_md5 or self.known(t)):
                    # 검사값을 아는 파일은 여기서 건너뛰지 않고, 시작할 때 내용까지 같은지 비교한다 (_same_as_existing)
                    t.status = "skipped"
                    t.done_bytes = t.size
                else:
                    taken[key] = t
                self.tasks.append(t)
                n += 1
            self._dirty = True
        if again:
            self.resume(again)
        self._wake.set()
        return n

    def get(self, uid: str) -> Optional[Task]:
        with self.lock:
            return next((t for t in self.tasks if t.uid == uid), None)

    def _pick(self, uids) -> dict:
        """uid → 작업. 수천 개를 한꺼번에 다룰 때 하나씩 찾으면 느려서 한 번에 찾는다. (lock 안에서)"""
        want = set(uids)
        return {t.uid: t for t in self.tasks if t.uid in want}

    def pause(self, uids) -> None:
        uids = list(uids)
        with self.lock:
            found = self._pick(uids)
            for uid in uids:
                t = found.get(uid)
                if not t:
                    continue
                if uid in self._running:
                    if self._want.get(uid) not in ("remove", "cancel"):
                        self._want[uid] = "pause"
                    self._running[uid][1].set()
                elif t.status in ("queued",) + PARKED:
                    t.status = "paused"
                self._urgent.discard(uid)
            self._dirty = True

    def resume(self, uids) -> None:
        uids = list(uids)
        with self.lock:
            found = self._pick(uids)
            for uid in uids:
                t = found.get(uid)
                if t and uid in self._running:
                    if self._want.get(uid) == "pause":
                        self._want[uid] = "resume"      # 아직 멈추는 중: 멈추자마자 다시 시작
                    continue
                if t and t.status in ("paused", "error", "canceled") + PARKED:
                    if t.status == "canceled":
                        t.done_bytes = 0
                    t.status = "queued"
                    t.error = ""
                    t.retry_at = 0.0
            self._dirty = True
        self._wake.set()

    def retry(self, uids) -> None:
        self.resume(uids)

    def prioritize(self, uids) -> None:
        """먼저 받기: 대기열 맨 앞으로 옮기고, 동시에 받는 파일 수가 찼어도 바로 시작한다."""
        with self.lock:
            picked = [t for u in uids if (t := self.get(u)) and t.status in UNFINISHED]
            if not picked:
                return
            self.resume([t.uid for t in picked])
            ids = {t.uid for t in picked}
            self.tasks = picked + [t for t in self.tasks if t.uid not in ids]
            self._urgent.update(t.uid for t in picked if t.status == "queued")
            self._dirty = True
        self._wake.set()

    def remove(self, uids, delete_partial: bool = True) -> None:
        uids = list(uids)
        with self.lock:
            found = self._pick(uids)
            gone = []
            for uid in uids:
                if uid in self._running:
                    self._want[uid] = "remove"
                    self._running[uid][1].set()
                elif uid in found:
                    gone.append(found.pop(uid))
            left = [t for t in gone if t.status not in ("done", "skipped")] if delete_partial else []
            wiper = self._wipe(left, wait=0)
            if gone:
                ids = {t.uid for t in gone}
                self.tasks = [t for t in self.tasks if t.uid not in ids]
            for t in gone:
                self._dropped(t)
            self._dirty = True
        self._wait_wipe(wiper)

    def cancel(self, uids) -> None:
        """받기를 멈추고 임시 파일을 지운다. 목록에는 '취소됨'으로 남아서 다시 받을 수 있다."""
        uids = list(uids)
        with self.lock:
            found = self._pick(uids)
            stopped = []
            for uid in uids:
                t = found.get(uid)
                if not t or t.status in ("done", "skipped", "canceled"):
                    continue
                if uid in self._running:
                    self._want[uid] = "cancel"
                    self._running[uid][1].set()
                else:
                    stopped.append(t)
            wiper = self._wipe(stopped, wait=0)
            for t in stopped:
                self._dropped(t)
                t.status = "canceled"
                t.done_bytes = 0
                t.retry_at = 0.0
            self._dirty = True
        self._wait_wipe(wiper)

    def _wipe(self, tasks, wait: float = 0.5) -> Optional[threading.Thread]:
        """작업들의 임시 파일을 뒤에서 지운다. NAS 가 꺼져 있으면 파일마다 수십 초씩 걸려서, 누른 화면에서 기다리면 멈춰 버린다."""
        import copy
        jobs = [copy.copy(t) for t in tasks]        # 지우는 동안 작업의 저장 경로가 바뀌어도 지금 것을 지움
        if not jobs:
            return None
        keys = [name_key(t.dest) for t in jobs]
        with self._wipe_lock:
            for k in keys:
                self._wiping[k] = self._wiping.get(k, 0) + 1

        def run() -> None:
            try:
                self._delete_partials(jobs)
            except Exception as e:  # noqa: BLE001
                log.warning("임시 파일을 지우지 못함: %s", e)
            finally:
                with self._wipe_lock:
                    for k in keys:
                        if self._wiping[k] <= 1:
                            del self._wiping[k]
                        else:
                            self._wiping[k] -= 1
                self._wake.set()
        th = threading.Thread(target=run, daemon=True, name="wipe")
        with self._wipe_lock:
            self._wipers = [x for x in self._wipers if x.is_alive()] + [th]
            th.start()
        self._wait_wipe(th, wait)
        return th

    @staticmethod
    def _wait_wipe(th: Optional[threading.Thread], sec: float = 0.5) -> None:
        """보통은 바로 끝난다. 오래 걸리면(NAS 가 꺼짐) 기다리지 않는다."""
        if th is not None and sec > 0:
            th.join(sec)

    def partial_tasks(self) -> list[Task]:
        """임시 파일(.drivepull)이 남아 있는 미완료 작업."""
        with self.lock:
            return [t for t in self.tasks if t.status in UNFINISHED
                    and (os.path.exists(fs_path(t.part_path)) or os.path.exists(fs_path(t.state_path)))]

    def discard_unfinished(self) -> int:
        """미완료 작업의 임시 파일을 지우고 목록에서 뺀다 (종료 시 정리). 지운 개수."""
        with self.lock:
            todo = [t for t in self.tasks if t.status in UNFINISHED and t.uid not in self._running]
            wiper = self._wipe(todo, wait=0)
            ids = {t.uid for t in todo}
            self.tasks = [t for t in self.tasks if t.uid not in ids]
            for t in todo:
                self._dropped(t)
            self._dirty = True
        self._wait_wipe(wiper, 15.0 if self._closing else 0.5)     # 앱이 꺼지는 중이면 다 지울 때까지 (NAS 가 꺼져 있으면 그만둠)
        self.save_queue()
        return len(todo)

    def _dropped(self, t: Task) -> None:
        """더 받지 않을 작업: 드라이브에 만든 임시 사본 등 뒷정리 (바로 돌아와야 함)."""
        hook = getattr(self, "_cleanup_hook", None)
        if hook:
            try:
                hook(t)
            except Exception:  # noqa: BLE001
                pass

    def _space_check(self, t: Task) -> None:
        """시작하기 전에 공간 확인: 지금 받고 있는 다른 파일이 더 쓸 공간까지 합쳐서 본다."""
        with self.lock:
            self._space_turn += 1
            turn = self._space_turn
            self._space[t.uid] = (turn, False)
        try:
            while True:
                with self.lock:
                    # 같이 시작한 파일은 먼저 온 순서대로 자리를 준다. 서로의 자리까지 다 합쳐서 보면
                    # 몇 개는 받을 수 있는데도 전부 '공간 부족'이 된다.
                    ahead, unsure = [], False
                    for u, x in self._pick(self._running).items():
                        n, ok = self._space.get(u, (turn, x.status in AFTER))     # 아직 확인 전인 파일은 내 뒤
                        if u != t.uid and (ok or n < turn):
                            ahead.append(x)
                            unsure = unsure or not ok
                try:
                    self._space_for(t, ahead)
                    break
                except DownloadError:
                    if not unsure:
                        raise
                time.sleep(0.05)      # 앞 파일이 자리가 없어서 빠질 수도 있음: 정해지면 다시 확인
        except BaseException:
            with self.lock:
                self._space.pop(t.uid, None)
            raise
        with self.lock:
            self._space[t.uid] = (turn, True)

    def _space_for(self, t: Task, others: list[Task]) -> None:
        from .disk import human, shortage
        short = shortage([t], others)
        if short and t.stage and not os.path.exists(fs_path(t.part_path)):
            # 임시 폴더 쪽이 모자랄 수 있음: 저장 위치에 바로 받는 걸로 바꿔서 다시 확인
            direct = Task(name=t.name, dest=t.dest, source=t.source, size=t.size)
            if not shortage([direct], others):
                t.stage = ""
                t.note = "임시 폴더 공간이 모자라 저장 위치에 바로 받음"
                log.warning("임시 폴더 공간 부족, 바로 받음: %s", t.name)
                return
        for where, need, free in short:
            raise DownloadError(f"디스크 공간 부족 ({where} 필요 {human(need)}, 남음 {human(free)})")

    def clear_finished(self) -> None:
        with self.lock:
            # 압축을 풀고 있거나 풀 차례인 zip 은 남김
            self.tasks = [t for t in self.tasks if t.status not in ("done", "skipped", "canceled")
                          or t.unzip_todo or t.uid in self._running]
            self._dirty = True

    def pause_all(self) -> None:
        with self.lock:
            # 압축 푸는 중인 것은 그대로 둠 (다 받은 파일이라 멈출 이유가 없고, 멈추면 처음부터 다시 풀어야 함)
            self.pause([t.uid for t in self.tasks
                        if t.status in ("queued", "downloading", "starting", "verifying", "moving") + PARKED])

    def resume_all(self) -> None:
        with self.lock:
            self.resume([t.uid for t in self.tasks if t.status in ("paused", "error") + PARKED])

    def snapshot(self) -> list[Task]:
        with self.lock:
            return list(self.tasks)

    def total_speed(self) -> float:
        with self.lock:
            return sum(t.speed for t in self.tasks if t.uid in self._running)

    def has_active(self) -> bool:
        with self.lock:
            return bool(self._running) or any(t.status == "queued" for t in self.tasks)

    def _delete_partials(self, tasks) -> None:
        """여러 작업의 임시 파일 지우기. 많을 땐 폴더를 한 번만 읽어서 실제로 임시 파일이 있는 것만 지운다.
        (NAS 에서는 파일 하나를 확인할 때마다 왕복이 생겨서, 수천 개를 하나씩 확인하면 그동안 화면이 멈춘다.)"""
        tasks = list(tasks)
        if len(tasks) <= 8:
            for t in tasks:
                self._delete_partial(t)
            return

        def norm(name: str) -> str:
            return name_key(unicodedata.normalize("NFC", name))

        listed: dict = {}
        for t in tasks:
            folder = os.path.dirname(t.part_path)
            if folder not in listed:
                try:
                    listed[folder] = {norm(n) for n in os.listdir(fs_path(folder))}
                except FileNotFoundError:
                    listed[folder] = set()
                except OSError:
                    listed[folder] = None          # 폴더를 못 읽으면 하나씩 확인
            names = listed[folder]
            base = norm(os.path.basename(t.part_path))
            if names is None or base in names or base + ".json" in names or base + ".json.tmp" in names:
                self._delete_partial(t)

    @staticmethod
    def _delete_partial(t: Task) -> None:
        for p in (t.part_path, t.state_path, t.state_path + ".tmp"):
            for attempt in range(5):   # Windows는 방금 닫은 파일이 잠깐 잠겨 있을 수 있음
                try:
                    os.remove(fs_path(p))
                    break
                except FileNotFoundError:
                    break
                except PermissionError:
                    time.sleep(0.2)
                except OSError:            # 저장 위치에 닿지 않음 (NAS 꺼짐): 다시 해 봐야 오래 멈춰 있기만 함
                    break

    # ---- 저장/복원
    def save_queue(self) -> None:
        if not self.queue_path:
            return

        def snapshot() -> list:
            with self.lock:
                # 앱이 꺼지면서 멈춘 작업과 아직 이어받기를 시작하지 못한 작업은 "받는 중이었음"으로 남긴다
                again = self._resume_next | set(self.interrupted)
                data = []
                for t in self.tasks:
                    if self._want.get(t.uid) == "remove":
                        continue            # 지우는 중인 작업은 다음에 켰을 때 되살아나지 않게
                    d = t.to_dict()
                    if t.uid in again and d["status"] == "paused":
                        d["status"] = "queued"
                    data.append(d)
                self._dirty = False
            return data

        # 스케줄러, 종료 절차, 화면이 저마다 저장을 부른다. 차례로 쓰지 않으면 파일이 깨진다 (save_json 설명 참고)
        save_json(self.queue_path, snapshot)

    def load_queue(self) -> None:
        if not self.queue_path or not os.path.exists(self.queue_path):
            return
        try:
            with open(self.queue_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            log.warning("이전 다운로드 목록을 읽지 못함: %r", e)
            return
        if not isinstance(data, list):
            return
        with self.lock:
            for d in data:
                try:
                    t = Task.from_dict(d)
                except TypeError:
                    continue
                if t.was_active:
                    self.interrupted.append(t.uid)
                if t.unzip_todo:
                    self._unzip_again.add(t.uid)
                self.tasks.append(t)
        if self.tasks:
            log.info("이전 목록 %d개 (받는 중이던 것 %d개)", len(self.tasks), len(self.interrupted))

    # ---- 스케줄러
    def _loop(self) -> None:
        self._last_stat = self._last_save = time.monotonic()
        told = ""
        while not self._quit.is_set():
            self._wake.wait(0.25)
            self._wake.clear()
            if self._quit.is_set():
                break
            try:
                self._step()
            except Exception as e:  # noqa: BLE001  여기서 스레드가 죽으면 앱을 다시 켤 때까지 아무것도 받지 않는다
                if repr(e) != told:
                    told = repr(e)
                    log.error("스케줄러 오류 (계속 진행)", exc_info=e)
                self._quit.wait(1.0)

    def _step(self) -> None:
        last_stat, last_save = self._last_stat, self._last_save
        now = time.monotonic()
        with self.lock:
            go = not self.hold and not self._closing
            wall = time.time()
            for t in self.tasks:
                if t.status in PARKED and t.retry_at and wall >= t.retry_at and go:
                    t.status = "queued"
                    t.retry_at = 0.0
                    self._dirty = True
            for t in self.tasks if self._urgent and go else ():
                if t.uid in self._urgent and t.status == "queued" and t.uid not in self._running \
                        and not self._being_wiped(t):
                    self._start(t, self._is_small(t))
            if self._urgent:
                self._urgent &= {t.uid for t in self.tasks if t.status == "queued"}
            self.pacer.tick(now)
            live = self._pick(self._running) if self._running else {}
            if go:
                self._start_queued(now, live)
                if self._unzip_again:
                    again, self._unzip_again = self._unzip_again, set()
                    for t in self._pick(again).values():
                        t.unzip_todo = False
                        if self.wants_unzip(t):
                            self.unzip([t.uid], manual=False)
            dt = now - last_stat
            if dt >= 0.5:
                for uid, (_, _, holder) in self._running.items():
                    t = live.get(uid) or self.get(uid)
                    dl: SegmentedDownload | None = holder[0] if holder else None
                    if not t or dl is None:
                        continue
                    c = dl.counter + dl.moved
                    prev = holder[1]
                    holder[1] = c
                    net, disk = dl.net_time, dl.disk_time
                    dn, dd = net - holder[2], disk - holder[3]
                    holder[2], holder[3] = net, disk
                    if dn + dd > 0.05:
                        t.disk_wait = t.disk_wait * 0.7 + (dd / (dn + dd)) * 0.3
                    inst = (c - prev) / dt
                    first = min(list(getattr(dl, "storing", {}).values()), default=None)
                    stuck = first is not None and time.perf_counter() - first > STUCK
                    if stuck and not t.disk_stuck:
                        log.warning("저장 위치가 %.0f초째 응답하지 않음: %s", STUCK, t.dest)
                    t.disk_stuck = stuck
                    t.speed = inst if t.speed == 0 else t.speed * 0.6 + inst * 0.4
                    if t.pace_moving != (t.status == "moving"):      # 받는 속도와 옮기는 속도는 많이 다름: 새로 잰다
                        t.pace_moving, t.pace_n = not t.pace_moving, 0
                    if t.pace_n or inst > 0:
                        t.pace_n += 1
                        t.pace += (inst - t.pace) * max(0.06, 1 / t.pace_n)
                    t.done_bytes = dl.done_bytes()
                    t.connections = dl.active_workers - dl._retiring
                self._last_stat = now
        if self._dirty or (self._running and now - last_save > 5):    # 받는 게 없을 땐 디스크에 쓰지 않음
            self._last_save = now
            self.save_queue()

    def _being_wiped(self, t: Task) -> bool:
        return bool(self._wiping) and name_key(t.dest) in self._wiping

    def _is_small(self, t: Task) -> bool:
        return bool(getattr(self.settings, "small_parallel", True)) and t.size is not None \
            and t.size <= SMALL_FILE and not t.source.get("export")

    def small_cap(self) -> int:
        """지금 동시에 받을 수 있는 작은 파일 수."""
        cap = self.pacer.limit
        if not self.pacer.hits:
            cap = max(cap, int(self.settings.concurrent_files))     # 동시 파일 수를 더 크게 잡아 뒀으면 그만큼은 받음
        try:
            if self.anonymous():
                cap = min(cap, max(ANON_SMALL, int(self.settings.concurrent_files)))
        except Exception:  # noqa: BLE001
            pass
        return cap

    def _start_queued(self, now: float, live: dict) -> None:
        """대기 중인 파일을 시작한다. 큰 파일은 '동시에 받을 파일 수'만큼, 작은 파일은 그와 따로 여러 개. (lock 안에서)"""
        limit = max(1, int(self.settings.concurrent_files))
        cap = self.small_cap()
        big = small = 0
        for uid, t in live.items():
            dl = self._running[uid][2][0]
            if t.status in AFTER and not getattr(dl, "comparing", False):
                continue                # 검증·옮기기·압축 풀기 중인 파일은 다운로드 칸을 차지하지 않음
            if uid in self._small:
                small += 1
            else:
                big += 1
        if self.pacer.cooling(now) > 0:          # 구글이 요청을 제한함: 잠깐 새로 시작하지 않음
            return
        if big >= limit and small >= cap:
            return
        for t in self.tasks:
            if t.status != "queued" or t.uid in self._running or self._being_wiped(t):
                continue
            if self._is_small(t):
                if small < cap:
                    self._start(t, True)
                    small += 1
            elif big < limit:
                self._start(t)
                big += 1
            if big >= limit and small >= cap:
                break

    def pace(self) -> tuple[bool, int, int]:
        """(구글 요청 제한으로 천천히 받는 중인지, 새로 시작하기까지 남은 초, 작은 파일 동시 개수)"""
        return self.pacer.slowed, int(self.pacer.cooling() + 0.99), self.pacer.limit

    def _throttled(self, t: Task, wait: float | None) -> None:
        if t.net_hits < 2:      # 계속 거절당하는 파일 하나 때문에 다른 파일까지 계속 늦추지는 않음
            self.pacer.hit(wait)

    def _start(self, t: Task, small: bool = False) -> None:
        stop = threading.Event()
        holder: list = [None, 0, 0.0, 0.0]     # 다운로드, 지난번 받은 양, 지난번 네트워크·저장 대기 시간
        t.status = "starting"
        t.error = ""
        t.verified = False
        self._urgent.discard(t.uid)
        if small:
            self._small.add(t.uid)
        else:
            log.info("시작: %s (%s) → %s", t.name, human_size(t.size), t.dest)
        th = threading.Thread(target=self._run_task, args=(t, stop, holder, small), daemon=True)
        self._running[t.uid] = (th, stop, holder)
        try:
            th.start()
        except RuntimeError:            # 스레드를 더 만들 수 없음: 잠시 뒤 다시
            self._running.pop(t.uid, None)
            self._small.discard(t.uid)
            t.status = "queued"
            raise

    def _run_task(self, t: Task, stop: threading.Event, holder: list, small: bool = False) -> None:
        def set_status(s: str) -> None:
            t.status = s

        result: Optional[bool] = None
        err: Optional[BaseException] = None
        limited: Optional[BaseException] = None
        began, got0 = time.monotonic(), t.done_bytes
        dl = None
        changed = relogin = redone = False
        try:
            src = self.source_factory(t)
            t.source["verify"] = bool(self.settings.verify_md5)
            while True:
                auto = bool(getattr(self.settings, "auto_connections", False))
                dl = SegmentedDownload(t, src, int(self.settings.connections_per_file), stop, set_status,
                                       auto=auto, start=self.learned, limiter=self.limiter,
                                       small=small, sessions=self.sessions,
                                       on_throttle=lambda wait: self._throttled(t, wait))
                if not getattr(self.settings, "nas_confirm", True):
                    dl.sync = False
                dl.manager_wake = self._wake.set
                dl.space_check = self._space_check
                dl.known = self.known
                holder[0] = dl
                holder[1], holder[2], holder[3] = 0, 0.0, 0.0
                try:
                    result = dl.run()
                    break
                except SourceChanged as sc:
                    # 목록을 읽은 뒤 드라이브에서 파일이 바뀜: 받던 건 버리고 바뀐 파일을 처음부터 받는다
                    if changed:
                        raise DownloadError("드라이브의 원본 파일이 계속 바뀌고 있습니다. 업로드가 끝난 뒤 다시 시도하세요")
                    changed = True
                    log.info("드라이브의 파일이 바뀜 (%s → %s), 처음부터 받음: %s",
                             human_size(t.size), human_size(sc.size), t.name)
                    self._delete_partial(t)
                    t.size, t.md5, t.done_bytes = sc.size, None, 0
                    small = small and sc.size <= SMALL_FILE
                    t.status = "starting"
                    src = self.source_factory(t)
                    continue
                except Corrupt:
                    # 한 번은 자동으로 다시 받는다. 대기열에 오래 있던 파일은 그 사이 드라이브에서 바뀌었을 수 있어서 검사값도 새로 읽는다
                    if redone or stop.is_set():
                        raise
                    redone = True
                    log.warning("검사값이 다름, 처음부터 다시 받음: %s", t.name)
                    old, t.md5, t.done_bytes = t.md5, None, 0
                    t.status = "starting"
                    src = self.source_factory(t)
                    t.md5 = t.md5 or old
                    continue
                except QuotaExceeded as qe:
                    if self.quota_handler and self.settings.quota_copy_fallback \
                            and not t.source.get("copied_from"):
                        try:
                            new_src = self.quota_handler(t, qe)
                        except DownloadError as he:
                            new_src = None
                            t.note = str(he)
                        if new_src is not None:
                            t.status = "starting"
                            t.note = "구글 제한 → 내 드라이브 사본으로 받는 중"
                            log.info("구글 제한, 내 드라이브 사본으로 받음: %s", t.name)
                            src = new_src
                            continue
                    limited = qe
                    break
                except DownloadError as de:
                    # 받는 도중에 로그인이 만료됨: 공개 링크로 받을 수 있는 파일이면 멈추지 않고 그렇게 이어받는다
                    if not getattr(de, "login", False) or relogin:
                        raise
                    relogin = True
                    t.status = "starting"
                    src = self.source_factory(t)
                    continue
            t.done_bytes = dl.done_bytes()
            if dl.auto and dl._best_rate > 0 and (t.size or 0) >= 64 * MIN_SPLIT:
                # 다음 파일은 이번에 찾은 값 근처에서 시작 (처음부터 다시 올라가지 않게)
                with self.lock:
                    self.learned = max(AUTO_START, dl.best_target)
            if result and not dl.skipped and self.wants_unzip(t):
                self._unzip(t, stop, dl)
        except BaseException as e:  # noqa: BLE001
            err = e
            if isinstance(e, OSError) and not isinstance(e, requests.RequestException):
                err = storage_error(e)      # 폴더 만들기, 파일 잡기, 이름 바꾸기 등에서 난 저장 오류
            if dl is not None and dl.size is not None:
                t.done_bytes = dl.done_bytes()
            if getattr(err, "vague", False) and t.net_hits >= 4 and t.done_bytes <= t.net_mark \
                    and os.path.isdir(fs_path(os.path.dirname(t.dest))):
                # 저장 위치는 멀쩡히 보이는데 같은 오류가 계속됨: 끊긴 게 아니므로 기다려도 소용없음
                err = DownloadError(str(err).replace("저장 위치에 닿지 않습니다", "저장 위치에 쓸 수 없습니다"))
        finally:
            took = max(0.001, time.monotonic() - began)
            with self.lock:
                want = self._want.pop(t.uid, None)
                halted = want in ("pause", "resume") and stop.is_set()
                self._running.pop(t.uid, None)
                self._space.pop(t.uid, None)
                self._small.discard(t.uid)
                t.speed = t.pace = 0.0
                t.pace_n = 0
                t.connections = 0
                t.disk_wait = 0.0
                t.disk_stuck = False
                if want == "remove":
                    if not result:
                        self._wipe([t])
                    if t in self.tasks:
                        self.tasks.remove(t)
                elif want == "cancel" and not result:
                    self._wipe([t])
                    t.status = "canceled"
                    t.done_bytes = 0
                    t.error = ""
                elif limited is not None and want != "pause":
                    # 받은 부분은 그대로 두고 기다렸다가 자동으로 이어받기
                    wait_min = LIMIT_WAITS[min(t.limit_hits, len(LIMIT_WAITS) - 1)]
                    t.limit_hits += 1
                    t.status = "waiting"
                    t.retry_at = time.time() + wait_min * 60
                    t.error = str(limited)
                    if not t.note:
                        t.note = "구글 로그인하면 내 드라이브 사본으로 기다리지 않고 받을 수 있음"
                    log.warning("구글 제한, %d분 뒤 다시: %s (%s)", wait_min, t.name, limited)
                elif err is not None and (is_network_error(err) or isinstance(err, StorageError)) and want != "pause":
                    # 인터넷이나 저장 위치(NAS)가 끊김: 받은 부분은 그대로 두고 잠시 뒤 자동으로 이어받기
                    disk = isinstance(err, StorageError)
                    if disk and t.status != "moving":
                        t.rewind = True         # 끊기는 순간 저장 위치에 적히지 못한 부분이 있을 수 있음
                    if t.done_bytes > t.net_mark:
                        t.net_hits = 0          # 지난번보다 더 받았으면 다시 짧은 간격부터
                    wait = NET_WAITS[min(t.net_hits, len(NET_WAITS) - 1)]
                    t.net_hits += 1
                    t.net_mark = t.done_bytes
                    t.status = "offline"
                    t.retry_at = time.time() + wait
                    t.error = str(err) or err.__class__.__name__
                    log.warning("%s, %d초 뒤 다시 (%d번째): %s (%s)",
                                "저장 위치 끊김" if disk else "구글 요청 제한" if isinstance(err, Throttled)
                                else "연결 끊김", wait, t.net_hits, t.name, t.error)
                elif err is not None and not halted:
                    t.status = "error"
                    t.error = str(err) or err.__class__.__name__
                    log.error("오류: %s (%s)", t.name, t.error,
                              exc_info=None if isinstance(err, DownloadError) else err)
                elif result:
                    t.limit_hits = 0
                    t.net_hits = t.net_mark = 0
                    t.status = "skipped" if getattr(holder[0], "skipped", False) else "done"
                    if t.size is not None:
                        t.done_bytes = t.size
                    got = max(0, (t.size or 0) - got0)
                    waited = dl.net_time + dl.disk_time
                    log.info("%s: %s (%s, %.0f초, 평균 %s/s, 연결 %s개, 저장 대기 %.0f%%%s%s%s%s)",
                             "이미 있음" if t.status == "skipped" else "완료", t.name, human_size(t.size), took,
                             human_size(got / took), "1(작은 파일)" if small else getattr(dl, "best_target", "?"),
                             100 * dl.disk_time / waited if waited else 0,
                             ", 임시 폴더 거침" if t.stage else "",
                             ", 검증됨" if t.verified else ", 검증 안 됨",
                             f", 저장 확인 {dl.syncs}번(최대 {dl.sync_max * 1000:.0f}ms)" if dl.syncs else "",
                             ", 압축 풂" if t.unzipped else "")
                else:
                    t.status = "queued" if want == "resume" else "paused"
                self._dirty = True
            self._wake.set()
            if result:
                hook = getattr(self, "_done_hook", None)
                if hook:
                    try:
                        hook(t)
                    except Exception:  # noqa: BLE001
                        pass
            if result or want in ("remove", "cancel"):
                self._dropped(t)

    # ---- zip 압축 풀기
    def wants_unzip(self, t: Task) -> bool:
        from .unzip import is_zip
        return bool(getattr(self.settings, "unzip", False)) and is_zip(t.dest)

    def _unzip(self, t: Task, stop: threading.Event, job, auto: bool = True) -> None:
        """다 받은 zip 을 풀고, 푼 파일을 확인한 뒤 (설정에 따라) zip 을 지운다.
        auto=False 는 사용자가 직접 푼 경우: zip 을 지우지 않는다.
        어떤 경우에도 예외를 내지 않는다: 못 풀면 zip 은 그대로 두고 이유만 적는다."""
        from . import unzip
        delete = auto and bool(getattr(self.settings, "unzip_delete", False))
        t.status = "unzipping"
        t.verify_bytes = 0
        self._wake.set()
        size = t.size or 1
        last = [0]

        def progress(done: int, whole: int) -> None:
            t.verify_bytes = int(size * done / whole)
            job.moved += done - last[0]
            last[0] = done

        kept = " (zip 파일은 그대로 있어요)"

        def stopped() -> None:
            # 앱이 꺼지면서 멈춘 거면 다음에 켰을 때 이어서 풀고, 직접 멈춘 거면 그대로 둠
            closing = t.uid in self._resume_next
            t.unzip_todo = closing and auto
            t.note = "" if t.unzip_todo else "압축 풀기를 멈춤" + kept

        t.unzip_todo = auto
        self._dirty = True
        while not self._unzip_lock.acquire(timeout=0.2):
            if stop.is_set():
                stopped()
                return
        try:
            began = time.monotonic()
            try:
                res = unzip.extract(t.dest, stop=stop, progress=progress, check=delete)
            except unzip.Stopped:
                stopped()
                return
            except unzip.UnzipError as e:
                t.unzip_todo = False
                t.note = f"압축을 풀지 못함: {e}" + kept
                log.warning("압축 풀기 실패: %s (%s)", t.name, e)
                return
            except Exception as e:  # noqa: BLE001
                t.unzip_todo = False
                t.note = f"압축을 풀지 못함: {e!r}" + kept
                log.error("압축 풀기 오류: %s", t.name, exc_info=e)
                return
            t.unzip_todo = False
            t.unzipped = res.path
            note = f"압축 풂: 파일 {res.files:,}개 → {os.path.basename(res.path)}"
            if delete and not res.whole:
                note += " · zip 의 목록이 상해서 빠진 파일이 있을 수 있어 zip 파일은 남겨둠"
            elif delete and not res.names_ok:
                note += " · 파일 이름 글자가 깨졌을 수 있어 zip 파일은 남겨둠"
            elif delete:
                try:
                    os.remove(fs_path(t.dest))
                    t.zip_removed = True
                    note += " · 푼 파일을 확인하고 zip 파일 삭제"
                except OSError as e:
                    note += f" · zip 파일은 지우지 못함 ({e})"
            t.note = note
            log.info("압축 풂: %s → %s (파일 %d개, %s, %.0f초%s)", t.name, res.path, res.files, human_size(res.size),
                     time.monotonic() - began, ", 확인 후 zip 삭제" if t.zip_removed else "")
        finally:
            self._unzip_lock.release()

    def unzip(self, uids, manual: bool = True) -> int:
        """다 받은 zip 을 지금 푼다. manual: 오른쪽 클릭 → 압축 풀기 (zip 은 지우지 않음). 시작한 개수."""
        from .unzip import is_zip
        n = 0
        with self.lock:
            for t in self._pick(list(uids)).values():
                if t.status not in ("done", "skipped") or t.uid in self._running or not is_zip(t.dest) \
                        or t.zip_removed or not os.path.exists(fs_path(t.dest)):
                    continue
                stop = threading.Event()
                job = _Job(t)
                t.status = "unzipping"
                t.verify_bytes = 0
                th = threading.Thread(target=self._run_unzip, args=(t, stop, job, not manual), daemon=True)
                self._running[t.uid] = (th, stop, [job, 0, 0.0, 0.0])
                th.start()
                n += 1
            self._dirty = True
        return n

    def _run_unzip(self, t: Task, stop: threading.Event, job, auto: bool = False) -> None:
        try:
            self._unzip(t, stop, job, auto)
        finally:
            with self.lock:
                want = self._want.pop(t.uid, None)
                self._running.pop(t.uid, None)
                t.speed = t.pace = 0.0
                t.pace_n = 0
                t.status = "done"
                if want == "remove" and t in self.tasks:
                    self.tasks.remove(t)
                self._dirty = True
            self._wake.set()
            hook = getattr(self, "_done_hook", None)
            if hook and t.unzipped:
                try:
                    hook(t)         # 받은 기록의 위치를 풀린 폴더로 고침
                except Exception:  # noqa: BLE001
                    pass

    def shutdown(self, timeout: float = 10.0) -> None:
        with self.lock:
            self._closing = True        # 멈추는 동안 빈자리에 다음 파일이 시작되지 않게
            running = list(self._running.items())
            for uid, (_, stop, _) in running:
                if self._want.get(uid) in (None, "resume"):      # 방금 누른 일시정지·취소·삭제는 그대로 지킴
                    self._want[uid] = "pause"
                    self._resume_next.add(uid)
                stop.set()
        end = time.monotonic() + timeout
        for _, (th, _, _) in running:
            th.join(max(0.1, end - time.monotonic()))
        for th in list(self._wipers):
            th.join(max(0.0, end - time.monotonic()))
        self._quit.set()
        self._wake.set()
        self.sessions.close()
        self.save_queue()
