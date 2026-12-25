"""0.15: 받은 zip 풀기. 풀고, 푼 파일을 확인하고, 확인됐을 때만 zip 을 지운다."""
import hashlib
import io
import os
import struct
import threading
import time
import unicodedata
import zipfile
import zlib

import pytest

import drivepull.unzip as U
from drivepull.engine import DownloadManager, Task
from drivepull.unzip import Stopped, UnzipError, extract
from tests.test_reliability import wait


def make_zip(path, files: dict, method=zipfile.ZIP_DEFLATED):
    with zipfile.ZipFile(path, "w", method) as z:
        for name, data in files.items():
            if name.endswith("/"):
                z.writestr(zipfile.ZipInfo(name), b"")
            else:
                z.writestr(name, data)
    return str(path)


def tree(root) -> dict:
    out = {}
    for d, _, names in os.walk(root):
        for n in names:
            p = os.path.join(d, n)
            out[os.path.relpath(p, root).replace(os.sep, "/")] = open(p, "rb").read()
    return out


def rename_inside(path, old: bytes, new: bytes, clear_utf8=False):
    """zip 안의 이름을 바이트째로 바꾼다 (UTF-8 표시 없는 CP949 이름 같은 걸 만들려고)."""
    assert len(old) == len(new)
    raw = open(path, "rb").read()
    assert raw.count(old) == 2          # 파일 앞의 머리말과 뒤쪽 목록에 한 번씩
    open(path, "wb").write(raw.replace(old, new))


BIG = os.urandom(300_000) + b"A" * 700_000


def test_single_top_folder_goes_next_to_the_zip(tmp_path):
    z = make_zip(tmp_path / "촬영본.zip", {"촬영본/A001.mov": BIG, "촬영본/sub/메모.txt": "안녕".encode(),
                                         "촬영본/빈폴더/": b""})
    seen = []
    res = extract(z, progress=lambda a, b: seen.append((a, b)))
    assert res.path == str(tmp_path / "촬영본") and res.files == 2 and res.checked and res.names_ok
    assert tree(res.path) == {"A001.mov": BIG, "sub/메모.txt": "안녕".encode()}
    assert os.path.isdir(tmp_path / "촬영본" / "빈폴더")
    assert sorted(os.listdir(tmp_path)) == ["촬영본", "촬영본.zip"]            # 임시 폴더는 남지 않음
    total = len(BIG) + len("안녕".encode())
    assert seen[-1] == (2 * total, 2 * total) and all(a <= b for a, b in seen)   # 풀기 + 다시 읽어 확인


def test_several_top_entries_go_into_a_folder_named_after_the_zip(tmp_path):
    z = make_zip(tmp_path / "스틸.zip", {"a.jpg": b"1", "b.jpg": b"22", "raw/c.dng": b"333"})
    res = extract(z)
    assert res.path == str(tmp_path / "스틸")
    assert tree(res.path) == {"a.jpg": b"1", "b.jpg": b"22", "raw/c.dng": b"333"}


def test_single_file_goes_next_to_the_zip_and_names_never_overwrite(tmp_path):
    (tmp_path / "clip.mov").write_bytes("이미 있던 파일".encode())
    z = make_zip(tmp_path / "clip.zip", {"clip.mov": b"new"})
    res = extract(z)
    assert res.path == str(tmp_path / "clip (1).mov") and open(res.path, "rb").read() == b"new"
    assert (tmp_path / "clip.mov").read_bytes() == "이미 있던 파일".encode()
    res2 = extract(z)
    assert res2.path == str(tmp_path / "clip (2).mov")


def test_korean_names_from_windows_zip(tmp_path):
    """Windows 탐색기·예전 압축 프로그램: 이름이 CP949 로 들어 있고 UTF-8 표시가 없다."""
    name = "촬영본_최종.txt"
    raw = name.encode("cp949")
    holder = "X" * len(raw)
    z = make_zip(tmp_path / "a.zip", {holder: b"data", "plain.txt": b"p"})
    rename_inside(z, holder.encode(), raw)
    with zipfile.ZipFile(z) as zf:
        assert name not in zf.namelist()                 # 파이썬 기본으로는 깨져서 읽힘
    res = extract(z)
    assert tree(res.path) == {name: b"data", "plain.txt": b"p"} and res.names_ok


