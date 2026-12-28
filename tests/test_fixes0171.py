"""0.17.1: 두 번째 디버깅에서 찾은 문제들 (NAS 가 자주 끊길 때, 앱 종료, 손상된 zip, 로그인)."""
import errno
import io
import os
import struct
import subprocess
import sys
import textwrap
import threading
import time
import zipfile

import pytest

import drivepull.engine as E
from drivepull.engine import DownloadManager, SegmentedDownload, StorageError, Task, storage_error
from tests.test_engine import DATA, SIZE, FakeSource, Handler
from tests.test_engine import server  # noqa: F401
from tests.test_fixes017 import S, Src, task, wait
from tests.test_storage_drop import Nas

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def reset():
    yield
    Handler.delay = 0.0
    Handler.fail_every = 0


def _win(code, num=errno.ENOENT):
    e = OSError(num, "x")
    e.winerror = code
    return e


# ---------------------------------------------------------------- NAS 끊김을 알아보기
def test_windows_reports_a_lost_nas_as_invalid_argument():
    """Windows 는 NAS 가 끊긴 순간의 쓰기를 '잘못된 인수'(22)나 '권한 없음'(13)으로 알려준다. 고칠 수 없는 오류로 보고
    자동으로 이어받지 않고 멈췄음."""
    for num in (errno.EINVAL, errno.EACCES, errno.EBADF, errno.EIO):
        got = storage_error(OSError(num, "x"), opened=True)
        assert isinstance(got, StorageError), num
    assert isinstance(storage_error(OSError(errno.EINVAL, "x")), StorageError)           # 파일을 열 때도
    for e in (OSError(errno.EACCES, "x"), _win(5), _win(123)):
        assert not isinstance(storage_error(e), StorageError), e                          # 정말 권한·이름 문제
    assert not isinstance(storage_error(OSError(errno.ENOSPC, "x"), opened=True), StorageError)


def test_lost_nas_resumes_by_itself_whatever_the_error(server, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(E, "NET_WAITS", (0.3,))
    monkeypatch.setattr(E, "REWIND", 1 << 20)
    Handler.delay = 0.05
    nas = Nas(monkeypatch, tmp_path / "out", lambda: OSError(errno.EINVAL, "Invalid argument"))
    m = DownloadManager(S(), lambda t: Src(server), None)
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.done_bytes > 5 << 20)
    nas.down = True
    assert wait(lambda: t.status == "offline"), (t.status, t.error)
    nas.down = False
    Handler.delay = 0
    assert wait(lambda: t.status == "done") and t.verified
    m.shutdown()


def test_endless_vague_error_ends_as_an_error(server, tmp_path, monkeypatch):  # noqa: F811
    """저장 위치는 멀쩡한데 같은 오류가 계속되면 끝없이 기다리지 않고 알려준다."""
    monkeypatch.setattr(E, "NET_WAITS", (0.05,))
    m = DownloadManager(S(), lambda t: Src(server), None)

    def bad(self, *a, **k):
        raise storage_error(OSError(errno.EINVAL, "Invalid argument"))
    monkeypatch.setattr(SegmentedDownload, "_load_state", bad)
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.status == "error") and t.error.startswith("저장 위치에 쓸 수 없습니다")
    assert t.net_hits == 4
    m.shutdown()


@pytest.mark.parametrize("code, gone", [(None, True), (2, True), (3, False), (53, False), (67, False)])
def test_missing_file_is_told_apart_from_missing_nas(tmp_path, monkeypatch, code, gone):
    """받던 기록을 읽는 순간 NAS 가 끊기면 Windows 는 '파일 없음'이라고 한다. 정말 없는 줄 알고 처음부터 다시 받으면 안 된다."""
    t = task(tmp_path)
    os.makedirs(tmp_path / "out")

    def stat(p, *a, **k):
        e = FileNotFoundError(errno.ENOENT, "x")
        if code:
            e.winerror = code
        raise e
    monkeypatch.setattr(E.os, "stat", stat)
    dl = SegmentedDownload(t, None, 1, threading.Event())
    if gone:
        assert dl._load_state(SIZE) is False
    else:
        with pytest.raises(StorageError):
            dl._load_state(SIZE)


