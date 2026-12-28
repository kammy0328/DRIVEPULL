"""작업 표시줄 아이콘에 진행률 표시 (Windows ITaskbarList3, 맥은 독 아이콘에 "42%"). 실패하면 아무 일도 하지 않는다."""
from __future__ import annotations

import sys

STATES = {"none": 0, "busy": 1, "normal": 2, "error": 4, "paused": 8}


class Taskbar:
    def __init__(self):
        self._obj = None
        self._last = None
        self.ok = False
        if sys.platform == "darwin":
            from PySide6.QtGui import QGuiApplication
            self.ok = QGuiApplication.platformName() == "cocoa"
            return
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD),
                            ("d", ctypes.c_ubyte * 8)]

            def guid(a, b, c, *d):
                return GUID(a, b, c, (ctypes.c_ubyte * 8)(*d))

            clsid = guid(0x56FDF344, 0xFD6D, 0x11D0, 0x95, 0x8A, 0x00, 0x60, 0x97, 0xC9, 0xA0, 0x90)
            iid = guid(0xEA1AFB91, 0x9E28, 0x4B86, 0x90, 0xE9, 0x9E, 0x9F, 0x8A, 0x5E, 0xEF, 0xAF)
            ole32 = ctypes.WinDLL("ole32")
            ole32.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
            ole32.CoCreateInstance.restype = ctypes.c_long
            obj = ctypes.c_void_p()
            if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(obj)) != 0 \
                    or not obj.value:
                return
            vtbl = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0],
                               ctypes.POINTER(ctypes.c_void_p))
            init = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[3])
            self._value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND,
                                             ctypes.c_ulonglong, ctypes.c_ulonglong)(vtbl[9])
            self._state = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.c_int)(vtbl[10])
            if init(obj) != 0:
                return
            self._obj = obj
            self.ok = True
        except Exception:  # noqa: BLE001
            self._obj = None

    def set(self, win, frac: float, state: str = "normal") -> bool:
        """win: 창 (QWidget). 값이 그대로면 다시 부르지 않는다."""
        if sys.platform == "darwin" and self.ok:
            text = f"{int(max(0.0, min(1.0, frac)) * 100)}%" if state in ("normal", "error") else ""
            if text != self._last:
                from .. import mac
                try:
                    mac.dock_label(text)
                except Exception:  # noqa: BLE001
                    return False
                self._last = text
            return True
        if self._obj is None:
            return False
        key = (round(frac, 3), state)
        if key == self._last:
            return True
        try:
            hwnd = int(win.winId())
            ok = self._state(self._obj, hwnd, STATES.get(state, 0)) == 0
            if state not in ("none", "busy"):
                ok = self._value(self._obj, hwnd, int(max(0.0, min(1.0, frac)) * 1000), 1000) == 0 and ok
            self._last = key
            return ok
        except Exception:  # noqa: BLE001
            return False
