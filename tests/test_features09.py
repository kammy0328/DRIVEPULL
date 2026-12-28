"""0.9.0: 디스크 공간, 받은 기록, 링크 감시, 임시 사본 정리, 새 버전 확인, 중복 실행 방지."""
import os
import subprocess
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import drivepull.disk as D  # noqa: E402
import drivepull.service as SV  # noqa: E402
from drivepull import updater  # noqa: E402
from drivepull.config import Settings  # noqa: E402
from drivepull.drive import DriveItem, DriveLink, walk_with_paths  # noqa: E402
from drivepull.engine import DownloadManager, Task  # noqa: E402
from drivepull.store import History, same_file, signature  # noqa: E402

GB = 1 << 30


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    for n in ("QUEUE_PATH", "HISTORY_PATH", "COPIES_PATH", "WATCH_PATH"):
        monkeypatch.setattr(SV, n, tmp_path / f"{n}.json")
    monkeypatch.setattr(DownloadManager, "_start", lambda self, t, small=False: None)   # 네트워크 없이
    s = SV.Service(Settings())
    yield s
    s.shutdown()


def file(i, name=None, **k):
    return DriveItem(id=f"id{i}", name=name or f"A001_C{i:03d}.mov", size=k.pop("size", 1000 + i), **k)


# ---- 디스크
def test_shortage_counts_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "free_bytes", lambda p: 50 * GB)
    new = [Task(name="a", dest=str(tmp_path / "a"), source={}, size=30 * GB)]
    pend = [Task(name="b", dest=str(tmp_path / "b"), source={}, size=30 * GB)]
    assert D.shortage(new) == []
    (_, need, free), = D.shortage(new, pend)
    assert need == 60 * GB and free == 50 * GB


def test_need_excludes_already_received(tmp_path):
    t = Task(name="a", dest=str(tmp_path / "a.mov"), source={}, size=10 << 20)
    with open(t.part_path, "wb") as f:
        f.write(os.urandom(4 << 20))
        f.flush()
        os.fsync(f.fileno())
    assert abs(D.need_bytes(t) - (6 << 20)) < (1 << 20)


def test_engine_refuses_before_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "free_bytes", lambda p: 1000)

    class Src:
        def open(self, *a):
            raise AssertionError("공간이 없으면 요청하지 않아야 함")

    class S:
        concurrent_files = 1
        connections_per_file = 2
        verify_md5 = False
        quota_copy_fallback = False

    m = DownloadManager(S(), lambda t: Src(), None)
    t = Task(name="a", dest=str(tmp_path / "a.mov"), source={"id": "a"}, size=5 << 20)
    m.add([t])
    end = time.time() + 10
    while t.status != "error" and time.time() < end:
        time.sleep(0.05)
    m.shutdown()
    assert t.status == "error" and "디스크 공간 부족" in t.error
    assert not os.path.exists(t.part_path)


# ---- 받은 기록
def test_history_states(tmp_path):
    h = History(tmp_path / "h.json")
    it = file(1, md5="aa")
    assert h.state(it) == ""
    h.record(Task(name=it.name, dest="x", source={"id": it.id}, size=it.size, md5="AA"))
    assert h.state(it) == "received"
    it.md5 = "bb"
    assert h.state(it) == "changed"
    it.md5 = None                      # 공개 링크 모드: 크기만으로 비교
    assert h.state(it) == "received"
    it.size = None
    assert h.state(it) == "received"
    h.save()
    assert History(tmp_path / "h.json").state(file(1, md5="bb")) == "changed"


def test_same_file_google_docs():
    a, b = signature(None, None, "2026-01-01"), signature(None, None, "2026-01-02")
    assert not same_file(a, b) and same_file(a, a)


def test_changed_file_is_not_skipped(svc, tmp_path):
    """크기가 같은데 내용이 바뀐 파일은 '이미 있음'으로 건너뛰면 안 됨."""
    it = file(1, md5="aa", size=4)
    (tmp_path / it.name).write_bytes(b"1234")
    svc.history.record(Task(name=it.name, dest="x", source={"id": it.id}, size=4, md5="aa"))
    it.md5 = "bb"
    t, = svc.plan([(it, "")], str(tmp_path))
    svc.start([t])
    assert t.source["force"] and t.status == "queued"


