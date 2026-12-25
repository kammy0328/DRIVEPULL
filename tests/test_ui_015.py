"""0.15 화면: 저장 위치 끊김, 구글 요청 제한, zip 압축 풀기 표시와 설정."""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from drivepull.engine import Task  # noqa: E402
from drivepull.ui import style  # noqa: E402
from drivepull.ui.row_actions import actions_for  # noqa: E402
from drivepull.ui.widgets import DOT_ROLE  # noqa: E402


def add(win, name, status, **kw):
    t = Task(name=name, dest=f"/x/{name}", size=1000, md5="", source={"id": name}, status=status)
    for k, v in kw.items():
        setattr(t, k, v)
    win.svc.manager.tasks.append(t)
    return t


def label(win, t):
    return win._dl_rows[t.uid].text(5)


def test_status_labels(win):
    soon = time.time() + 30
    nas = add(win, "a.mov", "offline", retry_at=soon,
              error="저장 위치에 닿지 않습니다: [WinError 64] 지정된 네트워크 이름을 더 이상 사용할 수 없습니다")
    lim = add(win, "b.jpg", "offline", retry_at=soon, error="구글 요청 제한: 서버 응답 429")
    net = add(win, "c.mov", "offline", retry_at=soon, error="연결이 끊겼습니다: x")
    unz = add(win, "d.zip", "unzipping", verify_bytes=400, done_bytes=1000)
    gone = add(win, "e.zip", "done", unzipped="/x/e", zip_removed=True, note="압축 풂: 파일 3개 → e")
    kept = add(win, "f.zip", "done", unzipped="/x/f", note="압축 풂: 파일 3개 → f")
    bad = add(win, "g.zip", "done", note="압축을 풀지 못함: 암호가 걸린 zip (zip 파일은 그대로 있어요)", verified=True)
    plain = add(win, "h.mov", "done", verified=True)
    win._refresh_downloads()
    assert label(win, nas).startswith("저장 위치 끊김 · ") and label(win, nas).endswith("초 후 재시도")
    assert label(win, lim).startswith("구글 요청 제한 · ")
    assert label(win, net).startswith("연결 끊김 · ")
    assert label(win, unz) == "압축 푸는 중"
    assert label(win, gone) == "완료 · 압축 풀고 zip 삭제"
    assert label(win, kept) == "완료 · 압축 풂"
    assert label(win, bad) == "완료 · 압축 못 풂"
    assert label(win, plain) == "완료 · 검증됨"
    assert win._dl_rows[bad.uid].data(5, DOT_ROLE) == style.WARN          # 색은 앞의 점으로 알린다
    assert win._dl_rows[plain.uid].data(5, DOT_ROLE) == style.OK
    assert win._dl_rows[nas.uid].data(5, DOT_ROLE) == style.WARN
    assert "암호" in win._dl_rows[bad.uid].toolTip(5)
    assert "NAS" in win._dl_rows[nas.uid].toolTip(5)
    from drivepull.ui.widgets import PROGRESS_ROLE
    assert abs(win._dl_rows[unz.uid].data(2, PROGRESS_ROLE) - 0.4) < 1e-6       # 압축 푸는 진행률
    # 압축 푸는 중인 줄: 멈춤과 목록에서 삭제만 (취소는 없음)
    assert [a and a[1] for a in actions_for("unzipping")] == ["pause", None, "trash"]
    assert "압축" in actions_for("unzipping")[0][2]


def test_header_says_when_google_is_limiting(win):
    add(win, "a.jpg", "queued")
    win._refresh_downloads()
    assert "구글 요청 제한" not in win.total_lbl.text()
    win.svc.manager.pacer.hit()
    win._refresh_downloads()
    assert "구글 요청 제한" in win.total_lbl.text() and "쉬는 중" in win.total_lbl.text()
    assert win._pace_told
    win.svc.manager.pacer.hold_until = 0
    win._refresh_downloads()
    assert "작은 파일 3개씩" in win.total_lbl.text()


def test_open_folder_goes_to_the_unpacked_folder(win, monkeypatch, tmp_path):
    from drivepull.ui import main_window as mw
    opened = []
    monkeypatch.setattr(mw, "reveal", lambda p: opened.append(p) or "folder")
    folder = tmp_path / "e"
    folder.mkdir()
    t = add(win, "e.zip", "done", unzipped=str(folder), zip_removed=True)
    k = add(win, "k.zip", "done", unzipped=str(folder))
    win._open_folder([t.uid])
    win._open_folder([k.uid])
    assert opened == [str(folder), k.dest]              # zip 을 지웠으면 풀린 폴더, 남아 있으면 zip


def test_settings_have_the_new_switches(win):
    from drivepull.ui.settings_dialog import SettingsDialog
    s = win.s
    assert s.small_parallel and s.unzip and s.unzip_delete          # 기본은 모두 켜짐
    d = SettingsDialog(s, win)
    assert d.small.isChecked() and d.unzip.isChecked() and d.unzip_del.isChecked() and d.unzip_del.isEnabled()
    d.unzip.setChecked(False)
    assert not d.unzip_del.isEnabled()                              # 풀지 않으면 삭제도 의미 없음
    d.small.setChecked(False)
    d._save()
    assert not s.small_parallel and not s.unzip
    assert not win.svc.manager.wants_unzip(Task(name="a.zip", dest="/x/a.zip", source={}))
    s.unzip = True
    assert win.svc.manager.wants_unzip(Task(name="a.ZIP", dest="/x/a.ZIP", source={}))
    assert not win.svc.manager.wants_unzip(Task(name="a.mov", dest="/x/a.mov", source={}))


def test_batch_notice_mentions_zips_that_stayed(win, monkeypatch):
    a = add(win, "ok.mov", "done")
    b = add(win, "locked.zip", "done", note="압축을 풀지 못함: 암호가 걸린 zip (zip 파일은 그대로 있어요)")
    win._batch = {a.uid, b.uid}
    win._notify_batch([a, b])
    assert "압축을 못 푼 zip 1개: locked.zip" in win._last_notice[1]


def test_download_list_fits_the_smallest_window(win):
    """창을 가장 작게 줄여도 다운로드 목록에 가로 스크롤이 생기지 않아야 한다."""
    from PySide6.QtWidgets import QApplication
    add(win, "a.mov", "queued")
    win._switch_page(1)
    win.resize(win.minimumSize())
    win.show()
    win._refresh_downloads()
    for _ in range(5):
        QApplication.processEvents()
    hh = win.dl.header()
    total = sum(hh.sectionSize(c) for c in range(win.dl.columnCount()))
    assert total <= win.dl.viewport().width(), (total, win.dl.viewport().width())
    win.hide()
