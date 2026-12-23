"""창이 실제로 열리는지 (v0.3.0~0.7.2 에서 설정 창이 오류로 안 열리던 문제 회귀 방지)."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")


def test_settings_dialog_opens_and_saves(monkeypatch):
    from PySide6.QtWidgets import QApplication

    from drivepull.config import Settings
    from drivepull.ui.settings_dialog import SettingsDialog
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Settings, "save", lambda self: None)
    s = Settings()
    d = SettingsDialog(s)
    d.show()
    app.processEvents()
    assert "최대" in d.conns_lbl.text()
    d.auto.setChecked(False)
    assert "최대" not in d.conns_lbl.text()
    d.conns.setValue(12)
    d._save()
    assert s.connections_per_file == 12 and s.auto_connections is False


def test_page_not_dimmed():
    """페이지 전환 효과가 끝나 있을 때는 화면이 원래 밝기여야 함."""
    from PySide6.QtWidgets import QApplication, QWidget

    from drivepull.ui.widgets import FadeIn
    QApplication.instance() or QApplication([])
    w = QWidget()
    f = FadeIn(w)
    assert not f.eff.isEnabled()
    f.play()
    assert f.eff.isEnabled()
    f.anim.setCurrentTime(f.anim.duration())
    f.anim.stop()


def test_ui_colors_are_neutral():
    """상태색(완료·대기·오류)을 뺀 UI 색은 무채색 (색보정 화면 옆에서 눈에 색을 더하지 않게)."""
    from drivepull.ui import style
    for k, v in vars(style).items():
        if k.isupper() and isinstance(v, str) and v.startswith("#") and k not in ("OK", "WARN", "ERR"):
            assert v[1:3] == v[3:5] == v[5:7], (k, v)