def test_korean_names_from_mac_zip(tmp_path):
    """맥: UTF-8 이지만 표시가 없고, 한글이 풀어쓴 형태(NFD)이며, __MACOSX 와 .DS_Store 가 같이 들어 있다."""
    name = "촬영 메모.txt"
    raw = unicodedata.normalize("NFD", name).encode("utf-8")
    holder = "Y" * len(raw)
    z = make_zip(tmp_path / "m.zip", {f"폴더/{holder}": b"data", "폴더/.DS_Store": b"x",
                                      "__MACOSX/폴더/._a": b"x"})
    rename_inside(z, holder.encode(), raw)
    res = extract(z)
    assert tree(res.path) == {name: b"data"}             # 합친 글자(NFC)로 저장, 맥 부가 파일은 풀지 않음
    assert res.path == str(tmp_path / "폴더") and res.files == 1


def test_unknown_name_encoding_is_reported(tmp_path):
    raw = b"\xff\xfe\xfd.txt"                            # UTF-8 도 CP949 도 아닌 이름
    holder = "Z" * len(raw)
    z = make_zip(tmp_path / "o.zip", {holder: b"data", "b.txt": b"b"})
    rename_inside(z, holder.encode(), raw)
    res = extract(z)
    assert res.files == 2 and not res.names_ok           # 풀기는 하되 이름이 깨졌을 수 있다고 알림


def test_paths_cannot_escape_the_folder(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    z = str(work / "evil.zip")
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../../outside.txt", b"1")
        zf.writestr("/abs.txt", b"2")
        zf.writestr("C:\\win.txt", b"3")
        zf.writestr("ok/./a?b.txt", b"4")
    res = extract(z)
    got = tree(res.path)
    assert sorted(got.values()) == [b"1", b"2", b"3", b"4"]
    assert not (tmp_path / "outside.txt").exists() and os.listdir(tmp_path) == ["w"]
    assert all(".." not in k and ":" not in k and "?" not in k for k in got)


def test_names_that_collide_after_cleaning_are_both_kept(tmp_path):
    z = make_zip(tmp_path / "c.zip", {"A.txt": b"1", "a.txt": b"2", "a?.txt": b"3", "a_.txt": b"4"})
    res = extract(z)
    assert sorted(tree(res.path).values()) == [b"1", b"2", b"3", b"4"]


def test_encrypted_zip_is_left_alone(tmp_path):
    z = make_zip(tmp_path / "e.zip", {"a.txt": b"secret"})
    raw = bytearray(open(z, "rb").read())
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = raw.index(sig)
        raw[i + off] |= 1                               # 암호 표시
    open(z, "wb").write(bytes(raw))
    with pytest.raises(UnzipError, match="암호"):
        extract(z)
    assert os.listdir(tmp_path) == ["e.zip"]


def test_damaged_zip_leaves_nothing_behind(tmp_path):
    z = make_zip(tmp_path / "d.zip", {"x/a.bin": BIG, "x/b.txt": b"ok"})
    raw = bytearray(open(z, "rb").read())
    raw[5000] ^= 0xFF                                   # 압축된 내용 한 바이트가 깨짐
    open(z, "wb").write(bytes(raw))
    with pytest.raises(UnzipError, match="손상"):
        extract(z)
    assert os.listdir(tmp_path) == ["d.zip"]
    (tmp_path / "n.zip").write_bytes(b"not a zip")
    with pytest.raises(UnzipError, match="zip 파일이 아니거나"):
        extract(str(tmp_path / "n.zip"))


def test_written_file_is_read_back_and_compared(tmp_path, monkeypatch):
    """디스크에 잘못 적힌 경우(NAS 문제 등): 다시 읽어 보면 zip 과 다르므로 실패로 처리하고 zip 을 남긴다."""
    z = make_zip(tmp_path / "v.zip", {"v/a.bin": BIG, "v/b.bin": b"bbbb"})
    real = open

    class Bad:
        def __init__(self, f):
            self.f = f

        def write(self, b):
            return self.f.write(bytes(b[:-1]) + b"!")    # 마지막 바이트가 바뀌어 적힘 (크기는 같음)

        def __getattr__(self, k):
            return getattr(self.f, k)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

    def fake(path, mode="r", *a, **k):
        f = real(path, mode, *a, **k)
        return Bad(f) if "w" in mode and str(path).endswith("b.bin") else f
    monkeypatch.setattr(U, "open", fake, raising=False)
    with pytest.raises(UnzipError, match="다름"):
        extract(z, check=True)
    assert os.listdir(tmp_path) == ["v.zip"]
    res = extract(z, check=False)                        # 확인을 안 하면 모르고 지나감 → zip 을 지울 땐 반드시 확인
    assert not res.checked


def test_stop_in_the_middle_cleans_up(tmp_path):
    z = make_zip(tmp_path / "s.zip", {f"s/{i}.bin": BIG for i in range(6)})
    stop = threading.Event()
    n = [0]

    def progress(a, b):
        n[0] += 1
        if n[0] == 3:
            stop.set()
    with pytest.raises(Stopped):
        extract(z, stop=stop, progress=progress)
    assert os.listdir(tmp_path) == ["s.zip"]


def test_leftover_from_a_crash_is_replaced(tmp_path):
    z = make_zip(tmp_path / "k.zip", {"k/a.txt": b"new"})
    junk = tmp_path / ("k" + U.TMP_SUFFIX) / "k"
    junk.mkdir(parents=True)
    (junk / "old.txt").write_bytes(b"old")
    res = extract(z)
    assert tree(res.path) == {"a.txt": b"new"} and sorted(os.listdir(tmp_path)) == ["k", "k.zip"]


def test_not_enough_space(tmp_path, monkeypatch):
    z = make_zip(tmp_path / "f.zip", {"a.bin": BIG})
    monkeypatch.setattr(U.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000})())
    with pytest.raises(UnzipError, match="공간"):
        extract(z)
    assert os.listdir(tmp_path) == ["f.zip"]


