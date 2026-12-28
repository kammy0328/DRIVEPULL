"""DRIVEPULL 로고: 여러 연결(나란한 막대)이 모여 아래쪽 화살표가 되는 모양."""
from __future__ import annotations

import math

from PySide6.QtCore import QElapsedTimer, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QWidget

from . import motion, style

BARS = (0.42, 0.70, 1.0, 0.70, 0.42)
BARS_SMALL = (0.56, 1.0, 0.56)      # 20px 이하: 막대 3개라야 뭉개지지 않음
FILL = 0.62                         # 막대 폭 / 간격
ICON_TILE, ICON_MARK = "#f2f2f2", "#161616"      # 앱 아이콘은 포인트 색과 상관없이 늘 같은 모양


def draw_mark(p: QPainter, r: QRectF, color: str, small: bool = False, flow: float | None = None,
              amount: float = 1.0) -> None:
    """flow(초)가 있으면 막대가 차례로 흘러내리는 움직임. amount 0 이면 멈춘 모양."""
    bars = BARS_SMALL if small else BARS
    pitch = r.width() / (len(bars) - 1 + FILL)
    w = pitch * FILL
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    for i, h in enumerate(bars):
        if flow is not None:
            wave = 0.5 + 0.5 * math.sin(flow * 5.0 - abs(i - len(bars) // 2) * 0.9)
            h *= 1 - 0.55 * amount * wave
        p.drawRoundedRect(QRectF(r.x() + i * pitch, r.y(), w, h * r.height()), w / 2, w / 2)


def app_icon(size: int) -> QImage:
    im = QImage(size, size, QImage.Format_ARGB32)
    im.fill(Qt.transparent)
    p = QPainter(im)
    p.setRenderHint(QPainter.Antialiasing)
    small = size <= 20
    pad = 0 if size <= 32 else size * 0.04
    tile = QRectF(pad, pad, size - 2 * pad, size - 2 * pad)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ICON_TILE))
    p.drawRoundedRect(tile, tile.width() * 0.23, tile.width() * 0.23)
    mx = tile.width() * (0.24 if small else 0.23)
    my = tile.width() * 0.24
    draw_mark(p, tile.adjusted(mx, my + tile.width() * 0.02, -mx, -my + tile.width() * 0.02), ICON_MARK, small)
    p.end()
    return im


def menu_bar_icon():
    """맥 메뉴 막대용: 배경 없이 모양만. 밝은·어두운 메뉴 막대에 맞춰 맥이 색을 정한다."""
    from PySide6.QtGui import QIcon, QPixmap
    icon = QIcon()
    for scale in (1, 2, 3):
        im = QImage(18 * scale, 18 * scale, QImage.Format_ARGB32)
        im.fill(Qt.transparent)
        p = QPainter(im)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(scale, scale)
        draw_mark(p, QRectF(2, 3, 14, 12.5), "#000000", scale == 1)
        p.end()
        im.setDevicePixelRatio(scale)
        icon.addPixmap(QPixmap.fromImage(im))
    icon.setIsMask(True)
    return icon


class LogoMark(QWidget):
    def __init__(self, size: int = 20, color: str = style.TEXT, parent=None):
        super().__init__(parent)
        self._c = color
        self.setFixedSize(QSize(size, size))
        self._on = False
        self._amt = 0.0
        self._t = QElapsedTimer()
        self._timer = QTimer(self, interval=33, timeout=self._tick)

    def set_active(self, on: bool):
        """받는 중·불러오는 중이면 막대가 움직인다. 멈출 때는 원래 모양으로 부드럽게 돌아온다."""
        if on == self._on or (on and not motion.enabled()):
            return
        self._on = on
        if on and not self._timer.isActive():
            self._t.start()
            self._timer.start()

    def _tick(self):
        self._amt += ((1.0 if self._on else 0.0) - self._amt) * 0.12
        if not self._on and self._amt < 0.01:
            self._amt = 0.0
            self._timer.stop()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        draw_mark(p, QRectF(self.rect()).adjusted(1, 1, -1, -1), self._c,
                  flow=self._t.elapsed() / 1000 if self._amt else None, amount=self._amt)
