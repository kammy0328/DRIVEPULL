"""0.12: 연결 끊김 자동 복구, 재실행 시 이어받기, 먼저 받기, 속도 제한, 검증 표시, 로그인 정보 암호화, 로그."""
import hashlib
import json
import os
import sys
import threading
import time

import pytest
import requests

import drivepull.engine as E
from drivepull.engine import DownloadManager, RateLimiter, SegmentedDownload, Task
from tests.test_engine import MD5, SIZE, FakeSource, Handler
from tests.test_engine import server  # noqa: F401


class Flaky(FakeSource):
    """down 이 켜져 있는 동안은 새 연결도, 받던 연결도 끊긴다."""
    down = False

    def open(self, sess, start, end):
        if Flaky.down:
            raise requests.ConnectionError("끊김")
        r = super().open(sess, start, end)
        real = r.iter_content

        def chunks(n):
            for c in real(n):
                if Flaky.down:
                    raise requests.ConnectionError("끊김")
                yield c
        r.iter_content = chunks
        return r


class S:
    concurrent_files = 2
    connections_per_file = 4
    verify_md5 = True
    quota_copy_fallback = False
    auto_connections = False
    speed_limit_mb = 0


def wait(cond, sec=40):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture()
def fast_retry(monkeypatch):
    monkeypatch.setattr(E, "MAX_RETRY", 1)
    monkeypatch.setattr(E, "NET_WAITS", (0.5, 1.0))
    monkeypatch.setattr(E.random, "random", lambda: 0.0)
    Handler.delay, Handler.fail_every = 0.15, 0
    Flaky.down = False
    yield
    Flaky.down = False
    Handler.delay = 0


def test_connection_drop_resumes_by_itself(server, tmp_path, fast_retry):  # noqa: F811
    m = DownloadManager(S(), lambda t: Flaky(server), tmp_path / "q.json")
    t = Task(name="a.bin", dest=str(tmp_path / "a.bin"), source={"id": "a"}, md5=MD5, size=SIZE)
    m.add([t])
    assert wait(lambda: t.done_bytes > 2 << 20)
    Flaky.down = True
    assert wait(lambda: t.status == "offline"), (t.status, t.error)
    got = t.done_bytes
    assert 0 < got < SIZE and t.retry_at > time.time() and "끊" in t.error and t.net_hits == 1
    assert os.path.exists(t.part_path)                      # 받은 부분은 그대로
    time.sleep(1.2)                                         # 계속 끊겨 있어도 오류로 멈추지 않고 다시 시도
    assert t.status in ("offline", "starting", "downloading", "queued")
    Flaky.down, Handler.delay = False, 0
    assert wait(lambda: t.status == "done"), (t.status, t.error)
    assert hashlib.md5(open(t.dest, "rb").read()).hexdigest() == MD5
    assert t.verified and t.net_hits == 0
    m.shutdown()


def test_pause_wins_over_auto_retry(server, tmp_path, fast_retry):  # noqa: F811
    m = DownloadManager(S(), lambda t: Flaky(server), tmp_path / "q.json")
    t = Task(name="a.bin", dest=str(tmp_path / "a.bin"), source={"id": "a"}, size=SIZE)
    Flaky.down = True
    m.add([t])
    assert wait(lambda: t.status == "offline")
    m.pause([t.uid])
    assert t.status == "paused"
    time.sleep(1.0)
    assert t.status == "paused"                             # 직접 멈춘 건 자동으로 다시 시작하지 않음
    m.shutdown()


def test_restart_remembers_what_was_running(tmp_path):
    q = tmp_path / "q.json"
    rows = [Task(name=n, dest=str(tmp_path / n), source={"id": n}, size=10, status=st).to_dict()
            for n, st in (("a", "downloading"), ("b", "queued"), ("c", "paused"), ("d", "offline"), ("e", "error"))]
    q.write_text(json.dumps(rows), encoding="utf-8")
    m = DownloadManager(S(), lambda t: None, q)
    m.hold = True
    m.load_queue()
    by = {t.name: t for t in m.snapshot()}
    assert [by[n].status for n in "abcde"] == ["paused", "paused", "paused", "paused", "error"]
    assert {m.get(u).name for u in m.interrupted} == {"a", "b", "d"}      # 직접 멈춘 c 는 빼고
    m.resume(m.interrupted)
    time.sleep(0.6)
    assert by["a"].status == "queued"                       # 로그인 확인이 끝나기 전(hold)에는 시작하지 않음
    m.shutdown()


