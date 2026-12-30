"""맥용으로 바꾸면서 고친 것. 아래쪽 절반은 실제 맥에서만 (디스크 이미지를 외장 디스크처럼 붙였다 뗀다)."""
import errno
import os
import shutil
import subprocess
import sys
import threading
import time

import pytest

import drivepull.disk as D
import drivepull.engine as E
from drivepull import mac, updater
from drivepull.engine import DownloadManager, StorageError, Task, storage_error, write_all
from tests.test_engine import DATA, MD5, SIZE, Handler
from tests.test_engine import server  # noqa: F401
from tests.test_fixes017 import S, Src, task, wait

on_mac = pytest.mark.skipif(sys.platform != "darwin", reason="맥 전용")


@pytest.fixture(autouse=True)
def reset():
    yield
    Handler.delay = 0.0
    Handler.fail_every = 0


# ---------------------------------------------------------------- 어디서나
class Short:
    """디스크가 거의 찼을 때처럼 일부만 쓰고 돌아오는 파일."""

    def __init__(self, room):
        self.got, self.room = b"", room

    def write(self, b):
        n = min(len(b), 1000, self.room - len(self.got))
        if n <= 0:
            raise OSError(errno.ENOSPC, "가득 참")
        self.got += bytes(b[:n])
        return n


def test_partial_writes_are_finished():
    """버퍼 없이 연 파일의 write() 는 일부만 쓰고 돌아올 수 있다. 그 개수를 보지 않아서 파일 중간이 0 으로 빌 수 있었음."""
    data = os.urandom(4500)
    f = Short(10_000)
    write_all(f, data)
    assert f.got == data
    f = Short(2500)
    with pytest.raises(OSError):
        write_all(f, data)
    assert data.startswith(f.got)


def test_every_byte_lands_when_the_disk_writes_in_pieces(server, tmp_path, monkeypatch):  # noqa: F811
    real = open

    class Pieces:
        def __init__(self, fh):
            self.fh = fh

        def write(self, b):
            return self.fh.write(b[:70_001])

        def __getattr__(self, n):
            return getattr(self.fh, n)

    monkeypatch.setattr(E, "open", lambda p, mode="r", *a, **k: Pieces(real(p, mode, *a, **k))
                        if k.get("buffering") == 0 else real(p, mode, *a, **k), raising=False)
    t = task(tmp_path, md5=None)
    assert E.SegmentedDownload(t, Src(server), 4, threading.Event()).run() is True
    assert real(t.dest, "rb").read() == DATA


def test_names_are_compared_like_the_mac_does(monkeypatch):
    import unicodedata
    monkeypatch.setattr(E.sys, "platform", "darwin")
    nfd = unicodedata.normalize("NFD", "/v/촬영_A.MOV")
    assert nfd != "/v/촬영_A.MOV" and E.name_key(nfd) == E.name_key("/v/촬영_a.mov")


def test_two_names_for_one_file_on_a_mac(monkeypatch, tmp_path):
    """맥은 A.mov 와 a.MOV 를 같은 파일로 본다: 두 파일이 임시 파일을 같이 쓰면 둘 다 망가진다."""
    monkeypatch.setattr(E, "name_key", lambda p: p.lower())
    m = DownloadManager(S(), lambda t: None, None)
    m.hold = True
    m.add([Task(name="A.mov", dest=str(tmp_path / "A.mov"), size=5, source={"id": "1"}),
           Task(name="a.MOV", dest=str(tmp_path / "a.MOV"), size=6, source={"id": "2"})])
    assert len({t.dest.lower() for t in m.tasks}) == 2
    m.shutdown()


@pytest.fixture()
def unplugged(monkeypatch):
    if os.sep != "/":
        pytest.skip("맥 경로")
    monkeypatch.setattr(D.sys, "platform", "darwin")
    monkeypatch.setattr(mac, "mounts", lambda: [("/", "apfs", True), ("/Volumes/SSD", "exfat", True),
                                                ("/Volumes/NAS", "smbfs", False), ("/Volumes/NAS/안쪽", "smbfs", False)])


