"""0.18.0 디버깅에서 찾은 문제."""
import os
import threading
import time

import pytest

import drivepull.engine as E
from drivepull.engine import DownloadManager, Task
from tests.test_engine import DATA, SIZE, Handler
from tests.test_engine import server  # noqa: F401
from tests.test_fixes017 import S, Src, task, wait


@pytest.fixture(autouse=True)
def reset():
    yield
    Handler.delay = 0.0
    Handler.fail_every = 0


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


# ---------------------------------------------------------------- exFAT 같은 드라이브, 외장 디스크
@pytest.fixture()
def exfat(monkeypatch):
    """빈 자리를 건너뛰어 쓸 수 없는 드라이브: 파일 끝보다 멀리 쓰면 그 사이를 0 으로 채우느라 멈춘다."""
    monkeypatch.setattr(E, "BLOCK", 2 << 20)
    monkeypatch.setattr(E, "preallocate", lambda p, size: open(p, "wb").close())


def _far_writes(monkeypatch):
    """파일 끝에서 얼마나 멀리 건너뛰어 썼는지 (0 으로 채워야 하는 양)."""
    jumps = []
    real = E.write_all

    def write(fh, data):
        jumps.append(max(0, fh.tell() - os.fstat(fh.fileno()).st_size))
        real(fh, data)
    monkeypatch.setattr(E, "write_all", write)
    return jumps


def test_exfat_is_written_from_the_front(server, tmp_path, monkeypatch, exfat):  # noqa: F811
    """exFAT 외장 SSD 에 큰 파일을 받으면, 여러 연결이 파일 뒤쪽에 먼저 쓰면서 앞을 0 으로 채우느라 몇 분씩 멈췄음."""
    jumps = _far_writes(monkeypatch)
    t = task(tmp_path)
    dl = E.SegmentedDownload(t, Src(server), 4, threading.Event())
    assert dl.run() is True and dl.blocks
    assert open(t.dest, "rb").read() == DATA
    assert max(jumps) <= 4 * E.BLOCK                  # 연결 수만큼의 조각 안에서만 앞서감


def test_exfat_download_resumes(server, tmp_path, monkeypatch, exfat):  # noqa: F811
    Handler.delay = 0.02
    stop = threading.Event()
    t = task(tmp_path)
    dl = E.SegmentedDownload(t, Src(server), 4, stop)
    got = []
    th = threading.Thread(target=lambda: got.append(dl.run()))
    th.start()
    assert wait(lambda: dl.done_bytes() > SIZE // 3)
    stop.set()
    th.join(15)
    assert got == [False] and 0 < os.path.getsize(t.part_path) <= SIZE
    Handler.delay = 0
    # 마지막에 받은 일부가 디스크에 적히지 못한 채 뽑힌 것처럼 파일을 줄임
    have = os.path.getsize(t.part_path)
    os.truncate(t.part_path, have - 700_000)
    again = E.SegmentedDownload(t, Src(server), 4, threading.Event())
    assert again.run() is True and again.blocks
    assert open(t.dest, "rb").read() == DATA and again.counter < SIZE      # 처음부터 다시 받지 않음


def test_exfat_drive_lost_and_back(server, tmp_path, monkeypatch, exfat):  # noqa: F811
    from tests.test_storage_drop import Nas
    monkeypatch.setattr(E, "NET_WAITS", (0.3,))
    monkeypatch.setattr(E, "REWIND", 1 << 20)
    Handler.delay = 0.05
    nas = Nas(monkeypatch, tmp_path / "out", lambda: OSError(5, "I/O error"))
    m = DownloadManager(S(), lambda t: Src(server), None)
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.done_bytes > 5 << 20)
    nas.down = True
    assert wait(lambda: t.status == "offline"), (t.status, t.error)
    nas.down = False
    Handler.delay = 0
    assert wait(lambda: t.status == "done") and t.verified and open(t.dest, "rb").read() == DATA
    m.shutdown()