def test_first_goes_to_front_and_starts_now(server, tmp_path):  # noqa: F811
    Handler.delay, Handler.fail_every = 0.05, 0
    s = S()
    s.concurrent_files = 1
    m = DownloadManager(s, lambda t: FakeSource(server), tmp_path / "q.json")
    ts = [Task(name=f"{i}.bin", dest=str(tmp_path / f"{i}.bin"), source={"id": str(i)}, size=SIZE) for i in range(3)]
    m.add(ts)
    assert wait(lambda: ts[0].status == "downloading")
    time.sleep(0.4)
    assert ts[2].status == "queued"
    m.prioritize([ts[2].uid])
    assert [t.name for t in m.snapshot()] == ["2.bin", "0.bin", "1.bin"]
    assert wait(lambda: ts[2].status == "downloading", 10) and ts[0].status == "downloading"
    assert ts[1].status == "queued"
    m.pause_all()
    Handler.delay = 0
    assert wait(lambda: all(t.status == "paused" for t in ts), 15)
    m.shutdown()


def test_rate_limiter():
    lim = RateLimiter(lambda: 4e6)
    stop = threading.Event()
    t0 = time.monotonic()
    for _ in range(6):
        lim.take(1_000_000, stop)
    took = time.monotonic() - t0
    assert 0.8 < took < 1.8, took                           # 6MB 를 초당 4MB 로 (처음 0.3초 분량은 바로)
    off = RateLimiter(lambda: 0)
    t0 = time.monotonic()
    off.take(10 ** 9, stop)
    assert time.monotonic() - t0 < 0.05


def test_speed_limit_slows_download_and_cuts_connections(server, tmp_path):  # noqa: F811
    Handler.delay, Handler.fail_every = 0, 0
    rate = [16e6]
    t = Task(name="a.bin", dest=str(tmp_path / "a.bin"), source={"id": "a"}, size=SIZE, md5=MD5)
    dl = SegmentedDownload(t, FakeSource(server), 16, threading.Event(), limiter=RateLimiter(lambda: rate[0]))
    assert dl._conn_cap() == 7                              # 연결 하나가 초당 2MB 는 받게
    t0 = time.monotonic()
    assert dl.run() is True
    took = time.monotonic() - t0
    assert 1.7 < took < 6, took                             # 37MB 를 초당 16MB 로
    assert hashlib.md5(open(t.dest, "rb").read()).hexdigest() == MD5 and t.verified
    rate[0] = 0
    assert dl._conn_cap() == 16


def test_unverified_without_checksum(server, tmp_path):  # noqa: F811
    Handler.delay, Handler.fail_every = 0, 0
    t = Task(name="a.bin", dest=str(tmp_path / "a.bin"), source={"id": "a"}, size=SIZE)
    assert SegmentedDownload(t, FakeSource(server), 4, threading.Event()).run() is True
    assert not t.verified                                   # 검사값이 없으면 검증했다고 하지 않음


# ---------------------------------------------------------------- 로그인 정보
def test_secret_roundtrip():
    from drivepull import secret
    blob = secret.protect("비밀 refresh_token".encode())
    assert secret.unprotect(blob) == "비밀 refresh_token".encode()
    if sys.platform == "win32":
        assert blob.startswith(secret.MAGIC) and b"refresh_token" not in blob
    with pytest.raises(ValueError):
        secret.unprotect(b"garbage")


LEGACY = {"refresh_token": "1//secret-refresh", "client_id": "c.apps.googleusercontent.com", "client_secret": "s",
          "token_uri": "https://oauth2.googleapis.com/token"}


@pytest.fixture()
def auth(tmp_path, monkeypatch):
    import drivepull.auth as A
    monkeypatch.setattr(A, "TOKEN_PATH", tmp_path / "token.bin")
    monkeypatch.setattr(A, "LEGACY_TOKEN_PATH", tmp_path / "token.json")
    monkeypatch.setattr(A.GoogleAuth, "_fetch_profile", lambda self: None)
    (tmp_path / "token.json").write_text(json.dumps(LEGACY), encoding="utf-8")
    return A


def test_plain_token_is_encrypted_on_first_load(auth, tmp_path, monkeypatch):
    monkeypatch.setattr(auth.GoogleAuth, "_ensure_valid", lambda self, creds: None)
    a = auth.GoogleAuth()
    assert a.load() and a.logged_in
    assert not (tmp_path / "token.json").exists()           # 평문 파일은 남기지 않음
    blob = (tmp_path / "token.bin").read_bytes()
    if sys.platform == "win32":
        assert b"secret-refresh" not in blob
    a.email = "me@example.com"
    a._save(a.creds)
    b = auth.GoogleAuth()
    assert b.load() and b.creds.refresh_token == "1//secret-refresh" and b.email == "me@example.com"
    b.creds = None
    (tmp_path / "token.bin").write_bytes(b"broken")
    assert not auth.GoogleAuth().load()                     # 다른 PC 에서 복사해 온 파일 등: 로그아웃 상태로