def test_knows_which_drive_a_path_is_on(unplugged):
    assert mac.mount_of("/Users/a/b") == ("/", "apfs", True)
    assert mac.mount_of("/Volumes/SSD/x.mov")[1] == "exfat" and mac.mount_of("/Volumes/SSD2/x.mov")[0] == "/"
    assert mac.mount_of("/Volumes/NAS/안쪽/x")[0] == "/Volumes/NAS/안쪽"
    assert D.is_network_path("/Volumes/NAS/a") and not D.is_network_path("/Volumes/SSD/a")
    assert mac.volume_missing("/Volumes/빠짐/a/b.mov") and not mac.volume_missing("/Volumes/SSD/a/b.mov")
    assert not mac.volume_missing("/Users/me/a") and not mac.volume_missing("/Volumes")


def test_unplugged_drive_is_waited_for(unplugged):
    """맥에서 빠진 디스크에 폴더를 만들려고 하면 '권한 없음'이 나온다. 고칠 수 없는 오류로 보면 다시 꽂아도 이어받지 않는다."""
    e = PermissionError(errno.EACCES, "Permission denied", "/Volumes/빠짐/촬영")
    assert isinstance(storage_error(e), StorageError)
    assert not isinstance(storage_error(PermissionError(errno.EACCES, "x", "/Volumes/SSD/촬영")), StorageError)
    assert not E.really_missing("/Volumes/빠짐/a.mov")
    with pytest.raises(StorageError):
        E.SegmentedDownload(Task(name="a", dest="/Volumes/빠짐/a.mov", size=5, source={"id": "a"}), None, 1,
                            threading.Event()).run()


def test_update_picks_the_file_for_this_mac(monkeypatch):
    monkeypatch.setattr(updater.sys, "platform", "darwin")
    data = {"tag_name": "v9.0.0", "html_url": "https://github.com/x", "assets": [
        {"name": n, "browser_download_url": f"https://github.com/{n}", "size": 1, "digest": "sha256:" + "a" * 64}
        for n in ("DRIVEPULL.exe", "DRIVEPULL_Setup.exe", "DRIVEPULL_Mac_AppleSilicon.dmg", "DRIVEPULL_Mac_Intel.dmg")]}
    for kind in ("AppleSilicon", "Intel"):
        monkeypatch.setattr(mac, "arch", lambda k=kind: k)
        assert updater.pick(data, "0.18.0")["name"] == f"DRIVEPULL_Mac_{kind}.dmg"


def test_mac_app_folder(tmp_path, monkeypatch):
    app = tmp_path / "Drivepull.app"
    exe = app / "Contents" / "MacOS" / "Drivepull"
    assert mac.bundle(str(exe)) == str(app) and mac.bundle("/usr/bin/python3") == ""
    exe.parent.mkdir(parents=True)
    assert mac.can_replace(str(app))
    for bad in ("", "/Volumes/Drivepull/Drivepull.app", "/private/var/folders/x/AppTranslocation/1/d/Drivepull.app"):
        assert not mac.can_replace(bad)


def test_refused_update_is_not_reported_as_done(monkeypatch, tmp_path):
    """권한 창에서 '아니요'를 누르면 예전 버전이 다시 켜지는데, "업데이트했어요"라고 나왔음."""
    from PySide6.QtWidgets import QApplication

    import drivepull.service as SV
    from drivepull.config import APP_VERSION, Settings
    from drivepull.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    for n in ("QUEUE_PATH", "HISTORY_PATH", "COPIES_PATH", "WATCH_PATH"):
        monkeypatch.setattr(SV, n, tmp_path / f"{n}.json")
    monkeypatch.setattr(Settings, "save", lambda self: None)
    for target, word in (("99.0.0", "설치하지 못해서"), (APP_VERSION, "업데이트했어요")):
        s = Settings()
        s.check_updates = False
        s.extra.update(resume_after_update=[], updating_to=target)
        said = []
        svc = SV.Service(s)
        w = MainWindow(svc, s)
        monkeypatch.setattr(w, "_toast", lambda text, error=False, said=said: said.append(text))
        w.auth_ready()
        end = time.time() + 5
        while time.time() < end and not said:
            app.processEvents()
            time.sleep(0.02)
        assert said and word in said[0] and APP_VERSION in said[0]
        assert "updating_to" not in s.extra
        w._dl_timer.stop()
        svc.shutdown()
        w.loader.shutdown()


