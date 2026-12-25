"""0.13: NAS 저장. 내 PC 임시 폴더에 먼저 받고 옮기기, 저장 위치가 병목인지 표시."""
import hashlib
import os
import threading

import pytest

import drivepull.disk as D
from drivepull.engine import DownloadError, DownloadManager, SegmentedDownload, Task
from tests.test_engine import MD5, SIZE, FakeSource, Handler
from tests.test_engine import server  # noqa: F401


def md5(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()


def staged(tmp_path, **k):
    return Task(name="a.bin", dest=str(tmp_path / "nas" / "sub" / "a.bin"), source={"id": "a"}, size=SIZE,
                md5=MD5, stage=str(tmp_path / "stage"), **k)


def test_download_to_local_then_move(server, tmp_path):  # noqa: F811
    Handler.delay, Handler.fail_every = 0, 0
    t = staged(tmp_path)
    seen = []
    dl = SegmentedDownload(t, FakeSource(server), 4, threading.Event(), status_cb=seen.append)
    assert t.part_path.startswith(str(tmp_path / "stage"))            # 받는 동안은 NAS 에 아무것도 쓰지 않음
    assert dl.run() is True
    assert seen == ["downloading", "moving"] and md5(t.dest) == MD5 and t.verified
    assert os.listdir(tmp_path / "stage") == [] and os.listdir(tmp_path / "nas" / "sub") == ["a.bin"]
    assert dl.moved == SIZE and dl.net_time > 0 and dl.disk_time > 0


def test_pause_while_moving_keeps_download(server, tmp_path):  # noqa: F811
    Handler.delay, Handler.fail_every = 0, 0
    t = staged(tmp_path)
    stop = threading.Event()
    dl = SegmentedDownload(t, FakeSource(server), 4, stop, status_cb=lambda s: s == "moving" and stop.set())
    assert dl.run() is False                                          # 옮기는 중에 멈춤
    assert os.path.getsize(t.part_path) == SIZE and os.listdir(tmp_path / "nas" / "sub") == []
    dl2 = SegmentedDownload(t, FakeSource(server), 4, threading.Event())
    assert dl2.run() is True and dl2.counter == 0                     # 다시 받지 않고 옮기기만
    assert md5(t.dest) == MD5 and os.listdir(tmp_path / "stage") == []


def test_move_failure_keeps_download_for_retry(server, tmp_path):  # noqa: F811
    Handler.delay, Handler.fail_every = 0, 0
    t = staged(tmp_path)
    block = tmp_path / "nas" / "sub" / "a.bin.drivepull"
    block.mkdir(parents=True)                                         # NAS 에 쓸 수 없는 상황
    with pytest.raises(DownloadError, match="옮기지 못했"):
        SegmentedDownload(t, FakeSource(server), 4, threading.Event()).run()
    assert os.path.getsize(t.part_path) == SIZE
    block.rmdir()
    dl = SegmentedDownload(t, FakeSource(server), 4, threading.Event())
    assert dl.run() is True and dl.counter == 0 and md5(t.dest) == MD5


def test_corrupt_download_is_not_left_on_nas(server, tmp_path):  # noqa: F811
    Handler.delay, Handler.fail_every = 0, 0
    t = staged(tmp_path)
    t.md5 = "0" * 32
    with pytest.raises(DownloadError, match="MD5"):
        SegmentedDownload(t, FakeSource(server), 4, threading.Event()).run()
    assert os.listdir(tmp_path / "nas" / "sub") == [] and os.listdir(tmp_path / "stage") == []


def test_unusable_stage_folder_falls_back_to_direct(server, tmp_path):  # noqa: F811
    Handler.delay, Handler.fail_every = 0, 0
    (tmp_path / "file").write_text("x")
    t = staged(tmp_path)
    t.stage = str(tmp_path / "file" / "under")                        # 만들 수 없는 폴더
    assert SegmentedDownload(t, FakeSource(server), 4, threading.Event()).run() is True
    assert t.stage == "" and "바로" in t.note and md5(t.dest) == MD5


class S:
    concurrent_files = 2
    connections_per_file = 4
    verify_md5 = True
    quota_copy_fallback = False


@pytest.fixture()
def drives(monkeypatch, tmp_path):
    """tmp/nas, tmp/stage 를 서로 다른 드라이브처럼."""
    free = {"nas": 10 ** 12, "stage": 10 ** 12}

    def key(path):
        rel = os.path.relpath(path, tmp_path).split(os.sep)[0]
        return rel if rel in free else "other"
    monkeypatch.setattr(D, "drive_key", key)
    monkeypatch.setattr(D, "free_bytes", lambda p: free.get(key(p), 10 ** 12))
    return free


def test_space_is_checked_on_both_drives(tmp_path, drives):
    t = staged(tmp_path)
    assert D.shortage([t]) == []
    drives["nas"] = SIZE - 1                                          # 옮길 곳이 모자람
    short = D.shortage([t])
    assert len(short) == 1 and short[0][1] == SIZE and short[0][2] == SIZE - 1
    drives["nas"], drives["stage"] = 10 ** 12, 100                    # 임시 폴더가 모자람
    short = D.shortage([t])
    assert len(short) == 1 and short[0][1] == SIZE and short[0][2] == 100


def test_small_stage_drive_falls_back_to_direct(server, tmp_path, drives):  # noqa: F811
    Handler.delay, Handler.fail_every = 0, 0
    drives["stage"] = 100
    m = DownloadManager(S(), lambda t: FakeSource(server), tmp_path / "q.json")
    t = staged(tmp_path)
    m.add([t])
    import time
    end = time.time() + 30
    while time.time() < end and t.status not in ("done", "error"):
        time.sleep(0.1)
    assert t.status == "done" and t.stage == "" and "임시 폴더 공간" in t.note, (t.status, t.error)
    m.shutdown()


def test_only_network_destinations_are_staged(tmp_path, monkeypatch):
    import drivepull.service as SV
    from drivepull.config import Settings
    from drivepull.drive import DriveItem
    for n in ("QUEUE_PATH", "HISTORY_PATH", "COPIES_PATH", "WATCH_PATH"):
        monkeypatch.setattr(SV, n, tmp_path / f"{n}.json")
    monkeypatch.setattr(SV, "is_network_path", lambda p: os.sep + "nas" in p)
    s = Settings()
    s.stage_network, s.stage_dir = True, str(tmp_path / "stage")
    svc = SV.Service(s)
    it = DriveItem(id="a", name="a.mov", size=10)
    assert svc.plan([(it, "")], str(tmp_path / "nas"))[0].stage == str(tmp_path / "stage")
    assert svc.plan([(it, "")], str(tmp_path / "local"))[0].stage == ""          # 내 PC 에 받을 땐 그대로
    s.stage_network = False
    assert svc.plan([(it, "")], str(tmp_path / "nas"))[0].stage == ""
    s.stage_network, s.stage_dir = True, str(tmp_path / "nas" / "tmp")           # 임시 폴더가 NAS 면 의미 없음
    assert svc.plan([(it, "")], str(tmp_path / "nas"))[0].stage == ""
    svc.shutdown()