def test_never_overwrites_a_file_that_was_not_visible(server, tmp_path, monkeypatch):  # noqa: F811
    """NAS 가 끊긴 순간에 '같은 이름이 있는지' 물어보면 없다고 나온다. 그것만 믿고 이름을 바꿔서 원래 있던 파일을 덮어썼음."""
    (tmp_path / "out").mkdir()
    mine = tmp_path / "out" / "a.mov"
    mine.write_bytes(b"my own file")
    real, lies = E.unique_path, [2]

    def unique(p):
        if lies[0]:
            lies[0] -= 1
            return p                                          # 끊긴 순간: 없는 것처럼 보임
        return real(p)
    monkeypatch.setattr(E, "unique_path", unique)
    t = task(tmp_path)
    assert SegmentedDownload(t, FakeSource(server), 4, threading.Event()).run() is True
    assert mine.read_bytes() == b"my own file"
    assert t.dest.endswith("a (1).mov") and open(t.dest, "rb").read() == DATA


def test_move_from_pc_never_overwrites(server, tmp_path, monkeypatch):  # noqa: F811
    (tmp_path / "out").mkdir()
    mine = tmp_path / "out" / "a.mov"
    real, first = E.unique_path, [1]

    def unique(p):
        got = real(p)
        if first:
            first.clear()
            mine.write_bytes(b"my own file")                  # 옮기는 동안 같은 이름이 생김
        return got
    monkeypatch.setattr(E, "unique_path", unique)
    t = task(tmp_path, stage=str(tmp_path / "stage"))
    assert SegmentedDownload(t, FakeSource(server), 4, threading.Event()).run() is True
    assert mine.read_bytes() == b"my own file" and open(t.dest, "rb").read() == DATA
    assert sorted(os.listdir(tmp_path / "out")) == ["a (1).mov", "a.mov"] and os.listdir(tmp_path / "stage") == []


def test_small_files_reach_the_disk_before_done(server, tmp_path, monkeypatch):  # noqa: F811
    """작은 파일도 디스크에 적힌 걸 확인한 뒤에 '완료'로 (정전 때 빈 파일이 '받음'으로 남지 않게)."""
    synced = []
    real = os.fsync
    monkeypatch.setattr(E.os, "fsync", lambda fd: synced.append(os.fstat(fd).st_size) or real(fd))
    monkeypatch.setattr(E, "SMALL_FILE", 64 << 20)
    dl = SegmentedDownload(task(tmp_path), FakeSource(server), 4, threading.Event(), small=True)
    assert dl.run() is True and SIZE in synced


