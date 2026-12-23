from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, QVariantAnimation, QEasingCurve
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QPushButton, QStyledItemDelegate, QWidget, QStyle

from . import motion, style

PROGRESS_ROLE = Qt.UserRole + 10
STATUS_ROLE = Qt.UserRole + 11
UID_ROLE = Qt.UserRole + 1


def fmt_size(n) -> str:
    if n is None:
        return "-"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return "-"


def fmt_speed(bps: float) -> str:
    if bps <= 1:
        return ""
    return fmt_size(bps) + "/s"


def fmt_eta(sec) -> str:
    if sec is None or sec <= 0 or math.isinf(sec):
        return ""
    sec = int(sec)
    if sec < 60:
        return f"{sec}초"
    if sec < 3600:
        return f"{sec // 60}분 {sec % 60:02d}초"
    return f"{sec // 3600}시간 {sec % 3600 // 60:02d}분"


class Spinner(QWidget):
    """로딩 표시용 회전 원호."""

    def __init__(self, size: int = 18, color: str = style.ACCENT, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._color = QColor(color)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def start(self):
        self.show()
        self._timer.start(16)

    def stop(self):
        self._timer.stop()
        self.hide()

    def _tick(self):
        self._angle = (self._angle + 7) % 360
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(2, 2, self.width() - 4, self.height() - 4)
        pen = QPen(QColor(255, 255, 255, 36), 2)
        p.setPen(pen)
        p.drawEllipse(r)
        pen.setColor(self._color)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(r, int(-self._angle * 16), int(100 * 16))


class ProgressDelegate(QStyledItemDelegate):
    """표 안의 둥근 진행 막대."""

    COLORS = {
        "done": style.OK, "skipped": style.OK, "error": style.ERR, "paused": "#707070",
        "verifying": style.WARN, "waiting": style.WARN,
    }

    MOVING = ("downloading", "starting", "verifying")

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.shown: dict[str, float] = {}      # 화면에 그리는 값 (실제 값을 부드럽게 따라감)
        self.phase = 0.0
        self.timer = QTimer(view, interval=33, timeout=self._tick)

    def wake(self):
        """값이 바뀌었을 때 부른다. 움직일 게 없으면 스스로 멈춘다."""
        need = len(self.shown) != self.view.topLevelItemCount()
        for i in range(self.view.topLevelItemCount()):
            q = self.view.topLevelItem(i)
            val, st = q.data(2, PROGRESS_ROLE) or 0.0, q.data(2, STATUS_ROLE)
            cur = self.shown.setdefault(q.data(0, UID_ROLE), val)      # 표가 아직 안 보여도 시작 값은 기억해 둠
            need = need or cur != val or st in self.MOVING
        if need and self.view.isVisible() and not self.timer.isActive():
            self.timer.start()

    def _tick(self):
        busy = False
        alive = set()
        for i in range(self.view.topLevelItemCount()):
            q = self.view.topLevelItem(i)
            uid, val, st = q.data(0, UID_ROLE), q.data(2, PROGRESS_ROLE) or 0.0, q.data(2, STATUS_ROLE)
            alive.add(uid)
            cur = self.shown.get(uid, val)
            if not motion.enabled() or val < cur - 0.02 or abs(val - cur) < 0.0005:
                cur = val                      # 뒤로 가는 건(검증 시작, 처음부터 다시) 바로 바꿈
            else:
                cur += (val - cur) * 0.14
                busy = True
            self.shown[uid] = cur
            busy = busy or (st in self.MOVING and motion.enabled())
        for k in [k for k in self.shown if k not in alive]:
            del self.shown[k]
        self.phase = (self.phase + 0.018) % 1.0
        vp = self.view.viewport()
        vp.update(self.view.columnViewportPosition(2), 0, self.view.columnWidth(2), vp.height())
        if not busy or not self.view.isVisible():
            self.timer.stop()

    def paint(self, p: QPainter, opt, idx):
        if opt.state & QStyle.State_Selected:
            p.fillRect(opt.rect, QColor(style.SELECT))
        val = idx.data(PROGRESS_ROLE)
        status = idx.data(STATUS_ROLE) or ""
        if val is None:
            return
        val = self.shown.get(idx.siblingAtColumn(0).data(UID_ROLE), val)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(opt.rect).adjusted(6, 0, -6, 0)
        h = 4
        bar = QRectF(r.left(), r.center().y() - h / 2, r.width() - 44, h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#333333"))
        p.drawRoundedRect(bar, 2, 2)
        color = QColor(self.COLORS.get(status, style.ACCENT))
        if val > 0:
            fill = QRectF(bar.left(), bar.top(), max(h, bar.width() * min(1.0, val)), h)
            p.setBrush(color)
            p.drawRoundedRect(fill, 2, 2)
        if status == "starting" and motion.enabled():
            # 연결 중: 짧은 빛이 지나감 (진행률이 아직 없어도 멈춘 게 아님을 보여줌)
            w = bar.width() * 0.22
            x = bar.left() - w + (bar.width() + w) * self.phase
            p.setClipRect(bar)
            p.setBrush(QColor(style.MUTED))
            p.drawRoundedRect(QRectF(x, bar.top(), w, h), 2, 2)
            p.setClipping(False)
        p.setPen(QColor(style.MUTED))
        p.drawText(QRectF(bar.right() + 6, opt.rect.top(), 40, opt.rect.height()),
                   Qt.AlignVCenter | Qt.AlignRight, f"{val * 100:.0f}%")
        p.restore()


class MenuButton(QPushButton):
    """누르면 위로 메뉴가 열리는 버튼 (오른쪽에 화살표). setMenu 는 왼쪽 정렬 여백이 무시돼서 쓰지 않음."""

    def __init__(self, menu, parent=None):
        super().__init__(parent)
        self.menu_ = menu
        self.clicked.connect(self._open)

    def _open(self):
        self.menu_.setMinimumWidth(self.width())
        self.menu_.ensurePolished()
        self.menu_.aboutToShow.emit()        # 내용을 먼저 채워야 높이를 알 수 있음
        h = self.menu_.sizeHint().height()
        self.menu_.popup(self.mapToGlobal(QPoint(0, -h - 4)))

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(style.MUTED), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        x, y = self.width() - 17, self.height() / 2
        p.drawPolyline([QPointF(x - 4, y + 2), QPointF(x, y - 2), QPointF(x + 4, y + 2)])


class FadeIn:
    """페이지 전환 시 살짝 페이드인."""

    def __init__(self, widget: QWidget):
        from PySide6.QtWidgets import QGraphicsOpacityEffect
        self.w = widget
        self.eff = QGraphicsOpacityEffect(widget)
        widget.setGraphicsEffect(self.eff)
        self.anim = QVariantAnimation(widget)
        self.anim.setDuration(180)
        self.anim.setStartValue(0.0)
        self.anim.setEndValue(1.0)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.valueChanged.connect(lambda v: self.eff.setOpacity(v))
        # 효과는 전환할 때만 켠다 (QGraphicsOpacityEffect 기본값이 0.7 이라 켜두면 화면이 어둡게 보임)
        self.eff.setEnabled(False)
        self.anim.finished.connect(lambda: self.eff.setEnabled(False))

    def play(self):
        if not motion.enabled():
            return
        self.anim.stop()
        self.eff.setOpacity(0.0)
        self.eff.setEnabled(True)
        self.anim.start()


# ---------------------------------------------------------------- 아이콘 (글꼴에 의존하지 않게 직접 그림)
def make_icon(kind: str, color: str = "#c4c4c4", size: int = 16):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QIcon, QPainterPath, QPixmap
    pm = QPixmap(size * 2, size * 2)   # 고해상도 화면 대응
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    c = QColor(color)
    s = float(size)
    pen = QPen(c, 1.8)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    if kind == "pause":
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(s * 0.25, s * 0.2, s * 0.17, s * 0.6), 1.5, 1.5)
        p.drawRoundedRect(QRectF(s * 0.58, s * 0.2, s * 0.17, s * 0.6), 1.5, 1.5)
    elif kind == "play":
        path = QPainterPath(QPointF(s * 0.3, s * 0.18))
        path.lineTo(s * 0.3, s * 0.82)
        path.lineTo(s * 0.82, s * 0.5)
        path.closeSubpath()
        p.setPen(QPen(c, 1.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(c)
        p.drawPath(path)
    elif kind == "retry":
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(s * 0.2, s * 0.2, s * 0.6, s * 0.6), 60 * 16, 290 * 16)
        path = QPainterPath(QPointF(s * 0.62, s * 0.1))
        path.lineTo(s * 0.78, s * 0.27)
        path.lineTo(s * 0.56, s * 0.34)
        p.drawPath(path)
    elif kind == "cancel":
        p.setPen(pen)
        p.drawLine(QPointF(s * 0.27, s * 0.27), QPointF(s * 0.73, s * 0.73))
        p.drawLine(QPointF(s * 0.73, s * 0.27), QPointF(s * 0.27, s * 0.73))
    elif kind == "trash":
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawLine(QPointF(s * 0.18, s * 0.28), QPointF(s * 0.82, s * 0.28))
        p.drawLine(QPointF(s * 0.4, s * 0.16), QPointF(s * 0.6, s * 0.16))
        p.drawRoundedRect(QRectF(s * 0.27, s * 0.28, s * 0.46, s * 0.56), 2, 2)
        p.drawLine(QPointF(s * 0.43, s * 0.42), QPointF(s * 0.43, s * 0.72))
        p.drawLine(QPointF(s * 0.57, s * 0.42), QPointF(s * 0.57, s * 0.72))
    elif kind == "folder":
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        path = QPainterPath(QPointF(s * 0.15, s * 0.3))
        path.lineTo(s * 0.15, s * 0.8)
        path.lineTo(s * 0.85, s * 0.8)
        path.lineTo(s * 0.85, s * 0.38)
        path.lineTo(s * 0.5, s * 0.38)
        path.lineTo(s * 0.42, s * 0.25)
        path.lineTo(s * 0.15, s * 0.25)
        path.closeSubpath()
        p.drawPath(path)
    elif kind in ("prev", "next"):
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        path = QPainterPath()
        if kind == "next":
            path.moveTo(s * 0.22, s * 0.2)
            path.lineTo(s * 0.22, s * 0.8)
            path.lineTo(s * 0.66, s * 0.5)
            p.drawRect(QRectF(s * 0.68, s * 0.2, s * 0.12, s * 0.6))
        else:
            path.moveTo(s * 0.78, s * 0.2)
            path.lineTo(s * 0.78, s * 0.8)
            path.lineTo(s * 0.34, s * 0.5)
            p.drawRect(QRectF(s * 0.2, s * 0.2, s * 0.12, s * 0.6))
        path.closeSubpath()
        p.drawPath(path)
    elif kind in ("volume", "muted"):
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        path = QPainterPath(QPointF(s * 0.12, s * 0.38))
        path.lineTo(s * 0.3, s * 0.38)
        path.lineTo(s * 0.52, s * 0.18)
        path.lineTo(s * 0.52, s * 0.82)
        path.lineTo(s * 0.3, s * 0.62)
        path.lineTo(s * 0.12, s * 0.62)
        path.closeSubpath()
        p.drawPath(path)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        if kind == "volume":
            p.drawArc(QRectF(s * 0.42, s * 0.3, s * 0.3, s * 0.4), -50 * 16, 100 * 16)
            p.drawArc(QRectF(s * 0.4, s * 0.16, s * 0.48, s * 0.68), -50 * 16, 100 * 16)
        else:
            p.drawLine(QPointF(s * 0.64, s * 0.36), QPointF(s * 0.88, s * 0.64))
            p.drawLine(QPointF(s * 0.88, s * 0.36), QPointF(s * 0.64, s * 0.64))
    elif kind in ("asc", "desc"):
        p.setPen(pen)
        y1, y2 = (s * 0.2, s * 0.8) if kind == "asc" else (s * 0.8, s * 0.2)
        p.drawLine(QPointF(s * 0.5, y1), QPointF(s * 0.5, y2))
        p.drawLine(QPointF(s * 0.5, y1), QPointF(s * 0.3, y1 + (s * 0.22 if kind == "asc" else -s * 0.22)))
        p.drawLine(QPointF(s * 0.5, y1), QPointF(s * 0.7, y1 + (s * 0.22 if kind == "asc" else -s * 0.22)))
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------- 정렬
_NUM = __import__("re").compile(r"(\d+)")


def natural_key(name: str):
    """A2 < A10 처럼 숫자를 숫자로 비교 (클립 이름 A001_C002 정렬용)."""
    return [int(x) if x.isdigit() else x.lower() for x in _NUM.split(name)]
