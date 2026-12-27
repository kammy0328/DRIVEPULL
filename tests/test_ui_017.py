"""0.17 화면 쪽: 읽지 못한 폴더 표시, 로그인 만료 뒤 이어받기, NAS 가 꺼져 있을 때, 종료·중복 실행."""
import os
import subprocess
import sys
import textwrap
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication  # noqa: E402

from drivepull.drive import DriveItem, DriveLink  # noqa: E402
from drivepull.engine import Task  # noqa: E402
from drivepull.ui import main_window as MW  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _add(win, name, status, **kw):
    t = Task(name=name, dest=f"/x/{name}", size=1000, md5="", source={"id": name, "mode": "api"}, status=status)
    for k, v in kw.items():
        setattr(t, k, v)
    win.svc.manager.tasks.append(t)
    return t


def test_unreadable_folder_is_marked_in_the_list(win, monkeypatch):
    """폴더 하나를 못 읽으면 전체가 실패하거나 조용히 빠지지 않고, 어느 폴더인지 보여야 한다."""
    said = []
    monkeypatch.setattr(win, "_toast", lambda text, error=False: said.append((text, error)))
    bad = DriveItem("b", "DAY2", is_folder=True, failed="구글 서버 오류 (500)")
    ok = DriveItem("o", "DAY1", is_folder=True, children=[DriveItem("f", "a.mov", size=1)])
    root = DriveItem("r", "촬영본", is_folder=True, children=[ok, bad])
    win._on_listed(root, "", win._req, [DriveLink("folder", "r")])
    top = win.tree.topLevelItem(0)
    rows = {top.child(i).text(0): top.child(i).text(1) for i in range(top.childCount())}
    assert rows == {"DAY1": "", "DAY2": "읽지 못함"}
    assert len(said) == 1 and said[0][1] and "DAY2" in said[0][0]


def test_files_waiting_for_login_resume_after_login(win):
    """로그인이 만료된 채 앱을 켜면 비공개 파일은 멈춰 있는데, 다시 로그인해도 그대로 멈춰 있었음."""
    a = _add(win, "a.mov", "paused", was_active=True)
    b = _add(win, "b.mov", "paused", was_active=True)
    b.source["mode"] = "public"
    mine = _add(win, "c.mov", "paused")                      # 직접 멈춘 파일
    win.svc.manager.interrupted = [a.uid, b.uid]
    win.svc.auth.expired = True
    win.auth_ready()
    assert (a.status, b.status, mine.status) == ("paused", "queued", "paused")
    win.svc.auth.expired = False
    win._on_login_done("")
    assert (a.status, mine.status) == ("queued", "paused")


def test_nas_that_is_off_does_not_freeze_the_window(win, monkeypatch):
    """켤 때와 저장 위치를 고를 때 NAS 폴더가 있는지 확인하느라, NAS 가 꺼져 있으면 화면이 수십 초 멈췄음."""
    touched = []
    for name in ("exists", "isdir", "getsize"):
        real = getattr(os.path, name)

        def spy(p, real=real):
            if str(p).startswith("/nas"):
                touched.append(p)
            return real(p)
        monkeypatch.setattr(os.path, name, spy)
    monkeypatch.setattr(MW, "is_network_path", lambda p: p.startswith("/nas"))
    win.s.extra["recent_dirs"] = ["/nas/MV", "/없는 폴더"]
    t = _add(win, "a.mov", "paused", done_bytes=500)
    t.dest = "/nas/MV/a.mov"
    win._set_dest("")
    assert win._recent_dirs() == ["/nas/MV"]
    win.auth_ready()
    assert not touched


