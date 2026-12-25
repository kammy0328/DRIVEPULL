"""링크 감시 화면."""
from __future__ import annotations

import time

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox, QToolButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from . import style
from .columns import Columns
from .glass import Panel
from .widgets import DOT_ROLE, NumDelegate, StatusDelegate, make_icon

UID = Qt.UserRole + 1


def ago(ts: float) -> str:
    if not ts:
        return "-"
    s = int(time.time() - ts)
    if s < 60:
        return "방금"
    if s < 3600:
        return f"{s // 60}분 전"
    if s < 86400:
        return f"{s // 3600}시간 전"
    return time.strftime("%Y-%m-%d", time.localtime(ts))


class WatchActions(QWidget):
    clicked = Signal(str, str)

    def __init__(self, uid: str):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(2)
        self.paused = None
        self.btns = {}
        for act, icon, tip in (("check", "retry", "지금 확인"), ("toggle", "pause", "감시 멈춤"),
                               ("delete", "trash", "감시 삭제 (받은 파일은 그대로)")):
            b = QToolButton()
            b.setIcon(make_icon(icon))
            b.setIconSize(QSize(16, 16))
            b.setFixedSize(28, 26)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, a=act: self.clicked.emit(a, uid))
            self.btns[act] = b
            lay.addWidget(b)
        lay.addStretch(1)

    def set_paused(self, on: bool):
        if on != self.paused:
            self.paused = on
            self.btns["toggle"].setIcon(make_icon("play" if on else "pause"))
            self.btns["toggle"].setToolTip("감시 다시 시작" if on else "감시 멈춤")


class WatchPage(QWidget):
    open_link = Signal(str)

    def __init__(self, svc, settings, parent=None):
        super().__init__(parent)
        self.w = svc.watcher
        self.s = settings
        self.rows: dict[str, QTreeWidgetItem] = {}
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        head = QHBoxLayout()
        head.setSpacing(8)
        names = QVBoxLayout()
        names.setSpacing(3)
        t = QLabel("링크 감시")
        t.setObjectName("pageTitle")
        names.addWidget(t)
        sub = QLabel("새로 올라온 파일만 자동으로 받아요 (앱이 켜져 있는 동안)")
        sub.setObjectName("muted")
        names.addWidget(sub)
        head.addLayout(names)
        head.addStretch(1)
        self.every = QSpinBox()
        self.every.setRange(3, 240)
        self.every.setSuffix("분마다 확인")
        self.every.setValue(settings.watch_minutes)
        self.every.setMinimumWidth(150)
        self.every.lineEdit().setTextMargins(10, 0, 0, 0)
        self.every.valueChanged.connect(self._set_every)
        head.addWidget(self.every)
        b = QPushButton("모두 지금 확인")
        b.clicked.connect(lambda: (self.w.check_now(), self.refresh()))
        head.addWidget(b)
        v.addLayout(head)

        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderLabels(["이름", "상태", "마지막 확인", "받은 새 파일", "저장 위치", ""])
        self.tree.headerItem().setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
        self.cols = Columns(self.tree, "watch3", settings, {0: 290, 1: 190, 2: 100, 3: 100, 4: 190, 5: 104},
                            fixed=(5,), fill_col=0)
        self.tree.setItemDelegateForColumn(1, StatusDelegate(self.tree))
        for col in (2, 3):
            self.tree.setItemDelegateForColumn(col, NumDelegate(self.tree))
        self.tree.itemDoubleClicked.connect(self._open)
        v.addWidget(Panel(self.tree), 1)
        self.empty = QLabel("아직 감시하는 링크가 없어요\n링크를 불러온 뒤 목록 위의 '감시 등록'을 누르세요")
        self.empty.setObjectName("emptySub")
        self.empty.setAlignment(Qt.AlignCenter)
        v.addWidget(self.empty, 1)
        self.timer = QTimer(self, interval=1000, timeout=self.refresh)
        self.refresh()

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()
        self.timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()

    def _set_every(self, n: int):
        self.s.watch_minutes = n
        self.s.save()

    def refresh(self):
        watches = self.w.snapshot()
        ids = {w.uid for w in watches}
        for uid in [u for u in self.rows if u not in ids]:
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(self.rows.pop(uid)))
        for w in watches:
            q = self.rows.get(w.uid)
            if q is None:
                q = self.rows[w.uid] = QTreeWidgetItem([w.name])
                q.setData(0, UID, w.uid)
                q.setToolTip(0, w.url)
                q.setText(4, w.save_dir)
                q.setToolTip(4, w.save_dir)
                q.setForeground(4, QColor(style.MUTED))
                q.setForeground(2, QColor(style.MUTED))
                q.setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
                self.tree.addTopLevelItem(q)
                acts = WatchActions(w.uid)
                acts.clicked.connect(self._action)
                self.tree.setItemWidget(q, 5, acts)
            if w.uid in self.w.checking:
                text, color, dot = "확인 중", style.TEXT, style.TINT
            elif w.paused:
                text, color, dot = "멈춤", style.MUTED, style.FAINT
            elif w.last_error:
                text, color, dot = f"확인 실패: {w.last_error}", style.ERR, style.ERR
            elif w.last_new:
                text, color, dot = f"새 파일 {w.last_new:,}개 받기 시작", style.TEXT, style.OK
            else:
                text, color, dot = ("새 파일 없음" if w.last_check else "곧 확인"), style.MUTED, style.OK
            q.setText(1, text)
            q.setToolTip(1, w.last_error)
            q.setForeground(1, QColor(color))
            q.setData(1, DOT_ROLE, dot)
            q.setText(2, ago(w.last_check))
            q.setText(3, f"{w.total_new:,}개" if w.total_new else "-")
            a = self.tree.itemWidget(q, 5)
            if a is not None:
                a.set_paused(w.paused)
        self.tree.setVisible(bool(watches))
        self.empty.setVisible(not watches)

    def _action(self, act: str, uid: str):
        w = self.w.get(uid)
        if w is None:
            return
        if act == "check":
            self.w.check_now([uid])
        elif act == "toggle":
            self.w.set_paused(uid, not w.paused)
        elif act == "delete":
            r = QMessageBox.question(self, "감시 삭제", f"'{w.name}' 감시를 삭제할까요?\n받은 파일은 그대로 있어요.")
            if r == QMessageBox.Yes:
                self.w.remove(uid)
        self.refresh()

    def _open(self, q, _col):
        w = self.w.get(q.data(0, UID))
        if w is not None:
            self.open_link.emit(w.url)
