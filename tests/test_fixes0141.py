"""0.14.1: 같은 이름 파일 처리, 긴 파일 이름, 파일이 아주 많을 때의 다운로드 목록."""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from drivepull.drive import safe_name  # noqa: E402
from drivepull.engine import DownloadManager, Task  # noqa: E402


class S:
    concurrent_files = 1
    connections_per_file = 2
    verify_md5 = False
    quota_copy_fallback = False


@pytest.fixture
def mgr(tmp_path, monkeypatch):
    monkeypatch.setattr(DownloadManager, "_start", lambda self, t, small=False: None)     # 실제로 받지는 않음
    m = DownloadManager(S(), lambda t: None, tmp_path / "queue.json")
    yield m
    m.shutdown()


def T(dest, fid, size=10, **kw):
    return Task(name=os.path.basename(dest), dest=dest, size=size, md5="", source={"mode": "api", "id": fid}, **kw)


def test_same_name_different_file_is_renamed(mgr, tmp_path):
    d = str(tmp_path / "A001C001.mov")
    assert mgr.add([T(d, "one")]) == 1
    n = mgr.add([T(d, "two")])                  # 다른 폴더에서 온 같은 이름의 다른 파일
    assert n == 1
    assert {t.dest for t in mgr.snapshot()} == {d, str(tmp_path / "A001C001 (1).mov")}
    second = [t for t in mgr.snapshot() if t.source["id"] == "two"][0]
    assert "A001C001 (1).mov" in second.note
    # 세 번째도 겹치지 않게
    mgr.add([T(d, "three")])
    assert str(tmp_path / "A001C001 (2).mov") in [t.dest for t in mgr.snapshot()]
    assert len({t.part_path for t in mgr.snapshot()}) == 3      # 임시 파일을 같이 쓰지 않음


def test_same_file_again_is_not_added_twice(mgr, tmp_path):
    d = str(tmp_path / "a.mov")
    assert mgr.add([T(d, "one")]) == 1
    assert mgr.add([T(d, "one")]) == 0
    assert len(mgr.snapshot()) == 1


def test_adding_a_stopped_file_again_restarts_it(mgr, tmp_path):
    d = str(tmp_path / "a.mov")
    mgr.add([T(d, "one")])
    t = mgr.snapshot()[0]
    for status in ("paused", "error", "canceled"):
        t.status = status
        assert mgr.add([T(d, "one")]) == 1
        assert t.status == "queued", status
        assert len(mgr.snapshot()) == 1


def test_changed_file_replaces_stopped_one(mgr, tmp_path):
    d = str(tmp_path / "a.mov")
    mgr.add([T(d, "one", size=10)])
    old = mgr.snapshot()[0]
    old.status = "paused"
    old.done_bytes = 4
    open(old.part_path, "wb").write(b"xxxx")
    assert mgr.add([T(d, "one", size=25)]) == 1          # 드라이브에서 파일이 바뀜 (크기가 다름)
    (new,) = mgr.snapshot()
    assert new.uid != old.uid and new.size == 25 and new.dest == d and new.done_bytes == 0
    assert not os.path.exists(old.part_path)             # 예전 내용으로 받던 임시 파일은 버림


@pytest.mark.skipif(os.name != "nt", reason="Windows 만 대소문자를 구분하지 않음")
def test_case_differs_only_is_same_path_on_windows(mgr, tmp_path):
    mgr.add([T(str(tmp_path / "Clip.MOV"), "one")])
    mgr.add([T(str(tmp_path / "clip.mov"), "two")])
    a, b = mgr.snapshot()
    assert a.dest.lower() != b.dest.lower()


def test_finished_file_still_on_disk_is_not_listed_twice(mgr, tmp_path):
    d = tmp_path / "a.mov"
    d.write_bytes(b"x" * 10)
    assert mgr.add([T(str(d), "one")]) == 1
    assert mgr.snapshot()[0].status == "skipped"
    assert mgr.add([T(str(d), "one")]) == 0
    assert len(mgr.snapshot()) == 1
    # 지워졌으면 다시 받음
    d.unlink()
    assert mgr.add([T(str(d), "one")]) == 1
    assert [t.status for t in mgr.snapshot()] == ["skipped", "queued"]


def test_long_name_keeps_extension():
    name = safe_name("가" * 230 + ".mov")
    assert name.endswith(".mov") and len(name) == 200
    name = safe_name("a" * 195 + " .final.mov")
    assert name.endswith(".mov") and len(name) <= 200 and " ." not in name[-6:]
    assert safe_name("short.mp4") == "short.mp4"
    name = safe_name("b" * 300)                  # 확장자 없는 긴 이름
    assert len(name) == 200
    name = safe_name("c" * 199 + " " + "d" * 50 + ".mov")
    assert not name[:-4].endswith(" ") and name.endswith(".mov")