# ---------------------------------------------------------------- 앱 종료
def test_process_ends_right_after_closing(tmp_path):
    """창을 닫아도 응답을 기다리는 작업 때문에 프로세스가 1분 가까이 남아서, 그동안 업데이트 설치가 파일을 바꾸지 못했음."""
    code = textwrap.dedent("""
        import sys, threading, time
        from concurrent.futures import ThreadPoolExecutor
        import drivepull.app as A
        def main():
            pool = ThreadPoolExecutor(2)
            threading.Thread(target=lambda: pool.submit(time.sleep, 30), daemon=True).start()
            time.sleep(0.5)
            print("closed", flush=True)
            return int(sys.argv[1])
        A.main = main
        A.run()
    """)
    for want in (0, 4):
        began = time.monotonic()
        r = subprocess.run([sys.executable, "-c", code, str(want)], cwd=ROOT, capture_output=True, text=True, timeout=60,
                           env={**os.environ, "XDG_CONFIG_HOME": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"})
        assert r.returncode == want and "closed" in r.stdout, r.stderr
        assert time.monotonic() - began < 20


# ---------------------------------------------------------------- zip
def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for n, d in files:
            z.writestr(n, d)


def test_zip_with_a_damaged_list_is_kept(tmp_path):
    """zip 의 목록이 상해서 일부 파일이 안 보이면, 보이는 것만 풀고 zip 을 지워서 나머지를 잃을 수 있었음."""
    from drivepull import unzip
    p = tmp_path / "a.zip"
    _zip(p, [("a.txt", b"1"), ("b.txt", b"2"), ("c.txt", b"3")])
    raw = bytearray(p.read_bytes())
    i = raw.rfind(b"PK\x05\x06")
    start = struct.unpack("<I", raw[i + 16:i + 20])[0]
    third = raw.rfind(b"PK\x01\x02")
    raw[third:i] = b""                                        # 목록의 마지막 줄이 없어짐 (적힌 개수는 3 그대로)
    j = raw.rfind(b"PK\x05\x06")
    raw[j + 12:j + 16] = struct.pack("<I", third - start)
    p.write_bytes(raw)
    res = unzip.extract(str(p))
    assert res.files == 2 and not res.whole

    class U(S):
        unzip = True
        unzip_delete = True
    m = DownloadManager(U(), lambda t: None, None)
    t = Task(name="a.zip", dest=str(p), source={"id": "z"}, size=p.stat().st_size, status="done")
    m._unzip(t, threading.Event(), E._Job(t))
    assert p.exists() and not t.zip_removed and "남겨둠" in t.note
    m.shutdown()


def test_file_and_folder_with_the_same_name(tmp_path):
    from drivepull import unzip
    p = tmp_path / "a.zip"
    _zip(p, [("DAY1", b"file"), ("DAY1/a.txt", b"inside"), ("day1/b.txt", b"inside2")])
    res = unzip.extract(str(p))
    got = {os.path.relpath(os.path.join(r, f), res.path): open(os.path.join(r, f), "rb").read()
           for r, _, fs in os.walk(res.path) for f in fs}
    assert sorted(got.values()) == [b"file", b"inside", b"inside2"] and got["DAY1 (1)"] == b"file" and res.whole


@pytest.mark.parametrize("method", [zipfile.ZIP_LZMA, zipfile.ZIP_BZIP2, zipfile.ZIP_DEFLATED])
def test_damaged_data_is_explained_the_same_way(tmp_path, method):
    from drivepull import unzip
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", method) as z:
        z.writestr("a.bin", os.urandom(1000) * 20)
    raw = bytearray(b.getvalue())
    for k in range(60, 90):
        raw[k] ^= 0xFF
    p = tmp_path / "a.zip"
    p.write_bytes(raw)
    with pytest.raises(unzip.UnzipError, match="손상"):
        unzip.extract(str(p))
    assert os.listdir(tmp_path) == ["a.zip"]


# ---------------------------------------------------------------- 로그인
def test_login_errors_are_readable():
    from google_auth_oauthlib.flow import WSGITimeoutError

    from drivepull.auth import login_message
    assert "시간이 초과" in login_message(WSGITimeoutError("Timed out"))
    assert "취소" in login_message(Exception("(access_denied) Access denied"))
    assert "모두 체크" in login_message(Warning('Scope has changed from "a b" to "a".'))
    assert login_message(ValueError("이상함")) == "이상함"


def test_login_can_be_opened_again_after_closing_the_browser(win, monkeypatch):
    """브라우저 창을 닫아 버리면 5분 동안 로그인 버튼이 잠겨 있었음."""
    from PySide6.QtWidgets import QApplication
    said = []
    monkeypatch.setattr(win, "_toast", lambda text, error=False: said.append(text))
    gates = [threading.Event(), threading.Event()]
    n = []

    def login():
        i = len(n)
        n.append(i)
        gates[i].wait(10)
        if i == 0:
            raise RuntimeError("시간 초과")
        win.svc.auth.creds = object()
        win.svc.auth.email = "me@example.com"
    monkeypatch.setattr(win.svc.auth, "login", login)
    monkeypatch.setattr(win.svc.auth, "has_client", lambda: True)

    def spin(cond):
        end = time.time() + 10
        while time.time() < end and not cond():
            QApplication.processEvents()
            time.sleep(0.01)
        assert cond()
    win.account_btn.click()
    spin(lambda: len(n) == 1)
    assert win.account_btn.isEnabled()
    win.account_btn.click()
    spin(lambda: len(n) == 2)
    gates[1].set()                                            # 다시 연 창에서 로그인
    spin(lambda: said)
    assert "me@example.com" in said[0] and win.account_btn.text().strip().startswith("me@")
    gates[0].set()                                            # 닫은 창은 나중에 시간 초과: 알리지 않음
    spin(lambda: win._logins == 0)
    assert len(said) == 1 and win.account_btn.text().strip().startswith("me@")
    win.svc.auth.creds = None


def test_right_click_menus_do_not_pile_up(win):
    from PySide6.QtCore import QEvent, QPoint, QTimer
    from PySide6.QtWidgets import QApplication, QMenu
    t = Task(name="a.mov", dest="/x/a.mov", size=1000, source={"id": "a"}, status="paused")
    win.svc.manager.tasks.append(t)
    win._refresh_downloads()
    win.dl.setCurrentItem(win.dl.topLevelItem(0))

    def count():
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        return len(win.findChildren(QMenu))
    before = count()
    for _ in range(5):
        QTimer.singleShot(20, lambda: [x.close() for x in QApplication.topLevelWidgets() if isinstance(x, QMenu)])
        win._dl_menu(QPoint(5, 5))
    assert count() == before


def test_dates_are_shown_in_local_time():
    from drivepull.ui.grid import fmt_when
    year = time.localtime().tm_year
    assert fmt_when(f"{year}-03-04") == "03-04" and fmt_when("2020-03-04") == "2020-03-04"
    ts = time.mktime((2020, 3, 4, 5, 6, 0, 0, 0, -1))
    iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))
    assert fmt_when(iso, full=True) == "2020-03-04 05:06" and fmt_when("이상함") == "" and fmt_when("") == ""


