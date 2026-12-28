"""맥에서만 쓰는 기능 (화면 도구 없이 운영체제 기능을 직접 부름). 다른 OS 에서 불러와도 문제없지만 함수를 부르면 안 된다."""
from __future__ import annotations

import ctypes
import functools
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from .log import log

NEW, OLD = ".new", ".old"            # 업데이트하는 동안 앱 옆에 잠깐 두는 사본


# ---------------------------------------------------------------- 드라이브
class _Statfs(ctypes.Structure):
    _fields_ = [("bsize", ctypes.c_uint32), ("iosize", ctypes.c_int32), ("blocks", ctypes.c_uint64),
                ("bfree", ctypes.c_uint64), ("bavail", ctypes.c_uint64), ("files", ctypes.c_uint64),
                ("ffree", ctypes.c_uint64), ("fsid", ctypes.c_int32 * 2), ("owner", ctypes.c_uint32),
                ("type", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("subtype", ctypes.c_uint32),
                ("fstype", ctypes.c_char * 16), ("on", ctypes.c_char * 1024), ("source", ctypes.c_char * 1024),
                ("flags_ext", ctypes.c_uint32), ("reserved", ctypes.c_uint32 * 7)]


def mounts() -> list[tuple[str, str, bool]]:
    """연결된 드라이브 [(위치, 종류, 내 맥에 달린 것인지)]. 저장된 목록만 읽으므로 NAS 가 꺼져 있어도 멈추지 않는다."""
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        fn = getattr(libc, "getfsstat$INODE64")      # 인텔 맥
    except AttributeError:
        fn = libc.getfsstat
    nowait = 2
    n = fn(None, 0, nowait)
    if n <= 0:
        return []
    buf = (_Statfs * (n + 8))()
    n = fn(buf, ctypes.sizeof(buf), nowait)
    return [(os.fsdecode(m.on), m.fstype.decode("ascii", "replace"), bool(m.flags & 0x1000)) for m in buf[:max(0, n)]]


def mount_of(path: str) -> tuple[str, str, bool]:
    """그 경로가 있는 드라이브 (위치, 종류, 내 맥에 달린 것인지)."""
    p = os.path.abspath(path).rstrip("/") + "/"
    best = ("/", "apfs", True)
    for m in mounts():
        if p.startswith(m[0].rstrip("/") + "/") and len(m[0]) >= len(best[0]):
            best = m
    return best


def volume_missing(path: str) -> bool:
    """외장 디스크나 NAS(/Volumes/이름)에 저장하는데 그 드라이브가 지금 연결돼 있지 않은지.
    빠진 드라이브의 경로는 맥에서 그냥 '없는 폴더'로 보인다."""
    parts = os.path.abspath(path).split("/")
    if len(parts) < 3 or parts[1] != "Volumes" or not parts[2]:
        return False
    root = "/Volumes/" + parts[2]
    if os.path.islink(root):             # /Volumes/Macintosh HD → /
        return False
    return all(m[0] != root for m in mounts())


def solid_state(path: str) -> Optional[bool]:
    """그 드라이브가 SSD 면 True, HDD 면 False, 모르면 None."""
    r = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", mount_of(path)[0]], capture_output=True, timeout=10)
    v = plistlib.loads(r.stdout).get("SolidState")
    return v if isinstance(v, bool) else None


def rename_new(src: str, dst: str) -> bool:
    """이름 바꾸기. dst 가 이미 있으면 FileExistsError. 이 기능이 없는 드라이브면 아무것도 하지 않고 False."""
    import errno
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(src), os.fsencode(dst), 4) == 0:       # RENAME_EXCL
        return True
    e = ctypes.get_errno()
    if e in (errno.ENOTSUP, errno.EINVAL, errno.EOPNOTSUPP):
        return False
    raise OSError(e, os.strerror(e), dst)


# ---------------------------------------------------------------- 절전 방지
_awake = ctypes.c_uint32(0)