# ---------- 다운로드 목록 (화면)

def _many(win, n, status="queued"):
    ts = [Task(name=f"clip_{i:05d}.mov", dest=f"/x/clip_{i:05d}.mov", size=1000 + i, md5="",
               source={"mode": "api", "id": f"id{i}"}, status=status) for i in range(n)]
    win.svc.manager.tasks.extend(ts)
    return ts


def test_rows_have_no_widgets_and_keep_order(win):
    ts = _many(win, 300)
    win._refresh_downloads()
    assert win.dl.topLevelItemCount() == 300
    assert [win.dl.topLevelItem(i).text(0) for i in (0, 1, 299)] == [ts[0].name, ts[1].name, ts[299].name]
    assert win.dl.itemWidget(win.dl.topLevelItem(0), 6) is None      # 줄마다 버튼 위젯을 만들지 않음


def test_unchanged_rows_are_not_rewritten(win, monkeypatch):
    ts = _many(win, 200)
    win._refresh_downloads()
    from drivepull.ui import main_window as mw
    calls = []
    orig = mw.DlItem.setText
    monkeypatch.setattr(mw.DlItem, "setText", lambda self, c, v: (calls.append(c), orig(self, c, v))[1])
    win._refresh_downloads()
    assert calls == []                           # 바뀐 게 없으면 아무 줄도 다시 쓰지 않음
    ts[5].status = "downloading"
    ts[5].done_bytes = 400
    win._refresh_downloads()
    assert calls and len(calls) < 10             # 바뀐 한 줄만
    row = win._dl_rows[ts[5].uid]
    assert row.text(5).startswith("다운로드 중")


def test_clearing_many_rows_rebuilds_list(win):
    ts = _many(win, 400, "done")
    keep = _many(win, 3)
    win._refresh_downloads()
    assert win.dl.topLevelItemCount() == 403
    win.svc.manager.remove([t.uid for t in ts])
    win._refresh_downloads()
    assert win.dl.topLevelItemCount() == 3
    assert [win.dl.topLevelItem(i).text(0) for i in range(3)] == [t.name for t in keep]
    assert set(win._dl_rows) == set(win._dl_seen) == {t.uid for t in keep}


