"""실제 Windows 네트워크 공유(SMB)에 받아 본다. CI 의 Windows 에서만 (공유를 만들려면 관리자 권한 필요)."""
import hashlib
import os
import subprocess
import sys
import threading

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32" or not os.environ.get("CI"), reason="Windows CI 전용")


def ps(cmd: str):
    return subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True)


@pytest.fixture(scope="module")
def share(tmp_path_factory):
    root = tmp_path_factory.mktemp("share")
    r = ps(f"New-SmbShare -Name dptest -Path '{root}' -FullAccess Everyone | Out-Null")
    assert r.returncode == 0, r.stderr
    unc = r"\\localhost\dptest"
    assert os.path.isdir(unc), "공유에 접근할 수 없음"
    yield unc, root
    ps("Remove-SmbShare -Name dptest -Force")


def test_network_paths_are_recognized(share):
    from drivepull import disk
    from drivepull.engine import disk_is_hdd
    unc, root = share
    assert disk.is_network_path(unc + r"\a\b.mov") and not disk.is_network_path(str(root))
    assert disk_is_hdd(unc + r"\a.mov") is None and disk.free_bytes(unc + r"\없는 폴더\a.mov")
    letter = next(c for c in "ZYXWV" if not os.path.exists(c + ":\\"))
    assert subprocess.run(["net", "use", letter + ":", unc], capture_output=True).returncode == 0
    try:
        assert disk.is_network_path(letter + r":\프로젝트\a.mov")       # 드라이브 문자로 연결한 NAS
    finally:
        subprocess.run(["net", "use", letter + ":", "/delete", "/y"], capture_output=True)


@pytest.mark.parametrize("via_local", [False, True])
def test_download_to_share(share, tmp_path, via_local):
    from drivepull.engine import SegmentedDownload, Task
    from tests.test_engine import MD5, SIZE, FakeSource, Handler, ThreadingHTTPServer
    Handler.delay, Handler.fail_every = 0, 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.handle_error = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        unc, root = share
        name = "임시 폴더 거침" if via_local else "바로"
        t = Task(name="f.bin", dest=rf"{unc}\{name}\f.bin", source={"id": "x"}, size=SIZE, md5=MD5,
                 stage=str(tmp_path / "stage") if via_local else "")
        seen = []
        dl = SegmentedDownload(t, FakeSource(f"http://127.0.0.1:{srv.server_address[1]}/f"), 8, threading.Event(),
                               status_cb=seen.append)
        assert dl.run() is True
        got = root / name / "f.bin"
        assert hashlib.md5(got.read_bytes()).hexdigest() == MD5 and t.verified
        assert os.listdir(root / name) == ["f.bin"]                    # 임시 파일이 남지 않음
        assert seen == (["downloading", "moving"] if via_local else ["downloading", "verifying"])
        print(f"SMB {'staged' if via_local else 'direct'}: disk wait "
              f"{100 * dl.disk_time / (dl.disk_time + dl.net_time):.0f}% of {dl.disk_time + dl.net_time:.1f}s")
    finally:
        srv.shutdown()


def _serve():
    from tests.test_engine import Handler, ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.handle_error = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/f"


def test_direct_download_confirms_data_reached_the_share(share, monkeypatch):
    """NAS 에 바로 받을 때: 진행 상태를 기록하기 전에 NAS 에 적혔는지 확인(fsync)한다."""
    import drivepull.engine as E
    from drivepull.engine import SegmentedDownload, Task
    from tests.test_engine import MD5, SIZE, FakeSource, Handler
    Handler.delay, Handler.fail_every = 0.05, 0
    monkeypatch.setattr(E, "SYNC_INTERVAL", 0.4)
    synced = []
    real = os.fsync
    monkeypatch.setattr(E.os, "fsync", lambda fd: (synced.append(1), real(fd))[1])
    srv, url = _serve()
    try:
        unc, root = share
        t = Task(name="f.bin", dest=rf"{unc}\확인\f.bin", source={"id": "x"}, size=SIZE, md5=MD5)
        dl = SegmentedDownload(t, FakeSource(url), 4, threading.Event())
        assert dl.sync and dl.run() is True
        assert len(synced) >= 2 and not dl.lost
        assert hashlib.md5((root / "확인" / "f.bin").read_bytes()).hexdigest() == MD5
        print(f"SMB sync: {len(synced)} flushes, last took {dl._sync_cost * 1000:.0f} ms")
    finally:
        Handler.delay = 0
        srv.shutdown()