def keep_awake(on: bool) -> bool:
    """화면은 꺼져도 되고 맥만 잠들지 않게 한다. 앱이 꺼지면 저절로 풀린다."""
    iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    if not on:
        if _awake.value:
            iokit.IOPMAssertionRelease(_awake)
            _awake.value = 0
        return True
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    kind, name = (cf.CFStringCreateWithCString(None, s.encode(), 0x08000100)
                  for s in ("PreventUserIdleSystemSleep", "Drivepull 다운로드 중"))
    iokit.IOPMAssertionCreateWithName.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                                  ctypes.POINTER(ctypes.c_uint32)]
    ok = iokit.IOPMAssertionCreateWithName(kind, 255, name, ctypes.byref(_awake)) == 0
    cf.CFRelease(kind)
    cf.CFRelease(name)
    return ok


# ---------------------------------------------------------------- 화면 (AppKit). 화면을 그리는 스레드에서만 부를 것
@functools.lru_cache(maxsize=1)
def _objc():
    lib = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    lib.objc_getClass.restype = ctypes.c_void_p
    lib.objc_getClass.argtypes = [ctypes.c_char_p]
    lib.sel_registerName.restype = ctypes.c_void_p
    lib.sel_registerName.argtypes = [ctypes.c_char_p]
    return lib


def _cls(name: str):
    return _objc().objc_getClass(name.encode())


def _send(obj, sel: str, *args, types=(), res=ctypes.c_void_p):
    lib = _objc()
    fn = ctypes.CFUNCTYPE(res, ctypes.c_void_p, ctypes.c_void_p, *types)(("objc_msgSend", lib))
    return fn(obj, lib.sel_registerName(sel.encode()), *args)


def _nsstring(s: str):
    return _send(_cls("NSString"), "stringWithUTF8String:", s.encode("utf-8", "replace"), types=(ctypes.c_char_p,))


def title_bar(win_id: int, rgb: tuple[int, int, int]) -> bool:
    """창 제목줄을 본문과 같은 색으로."""
    window = _send(win_id, "window")
    if not window:
        return False
    color = _send(_cls("NSColor"), "colorWithSRGBRed:green:blue:alpha:", *(c / 255 for c in rgb), 1.0,
                  types=(ctypes.c_double,) * 4)
    _send(window, "setTitlebarAppearsTransparent:", True, types=(ctypes.c_bool,), res=None)
    _send(window, "setBackgroundColor:", color, types=(ctypes.c_void_p,), res=None)
    return True


def dock_label(text: str) -> bool:
    """독 아이콘에 작은 글자 (진행률). 빈 글자면 지움."""
    app = _send(_cls("NSApplication"), "sharedApplication")
    tile = _send(app, "dockTile")
    _send(tile, "setBadgeLabel:", _nsstring(text) if text else None, types=(ctypes.c_void_p,), res=None)
    return True


def reduce_motion() -> bool:
    """시스템 설정 > 손쉬운 사용 > 동작 줄이기."""
    ws = _send(_cls("NSWorkspace"), "sharedWorkspace")
    return bool(_send(ws, "accessibilityDisplayShouldReduceMotion", res=ctypes.c_bool))


def default_browser() -> str:
    """기본 브라우저 앱의 경로 (/Applications/Google Chrome.app). 모르면 ""."""
    url = _send(_cls("NSURL"), "URLWithString:", _nsstring("https://drive.google.com"), types=(ctypes.c_void_p,))
    ws = _send(_cls("NSWorkspace"), "sharedWorkspace")
    app = _send(ws, "URLForApplicationToOpenURL:", url, types=(ctypes.c_void_p,))
    path = _send(app, "path") if app else None
    raw = _send(path, "UTF8String", res=ctypes.c_char_p) if path else None
    return raw.decode("utf-8", "replace") if raw else ""


