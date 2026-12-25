"""0.15: 작은 파일이 많은 폴더 빨리 받기, 구글이 요청을 제한할 때 자동으로 줄였다가 다시 올리기."""
import hashlib
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import drivepull.engine as E
from drivepull.engine import (DownloadError, DownloadManager, Pacer, SegmentedDownload, SessionPool, Task,
                              Throttled, TransientError)
from tests.test_reliability import wait


def body(name: str, size: int) -> bytes:
    seed = hashlib.md5(name.encode()).digest()
    return (seed * (size // 16 + 1))[:size]


class Small(BaseHTTPRequestHandler):
    """/<이름>/<크기> 를 요청하면 그 크기의 내용을 준다."""
    protocol_version = "HTTP/1.1"      # 연결을 다시 쓸 수 있게
    delay = 0.0                        # 응답을 시작하기 전에 기다리는 시간 (구글의 응답 대기 흉내)
    reject = 0                         # 남은 거절(429) 횟수
    reject_when_over = 0               # 동시에 이보다 많이 요청하면 429
    now = 0
    peak = 0
    requests = 0
    conns = 0
    short = False
    lock = threading.Lock()

    def log_message(self, *a):
        pass

    def setup(self):
        super().setup()
        with Small.lock:
            Small.conns += 1

    def do_GET(self):
        cls = Small
        with cls.lock:
            cls.requests += 1
            cls.now += 1
            cls.peak = max(cls.peak, cls.now)
            over = cls.reject_when_over and cls.now > cls.reject_when_over
            no = cls.reject > 0 or over
            if cls.reject > 0:
                cls.reject -= 1
        try:
            if no:
                self.send_response(429)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if cls.delay:
                time.sleep(cls.delay)
            _, name, size = self.path.split("/")
            data = body(name, int(size))
            rng = self.headers.get("Range")
            if rng:
                a, b = rng.split("=")[1].split("-")
                a, b = int(a), int(b) if b else len(data) - 1
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
                data = data[a:b + 1]
            else:
                if cls.short:
                    data = data[:-10]
                self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with cls.lock:
                cls.now -= 1


@pytest.fixture()
def small_server():
    Small.delay, Small.reject, Small.reject_when_over, Small.short = 0.0, 0, 0, False
    Small.now = Small.peak = Small.requests = Small.conns = 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Small)
    srv.daemon_threads = True
    srv.handle_error = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


class Src:
    def __init__(self, base, t):
        self.url = f"{base}/{t.name}/{t.size}"

    def open(self, sess, start, end):
        h = {"Range": f"bytes={start}-{'' if end is None else end}"} if start is not None else {}
        r = sess.get(self.url, headers=h, stream=True, timeout=10)
        if r.status_code == 429:
            r.close()
            raise TransientError("서버 응답 429", throttle=True)
        return r


class S:
    concurrent_files = 2
    connections_per_file = 4
    verify_md5 = True
    quota_copy_fallback = False
    auto_connections = False
    speed_limit_mb = 0
    small_parallel = True


def files(tmp, n, size=20_000, start=0):
    out = []
    for i in range(start, start + n):
        name = f"still_{i:04d}.jpg"
        out.append(Task(name=name, dest=str(tmp / "out" / name), source={"id": name}, size=size,
                        md5=hashlib.md5(body(name, size)).hexdigest()))
    return out


def all_done(ts):
    return all(t.status == "done" for t in ts)


def test_many_small_files_go_in_parallel_and_reuse_connections(small_server, tmp_path):
    Small.delay = 0.15                                   # 파일마다 응답을 0.15초 기다림
    m = DownloadManager(S(), lambda t: Src(small_server, t), tmp_path / "q.json")
    ts = files(tmp_path, 60)
    began = time.time()
    m.add(ts)
    assert wait(lambda: all_done(ts)), [(t.status, t.error) for t in ts if t.status != "done"][:3]
    took = time.time() - began
    for t in ts:
        assert open(t.dest, "rb").read() == body(t.name, t.size) and t.verified
    assert os.listdir(tmp_path / "out") == sorted(t.name for t in ts) or len(os.listdir(tmp_path / "out")) == 60
    assert Small.peak >= 5, Small.peak                   # 동시 파일 수(2)와 따로 여러 개를 같이 받음
    assert Small.peak <= Pacer.START
    assert Small.requests == 60                          # 파일 하나에 요청 하나
    assert Small.conns <= 12, Small.conns                # 연결은 다시 씀 (파일마다 새로 연결하지 않음)
    assert took < 60 * 0.15 / 2.5, took                  # 두 개씩 받을 때(4.5초)보다 훨씬 빠름
    assert not [n for n in os.listdir(tmp_path / "out") if n.endswith(".drivepull") or n.endswith(".json")]
    m.shutdown()


def test_setting_off_keeps_old_behaviour(small_server, tmp_path):
    Small.delay = 0.05

    class Off(S):
        small_parallel = False
    m = DownloadManager(Off(), lambda t: Src(small_server, t), tmp_path / "q.json")
    ts = files(tmp_path, 12)
    m.add(ts)
    assert wait(lambda: all_done(ts))
    assert Small.peak <= 2
    m.shutdown()


def test_big_files_keep_their_own_limit(small_server, tmp_path):
    Small.delay = 0.1
    m = DownloadManager(S(), lambda t: Src(small_server, t), tmp_path / "q.json")
    big = files(tmp_path, 4, size=E.SMALL_FILE + 1, start=900)       # 작은 파일 기준을 1바이트 넘김
    for t in big:
        t.md5 = None
    small = files(tmp_path, 20)
    seen = {"big": 0, "small": 0}

    def watch():
        while not all_done(big + small):
            run = [t for t in big + small if t.status in ("starting", "downloading")]
            seen["big"] = max(seen["big"], sum(1 for t in run if t in big))
            seen["small"] = max(seen["small"], sum(1 for t in run if t in small))
            time.sleep(0.005)
    m.add(big + small)                                   # 큰 파일이 대기열 앞에 있어도
    th = threading.Thread(target=watch, daemon=True)
    th.start()
    assert wait(lambda: all_done(big + small), 90), [(t.name, t.status, t.error) for t in big + small][:4]
    assert seen["big"] <= 2 and seen["small"] >= 3, seen   # 작은 파일은 큰 파일을 기다리지 않고 같이 받음
    m.shutdown()


def test_md5_checked_while_downloading(small_server, tmp_path):
    t = files(tmp_path, 1)[0]
    dl = SegmentedDownload(t, Src(small_server, t), 4, threading.Event(), small=True)
    seen = []
    dl.status_cb = seen.append
    assert dl.run() is True and t.verified and seen == ["downloading"]       # 다시 읽어서 검증하지 않음
    bad = files(tmp_path, 1, start=5)[0]
    bad.md5 = "0" * 32
    with pytest.raises(DownloadError, match="MD5"):
        SegmentedDownload(bad, Src(small_server, bad), 4, threading.Event(), small=True).run()
    assert not os.path.exists(bad.part_path) and not os.path.exists(bad.dest)


def test_short_response_is_retried_not_saved(small_server, tmp_path, monkeypatch):
    monkeypatch.setattr(E.random, "random", lambda: 0.0)
    t = files(tmp_path, 1)[0]
    Small.short = True
    threading.Timer(1.0, lambda: setattr(Small, "short", False)).start()
    dl = SegmentedDownload(t, Src(small_server, t), 4, threading.Event(), small=True)
    assert dl.run() is True
    assert Small.requests >= 2 and open(t.dest, "rb").read() == body(t.name, t.size)


def test_pause_drops_the_piece_and_restarts(small_server, tmp_path):
    Small.delay = 0.3
    t = files(tmp_path, 1, size=5 << 20)[0]
    stop = threading.Event()
    dl = SegmentedDownload(t, Src(small_server, t), 4, stop, small=True)
    threading.Timer(0.1, stop.set).start()
    assert dl.run() is False
    assert dl.done_bytes() == 0 and not os.path.exists(t.part_path) and not os.path.exists(t.state_path)
    Small.delay = 0
    dl2 = SegmentedDownload(t, Src(small_server, t), 4, threading.Event(), small=True)
    assert dl2.run() is True and open(t.dest, "rb").read() == body(t.name, t.size)


def test_resumable_piece_from_before_is_still_resumed(small_server, tmp_path):
    """예전 방식으로 받다 만 작은 파일(진행 상태 파일이 있음)은 버리지 않고 그대로 이어받는다."""
    t = files(tmp_path, 1, size=9 << 20)[0]
    os.makedirs(os.path.dirname(t.dest), exist_ok=True)
    half = t.size // 2
    with open(t.part_path, "wb") as f:
        f.write(body(t.name, t.size)[:half])
        f.truncate(t.size)
    old = SegmentedDownload(t, Src(small_server, t), 1, threading.Event())
    old.size = t.size
    old.segs = [E._Seg(0, t.size - 1, half)]
    old._save_state()
    dl = SegmentedDownload(t, Src(small_server, t), 1, threading.Event(), small=True)
    assert dl.run() is True and dl.counter == t.size - half       # 나머지 절반만 받음
    assert open(t.dest, "rb").read() == body(t.name, t.size) and t.verified


# ---------- 구글 요청 제한

def test_pacer_slows_down_then_recovers():
    p = Pacer()
    assert p.limit == Pacer.START and not p.slowed and p.cooling() == 0
    p.hit()
    assert p.limit == Pacer.START // 2 and p.slowed and 14 < p.cooling() < 15.1
    p.hit()                                              # 쉬는 동안 온 거절은 같은 일로 침
    assert p.limit == Pacer.START // 2 and p.hits == 1
    p.hit(wait=100)                                      # 서버가 더 기다리라고 하면 그만큼은 더 쉼
    assert p.hits == 1 and 99 < p.cooling() < 100.1
    p.hold_until = 0                                     # 쉬고 다시 시작했는데 또 거절당함
    p.hit()
    assert p.limit == 1 and p.hits == 2 and p.top == Pacer.START // 2 - 1 and 29 < p.cooling() < 30.1
    p.hold_until = 0
    p.hit()
    assert p.limit == 1                                  # 1개 밑으로는 안 내려감
    # 조용하면 30초마다 하나씩 다시 늘림. 거절당했던 개수까지는 한동안 안 올림
    now = time.monotonic()
    p.hold_until = now
    p.top = 4
    for i in range(1, 12):
        p.tick(now + Pacer.STEP * i + 1)
    assert p.limit == 4
    p.tick(now + Pacer.FORGET + Pacer.STEP * 20)
    assert p.top == Pacer.TOP and p.streak == 0


def test_rate_limited_files_wait_and_finish_without_errors(small_server, tmp_path, monkeypatch):
    monkeypatch.setattr(E, "NET_WAITS", (0.4, 0.8))
    monkeypatch.setattr(Pacer, "COOL", (0.6, 1.2))
    monkeypatch.setattr(Pacer, "STEP", 0.5)
    Small.delay = 0.1
    Small.reject_when_over = 3                           # 동시에 3개 넘게 요청하면 거절하는 서버
    m = DownloadManager(S(), lambda t: Src(small_server, t), tmp_path / "q.json")
    ts = files(tmp_path, 40)
    m.add(ts)
    assert wait(lambda: m.pacer.hits >= 1), "제한에 걸려야 함"
    slowed, left, limit = m.pace()
    assert slowed and limit <= Pacer.START // 2
    seen = set()

    def watch():
        while not all_done(ts):
            seen.update(t.status for t in ts)
            time.sleep(0.01)
    threading.Thread(target=watch, daemon=True).start()
    assert wait(lambda: all_done(ts), 90), [(t.name, t.status, t.error) for t in ts if t.status != "done"][:4]
    assert "error" not in seen                           # 제한에 걸린 파일도 오류로 두지 않고 다시 받음
    for t in ts:
        assert open(t.dest, "rb").read() == body(t.name, t.size)
    assert m.pacer.limit <= 3                            # 거절당했던 개수로는 다시 올리지 않음
    m.shutdown()


def test_no_new_files_start_while_cooling_down(small_server, tmp_path, monkeypatch):
    monkeypatch.setattr(Pacer, "COOL", (1.5,))
    m = DownloadManager(S(), lambda t: Src(small_server, t), tmp_path / "q.json")
    m.pacer.hit()
    ts = files(tmp_path, 5)
    m.add(ts)
    time.sleep(0.8)
    assert Small.requests == 0 and all(t.status == "queued" for t in ts)     # 쉬는 동안은 시작하지 않음
    assert wait(lambda: all_done(ts))
    m.shutdown()


def test_one_stubborn_file_does_not_slow_everything_forever(small_server, tmp_path):
    m = DownloadManager(S(), lambda t: Src(small_server, t), tmp_path / "q.json")
    t = files(tmp_path, 1)[0]
    t.net_hits = 3                                       # 이미 여러 번 거절당해 혼자 기다리는 파일
    m._throttled(t, None)
    assert m.pacer.hits == 0
    t.net_hits = 0
    m._throttled(t, None)
    assert m.pacer.hits == 1
    m.shutdown()


def test_throttled_big_file_reports_and_is_labelled(small_server):
    e = TransientError("요청 제한 (429)", throttle=True)
    got = E.net_error(e)
    assert isinstance(got, Throttled) and str(got).startswith("구글 요청 제한")


def test_session_pool_keeps_a_few():
    pool = SessionPool(keep=2)
    a, b, c = pool.get(), pool.get(), pool.get()
    for x in (a, b, c):
        pool.put(x)
    assert len(pool.idle) == 2 and pool.get() is b
    pool.close()
    assert pool.idle == []


def test_without_login_fewer_small_files_at_once(small_server, tmp_path):
    Small.delay = 0.1
    m = DownloadManager(S(), lambda t: Src(small_server, t), tmp_path / "q.json")
    m.anonymous = lambda: True
    assert m.small_cap() == E.ANON_SMALL
    ts = files(tmp_path, 30)
    m.add(ts)
    assert wait(lambda: all_done(ts))
    assert 3 <= Small.peak <= E.ANON_SMALL
    m.anonymous = lambda: False
    assert m.small_cap() == Pacer.START
    m.shutdown()
