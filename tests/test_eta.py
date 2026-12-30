"""남은 시간: 전체가 파일 하나보다 먼저 끝난다고 나오면 안 된다."""
import pytest

from drivepull.engine import DownloadManager, RateLimiter, Task, eta, total_eta
from tests.test_reliability import SIZE, FakeSource, Handler, S, server  # noqa: F401

GB, MB = 10 ** 9, 10 ** 6


def T(size, speed=0.0, status="downloading", done=0):
    return Task(name="a", dest="/x/a", size=size, source={"id": "a"}, status=status, done_bytes=done,
                speed=speed, pace=speed, pace_n=5)


def test_total_is_never_shorter_than_one_file():
    """40.8GB 와 5.5GB 를 같이 받으면 큰 파일은 40분, 전체는 23분으로 나왔음."""
    big, small = T(int(40.8 * GB), 17 * MB), T(int(5.5 * GB), 17 * MB)
    assert eta(big) == pytest.approx(2400)
    assert total_eta([big, small]) == eta(big)


def test_waiting_files_take_the_free_place():
    a, b, c = T(100 * MB, 10 * MB), T(20 * MB, 10 * MB), T(50 * MB, status="queued")
    assert total_eta([a, b, c]) == pytest.approx(10)          # b(2초) 자리에 c(5초): a 가 끝나기 전에 끝남
    assert total_eta([a, b, c, T(80 * MB, status="queued")]) == pytest.approx(15)
    many = [T(10 * MB, status="queued") for _ in range(3000)]
    assert total_eta([a, b] + many) == pytest.approx(1506)


def test_unknown_speed():
    assert total_eta([T(5 * MB, status="starting"), T(5 * MB, status="queued")]) is None and total_eta([]) is None
    assert eta(T(None, 5 * MB)) is None and eta(T(5 * MB, 5 * MB, status="paused")) is None
    assert total_eta([T(50 * MB, 10 * MB), T(100 * MB, status="starting")]) == pytest.approx(10)


def test_window_shows_matching_times(win):
    for i, t in enumerate((T(int(40.8 * GB), 17 * MB), T(int(5.5 * GB), 17 * MB))):
        t.uid = str(i)
        win.svc.manager.tasks.append(t)
    win._refresh_downloads()
    rows = [win.dl.topLevelItem(i).text(4) for i in range(2)]
    assert "40분 00초" in rows and "약 40분 00초 남음" in win.total_lbl.text()


def test_time_left_is_steady_while_downloading(server, tmp_path):  # noqa: F811
    """실제로 받는 동안: 남은 시간이 진짜 남은 시간과 맞고, 전체와 파일의 시간이 같다."""
    import time
    Handler.delay, Handler.fail_every = 0, 0
    m = DownloadManager(S(), lambda t: FakeSource(server), tmp_path / "q.json")
    m.limiter = RateLimiter(lambda: 6e6)
    t = Task(name="a.bin", dest=str(tmp_path / "a.bin"), source={"id": "a"}, size=SIZE)
    try:
        m.add([t])
        seen, end = [], time.monotonic() + 40
        while t.status != "done" and time.monotonic() < end:
            if t.pace_n >= 4 and (sec := eta(t)):
                seen.append((time.monotonic(), sec))
            time.sleep(0.2)
        fin = time.monotonic()
        assert t.status == "done" and len(seen) >= 5 and t.pace == 0.0 and t.pace_n == 0
        mid = seen[len(seen) // 2]
        assert mid[1] == pytest.approx(fin - mid[0], abs=2.5)
    finally:
        m.shutdown()
