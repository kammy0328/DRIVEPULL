"""다운로드 목록 각 줄의 버튼(일시정지/재개, 취소, 삭제).

줄마다 버튼 위젯을 만들면 파일이 수천 개일 때 목록을 여는 데 몇 초씩 걸려서, 아이콘을 직접 그리고 클릭 위치로 판단한다.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QToolTip

from ..engine import PARKED, UNFINISHED
from . import style
from .widgets import STATUS_ROLE, UID_ROLE, make_icon

SLOT_W, SLOT_H, PAD, GAP, ICON = 28, 26, 4, 2, 16
OPEN = ("downloading", "starting", "verifying", "moving", "queued") + PARKED


def actions_for(status: str) -> list:
    """자리 3개에 놓을 (동작, 아이콘, 설명). 없는 자리는 None."""
    if status == "unzipping":
        first = ("toggle", "pause", "압축 풀기 멈춤 (zip 파일은 그대로)")
    elif status in OPEN:
        first = ("toggle", "pause", "일시정지")
    elif status in ("done", "skipped"):
        first = ("toggle", "folder", "폴더 열기")
    elif status in ("error", "canceled"):
        first = ("toggle", "retry", "다시 받기" if status == "canceled" else "다시 시도")
    else:
        first = ("toggle", "play", "재개")
    cancel = ("cancel", "cancel", "취소 (받던 임시 파일 삭제)") if status in UNFINISHED else None
    delete = ("delete", "trash", "목록에서 삭제 (받은 파일은 그대로)" if status in ("done", "skipped", "unzipping")
              else "목록에서 삭제 (받던 임시 파일도 삭제)")
    return [first, cancel, delete]


class RowActions(QStyledItemDelegate):
    clicked = Signal(str, str)   # 동작, uid
    EVENTS = (QEvent.MouseMove, QEvent.Leave, QEvent.MouseButtonPress, QEvent.MouseButtonDblClick,
              QEvent.MouseButtonRelease, QEvent.ToolTip)

    def __init__(self, view, column: int):
        super().__init__(view)
        self.view, self.column = view, column
        self.hover = None        # (uid, 자리)
        self.pressed = None
        self.icons: dict = {}
        self.vp = view.viewport()
        self.vp.setMouseTracking(True)
        self.vp.installEventFilter(self)

    def _rect(self, cell: QRect, slot: int) -> QRect:
        return QRect(cell.left() + PAD + slot * (SLOT_W + GAP), cell.center().y() - SLOT_H // 2, SLOT_W, SLOT_H)

    def hit(self, pos):
        """pos 에 있는 버튼: (uid, 자리, (동작, 아이콘, 설명)) 또는 None."""
        idx = self.view.indexAt(pos)
        if not idx.isValid() or idx.column() != self.column:
            return None
        cell = self.view.visualRect(idx)
        acts = actions_for(idx.siblingAtColumn(2).data(STATUS_ROLE) or "")
        for slot, a in enumerate(acts):
            if a is not None and self._rect(cell, slot).contains(pos):
                return idx.siblingAtColumn(0).data(UID_ROLE), slot, a
        return None

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t not in self.EVENTS:     # 관계없는 이벤트(창이 닫힐 때 오는 것 포함)에는 아무것도 건드리지 않음
            return False
        vp = self.vp
        if t == QEvent.MouseMove:
            h = self.hit(ev.position().toPoint())
            new = (h[0], h[1]) if h else None
            if new != self.hover:
                self.hover = new
                vp.setCursor(Qt.PointingHandCursor if h else Qt.ArrowCursor)
                vp.update()
        elif t == QEvent.Leave:
            if self.hover is not None:
                self.hover = None
                vp.unsetCursor()
                vp.update()
        elif t in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and ev.button() == Qt.LeftButton:
            h = self.hit(ev.position().toPoint())
            self.pressed = (h[0], h[1]) if h else None
            if h:
                vp.update()
                return True          # 버튼 위에서는 줄 선택·더블클릭으로 넘기지 않음
        elif t == QEvent.MouseButtonRelease and ev.button() == Qt.LeftButton and self.pressed is not None:
            h = self.hit(ev.position().toPoint())
            was, self.pressed = self.pressed, None
            vp.update()
            if h and (h[0], h[1]) == was:
                self.clicked.emit(h[2][0], h[0])
            return True
        elif t == QEvent.ToolTip:
            h = self.hit(ev.pos())
            if h:
                QToolTip.showText(ev.globalPos(), h[2][2], vp)
                return True
        return False

    def paint(self, p: QPainter, opt, idx):
        if opt.state & QStyle.State_Selected:
            p.fillRect(opt.rect, QColor(style.SELECT))
        uid = idx.siblingAtColumn(0).data(UID_ROLE)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        for slot, a in enumerate(actions_for(idx.siblingAtColumn(2).data(STATUS_ROLE) or "")):
            if a is None:
                continue
            r = self._rect(opt.rect, slot)
            if self.hover == (uid, slot):
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(style.GLASS if self.pressed == (uid, slot) else style.GLASS_ON))
                p.drawRoundedRect(QRectF(r), 8, 8)
            icon = self.icons.get(a[1])
            if icon is None:
                icon = self.icons[a[1]] = make_icon(a[1])
            icon.paint(p, QRect(r.center().x() - ICON // 2 + 1, r.center().y() - ICON // 2 + 1, ICON, ICON))
        p.restore()
