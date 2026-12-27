"""0.17: 디버깅에서 찾은 문제들. 하나하나 0.16.1 에서 재현한 뒤 고쳤다."""
import hashlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

import drivepull.drive as D
import drivepull.engine as E
from drivepull.engine import (DownloadManager, NetworkError, QuotaExceeded, SegmentedDownload, Task, TransientError)
from tests.test_engine import DATA, MD5, SIZE, FakeSource, Handler
from tests.test_engine import server  # noqa: F401


@pytest.fixture(autouse=True)
def reset():
    yield
    Handler.delay = 0.0
    Handler.fail_every = 0


class S:
    concurrent_files = 2
    connections_per_file = 4
    verify_md5 = True
    quota_copy_fallback = True
    auto_connections = False
    speed_limit_mb = 0
    small_parallel = False
    unzip = False


class Src(FakeSource):
    min_split = 1 << 20


def wait(cond, sec=15.0):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def task(tmp, name="a.mov", **k):
    k.setdefault("md5", MD5)
    k.setdefault("size", SIZE)
    return Task(name=name, dest=str(tmp / "out" / name), source={"id": name}, **k)


def leftovers(tmp):
    d = tmp / "out"
    return sorted(n for n in os.listdir(d) if E.PART_SUFFIX in n) if d.exists() else []


# ---------------------------------------------------------------- 구글 제한 → 내 드라이브 사본
def test_quota_copy_works_when_a_running_connection_hits_the_limit(server, tmp_path):  # noqa: F811
    """크기를 아는 파일은 제한 응답을 연결 스레드가 받는다. 그때 켜진 '멈춤' 신호가 남아서, 사본을 만들고도
    바로 '일시정지'로 끝났음 (큰 파일에서는 이 기능이 한 번도 작동하지 않았음)."""
    class Limited(Src):
        def open(self, *a):
            raise QuotaExceeded("할당량 초과")
    made = []
    m = DownloadManager(S(), lambda t: Limited(server), None, lambda t, e: made.append(t.name) or Src(server))
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.status not in ("queued", "starting", "downloading", "verifying"))
    assert (t.status, t.verified, made) == ("done", True, ["a.mov"])
    m.shutdown()


# ---------------------------------------------------------------- 종료, 일시정지
def test_closing_does_not_start_the_next_files(server, tmp_path):  # noqa: F811
    """앱을 끄느라 받던 파일을 멈추면 빈자리에 대기하던 파일이 새로 시작됐고, '삭제하고 종료'를 골라도 그 조각이 남았음."""
    Handler.delay = 0.05
    started = []
    m = DownloadManager(S(), lambda t: started.append(t.name) or Src(server), tmp_path / "q.json")
    ts = [task(tmp_path, f"{i}.mov") for i in range(6)]
    m.add(ts)
    assert wait(lambda: sum(t.done_bytes > 0 for t in ts) == 2)
    m.shutdown()
    time.sleep(0.5)
    assert len(started) == 2
    m.discard_unfinished()
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize("action, left", [("remove", []), ("pause", ["paused"]), ("cancel", ["canceled"]),
                                          (None, ["queued"])])
def test_last_click_before_closing_is_kept(server, tmp_path, action, left):  # noqa: F811
    """삭제·일시정지·취소를 누르고 바로 앱을 꺼도 그대로 지킨다 (다음에 켜면 되살아나서 다시 받았음)."""
    Handler.delay = 0.05
    m = DownloadManager(S(), lambda t: Src(server), tmp_path / "q.json")
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.done_bytes > 0)
    if action:
        getattr(m, action)([t.uid])
    m.shutdown()
    assert [d["status"] for d in json.loads((tmp_path / "q.json").read_text(encoding="utf-8"))] == left
    assert bool(leftovers(tmp_path)) == (action in ("pause", None))


def test_resume_right_after_pause(server, tmp_path):  # noqa: F811
    """일시정지를 누르고 연결이 다 멈추기 전에 재개를 누르면 무시되고 멈춰 있었음."""
    Handler.delay = 0.03
    m = DownloadManager(S(), lambda t: Src(server), None)
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.done_bytes > 0)
    m.pause([t.uid])
    m.resume([t.uid])
    Handler.delay = 0
    assert wait(lambda: t.status == "done")
    m.shutdown()