def test_expired_login_is_reported_not_silent(auth, monkeypatch):
    from google.auth.exceptions import RefreshError, TransportError

    from drivepull.drive import DriveAPI
    from drivepull.engine import DownloadError, TransientError, is_network_error

    def expired(self, creds):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    def offline(self, creds):
        raise TransportError("no route")

    monkeypatch.setattr(auth.GoogleAuth, "_ensure_valid", offline)
    a = auth.GoogleAuth()
    assert a.load() and a.logged_in and not a.expired       # 인터넷이 없을 뿐이면 로그인 유지
    with pytest.raises(TransientError):
        DriveAPI(a)._headers()
    assert is_network_error(TransportError("x"))
    monkeypatch.setattr(auth.GoogleAuth, "_ensure_valid", expired)
    with pytest.raises(DownloadError, match="만료"):
        DriveAPI(a)._headers()
    assert a.expired
    b = auth.GoogleAuth()
    assert not b.load() and b.expired and not b.logged_in   # 시작할 때 만료돼 있으면 알릴 수 있게 표시


def test_log_file(tmp_path, monkeypatch):
    import logging

    import drivepull.log as L
    monkeypatch.setattr(L, "log_path", lambda: tmp_path / "drivepull.log")
    monkeypatch.setattr(L, "_ready", False)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    before = list(L.log.handlers)
    L.setup()
    try:
        L.log.info("시작: %s", "테스트")
        th = threading.Thread(target=lambda: 1 / 0, name="일꾼")
        th.start()
        th.join()
        for h in L.log.handlers:
            h.flush()
        text = (tmp_path / "drivepull.log").read_text(encoding="utf-8")
        assert "시작: 테스트" in text and "ZeroDivisionError" in text and "일꾼" in text
    finally:
        for h in [h for h in L.log.handlers if h not in before]:
            L.log.removeHandler(h)
            h.close()
        logging.raiseExceptions = True


# ---------------------------------------------------------------- 0.14
def test_normal_exit_resumes_next_time(server, tmp_path):  # noqa: F811
    """앱을 끄는 순간 받고 있던 파일은 다음에 켜면 이어받을 목록에 있어야 함 (직접 멈춘 건 빼고)."""
    Handler.delay, Handler.fail_every = 0.1, 0
    q = tmp_path / "q.json"
    s = S()
    s.concurrent_files = 3
    m = DownloadManager(s, lambda t: FakeSource(server), q)
    ts = [Task(name=f"{i}.bin", dest=str(tmp_path / f"{i}.bin"), source={"id": str(i)}, size=SIZE) for i in range(3)]
    m.add(ts)
    assert wait(lambda: all(t.status == "downloading" for t in ts))
    m.pause([ts[2].uid])
    assert wait(lambda: ts[2].status == "paused")
    m.shutdown()
    Handler.delay = 0
    assert [t.status for t in ts] == ["paused", "paused", "paused"]
    m2 = DownloadManager(S(), lambda t: FakeSource(server), q)
    m2.hold = True
    m2.load_queue()
    assert {m2.get(u).name for u in m2.interrupted} == {"0.bin", "1.bin"}
    m2.save_queue()                                         # 이어받기를 시작하기 전에 또 꺼져도 잊지 않음
    m3 = DownloadManager(S(), lambda t: FakeSource(server), q)
    m3.hold = True
    m3.load_queue()
    assert len(m3.interrupted) == 2
    m3.interrupted = []                                     # 사용자가 이어받지 않기로 한 뒤 (auth_ready 가 비움)
    m3.save_queue()
    m4 = DownloadManager(S(), lambda t: FakeSource(server), q)
    m4.hold = True
    m4.load_queue()
    assert m4.interrupted == []
    for x in (m2, m3, m4):
        x.shutdown()


def test_server_trouble_is_not_called_connection_loss():
    from drivepull.engine import TransientError, net_error
    assert str(net_error(requests.ConnectionError("x"))).startswith("연결이 끊겼습니다")
    assert str(net_error(TransientError("timeout", conn=True))).startswith("연결이 끊겼습니다")
    assert str(net_error(TransientError("서버 응답 503"))).startswith("구글 서버가 응답하지 않습니다")


