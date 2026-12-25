"""여러 테스트 파일이 같이 쓰는 준비물."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def win(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    import drivepull.service as SV
    from drivepull.config import Settings
    from drivepull.engine import DownloadManager
    from drivepull.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    for n in ("QUEUE_PATH", "HISTORY_PATH", "COPIES_PATH", "WATCH_PATH"):
        monkeypatch.setattr(SV, n, tmp_path / f"{n}.json")
    monkeypatch.setattr(DownloadManager, "_start", lambda self, t, small=False: None)
    monkeypatch.setattr(Settings, "save", lambda self: None)
    s = Settings()
    s.last_save_dir = str(tmp_path / "지난번")
    s.check_updates = False
    svc = SV.Service(s)
    w = MainWindow(svc, s)
    w.show()
    app.processEvents()
    yield w
    w._dl_timer.stop()
    svc.shutdown()
    w.loader.shutdown()
    w.hide()