@pytest.mark.parametrize("action", ["remove", "cancel", "pause"])
def test_adding_again_right_after_removing(server, tmp_path, action):  # noqa: F811
    """받던 파일을 삭제하고 바로 다시 추가하면, 멈추는 중인 작업 때문에 추가가 무시되고 목록에서 사라졌음."""
    Handler.delay = 0.03
    m = DownloadManager(S(), lambda t: Src(server), None)
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.done_bytes > 0)
    getattr(m, action)([t.uid])
    assert m.add([task(tmp_path)]) == 1
    Handler.delay = 0
    assert wait(lambda: [x.status for x in m.snapshot()] == ["done"])
    m.shutdown()


def test_scheduler_survives_an_error(server, tmp_path, monkeypatch):  # noqa: F811
    """대기열을 돌리는 스레드가 오류로 죽으면 앱을 다시 켤 때까지 아무것도 받지 않는다."""
    m = DownloadManager(S(), lambda t: Src(server), None)
    real, bad = m._start_queued, [2]

    def flaky(*a):
        if bad[0]:
            bad[0] -= 1
            raise RuntimeError("can't start new thread")
        return real(*a)
    monkeypatch.setattr(m, "_start_queued", flaky)
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.status == "done")
    m.shutdown()


# ---------------------------------------------------------------- 이름과 크기가 같은 다른 파일
def test_same_name_and_size_but_different_content_is_downloaded(server, tmp_path):  # noqa: F811
    """WAV·LUT·DPX 는 새 버전도 크기가 똑같다. 크기만 보고 '이미 있음'으로 건너뛰어서 예전 버전이 남았음."""
    (tmp_path / "out").mkdir()
    old = tmp_path / "out" / "mix.wav"
    old.write_bytes(b"\0" * SIZE)
    m = DownloadManager(S(), lambda t: Src(server), None)
    t = task(tmp_path, "mix.wav")
    m.add([t])
    assert wait(lambda: t.status == "done")
    assert t.dest.endswith("mix (1).wav") and hashlib.md5(open(t.dest, "rb").read()).hexdigest() == MD5
    assert old.read_bytes() == b"\0" * SIZE                    # 원래 있던 파일은 건드리지 않음
    m.shutdown()


def test_really_same_file_is_still_skipped(server, tmp_path, monkeypatch):  # noqa: F811
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "a.mov").write_bytes(DATA)
    m = DownloadManager(S(), lambda t: Src(server), None)
    t = task(tmp_path)
    m.add([t])
    assert wait(lambda: t.status == "skipped") and t.verified
    # 이 앱으로 받은 기록이 있으면 다시 읽어 보지도 않음 (40GB 파일을 매번 읽지 않게)
    m.known = lambda t: True
    monkeypatch.setattr(E, "md5_file", lambda *a, **k: pytest.fail("읽을 필요 없음"))
    u = task(tmp_path, "a.mov")
    u.source = {"id": "a2"}
    m.add([u])
    assert u.status == "skipped"
    m.shutdown()


# ---------------------------------------------------------------- 정전
def _crashed(tmp_path, **state):
    """받는 도중에 PC 가 꺼진 상태: 기록은 거의 다 받았다고 하지만 디스크에는 절반만 적혀 있음."""
    t = task(tmp_path, md5=None)
    os.makedirs(os.path.dirname(t.dest))
    half = SIZE // 2
    with open(t.part_path, "wb") as f:
        f.write(DATA[:half] + b"\0" * (SIZE - half))
    st = {"id": "a.mov", "size": SIZE, "segments": [[0, SIZE - 1, SIZE - 1000]], **state}
    with open(t.state_path, "w") as f:
        json.dump(st, f)
    return t


