"""여러 테스트 파일이 같이 쓰는 준비물."""
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def _mac_like_others(request, monkeypatch):
    """맥: 디스크에 적는 방법(전용 명령)과 디스크 종류는 test_mac.py 에서 실제로 확인하고, 나머지는 다른 OS 와 같은 조건으로."""
    if sys.platform == "darwin" and not request.module.__name__.endswith("test_mac"):
        import drivepull.engine as E
        monkeypatch.setattr(E, "flush_file", lambda fd, remote=False: E.os.fsync(fd))
        monkeypatch.setattr(E, "disk_is_hdd", lambda p: None)
    yield


@pytest.fixture()
def win(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    import drivepull.service as SV
    from drivepull.config import Settings
    from drivepull.engine import DownloadManager
    from drivepull.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    # 앞 테스트가 창을 닫으며 QApplication.exit() 를 불렀으면 그 뒤로 안쪽 이벤트 루프가 돌지 않음: 한 번 돌려서 되돌림
    from PySide6.QtCore import QTimer
    QTimer.singleShot(0, lambda: app.exit(0))
    app.exec()
    for n in ("QUEUE_PATH", "HISTORY_PATH", "COPIES_PATH", "WATCH_PATH"):
        monkeypatch.setattr(SV, n, tmp_path / f"{n}.json")
    monkeypatch.setattr(DownloadManager, "_start", lambda self, t, small=False: None)
    monkeypatch.setattr(Settings, "save", lambda self: None)
    s = Settings()
    s.last_save_dir = str(tmp_path / "지난번")
    s.check_updates = False
    svc = SV.Service(s)
    w = MainWindow(svc, s)
    w.setMinimumSize(1200, 660)       # 화면 없는 실행 환경은 800x800 이라서 작은 화면용 크기로 줄어듦
    w.resize(1240, 800)
    w.show()
    app.processEvents()
    yield w
    w._dl_timer.stop()
    svc.shutdown()
    w.loader.shutdown()
    w.hide()
    # 지우지 않으면 다음 테스트에서 포인트 색을 바꿀 때마다 쌓인 창을 모두 다시 칠해서 점점 느려짐
    from PySide6.QtCore import QEvent
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