def test_window_closes_even_if_a_step_fails(win, monkeypatch):
    """종료 절차 하나가 실패하면 창만 사라지고 앱은 남아서, 다시 켜도 창이 뜨지 않았음."""
    done = []
    win.s.cleanup_on_exit = False
    monkeypatch.setattr(QApplication, "exit", lambda code=0: done.append("exit"))
    real = win.loader.shutdown
    monkeypatch.setattr(win.loader, "shutdown", lambda: real() if done else 1 / 0)
    monkeypatch.setattr(win.svc.manager, "save_queue", lambda: done.append("saved"))
    assert win.close()
    assert done[-1] == "exit" and "saved" in done


def test_new_list_does_not_leave_the_player_pointing_at_deleted_rows(win, monkeypatch):
    calls = []

    class Player:
        def detach(self):
            calls.append("detach")

        def close(self):
            pass
    win.player = Player()
    monkeypatch.setattr(threading, "Thread", type("T", (), {"__init__": lambda s, **k: None, "start": lambda s: None}))
    win.link.setText("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOp")
    win._load()
    assert calls == ["detach"]


def test_thumbnails_are_tried_again_after_a_glitch(win, monkeypatch):
    """썸네일을 받다가 한 번 끊기면 앱을 다시 켤 때까지 빈칸이었음."""
    ld = win.loader
    jobs = []
    monkeypatch.setattr(ld.pool, "submit", lambda *a: jobs.append(a))
    it = DriveItem("fid1", "a.mov", thumb_url="http://x", mode="public")
    monkeypatch.setattr(ld, "_session", lambda: 1 / 0)
    ld.request([it])
    assert len(jobs) == 1
    ld._job("fid1", "http://x", "public")
    ld.request([it])
    assert len(jobs) == 1                                     # 바로 다시 두드리지는 않음
    ld.failed["fid1"] = time.monotonic() - 1
    ld.request([it])
    assert len(jobs) == 2


HOLDER = textwrap.dedent("""
    import sys, time
    from PySide6.QtCore import QCoreApplication, QTimer
    from drivepull.single import SingleInstance
    app = QCoreApplication([])
    s = SingleInstance(sys.argv[1])
    assert s.acquire()
    print("ready", flush=True)
    if sys.argv[2] == "closing":            # 꺼지는 중: 창은 응답하지 않고 정리만 하다가 2초 뒤 꺼짐
        time.sleep(2)
    else:
        s.activated.connect(lambda: print("shown", flush=True))
        QTimer.singleShot(6000, app.quit)
        app.exec()
    s.release()
""")


@pytest.mark.parametrize("state, first", [("running", False), ("closing", True)])
def test_second_launch(win, tmp_path, state, first):
    """이미 켜져 있으면 그 창을 앞으로. 꺼지는 중이면 (전에는 아무 반응이 없었음) 다 꺼진 뒤 새로 켠다."""
    from drivepull.single import SingleInstance
    p = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path), state], cwd=ROOT, stdout=subprocess.PIPE,
                         text=True, env={**os.environ, "PYTHONPATH": ROOT})
    assert p.stdout.readline().strip() == "ready"
    s = SingleInstance(str(tmp_path))
    began = time.monotonic()
    assert s.acquire() is first
    if first:
        assert 1 < time.monotonic() - began < 15
        s.release()
    else:
        assert p.stdout.readline().strip() == "shown"
        p.kill()
    p.wait()


def test_dates_fit_their_columns(win):
    """수정일 칸이 좁아서 '12…00' 처럼 잘려 보였음."""
    from PySide6.QtGui import QFont, QFontMetrics

    from drivepull.ui import style
    fm = QFontMetrics(style.tabular(QFont(win.tree.font())))
    need = max(fm.horizontalAdvance(x) for x in ("12-20 10:00", "2025-12-20"))
    for col in (4, 5):
        assert win.tree.columnWidth(col) >= need + 16, col


def test_unreadable_folder_has_a_visible_badge():
    from drivepull.ui.names import state_of, states
    it = DriveItem("b", "DAY2", is_folder=True, failed="오류")
    assert states()[state_of(it)][0] == "읽지 못함"
    assert state_of(DriveItem("b", "DAY2", is_folder=True)) == ""