@pytest.mark.parametrize("old, least", [([[0, SIZE - 1, SIZE // 3]], SIZE // 2), (None, SIZE)])
def test_power_loss_does_not_leave_zeros_in_the_file(server, tmp_path, old, least):  # noqa: F811
    """정전되면 마지막 몇 초 동안 받은 데이터는 디스크에 적히지 못한다. 그대로 이어받으면 그 자리가 0 으로 채워진 채
    '완료'가 됐음 (로그인 없이 받으면 검사값도 없어서 알 수 없음). 확실히 적힌 위치부터 다시 받아야 한다."""
    t = _crashed(tmp_path, boot=E.boot_time() - 5000, old=old)
    dl = SegmentedDownload(t, Src(server), 4, threading.Event())
    assert dl.run() is True and open(t.dest, "rb").read() == DATA
    assert dl.counter >= least


def test_app_crash_or_clean_pause_keeps_everything(server, tmp_path):  # noqa: F811
    """PC 는 그대로인데 앱만 꺼졌거나, 멈출 때 디스크에 다 적은 걸 확인했으면 받은 만큼 그대로 이어받는다."""
    for i, st in enumerate(({"boot": E.boot_time(), "old": None}, {"boot": E.boot_time() - 5000, "flushed": True},
                            {})):                             # 마지막: 0.16 까지의 기록 형식
        d = tmp_path / str(i)
        d.mkdir()
        t = _crashed(d, **st)
        dl = SegmentedDownload(t, Src(server), 4, threading.Event())
        dl.size = SIZE
        assert dl._load_state(SIZE) and dl.done_bytes() == SIZE - 1000, st


def test_state_remembers_a_position_from_a_minute_ago(server, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(E, "SETTLE", 0.5)
    Handler.delay = 0.05
    t = task(tmp_path)
    stop = threading.Event()
    dl = SegmentedDownload(t, Src(server), 2, stop)
    real = dl._save_state
    seen = []

    def save(flushed=False):
        real(flushed)
        st = json.load(open(t.state_path))
        pos = lambda segs: sum(p - a for a, _b, p in segs)    # noqa: E731
        seen.append((pos(st["segments"]), pos(st["old"]) if st["old"] else None, st.get("flushed", False)))
    dl._save_state = save
    threading.Timer(2.5, stop.set).start()
    assert dl.run() is False
    assert seen[0][1] is None                                 # 방금 시작: 확실한 위치가 아직 없음
    assert any(old is not None and old <= now for now, old, _ in seen)
    assert seen[-1][2] is True                                # 멈출 때는 디스크에 다 적고 표시
    Handler.delay = 0
    assert SegmentedDownload(t, Src(server), 4, threading.Event()).run() is True
    assert open(t.dest, "rb").read() == DATA


# ---------------------------------------------------------------- 드라이브에서 바뀐 파일
def test_file_changed_in_drive_after_listing(server, tmp_path):  # noqa: F811
    """대기열에 있는 동안 드라이브의 파일이 바뀌면 (크기·검사값이 다름) 다시 시도해도 계속 같은 오류가 났음."""
    def factory(t):
        t.md5 = t.md5 or MD5                                  # Service 가 새 검사값을 읽어 옴
        return Src(server)
    for small in (False, True):
        class S2(S):
            small_parallel = small
        m = DownloadManager(S2(), factory, None)
        d = tmp_path / str(small)
        t = task(d, size=SIZE - 777, md5="0" * 32)            # 크기가 바뀜
        if small:
            m._is_small = lambda t: True
        u = task(d, "b.mov", md5="1" * 32)                    # 크기는 같고 내용만 바뀜
        m.add([t, u])
        assert wait(lambda: t.status == "done" and u.status == "done"), (t.status, t.error, u.status, u.error)
        assert t.size == SIZE and t.verified and u.verified
        m.shutdown()


def test_small_file_changed_in_drive(server, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(E, "SMALL_FILE", 64 << 20)
    t = task(tmp_path, size=SIZE - 5, md5=None)
    dl = SegmentedDownload(t, Src(server), 4, threading.Event(), small=True)
    with pytest.raises(E.SourceChanged) as e:
        dl.run()
    assert e.value.size == SIZE


def test_connections_ending_at_the_same_moment(server, tmp_path, monkeypatch):  # noqa: F811
    """마지막 연결들이 한꺼번에 끝나는 순간을 잘못 보면 다 받고도 'list index out of range' 오류로 끝났음."""
    real = threading.Thread.is_alive
    asked = {}

    def is_alive(self):
        """스레드마다 두 번째 물어볼 때는 이미 끝나 있는 것처럼 (그 사이에 끝난 경우를 흉내)."""
        if getattr(self, "_target", None) is None or "_worker" not in getattr(self._target, "__name__", ""):
            return real(self)
        asked[id(self)] = asked.get(id(self), 0) + 1
        if asked[id(self)] % 2 == 0:
            self.join()
        return real(self)
    monkeypatch.setattr(threading.Thread, "is_alive", is_alive)
    t = task(tmp_path)
    assert SegmentedDownload(t, Src(server), 1, threading.Event()).run() is True


def test_damaged_download_retries_once_then_reports(server, tmp_path):  # noqa: F811
    n = []
    m = DownloadManager(S(), lambda t: n.append(1) or Src(server), None)
    t = task(tmp_path, md5="f" * 32)
    m.add([t])
    assert wait(lambda: t.status == "error")
    assert len(n) == 2 and "MD5" in t.error and t.done_bytes == 0 and t.md5 == "f" * 32
    assert leftovers(tmp_path) == []
    m.shutdown()


# ---------------------------------------------------------------- 서버 응답
class Odd(BaseHTTPRequestHandler):
    """구간 요청을 무시하거나, 빈 응답을 주거나, 오류를 내는 서버."""
    mode = "whole"
    hits = 0
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        Odd.hits += 1
        body, code, extra = DATA[:5 << 20], 200, {}
        if Odd.mode == "empty":
            a, b = self.headers["Range"].split("=")[1].split("-")
            code, body = 206, b""
            extra = {"Content-Range": f"bytes {a}-{b}/{5 << 20}"}
        elif Odd.mode == "html file":
            extra = {"Content-Type": "text/html; charset=utf-8", "Content-Disposition": 'attachment; filename="report.html"'}
        elif Odd.mode == "html page":
            extra = {"Content-Type": "text/html; charset=utf-8"}
            body = b"<title>Sorry</title>"
        elif Odd.mode == "denied":
            code, body, extra = 403, b"no", {"Content-Type": "text/plain"}
        elif Odd.mode == "busy":
            code, body = 503, b""
        self.send_response(code)
        for k, v in extra.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


@pytest.fixture()
def odd():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Odd)
    srv.handle_error = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Odd.hits = 0
    yield f"http://127.0.0.1:{srv.server_address[1]}/f"
    srv.shutdown()


def test_server_that_ignores_ranges_falls_back_to_one_connection(odd, tmp_path):
    Odd.mode = "whole"
    t = task(tmp_path, size=5 << 20, md5=hashlib.md5(DATA[:5 << 20]).hexdigest())
    assert SegmentedDownload(t, Src(odd), 4, threading.Event()).run() is True
    assert open(t.dest, "rb").read() == DATA[:5 << 20] and "단일 연결" in t.note


def test_empty_answers_are_not_hammered(odd, tmp_path):
    """빈 응답이 오면 쉬지도 않고 끝없이 다시 요청했음."""
    Odd.mode = "empty"
    t = task(tmp_path, size=5 << 20, md5=None)
    stop = threading.Event()
    threading.Timer(1.5, stop.set).start()
    assert SegmentedDownload(t, Src(odd), 1, stop).run() is False
    assert Odd.hits <= 4, Odd.hits


def test_html_file_can_be_downloaded_from_a_public_link(odd, monkeypatch):
    """받으려는 파일이 .html 이면 구글의 안내 페이지로 착각해서 '요청 제한'으로 보고 끝없이 기다렸음."""
    monkeypatch.setattr(D, "USERCONTENT", odd)
    monkeypatch.setattr(D, "_save_unknown_page", lambda *a: None)
    Odd.mode = "html file"
    r = D.PublicSource("x" * 12).open(E.make_session(), None, None)
    assert r.status_code == 200 and D._probe_from_response(r).filename == "report.html"
    r.close()
    Odd.mode = "html page"
    with pytest.raises(TransientError):
        D.PublicSource("x" * 12).open(E.make_session(), None, None)
    Odd.mode = "denied"                                       # 오류 내용이 파일로 저장되면 안 됨
    with pytest.raises(TransientError):
        D.PublicSource("x" * 12).open(E.make_session(), None, None)


def test_api_download_does_not_block_pausing_when_offline(monkeypatch):
    """인터넷이 끊기면 다운로드 요청 하나가 안에서 6번까지 다시 시도해서, 그동안 일시정지·종료가 먹지 않았음."""
    n = []

    class Sess:
        def request(self, *a, **k):
            n.append(1)
            raise requests.ConnectionError("끊김")
    began = time.monotonic()
    with pytest.raises(TransientError) as e:
        D.DriveAPI(None, "KEY").request("GET", "/files/x", session=Sess(), stream=True)
    assert e.value.conn and len(n) == 2 and time.monotonic() - began < 3


# ---------------------------------------------------------------- 목록
class Api:
    """상위 폴더를 가리키는 바로가기와, 읽을 때 오류가 나는 하위 폴더가 있는 드라이브."""
    usable = True

    def __init__(self):
        self.calls = 0

    def get(self, fid, rk=""):
        if fid == "flaky_target":
            raise TransientError("요청 제한 (429)")
        return {"id": fid, "name": fid, "mimeType": D.FOLDER_MIME}

    def children(self, fid, rk=""):
        self.calls += 1
        assert self.calls < 50, "끝나지 않음"
        if fid == "broken":
            raise TransientError("구글 서버 오류 (500)")
        if fid == "sub":
            return [{"id": "f2", "name": "b.mov", "size": "2"},
                    {"id": "s", "name": "위로", "mimeType": D.SHORTCUT_MIME, "shortcutDetails": {"targetId": "root"}}]
        return [{"id": "f1", "name": "a.mov", "size": "1"},
                {"id": "sub", "name": "sub", "mimeType": D.FOLDER_MIME},
                {"id": "broken", "name": "broken", "mimeType": D.FOLDER_MIME}]


def test_shortcut_to_a_parent_folder_does_not_loop_forever():
    api = Api()
    root = D.list_api(api, D.DriveLink("folder", "root"))
    assert sorted(f.name for f in root.walk_files()) == ["a.mov", "b.mov"] and api.calls == 3


def test_one_unreadable_folder_does_not_lose_the_whole_list():
    root = D.list_api(Api(), D.DriveLink("folder", "root"))
    assert [(f.name, f.failed) for f in root.failed_folders()] == [("broken", "구글 서버 오류 (500)")]


PAGE = ('<title>폴더</title><div class="flip-entry" id="entry-{0}"><a href="https://drive.google.com/drive/folders/{0}">'
        '<div class="flip-entry-title">{0}</div></a></div>')


def _pages(monkeypatch, answers):
    asked = []

    class R:
        url = "https://drive.google.com/embeddedfolderview"

        def __init__(self, code, text=""):
            self.status_code, self.text = code, text

    class Sess:
        def get(self, url, params, timeout):
            asked.append(params["id"])
            a = answers(params["id"], asked.count(params["id"]))
            if isinstance(a, Exception):
                raise a
            return R(*a)
    monkeypatch.setattr(D, "make_session", Sess)
    monkeypatch.setattr(D, "PAGE_WAITS", (0.01, 0.01))
    return asked


def test_public_listing_retries_and_explains(monkeypatch):
    """구글이 잠깐 막거나 인터넷이 한 번 끊겨도 '공개 폴더가 아닙니다'라고 했음."""
    asked = _pages(monkeypatch, lambda fid, n: (429,) if n == 1 else requests.ConnectionError("x") if n == 2
                   else (200, "<title>폴더</title>"))
    assert D.list_public(D.DriveLink("folder", "root")).name == "폴더" and len(asked) == 3
    _pages(monkeypatch, lambda fid, n: (429,))
    with pytest.raises(E.DownloadError, match="잠깐 막았어요"):
        D.list_public(D.DriveLink("folder", "root"))
    _pages(monkeypatch, lambda fid, n: (403,))
    with pytest.raises(E.DownloadError, match="공개 폴더가 아닙니다"):
        D.list_public(D.DriveLink("folder", "root"))


def test_public_listing_loops_and_broken_folders(monkeypatch):
    kids = {"rootrootroot": "childchild", "childchild": "rootrootroot"}
    asked = _pages(monkeypatch, lambda fid, n: (200, PAGE.format(kids[fid])))
    D.list_public(D.DriveLink("folder", "rootrootroot"))
    assert asked == ["rootrootroot", "childchild"]
    _pages(monkeypatch, lambda fid, n: (200, PAGE.format("childchild")) if fid == "rootrootroot" else (500,))
    root = D.list_public(D.DriveLink("folder", "rootrootroot"))
    assert [f.name for f in root.failed_folders()] == ["childchild"]


def test_links_without_https_and_with_trailing_marks():
    fid = "1AbCdEfGhIjKlMnOp"
    ids = lambda s: [(x.kind, x.id) for x in D.parse_links(s)]  # noqa: E731
    assert ids(f"drive.google.com/drive/folders/{fid}?usp=sharing") == [("folder", fid)]
    assert ids(f"여기요 drive.google.com/file/d/{fid}/view 확인 부탁드려요") == [("file", fid)]
    assert ids(f"(https://drive.google.com/open?id={fid}).") == [("unknown", fid)]
    assert ids("https://evil.example/drive.google.com/drive/folders/" + fid) == []


# ---------------------------------------------------------------- 저장 위치, 이름 바꾸기
def test_existing_files_are_checked_with_one_folder_read(tmp_path, monkeypatch):
    """NAS 에 수천 개를 넣을 때 파일마다 있는지 물어보느라 화면이 멈췄음."""
    out = tmp_path / "out"
    out.mkdir()
    for i in range(0, 300, 2):
        (out / f"{i}.jpg").write_bytes(b"x" * 10)
    asked = []
    real = os.path.getsize
    monkeypatch.setattr(os.path, "getsize", lambda p: asked.append(p) or real(p))
    m = DownloadManager(S(), lambda t: None, None)
    m.hold = True
    ts = [Task(name=f"{i}.jpg", dest=str(out / f"{i}.jpg"), source={"id": str(i)}, size=10) for i in range(300)]
    assert m.add(ts) == 300 and not asked
    assert [t.status for t in ts] == ["skipped", "queued"] * 150
    m.shutdown()


def test_unreachable_storage_is_asked_only_once(monkeypatch):
    n = []

    def scandir(p):
        n.append(p)
        raise OSError(64, "네트워크 이름을 더 이상 사용할 수 없음")
    monkeypatch.setattr(E.os, "scandir", scandir)
    monkeypatch.setattr(E.os.path, "splitdrive", lambda p: ("Y:", p))
    paths = [f"/nas/{d}/{i}.mov" for d in range(20) for i in range(10)]
    ls = E.Listing(paths)
    assert all(ls.size(p) is None for p in paths) and len(n) == 1


def test_rename_waits_for_a_file_held_by_another_program(tmp_path, monkeypatch):
    """Windows: 다 받은 파일을 백신이 검사하느라 잡고 있으면 이름을 바꾸지 못해서 오류로 끝났음."""
    monkeypatch.setattr(E, "RENAME_WAITS", (0.01,) * 4)
    (tmp_path / "a").write_text("1")
    real, busy = os.replace, [3]

    def replace(a, b):
        if busy[0]:
            busy[0] -= 1
            raise PermissionError(13, "사용 중")
        return real(a, b)
    monkeypatch.setattr(E.os, "replace", replace)
    E.replace_file(str(tmp_path / "a"), str(tmp_path / "b"), lambda a, b: E.os.replace(a, b))
    assert (tmp_path / "b").read_text() == "1"
    busy[0] = 99
    with pytest.raises(PermissionError):
        E.replace_file(str(tmp_path / "b"), str(tmp_path / "c"), lambda a, b: E.os.replace(a, b))


# ---------------------------------------------------------------- 설정, 감시
@pytest.mark.parametrize("text", ["[]", "null", "", '{"connections_per_file": null, "extra": null}',
                                  '{"extra": {"recent_dirs": 3, "recent_links": "x"}, "concurrent_files": "x"}',
                                  '{"unzip": 0, "speed_limit_mb": NaN, "accent": 5}'])
def test_app_opens_with_a_broken_settings_file(tmp_path, monkeypatch, text):
    import drivepull.config as C
    monkeypatch.setattr(C, "SETTINGS_PATH", tmp_path / "settings.json")
    (tmp_path / "settings.json").write_text(text)
    s = C.Settings.load()
    assert (s.connections_per_file, s.concurrent_files, s.speed_limit_mb, s.unzip, s.accent) == (16, 3, 0, True, "blue")
    s.save()
    assert C.Settings.load() == s


def test_failing_to_save_settings_is_not_fatal(tmp_path, monkeypatch):
    import drivepull.config as C
    monkeypatch.setattr(C, "SETTINGS_PATH", tmp_path / "없는 폴더" / "settings.json")
    C.Settings().save()


def test_watch_can_be_saved_while_it_is_checking(tmp_path):
    """확인하는 스레드가 목록을 고치는 동안 화면에서 저장하면 'dictionary changed size' 오류가 났음."""
    from drivepull.watch import Watcher

    class Hist:
        def state(self, it):
            return ""

    class Mgr:
        def snapshot(self):
            return []
    n = [0]

    def lister(link):
        n[0] += 1
        kids = [D.DriveItem(f"{n[0]}_{i}", f"{i}.mov", size=1) for i in range(300)]
        bad = D.DriveItem("bad", "못 읽는 폴더", is_folder=True, failed="구글 서버 오류")
        return D.DriveItem("r", "r", is_folder=True, children=kids + [bad])

    class St:
        watch_minutes = 10
    w = Watcher(St(), tmp_path / "w.json", lister, lambda *a: 0, Hist(), Mgr())
    x = w.add("n", [D.DriveLink("folder", "r")], "/x", True, True, lister(None), include_existing=False)
    errors, stop = [], threading.Event()

    def saver():
        while not stop.is_set():
            try:
                w.save()
            except RuntimeError as e:
                errors.append(e)
            time.sleep(0.002)
    th = threading.Thread(target=saver)
    th.start()
    for _ in range(25):
        w.check(x)
    stop.set()
    th.join()
    assert not errors and len(x.known) == 300 * 26
    assert "읽지 못함" in x.last_error                      # 일부 폴더를 못 읽은 것도 화면에 보임


# ---------------------------------------------------------------- 로그인 만료
@pytest.fixture()
def svc(tmp_path, monkeypatch):
    import drivepull.service as SV
    from drivepull.config import Settings
    for n in ("QUEUE_PATH", "HISTORY_PATH", "COPIES_PATH", "WATCH_PATH"):
        monkeypatch.setattr(SV, n, tmp_path / f"{n}.json")
    monkeypatch.setattr(Settings, "save", lambda self: None)
    s = SV.Service(Settings())
    yield s
    s.shutdown()


def test_expired_login_still_downloads_public_files(server, svc, tmp_path, monkeypatch):  # noqa: F811
    """받는 도중에 로그인이 만료되면 공개 파일까지 전부 오류로 멈췄음. 공개 링크로 받을 수 있으면 이어서 받는다."""
    from drivepull.auth import LoginExpired

    class Creds:
        token = "t"
    svc.auth.creds = Creds()

    def headers():
        svc.auth.expired = True
        raise LoginExpired()
    monkeypatch.setattr(svc.auth, "headers", headers)
    monkeypatch.setattr(D.PublicSource, "open", lambda self, sess, a, b: FakeSource(server).open(sess, a, b))
    t = task(tmp_path)
    t.source = {"id": "a", "mode": "api"}
    svc.settings.small_parallel = False
    svc.manager.add([t])
    assert wait(lambda: t.status in ("done", "error")) and (t.status, t.error) == ("done", "")
    assert not svc.api().usable and svc.api().signed_in is False
    assert D.DriveAPI(svc.auth, "KEY")._params({}) == {"key": "KEY"} and D.DriveAPI(svc.auth, "KEY")._headers() == {}


def test_history_tells_if_the_file_on_disk_is_the_same(svc, tmp_path):
    t = task(tmp_path)
    assert not svc._known(t)
    svc.history.record(t)
    assert svc._known(t)
    other = task(tmp_path / "다른 곳")
    assert not svc._known(other)
    t.md5 = "0" * 32
    assert not svc._known(t)


def test_net_error_kinds():
    assert isinstance(E.net_error(TransientError("x", conn=True)), NetworkError)