def test_expired_login_is_told_once_and_server_hiccup_is_not_expiry(auth, tmp_path, monkeypatch):
    from google.auth.exceptions import RefreshError

    from drivepull.drive import DriveAPI
    from drivepull.engine import TransientError

    def hiccup(self, creds):
        raise RefreshError("server error", retryable=True)

    def expired(self, creds):
        raise RefreshError("invalid_grant")

    monkeypatch.setattr(auth.GoogleAuth, "_ensure_valid", hiccup)
    a = auth.GoogleAuth()
    assert a.load() and a.logged_in and not a.expired       # 구글 서버가 잠깐 오류를 낸 건 만료가 아님
    with pytest.raises(TransientError):
        DriveAPI(a)._headers()
    assert (tmp_path / "token.bin").exists()
    monkeypatch.setattr(auth.GoogleAuth, "_ensure_valid", expired)
    b = auth.GoogleAuth()
    assert not b.load() and b.expired
    assert not (tmp_path / "token.bin").exists() and not (tmp_path / "token.json").exists()
    c = auth.GoogleAuth()
    assert not c.load() and not c.expired                   # 다음에 켤 때는 다시 알리지 않음


def test_stage_only_shortage_does_not_block(tmp_path, monkeypatch):
    import drivepull.disk as D
    import drivepull.service as SV
    from drivepull.config import Settings
    for n in ("QUEUE_PATH", "HISTORY_PATH", "COPIES_PATH", "WATCH_PATH"):
        monkeypatch.setattr(SV, n, tmp_path / f"{n}.json")
    free = {"nas": 10 ** 12, "stage": 100}
    key = lambda p: os.path.relpath(p, tmp_path).split(os.sep)[0]  # noqa: E731
    monkeypatch.setattr(D, "drive_key", key)
    monkeypatch.setattr(D, "free_bytes", lambda p: free.get(key(p), 10 ** 12))
    svc = SV.Service(Settings())
    t = Task(name="a", dest=str(tmp_path / "nas" / "a"), source={"id": "a"}, size=SIZE, stage=str(tmp_path / "stage"))
    assert svc.shortage([t]) == []                          # 임시 폴더만 모자라면 바로 받으면 되므로 막지 않음
    free["nas"] = 100
    assert len(svc.shortage([t])) == 1
    svc.shutdown()


def test_installed_update_files_are_removed(tmp_path, monkeypatch):
    from drivepull import updater
    monkeypatch.setattr(updater, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(updater, "APP_VERSION", "0.14.0")
    up = tmp_path / "update"
    up.mkdir()
    for n in ("0.11.0_DRIVEPULL_Setup.exe", "0.14.0_DRIVEPULL_Setup.exe", "0.15.0_DRIVEPULL_Setup.exe"):
        (up / n).write_bytes(b"x")
    updater.cleanup_old()
    assert [f.name for f in up.iterdir()] == ["0.15.0_DRIVEPULL_Setup.exe"]      # 받아 둔 새 버전은 남김


def test_queue_file_survives_saves_from_several_threads(tmp_path):
    """스케줄러, 종료 절차, 화면이 동시에 목록을 저장해도 파일이 깨지지 않아야 한다.
    (같은 임시 파일에 겹쳐 써서 내용이 섞이면, 다음에 켤 때 다운로드 목록이 통째로 사라진다)"""
    q = tmp_path / "q.json"
    m = DownloadManager(S(), lambda t: None, q)
    m.hold = True
    m.tasks = [Task(name=f"촬영본_{i:04d}.mov", dest=str(tmp_path / f"{i}.mov"), source={"id": str(i)},
                    size=1 << 30, status="paused") for i in range(400)]
    stop = threading.Event()

    def saver():
        while not stop.is_set():
            m.save_queue()
    savers = [threading.Thread(target=saver) for _ in range(4)]
    for th in savers:
        th.start()
    broken, reads = [], 0
    end = time.time() + 2.0
    while time.time() < end:
        try:
            with open(q, encoding="utf-8") as f:
                text = f.read()
        except OSError:                       # 아직 없거나, 바꿔치기하는 순간 (Windows)
            time.sleep(0.002)
            continue
        reads += 1
        try:
            if len(json.loads(text)) != 400:
                broken.append("개수가 다름")
        except ValueError as e:
            broken.append(repr(e))
        time.sleep(0.002)
    stop.set()
    for th in savers:
        th.join()
    m.shutdown()
    assert reads > 20 and not broken, (reads, broken[:3])
    m2 = DownloadManager(S(), lambda t: None, q)
    m2.hold = True
    m2.load_queue()
    assert len(m2.tasks) == 400
    m2.shutdown()