# ---------------------------------------------------------------- 파일 이름
ODD = ["①01_촬영.mov", "A002.mov", "②10.mov", "②9.mov", "A10.mov", "m²3.mov", "٣1.mov", "½2.mov"]


def test_names_with_circled_numbers_do_not_crash_the_app(win):
    """'①01_촬영.mov' 처럼 ① 옆에 숫자가 붙은 이름이 목록에 있으면 정렬하다가 앱이 꺼졌음."""
    from PySide6.QtCore import Qt

    from drivepull.drive import DriveItem, DriveLink
    from drivepull.ui.widgets import natural_key
    assert sorted(["②10", "②9", "A10", "a2"], key=natural_key) == ["a2", "A10", "②9", "②10"]
    for a in ODD:
        for b in ODD:
            assert isinstance(natural_key(a) < natural_key(b), bool)
    root = DriveItem("r", "촬영", is_folder=True, children=[DriveItem(str(i), n, size=10) for i, n in enumerate(ODD)])
    win._on_listed(root, "", win._req, [DriveLink("folder", "r")])
    top = win.tree.topLevelItem(0)
    rows = lambda: [top.child(i).text(0) for i in range(top.childCount())]  # noqa: E731
    assert sorted(rows()) == sorted(ODD) and rows().index("②9.mov") < rows().index("②10.mov")
    for col in range(6):
        win.tree.sortItems(col, Qt.DescendingOrder)
        assert sorted(rows()) == sorted(ODD)
    win.svc.manager.tasks.extend(Task(name=n, dest="/x/" + n, size=5, source={"id": n}, status="paused") for n in ODD)
    win._refresh_downloads()
    for col in range(6):
        win.dl.sortItems(col, Qt.AscendingOrder)
    assert win.dl.topLevelItemCount() == len(ODD)


def test_half_an_emoji_in_a_name_does_not_stop_saving(tmp_path):
    from drivepull.drive import safe_name
    from drivepull.store import load_json, save_json
    assert safe_name("a\ud83c.mov") == "a_.mov" and safe_name("🎬.mov") == "🎬.mov"
    p = tmp_path / "queue.json"
    assert save_json(p, ["a\ud83c.mov", "b.mov"]) and load_json(p, [])[1] == "b.mov"


def test_reserved_and_long_names():
    from drivepull.drive import cut_name, safe_name
    for bad in ("con.mov", "CON .txt", "com1", "COM¹.txt", "conout$"):
        assert safe_name(bad).startswith("_"), bad
    assert safe_name("CONTACT.mov") == "CONTACT.mov"
    long = safe_name("🎬" * 200 + ".mov")
    assert len(long.encode("utf-16-le")) // 2 <= 200 and long.endswith("🎬.mov")      # Windows 는 이모지를 두 글자로 셈
    nas = cut_name("가" * 150 + ".mov", 225)
    assert len(nas.encode()) <= 225 and nas.endswith("가.mov")
    assert cut_name("짧은 이름.mov", 225) == "짧은 이름.mov"


