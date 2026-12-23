"""DRIVEPULL 로고: 여러 연결(나란한 막대)이 모여 아래쪽 화살표가 되는 모양."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QWidget

from . import style

BARS = (0.42, 0.70, 1.0, 0.70, 0.42)
BARS_SMALL = (0.56, 1.0, 0.56)      # 20px 이하: 막대 3개라야 뭉개지지 않음
FILL = 0.62                         # 막대 폭 / 간격


def draw_mark(p: QPainter, r: QRectF, color: str, small: bool = False) -> None:
    bars = BARS_SMALL if small else BARS
    pitch = r.width() / (len(bars) - 1 + FILL)
    w = pitch * FILL
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    for i, h in enumerate(bars):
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
    p.setBrush(QColor(style.ACCENT))
    p.drawRoundedRect(tile, tile.width() * 0.23, tile.width() * 0.23)
    mx = tile.width() * (0.24 if small else 0.23)
    my = tile.width() * 0.24
    draw_mark(p, tile.adjusted(mx, my + tile.width() * 0.02, -mx, -my + tile.width() * 0.02), style.ON_ACCENT, small)
    p.end()
    return im


class LogoMark(QWidget):
    def __init__(self, size: int = 20, color: str = style.TEXT, parent=None):
        super().__init__(parent)
        self._c = color
        self.setFixedSize(QSize(size, size))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        draw_mark(p, QRectF(self.rect()).adjusted(1, 1, -1, -1), self._c)