def test_file_times_are_kept(tmp_path):
    z = str(tmp_path / "t.zip")
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(zipfile.ZipInfo("t/a.txt", date_time=(2024, 9, 15, 13, 30, 0)), b"x")
    res = extract(z)
    got = time.localtime(os.path.getmtime(os.path.join(res.path, "a.txt")))
    assert (got.tm_year, got.tm_mon, got.tm_mday, got.tm_hour, got.tm_min) == (2024, 9, 15, 13, 30)


def deflate64_zip(path, files: dict):
    """Windows 탐색기가 큰 파일에 쓰는 Deflate64(방식 9) zip 을 직접 만든다."""
    import inflate64
    out = io.BytesIO()
    central = []
    for name, data in files.items():
        d = inflate64.Deflater()
        comp = d.deflate(data) + d.flush()
        nb = name.encode("utf-8")
        crc = zlib.crc32(data)
        off = out.tell()
        out.write(struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0x800, 9, 0, 0x21, crc, len(comp), len(data),
                              len(nb), 0) + nb + comp)
        central.append(struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, 0x800, 9, 0, 0x21, crc, len(comp),
                                   len(data), len(nb), 0, 0, 0, 0, 0, off) + nb)
    start = out.tell()
    for c in central:
        out.write(c)
    out.write(struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, len(central), len(central), out.tell() - start,
                          start, 0))
    open(path, "wb").write(out.getvalue())
    return str(path)


def test_deflate64_from_windows_explorer(tmp_path):
    pytest.importorskip("inflate64")
    z = deflate64_zip(tmp_path / "w.zip", {"큰파일/A001.mov": BIG, "큰파일/b.txt": b"hello" * 100})
    with zipfile.ZipFile(z) as zf, pytest.raises(NotImplementedError):
        zf.read("큰파일/A001.mov")                         # 파이썬 기본 기능으로는 못 풂
    res = extract(z)
    assert tree(res.path) == {"A001.mov": BIG, "b.txt": b"hello" * 100}
    raw = bytearray(open(z, "rb").read())
    raw[2000] ^= 0xFF
    open(z, "wb").write(bytes(raw))
    with pytest.raises(UnzipError, match="손상"):
        extract(z)


