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


# ---------------------------------------------------------------- 0.12
def _task(name, status, **k):
    from drivepull.engine import Task
    t = Task(name=name, dest=name, source={"id": name}, size=100, status=status)
    for a, v in k.items():
        setattr(t, a, v)
    return t


def _status(win, t):
    return win._dl_rows[t.uid].text(5)


def test_download_states_are_spelled_out(win):
    import time
    ts = [_task("a", "offline", retry_at=time.time() + 30, done_bytes=40), _task("b", "done", verified=True),
          _task("c", "done"), _task("d", "downloading", done_bytes=50)]
    win.svc.manager.tasks.extend(ts)
    win._refresh_downloads()
    assert _status(win, ts[0]).startswith("연결 끊김 · ") and "재시도" in _status(win, ts[0])
    assert _status(win, ts[1]) == "완료 · 검증됨" and _status(win, ts[2]) == "완료 · 검증 안 됨"
    assert "검사값" in win._dl_rows[ts[2].uid].toolTip(5)
    assert win.windowTitle().endswith("% · Drivepull") and win.all_toggle.text() == "모두 일시정지"
    assert win.seg_dl.count() == 2                           # 끊겨서 기다리는 것도 받는 중으로 셈
    ts[3].status = "paused"
    win._refresh_downloads()
    assert not win.side_stat.isHidden() and "다시 시도" in win.side_lbl.text()             # 다른 화면에서도 보이게
    ts[0].error = "구글 서버가 응답하지 않습니다: 서버 응답 503"
    win._refresh_downloads()
    assert _status(win, ts[0]).startswith("구글 응답 없음 · ")                              # 인터넷 문제가 아닐 땐 다르게
    ts[3].status = "queued"                                  # (실제로 돌고 있는 작업이 아니라서 대기로 바꿔 둠)
    win._toggle_all()
    assert ts[0].status == ts[3].status == "paused"
    assert win.all_toggle.text() == "모두 재개" and win.windowTitle() == "Drivepull"
    win._toggle_all()
    assert ts[0].status == "queued"


def test_interrupted_downloads_resume_after_login_check(win):
    mgr = win.svc.manager
    a, b = _task("a", "paused"), _task("b", "paused")
    mgr.tasks.extend([a, b])
    mgr.interrupted = [a.uid]
    mgr.hold = True
    win.auth_ready()
    assert a.status == "queued" and b.status == "paused" and not mgr.hold     # 직접 멈춘 b 는 그대로
    assert win.pages.currentIndex() == 1
    c = _task("c", "paused")
    mgr.tasks.append(c)
    mgr.interrupted = [c.uid]
    win.s.resume_on_start = False
    win.s.cleanup_on_exit = False
    win.auth_ready()
    assert c.status == "paused"


def test_first_moves_row_to_top(win):
    ts = [_task(n, "queued") for n in "abc"]
    win.svc.manager.tasks.extend(ts)
    win._refresh_downloads()
    assert win.dl.topLevelItem(0).text(0) == "a"
    win.svc.manager.prioritize([ts[2].uid])
    win._dl_reorder = True
    win._refresh_downloads()
    assert [win.dl.topLevelItem(i).text(0) for i in range(3)] == ["c", "a", "b"]
    assert win.dl.itemWidget(win.dl.topLevelItem(0), 6) is not None


def test_recent_links_and_history_page(win, tmp_path):
    assert win.links_btn.isHidden() and win.recent_box.isHidden()
    _load(win)
    _load(win, "other")
    _load(win)
    rec = win.s.extra["recent_links"]
    assert [x["url"][-1] for x in rec] == ["r", "r"[:0] + "other"[-1]] and rec[0]["n"] == 1    # 같은 링크는 한 번만, 최근 것이 위
    assert not win.links_btn.isHidden() and win.recent_box.layout().count() == 3
    win._forget_link(rec[1]["url"])
    assert len(win.s.extra["recent_links"]) == 1
    # 받은 기록
    f = tmp_path / "a.mov"
    f.write_bytes(b"x")
    win.svc.history.record(_task("a.mov", "done", dest=str(f), source={"id": "r1"}, size=10))
    win._switch_page(3)
    page = win.history_page
    page.refresh()
    assert page.tree.topLevelItemCount() == 1 and page.tree.topLevelItem(0).text(3) == str(tmp_path)
    q, it = next(win._iter_file_items())
    win._sync_received()
    assert it.received == "received"
    page.search.setText("없는 이름")
    page.refresh(force=True)
    assert page.tree.topLevelItemCount() == 0 and "검색" in page.empty.text()
    page.search.setText("")
    page.refresh(force=True)
    page.tree.topLevelItem(0).setSelected(True)
    page.forget_selected()
    win._sync_received()
    assert page.tree.topLevelItemCount() == 0 and it.received == "" and f.exists()      # 파일은 그대로


def test_speed_limit_button(win):
    win._set_limit(30)
    assert win.s.speed_limit_mb == 30 and win.limit_btn.text().strip() == "제한 30 MB/s"
    assert win.svc.manager.limiter.rate() == 30e6
    win._set_limit(0)
    assert win.limit_btn.text().strip() == "속도 제한" and win.svc.manager.limiter.rate() == 0


