"""0.16 화면: 검은 유리 디자인, 포인트 색 고르기, 글꼴."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication  # noqa: E402

from drivepull.engine import Task  # noqa: E402
from drivepull.ui import style  # noqa: E402
from drivepull.ui.widgets import DOT_ROLE  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    a = QApplication.instance() or QApplication([])
    style.apply(a, "blue", str(tmp_path))
    yield a
    style.apply(a, "blue", str(tmp_path))


def test_bundled_font_is_loaded_without_hinting(app):
    """글꼴은 앱에 넣어 둔 Pretendard. Windows 100% 화면에서 획 굵기가 들쭉날쭉하지 않게 힌팅을 끈다."""
    from PySide6.QtGui import QFont, QFontDatabase
    for name in style.FONT_FILES:
        assert os.path.exists(os.path.join(style.assets_dir(), "fonts", name)), name
    assert "Pretendard" in QFontDatabase.families()
    f = app.font()
    assert f.family() == "Pretendard" and f.pixelSize() == style.BASE_PX
    assert f.hintingPreference() == QFont.PreferNoHinting
    assert style.tabular(QFont(f)).family() == "Pretendard"


def test_accent_can_be_switched_live(app, tmp_path):
    for key, (_, fill, hi, tint, on) in style.ACCENTS.items():
        style.apply(app, key, str(tmp_path))
        assert style.accent == key and style.ACCENT == fill and style.TINT == tint and style.ON_ACCENT == on
        assert fill in app.styleSheet()
        assert os.path.exists(tmp_path / f"check-{key}.svg")          # 체크 표시도 그 색에 맞춰 다시 그림
    style.apply(app, "없는 색", str(tmp_path))
    assert style.accent == style.DEFAULT_ACCENT


def test_settings_accent_previews_and_reverts(app, tmp_path, monkeypatch):
    """포인트 색은 고르는 즉시 화면에 보이고, 취소하면 원래대로, 저장하면 남는다."""
    from drivepull.config import Settings
    from drivepull.ui.settings_dialog import SettingsDialog
    monkeypatch.setattr(Settings, "save", lambda self: None)
    monkeypatch.setattr(style, "write_icons", lambda folder, _w=style.write_icons: _w(str(tmp_path)))
    s = Settings()
    assert s.accent == "blue"
    d = SettingsDialog(s)
    d.swatches.picked.emit("mint")
    assert style.accent == "mint" and d.accent_lbl.text() == "민트"
    d.reject()
    assert style.accent == "blue" and s.accent == "blue"
    d = SettingsDialog(s)
    d.swatches.picked.emit("silver")
    d._save()
    assert s.accent == "silver" and style.accent == "silver"


def test_accent_setting_survives_a_restart(tmp_path, monkeypatch):
    import drivepull.config as C
    monkeypatch.setattr(C, "SETTINGS_PATH", tmp_path / "settings.json")
    s = C.Settings.load()
    s.accent = "violet"
    s.save()
    assert C.Settings.load().accent == "violet"


def test_switch_works_like_a_checkbox(app):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from drivepull.ui.glass import Switch
    sw = Switch("받는 동안 PC 절전 막기")
    seen = []
    sw.toggled.connect(seen.append)
    sw.resize(sw.sizeHint())
    sw.show()
    assert sw.sizeHint().width() > 150 and not sw.isChecked()
    QTest.mouseClick(sw, Qt.LeftButton, pos=QPoint(12, sw.height() // 2))
    assert sw.isChecked() and seen == [True]
    QTest.keyClick(sw, Qt.Key_Space)
    assert not sw.isChecked() and seen == [True, False]
    sw.setChecked(True)
    assert not sw.grab().isNull()
    sw.setEnabled(False)
    assert not sw.grab().isNull()
    sw.hide()


def test_swatches_pick_by_click(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from drivepull.ui.glass import Swatches
    w = Swatches("blue")
    got = []
    w.picked.connect(got.append)
    w.resize(w.sizeHint())
    w.show()
    keys = list(style.ACCENTS)
    QTest.mouseClick(w, Qt.LeftButton, pos=w.spot(keys[2]).center().toPoint())
    assert got == [keys[2]] and w.current == keys[2]
    assert not w.grab().isNull()
    w.hide()


def test_table_panel_hides_with_its_table(win):
    """표를 숨기고 빈 화면 안내를 보여줄 때, 표를 담은 유리판만 덩그러니 남으면 안 된다."""
    panel = win.dl.parentWidget()
    assert type(panel).__name__ == "Panel"
    win._switch_page(1)
    win._refresh_downloads()
    QApplication.processEvents()
    assert win.dl.isHidden() and panel.isHidden() and not win.empty_dl.isHidden()
    t = Task(name="a.mov", dest="/x/a.mov", size=1000, md5="", source={"id": "a"}, status="queued")
    win.svc.manager.tasks.append(t)
    win._refresh_downloads()
    QApplication.processEvents()
    assert not win.dl.isHidden() and not panel.isHidden() and win.empty_dl.isHidden()


def test_status_color_is_a_dot_not_colored_text(win):
    """상태는 색 글자 대신 앞의 점으로 구분한다 (글자는 차분하게, 오류만 빨갛게)."""
    def add(name, status, **kw):
        t = Task(name=name, dest=f"/x/{name}", size=1000, md5="", source={"id": name}, status=status)
        for k, v in kw.items():
            setattr(t, k, v)
        win.svc.manager.tasks.append(t)
        return t
    run = add("a.mov", "downloading", done_bytes=300)
    done = add("b.mov", "done", verified=True)
    bad = add("c.mov", "error", error="디스크 공간이 부족합니다")
    wait = add("d.mov", "queued")
    win._refresh_downloads()
    row = win._dl_rows
    assert row[run.uid].data(5, DOT_ROLE) == style.TINT
    assert row[done.uid].data(5, DOT_ROLE) == style.OK
    assert row[bad.uid].data(5, DOT_ROLE) == style.ERR
    assert row[wait.uid].data(5, DOT_ROLE) == style.FAINT
    name = lambda t: row[t.uid].foreground(5).color().name()        # noqa: E731
    assert name(run) == style.TEXT and name(done) == style.MUTED and name(bad) == style.ERR
    win._switch_page(1)
    QApplication.processEvents()
    assert not win.dl.viewport().grab().isNull()                      # 점 그리는 대리자가 오류 없이 그림


def test_menus_get_rounded_translucent_windows(app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMenu
    m = QMenu()
    m.addAction("폴더 열기")
    m.ensurePolished()
    assert m.testAttribute(Qt.WA_TranslucentBackground)
    assert m.windowFlags() & Qt.FramelessWindowHint


def test_glass_widgets_paint(win):
    """유리판·바탕을 그리는 코드가 크기 0이나 작은 창에서도 오류 없이 돈다."""
    from drivepull.ui.glass import Canvas, GlassFrame
    c = Canvas()
    for size in ((0, 0), (1, 1), (300, 200), (1240, 800)):
        c.resize(*size)
        g = GlassFrame(18, 1.0)
        g.resize(*size)
        if size[0]:
            assert not c.grab().isNull() and not g.grab().isNull()
    g = GlassFrame(18, 1.0)
    g.resize(200, 60)
    before = g.grab().toImage()
    g.set_lit(True)
    assert g.grab().toImage() != before                              # 입력칸에 초점이 가면 테두리가 밝아짐
    assert not win.grab().isNull()


def test_standard_buttons_and_edit_menu_are_korean(app):
    """Qt 가 만드는 Yes / No / OK 와 입력칸 오른쪽 클릭 메뉴(Paste 등)도 한글. 다른 글자는 건드리지 않는다."""
    from PySide6.QtWidgets import QLineEdit, QMessageBox
    b = QMessageBox(QMessageBox.Question, "t", "x", QMessageBox.Yes | QMessageBox.No | QMessageBox.Ok | QMessageBox.Cancel)
    assert sorted(x.text() for x in b.buttons()) == sorted(["예", "아니요", "확인", "취소"])
    edit = QLineEdit()
    menu = edit.createStandardContextMenu()
    words = [a.text().split("\t")[0] for a in menu.actions() if a.text()]
    assert "붙여넣기" in words and "복사" in words and not any(w.isascii() for w in words), words
    assert app.translate("MainWindow", "hello") == "hello"            # 옮길 말이 없으면 원래 글자 그대로
    assert app.translate("QPlatformTheme", "Abort") == "Abort"


def test_message_boxes_use_our_icons_and_combo_popup_is_styled(app, tmp_path):
    from PySide6.QtWidgets import QComboBox, QStyledItemDelegate
    qss = app.styleSheet()
    for name in ("ask", "info", "warn", "stop"):
        assert f"{name}-blue.svg" in qss and os.path.exists(tmp_path / f"{name}-blue.svg"), name
    c = QComboBox()
    c.addItems(["이름순", "크기순"])
    c.ensurePolished()
    assert type(c.itemDelegate()) is QStyledItemDelegate              # 펼친 목록의 줄이 스타일시트를 따름
    assert "combobox-popup: 0" in qss


def test_dark_gradients_are_dithered(app):
    """어두운 그라데이션은 8비트 화면에서 동심원 줄무늬(밴딩)가 생긴다. 창 바탕과 유리판은 크기가 정해지면
    알갱이를 섞은 그림으로 바뀌어 줄무늬가 없어야 한다 (색보정용 모니터에서 특히 잘 보임)."""
    from PySide6.QtGui import QColor
    from drivepull.ui.glass import Canvas, GlassFrame

    def longest_run(im, y):
        row = [QColor(im.pixel(x, y)).blue() for x in range(240, im.width())]
        best = cur = 1
        for a, b in zip(row, row[1:]):
            cur = cur + 1 if a == b else 1
            best = max(best, cur)
        return best
    c = Canvas()
    c.resize(1240, 800)
    c.show()
    plain = longest_run(c.grab().toImage(), 60)             # 크기가 바뀌는 동안: 바로 그린 그림
    assert c._settle.isActive()                             # 멈추면 고운 그림으로 바꿀 예약
    c.bake()
    smooth = longest_run(c.grab().toImage(), 60)
    assert plain > 60 and smooth < plain / 2, (plain, smooth)
    key = c._pm_key
    c.resize(1000, 700)
    assert c._key() != key and not c.grab().isNull()        # 크기가 바뀌면 예전 그림을 쓰지 않음
    g = GlassFrame(18, 1.0)
    g.resize(600, 500)
    g.bake()
    assert g._pm is not None and g._pm.hasAlphaChannel()    # 유리판은 반투명한 채로
    c.hide()


def test_hover_and_selection_cover_hand_painted_cells(win):
    """직접 그리는 칸(진행률·상태·버튼)도 줄 바탕을 같이 그린다. 안 그러면 선택한 줄에서 그 칸만 비어 보인다."""
    from PySide6.QtGui import QColor
    for i in range(2):
        win.svc.manager.tasks.append(Task(name=f"a{i}.mov", dest=f"/x/a{i}.mov", size=1000, md5="",
                                          source={"id": str(i)}, status="queued"))
    win._switch_page(1)
    win._refresh_downloads()
    QApplication.processEvents()
    row = win.dl.topLevelItem(0)
    vp = win.dl.viewport()

    def cell_color(col):
        r = win.dl.visualItemRect(row)
        x = win.dl.columnViewportPosition(col) + win.dl.columnWidth(col) - 3
        return QColor(vp.grab().toImage().pixel(x, r.top() + 4)).name()
    before = [cell_color(c) for c in (1, 2, 5, 6)]
    win.dl.setCurrentItem(row)
    QApplication.processEvents()
    after = [cell_color(c) for c in (1, 2, 5, 6)]
    assert all(a != b for a, b in zip(after, before)), (before, after)
    assert len(set(after[:3])) == 1                         # 보통 칸과 직접 그리는 칸의 바탕이 같은 색


def test_tabular_digits_only_in_number_columns(win):
    """숫자 칸만 폭이 같은 숫자. 파일 이름까지 그렇게 하면 숫자 사이가 벌어져 보인다."""
    from PySide6.QtGui import QFont
    from drivepull.ui.widgets import NumDelegate
    tnum = QFont.Tag("tnum")
    assert tnum not in win.dl.font().featureTags() and tnum not in win.tree.font().featureTags()
    for view, cols in ((win.dl, (1, 3, 4)), (win.tree, (2, 4, 5))):
        for c in cols:
            assert isinstance(view.itemDelegateForColumn(c), NumDelegate), (view, c)