def test_row_buttons_click(win):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from drivepull.ui.row_actions import actions_for
    a, b = _many(win, 2)
    b.status = "paused"
    win._switch_page(1)
    win.resize(1200, 700)
    win.show()
    win._refresh_downloads()
    QApplication.processEvents()
    got = []
    win.dl_actions.clicked.disconnect()
    win.dl_actions.clicked.connect(lambda act, uid: got.append((act, uid)))

    def click(task, slot):
        idx = win.dl.indexFromItem(win._dl_rows[task.uid], 6)
        cell = win.dl.visualRect(idx)
        pos = win.dl_actions._rect(cell, slot).center()
        QTest.mouseClick(win.dl.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
        return pos

    for task, slot in ((a, 0), (a, 1), (a, 2), (b, 0)):
        click(task, slot)
    assert got == [("toggle", a.uid), ("cancel", a.uid), ("delete", a.uid), ("toggle", b.uid)]
    # 다 받은 파일에는 취소 버튼이 없음: 그 자리를 눌러도 아무 일도 없음
    a.status = "done"
    win._refresh_downloads()
    got.clear()
    click(a, 1)
    assert got == []
    assert [x and x[1] for x in actions_for("done")] == ["folder", None, "trash"]
    assert [x and x[1] for x in actions_for("downloading")] == ["pause", "cancel", "trash"]
    assert [x and x[1] for x in actions_for("paused")] == ["play", "cancel", "trash"]
    assert [x and x[1] for x in actions_for("error")] == ["retry", "cancel", "trash"]
    # 이름 칸을 누르면 버튼이 아님
    idx0 = win.dl.indexFromItem(win._dl_rows[a.uid], 0)
    assert win.dl_actions.hit(win.dl.visualRect(idx0).center()) is None
    win.hide()


def test_progress_follows_only_moving_rows(win):
    ts = _many(win, 50)
    win._refresh_downloads()
    assert win.dl_bar.live == {}
    ts[3].status = "downloading"
    ts[3].done_bytes = 500
    win._refresh_downloads()
    assert list(win.dl_bar.live) == [ts[3].uid]
    win.svc.manager.remove([ts[3].uid])
    win._refresh_downloads()
    assert ts[3].uid not in win.dl_bar.shown and win.dl_bar.live == {}


def test_five_thousand_files_stay_responsive(win):
    _many(win, 5000)
    t0 = time.perf_counter()
    win._refresh_downloads()
    first = time.perf_counter() - t0
    t0 = time.perf_counter()
    win._refresh_downloads()
    again = time.perf_counter() - t0
    print(f"5000 rows: first {first:.2f}s, refresh {again * 1000:.0f}ms")
    assert first < 3.0 and again < 0.15          # 예전: 5초대, 0.16초


# ---------- 많은 파일을 한꺼번에 지우기/취소

def _with_parts(mgr, tmp_path, n, some):
    ts = [T(str(tmp_path / "out" / f"c{i:04d}.mov"), f"id{i}") for i in range(n)]
    mgr.add(ts)
    (tmp_path / "out").mkdir(exist_ok=True)
    for t in ts[:some]:                          # 받다 만 파일
        open(t.part_path, "wb").write(b"x")
        open(t.state_path, "w").write("{}")
    return ts


def test_bulk_remove_deletes_only_real_partials(mgr, tmp_path, monkeypatch):
    ts = _with_parts(mgr, tmp_path, 300, 5)
    keep = tmp_path / "out" / "받은파일.mov"
    keep.write_bytes(b"done")
    calls = []
    orig = DownloadManager._delete_partial
    monkeypatch.setattr(DownloadManager, "_delete_partial", staticmethod(lambda t: (calls.append(t.uid), orig(t))[1]))
    t0 = time.perf_counter()
    mgr.remove([t.uid for t in ts])
    assert time.perf_counter() - t0 < 1.0
    assert mgr.snapshot() == []
    assert sorted(calls) == sorted(t.uid for t in ts[:5])        # 임시 파일이 있는 것만 건드림
    assert sorted(os.listdir(tmp_path / "out")) == ["받은파일.mov"]


def test_bulk_cancel_and_missing_folder(mgr, tmp_path):
    ts = _with_parts(mgr, tmp_path, 40, 3)
    more = [T(str(tmp_path / "없는폴더" / f"x{i}.mov"), f"m{i}") for i in range(20)]
    mgr.add(more)
    mgr.cancel([t.uid for t in ts + more])
    assert {t.status for t in mgr.snapshot()} == {"canceled"}
    assert os.listdir(tmp_path / "out") == []
    mgr.resume([t.uid for t in ts])
    assert [t.status for t in mgr.snapshot()].count("queued") == 40


def test_pause_resume_many_is_fast(mgr, tmp_path):
    ts = [T(f"/x/c{i}.mov", f"id{i}") for i in range(8000)]
    mgr.tasks.extend(ts)
    uids = [t.uid for t in ts]
    t0 = time.perf_counter()
    mgr.pause(uids)
    mgr.resume(uids)
    mgr.pause(uids)
    took = time.perf_counter() - t0
    assert all(t.status == "paused" for t in ts)
    assert took < 1.0, took                      # 예전: 하나씩 찾아서 수천 개면 몇 초


# ---------- 받은 기록

def test_history_reports_only_changed_files(tmp_path):
    from drivepull.store import History
    h = History(tmp_path / "h.json")
    a, b = T("/x/a.mov", "A"), T("/x/b.mov", "B")
    h.record(a)
    h.record(b)
    assert h.take_changed() == {"A", "B"}
    assert h.take_changed() == set()
    h.forget(["A"])
    assert h.take_changed() == {"A"}


def test_received_mark_follows_history(win):
    from drivepull.drive import DriveItem, DriveLink
    kids = [DriveItem(id=f"f{i}", name=f"c{i}.mov", size=10 + i, mode="public") for i in range(5)]
    root = DriveItem(id="R", name="루트", is_folder=True, children=kids, mode="public")
    win._on_listed(root, "", win._req, [DriveLink("folder", "R")])
    win._sync_received()
    win.svc.history.record(Task(name="c2.mov", dest="/x/c2.mov", size=12, md5="", source={"id": "f2"}))
    win._sync_received()
    assert [k.received for k in kids] == ["", "", "received", "", ""]
    (q,) = win._id_to_items["f2"]
    assert q.text(1).startswith("받음")
    win.svc.history.forget(["f2"])
    win._sync_received()
    assert kids[2].received == "" and not q.text(1).startswith("받음")


def test_history_page_catches_up_when_busy(win):
    hp = win.history_page
    for i in range(3):
        win.svc.history.record(Task(name=f"h{i}.mov", dest=f"/x/h{i}.mov", size=5, md5="", source={"id": f"h{i}"}))
    hp.refresh(force=True)
    assert hp.tree.topLevelItemCount() == 3
    hp._cost = 1.0                               # 그리는 데 오래 걸리는 큰 목록이라고 치면
    win.svc.history.record(Task(name="h9.mov", dest="/x/h9.mov", size=5, md5="", source={"id": "h9"}))
    hp.refresh()
    assert hp.tree.topLevelItemCount() == 3      # 방금 그렸으니 잠깐 미룸
    hp._built_at -= 5                            # 시간이 지나면
    hp.refresh()
    assert hp.tree.topLevelItemCount() == 4      # 따라잡음
