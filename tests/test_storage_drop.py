"""0.15: 저장 위치(NAS)가 받는 도중 끊기면 오류로 멈추지 않고, 다시 연결되면 받은 곳부터 이어받는다."""
import builtins
import errno
import hashlib
import json
import os
import threading
import time

import pytest

import drivepull.engine as E
from drivepull.engine import DownloadError, DownloadManager, SegmentedDownload, StorageError, Task, storage_error
from tests.test_engine import MD5, SIZE, FakeSource, Handler
from tests.test_engine import server  # noqa: F401
from tests.test_reliability import S, wait


def md5(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()


class Nas:
    """저장 위치 흉내. down 인 동안은 그 폴더의 파일을 열거나 쓰거나 확인(fsync)하면 오류가 난다."""

    def __init__(self, monkeypatch, root, err=None):
        self.root = str(root)
        self.down = False
        self.err = err or (lambda: OSError(errno.EIO, "장치에 닿지 않음"))
        self.writes = 0
        self.synced = 0
        nas = self

        class File:
            def __init__(self, f):
                self._f = f

            def write(self, b):
                if nas.down:
                    raise nas.err()
                nas.writes += 1
                return self._f.write(b)

            def __getattr__(self, k):
                return getattr(self._f, k)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self._f.close()

        def fake_open(path, mode="r", *a, **k):
            mine = str(path).startswith(nas.root)
            if mine and nas.down:
                raise nas.err()
            f = builtins.open(path, mode, *a, **k)
            return File(f) if mine and ("w" in mode or "+" in mode) else f

        real_fsync = os.fsync

        def fake_fsync(fd):
            if nas.down:
                raise nas.err()
            nas.synced += 1
            return real_fsync(fd)

        monkeypatch.setattr(E, "open", fake_open, raising=False)
        monkeypatch.setattr(E.os, "fsync", fake_fsync)


@pytest.fixture()
def quick(monkeypatch):
    monkeypatch.setattr(E, "NET_WAITS", (0.5, 1.0))
    monkeypatch.setattr(E, "REWIND", 1 << 20)
    Handler.delay, Handler.fail_every = 0.15, 0
    yield
    Handler.delay = 0


def test_which_errors_wait_and_which_stop():
    def win(code):
        e = OSError(errno.EINVAL, "x")
        e.winerror = code
        return e

    for e in (OSError(errno.EIO, "x"), OSError(errno.ENOENT, "x"), OSError(errno.ENOTCONN, "x"),
              OSError(errno.ETIMEDOUT, "x"), win(53), win(59), win(64), win(67), win(3), win(21), win(1231), win(32)):
        assert isinstance(storage_error(e), StorageError), e                 # 기다리면 되는 것
    for e in (OSError(errno.ENOSPC, "x"), win(112), win(39)):
        got = storage_error(e)
        assert not isinstance(got, StorageError) and "공간" in str(got)       # 디스크 가득 참
    for e in (OSError(errno.EACCES, "x"), OSError(errno.EROFS, "x"), win(5), win(19), win(123), win(206)):
        assert not isinstance(storage_error(e), StorageError), e             # 사람이 고쳐야 하는 것
    assert "4GB" in str(storage_error(win(223)))


def test_drop_while_downloading_resumes_by_itself(server, tmp_path, monkeypatch, quick):  # noqa: F811
    nas = Nas(monkeypatch, tmp_path / "nas")
    m = DownloadManager(S(), lambda t: FakeSource(server), tmp_path / "q.json")
    t = Task(name="a.mov", dest=str(tmp_path / "nas" / "a.mov"), source={"id": "a"}, md5=MD5, size=SIZE)
    m.add([t])

    def recorded():
        try:
            return sum(p - a for a, b, p in json.load(open(t.state_path))["segments"])
        except (OSError, ValueError):
            return 0
    assert wait(lambda: recorded() > 2 << 20)                # 진행 상태가 한 번은 기록된 뒤에 끊김
    nas.down = True
    assert wait(lambda: t.status == "offline"), (t.status, t.error)
    assert t.error.startswith("저장 위치") and t.rewind and t.retry_at > time.time()
    saved = json.load(open(t.state_path))
    on_disk = recorded()
    assert 0 < on_disk < SIZE                                # 받은 부분의 기록은 남아 있음
    assert os.path.getsize(t.part_path) == SIZE
    # 끊긴 동안 다시 시도해도 받은 부분을 버리지 않고 계속 기다림
    assert wait(lambda: t.net_hits >= 2 and t.status == "offline")
    assert json.load(open(t.state_path)) == saved
    Handler.delay = 0
    nas.down = False
    assert wait(lambda: t.status == "done"), (t.status, t.error)
    assert md5(t.dest) == MD5 and t.verified and not t.rewind and t.net_hits == 0
    assert not os.path.exists(t.part_path) and not os.path.exists(t.state_path)
    m.shutdown()


def test_resume_downloads_tail_of_each_part_again(server, tmp_path, monkeypatch, quick):  # noqa: F811
    nas = Nas(monkeypatch, tmp_path / "nas")
    t = Task(name="a.mov", dest=str(tmp_path / "nas" / "a.mov"), source={"id": "a"}, md5=MD5, size=SIZE)
    stop = threading.Event()
    dl = SegmentedDownload(t, FakeSource(server), 4, stop)
    threading.Timer(1.6, lambda: setattr(nas, "down", True)).start()
    with pytest.raises(StorageError):
        dl.run()
    assert dl.lost
    nas.down = False
    before = [(a, p) for a, b, p in json.load(open(t.state_path))["segments"]]
    t.rewind = True
    Handler.delay = 0
    dl2 = SegmentedDownload(t, FakeSource(server), 4, threading.Event())
    assert dl2._load_state(SIZE)
    after = [(s.start, s.pos) for s in dl2.segs]
    for (a, p), (a2, p2) in zip(before, after):
        assert a == a2 and p2 == max(a, p - E.REWIND)        # 구간마다 끝부분을 조금 되돌림
    dl3 = SegmentedDownload(t, FakeSource(server), 4, threading.Event())
    assert dl3.run() is True and md5(t.dest) == MD5 and not t.rewind


def test_disk_full_is_an_error_not_a_wait(server, tmp_path, monkeypatch, quick):  # noqa: F811
    nas = Nas(monkeypatch, tmp_path / "nas", err=lambda: OSError(errno.ENOSPC, "No space left on device"))
    m = DownloadManager(S(), lambda t: FakeSource(server), tmp_path / "q.json")
    t = Task(name="a.mov", dest=str(tmp_path / "nas" / "a.mov"), source={"id": "a"}, md5=MD5, size=SIZE)
    m.add([t])
    assert wait(lambda: t.done_bytes > 2 << 20)
    nas.down = True
    assert wait(lambda: t.status == "error"), (t.status, t.error)
    assert "공간" in t.error and not t.rewind
    m.shutdown()


def test_unreachable_folder_at_start_waits(server, tmp_path, monkeypatch, quick):  # noqa: F811
    Handler.delay = 0
    calls = []

    def makedirs(p, exist_ok=False):
        calls.append(p)
        if len(calls) < 3:
            e = OSError(errno.EINVAL, "네트워크 경로를 찾지 못했습니다")
            e.winerror = 53
            raise e
        return real(p, exist_ok=exist_ok)

    real = os.makedirs
    monkeypatch.setattr(E.os, "makedirs", makedirs)
    m = DownloadManager(S(), lambda t: FakeSource(server), tmp_path / "q.json")
    t = Task(name="a.mov", dest=str(tmp_path / "nas" / "a.mov"), source={"id": "a"}, md5=MD5, size=SIZE)
    m.add([t])
    assert wait(lambda: t.status == "offline"), (t.status, t.error)
    assert t.error.startswith("저장 위치")
    assert wait(lambda: t.status == "done"), (t.status, t.error)
    assert md5(t.dest) == MD5
    m.shutdown()


def test_unreadable_progress_file_does_not_restart_from_zero(server, tmp_path, monkeypatch, quick):  # noqa: F811
    nas = Nas(monkeypatch, tmp_path / "nas")
    t = Task(name="a.mov", dest=str(tmp_path / "nas" / "a.mov"), source={"id": "a"}, md5=MD5, size=SIZE)
    stop = threading.Event()
    dl = SegmentedDownload(t, FakeSource(server), 4, stop)
    threading.Timer(0.8, stop.set).start()
    assert dl.run() is False                                 # 일시정지
    part = open(t.part_path, "rb").read(1 << 20)
    nas.down = True
    with pytest.raises(StorageError):                        # NAS 가 안 보이는 동안 이어받기를 누름
        SegmentedDownload(t, FakeSource(server), 4, threading.Event()).run()
    nas.down = False
    assert open(t.part_path, "rb").read(1 << 20) == part and os.path.exists(t.state_path)
    Handler.delay = 0
    dl2 = SegmentedDownload(t, FakeSource(server), 4, threading.Event())
    assert dl2.run() is True and dl2.counter < SIZE and md5(t.dest) == MD5


def test_network_drive_records_only_what_reached_it(server, tmp_path, monkeypatch, quick):  # noqa: F811
    """NAS 에 바로 받을 때: 확인(fsync)이 끝난 곳까지만 진행 상태로 기록하고, 확인이 실패하면 멈추고 기다린다."""
    import drivepull.disk as D
    monkeypatch.setattr(D, "is_network_path", lambda p: str(p).startswith(str(tmp_path / "nas")))
    monkeypatch.setattr(E, "SYNC_INTERVAL", 0.3)
    nas = Nas(monkeypatch, tmp_path / "nas")
    t = Task(name="a.mov", dest=str(tmp_path / "nas" / "a.mov"), source={"id": "a"}, md5=MD5, size=SIZE)
    dl = SegmentedDownload(t, FakeSource(server), 4, threading.Event())
    assert dl.sync
    real_save = dl._save_state
    order = []

    def save():
        before = nas.synced
        real_save()
        order.append(nas.synced - before)
    dl._save_state = save
    broke = {}

    def fail_sync(fd):
        # 확인이 실패하는 바로 그 순간의 기록을 잡아 둔다. (타이머에서 미리 읽으면, 읽은 뒤 끊기기 전에
        # 정상 기록이 한 번 더 끼어들 수 있어서 가끔 어긋났음)
        broke.setdefault("state", open(t.state_path).read())
        raise OSError(errno.EIO, "끊김")

    threading.Timer(1.2, lambda: monkeypatch.setattr(E.os, "fsync", fail_sync)).start()
    with pytest.raises(StorageError):
        dl.run()
    # 처음(받은 게 없을 때)을 빼면, 기록할 때마다 먼저 NAS 에 적혔는지 확인함
    assert order[0] == 0 and sum(order) == nas.synced >= 1 and set(order[1:]) <= {0, 1}
    assert open(t.state_path).read() == broke["state"]       # 확인이 실패한 뒤로는 기록을 바꾸지 않음
    assert dl.lost


def test_finished_file_is_confirmed_on_network_drive_before_rename(server, tmp_path, monkeypatch):  # noqa: F811
    import drivepull.disk as D
    monkeypatch.setattr(D, "is_network_path", lambda p: str(p).startswith(str(tmp_path / "nas")))
    Handler.delay = 0
    nas = Nas(monkeypatch, tmp_path / "nas")
    t = Task(name="a.mov", dest=str(tmp_path / "nas" / "a.mov"), source={"id": "a"}, md5=MD5, size=SIZE)
    dl = SegmentedDownload(t, FakeSource(server), 4, threading.Event())
    assert dl.run() is True and nas.synced >= 2 and md5(t.dest) == MD5


def test_drop_while_moving_from_pc_to_nas_moves_again(server, tmp_path, monkeypatch, quick):  # noqa: F811
    Handler.delay = 0
    nas = Nas(monkeypatch, tmp_path / "nas")
    m = DownloadManager(S(), lambda t: FakeSource(server), tmp_path / "q.json")
    t = Task(name="a.mov", dest=str(tmp_path / "nas" / "a.mov"), source={"id": "a"}, md5=MD5, size=SIZE,
             stage=str(tmp_path / "stage"))
    os.makedirs(tmp_path / "nas")
    nas.down = True                                          # 받는 건 내 PC 라서 계속됨, 옮길 때 실패
    m.add([t])
    assert wait(lambda: t.status == "offline"), (t.status, t.error)
    assert t.error.startswith("저장 위치") and not t.rewind    # 내 PC 에 받은 건 멀쩡하므로 되돌리지 않음
    assert os.path.getsize(t.part_path) == SIZE
    nas.down = False
    assert wait(lambda: t.status == "done"), (t.status, t.error)
    assert md5(t.dest) == MD5 and os.listdir(tmp_path / "stage") == []
    m.shutdown()


def test_hard_error_message_kept(tmp_path):
    e = OSError(errno.EACCES, "Permission denied")
    got = storage_error(e, "파일을 열 수 없습니다")
    assert isinstance(got, DownloadError) and str(got).startswith("파일을 열 수 없습니다")


class Bytes:
    """내용이 정해진 가짜 드라이브 파일 (작은 파일용)."""

    def __init__(self, data):
        self.data = data

    def open(self, sess, start, end):
        data = self.data

        class R:
            status_code = 200
            headers = {}

            def iter_content(self, n):
                for i in range(0, len(data), 4096):
                    yield data[i:i + 4096]

            def close(self):
                pass
        return R()


def test_small_files_also_wait_for_the_nas(tmp_path, monkeypatch, quick):
    class Sm(S):
        small_parallel = True
    nas = Nas(monkeypatch, tmp_path / "nas")
    os.makedirs(tmp_path / "nas")
    data = os.urandom(300_000)
    m = DownloadManager(Sm(), lambda t: Bytes(data), tmp_path / "q.json")
    ts = [Task(name=f"{i}.jpg", dest=str(tmp_path / "nas" / f"{i}.jpg"), source={"id": str(i)}, size=len(data),
               md5=hashlib.md5(data).hexdigest()) for i in range(5)]
    nas.down = True
    m.add(ts)
    assert wait(lambda: all(t.status == "offline" for t in ts)), [(t.status, t.error) for t in ts]
    assert all(t.error.startswith("저장 위치") for t in ts)
    nas.down = False
    assert wait(lambda: all(t.status == "done" for t in ts)), [(t.status, t.error) for t in ts]
    assert all(open(t.dest, "rb").read() == data and t.verified for t in ts)
    m.shutdown()


def test_small_file_disk_full_is_an_error(tmp_path, monkeypatch, quick):
    class Sm(S):
        small_parallel = True
    nas = Nas(monkeypatch, tmp_path / "nas", err=lambda: OSError(errno.ENOSPC, "No space left on device"))
    os.makedirs(tmp_path / "nas")
    data = os.urandom(100_000)
    m = DownloadManager(Sm(), lambda t: Bytes(data), tmp_path / "q.json")
    t = Task(name="a.jpg", dest=str(tmp_path / "nas" / "a.jpg"), source={"id": "a"}, size=len(data))
    nas.down = True
    m.add([t])
    assert wait(lambda: t.status == "error"), (t.status, t.error)
    assert "공간" in t.error
    m.shutdown()


def test_network_hiccup_is_not_mistaken_for_storage(tmp_path, monkeypatch, quick):
    """받는 쪽(네트워크)에서 새어 나온 오류는 저장 오류로 치지 않는다."""
    class Leaky:
        calls = 0

        def open(self, sess, start, end):
            Leaky.calls += 1

            class R:
                status_code = 200
                headers = {}

                def iter_content(self, n):
                    if Leaky.calls < 3:
                        raise ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")
                    yield b"x" * 1000

                def close(self):
                    pass
            return R()
    monkeypatch.setattr(E.random, "random", lambda: 0.0)
    t = Task(name="a.jpg", dest=str(tmp_path / "a.jpg"), source={"id": "a"}, size=1000)
    dl = SegmentedDownload(t, Leaky(), 2, threading.Event(), small=True)
    assert dl.run() is True and Leaky.calls == 3 and os.path.getsize(t.dest) == 1000
