"""중복 실행 방지: 이미 켜져 있으면 그 창을 앞으로 가져온다."""
from __future__ import annotations

import hashlib
import sys

from PySide6.QtCore import QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from .config import app_dir

MUTEX = "DrivepullRunning"     # 설치 프로그램이 실행 중인지 확인할 때 씀 (installer/drivepull.iss)


class SingleInstance(QObject):
    activated = Signal()

    def __init__(self, folder=None):
        super().__init__()
        folder = str(folder or app_dir())
        self.name = "drivepull_" + hashlib.md5(folder.encode()).hexdigest()[:12]
        # 앱이 강제 종료돼도 파일에 적힌 프로세스가 없으면 다시 잠글 수 있음
        self.lockfile = QLockFile(folder + "/app.lock")
        self.lockfile.setStaleLockTime(0)
        self.server = None
        self._mutex = None

    def acquire(self) -> bool:
        """처음 실행이면 True. 이미 실행 중이면 그 창을 깨우고 False."""
        if not self.lockfile.tryLock(200):
            s = QLocalSocket()
            s.connectToServer(self.name)
            if s.waitForConnected(1500):
                s.write(b"show")
                s.waitForBytesWritten(1000)
                s.disconnectFromServer()
            return False
        QLocalServer.removeServer(self.name)
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self._on_connect)
        self.server.listen(self.name)
        if sys.platform == "win32":
            try:
                import ctypes
                fn = ctypes.windll.kernel32.CreateMutexW
                fn.restype = ctypes.c_void_p
                self._mutex = fn(None, False, MUTEX)
            except Exception:  # noqa: BLE001
                pass
        return True

    def _on_connect(self):
        c = self.server.nextPendingConnection()
        if c is not None:
            c.disconnected.connect(c.deleteLater)
        self.activated.emit()

    def release(self):
        if self.server is not None:
            self.server.close()
        self.lockfile.unlock()
        if self._mutex:       # 설치 프로그램이 "실행 중"으로 보지 않게
            import ctypes
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._mutex))
            self._mutex = None
