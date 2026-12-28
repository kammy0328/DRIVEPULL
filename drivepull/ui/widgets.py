from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import threading
import time
from functools import lru_cache, wraps

from PySide6.QtCore import (QEasingCurve, QEventLoop, QObject, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation,
                            Signal)
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QLabel, QPushButton, QStyledItemDelegate, QWidget, QStyle

from ..log import log
from . import motion, style

PROGRESS_ROLE = Qt.UserRole + 10
STATUS_ROLE = Qt.UserRole + 11
DOT_ROLE = Qt.UserRole + 12       # 상태 칸 앞의 점 색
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


def fmt_ago(ts: float) -> str:
    """얼마 전인지. 일주일이 넘으면 날짜."""
    if not ts:
        return ""
    s = int(time.time() - ts)
    if s < 60:
        return "방금"
    if s < 3600:
        return f"{s // 60}분 전"
    if s < 86400:
        return f"{s // 3600}시간 전"
    if s < 7 * 86400:
        return f"{s // 86400}일 전"
    return time.strftime("%Y-%m-%d", time.localtime(ts))


class _Done(QObject):
    fired = Signal()


def off_screen(fn, *args, slow=None):
    """저장 위치에 물어보는 일을 뒤에서 한다. NAS 가 꺼져 있으면 수십 초씩 걸리는데 그동안 화면이 멈추지 않게.
    fn 의 결과를 돌려주고, 기다리는 중에 앱이 끝나면 None. fn 에서 난 오류는 그대로 올린다. 오래 걸리면 slow() 를 부른다."""
    got, done, loop = {}, _Done(), QEventLoop()

    def run():
        try:
            got["v"] = fn(*args)
        except Exception as e:  # noqa: BLE001
            got["e"] = e
        done.fired.emit()
    done.fired.connect(loop.quit)
    th = threading.Thread(target=run, daemon=True, name="disk")
    th.start()
    th.join(0.2)                    # 보통은 바로 끝남
    if th.is_alive():
        late = QTimer(singleShot=True, interval=800)
        if slow is not None:
            late.timeout.connect(slow)
        late.start()
        loop.exec()
        late.stop()
    if "e" in got:
        raise got["e"]
    return got.get("v")


