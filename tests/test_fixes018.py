"""0.18.0 디버깅에서 찾은 문제."""
import os
import threading
import time

import drivepull.engine as E
from drivepull.engine import DownloadManager, Task
from tests.test_engine import DATA
from tests.test_engine import server  # noqa: F401
from tests.test_fixes017 import S, Src, task, wait


class Creds:
    token = "t"
    valid = False

    def __init__(self, gate):
        self.gate = gate

    def refresh(self, request):
        self.gate.wait(20)
        self.valid = True

    def to_json(self):
        return '{"token": "t"}'


def test_logout_does_not_wait_for_google(tmp_path, monkeypatch):
    """인터넷이 불안해서 로그인 확인이 오래 걸리는 동안 로그아웃을 누르면 화면이 수십 초 멈췄고,
    그 뒤 확인이 끝나면서 지운 로그인이 다시 저장될 수 있었음."""
    import drivepull.auth as A
    for n in ("TOKEN_PATH", "LEGACY_TOKEN_PATH"):
        monkeypatch.setattr(A, n, tmp_path / n)
    monkeypatch.setattr(A.requests, "post", lambda *a, **k: None)
    gate = threading.Event()
    a = A.GoogleAuth()
    a.creds = Creds(gate)
    got = []
    t = threading.Thread(target=lambda: got.append(a.headers()))
    t.start()
    time.sleep(0.2)
    began = time.monotonic()
    a.logout()
    assert time.monotonic() - began < 1 and a.creds is None
    gate.set()
    t.join(10)
    assert got == [{}] and list(tmp_path.iterdir()) == []


def test_saved_login_is_private(tmp_path, monkeypatch):
    import sys

    import drivepull.auth as A
    for n in ("TOKEN_PATH", "LEGACY_TOKEN_PATH"):
        monkeypatch.setattr(A, n, tmp_path / n)
    a = A.GoogleAuth()
    a.creds = Creds(threading.Event())
    a._save(a.creds)
    a._save(a.creds)
    f = tmp_path / "TOKEN_PATH"
    assert a._read()["creds"] == {"token": "t"} and len(list(tmp_path.iterdir())) == 1
    if sys.platform != "win32":
        assert os.stat(f).st_mode & 0o077 == 0


# ---------------------------------------------------------------- 응답하지 않는 NAS
def test_cancel_and_delete_do_not_wait_for_a_dead_nas(server, tmp_path, monkeypatch):  # noqa: F811
    """NAS 가 꺼져 있을 때 취소·삭제를 누르면 임시 파일을 지우려고 파일마다 기다리느라 화면과 다른 다운로드가 모두 멈췄음."""
    m = DownloadManager(S(), lambda t: Src(server), None)
    m.hold = True
    ts = [task(tmp_path, f"{i}.mov") for i in range(6)]
    m.add(ts)
    (tmp_path / "out").mkdir()
    real, gate = os.remove, threading.Event()

    def remove(p, *a, **k):
        gate.wait(20)
        return real(p, *a, **k)
    monkeypatch.setattr(E.os, "remove", remove)
    for act in (lambda: m.cancel([t.uid for t in ts[:3]]), lambda: m.remove([t.uid for t in ts[3:]]), m.snapshot):
        began = time.monotonic()
        act()
        assert time.monotonic() - began < 1.5
    assert [t.status for t in m.snapshot()] == ["canceled"] * 3
    gate.set()
    assert wait(lambda: not m._wiping)
    m.shutdown()


def test_new_download_waits_until_the_old_leftover_is_gone(server, tmp_path, monkeypatch):  # noqa: F811
    """지우는 중인 임시 파일과 같은 자리에 바로 다시 받으면, 새로 받는 파일이 지워질 수 있다."""
    m = DownloadManager(S(), lambda t: Src(server), None)
    m.hold = True
    t = task(tmp_path)
    m.add([t])
    (tmp_path / "out").mkdir()
    open(t.part_path, "wb").write(b"old")
    real, gate = os.remove, threading.Event()
    monkeypatch.setattr(E.os, "remove", lambda p, *a, **k: (gate.wait(20), real(p, *a, **k))[1])
    m.remove([t.uid])
    again = task(tmp_path)
    m.add([again])
    m.hold = False
    m._wake.set()
    time.sleep(0.8)
    assert again.status == "queued" and os.path.exists(t.part_path)
    gate.set()
    assert wait(lambda: again.status == "done"), (again.status, again.error)
    assert open(again.dest, "rb").read() == DATA and not os.path.exists(again.part_path)
    m.shutdown()


def test_window_stays_alive_while_the_nas_answers(win, tmp_path, monkeypatch):
    """꺼진 NAS 를 저장 위치로 두고 '다운로드'를 누르면 응답이 올 때까지 창이 멈췄음."""
    from PySide6.QtCore import QTimer

    from drivepull.drive import DriveItem, DriveLink
    root = DriveItem("r", "n", is_folder=True, children=[DriveItem("a", "a.mov", size=100)])
    win._on_listed(root, "", win._req, [DriveLink("folder", "r")])
    win.save_dir = str(tmp_path / "nas")
    ticks = []
    timer = QTimer(interval=50, timeout=lambda: ticks.append(time.monotonic()))
    timer.start()
    real = os.makedirs
    monkeypatch.setattr("drivepull.ui.main_window.os.makedirs", lambda *a, **k: (time.sleep(1.5), real(*a, **k))[1])
    win._start_download()
    timer.stop()
    assert len(ticks) >= 15 and max(b - a for a, b in zip(ticks, ticks[1:])) < 0.6
    assert [t.name for t in win.svc.manager.tasks] == ["a.mov"] and not win._starting

    def dead(*a, **k):
        time.sleep(0.4)
        raise OSError(53, "네트워크 경로를 찾지 못했습니다")
    monkeypatch.setattr("drivepull.ui.main_window.os.makedirs", dead)
    said = []
    monkeypatch.setattr(win, "_toast", lambda text, error=False: said.append((text, error)))
    win._start_download()
    assert said and said[-1][1] and "저장 위치" in said[-1][0] and not win._starting


def test_space_is_checked_once_per_folder(tmp_path, monkeypatch):
    """맥에서는 파일마다 저장 위치를 확인해서, NAS 에 수천 개를 받으려고 하면 한참 멈췄음."""
    import drivepull.disk as D
    asked = []
    real = D.drive_key
    monkeypatch.setattr(D, "drive_key", lambda p: (asked.append(p), real(p))[1])
    ts = [Task(name=f"{i}", dest=str(tmp_path / f"{i}"), size=1, source={"id": str(i)}) for i in range(500)]
    assert D.shortage(ts, (), lambda t: False) == [] and len(asked) == 1