# ---------------------------------------------------------------- 실제 맥
class Disk:
    """외장 디스크처럼 붙였다 뗄 수 있는 디스크 이미지."""

    def __init__(self, folder, fs, size="600m"):
        self.name = f"DP{os.getpid() % 10000}{fs[:2].upper()}"
        self.img = str(folder / f"{self.name}.dmg")
        self.path = "/Volumes/" + self.name
        self.sh("hdiutil", "create", "-size", size, "-fs", fs, "-volname", self.name, "-layout", "NONE"
                if fs != "APFS" else "GPTSPUD", self.img)
        self.plug()

    @staticmethod
    def sh(*a):
        for i in range(4):
            r = subprocess.run(a, capture_output=True, text=True)
            if r.returncode == 0:
                return r.stdout
            time.sleep(1 + i)
        raise AssertionError(f"{a}: {r.stderr}")

    def plug(self):
        self.dev = self.sh("hdiutil", "attach", self.img, "-nobrowse").split()[0]        # /dev/disk4
        assert os.path.ismount(self.path)

    def unplug(self):
        """macOS 26 의 APFS 는 쓰는 중이면 -force 여도 한 번에 떼어지지 않아서, 볼륨부터 강제로 내린다."""
        for _ in range(5):
            subprocess.run(["diskutil", "unmount", "force", self.path], capture_output=True)
            r = subprocess.run(["hdiutil", "detach", "-force", self.dev], capture_output=True, text=True)
            if not os.path.ismount(self.path):
                break
            print("detach:", r.stderr.strip())
        assert not os.path.ismount(self.path)
        for _ in range(20):         # 다시 붙이기 전에 장치까지 완전히 떨어지게
            if self.img not in subprocess.run(["hdiutil", "info"], capture_output=True, text=True).stdout:
                return
            subprocess.run(["hdiutil", "detach", "-force", self.dev], capture_output=True)
            time.sleep(0.5)


@pytest.fixture(params=["APFS", "ExFAT", "HFS+"])
def disk(request, tmp_path):
    d = Disk(tmp_path, request.param)
    d.fs = request.param
    yield d
    d.unplug()


@on_mac
def test_real_drive_unplugged_while_downloading(disk, server, monkeypatch):  # noqa: F811
    """받는 중에 외장 디스크를 뽑았다가 다시 꽂으면 받은 곳부터 저절로 이어받고, 내용이 같아야 한다."""
    monkeypatch.setattr(E, "NET_WAITS", (0.5,))
    monkeypatch.setattr(E, "REWIND", 1 << 20)
    assert not D.is_network_path(disk.path) and not D.volume_missing(disk.path + "/a")
    assert D.is_external(disk.path + "/a") and not D.is_external(os.path.expanduser("~/a"))
    assert D.name_limit(disk.path) == (225 if disk.fs == "HFS+" else 0)
    began = time.monotonic()
    assert E.preallocate(disk.path + "/big", 400 << 20) == (disk.fs == "APFS") and time.monotonic() - began < 1
    os.remove(disk.path + "/big")
    Handler.delay = 0.25             # 디스크를 떼는 데 몇 초 걸릴 때가 있어서, 그 전에 다 받지 않게
    m = DownloadManager(S(), lambda t: Src(server), None)
    t = Task(name="a.mov", dest=disk.path + "/촬영/a.mov", source={"id": "a"}, size=SIZE, md5=MD5)
    m.add([t])
    assert wait(lambda: t.done_bytes > 3 << 20, 60), (t.status, t.error)
    Handler.delay = 3                # macOS 26 은 떼는 데 10초 넘게 걸릴 때가 있음: 그동안은 거의 멈춰 둠
    disk.unplug()
    Handler.delay = 0.25
    assert D.volume_missing(t.dest)
    assert wait(lambda: t.status == "offline", 40), (t.status, t.error)
    time.sleep(1.5)
    assert t.status in ("offline", "starting", "queued", "downloading") and not os.path.exists(disk.path)
    disk.plug()
    Handler.delay = 0
    assert wait(lambda: t.status == "done", 60), (t.status, t.error)
    assert t.verified and open(t.dest, "rb").read() == DATA
    assert sorted(os.listdir(os.path.dirname(t.dest)))[-1] == "a.mov"
    m.shutdown()


