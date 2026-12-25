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