def session_ending() -> bool:
    """지금 받은 종료 요청이 로그아웃·재시동·시스템 종료 때문인지 (⌘Q 가 아니라)."""
    mgr = _send(_cls("NSAppleEventManager"), "sharedAppleEventManager")
    ev = _send(mgr, "currentAppleEvent")
    if not ev:
        return False
    why = _send(ev, "attributeDescriptorForKeyword:", int.from_bytes(b"why?", "big"), types=(ctypes.c_uint32,))
    code = _send(why, "typeCodeValue", res=ctypes.c_uint32) if why else 0
    return code.to_bytes(4, "big") in (b"logo", b"rlgo", b"rrst", b"rsdn", b"rest", b"shut")


# ---------------------------------------------------------------- 앱 업데이트
def bundle(exe: Optional[str] = None) -> str:
    """지금 실행 중인 앱의 경로 (…/Drivepull.app). 앱으로 묶이지 않았으면 ""."""
    p = Path(exe or sys.executable)
    for up in p.parents:
        if up.suffix == ".app" and p.parent == up / "Contents" / "MacOS":
            return str(up)
    return ""


def can_replace(app: str) -> bool:
    """앱이 스스로 새 버전으로 바뀔 수 있는 곳에 있는지. dmg 안에서 바로 켰거나, 받은 폴더에서 바로 켜서
    맥이 임시 위치에서 실행하고 있으면(App Translocation) 안 된다."""
    if not app or "/AppTranslocation/" in app or app.startswith("/Volumes/"):
        return False
    return os.access(os.path.dirname(app), os.W_OK) and os.access(app, os.W_OK)


def arch() -> str:
    """이 맥에 맞는 앱 종류: "AppleSilicon" | "Intel". 인텔용 앱을 애플 실리콘 맥에서 켰으면 AppleSilicon."""
    import platform
    if platform.machine() == "arm64":
        return "AppleSilicon"
    try:
        r = subprocess.run(["/usr/sbin/sysctl", "-n", "sysctl.proc_translated"], capture_output=True, text=True, timeout=5)
        return "AppleSilicon" if r.stdout.strip() == "1" else "Intel"
    except (OSError, subprocess.SubprocessError):
        return "Intel"


def _run(*cmd: str, timeout: float = 180) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise OSError(f"{os.path.basename(cmd[0])} 실패 ({r.returncode}): {(r.stderr or r.stdout).strip()[-200:]}")


def install(dmg: str, app: str) -> None:
    """dmg 안의 새 앱으로 app 을 바꾼다. 새 앱을 다 복사하고 서명을 확인한 뒤에만 바꾸고, 실패하면 원래대로 둔다."""
    where = tempfile.mkdtemp(prefix="drivepull_")
    new, old = app + NEW, app + OLD
    try:
        _run("/usr/bin/hdiutil", "attach", dmg, "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", where)
        try:
            found = next((p for p in Path(where).glob("*.app")), None)
            if found is None:
                raise OSError("dmg 안에 앱이 없음")
            shutil.rmtree(new, ignore_errors=True)
            _run("/usr/bin/ditto", str(found), new)
        finally:
            for _ in range(5):
                if subprocess.run(["/usr/bin/hdiutil", "detach", where, "-quiet"], capture_output=True).returncode == 0:
                    break
                time.sleep(0.5)
            else:
                subprocess.run(["/usr/bin/hdiutil", "detach", where, "-force", "-quiet"], capture_output=True)
        _run("/usr/bin/codesign", "--verify", "--deep", new)
        shutil.rmtree(old, ignore_errors=True)
        os.rename(app, old)
        try:
            os.rename(new, app)
        except OSError:
            os.rename(old, app)
            raise
    except subprocess.SubprocessError as e:
        raise OSError(str(e))
    finally:
        shutil.rmtree(new, ignore_errors=True)
        try:
            os.rmdir(where)
        except OSError:
            pass


def launch(app: str) -> None:
    """앱을 새로 켠다 (지금 앱이 아직 꺼지는 중이어도)."""
    subprocess.Popen(["/usr/bin/open", "-n", app], close_fds=True)


def cleanup(app: str) -> None:
    """업데이트할 때 옆에 둔 예전 앱을 지운다."""
    for p in (app + OLD, app + NEW):
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
            log.info("예전 버전 정리: %s", os.path.basename(p))