def test_without_deflate64_support_zip_is_kept(tmp_path, monkeypatch):
    pytest.importorskip("inflate64")
    z = deflate64_zip(tmp_path / "w.zip", {"a.bin": b"x" * 1000})
    monkeypatch.setattr(U, "_inflate64", lambda: None)
    with pytest.raises(UnzipError, match="풀 수 없는 압축 방식"):
        extract(z)
    assert os.listdir(tmp_path) == ["w.zip"]


# ---------- 다운로드와 이어서

class S:
    concurrent_files = 2
    connections_per_file = 4
    verify_md5 = True
    quota_copy_fallback = False
    auto_connections = False
    speed_limit_mb = 0
    small_parallel = True
    unzip = True
    unzip_delete = True


class ZipSource:
    """받을 내용이 정해진 가짜 드라이브 파일."""

    def __init__(self, data: bytes):
        self.data = data

    def open(self, sess, start, end):
        data = self.data

        class R:
            status_code = 200 if start is None else 206
            headers = {"Content-Length": str(len(data))}

            def iter_content(self, n):
                a = start or 0
                b = len(data) if end is None else end + 1
                for i in range(a, b, n):
                    yield data[i:min(i + n, b)]

            def close(self):
                pass
        if start is not None:
            R.headers = {"Content-Range": f"bytes {start}-{(len(data) - 1) if end is None else end}/{len(data)}"}
        return R()


