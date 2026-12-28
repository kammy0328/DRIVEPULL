"""로그인 정보를 Windows 계정으로만 풀리게 암호화 (DPAPI). 다른 PC나 다른 계정에서는 못 읽는다.

맥은 이 계정만 읽을 수 있는 파일로 둔다 (auth._save). 키체인은 앱 서명이 바뀔 때마다(업데이트할 때마다)
암호를 묻는 창이 떠서 쓰지 않는다."""
from __future__ import annotations

import sys

MAGIC = b"DPAPI1\n"
PLAIN = b"PLAIN1\n"      # Windows 가 아닌 곳에서


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.LocalFree.restype = ctypes.c_void_p
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    buf = ctypes.create_string_buffer(data, len(data))
    src = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = Blob()
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):   # 1 = 창 띄우지 않기
        raise OSError(ctypes.get_last_error(), "DPAPI 실패")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        k32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(data: bytes) -> bytes:
    if sys.platform == "win32":
        return MAGIC + _dpapi(data, True)
    return PLAIN + data


def unprotect(blob: bytes) -> bytes:
    """풀 수 없으면 (다른 PC에서 복사해 온 파일 등) ValueError."""
    if blob.startswith(MAGIC) and sys.platform == "win32":
        try:
            return _dpapi(blob[len(MAGIC):], False)
        except OSError as e:
            raise ValueError(str(e))
    if blob.startswith(PLAIN):
        return blob[len(PLAIN):]
    raise ValueError("알 수 없는 형식")
