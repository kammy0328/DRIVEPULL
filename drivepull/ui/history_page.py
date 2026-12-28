"""받은 기록 화면: 언제 무엇을 어디에 받았는지."""
from __future__ import annotations

import ntpath
import os
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..config import MAC
from . import style
from .columns import Columns
from .glass import EmptyState, Panel
from .msgbox import QMessageBox
from .widgets import NumDelegate, fmt_size, make_icon, natural_key, off_screen, reveal, safe_lt

FID = Qt.UserRole + 1
SORT = Qt.UserRole + 2
LIMIT = 3000        # 화면에 그리는 최대 줄 수 (최근 것부터)


def folder_of(path: str) -> str:
    return os.path.dirname(path) or ntpath.dirname(path)


class HistItem(QTreeWidgetItem):
    @safe_lt
    def __lt__(self, other):
        tw = self.treeWidget()
        col = tw.sortColumn() if tw else 2
        a, b = self.data(col, SORT), other.data(col, SORT)
        if a is None or b is None or a == b:
            return natural_key(self.text(0)) < natural_key(other.text(0))
        return a < b


class HistoryPage(QWidget):
    toast = Signal(str, bool)

    def __init__(self, svc, settings, parent=None):
        super().__init__(parent)
        self.h = svc.history
        self._ver = -1
        self._built_at = 0.0     # 마지막으로 목록을 그린 때와 걸린 시간
        self._cost = 0.0
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        head = QHBoxLayout()
        head.setSpacing(8)
        names = QVBoxLayout()
        names.setSpacing(3)
        t = QLabel("받은 기록")
        t.setObjectName("pageTitle")
        names.addWidget(t)
        self.sub = QLabel("")
        self.sub.setObjectName("muted")
        names.addWidget(self.sub)
        head.addLayout(names)
        head.addStretch(1)
        self.b_forget = QPushButton("기록에서 지우기")
        self.b_forget.setObjectName("ghost")
        self.b_forget.setToolTip("기록만 지워요. 받은 파일은 그대로 있고, 목록의 '받음' 표시가 사라져요.")
        self.b_forget.clicked.connect(self.forget_selected)
        self.b_open = QPushButton(" 폴더 열기")
        self.b_open.setIcon(make_icon("folder_line", "#d8d8d8"))
        self.b_open.clicked.connect(self.open_selected)
        for b in (self.b_forget, self.b_open):
            b.setCursor(Qt.PointingHandCursor)
            head.addWidget(b)
        self.search = QLineEdit()
        self.search.setPlaceholderText("검색")
        self.search.setToolTip("파일 이름이나 저장 위치")
        self.search.setFixedWidth(200)
        self.search.setClearButtonEnabled(True)
        self.search.addAction(make_icon("search", "#8a8a8a"), QLineEdit.LeadingPosition)
        self._search_timer = QTimer(self, singleShot=True, interval=150, timeout=lambda: self.refresh(force=True))
        self.search.textChanged.connect(lambda *_: self._search_timer.start())
        head.addWidget(self.search)
        v.addLayout(head)

        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderLabels(["이름", "크기", "받은 날짜", "저장 위치"])
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.headerItem().setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
        self.cols = Columns(self.tree, "history2", settings, {0: 380, 1: 88, 2: 150, 3: 300}, fill_col=0)
        for col in (1, 2):
            self.tree.setItemDelegateForColumn(col, NumDelegate(self.tree))
        self.tree.setSortingEnabled(True)
        self.tree.header().setSortIndicator(2, Qt.DescendingOrder)
        self.tree.itemDoubleClicked.connect(lambda q, _: self._open(q))
        self.tree.itemSelectionChanged.connect(self._sel_changed)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        QShortcut(QKeySequence.Delete, self.tree, self.forget_selected, context=Qt.WidgetShortcut)
        if MAC:                 # 맥 자판의 delete
            QShortcut(QKeySequence(Qt.Key_Backspace), self.tree, self.forget_selected, context=Qt.WidgetShortcut)
        v.addWidget(Panel(self.tree), 1)
        self.empty = EmptyState("history")
        v.addWidget(self.empty, 1)
        self.refresh()

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    # ---- 목록
    def refresh(self, force: bool = False):
        if not force and self._ver == self.h.version:
            return
        # 기록이 수천 개면 다시 그리는 데 시간이 걸려서, 작은 파일이 연달아 끝날 때 매번 그리지 않고 조금 모아서 그림
        started = time.monotonic()
        if not force and started - self._built_at < min(3.0, self._cost * 10):
            return
        self._ver = self.h.version
        text = self.search.text().strip().lower()
        every = self.h.items()
        rows = [(fid, r) for fid, r in every
                if not text or text in str(r.get("name", "")).lower() or text in str(r.get("path", "")).lower()]
        rows.sort(key=lambda x: x[1].get("at", 0), reverse=True)
        total = sum(r.get("size") or 0 for _, r in rows)
        shown = rows[:LIMIT]
        keep = {q.data(0, FID) for q in self.tree.selectedItems()}
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        items = []
        for fid, r in shown:
            path = str(r.get("path", ""))
            at = r.get("at", 0)
            q = HistItem([str(r.get("name", "")), fmt_size(r.get("size")) if r.get("size") is not None else "",
                          time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if at else "", folder_of(path)])
            q.setData(0, FID, fid)
            q.setData(1, SORT, r.get("size") or 0)
            q.setData(2, SORT, at)
            q.setData(3, SORT, natural_key(path))
            q.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            q.setToolTip(0, path)
            q.setToolTip(3, path)
            for c in (1, 2, 3):
                q.setForeground(c, QColor(style.MUTED))
            items.append(q)
        self.tree.addTopLevelItems(items)
        self.tree.setSortingEnabled(True)
        for q in items:
            if q.data(0, FID) in keep:
                q.setSelected(True)
        n = f"{len(rows):,}개 · {fmt_size(total)}" if rows else ""
        if len(rows) > LIMIT:
            n += f" (최근 {LIMIT:,}개만 표시, 나머지는 검색으로)"
        self.sub.setText(n or "받은 파일이 여기에 쌓여요")
        self.tree.setVisible(bool(rows))
        self.empty.setVisible(not rows)
        self.empty.setText("검색 결과가 없어요" if every else "아직 받은 파일이 없어요\n다 받은 파일은 여기에서 다시 찾을 수 있어요")
        self._sel_changed()
        self._built_at = time.monotonic()
        self._cost = self._built_at - started

    def _sel_changed(self):
        on = bool(self.tree.selectedItems())
        self.b_open.setEnabled(on)
        self.b_forget.setEnabled(on)

    # ---- 동작
    def _open(self, q: QTreeWidgetItem):
        rec = self.h.get(q.data(0, FID)) or {}
        path = str(rec.get("path", ""))
        got = off_screen(reveal, path, slow=lambda: self.toast.emit("저장 위치의 응답을 기다리고 있어요"))
        if got is None:
            return
        if got == "folder":
            self.toast.emit("파일이 그 자리에 없어서 폴더만 열었어요 (옮겼거나 지웠을 수 있어요)", False)
        elif not got:
            self.toast.emit(f"저장했던 위치를 찾을 수 없어요: {folder_of(path)}", True)

    def open_selected(self):
        qs = self.tree.selectedItems()
        if qs:
            self._open(qs[0])

    def forget_selected(self):
        fids = [q.data(0, FID) for q in self.tree.selectedItems()]
        if not fids:
            return
        if len(fids) > 1:
            r = QMessageBox.question(self, "기록에서 지우기",
                                     f"기록 {len(fids):,}개를 지울까요?\n받은 파일은 그대로 있고 '받음' 표시만 사라져요.")
            if r != QMessageBox.Yes:
                return
        self.h.forget(fids)
        self.refresh(force=True)
        self.toast.emit(f"기록 {len(fids):,}개를 지웠어요. 받은 파일은 그대로 있어요.", False)

    def _menu(self, pos):
        qs = self.tree.selectedItems()
        if not qs:
            return
        m = QMenu(self)
        a_open = m.addAction("폴더 열기")
        a_copy = m.addAction("경로 복사")
        m.addSeparator()
        a_del = m.addAction("기록에서 지우기")
        act = m.exec(self.tree.viewport().mapToGlobal(pos))
        m.deleteLater()
        if act == a_open:
            self._open(qs[0])
        elif act == a_copy:
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText("\n".join(str((self.h.get(q.data(0, FID)) or {}).get("path", ""))
                                                       for q in qs))
        elif act == a_del:
            self.forget_selected()