@pytest.mark.parametrize("with_md5", [True, False])
def test_share_disappears_mid_download_then_comes_back(share, tmp_path, monkeypatch, with_md5):
    """받는 도중 공유가 사라졌다가 돌아옴: 오류로 끝나지 않고 기다렸다가 이어받고, 파일은 멀쩡해야 한다.
    with_md5=False 는 구글이 검사값을 주지 않는 경우(로그인 없는 공개 링크): 앱이 손상을 알아챌 방법이 없으므로
    끊기는 순간 NAS 에 못 간 부분을 다시 받도록 한 처리가 맞는지 여기서 직접 비교한다."""
    import json
    import time

    import drivepull.engine as E
    from drivepull.engine import DownloadManager, Task
    from tests.test_engine import MD5, SIZE, FakeSource, Handler
    from tests.test_reliability import S, wait
    unc, root = share
    Handler.delay, Handler.fail_every = 0.12, 0
    monkeypatch.setattr(E, "SYNC_INTERVAL", 0.4)
    monkeypatch.setattr(E, "NET_WAITS", (2.0, 3.0))
    srv, url = _serve()
    m = DownloadManager(S(), lambda t: FakeSource(url), tmp_path / "q.json")
    sub = "끊김_md5" if with_md5 else "끊김"
    t = Task(name="f.bin", dest=rf"{unc}\{sub}\f.bin", source={"id": "x"}, size=SIZE, md5=MD5 if with_md5 else None)
    gone = False
    try:
        m.add([t])

        def recorded():
            try:
                with open(root / sub / "f.bin.drivepull.json", encoding="utf-8") as f:
                    return sum(p - a for a, b, p in json.load(f)["segments"])
            except (OSError, ValueError):
                return 0
        assert wait(lambda: recorded() > 4 << 20, 60), (t.status, t.error)
        Handler.delay = 3                                          # 파워셸이 늦게 뜨는 동안 다 받지 않게
        r = ps("Remove-SmbShare -Name dptest -Force")              # NAS 가 꺼진 상황
        Handler.delay = 0.12
        gone = True
        assert r.returncode == 0, r.stderr
        assert wait(lambda: t.status == "offline", 120), (t.status, t.error)
        print("SMB drop error:", t.error.encode("ascii", "backslashreplace").decode())
        assert t.error.startswith("저장 위치") and t.rewind
        kept = recorded()
        assert 0 < kept < SIZE
        assert wait(lambda: t.net_hits >= 2, 120)                   # 꺼져 있는 동안 다시 시도해도 계속 기다림
        assert t.status in ("offline", "starting", "downloading") and recorded() == kept
        r = ps(f"New-SmbShare -Name dptest -Path '{root}' -FullAccess Everyone | Out-Null")
        gone = False
        assert r.returncode == 0, r.stderr
        Handler.delay = 0
        assert wait(lambda: t.status == "done", 180), (t.status, t.error.encode("ascii", "backslashreplace"))
        got = root / sub / "f.bin"
        assert hashlib.md5(got.read_bytes()).hexdigest() == MD5      # 끊겼던 파일이 손상 없이 완성됨
        assert os.listdir(root / sub) == ["f.bin"] and t.verified == with_md5
        time.sleep(0.2)
    finally:
        Handler.delay = 0
        m.shutdown()
        srv.shutdown()
        if gone:
            ps(f"New-SmbShare -Name dptest -Path '{root}' -FullAccess Everyone | Out-Null")


def test_small_files_and_zip_on_share(share, tmp_path):
    """NAS 에 작은 파일 여러 개 받기, zip 을 NAS 에서 풀고 확인한 뒤 지우기 (한글 이름)."""
    import io
    import zipfile

    from drivepull.engine import DownloadManager, Task
    from tests.test_reliability import wait
    from tests.test_unzip import S, ZipSource
    unc, root = share
    blobs = {f"스틸_{i:03d}.jpg": os.urandom(40_000 + i) for i in range(24)}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in blobs.items():
            z.writestr(f"비하인드 스틸/{name}", data)
    zdata = buf.getvalue()
    tasks = [Task(name=n, dest=rf"{unc}\작은파일\{n}", source={"id": n}, size=len(d), md5=hashlib.md5(d).hexdigest())
             for n, d in blobs.items()]
    zt = Task(name="비하인드 스틸.zip", dest=rf"{unc}\작은파일\비하인드 스틸.zip", source={"id": "zip"}, size=len(zdata),
              md5=hashlib.md5(zdata).hexdigest())
    src = {t.uid: ZipSource(blobs[t.name]) for t in tasks}
    src[zt.uid] = ZipSource(zdata)
    m = DownloadManager(S(), lambda t: src[t.uid], tmp_path / "q.json")
    try:
        m.add(tasks + [zt])
        assert wait(lambda: all(t.status == "done" for t in tasks + [zt]), 120), \
            [(t.status, t.error.encode("ascii", "backslashreplace")) for t in tasks + [zt] if t.status != "done"][:3]
        folder = root / "작은파일"
        for n, d in blobs.items():
            assert (folder / n).read_bytes() == d
            assert (folder / "비하인드 스틸" / n).read_bytes() == d           # zip 에서 푼 것
        assert zt.zip_removed and not (folder / "비하인드 스틸.zip").exists()
        assert sorted(os.listdir(folder)) == sorted(list(blobs) + ["비하인드 스틸"])
    finally:
        m.shutdown()


def test_how_windows_reports_an_unreachable_share(tmp_path):
    """닿지 않는 NAS 와 정말 없는 파일을 구분하는 근거: 파일 열기는 번호 없이 '없음'이라고만 하고, os 함수는 번호를 준다."""
    from drivepull.engine import Listing, StorageError, really_missing, storage_error
    gone = r"\\localhost\no_such_share_dp\a\b.mov"
    with pytest.raises(OSError) as e:
        open(gone, "rb")
    print("open:", repr(e.value), getattr(e.value, "winerror", None))
    assert isinstance(storage_error(e.value), StorageError)
    with pytest.raises(OSError) as e:
        os.stat(gone)
    print("stat:", repr(e.value), e.value.winerror)
    assert e.value.winerror in (3, 53, 67) and not really_missing(gone)
    assert really_missing(str(tmp_path / "없는 파일.mov"))
    many = [rf"\\localhost\no_such_share_dp\d{i}\{k}.mov" for i in range(5) for k in range(5)]
    ls = Listing(many)
    assert all(ls.size(p) is None for p in many) and ls.dead


def test_windows_rename_never_overwrites(tmp_path):
    from drivepull.engine import place_file
    (tmp_path / "new").write_text("new")
    (tmp_path / "a.mov").write_text("mine")
    import drivepull.engine as E
    real, first = E.unique_path, [1]
    E.unique_path = lambda p: p if first and not first.clear() else real(p)
    try:
        got = place_file(str(tmp_path / "new"), str(tmp_path / "a.mov"))
    finally:
        E.unique_path = real
    assert got.endswith("a (1).mov") and (tmp_path / "a.mov").read_text() == "mine"