def zip_bytes(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def zip_task(tmp_path, data, name="비하인드_스틸.zip"):
    return Task(name=name, dest=str(tmp_path / "out" / name), source={"id": name}, size=len(data),
                md5=hashlib.md5(data).hexdigest())


def test_downloaded_zip_is_unpacked_checked_and_removed(tmp_path):
    data = zip_bytes({"비하인드_스틸/001.jpg": BIG, "비하인드_스틸/002.jpg": b"jpg2"})
    recorded = []
    m = DownloadManager(S(), lambda t: ZipSource(data), tmp_path / "q.json")
    m._done_hook = recorded.append
    t = zip_task(tmp_path, data)
    other = Task(name="clip.mov", dest=str(tmp_path / "out" / "clip.mov"), source={"id": "c"}, size=len(BIG),
                 md5=hashlib.md5(BIG).hexdigest())
    src = {t.uid: ZipSource(data), other.uid: ZipSource(BIG)}
    m.source_factory = lambda x: src[x.uid]
    m.add([t, other])
    assert wait(lambda: t.status == "done" and other.status == "done"), (t.status, t.error, t.note)
    folder = tmp_path / "out" / "비하인드_스틸"
    assert tree(folder) == {"001.jpg": BIG, "002.jpg": b"jpg2"}
    assert t.unzipped == str(folder) and t.zip_removed and t.verified
    assert not os.path.exists(t.dest)                            # 확인이 끝난 뒤 zip 삭제
    assert "압축 풂" in t.note and "zip 파일 삭제" in t.note
    assert sorted(os.listdir(tmp_path / "out")) == ["clip.mov", "비하인드_스틸"]    # zip 이 아닌 파일은 그대로
    assert other.unzipped == "" and not other.note
    assert recorded and t in recorded
    m.shutdown()
    # 받은 기록에는 풀린 폴더가 남음
    from drivepull.store import History
    h = History(tmp_path / "h.json")
    h.record(t)
    assert h.get(t.name)["path"] == str(folder)


def test_setting_decides_unpack_and_delete(tmp_path):
    data = zip_bytes({"a.txt": b"1", "b.txt": b"2"})

    class Keep(S):
        unzip_delete = False

    class Off(S):
        unzip = False
    for cls, sub, zip_left, unpacked in ((Keep, "k", True, True), (Off, "o", True, False)):
        m = DownloadManager(cls(), lambda t: ZipSource(data), tmp_path / f"{sub}.json")
        t = zip_task(tmp_path / sub, data, "묶음.zip")
        m.add([t])
        assert wait(lambda: t.status == "done"), (t.status, t.error)
        assert os.path.exists(t.dest) == zip_left and not t.zip_removed
        assert os.path.isdir(tmp_path / sub / "out" / "묶음") == unpacked and bool(t.unzipped) == unpacked
        m.shutdown()


def test_broken_zip_is_kept_and_download_still_counts(tmp_path):
    data = b"PK\x03\x04" + os.urandom(5000)                      # zip 이라는데 열리지 않는 파일
    m = DownloadManager(S(), lambda t: ZipSource(data), tmp_path / "q.json")
    t = zip_task(tmp_path, data, "broken.zip")
    m.add([t])
    assert wait(lambda: t.status == "done"), (t.status, t.error)
    assert os.path.exists(t.dest) and not t.zip_removed and not t.unzipped
    assert t.note.startswith("압축을 풀지 못함") and "그대로" in t.note
    assert os.listdir(tmp_path / "out") == ["broken.zip"]
    m.shutdown()


def test_garbled_names_keep_the_zip(tmp_path):
    raw = b"\xff\xfe\xfd.txt"
    holder = b"Z" * len(raw)
    data = zip_bytes({holder.decode(): b"data", "b.txt": b"b"}).replace(holder, raw)
    m = DownloadManager(S(), lambda t: ZipSource(data), tmp_path / "q.json")
    t = zip_task(tmp_path, data, "odd.zip")
    m.add([t])
    assert wait(lambda: t.status == "done")
    assert t.unzipped and os.path.exists(t.dest) and not t.zip_removed and "남겨둠" in t.note
    m.shutdown()


def test_unpack_later_from_the_menu_and_stop(tmp_path, monkeypatch):
    data = zip_bytes({f"m/{i}.bin": BIG for i in range(8)})

    class Off(S):
        unzip = False
    m = DownloadManager(Off(), lambda t: ZipSource(data), tmp_path / "q.json")
    t = zip_task(tmp_path, data, "m.zip")
    m.add([t])
    assert wait(lambda: t.status == "done")
    real = U.extract
    slow = threading.Event()

    def slow_extract(*a, **k):
        slow.wait(5)
        return real(*a, **k)
    monkeypatch.setattr(U, "extract", slow_extract)
    assert m.unzip([t.uid]) == 1 and t.status == "unzipping"
    assert m.unzip([t.uid]) == 0                                 # 이미 푸는 중
    m.pause([t.uid])                                             # 멈춤
    slow.set()
    assert wait(lambda: t.status == "done")
    assert "멈춤" in t.note and os.path.exists(t.dest) and os.listdir(tmp_path / "out") == ["m.zip"]
    monkeypatch.setattr(U, "extract", real)
    assert m.unzip([t.uid]) == 1
    assert wait(lambda: t.status == "done" and bool(t.unzipped))
    assert os.path.exists(t.dest) and not t.zip_removed          # 직접 푼 건 zip 을 지우지 않음
    assert len(tree(tmp_path / "out" / "m")) == 8
    m.shutdown()


def test_unpacking_does_not_hold_a_download_slot(tmp_path, monkeypatch):
    data = zip_bytes({"a.txt": b"1", "b.txt": b"2"})
    gate = threading.Event()
    real = U.extract

    def held(*a, **k):
        gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(U, "extract", held)

    class One(S):
        concurrent_files = 1
        small_parallel = False
    m = DownloadManager(One(), lambda t: ZipSource(data), tmp_path / "q.json")
    z = zip_task(tmp_path, data, "z.zip")
    nxt = Task(name="n.bin", dest=str(tmp_path / "out" / "n.bin"), source={"id": "n"}, size=len(data))
    m.add([z, nxt])
    assert wait(lambda: z.status == "unzipping")
    assert wait(lambda: nxt.status == "done")                    # 푸는 동안 다음 파일을 받음
    assert z.status == "unzipping"
    gate.set()
    assert wait(lambda: z.status == "done" and z.zip_removed)
    m.shutdown()


def test_app_killed_while_unpacking(tmp_path):
    t = Task.from_dict({"name": "a.zip", "dest": "/x/a.zip", "source": {"id": "a"}, "status": "unzipping",
                        "size": 10, "done_bytes": 10})
    assert t.status == "done" and t.unzip_todo and not t.was_active       # 다시 받지 않고 압축만 다시 풂


def test_closing_the_app_mid_unpack_continues_next_time(tmp_path, monkeypatch):
    data = zip_bytes({f"m/{i}.bin": BIG for i in range(8)})
    gate = threading.Event()
    real = U.extract

    def held(*a, **k):
        gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(U, "extract", held)
    m = DownloadManager(S(), lambda t: ZipSource(data), tmp_path / "q.json")
    t = zip_task(tmp_path, data, "m.zip")
    m.add([t])
    assert wait(lambda: t.status == "unzipping")
    threading.Timer(0.3, gate.set).start()
    m.shutdown()                                                  # 푸는 중에 앱을 끔
    assert t.status == "done" and t.unzip_todo and os.path.exists(t.dest) and not t.unzipped
    assert os.listdir(tmp_path / "out") == ["m.zip"]             # 풀다 만 흔적 없음
    # 다시 켬: 완료 항목은 목록에서 정리되지만, 풀 차례인 zip 은 남아서 이어서 풂
    monkeypatch.setattr(U, "extract", real)
    m2 = DownloadManager(S(), lambda t: ZipSource(data), tmp_path / "q.json")
    m2.hold = True
    m2.load_queue()
    m2.clear_finished()
    (t2,) = m2.snapshot()
    assert t2.unzip_todo and t2.status == "done"
    m2.hold = False
    assert wait(lambda: t2.zip_removed), (t2.status, t2.note)
    assert wait(lambda: t2.status == "done")
    assert len(tree(tmp_path / "out" / "m")) == 8 and not os.path.exists(t2.dest) and not t2.unzip_todo
    m2.shutdown()


def test_stopping_by_hand_does_not_come_back(tmp_path, monkeypatch):
    data = zip_bytes({f"m/{i}.bin": BIG for i in range(8)})
    gate = threading.Event()
    real = U.extract

    def held(*a, **k):
        gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(U, "extract", held)
    m = DownloadManager(S(), lambda t: ZipSource(data), tmp_path / "q.json")
    t = zip_task(tmp_path, data, "m.zip")
    m.add([t])
    assert wait(lambda: t.status == "unzipping")
    m.pause([t.uid])
    gate.set()
    assert wait(lambda: t.status == "done")
    assert not t.unzip_todo and "멈춤" in t.note and os.path.exists(t.dest)
    m.shutdown()


def test_pause_all_lets_unpacking_finish(tmp_path, monkeypatch):
    data = zip_bytes({"a.txt": b"1", "b.txt": b"2"})
    gate = threading.Event()
    real = U.extract

    def held(*a, **k):
        gate.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(U, "extract", held)
    m = DownloadManager(S(), lambda t: ZipSource(data), tmp_path / "q.json")
    t = zip_task(tmp_path, data, "z.zip")
    m.add([t])
    assert wait(lambda: t.status == "unzipping")
    m.pause_all()
    gate.set()
    assert wait(lambda: t.status == "done" and t.zip_removed), t.note
    m.shutdown()


def test_big_zip_goes_through_the_normal_download_then_unpacks(tmp_path, monkeypatch):
    import drivepull.engine as E
    monkeypatch.setattr(E, "SMALL_FILE", 1000)                   # 이 zip 은 '큰 파일' 방식(구간 나눠 받기)으로
    monkeypatch.setattr(E, "MIN_SPLIT", 100_000)
    data = zip_bytes({f"프록시/{i:02d}.mov": os.urandom(150_000) for i in range(6)})
    m = DownloadManager(S(), lambda t: ZipSource(data), tmp_path / "q.json")
    t = zip_task(tmp_path, data, "프록시.zip")
    seen = set()
    m.add([t])
    while t.status != "done":
        seen.add(t.status)
        time.sleep(0.002)
    assert wait(lambda: t.zip_removed)
    assert len(tree(tmp_path / "out" / "프록시")) == 6 and t.verified
    assert os.listdir(tmp_path / "out") == ["프록시"]
    m.shutdown()