@on_mac
def test_real_drive_full_then_freed(disk, server):  # noqa: F811
    filler = disk.path + "/filler"
    free = shutil.disk_usage(disk.path).free
    with open(filler, "wb") as f:
        left = free - SIZE // 2
        while left > 0:
            n = min(left, 8 << 20)
            f.write(b"x" * n)
            left -= n
    m = DownloadManager(S(), lambda t: Src(server), None)
    m._space_check = lambda t: None            # 미리 확인하지 않고 실제로 가득 차게 함
    t = Task(name="a.mov", dest=disk.path + "/a.mov", source={"id": "a"}, size=SIZE, md5=MD5)
    m.add([t])
    assert wait(lambda: t.status == "error", 60) and "공간" in t.error, (t.status, t.error)
    os.remove(filler)
    m.resume([t.uid])
    assert wait(lambda: t.status == "done", 60), (t.status, t.error)
    assert open(t.dest, "rb").read() == DATA
    m.shutdown()


@on_mac
def test_real_rename_never_overwrites(disk):
    new, mine = disk.path + "/new", disk.path + "/a.mov"
    for p, text in ((new, "new"), (mine, "mine")):
        with open(p, "w") as f:
            f.write(text)
    with pytest.raises(FileExistsError):
        E._move_new(new, mine)
    got = E.place_file(new, mine)
    assert got.endswith("a (1).mov") and open(mine).read() == "mine" and open(got).read() == "new"


@on_mac
def test_real_flush_and_boot_time(disk):
    with open(disk.path + "/x", "wb") as f:
        f.write(b"1" * 1000)
        f.flush()
        E.flush_file(f.fileno())
        E.flush_file(f.fileno(), True)
    out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True).stdout
    sec = int(out.split("sec = ")[1].split(",")[0])
    assert abs(E.boot_time() - sec) < 60


@on_mac
def test_real_update_replaces_the_app(tmp_path):
    def make(folder, text):
        app = folder / "Drivepull.app"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        exe = app / "Contents" / "MacOS" / "Drivepull"
        shutil.copy("/usr/bin/true", exe)
        (app / "Contents" / "Info.plist").write_text(
            '<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleExecutable</key><string>Drivepull</string>'
            f"<key>CFBundleIdentifier</key><string>t.{text}</string></dict></plist>")
        Disk.sh("codesign", "-f", "-s", "-", str(app))
        return app
    src, apps = tmp_path / "src", tmp_path / "Applications"
    make(src, "new")
    app = make(apps, "old")
    dmg = tmp_path / "u.dmg"
    Disk.sh("hdiutil", "create", "-srcfolder", str(src), "-volname", "U", "-ov", str(dmg))
    mac.install(str(dmg), str(app))
    assert "t.new" in (app / "Contents" / "Info.plist").read_text()
    assert sorted(os.listdir(apps)) == ["Drivepull.app", "Drivepull.app.old"]
    mac.cleanup(str(app))
    assert os.listdir(apps) == ["Drivepull.app"]
    (tmp_path / "bad.dmg").write_bytes(dmg.read_bytes()[:5000])
    with pytest.raises(OSError):
        mac.install(str(tmp_path / "bad.dmg"), str(app))
    assert "t.new" in (app / "Contents" / "Info.plist").read_text() and os.listdir(apps) == ["Drivepull.app"]