def test_same_name_twice_in_folder(svc, tmp_path):
    a, b = svc.plan([(file(1, "x.mov"), "f"), (file(2, "x.mov"), "f")], str(tmp_path))
    assert os.path.basename(a.dest) == "x.mov" and os.path.basename(b.dest) == "x (1).mov"


# ---- 링크 감시
def _root(*files):
    sub = DriveItem(id="s", name="DAY 1", is_folder=True, children=list(files))
    return DriveItem(id="root", name="촬영본", is_folder=True, children=[sub])


def test_watch_downloads_only_new(svc, tmp_path):
    state = {"root": _root(file(1), file(2))}
    svc.watcher.lister = lambda lk: state["root"]
    seen = []
    svc.watcher.on_new = lambda w, names: seen.append(names)
    w = svc.watcher.add("촬영본", [DriveLink("folder", "root")], str(tmp_path), True, True, state["root"], False)
    assert svc.watcher.check(w) == 0                       # 등록할 때 있던 파일은 안 받음
    state["root"] = _root(file(1), file(2), file(3))
    assert svc.watcher.check(w) == 1
    t, = svc.manager.snapshot()
    assert t.dest == os.path.join(str(tmp_path), "촬영본", "DAY_1", "A001_C003.mov")
    assert seen == [["A001_C003.mov"]]
    svc.manager.tasks.clear()
    assert svc.watcher.check(w) == 0                       # 한 번 받은 건 다시 안 받음
    state["root"] = _root(file(1, size=9), file(2), file(3))
    assert svc.watcher.check(w) == 1                       # 내용이 바뀐 파일은 다시 받음
    svc.manager.tasks.clear()
    svc.history.record(Task(name="x", dest="x", source={"id": "id4"}, size=1004))
    state["root"] = _root(file(1, size=9), file(2), file(3), file(4), file(5, blocked=True))
    assert svc.watcher.check(w) == 0                       # 직접 받은 파일·막힌 파일은 제외


def test_watch_error_keeps_state_and_persists(svc, tmp_path):
    w = svc.watcher.add("a", [DriveLink("folder", "root")], str(tmp_path), True, True, _root(file(1)), False)

    def boom(lk):
        raise RuntimeError("연결 실패")
    svc.watcher.lister = boom
    assert svc.watcher.check(w) == 0 and w.last_error == "연결 실패" and w.known
    again = SV.Watcher(svc.settings, SV.WATCH_PATH, boom, None, svc.history, svc.manager)
    assert again.watches[0].known == w.known and again.find([DriveLink("folder", "root")])


def test_walk_with_paths_virtual():
    r = DriveItem(id="v", name="링크 2개", is_folder=True, virtual=True, children=[_root(file(1)), file(2)])
    assert [rel for _, rel in walk_with_paths(r)] == [os.path.join("촬영본", "DAY 1"), ""]


# ---- 임시 사본
class FakeApi:
    usable = True

    def __init__(self):
        self.deleted, self.ok, self.old = [], True, []

    def copy(self, fid, rk, name):
        return {"id": "copy_" + fid}

    def delete(self, fid):
        self.deleted.append(fid)
        return self.ok

    def temp_copies(self):
        return self.old


@pytest.fixture()
def quota(svc, monkeypatch):
    api = FakeApi()
    monkeypatch.setattr(svc, "api", lambda: api)
    svc.auth.creds = object()
    svc.auth.email = "me@example.com"
    t = Task(name="big.mov", dest="big.mov", source={"mode": "public", "id": "orig", "rk": "k"}, size=10)
    svc.manager.tasks.append(t)
    svc._quota_fallback(t, None)
    assert t.source["id"] == "copy_orig" and svc.copies.ids("me@example.com") == ["copy_orig"]
    return api, t


@pytest.mark.parametrize("how", ["cancel", "remove", "discard"])
def test_copy_deleted_when_dropped(svc, quota, how):
    api, t = quota
    t.status = "paused"
    {"cancel": lambda: svc.manager.cancel([t.uid]), "remove": lambda: svc.manager.remove([t.uid]),
     "discard": svc.manager.discard_unfinished}[how]()
    svc.finish()
    assert api.deleted == ["copy_orig"] and svc.copies.data == {}
    assert t.source == {"mode": "public", "id": "orig", "rk": "k"}     # 다시 받으면 원본부터