def test_wrong_size_on_disk_is_never_done(server, tmp_path, monkeypatch):  # noqa: F811
    """받은 양은 맞는데 디스크의 파일이 짧으면(적히지 못한 부분) 완료로 치지 않고 다시 받는다."""
    t = task(tmp_path, md5=None)
    dl = E.SegmentedDownload(t, Src(server), 4, threading.Event())
    real = dl._finish

    def finish(*a, **k):
        os.truncate(t.part_path, SIZE - 5000)
        return real(*a, **k)
    monkeypatch.setattr(dl, "_finish", finish)
    with pytest.raises(E.Corrupt):
        dl.run()
    assert not os.path.exists(t.dest) and not os.path.exists(t.part_path)


def test_external_disk_is_recorded_only_after_it_is_written(server, tmp_path, monkeypatch):  # noqa: F811
    """외장 디스크도 NAS 처럼, 디스크에 적힌 걸 확인한 곳까지만 받은 것으로 기록한다 (뽑혔다가 이어받을 때 구멍이 나지 않게)."""
    import drivepull.disk as D
    monkeypatch.setattr(D, "is_external", lambda p: True)
    monkeypatch.setattr(E, "SYNC_INTERVAL", 0.2)
    Handler.delay = 0.02
    dl = E.SegmentedDownload(task(tmp_path), Src(server), 4, threading.Event())
    assert dl.sync and not dl.remote and dl.run() is True and dl.syncs >= 1


def test_stuck_storage_is_noticed(server, tmp_path, monkeypatch):  # noqa: F811
    """저장이 끝나지 않고 붙잡혀 있으면(꺼진 NAS) 속도 0 으로만 보이지 않고 이유를 알려준다."""
    monkeypatch.setattr(E, "STUCK", 0.5)
    gate = threading.Event()
    real = E.write_all
    monkeypatch.setattr(E, "write_all", lambda fh, d: (gate.wait(20), real(fh, d))[1])
    m = DownloadManager(S(), lambda t: Src(server), None)
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.disk_stuck, 10)
    gate.set()
    assert wait(lambda: t.status == "done") and not t.disk_stuck and open(t.dest, "rb").read() == DATA
    m.shutdown()


def test_stuck_storage_is_shown(win):
    t = Task(name="a.mov", dest="/x/a.mov", size=1000, source={"id": "a"}, status="downloading", disk_stuck=True)
    win.svc.manager.tasks.append(t)
    win._refresh_downloads()
    row = win.dl.topLevelItem(0)
    assert row.text(5) == "저장 위치 응답 없음" and "연결을 확인" in row.toolTip(5)
    t.disk_stuck = False
    win._refresh_downloads()
    assert "응답 없음" not in row.text(5)


def test_side_panel_has_no_square_behind_it(win):
    """왼쪽 둥근 판 뒤로 네모난 바탕과 세로줄이 비쳐 보였음."""
    from drivepull.ui import style
    side = next(w for w in win.findChildren(object, "side"))
    im = win.centralWidget().grab().toImage()
    k = im.devicePixelRatio()
    right, top = side.geometry().right(), side.geometry().top()
    assert im.pixelColor(int(right * k), int((top + 1) * k)).name() == style.CANVAS


def test_window_fits_a_small_screen():
    """화면이 작은 노트북에서 창의 오른쪽(불러오기, 다운로드 단추)이 화면 밖으로 나갔음."""
    from PySide6.QtCore import QSize

    from drivepull.ui.main_window import fit_window
    assert fit_window(1240, 800, QSize(1920, 1040)) == (1240, 800)
    assert fit_window(1240, 800, QSize(1024, 640)) == (1024, 640) and fit_window(1200, 660, QSize(1024, 640)) == (1024, 640)
    assert fit_window(1240, 800, QSize(800, 480)) == (960, 560)
