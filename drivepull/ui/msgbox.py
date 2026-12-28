"""안내 창. 맥에서는 Qt 가 시스템 기본 창(밝은 색, 영어 단추)으로 바꿔 띄우므로, 앱의 모양을 쓰는 창으로 고정한다."""
from __future__ import annotations

from PySide6.QtWidgets import QMessageBox as _Box

from ..config import MAC


class _AppBox(_Box):          # QMessageBox 를 상속하면 Qt 가 시스템 창을 쓰지 않는다
    @classmethod
    def _ask(cls, icon, parent, title, text, buttons, default):
        box = cls(icon, title, text, buttons, parent)
        if default != _Box.NoButton:
            box.setDefaultButton(default)
        return _Box.StandardButton(box.exec())

    @classmethod
    def question(cls, parent, title, text, buttons=_Box.Yes | _Box.No, default=_Box.NoButton):
        return cls._ask(_Box.Question, parent, title, text, buttons, default)

    @classmethod
    def warning(cls, parent, title, text, buttons=_Box.Ok, default=_Box.NoButton):
        return cls._ask(_Box.Warning, parent, title, text, buttons, default)

    @classmethod
    def information(cls, parent, title, text, buttons=_Box.Ok, default=_Box.NoButton):
        return cls._ask(_Box.Information, parent, title, text, buttons, default)


QMessageBox = _AppBox if MAC else _Box