def test_expired_login_shows_in_account_button(win):
    win.svc.auth.expired = True
    win._refresh_downloads()
    assert win.account_btn.text().strip() == "다시 로그인 필요" and "만료" in win.toast.text()


# ---------------------------------------------------------------- 0.13
def test_slow_storage_and_moving_are_shown(win, monkeypatch):
    import drivepull.ui.main_window as M
    from drivepull.ui.widgets import PROGRESS_ROLE
    monkeypatch.setattr(M, "is_network_path", lambda p: True)
    a = _task("a", "downloading", done_bytes=50, disk_wait=0.8, connections=8)
    b = _task("b", "moving", done_bytes=100, verify_bytes=40, stage="x", speed=10.0)
    win.svc.manager.tasks.extend([a, b])
    win._refresh_downloads()
    assert _status(win, a) == "다운로드 중 · 저장 위치가 느림" and "먼저 받고" in win._dl_rows[a.uid].toolTip(5)
    assert _status(win, b) == "저장 위치로 옮기는 중" and win._dl_rows[b.uid].data(2, PROGRESS_ROLE) == 0.4
    assert win._dl_rows[b.uid].text(4) == "6초"               # 남은 60바이트를 초당 10바이트로
    a.disk_wait = 0.1
    win._refresh_downloads()
    assert _status(win, a) == "다운로드 중 · 8연결"


def test_stage_setting_needs_a_local_folder(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication

    import drivepull.ui.settings_dialog as SD
    from drivepull.config import Settings
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(Settings, "save", lambda self: None)
    pick = [""]
    monkeypatch.setattr(SD.QFileDialog, "getExistingDirectory", lambda *a: pick[0])
    s = Settings()
    d = SD.SettingsDialog(s)
    d.stage.setChecked(True)
    assert not d.stage.isChecked()                            # 폴더를 고르지 않으면 켜지지 않음
    pick[0] = str(tmp_path)
    d.stage.setChecked(True)
    assert d.stage.isChecked() and str(tmp_path) in d.stage_lbl.text()
    d._save()
    assert s.stage_network and s.stage_dir == os.path.normpath(str(tmp_path))


# ---------------------------------------------------------------- 0.14
def _big(win):
    from drivepull.drive import DriveItem, DriveLink
    kids = [DriveItem(id="m1", name="A001.mov", size=10), DriveItem(id="m2", name="A002.mov", size=10),
            DriveItem(id="p1", name="A001_proxy.mp4", size=5)]
    sub = DriveItem(id="d", name="스틸", is_folder=True, children=[DriveItem(id="j1", name="still.jpg", size=1),
                                                                 DriveItem(id="m3", name="B001.mov", size=10)])
    root = DriveItem(id="R", name="폴더", is_folder=True, children=kids + [sub])
    win._on_listed(root, "", win._req, [DriveLink("folder", "R")])
    return {it.name: q for q, it in win._iter_file_items()}


def _names(win):
    return sorted(it.name for it, _ in win._selected())


def test_select_all_while_searching_takes_only_visible_files(win):
    from PySide6.QtCore import Qt
    q = _big(win)
    win._check_all(False)
    win.filter.setText(".mov")
    win._check_all(True)
    assert _names(win) == ["A001.mov", "A002.mov", "B001.mov"]          # 검색에 안 걸린 프록시·사진은 그대로
    win._update_summary()
    assert win.all_btn.text() == "선택 해제"                              # 보이는 건 다 선택됨
    win._check_all(False)
    assert _names(win) == []
    q["still.jpg"].setCheckState(0, Qt.Checked)                          # 검색 전에 골라 둔 것
    win._update_summary()
    assert "검색에 안 보이는 1개 포함" in win.sel_lbl.text()
    folder = q["B001.mov"].parent()
    folder.setCheckState(0, Qt.Checked)                                  # 검색 중에 폴더를 체크
    assert _names(win) == ["B001.mov", "still.jpg"]
    folder.setCheckState(0, Qt.Unchecked)
    assert _names(win) == ["still.jpg"]                                  # 안 보이는 파일의 선택은 건드리지 않음
    win.filter.setText("")
    win._check_all(True)
    assert len(_names(win)) == 5                                         # 검색을 지우면 전체


def test_blocked_file_opens_preview_window(win, monkeypatch):
    import drivepull.ui.preview as P
    calls = []
    monkeypatch.setattr(P, "find_browser", lambda: r"C:\chrome.exe")
    monkeypatch.setattr(P.subprocess, "Popen", lambda args, **k: calls.append(args))
    q = _big(win)
    it = q["A001.mov"].data(0, 257)
    it.blocked, it.resource_key = True, "rk1"
    win.play_item(q["A001.mov"])
    assert calls[0][0] == r"C:\chrome.exe"
    assert calls[0][1] == "--app=https://drive.google.com/file/d/m1/preview?resourcekey=rk1"
    assert "미리보기 창" in win.toast.text()
    opened = []
    monkeypatch.setattr(P, "find_browser", lambda: "")
    from PySide6.QtGui import QDesktopServices
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda u: opened.append(u.toString()) or True)
    win.play_item(q["A001.mov"])
    assert opened == ["https://drive.google.com/file/d/m1/view?resourcekey=rk1"] and "브라우저" in win.toast.text()
