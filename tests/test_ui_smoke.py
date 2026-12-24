"""창이 실제로 열리는지 (v0.3.0~0.7.2 에서 설정 창이 오류로 안 열리던 문제 회귀 방지)."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")


def test_settings_dialog_opens_and_saves(monkeypatch):
    from PySide6.QtWidgets import QApplication

    from drivepull.config import Settings
    from drivepull.ui.settings_dialog import SettingsDialog
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Settings, "save", lambda self: None)
    s = Settings()
    d = SettingsDialog(s)
    d.show()
    app.processEvents()
    assert "최대" in d.conns_lbl.text()
    d.auto.setChecked(False)
    assert "최대" not in d.conns_lbl.text()
    d.conns.setValue(12)
    d._save()
    assert s.connections_per_file == 12 and s.auto_connections is False


def test_page_not_dimmed(monkeypatch):
    """페이지 전환 효과가 끝나 있을 때는 화면이 원래 밝기여야 함."""
    from PySide6.QtWidgets import QApplication, QWidget

    from drivepull.ui import motion
    from drivepull.ui.widgets import FadeIn
    monkeypatch.setattr(motion, "enabled", lambda: True)
    QApplication.instance() or QApplication([])
    w = QWidget()
    f = FadeIn(w)
    assert not f.eff.isEnabled()
    f.play()
    assert f.eff.isEnabled()
    f.anim.setCurrentTime(f.anim.duration())
    f.anim.stop()


def test_ui_colors_are_neutral():
    """상태색(완료·대기·오류)을 뺀 UI 색은 무채색 (색보정 화면 옆에서 눈에 색을 더하지 않게)."""
    from drivepull.ui import style
    for k, v in vars(style).items():
        if k.isupper() and isinstance(v, str) and v.startswith("#") and k not in ("OK", "WARN", "ERR"):
            assert v[1:3] == v[3:5] == v[5:7], (k, v)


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
    monkeypatch.setattr(DownloadManager, "_start", lambda self, t: None)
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


def _tree(rid="r"):
    from drivepull.drive import DriveItem
    return DriveItem(id=rid, name="폴더", is_folder=True, children=[DriveItem(id=rid + "1", name="a.mov", size=10)])


def _load(w, rid="r"):
    from drivepull.drive import DriveLink
    w._on_listed(_tree(rid), "", w._req, [DriveLink("folder", rid)])


def test_save_dir_is_never_preselected(win, tmp_path, monkeypatch):
    import drivepull.ui.main_window as M
    asked = []
    pick = [""]
    monkeypatch.setattr(M.QFileDialog, "getExistingDirectory", lambda *a: asked.append(a[2]) or pick[0])
    _load(win)
    assert win.save_dir == "" and win.dest_btn.text() == "저장 위치 선택"
    win._start_download()
    assert asked and win.svc.manager.snapshot() == []         # 고르지 않으면 받지 않음
    pick[0] = str(tmp_path)
    win._start_download()
    assert win.svc.manager.snapshot()[0].dest.startswith(str(tmp_path))
    assert win.s.extra["recent_dirs"] == [os.path.normpath(str(tmp_path))]
    _load(win)
    assert win.save_dir                                        # 같은 링크를 다시 불러오면 유지
    _load(win, "other")
    assert win.save_dir == ""                                  # 다른 링크면 새로 고르게


def test_update_closes_without_asking_and_resumes(win, tmp_path, monkeypatch):
    from drivepull.engine import Task
    t = Task(name="a", dest=str(tmp_path / "a"), source={"id": "a"}, size=10)
    win.svc.manager.add([t])
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.exec", lambda self: (_ for _ in ()).throw(AssertionError("물어봄")))
    win.s.extra["resume_after_update"] = [t.uid]
    win.update_path, win._quitting = "x", True
    win.close()
    assert not win.isVisible() and t in win.svc.manager.snapshot()


def test_toast_and_drop(win):
    from PySide6.QtCore import QMimeData, QUrl
    win._toast("안녕하세요", error=True)
    assert win.toast.text() == "안녕하세요"
    win.toast.dismiss()

    class E:
        def __init__(self, text):
            self.m = QMimeData()
            self.m.setUrls([QUrl(text)])

        def mimeData(self):
            return self.m
    assert win._drag_text(E("https://drive.google.com/drive/folders/1GEtdvNV4DWynfk4s7IFyR1swr"))
    assert not win._drag_text(E("https://example.com/abcdefghijklmnop"))


def _pump(app, sec, probe):
    import time
    out, end = [], time.time() + sec
    while time.time() < end:
        app.processEvents()
        out.append(probe())
        time.sleep(0.01)
    return out


def test_motion_is_gradual_and_settles(win, monkeypatch):
    """메뉴 선택 표시·진행 막대가 중간 값을 거쳐 움직이고, 끝나면 타이머가 멈춰서 CPU 를 쓰지 않아야 함."""
    from PySide6.QtWidgets import QApplication

    from drivepull.engine import Task
    from drivepull.ui import motion
    monkeypatch.setattr(motion, "enabled", lambda: True)
    app = QApplication.instance()
    _pump(app, 0.1, lambda: 0)
    xs = _pump(app, 0.5, lambda: win.tab_line.y()) if win._switch_page(1) is None else []
    assert len(set(xs)) > 4 and xs[-1] == win.tab_line._target().y()
    t = Task(name="a", dest="a", source={"id": "a"}, size=100, status="downloading")
    win.svc.manager.tasks.append(t)
    win._refresh_downloads()
    _pump(app, 0.2, lambda: 0)
    t.done_bytes = 60
    win._refresh_downloads()
    vs = _pump(app, 2.5, lambda: win.dl_bar.shown.get(t.uid, 0))
    assert vs == sorted(vs) and len({round(v, 3) for v in vs}) > 8 and abs(vs[-1] - 0.6) < 0.01
    assert win.mark._timer.isActive()              # 받는 동안 로고가 움직임
    t.status = "done"
    t.done_bytes = 100
    _pump(app, 2.5, lambda: win._refresh_downloads())
    assert not win.dl_bar.timer.isActive() and not win.mark._timer.isActive()


def test_motion_off_changes_at_once(win, monkeypatch):
    """Windows 에서 애니메이션을 끈 PC: 움직임 없이 바로 바뀌고 화면이 흐려진 채 남지 않아야 함."""
    from drivepull.engine import Task
    from drivepull.ui import motion
    monkeypatch.setattr(motion, "enabled", lambda: False)
    win._switch_page(1)
    assert win.tab_line.geometry() == win.tab_line._target() and not win._fades[1].eff.isEnabled()
    win.svc.manager.tasks.append(Task(name="a", dest="a", source={"id": "a"}, size=100, status="downloading"))
    win._refresh_downloads()
    assert not win.mark._timer.isActive()
    win._toast("알림")
    assert win.toast.text() == "알림"


def test_dest_button_opens_folder_dialog_directly(win, tmp_path, monkeypatch):
    import drivepull.ui.main_window as M
    asked = []
    monkeypatch.setattr(M.QFileDialog, "getExistingDirectory", lambda *a: asked.append(1) or str(tmp_path))
    _load(win)
    win.dest_btn.click()
    assert asked == [1] and win.save_dir == os.path.normpath(str(tmp_path))
    assert not win.recent_btn.isHidden()


def test_details_fill_in_later(win):
    """공개 링크는 목록이 먼저 뜨고 날짜·해상도가 나중에 채워짐."""
    from PySide6.QtCore import Qt
    _load(win)
    q, it = next(win._iter_file_items())
    assert q.text(1) == q.text(5) == ""
    it.modified, it.uploaded = "2025-11-03", "2025-11-13T06:48:43Z"
    it.width, it.height, it.duration_ms = 3840, 2160, 15509
    win._on_size(it.id, it.size)
    assert q.text(1) == "3840×2160 · 0:15" and q.text(4) == "2025-11-03" and q.text(5).startswith("2025-11-1")
    assert q.checkState(0) == Qt.Checked and win.all_btn.text() == "선택 해제"