def test_failed_delete_retried_next_time(svc, quota):
    api, t = quota
    t.status = "paused"
    assert svc.sweep_copies() == 0 and api.deleted == []               # 이어받는 중인 사본은 건드리지 않음
    api.ok = False
    svc.manager.cancel([t.uid])
    svc.finish()
    assert "copy_orig" in svc.copies.data
    api.ok = True
    api.old = [{"id": "old", "createdTime": "2026-01-01T00:00:00.000Z"},
               {"id": "fresh", "createdTime": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())}]
    assert svc.sweep_copies() == 2
    assert "fresh" not in api.deleted and svc.copies.data == {}


# ---- 새 버전
BASE = "https://github.com/kammy0328/DRIVEPULL/releases/download/v0.90.0/"


def release(**k):
    return {"tag_name": "v0.90.0", "body": "노트", "html_url": "https://github.com/x",
            "assets": [{"name": n, "browser_download_url": BASE + n, "digest": "sha256:" + "AB" * 32, "size": 5}
                       for n in ("DRIVEPULL.exe", "DRIVEPULL_Setup.exe")], **k}


def test_updater_pick(monkeypatch):
    if sys.platform == "darwin":         # 맥용 파일을 고르는 건 test_mac.py
        monkeypatch.setattr(updater, "asset_name", lambda inst: updater.SETUP if inst else updater.PORTABLE)
    assert updater.pick(release(), "0.9.0")["url"].endswith("/DRIVEPULL.exe")
    got = updater.pick(release(), "0.9.0", installed=True)
    assert got["url"].endswith("/DRIVEPULL_Setup.exe") and got["sha256"] == "ab" * 32
    assert updater.pick(release(), "0.90.0") is None and updater.pick(release(), "1.0") is None
    assert updater.pick(release(assets=[], html_url="https://evil.example/x"), "0.9.0") is None


class Resp:
    status_code = 200
    headers = {"Content-Length": "9"}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def raise_for_status(self):
        pass

    def iter_content(self, n):
        yield b"new "
        yield b"build"


def test_update_download_verifies(tmp_path, monkeypatch):
    import hashlib
    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: Resp())
    good = hashlib.sha256(b"new build").hexdigest()
    info = {"version": "0.90.0", "name": "DRIVEPULL.exe", "url": BASE, "size": 9, "sha256": good}
    prog = []
    p = updater.download(info, tmp_path / "u", prog.append)
    assert p.read_bytes() == b"new build" and prog[-1] == 1.0
    for bad in ({**info, "sha256": "0" * 64}, {**info, "sha256": ""}):     # 다르거나 검증값이 없으면 거부
        with pytest.raises(ValueError):
            updater.download(bad, tmp_path / "v")
    assert not list((tmp_path / "v").glob("*")) if (tmp_path / "v").exists() else True


def test_swap_and_rollback(tmp_path, monkeypatch):
    exe, new = tmp_path / "내 앱.exe", tmp_path / "new.bin"
    exe.write_bytes(b"old")
    new.write_bytes(b"new")
    updater.swap(str(exe), str(new))
    assert exe.read_bytes() == b"new" and (tmp_path / "내 앱.exe.old").read_bytes() == b"old"
    real = os.rename
    monkeypatch.setattr(os, "rename", lambda a, b: (_ for _ in ()).throw(OSError("x")) if str(a).endswith(".new")
                        else real(a, b))
    with pytest.raises(OSError):
        updater.swap(str(exe), str(new))
    assert exe.exists()                       # 실패해도 실행할 앱은 남아 있어야 함


# ---- 중복 실행
def test_second_instance_wakes_first(tmp_path):
    from PySide6.QtWidgets import QApplication

    from drivepull.single import SingleInstance
    app = QApplication.instance() or QApplication([])
    one = SingleInstance(tmp_path)
    assert one.acquire()
    hits = []
    one.activated.connect(lambda: hits.append(1))
    code = ("import sys;sys.path.insert(0,'.');from PySide6.QtCore import QCoreApplication;"
            "a=QCoreApplication([]);from drivepull.single import SingleInstance;"
            f"sys.exit(0 if SingleInstance({str(tmp_path)!r}).acquire() else 7)")
    p = subprocess.Popen([sys.executable, "-c", code])
    end = time.time() + 20
    while p.poll() is None and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.01)
    assert p.returncode == 7 and hits
    one.release()
    assert subprocess.run([sys.executable, "-c", code], timeout=30).returncode == 0
