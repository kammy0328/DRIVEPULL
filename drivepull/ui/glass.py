"""유리판 모양의 부품: 빛이 비치는 바탕, 유리 패널, 스위치, 포인트 색 고르기."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QCheckBox, QFrame, QWidget

from . import motion, style


def glass_path(r: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    radius = min(radius, r.height() / 2, r.width() / 2)
    path.addRoundedRect(r, radius, radius)
    return path


def paint_glass(p: QPainter, rect, radius: float = 16.0, level: float = 1.0, rim: float = 1.0,
                tint: str | None = None) -> None:
    """유리판 하나. 위쪽이 조금 더 밝고(빛이 위에서 옴), 가장자리 위쪽에 가는 빛 테두리가 맺힌다.
    level: 판의 밝기 배율, tint: 판에 섞을 색(선택 표시 등)."""
    r = QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5)
    path = glass_path(r, radius)
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(r.topLeft(), r.bottomLeft())
    base = QColor(tint) if tint else QColor(255, 255, 255)
    top, bottom = QColor(base), QColor(base)
    k = 1.0 if not tint else 2.2
    top.setAlphaF(min(1.0, 0.085 * level * k))
    bottom.setAlphaF(min(1.0, 0.04 * level * k))
    g.setColorAt(0.0, top)
    g.setColorAt(1.0, bottom)
    p.fillPath(path, g)
    if rim > 0:
        edge = QLinearGradient(r.topLeft(), r.bottomLeft())
        hi = QColor(255, 255, 255) if not tint else QColor(tint).lighter(150)
        a, b = QColor(hi), QColor(hi)
        a.setAlphaF(min(1.0, 0.26 * rim))
        b.setAlphaF(min(1.0, 0.05 * rim))
        edge.setColorAt(0.0, a)
        edge.setColorAt(0.55, b)
        edge.setColorAt(1.0, b)
        p.setPen(QPen(edge, 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
    p.restore()


class Canvas(QWidget):
    """창 바탕: 검은 바탕에 포인트 색 빛이 왼쪽 위와 오른쪽 아래에서 아주 옅게 번진다.
    그 위의 유리판들이 이 빛을 받아 평평한 회색으로 보이지 않는다."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pm: QPixmap | None = None
        self._key = None

    def _render(self) -> QPixmap:
        dpr = self.devicePixelRatioF()
        w, h = max(1, self.width()), max(1, self.height())
        pm = QPixmap(int(w * dpr), int(h * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(QColor(style.CANVAS))
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        glow = QColor(style.GLOW)
        silver = style.accent == "silver"

        def light(cx, cy, radius, strength):
            g = QRadialGradient(QPointF(cx, cy), radius)
            for at, k in ((0.0, 1.0), (0.25, 0.62), (0.5, 0.3), (0.75, 0.1), (1.0, 0.0)):
                c = QColor(glow)
                c.setAlphaF(strength * k * (0.45 if silver else 1.0))
                g.setColorAt(at, c)
            p.fillRect(QRectF(0, 0, w, h), g)
        light(w * 0.30, -h * 0.10, max(w, h) * 0.62, 0.20)
        light(w * 1.02, h * 1.05, max(w, h) * 0.50, 0.11)
        p.end()
        return pm

    def paintEvent(self, _):
        key = (self.width(), self.height(), self.devicePixelRatioF(), style.accent)
        if self._pm is None or key != self._key:
            self._pm, self._key = self._render(), key
        QPainter(self).drawPixmap(0, 0, self._pm)


class GlassFrame(QFrame):
    """유리 패널. 스타일시트 대신 직접 그려서 위쪽 가장자리의 빛을 표현한다."""

    def __init__(self, radius: float = 18.0, level: float = 1.0, parent=None):
        super().__init__(parent)
        self.radius, self.level = radius, level
        self.lit = False            # 입력 중인 칸: 테두리를 포인트 색으로
        self.setAttribute(Qt.WA_StyledBackground, False)

    def set_lit(self, on: bool):
        if on != self.lit:
            self.lit = on
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        paint_glass(p, self.rect(), self.radius, self.level * (1.25 if self.lit else 1.0))
        if self.lit:
            p.setRenderHint(QPainter.Antialiasing)
            c = QColor(style.TINT)
            c.setAlphaF(0.8)
            p.setPen(QPen(c, 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawPath(glass_path(QRectF(self.rect()).adjusted(0.6, 0.6, -0.6, -0.6), self.radius))


class Switch(QCheckBox):
    """켜고 끄는 스위치 (설정 화면). 글자는 스위치 오른쪽에."""
    W, H = 38, 22

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.PointingHandCursor)
        self._pos = 0.0
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(max(1, motion.ms(150)))
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.valueChanged.connect(self._step)
        self.toggled.connect(self._go)

    def _step(self, v):
        self._pos = float(v)
        self.update()

    def _go(self, on: bool):
        self.anim.stop()
        if not self.isVisible() or not motion.enabled():
            self._step(1.0 if on else 0.0)
            return
        self.anim.setStartValue(self._pos)
        self.anim.setEndValue(1.0 if on else 0.0)
        self.anim.start()

    def setChecked(self, on: bool):
        super().setChecked(on)
        if self.anim.state() != QVariantAnimation.Running:
            self._pos = 1.0 if on else 0.0

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(self.W + 12 + fm.horizontalAdvance(self.text()) + 4, max(self.H + 8, fm.height() + 10))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on = self.isEnabled()
        y = (self.height() - self.H) / 2
        track = QRectF(0.5, y + 0.5, self.W - 1, self.H - 1)
        off_c = QColor(255, 255, 255, 34)
        on_c = QColor(style.ACCENT)
        t = self._pos
        c = QColor(int(off_c.red() + (on_c.red() - off_c.red()) * t), int(off_c.green() + (on_c.green() - off_c.green()) * t),
                   int(off_c.blue() + (on_c.blue() - off_c.blue()) * t))
        c.setAlphaF((off_c.alphaF() + (1.0 - off_c.alphaF()) * t) * (1.0 if on else 0.45))
        p.setPen(QPen(QColor(255, 255, 255, 30), 1))
        p.setBrush(c)
        p.drawRoundedRect(track, self.H / 2, self.H / 2)
        d = self.H - 6
        x = 3 + (self.W - d - 6) * t
        knob = QColor("#ffffff" if on else "#8c8c94")
        if style.accent == "silver" and t > 0.5:
            knob = QColor(style.ON_ACCENT)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 60))
        p.drawEllipse(QRectF(x, y + 4, d, d))
        p.setBrush(knob)
        p.drawEllipse(QRectF(x, y + 3, d, d))
        p.setPen(QColor(style.TEXT if on else style.FAINT))
        p.setFont(self.font())
        p.drawText(QRectF(self.W + 12, 0, self.width() - self.W - 12, self.height()), Qt.AlignVCenter | Qt.AlignLeft,
                   self.text())
        if self.hasFocus() and self.focusPolicy() != Qt.NoFocus and self.property("kbd"):
            fc = QColor(style.TINT)
            p.setPen(QPen(fc, 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(track.adjusted(-2.5, -2.5, 2.5, 2.5), self.H / 2 + 2, self.H / 2 + 2)


class Swatches(QWidget):
    """포인트 색 고르기: 동그란 색 견본."""
    picked = Signal(str)
    D, GAP = 24, 12

    def __init__(self, current: str, parent=None):
        super().__init__(parent)
        self.keys = list(style.ACCENTS)
        self.current = current if current in style.ACCENTS else style.DEFAULT_ACCENT
        self.hover = None
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)          # 키보드: Tab 으로 와서 ← → 로 고름
        self.setFixedSize(len(self.keys) * (self.D + self.GAP) - self.GAP + 8, self.D + 10)

    def _rect(self, i: int) -> QRectF:
        return QRectF(4 + i * (self.D + self.GAP), 5, self.D, self.D)

    def _at(self, pos):
        for i, k in enumerate(self.keys):
            if self._rect(i).adjusted(-5, -5, 5, 5).contains(QPointF(pos)):
                return k
        return None

    def spot(self, key: str) -> QRectF:
        return self._rect(self.keys.index(key))

    def pick(self, key: str):
        if key in self.keys and key != self.current:
            self.current = key
            self.update()
            self.picked.emit(key)

    def keyPressEvent(self, e):
        step = {Qt.Key_Left: -1, Qt.Key_Right: 1}.get(e.key())
        if step is None:
            return super().keyPressEvent(e)
        self.pick(self.keys[(self.keys.index(self.current) + step) % len(self.keys)])

    def mouseMoveEvent(self, e):
        k = self._at(e.position())
        if k != self.hover:
            self.hover = k
            self.setToolTip(style.ACCENTS[k][0] if k else "")
            self.update()

    def leaveEvent(self, _):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        k = self._at(e.position())
        if k:
            self.pick(k)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for i, k in enumerate(self.keys):
            r = self._rect(i)
            _, fill, hi, _tint, _on = style.ACCENTS[k]
            g = QLinearGradient(r.topLeft(), r.bottomLeft())
            g.setColorAt(0, QColor(hi))
            g.setColorAt(1, QColor(fill))
            p.setPen(Qt.NoPen)
            p.setBrush(g)
            p.drawEllipse(r)
            if k == self.current:
                p.setPen(QPen(QColor(style.TEXT), 1.6))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(r.adjusted(-3.5, -3.5, 3.5, 3.5))
            elif k == self.hover:
                p.setPen(QPen(QColor(255, 255, 255, 90), 1.2))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(r.adjusted(-3.5, -3.5, 3.5, 3.5))


class Panel(GlassFrame):
    """표를 담는 유리판. 안의 표를 숨기면 판도 같이 숨는다 (빈 판만 남지 않게)."""

    def __init__(self, inner: QWidget, radius: float = 18.0, level: float = 0.62, margins=(6, 4, 6, 6)):
        super().__init__(radius, level)
        from PySide6.QtWidgets import QVBoxLayout
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*margins)
        lay.addWidget(inner)
        self.inner = inner
        inner.installEventFilter(self)
        self.setVisible(not inner.isHidden())

    def eventFilter(self, obj, ev):
        from PySide6.QtCore import QEvent
        if obj is self.inner:
            if ev.type() == QEvent.ShowToParent:
                self.show()
            elif ev.type() == QEvent.HideToParent:
                self.hide()
        return False