def test_long_names_fit_on_a_nas(monkeypatch, tmp_path):
    """리눅스로 된 NAS 는 이름이 255바이트(한글 85자)까지라서 긴 한글 이름을 만들지 못한다."""
    import drivepull.service as SV
    from drivepull.config import Settings
    from drivepull.drive import DriveItem
    svc = SV.Service(Settings())
    svc.manager.hold = True
    it = DriveItem("a", "가" * 120 + ".mov", size=1)
    here = svc.plan([(it, "나" * 120)], str(tmp_path), True, False)[0]
    assert os.path.basename(here.dest) == it.name
    monkeypatch.setattr(SV, "name_limit", lambda p: 225)
    t = svc.plan([(it, "나" * 120)], str(tmp_path), True, False)[0]
    folder, name = t.dest.split(os.sep)[-2:]
    assert len(folder.encode()) <= 225 and len((os.path.basename(t.state_path)).encode()) <= 255
    assert name.endswith("가.mov") and t.name == it.name
    svc.shutdown()


def test_file_and_folder_with_one_name_in_drive(tmp_path):
    """드라이브에서는 폴더와 파일 이름이 같아도 되지만 PC 에서는 안 된다: 파일에 번호를 붙임."""
    from drivepull.config import Settings
    from drivepull.drive import DriveItem
    from drivepull.service import Service
    svc = Service(Settings())
    svc.manager.hold = True
    got = svc.plan([(DriveItem("1", "DAY1", size=1), ""), (DriveItem("2", "a.mov", size=1), "day1")],
                   str(tmp_path), True, False)
    assert [os.path.relpath(t.dest, tmp_path) for t in got] == ["DAY1 (1)", os.path.join("day1", "a.mov")]
    flat = svc.plan([(DriveItem("1", "DAY1", size=1), ""), (DriveItem("2", "a.mov", size=1), "day1")],
                    str(tmp_path), False, False)
    assert [os.path.relpath(t.dest, tmp_path) for t in flat] == ["DAY1", "a.mov"]
    svc.shutdown()


# ---------------------------------------------------------------- 업데이트, 감시
def test_failed_update_copy_leaves_nothing(tmp_path, monkeypatch):
    import shutil

    from drivepull import updater
    exe, new = tmp_path / "app.exe", tmp_path / "new.bin"
    exe.write_bytes(b"old")
    new.write_bytes(b"new")

    def full(src, dst):
        with open(dst, "wb") as f:
            f.write(b"n")
        raise OSError(errno.ENOSPC, "x")
    monkeypatch.setattr(shutil, "copyfile", full)
    with pytest.raises(OSError):
        updater.swap(str(exe), str(new))
    assert exe.read_bytes() == b"old" and sorted(os.listdir(tmp_path)) == ["app.exe", "new.bin"]


def test_watch_keeps_checking_when_the_clock_goes_back(tmp_path):
    from drivepull.drive import DriveItem, DriveLink
    from drivepull.watch import Watcher

    class H:
        def state(self, it):
            return ""

    class M:
        def snapshot(self):
            return []
    calls = []

    def lister(link):
        calls.append(link)
        return DriveItem("r", "n", is_folder=True)
    s = type("S", (), {"watch_minutes": 10})()
    w = Watcher(s, tmp_path / "w.json", lister, lambda *a: 0, H(), M())
    x = w.add("n", [DriveLink("folder", "r")], str(tmp_path), True, False, DriveItem("r", "n", is_folder=True), False)
    x.last_check = time.time() + 86400 * 30          # 시계가 한 달 뒤로 맞춰져 있을 때 확인했음
    w.start()
    assert wait(lambda: calls)
    w.stop()


