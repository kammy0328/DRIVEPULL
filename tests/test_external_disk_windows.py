"""실제 Windows 에서 외장 디스크를 흉내 냄: 가상 디스크(VHD)를 붙이고, 받는 중에 떼었다가 다시 붙인다. (관리자 권한이 있는 CI 에서만)"""
import os
import subprocess
import sys
import time

import pytest

import drivepull.disk as D
import drivepull.engine as E
from drivepull.engine import DownloadManager, Task
from tests.test_engine import DATA, MD5, SIZE, Handler
from tests.test_engine import server  # noqa: F401
from tests.test_fixes017 import S, Src, wait

pytestmark = pytest.mark.skipif(sys.platform != "win32" or not os.environ.get("CI"), reason="Windows CI 전용")


class Vhd:
    def __init__(self, folder, fs, letter):
        self.file, self.fs, self.root = str(folder / f"{fs}.vhdx"), fs, letter + ":\\"
        self.script = folder / "dp.txt"
        self.run(f'create vdisk file="{self.file}" maximum=900 type=expandable', f'select vdisk file="{self.file}"',
                 "attach vdisk", "create partition primary", f"format fs={fs} quick label=DPTEST", f"assign letter={letter}")
        assert wait(lambda: os.path.isdir(self.root), 20)

    def run(self, *lines):
        self.script.write_text("\n".join(lines) + "\n")
        r = subprocess.run(["diskpart", "/s", str(self.script)], capture_output=True)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        assert r.returncode == 0, out[-600:]

    def plug(self):
        self.run(f'select vdisk file="{self.file}"', "attach vdisk")
        assert wait(lambda: os.path.isdir(self.root), 20)

    def unplug(self):
        self.run(f'select vdisk file="{self.file}"', "detach vdisk")


@pytest.fixture(params=[("ntfs", "R"), ("exfat", "S")], ids=["ntfs", "exfat"])
def disk(request, tmp_path):
    d = Vhd(tmp_path, *request.param)
    yield d
    try:
        d.unplug()
    except AssertionError:
        pass
    Handler.delay = 0.0


def test_unplugged_while_downloading(disk, server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(E, "NET_WAITS", (0.5,))
    monkeypatch.setattr(E, "SYNC_INTERVAL", 0.5)
    print("external:", D.is_external(disk.root), "network:", D.is_network_path(disk.root))
    assert D.is_external(disk.root) and not D.is_external(os.environ["SystemDrive"] + "\\x")
    Handler.delay = 0.25             # 디스크를 떼는 데 몇 초 걸릴 때가 있어서, 그 전에 다 받지 않게
    m = DownloadManager(S(), lambda t: Src(server), None)
    t = Task(name="a.mov", dest=disk.root + "촬영\\a.mov", source={"id": "a"}, size=SIZE, md5=MD5)
    m.add([t])
    assert wait(lambda: t.done_bytes > 3 << 20, 60), (t.status, t.error)
    Handler.delay = 3
    disk.unplug()
    Handler.delay = 0.25
    assert wait(lambda: t.status == "offline", 60), (t.status, t.error)
    print("after unplug:", ascii(t.error))
    disk.plug()
    Handler.delay = 0
    assert wait(lambda: t.status == "done", 90), (t.status, t.error)
    with open(t.dest, "rb") as f:
        assert f.read() == DATA
    assert t.verified and os.listdir(disk.root + "촬영") == ["a.mov"]
    m.shutdown()


def test_big_file_starts_at_once(disk):
    """exFAT 는 파일 뒤쪽에 먼저 쓰면 앞을 0 으로 채우느라 멈춘다: 앞에서부터 받도록 False 를 돌려줘야 한다."""
    p, size = disk.root + "big", 500 << 20
    began = time.monotonic()
    sparse = E.preallocate(p, size)
    assert time.monotonic() - began < 3 and sparse == (disk.fs == "ntfs")
    with open(p, "r+b", buffering=0) as f:
        for at in (0, 300 << 20):
            began = time.monotonic()
            f.seek(at)
            f.write(b"x" * (1 << 20))
            print(disk.fs, "write at", at >> 20, "MB:", round(time.monotonic() - began, 2), "s")
    os.remove(p)