def reveal(path: str) -> str:
    """탐색기에서 파일을 선택해 보여준다. "file" = 파일을 보여줌, "folder" = 파일이 없어 폴더만 엶, "" = 둘 다 없음."""
    target = path if path and os.path.exists(path) else os.path.dirname(path or "")
    if not target or not os.path.exists(target):
        return ""
    is_file = os.path.isfile(target)
    try:
        if sys.platform == "win32":
            if is_file:
                # 경로에 쉼표가 있으면 따옴표가 있어야 함 (없으면 엉뚱하게 '문서' 폴더가 열림)
                subprocess.Popen(f'explorer /select,"{os.path.normpath(target)}"')
            else:
                os.startfile(target)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", target])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(target) if is_file else target])
    except OSError:
        return ""
    return "file" if is_file else "folder"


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

    def __init__(self, size: int = 18, color: str | None = None, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._color = color           # None 이면 포인트 색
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
        pen.setColor(QColor(self._color or style.TINT))
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(r, int(-self._angle * 16), int(100 * 16))


class ProgressDelegate(QStyledItemDelegate):
    """표 안의 둥근 진행 막대."""

    @staticmethod
    def color_of(status: str) -> str | None:
        """상태에 따른 막대 색. None 이면 포인트 색(받는 중)."""
        if status in ("done", "skipped"):
            return style.OK
        if status == "error":
            return style.ERR
        if status in ("paused", "canceled"):
            return style.DIM
        if status in ("verifying", "moving", "unzipping", "waiting", "offline"):
            return style.WARN
        return None

    MOVING = ("downloading", "starting", "verifying", "moving", "unzipping")

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.shown: dict[str, float] = {}      # 화면에 그리는 값 (실제 값을 부드럽게 따라감)
        self.live: dict[str, tuple] = {}       # 지금 움직이는 줄만
        self.phase = 0.0
        self._ticked = 0.0
        self.timer = QTimer(view, interval=33, timeout=self._tick)

    def wake(self, rows: dict | None = None, alive=None):
        """값이 바뀌었을 때 부른다. rows: {uid: (값, 상태)} 중 움직이는 줄만 따라가고, 움직일 게 없으면 스스로 멈춘다.
        (줄이 수천 개여도 매 프레임 전부 훑지 않게, 받는 중이거나 값이 바뀐 줄만 넘겨받는다.)"""
        if rows is None:
            rows = {}
            for i in range(self.view.topLevelItemCount()):
                q = self.view.topLevelItem(i)
                rows[q.data(0, UID_ROLE)] = (q.data(2, PROGRESS_ROLE) or 0.0, q.data(2, STATUS_ROLE))
            alive = set(rows)
        live = {}
        for uid, (val, st) in rows.items():
            cur = self.shown.setdefault(uid, val)      # 표가 아직 안 보여도 시작 값은 기억해 둠
            if cur != val or st in self.MOVING:
                live[uid] = (val, st)
        self.live = live
        if alive is not None:
            for k in [k for k in self.shown if k not in alive]:
                del self.shown[k]
        if live and self.view.isVisible() and not self.timer.isActive():
            self._ticked = time.monotonic()
            self.timer.start()

    def _tick(self):
        busy = False
        on = motion.enabled()
        now = time.monotonic()
        frames = min(6.0, max(0.5, (now - self._ticked) / 0.033))     # 화면을 드물게 그리는 컴퓨터에서도 같은 시간에 따라감
        self._ticked = now
        for uid, (val, st) in self.live.items():
            cur = self.shown.get(uid, val)
            if not on or val < cur - 0.02 or abs(val - cur) < 0.0005:
                cur = val                      # 뒤로 가는 건(검증 시작, 처음부터 다시) 바로 바꿈
            else:
                cur += (val - cur) * (1 - 0.86 ** frames)
                busy = True
            self.shown[uid] = cur
            busy = busy or (st in self.MOVING and on)
        self.phase = (self.phase + 0.018) % 1.0
        vp = self.view.viewport()
        vp.update(self.view.columnViewportPosition(2), 0, self.view.columnWidth(2), vp.height())
        if not busy or not self.view.isVisible():
            self.timer.stop()

    def paint(self, p: QPainter, opt, idx):
        item_bg(p, opt)
        val = idx.data(PROGRESS_ROLE)
        status = idx.data(STATUS_ROLE) or ""
        if val is None:
            return
        val = self.shown.get(idx.siblingAtColumn(0).data(UID_ROLE), val)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(opt.rect).adjusted(6, 0, -6, 0)
        h = 5
        bar = QRectF(r.left(), r.center().y() - h / 2, r.width() - 46, h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(style.GLASS_ON))
        p.drawRoundedRect(bar, h / 2, h / 2)
        if val > 0:
            fill = QRectF(bar.left(), bar.top(), max(h, bar.width() * min(1.0, val)), h)
            p.setBrush(bar_brush(fill, self.color_of(status)))
            p.drawRoundedRect(fill, h / 2, h / 2)
        if status == "starting" and motion.enabled():
            # 연결 중: 짧은 빛이 지나감 (진행률이 아직 없어도 멈춘 게 아님을 보여줌)
            w = bar.width() * 0.22
            x = bar.left() - w + (bar.width() + w) * self.phase
            p.setClipRect(bar)
            p.setBrush(QColor(style.TINT))
            p.drawRoundedRect(QRectF(x, bar.top(), w, h), h / 2, h / 2)
            p.setClipping(False)
        f = style.tabular(p.font())
        f.setPixelSize(12)
        p.setFont(f)
        p.setPen(QColor(style.MUTED))
        p.drawText(QRectF(bar.right() + 6, opt.rect.top(), 40, opt.rect.height()),
                   Qt.AlignVCenter | Qt.AlignRight, f"{val * 100:.0f}%")
        p.restore()


def bar_brush(fill: QRectF, color: str | None = None):
    """진행 막대 채움. 받는 중은 포인트 색, 나머지는 상태 색. 한 가지 색으로 채운다."""
    return QColor(color if color is not None else style.ACCENT_HI)


class StatusDelegate(QStyledItemDelegate):
    """상태 칸: 색 점 하나와 글자. 색은 점에만 써서 표가 알록달록해지지 않게 한다."""

    def paint(self, p: QPainter, opt, idx):
        item_bg(p, opt)
        text = idx.data(Qt.DisplayRole) or ""
        dot = idx.data(DOT_ROLE)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        x = opt.rect.left() + 8
        if dot:
            c = QColor(dot)
            halo = QColor(c)
            halo.setAlphaF(0.22)
            cy = opt.rect.center().y() + 0.5
            p.setPen(Qt.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(x + 4, cy), 6.5, 6.5)
            p.setBrush(c)
            p.drawEllipse(QPointF(x + 4, cy), 3.5, 3.5)
            x += 18
        fg = idx.data(Qt.ForegroundRole)
        p.setPen(fg.color() if fg is not None else QColor(style.TEXT))
        p.setFont(style.tabular(QFont(opt.font)))        # 남은 초가 바뀔 때 글자가 좌우로 흔들리지 않게
        r = QRectF(x, opt.rect.top(), max(0, opt.rect.right() - x - 4), opt.rect.height())
        p.drawText(r, Qt.AlignVCenter | Qt.AlignLeft, p.fontMetrics().elidedText(text, Qt.ElideRight, int(r.width())))
        p.restore()


class NumDelegate(QStyledItemDelegate):
    """숫자 칸(크기·속도·시간·날짜): 폭이 같은 숫자로 그려서 줄마다 자리가 맞고 값이 바뀌어도 흔들리지 않는다.
    이름 칸에는 쓰지 않는다 (숫자 사이가 벌어져 보임)."""

    def initStyleOption(self, opt, idx):
        super().initStyleOption(opt, idx)
        opt.font = style.tabular(QFont(opt.font))


def item_bg(p: QPainter, opt) -> None:
    """직접 그리는 칸도 줄 바탕(마우스 올림·선택)은 다른 칸과 똑같이 (안 그러면 그 칸만 비어 보임)."""
    w = opt.widget
    if w is not None:
        w.style().drawPrimitive(QStyle.PE_PanelItemViewItem, opt, p, w)
    elif opt.state & QStyle.State_Selected:
        p.fillRect(opt.rect, QColor(style.SELECT))


class NavButton(QPushButton):
    """왼쪽 메뉴 버튼. 오른쪽에 개수를 표시할 수 있다."""

    def __init__(self, text: str, icon: str, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.setIconSize(QSize(18, 18))
        self.setObjectName("nav")
        self.setCursor(Qt.PointingHandCursor)
        self._kind = icon
        self._n = 0
        self.toggled.connect(lambda *_: self.sync_icon())
        self.sync_icon()

    def sync_icon(self):
        """선택한 메뉴의 아이콘만 포인트 색."""
        self.setIcon(make_icon(self._kind, style.TINT if self.isChecked() else "#9d9da7", 18))

    def setText(self, t: str):
        super().setText("  " + t if t else "")       # 아이콘과 글자 사이 간격

    def set_count(self, n: int):
        if n != self._n:
            self._n = n
            self.setAccessibleDescription(f"{n}개" if n else "")
            self.update()

    def count(self) -> int:
        return self._n

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self._n:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = style.tabular(p.font())
        f.setPixelSize(11)
        f.setWeight(f.Weight.DemiBold)
        p.setFont(f)
        t = f"{self._n:,}"
        w = max(22, p.fontMetrics().horizontalAdvance(t) + 14)
        r = QRectF(self.width() - w - 10, (self.height() - 20) / 2, w, 20)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(style.ACCENT))
        p.drawRoundedRect(r, 10, 10)
        p.setPen(QColor(style.ON_ACCENT))
        p.drawText(r, Qt.AlignCenter, t)


class ElideLabel(QLabel):
    """칸이 좁으면 가운데를 줄여서 보여주는 글자."""

    def setText(self, t: str):
        super().setText(t)
        self.setToolTip(t)

    def minimumSizeHint(self):
        return QSize(40, super().minimumSizeHint().height())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        p.drawText(self.rect(), int(self.alignment()) | Qt.TextSingleLine,
                   self.fontMetrics().elidedText(self.text(), Qt.ElideMiddle, self.width()))


class Bar(QWidget):
    """얇은 전체 진행 막대. 값이 바뀌면 부드럽게 따라간다."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(5)
        self._v = 0.0
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(380)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.valueChanged.connect(self._step)

    def _step(self, v):
        self._v = float(v)
        self.update()

    def set_value(self, v: float):
        v = max(0.0, min(1.0, v))
        if self.anim.state() == QVariantAnimation.Running and self.anim.endValue() == v:
            return
        self.anim.stop()
        if not motion.enabled() or not self.isVisible() or v < self._v:
            self._step(v)
        elif v != self._v:
            self.anim.setStartValue(self._v)
            self.anim.setEndValue(v)
            self.anim.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        h = float(self.height())
        p.setBrush(QColor(style.GLASS_ON))
        p.drawRoundedRect(QRectF(self.rect()), h / 2, h / 2)
        if self._v > 0:
            fill = QRectF(0, 0, max(h, self.width() * self._v), h)
            p.setBrush(bar_brush(fill))
            p.drawRoundedRect(fill, h / 2, h / 2)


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


# 16×16 좌표의 선 아이콘. o = 원, r = 둥근 사각형, l = 꺾은선
LINE_ICONS = {
    "files": [("r", 2.2, 2.7, 11.6, 10.6, 2.2), ("l", [(5, 6.3), (11, 6.3)]), ("l", [(5, 9.7), (9, 9.7)])],
    "download": [("l", [(8, 2.4), (8, 9.8)]), ("l", [(4.9, 6.9), (8, 10), (11.1, 6.9)]),
                 ("l", [(2.6, 10.8), (2.6, 13.4), (13.4, 13.4), (13.4, 10.8)])],
    "watch": [("o", 8, 8, 5.8), ("l", [(8, 4.7), (8, 8), (10.3, 9.5)])],
    "settings": [("l", [(2.4, 5), (7.4, 5)]), ("l", [(11.4, 5), (13.6, 5)]), ("o", 9.4, 5, 1.9),
                 ("l", [(2.4, 11), (4.6, 11)]), ("l", [(8.6, 11), (13.6, 11)]), ("o", 6.6, 11, 1.9)],
    "user": [("o", 8, 5.3, 2.7), ("l", [(2.8, 13.4), (3.5, 11.4), (5.4, 10.3), (10.6, 10.3), (12.5, 11.4), (13.2, 13.4)])],
    "search": [("o", 7, 7, 4.3), ("l", [(10.3, 10.3), (13.5, 13.5)])],
    "list": [("l", [(2.5, 4), (13.5, 4)]), ("l", [(2.5, 8), (13.5, 8)]), ("l", [(2.5, 12), (13.5, 12)])],
    "grid": [("r", x, y, 4.6, 4.6, 1.2) for x in (2.5, 8.9) for y in (2.5, 8.9)],
    "recent": [("l", [(4.5, 6.4), (8, 9.8), (11.5, 6.4)])],
    "history": [("o", 8, 8, 5.8), ("l", [(5.3, 8.2), (7.2, 10.1), (10.8, 6.2)])],
    "first": [("l", [(3.4, 3), (12.6, 3)]), ("l", [(8, 13.2), (8, 6.2)]), ("l", [(4.9, 9.2), (8, 6.1), (11.1, 9.2)])],
    "gauge": [("l", [(2.6, 11.6), (2.4, 9.6), (3.2, 6.9), (5.2, 4.6), (8, 3.7), (10.8, 4.6), (12.8, 6.9),
                     (13.6, 9.6), (13.4, 11.6)]), ("l", [(8, 10.4), (10.6, 6.9)])],
    "folder_line": [("l", [(2.2, 12.8), (2.2, 3.6), (6.2, 3.6), (7.8, 5.4), (13.8, 5.4), (13.8, 12.8), (2.2, 12.8)])],
}


# ---------------------------------------------------------------- 아이콘 (글꼴에 의존하지 않게 직접 그림)
def make_icon(kind: str, color: str = "#c2c2cc", size: int = 16):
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
    elif kind in LINE_ICONS:
        pen.setWidthF(1.35 * size / 16)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        k = s / 16
        for shape in LINE_ICONS[kind]:
            if shape[0] == "o":
                p.drawEllipse(QPointF(shape[1] * k, shape[2] * k), shape[3] * k, shape[3] * k)
            elif shape[0] == "r":
                p.drawRoundedRect(QRectF(*(v * k for v in shape[1:5])), shape[5] * k, shape[5] * k)
            else:
                p.drawPolyline([QPointF(x * k, y * k) for x, y in shape[1]])
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------- 정렬
_NUM = re.compile(r"(\d+)")


def safe_lt(fn):
    """정렬 비교 중에 오류가 나면 Qt 안에서 앱이 통째로 꺼진다. 어떤 경우에도 순서가 틀릴 뿐 꺼지지는 않게."""
    @wraps(fn)
    def lt(self, other):
        try:
            return bool(fn(self, other))
        except Exception:  # noqa: BLE001
            log.exception("정렬 비교 실패: %r / %r", self.text(0), other.text(0))
            return False
    return lt


@lru_cache(maxsize=65536)
def natural_key(name: str) -> tuple:
    """A2 < A10 처럼 숫자를 숫자로 비교 (클립 이름 A001_C002 정렬용).
    나눈 조각은 글자, 숫자, 글자 … 순서다. isdigit() 로 고르면 '①01.mov' 의 ① 도 숫자라고 해서 오류가 나고 앱이 꺼졌음."""
    return tuple(int(x) if i % 2 else x.lower() for i, x in enumerate(_NUM.split(name)))
