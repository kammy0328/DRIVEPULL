"""화면 움직임. 사용자가 한 동작의 결과를 보여줄 때만 쓰고, Windows 나 맥에서 애니메이션을 꺼두면 바로 바뀐다."""
from __future__ import annotations

import functools
import sys

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRect, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QWidget

from . import style


@functools.lru_cache(maxsize=1)
def enabled() -> bool:
    """Windows 설정 > 접근성 > 시각 효과 > 애니메이션 효과."""
    if sys.platform == "darwin":
        from .. import mac
        try:
            return not mac.reduce_motion()
        except Exception:  # noqa: BLE001
            return True
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        v = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(v), 0)   # SPI_GETCLIENTAREAANIMATION
        return bool(v.value)
    except Exception:  # noqa: BLE001
        return True


def ms(n: int) -> int:
    return n if enabled() else 0


class TabLine(QWidget):
    """선택한 메뉴 뒤로 미끄러져 움직이는 바탕."""

    def __init__(self, parent: QWidget, buttons: list):
        super().__init__(parent)
        self.buttons = buttons
        self.current = buttons[0]
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.anim = QPropertyAnimation(self, b"geometry", self)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        for b in buttons:
            b.installEventFilter(self)
        self.show()

    def _target(self) -> QRect:
        return QRect(self.current.mapTo(self.parentWidget(), QPoint(0, 0)), self.current.size())

    def move_to(self, b):
        if b is self.current:
            return
        self.current = b
        self.anim.stop()
        if not enabled() or not self.isVisible():
            self.setGeometry(self._target())
            return
        self.anim.setDuration(ms(220))
        self.anim.setStartValue(self.geometry())
        self.anim.setEndValue(self._target())
        self.anim.start()

    def eventFilter(self, obj, ev):
        # 탭 글자가 바뀌거나 창 크기가 변하면 바로 따라감
        if ev.type() in (QEvent.Move, QEvent.Resize, QEvent.Show):
            QTimer.singleShot(0, self._snap)
        return False

    def _snap(self):
        if self.anim.state() == QPropertyAnimation.Running:
            self.anim.setEndValue(self._target())
        else:
            self.setGeometry(self._target())
        self.lower()

    def paintEvent(self, _):
        from .glass import paint_glass
        paint_glass(QPainter(self), self.rect(), 12, level=1.35, rim=1.0)


class Toast(QFrame):
    """화면 아래에 잠깐 떠오르는 알림. 레이아웃을 밀지 않고, 누르면 닫힌다."""

    def __init__(self, parent: QWidget, bottom: int = 78):
        super().__init__(parent)
        self.setObjectName("toast")
        self.bottom = bottom
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 11, 16, 11)
        self.lbl = QLabel()
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        self.eff = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.eff)
        self.anim = QVariantAnimation(self)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.valueChanged.connect(self._step)
        self.anim.finished.connect(self._done)
        self.timer = QTimer(self, singleShot=True, timeout=self.dismiss)
        self._closing = False
        self.hide()
        parent.installEventFilter(self)

    def text(self) -> str:
        return self.lbl.text() if self.isVisible() else ""

    def popup(self, text: str, error: bool = False):
        self.lbl.setText(text)
        self.setProperty("error", error)
        self.style().unpolish(self)
        self.style().polish(self)
        fm = self.lbl.fontMetrics()
        w = min(max((fm.horizontalAdvance(t) for t in text.split("\n")), default=0) + 4,
                max(240, self.parentWidget().width() - 160), 640)
        self.lbl.setFixedWidth(w)
        self.adjustSize()
        again = self.isVisible() and not self._closing
        self._closing = False
        self.show()
        self.raise_()
        self.timer.start(9000 if error else 4500)
        if again:
            self.anim.stop()
            self._step(1.0)
        else:
            self._run(0.0, 1.0, 240)

    def dismiss(self):
        if self.isVisible() and not self._closing:
            self._closing = True
            self._run(1.0, 0.0, 160)

    def _run(self, a, b, dur):
        self.anim.stop()
        self.anim.setDuration(max(1, ms(dur)))
        self.anim.setStartValue(a)
        self.anim.setEndValue(b)
        self._step(a)
        self.anim.start()

    def _step(self, v):
        self.eff.setOpacity(float(v))
        pw = self.parentWidget()
        self.move((pw.width() - self.width()) // 2,
                  pw.height() - self.bottom - self.height() + int((1 - float(v)) * 14))

    def _done(self):
        if self._closing:
            self._closing = False
            self.hide()

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Resize and self.isVisible():
            self._step(1.0)
        return False

    def mousePressEvent(self, _):
        self.dismiss()


class DropOverlay(QWidget):
    """링크를 창 위로 끌고 왔을 때 덮는 안내."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._v = 0.0
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(max(1, ms(140)))
        self.anim.valueChanged.connect(self._step)
        self.anim.finished.connect(lambda: self._v == 0 and self.hide())
        self.hide()

    def _step(self, v):
        self._v = float(v)
        self.update()

    def set_on(self, on: bool):
        if on:
            self.setGeometry(self.parentWidget().rect())
            self.show()
            self.raise_()
        self.anim.stop()
        self.anim.setStartValue(self._v)
        self.anim.setEndValue(1.0 if on else 0.0)
        self.anim.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setOpacity(self._v)
        p.fillRect(self.rect(), QColor(7, 7, 8, 246))
        m = int(26 - 8 * self._v)
        p.setPen(QPen(QColor(style.TINT), 1.5, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(self.rect().adjusted(m, m, -m, -m), 14, 14)
        f = p.font()
        f.setPixelSize(20)
        f.setWeight(f.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(style.TEXT))
        p.drawText(self.rect(), Qt.AlignCenter, "여기에 놓으면 목록을 불러와요")