# ---------------------------------------------------------------- 디스크 공간
def test_files_that_fit_are_downloaded_when_space_is_short(tmp_path, monkeypatch):
    """'그대로 받으면 공간이 되는 파일까지만 받아요'라고 해놓고, 같이 시작한 파일들이 서로의 자리까지 합쳐서 전부 실패했음."""
    import drivepull.disk as D
    size = 4 << 20
    room = 10 << 20                      # 세 개까지는 안 되고 두 개는 됨
    out = tmp_path / "out"
    out.mkdir()

    class Resp:
        status_code = 206

        def __init__(self, a, b):
            self.n = b - a + 1
            self.headers = {"Content-Range": f"bytes {a}-{b}/{size}"}

        def iter_content(self, k):
            while self.n > 0:
                c = min(k, self.n)
                self.n -= c
                time.sleep(0.01)
                yield b"a" * c

        def close(self):
            pass

    class Slow:
        def open(self, sess, a, b):
            return Resp(a or 0, size - 1 if b is None else b)

    def free(p):
        while True:         # 재는 사이에 이름이 바뀐 파일을 빠뜨리면 빈 공간이 실제보다 커 보임
            names = sorted(os.listdir(out))
            used = sum(D.allocated(str(out / n)) for n in names)
            if names == sorted(os.listdir(out)):
                return room - used

    class Many(S):
        concurrent_files = 4
        verify_md5 = False
    monkeypatch.setattr(D, "free_bytes", free)
    m = DownloadManager(Many(), lambda t: Slow(), None)
    ts = [Task(name=f"{i}.mov", dest=str(out / f"{i}.mov"), size=size, source={"id": str(i)}) for i in range(4)]
    m.add(ts)
    assert wait(lambda: all(t.status in ("done", "error") for t in ts))
    assert sum(t.status == "done" for t in ts) == 2, [(t.status, t.error) for t in ts]
    assert all("공간 부족" in t.error for t in ts if t.status == "error")
    assert not m._space
    m.shutdown()


# ---------------------------------------------------------------- 상한 기록
def test_damaged_records_do_not_keep_the_app_from_starting(tmp_path):
    """목록·기록·감시 파일에 엉뚱한 값이 하나라도 있으면 그 줄을 그리다가 창이 뜨지 않았음. 멀쩡한 줄은 그대로 살린다."""
    import json

    from drivepull.store import History
    from drivepull.watch import Watcher
    ok = Task(name="a.mov", dest="/x/a.mov", source={"id": "a"}, size=5, status="paused").to_dict()
    rows = [ok, {**ok, "uid": [1], "size": "큼", "note": None, "status": "이상함"}, {**ok, "source": {"id": ["x"]}},
            {**ok, "dest": None}, None, 3, {**ok, "uid": "b", "retry_at": float("inf"), "done_bytes": True}]
    q = tmp_path / "queue.json"
    q.write_text(json.dumps(rows))
    m = DownloadManager(S(), lambda t: None, str(q))
    m.load_queue() if not m.tasks else None
    assert [t.name for t in m.tasks] == ["a.mov"] * 3 and m.tasks[0].uid == ok["uid"]
    odd = m.tasks[1]
    assert isinstance(odd.uid, str) and odd.size is None and odd.note == "" and odd.status == "paused"
    assert m.tasks[2].retry_at == 0 and m.tasks[2].done_bytes == 0
    m.shutdown()
    for text in ("null", "3", "{}", "[", ""):
        q.write_text(text)
        m = DownloadManager(S(), lambda t: None, str(q))
        m.load_queue()
        assert m.tasks == []
        m.shutdown()

    h = tmp_path / "history.json"
    good = {"name": "a", "path": "/x/a", "size": 5, "at": 1700000000, "md5": "", "mod": ""}
    h.write_text(json.dumps({"a": good, "b": {**good, "size": []}, "c": {**good, "at": "어제"}, "d": None}))
    assert [k for k, _ in History(h).items()] == ["a"]

    w = tmp_path / "watch.json"
    good = {"name": "n", "links": [["folder", "id", ""]], "save_dir": "/x", "last_check": 1.0}
    w.write_text(json.dumps([good, {**good, "save_dir": []}, {**good, "links": [3]}, {**good, "last_check": "x"}, 5]))
    got = Watcher(None, w, None, None, None, None).watches
    assert len(got) == 2 and got[1].last_check == 0.0
