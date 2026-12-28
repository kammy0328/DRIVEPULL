from __future__ import annotations

import os
import threading
import time

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QFileDialog, QFrame,
                               QToolButton,
                               QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu,
                               QPushButton, QStackedWidget, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from ..config import APP_VERSION, MAC, MY_PC, Settings
from ..disk import is_network_path
from ..drive import DriveItem, list_link, needs_details, parse_links, probe_details
from ..power import keep_awake
from ..engine import AFTER, PARKED, STATUS_LABEL, UNFINISHED
from ..log import log
from ..service import Service
from ..updater import Updater, parse_version
from . import style
from .columns import Columns
from .glass import Canvas, EmptyState, GlassFrame, Panel
from .logo import LogoMark
from .motion import DropOverlay, TabLine, Toast
from .grid import ThumbGrid, fmt_when, info_text, sort_value
from .names import InfoDelegate, NameDelegate
from .history_page import HistoryPage
from .row_actions import RowActions
from .settings_dialog import SettingsDialog
from .taskbar import Taskbar
from .thumbs import ThumbLoader
from .watch_page import WatchPage
from .msgbox import QMessageBox
from .widgets import (DOT_ROLE, PROGRESS_ROLE, STATUS_ROLE, Bar, ElideLabel, FadeIn, NavButton, NumDelegate,
                      ProgressDelegate, Spinner, StatusDelegate, fmt_ago, fmt_eta, fmt_size, fmt_speed, make_icon, natural_key,
                      off_screen, reveal, safe_lt)

ITEM_ROLE = Qt.UserRole + 1
SORT_ROLE = Qt.UserRole + 30
SORT_KEYS = [("name", "이름"), ("size", "크기"), ("type", "종류"), ("modified", "수정일"),
             ("uploaded", "업로드")]
SORT_COLS = {"name": 0, "info": 1, "size": 2, "type": 3, "modified": 4, "uploaded": 5}
COL_KEYS = {v: k for k, v in SORT_COLS.items()}
RUNNING = ("downloading", "starting") + AFTER
SLOW_DISK = 0.6          # 연결들이 기다린 시간 중 저장이 이만큼을 넘으면 저장 위치가 병목
OPEN = RUNNING + ("queued",) + PARKED        # 받고 있거나 곧 받을 상태
LIMITS = (0, 10, 20, 50, 100)                # 속도 제한 바로 고르기 (초당 MB)


class FileItem(QTreeWidgetItem):
    """폴더는 항상 위, 이름은 숫자를 숫자로 비교 (A2 < A10)."""

    def setData(self, col, role, value):
        # 검색 중에 폴더를 체크하면 보이는 파일만 바뀐다 (검색에 안 걸린 파일까지 같이 선택되지 않게)
        if (role == Qt.CheckStateRole and col == 0 and self.childCount()
                and getattr(self.treeWidget(), "filtering", False)):
            state = Qt.CheckState(value)
            if state != Qt.PartiallyChecked:
                for i in range(self.childCount()):
                    c = self.child(i)
                    if not c.isHidden() and c.flags() & Qt.ItemIsUserCheckable:
                        c.setCheckState(0, state)
                return
        super().setData(col, role, value)

    @safe_lt
    def __lt__(self, other):
        tw = self.treeWidget()
        desc = tw.header().sortIndicatorOrder() == Qt.DescendingOrder if tw else False
        a, b = self.data(0, ITEM_ROLE), other.data(0, ITEM_ROLE)
        if a is None or b is None:
            return False
        if a.is_folder != b.is_folder:
            return a.is_folder != desc
        key = COL_KEYS.get(tw.sortColumn() if tw else 0, "name")
        va, vb = sort_value(a, key), sort_value(b, key)
        if va == vb:
            return natural_key(a.name) < natural_key(b.name)
        return va < vb


class DlItem(QTreeWidgetItem):
    @safe_lt
    def __lt__(self, other):
        tw = self.treeWidget()
        col = tw.sortColumn() if tw else 0
        va, vb = self.data(col, SORT_ROLE), other.data(col, SORT_ROLE)
        if va is None or vb is None or va == vb:
            return natural_key(self.text(0)) < natural_key(other.text(0))
        return va < vb


START = ("드라이브 링크를 붙여넣으세요", f"창 아무 곳에서나 {'⌘V' if MAC else 'Ctrl+V'}, 또는 링크를 끌어다 놓아도 돼요. 여러 개도 한 번에 돼요.")


class Bridge(QObject):
    listed = Signal(object, str, int, list)  # root, error, request id, 링크들
    count = Signal(int, int)                 # 찾은 항목 수, request id
    size_found = Signal(str, object)         # drive id, size
    login_done = Signal(str)                 # error ("" = 성공)
    watch_new = Signal(str, list)            # 감시 이름, 새 파일 이름들
    update_changed = Signal()                # 업데이트 상태 바뀜


def fit_window(w: int, h: int, room: QSize) -> tuple[int, int]:
    return max(960, min(w, room.width())), max(560, min(h, room.height()))


def _ext(name: str) -> str:
    e = os.path.splitext(name)[1].lstrip(".").upper()
    return e[:6] if e else "파일"


class MainWindow(QMainWindow):
    def __init__(self, service: Service, settings: Settings):
        super().__init__()
        self.svc = service
        self.s = settings
        self.bridge = Bridge()
        self.bridge.listed.connect(self._on_listed)
        self.bridge.count.connect(self._on_count)
        self.bridge.size_found.connect(self._on_size)
        self.bridge.login_done.connect(self._on_login_done)
        self.bridge.watch_new.connect(self._on_watch_new)
        self.bridge.update_changed.connect(self._on_update_state)
        self.updater = Updater(self.bridge.update_changed.emit)
        self.update_path = ""       # 값이 있으면 창이 닫힌 뒤 업데이트 적용
        self.svc.watcher.on_new = lambda w, names: self.bridge.watch_new.emit(w.name, names)
        self._links = []
        self._hist_ver = -1
        self._quitting = False
        self._closed = False
        self._starting = False
        self.root_item: DriveItem | None = None
        self._req = 0
        self._cancel: threading.Event | None = None
        self._id_to_items: dict[str, list[QTreeWidgetItem]] = {}
        self._dl_rows: dict[str, QTreeWidgetItem] = {}
        self._prev_text = ""
        self._dl_reorder = False
        self._expired_told = False
        self._logins = 0            # 브라우저에서 기다리고 있는 로그인 수
        self._after_login: list[str] = []      # 로그인이 만료돼서 이어받지 못한 파일: 다시 로그인하면 이어받음
        from PySide6.QtWidgets import QApplication as _App
        _App.instance().commitDataRequest.connect(self._session_ending)
        self.taskbar = Taskbar()
        self.loader = ThumbLoader(lambda: self.svc.auth.headers())

        self.setWindowTitle("Drivepull")
        room = QGuiApplication.primaryScreen().availableGeometry().size() - QSize(0, 32)       # 제목줄 자리를 뺌
        self.setMinimumSize(*fit_window(1200, 660, room))       # 작은 노트북 화면에서 창이 밖으로 나가지 않게
        self.resize(*fit_window(1240, 800, room))
        self._build()
        # 마우스 측면 뒤로/앞으로 버튼: 창 어디서 눌러도 썸네일 보기의 폴더 이동에 적용
        # (화면이 다 만들어진 뒤에 켜야 함)
        from PySide6.QtWidgets import QApplication
        QApplication.instance().installEventFilter(self)
        self._update_account()
        self._summary_timer = QTimer(self, singleShot=True, interval=80, timeout=self._update_summary)
        self._folder_timer = QTimer(self, singleShot=True, interval=300, timeout=self._recalc_folder_sizes)
        self._batch: set[str] = set()       # 이번에 받은 묶음 (끝나면 알림)
        self._batch_active = False
        self.tray = None
        self._init_tray()
        self._dl_timer = QTimer(self, interval=400, timeout=self._refresh_downloads)
        self._dl_timer.start()
        self._update_timer = QTimer(self, interval=6 * 3600 * 1000, timeout=self._check_update)
        self._update_timer.start()
        QTimer.singleShot(3000, self._check_update)
        self._refresh_downloads()
        # 지난번에 받던 파일은 로그인 확인이 끝난 뒤(auth_ready) 이어받는다
        self._updated = self.s.extra.pop("resume_after_update", None)
        self._updating_to = str(self.s.extra.pop("updating_to", "") or "")
        if self._updated is not None:
            self.s.save()
        if not self.svc.manager.hold:
            QTimer.singleShot(0, self.auth_ready)

    def _session_ending(self, *_):
        """Windows 가 꺼지거나 로그아웃할 때: 창 닫기 절차 없이 바로 끝나므로 지금 상태를 저장해 둔다.
        받던 파일은 "받는 중"으로 남아서 다음에 켜면 이어받는다."""
        try:
            self.svc.manager.save_queue()
            self.svc.history.save()
            self.svc.watcher.save()
            self.s.window_geometry = bytes(self.saveGeometry().toHex()).decode()
            self.s.save()
            log.info("시스템 종료·로그아웃: 상태 저장")
        except Exception:  # noqa: BLE001
            pass

    def auth_ready(self):
        """저장된 로그인 확인이 끝남: 계정 표시를 갱신하고, 지난번에 받던 파일을 이어받는다."""
        mgr = self.svc.manager
        mgr.hold = False
        self._update_account()
        a = self.svc.auth
        if a.expired and not self._expired_told:
            self._expired_told = True
            self._toast("구글 로그인이 만료됐어요. 왼쪽 아래에서 다시 로그인해 주세요.", error=True)
        # 받다 만 파일이 있는지는 기록으로만 본다 (디스크를 보러 가면 NAS 가 꺼져 있을 때 켜지자마자 화면이 멈춤)
        left = any(t.done_bytes > 0 and t.status in UNFINISHED for t in mgr.snapshot())
        again = [u for u in (self._updated if self._updated is not None else mgr.interrupted)
                 if (t := mgr.get(u)) and t.status in ("paused", "error")]
        if a.expired:      # 로그인이 필요한 파일일 수 있으니 다시 로그인하면 이어받음
            self._after_login = [u for u in again if mgr.get(u).source.get("mode") != "public"]
            again = [u for u in again if u not in set(self._after_login)]
        if self._updated is not None:
            mgr.resume(again)
            # 권한 창에서 거절하는 등 설치가 안 됐으면 예전 버전이 다시 켜진다
            failed = parse_version(self._updating_to) > parse_version(APP_VERSION)
            QTimer.singleShot(600, lambda: self._toast(
                f"{self._updating_to} 업데이트를 설치하지 못해서 {APP_VERSION}로 계속해요" if failed
                else f"{APP_VERSION}로 업데이트했어요", error=failed))
        elif again and self.s.resume_on_start:
            mgr.resume(again)
            log.info("지난번에 받던 파일 %d개 이어받기", len(again))
            self._switch_page(1)
            QTimer.singleShot(600, lambda: self._toast(f"지난번에 받던 파일 {len(again):,}개를 이어받아요"))
        elif left:
            if self.s.cleanup_on_exit and not self.s.resume_on_start:
                QTimer.singleShot(400, self._ask_leftovers)
            else:
                self._toast("이전에 받다 멈춘 파일이 있어요. 다운로드 탭에서 이어받을 수 있어요.")
        self._updated = None
        mgr.interrupted = []
        self._refresh_downloads()

    # ================================================================ 레이아웃
    def _build(self):
        root = Canvas()
        root.setObjectName("root")
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(10, 10, 0, 10)
        h.setSpacing(0)
        self._build_link_field()
        h.addWidget(self._build_side())

        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(26, 14, 28, 12)
        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_files_page())
        self.pages.addWidget(self._build_dl_page())
        self.watch_page = WatchPage(self.svc, self.s)
        self.watch_page.open_link.connect(self._open_watch_link)
        self.pages.addWidget(self.watch_page)
        self.history_page = HistoryPage(self.svc, self.s)
        self.history_page.toast.connect(self._toast)
        self.pages.addWidget(self.history_page)
        v.addWidget(self.pages, 1)
        h.addWidget(body, 1)
        self.toast = Toast(body, bottom=108)
        self.drop = DropOverlay(root)
        self.setAcceptDrops(True)
        QShortcut(QKeySequence.Paste, self, self._paste_link)   # 입력칸 밖에서도 Ctrl+V 로 바로 불러오기
        QShortcut(QKeySequence.Find, self, self._focus_search)
        QShortcut(QKeySequence("Ctrl+L"), self, self._focus_link)
        QShortcut(QKeySequence(Qt.Key_Escape), self.filter, self.filter.clear, context=Qt.WidgetShortcut)
        QShortcut(QKeySequence.Delete, self.dl, self._delete_selected, context=Qt.WidgetShortcut)
        if MAC:
            # 맥 자판의 delete 는 Qt 에서 Backspace. ⌘, 와 ⌘W 는 맥에서 늘 되는 것이라 여기서도 되게 함
            QShortcut(QKeySequence(Qt.Key_Backspace), self.dl, self._delete_selected, context=Qt.WidgetShortcut)
            QShortcut(QKeySequence.Preferences, self, self._open_settings)
            QShortcut(QKeySequence.Close, self, self.close)
        self._fades = [FadeIn(self.pages.widget(i)) for i in range(self.pages.count())]

    def _build_side(self) -> QWidget:
        side = GlassFrame(20, 0.7)        # 창 안에 떠 있는 유리판
        side.setObjectName("side")
        side.setFixedWidth(214)
        v = QVBoxLayout(side)
        v.setContentsMargins(12, 20, 12, 12)
        v.setSpacing(3)
        top = QHBoxLayout()
        top.setContentsMargins(12, 0, 0, 0)
        top.setSpacing(11)
        self.mark = LogoMark(22)
        logo = QLabel("Drivepull")
        logo.setObjectName("logo")
        top.addWidget(self.mark)
        top.addWidget(logo)
        top.addStretch(1)
        v.addLayout(top)
        v.addSpacing(22)
        self.seg_files = NavButton("파일 선택", "files")
        self.seg_dl = NavButton("다운로드", "download")
        self.seg_watch = NavButton("링크 감시", "watch")
        self.seg_hist = NavButton("받은 기록", "history")
        self.seg_group = QButtonGroup(self)
        for i, b in enumerate((self.seg_files, self.seg_dl, self.seg_watch, self.seg_hist)):
            b.setCheckable(True)
            self.seg_group.addButton(b, i)
            v.addWidget(b)
        self.seg_files.setChecked(True)
        self.tab_line = TabLine(side, [self.seg_files, self.seg_dl, self.seg_watch, self.seg_hist])
        self.seg_group.idClicked.connect(self._switch_page)
        v.addStretch(1)

        # 받는 동안 어느 화면에서나 보이는 전체 진행 상태
        self.side_stat = QWidget()
        sv = QVBoxLayout(self.side_stat)
        sv.setContentsMargins(10, 0, 10, 14)
        sv.setSpacing(8)
        self.side_lbl = QLabel("")
        self.side_lbl.setObjectName("muted")
        self.side_bar = Bar()
        sv.addWidget(self.side_lbl)
        sv.addWidget(self.side_bar)
        self.side_stat.hide()
        v.addWidget(self.side_stat)

        self.update_btn = QPushButton()
        self.update_btn.setObjectName("badge")
        self.update_btn.setCursor(Qt.PointingHandCursor)
        self.update_btn.clicked.connect(self._show_update)
        self.update_btn.hide()
        v.addWidget(self.update_btn)
        v.addSpacing(6)
        self.account_btn = NavButton("", "user")
        self.account_btn.clicked.connect(self._account_clicked)
        self.login_spin = Spinner(16)
        ab = QHBoxLayout(self.account_btn)
        ab.setContentsMargins(0, 0, 10, 0)
        ab.addStretch(1)
        ab.addWidget(self.login_spin)
        v.addWidget(self.account_btn)
        gear = NavButton("설정", "settings")
        gear.clicked.connect(self._open_settings)
        v.addWidget(gear)
        return side

    def _build_link_field(self):
        """링크 입력칸. 시작 화면에서는 가운데 크게, 목록이 열리면 위쪽으로 옮긴다."""
        self.link_field = GlassFrame(18, 1.15)
        self.link_field.setObjectName("linkField")
        row = QHBoxLayout(self.link_field)
        row.setContentsMargins(6, 0, 6, 0)
        row.setSpacing(6)
        self.link = QLineEdit()
        self.link.setObjectName("linkInput")
        self.link.setPlaceholderText("구글 드라이브 링크")
        self.link.setClearButtonEnabled(True)
        self.link.returnPressed.connect(self._load)
        self.link.textEdited.connect(self._on_link_edited)
        row.addWidget(self.link, 1)
        self.links_btn = QToolButton()
        self.links_btn.setIcon(make_icon("recent"))
        self.links_btn.setToolTip("최근에 연 링크")
        self.links_btn.setFixedSize(30, 32)
        self.links_btn.setCursor(Qt.PointingHandCursor)
        self.links_btn.clicked.connect(self._open_recent_links)
        self.links_btn.setVisible(bool(self._recent_links()))
        row.addWidget(self.links_btn)
        self.load_btn = QPushButton("불러오기")
        self.load_btn.setCursor(Qt.PointingHandCursor)
        self.load_btn.clicked.connect(self._load)
        row.addWidget(self.load_btn)

    # ---- 최근 링크
    def _recent_links(self) -> list:
        return [x for x in self.s.extra.get("recent_links", []) if isinstance(x, dict) and x.get("url")]

    def _remember_link(self, root: DriveItem, links: list, n_files: int):
        url = "  ".join(lk.url for lk in links)
        if not url:
            return
        entry = {"name": root.name, "url": url, "n": n_files, "at": int(time.time())}
        self.s.extra["recent_links"] = ([entry] + [x for x in self._recent_links() if x["url"] != url])[:10]
        self.s.save()
        self._fill_recent()

    def _forget_link(self, url: str | None):
        """url 이 None 이면 전부."""
        self.s.extra["recent_links"] = [x for x in self._recent_links() if url is not None and x["url"] != url]
        self.s.save()
        self._fill_recent()

    @staticmethod
    def _link_note(x: dict) -> str:
        return " · ".join(p for p in (f"파일 {x['n']:,}개" if x.get("n") else "", fmt_ago(x.get("at", 0))) if p)

    def _open_recent_links(self):
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        m.setToolTipsVisible(True)
        fm = m.fontMetrics()
        for x in self._recent_links():
            a = m.addAction(fm.elidedText(x["name"], Qt.ElideMiddle, 320).replace("&", "&&")
                            + f"    {self._link_note(x)}", lambda u=x["url"]: self._put_links(u, load=True))
            a.setToolTip(x["url"])
        m.addSeparator()
        m.addAction("최근 링크 모두 지우기", lambda: self._forget_link(None))
        m.popup(self.links_btn.mapToGlobal(QPoint(self.links_btn.width() - m.sizeHint().width(),
                                                  self.links_btn.height() + 8)))

    def _fill_recent(self):
        """시작 화면의 최근 링크 (5개까지)."""
        items = self._recent_links()
        self.links_btn.setVisible(bool(items))
        lay = self.recent_box.layout()
        while lay.count() > 1:
            w = lay.takeAt(1).widget()
            if w is not None:
                w.deleteLater()
        for x in items[:5]:
            b = QPushButton()
            b.setObjectName("recent")
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(x["url"])
            note = QLabel(self._link_note(x))
            note.setObjectName("muted")
            note.setAttribute(Qt.WA_TransparentForMouseEvents)
            row = QHBoxLayout(b)
            row.setContentsMargins(12, 0, 12, 0)
            row.addStretch(1)
            row.addWidget(note)
            b.setText(b.fontMetrics().elidedText(x["name"], Qt.ElideMiddle, 390).replace("&", "&&"))
            b.clicked.connect(lambda _=False, u=x["url"]: self._put_links(u, load=True))
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda pos, u=x["url"], w=b: self._recent_menu(w, pos, u))
            lay.addWidget(b)
        self.recent_box.setVisible(bool(items) and self._empty_kind in ("start", "failed"))

    def _recent_menu(self, w: QWidget, pos, url: str):
        m = QMenu(self)
        m.addAction("목록에서 지우기", lambda: self._forget_link(url))
        m.exec(w.mapToGlobal(pos))
        m.deleteLater()

    def _focus_search(self):
        i = self.pages.currentIndex()
        box = self.history_page.search if i == 3 else self.filter if i == 0 and self.filter.isVisible() else None
        if box is not None:
            box.setFocus()
            box.selectAll()

    def _focus_link(self):
        self._switch_page(0)
        self.link.setFocus()
        self.link.selectAll()

    def _place_link(self, hero: bool):
        slot = self.hero_slot if hero else self.top_slot
        if slot.indexOf(self.link_field) >= 0:
            return
        focus = self.link.hasFocus()
        slot.addWidget(self.link_field)
        self.link_field.show()
        self.load_btn.setObjectName("primary" if hero else "soft")   # 목록이 열리면 강조는 다운로드 버튼 하나만
        self.load_btn.style().unpolish(self.load_btn)
        self.load_btn.style().polish(self.load_btn)
        if focus:
            self.link.setFocus()

    def _build_files_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        self.top_slot = QVBoxLayout()
        v.addLayout(self.top_slot)

        head = QHBoxLayout()
        head.setSpacing(8)
        names = QVBoxLayout()
        names.setSpacing(3)
        self.root_lbl = ElideLabel("")
        self.root_lbl.setObjectName("pageTitle")
        self.count_lbl = QLabel("")
        self.count_lbl.setObjectName("muted")
        names.addWidget(self.root_lbl)
        names.addWidget(self.count_lbl)
        head.addLayout(names, 1)
        head.addSpacing(16)
        self.all_btn = QPushButton("전체 선택")
        self.all_btn.setObjectName("ghost")
        self.all_btn.setCursor(Qt.PointingHandCursor)
        self.all_btn.clicked.connect(lambda: self._check_all(not self._all_on))
        self._all_on = False
        head.addWidget(self.all_btn)
        self.sort_combo = QComboBox()
        for k, label in SORT_KEYS:
            self.sort_combo.addItem(f"{label}순", k)
        self.sort_combo.setFixedWidth(100)
        self.sort_combo.setToolTip("정렬 기준")
        self.sort_dir = QToolButton()
        self.sort_dir.setAutoRaise(True)
        self.sort_dir.setCursor(Qt.PointingHandCursor)
        self.sort_dir.setFixedSize(32, 32)
        self.sort_dir.setIconSize(QSize(16, 16))
        self.sort_dir.setIcon(make_icon("desc" if self.s.sort_desc else "asc"))
        idx = max(0, [k for k, _ in SORT_KEYS].index(self.s.sort_key) if self.s.sort_key in dict(SORT_KEYS) else 0)
        self.sort_combo.setCurrentIndex(idx)
        self.sort_combo.currentIndexChanged.connect(lambda *_: self._apply_sort(save=True))
        self.sort_dir.clicked.connect(self._flip_sort)
        head.addWidget(self.sort_combo)
        head.addWidget(self.sort_dir)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("검색")
        self.filter.setToolTip("이름이나 확장자 (예: .mov)")
        self.filter.setFixedWidth(170)
        self.filter.addAction(make_icon("search", "#8a8a8a"), QLineEdit.LeadingPosition)
        self.filter.textChanged.connect(self._apply_filter)
        head.addWidget(self.filter)
        vw = QFrame()
        vw.setObjectName("segWrap")
        vw.setFixedHeight(34)
        vl = QHBoxLayout(vw)
        vl.setContentsMargins(3, 3, 3, 3)
        vl.setSpacing(2)
        self.view_group = QButtonGroup(self)
        for i, (icon, text) in enumerate((("list", "목록"), ("grid", "썸네일"))):
            b = QPushButton()
            b.setIcon(make_icon(icon, "#d8d8d8"))
            b.setToolTip(text)
            b.setAccessibleName(text)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.view_group.addButton(b, i)
            vl.addWidget(b)
        self.view_group.idClicked.connect(self._set_view)
        head.addWidget(vw)
        b_watch = QPushButton(" 감시 등록")
        b_watch.setIcon(make_icon("watch", "#d8d8d8"))
        b_watch.setCursor(Qt.PointingHandCursor)
        b_watch.setToolTip("이 링크를 주기적으로 확인해서 새로 올라온 파일만 받기")
        b_watch.clicked.connect(self._add_watch)
        head.addWidget(b_watch)
        v.addLayout(head)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["이름", "정보", "크기", "종류", "수정일", "업로드"])
        self.tree.setUniformRowHeights(True)
        self.tree.setAnimated(True)
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.headerItem().setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
        hh = self.tree.header()
        # 열 너비: 드래그 조절, 경계 더블클릭으로 내용 맞춤, 머리글 우클릭 메뉴, 너비 기억
        self.tree_cols = Columns(self.tree, "files4", self.s,
                                 {0: 360, 1: 190, 2: 84, 3: 60, 4: 112, 5: 112}, fill_col=0)
        self.tree_cols.name_extra = 76        # 이름 앞 썸네일 자리
        for col in (2, 4, 5):
            self.tree.setItemDelegateForColumn(col, NumDelegate(self.tree))
        self.names = NameDelegate(self.tree, self.loader)
        self.tree.setItemDelegateForColumn(0, self.names)
        self.tree.setItemDelegateForColumn(1, InfoDelegate(self.tree))
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.tree.verticalScrollBar().setSingleStep(22)
        self._thumb_timer = QTimer(self, singleShot=True, interval=90, timeout=self._request_row_thumbs)
        self.tree.verticalScrollBar().valueChanged.connect(lambda *_: self._thumb_timer.start())
        self.tree.expanded.connect(lambda *_: self._thumb_timer.start())
        self.loader.loaded.connect(lambda *_: self.tree.viewport().update())
        self.tree.itemChanged.connect(lambda *_: self._summary_timer.start())
        hh.setSortIndicatorShown(True)
        hh.setSectionsClickable(True)
        hh.sortIndicatorChanged.connect(self._on_tree_sort_clicked)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        space = QAction(self.tree)
        space.setShortcut(QKeySequence(Qt.Key_Space))
        space.triggered.connect(self._toggle_selected)
        self.tree.addAction(space)
        self.grid = ThumbGrid(self.loader)
        self.grid.play_requested.connect(self.play_item)
        self.tree.itemDoubleClicked.connect(self._tree_double)
        self.view_stack = QStackedWidget()
        self.view_stack.addWidget(Panel(self.tree))
        self.view_stack.addWidget(self.grid)
        self.view_stack.addWidget(self._build_empty())
        self._view_fades = [FadeIn(self.view_stack.widget(i)) for i in range(2)]
        v.addWidget(self.view_stack, 1)
        # 시작은 항상 목록 보기 (썸네일은 버튼으로 전환)
        self.view_group.button(0).setChecked(True)
        self.view_stack.setCurrentIndex(2)   # 불러오기 전에는 안내 화면

        self.footer = bottom = GlassFrame(20, 1.0)
        bottom.setObjectName("footer")
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(10, 10, 12, 10)
        bl.setSpacing(6)
        self.dest_btn = QPushButton()
        self.dest_btn.setObjectName("dest")
        self.dest_btn.setIcon(make_icon("folder_line", "#d8d8d8"))
        self.dest_btn.setCursor(Qt.PointingHandCursor)
        self.dest_btn.setMinimumWidth(200)
        self.dest_btn.clicked.connect(self._choose_dest)
        bl.addWidget(self.dest_btn, 1)
        self.recent_btn = QToolButton()
        self.recent_btn.setIcon(make_icon("recent"))
        self.recent_btn.setToolTip("최근에 쓴 폴더")
        self.recent_btn.setFixedSize(30, 36)
        self.recent_btn.setCursor(Qt.PointingHandCursor)
        self.recent_btn.clicked.connect(self._open_recent)
        bl.addWidget(self.recent_btn)
        self.opt_btn = QToolButton()
        self.opt_btn.setIcon(make_icon("settings"))
        self.opt_btn.setToolTip("저장 옵션")
        self.opt_btn.setFixedSize(34, 36)
        self.opt_btn.setCursor(Qt.PointingHandCursor)
        self.opt_btn.clicked.connect(lambda: self._menu_above(self.opt_menu, self.opt_btn))
        bl.addWidget(self.opt_btn)
        self.opt_menu = QMenu(self)
        self.keep_struct = self.opt_menu.addAction("폴더 구조 유지")
        self.keep_struct.setCheckable(True)
        self.keep_struct.setChecked(self.s.keep_folder_structure)
        self.keep_struct.toggled.connect(self._keep_struct_changed)
        self.underscore = self.opt_menu.addAction("폴더 이름의 띄어쓰기를 _ 로 바꾸기")
        self.underscore.setCheckable(True)
        self.underscore.setChecked(self.s.folder_underscore)
        self.underscore.setEnabled(self.s.keep_folder_structure)
        self.underscore.toggled.connect(self._underscore_changed)
        self._set_dest("")
        bl.addSpacing(10)
        self.sel_lbl = QLabel("")
        self.sel_lbl.setObjectName("strong")
        bl.addWidget(self.sel_lbl)
        bl.addSpacing(8)
        self.start_btn = QPushButton("다운로드")
        self.start_btn.setObjectName("primary")
        self.start_btn.setEnabled(False)
        self.start_btn.setCursor(Qt.PointingHandCursor)
        self.start_btn.clicked.connect(self._start_download)
        bl.addWidget(self.start_btn)
        v.addWidget(bottom)
        self._list_tools = [self.footer, self.root_lbl, self.count_lbl, vw, self.filter, self.all_btn, b_watch]
        for x in self._list_tools:       # 목록이 없을 때는 고를 것도 없으니 숨김
            x.hide()
        self._grid_tools()
        self._place_link(True)
        return w

    def _grid_tools(self):
        """목록에서는 머리글을 눌러 정렬하므로 정렬 상자는 썸네일 보기에서만."""
        on = self.view_stack.currentIndex() == 1
        self.sort_combo.setVisible(on)
        self.sort_dir.setVisible(on)

    def _menu_above(self, m: QMenu, w: QWidget):
        m.ensurePolished()
        m.popup(w.mapToGlobal(QPoint(0, -m.sizeHint().height() - 6)))

    def _open_recent(self):
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        for d in self._recent_dirs():
            m.addAction(d.replace("&", "&&"), lambda x=d: self._use_dest(x))
        self._menu_above(m, self.recent_btn)

    def _request_row_thumbs(self):
        """목록에서 지금 보이는 줄의 썸네일만 받는다."""
        if self.view_stack.currentIndex() != 0:
            return
        out, q = [], self.tree.itemAt(4, 4)
        bottom = self.tree.viewport().height() + 300
        while q is not None and self.tree.visualItemRect(q).top() < bottom:
            it = q.data(0, ITEM_ROLE)
            if not it.is_folder:
                out.append(it)
            q = self.tree.itemBelow(q)
        self.loader.request(out)

    def _build_empty(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(8)
        v.addStretch(4)
        self.empty_mark = LogoMark(40, "#e4e4e4")
        v.addWidget(self.empty_mark, 0, Qt.AlignHCenter)
        v.addSpacing(16)
        self.empty_title = QLabel(START[0])
        self.empty_title.setObjectName("emptyTitle")
        self.empty_sub = QLabel(START[1])
        self.empty_sub.setWordWrap(True)
        self.empty_sub.setAlignment(Qt.AlignCenter)
        self.empty_sub.setMinimumWidth(560)
        self._empty_kind = "start"
        self.empty_sub.setObjectName("emptySub")
        for x in (self.empty_title, self.empty_sub):
            v.addWidget(x, 0, Qt.AlignHCenter)
        v.addSpacing(18)
        hero = QWidget()
        hero.setFixedWidth(640)
        self.hero_slot = QVBoxLayout(hero)
        self.hero_slot.setContentsMargins(0, 0, 0, 0)
        v.addWidget(hero, 0, Qt.AlignHCenter)
        self.clip_btn = QPushButton("복사한 링크 불러오기")
        self.clip_btn.setObjectName("ghost")
        self.clip_btn.setCursor(Qt.PointingHandCursor)
        self.clip_btn.clicked.connect(self._paste_link)
        self.clip_btn.hide()
        v.addSpacing(10)
        v.addWidget(self.clip_btn, 0, Qt.AlignHCenter)
        self.recent_box = QWidget()
        self.recent_box.setFixedWidth(640)
        rb = QVBoxLayout(self.recent_box)
        rb.setContentsMargins(0, 14, 0, 0)
        rb.setSpacing(2)
        cap = QLabel("최근 링크")
        cap.setObjectName("groupTitle")
        cap.setContentsMargins(12, 0, 0, 4)
        rb.addWidget(cap)
        v.addWidget(self.recent_box, 0, Qt.AlignHCenter)
        self._fill_recent()
        v.addStretch(5)
        return w

    def _show_list(self, on: bool, title: str = "", sub: str = "", loading: bool = False):
        """목록이 있으면 선택한 보기로, 없으면(불러오기 전·실패) 안내 화면으로."""
        for x in self._list_tools:
            x.setVisible(on)
        self._empty_kind = "loading" if loading else "list" if on else "failed"
        self.clip_btn.hide()
        self.recent_box.setVisible(not on and not loading and bool(self._recent_links()))
        self.empty_mark.set_active(loading)
        if on:
            i = self.view_group.checkedId()
            self.view_stack.setCurrentIndex(i)
            self._view_fades[i].play()
            self._thumb_timer.start()
        else:
            self.empty_title.setText(title)
            self.empty_sub.setText(sub)
            self.view_stack.setCurrentIndex(2)
        self._grid_tools()
        self._place_link(not on)

    def _build_dl_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        head = QHBoxLayout()
        head.setSpacing(8)
        names = QVBoxLayout()
        names.setSpacing(3)
        t = QLabel("다운로드")
        t.setObjectName("pageTitle")
        names.addWidget(t)
        self.total_lbl = QLabel("")
        self.total_lbl.setObjectName("muted")
        names.addWidget(self.total_lbl)
        head.addLayout(names)
        head.addStretch(1)
        self.limit_btn = QPushButton()
        self.limit_btn.setIcon(make_icon("gauge", "#d8d8d8"))
        self.limit_btn.setCursor(Qt.PointingHandCursor)
        self.limit_btn.setToolTip("전체 다운로드 속도 제한. 작업 중에 회선을 덜 쓰게 할 때")
        self.limit_btn.clicked.connect(self._limit_menu)
        self.clear_btn = QPushButton("완료 항목 지우기")
        self.clear_btn.setObjectName("ghost")
        self.clear_btn.clicked.connect(self.svc.manager.clear_finished)
        self.all_toggle = QPushButton("모두 일시정지")
        self.all_toggle.clicked.connect(self._toggle_all)
        self.dl_tools = [self.clear_btn, self.all_toggle]
        for b in (self.clear_btn, self.limit_btn, self.all_toggle):
            b.setCursor(Qt.PointingHandCursor)
            head.addWidget(b)
        self._show_limit()
        v.addLayout(head)
        self.dl_total = Bar()
        v.addWidget(self.dl_total)

        self.dl = QTreeWidget()
        self.dl.setRootIsDecorated(False)
        self.dl.setHeaderLabels(["이름", "크기", "진행률", "속도", "남은 시간", "상태", ""])
        self.dl.setUniformRowHeights(True)
        self.dl.setTextElideMode(Qt.ElideMiddle)
        self.dl.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.dl_bar = ProgressDelegate(self.dl)
        self.dl.setItemDelegateForColumn(2, self.dl_bar)
        self.dl_actions = RowActions(self.dl, 6)
        self.dl_actions.clicked.connect(self._row_action)
        self.dl.setItemDelegateForColumn(6, self.dl_actions)
        self.dl.setItemDelegateForColumn(5, StatusDelegate(self.dl))
        for col in (1, 3, 4):
            self.dl.setItemDelegateForColumn(col, NumDelegate(self.dl))
        self._dl_seen: dict[str, tuple] = {}       # 줄마다 마지막으로 그린 내용 (안 바뀐 줄은 다시 쓰지 않음)
        self._pace_told = False                    # 구글 요청 제한 안내를 한 번만
        for c in (1, 3, 4):
            self.dl.headerItem().setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        hh = self.dl.header()
        self.dl_cols = Columns(self.dl, "downloads6", self.s,
                               {0: 300, 1: 80, 2: 144, 3: 108, 4: 84, 5: 216, 6: 104},
                               fixed=(6,), fill_col=0, skip_fit=(2,))
        # 머리글을 누르면 정렬 (처음엔 추가한 순서)
        hh.setSortIndicator(-1, Qt.AscendingOrder)
        hh.setSortIndicatorShown(True)
        self.dl.setSortingEnabled(True)
        self.dl.setContextMenuPolicy(Qt.CustomContextMenu)
        self.dl.customContextMenuRequested.connect(self._dl_menu)
        self.dl.itemDoubleClicked.connect(lambda it, _: self._open_folder([it.data(0, ITEM_ROLE)]))
        v.addWidget(Panel(self.dl), 1)

        self.empty_dl = EmptyState("download", "받는 파일이 여기에 나와요\n파일 선택에서 받을 파일을 고르세요")
        v.addWidget(self.empty_dl, 1)
        return w

    # ---- 속도 제한, 모두 일시정지/재개
    def _show_limit(self):
        n = int(self.s.speed_limit_mb or 0)
        self.limit_btn.setText(f" 제한 {n} MB/s" if n else " 속도 제한")
        self.limit_btn.setProperty("on", bool(n))
        self.limit_btn.style().unpolish(self.limit_btn)
        self.limit_btn.style().polish(self.limit_btn)

    def _set_limit(self, n: int):
        self.s.speed_limit_mb = max(0, int(n))
        self.s.save()
        self._show_limit()
        self._toast(f"전체 속도를 초당 {n}MB로 제한해요" if n else "속도 제한을 풀었어요")

    def _limit_menu(self):
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        cur = int(self.s.speed_limit_mb or 0)
        for n in sorted(set(LIMITS) | {cur}):
            a = m.addAction(f"{n} MB/s" if n else "제한 없음", lambda v=n: self._set_limit(v))
            a.setCheckable(True)
            a.setChecked(n == cur)
        m.addSeparator()
        m.addAction("다른 값은 설정에서", self._open_settings)
        m.setMinimumWidth(self.limit_btn.width())
        m.popup(self.limit_btn.mapToGlobal(QPoint(0, self.limit_btn.height() + 6)))

    def _toggle_all(self):
        mgr = self.svc.manager
        if any(t.status in OPEN for t in mgr.snapshot()):
            mgr.pause_all()
        else:
            mgr.resume_all()
        self._refresh_downloads()

    def _delete_selected(self):
        uids = [q.data(0, ITEM_ROLE) for q in self.dl.selectedItems()]
        if uids and self._confirm_discard(uids, "삭제"):
            self.svc.manager.remove(uids)
            self._refresh_downloads()

    # ================================================================ 공통
    def _switch_page(self, i: int):
        if self.pages.currentIndex() != i:
            self.pages.setCurrentIndex(i)
            self._fades[i].play()
        b = self.seg_group.button(i)
        b.setChecked(True)
        self.tab_line.move_to(b)

    def _toast(self, text: str, error: bool = False):
        self.toast.popup(text, error)

    # ---- 링크 넣기: 붙여넣기, 끌어다 놓기
    @staticmethod
    def _clip_links() -> str:
        from PySide6.QtWidgets import QApplication
        text = QApplication.clipboard().text()
        return text if "google.com" in text and parse_links(text) else ""

    def _put_links(self, text: str, load: bool = False):
        self.link.setText("")
        self._prev_text = ""
        self.link.setText(text)
        if load:
            self._prev_text = text
            self._load()
        else:
            self._on_link_edited(text)

    def _paste_link(self):
        text = self._clip_links()
        if text:
            self._put_links(text)
        else:
            self._toast("클립보드에 드라이브 링크가 없어요")

    def _refresh_clip_btn(self):
        self.clip_btn.setVisible(self._empty_kind == "start" and bool(self._clip_links()))

    @staticmethod
    def _drag_text(e) -> str:
        m = e.mimeData()
        text = " ".join(u.toString() for u in m.urls()) if m.hasUrls() else m.text()
        return text if "google.com" in text and parse_links(text) else ""

    def dragEnterEvent(self, e):
        if self._drag_text(e):
            e.acceptProposedAction()
            self.drop.set_on(True)

    def dragLeaveEvent(self, e):
        self.drop.set_on(False)

    def dropEvent(self, e):
        self.drop.set_on(False)
        text = self._drag_text(e)
        if text:
            e.acceptProposedAction()
            self._put_links(text)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():
            self._refresh_clip_btn()

    # ================================================================ 계정
    def _update_account(self):
        a = self.svc.auth
        if a.expired:
            self.account_btn.setText("다시 로그인 필요")
            self.account_btn.setToolTip("구글 로그인이 만료됐어요. 눌러서 다시 로그인하세요.")
        elif a.logged_in:
            t = a.email or "로그인됨"
            self.account_btn.setText(self.account_btn.fontMetrics().elidedText(t, Qt.ElideRight, 118))
            self.account_btn.setToolTip(t)
        else:
            self.account_btn.setText("구글 로그인")
            self.account_btn.setToolTip("비공개 폴더를 받거나 더 많은 연결로 빠르게 받을 때")

    def _account_clicked(self):
        a = self.svc.auth
        if a.logged_in and not a.expired:
            m = QMenu(self)
            info = m.addAction(f"{a.name or ''} {a.email}".strip())
            info.setEnabled(False)
            m.addSeparator()
            out = m.addAction("로그아웃")
            act = m.exec(self.account_btn.mapToGlobal(QPoint(0, -m.sizeHint().height() - 6)))
            m.deleteLater()
            if act == out:
                a.logout()
                self._update_account()
            return
        if not a.has_client():
            r = QMessageBox.question(
                self, "OAuth 클라이언트 필요",
                "구글 로그인에는 Google Cloud에서 만든 OAuth 클라이언트(데스크톱 앱) JSON이 필요합니다.\n"
                "지금 client_secret.json 파일을 불러올까요?")
            if r != QMessageBox.Yes:
                return
            from ..auth import import_client_secret
            p, _ = QFileDialog.getOpenFileName(self, "OAuth 클라이언트 JSON", "", "JSON (*.json)")
            if not p:
                return
            try:
                import_client_secret(p)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "불러오기 실패", str(e))
                return
        # 기다리는 동안에도 다시 누를 수 있게 둔다: 브라우저 창을 닫아 버렸으면 새로 열 수 있어야 함
        self._logins += 1
        self.account_btn.setText("브라우저에서 로그인")
        self.account_btn.setToolTip("브라우저에서 로그인을 마쳐 주세요. 창을 닫았으면 여기를 다시 누르세요.")
        self.login_spin.start()

        def run():
            from ..auth import login_message
            try:
                a.login()
                self.bridge.login_done.emit("")
            except Exception as e:  # noqa: BLE001
                log.warning("로그인 실패: %r", e)
                self.bridge.login_done.emit(login_message(e))

        threading.Thread(target=run, daemon=True).start()

    def _on_login_done(self, err: str):
        self._logins = max(0, self._logins - 1)
        if err and (self._logins or self.svc.auth.logged_in and not self.svc.auth.expired):
            return              # 다시 열어서 진행 중이거나 이미 로그인했음: 먼저 닫은 창의 시간 초과는 알릴 필요 없음
        self.login_spin.stop()
        self._update_account()
        if err:
            self._toast(f"로그인 실패: {err}", error=True)
            return
        self._expired_told = False
        mgr = self.svc.manager
        waiting, self._after_login = set(self._after_login), []
        again = [t.uid for t in mgr.snapshot() if t.status == "error" and "로그인" in t.error
                 or t.uid in waiting and t.status == "paused"]
        mgr.resume(again)       # 로그인이 풀려서 멈췄던 파일은 바로 이어받기
        self._toast(f"{self.svc.auth.email} 계정으로 로그인했어요"
                    + (f". 멈췄던 파일 {len(again)}개를 이어받아요" if again else ""))

    def _open_settings(self):
        if SettingsDialog(self.s, self).exec():
            self._show_limit()
            self._toast("설정을 저장했어요. 새 다운로드부터 적용돼요.")

    # ================================================================ 목록 불러오기
    def _on_link_edited(self, text: str):
        pasted = len(text) - len(self._prev_text) > 15
        if "\n" in text or "\r" in text:
            # 여러 줄로 붙여넣은 링크는 한 줄로 보기 좋게 (줄바꿈 → 공백 두 칸)
            links = parse_links(text)
            text = "  ".join(f"https://drive.google.com/{'drive/folders' if lk.kind == 'folder' else 'file/d'}/{lk.id}"
                             + (f"?resourcekey={lk.resource_key}" if lk.resource_key else "")
                             if lk.kind != "unknown" else lk.id for lk in links) if links else text.replace("\n", " ")
            self.link.setText(text)
        self._prev_text = text
        if pasted and parse_links(text):
            self._load()

    def _load(self):
        text = self.link.text().strip()
        links = parse_links(text)
        if not links:
            self._toast("구글 드라이브 링크가 아니에요. 공유 링크를 그대로 붙여넣어 주세요.", error=True)
            return
        if self._cancel:
            self._cancel.set()
        self._cancel = threading.Event()
        cancel = self._cancel
        self._req += 1
        req = self._req
        self.toast.dismiss()
        self._switch_page(0)
        if getattr(self, "player", None) is not None:
            self.player.detach()       # 재생 중인 영상은 그대로 두고, 곧 없어질 목록과의 연결만 끊음
        self.grid.set_root(None)
        self.tree.clear()
        self._id_to_items.clear()
        self.root_item = None
        self.root_lbl.setText("")
        self._show_list(False, "목록을 불러오는 중이에요", "폴더가 많으면 조금 걸릴 수 있어요", loading=True)
        self.count_lbl.setText("")
        self.load_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.sel_lbl.setText("")
        api = self.svc.api()

        def run():
            hint = "  (비공개 폴더라면 왼쪽 아래에서 구글 로그인 후 다시 불러오세요)" \
                if not api.usable else ""
            base = [0]
            prog = lambda n: self.bridge.count.emit(base[0] + n, req)  # noqa: E731
            roots, good, errors = [], [], []
            for i, link in enumerate(links, 1):
                if cancel.is_set():
                    return
                try:
                    r = list_link(api, link, prog, cancel)
                    roots.append(r)
                    good.append(link)
                    base[0] += sum(1 for _ in r.walk_files())
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{i}번째 링크: {str(e) or e.__class__.__name__}")
            if not roots:
                self.bridge.listed.emit(None, " / ".join(errors) + hint, req, [])
                return
            if len(roots) == 1:
                root = roots[0]
            else:
                # 링크 여러 개는 가상 폴더 하나로 묶음 (저장 경로에는 이 이름을 넣지 않음)
                root = DriveItem(id="__links__", name=f"링크 {len(roots)}개", is_folder=True,
                                 children=roots, virtual=True,
                                 mode="api" if all(r.mode == "api" for r in roots) else "public")
            self.bridge.listed.emit(root, (" / ".join(errors) + hint) if errors else "", req, good)
            files = [f for f in root.walk_files() if needs_details(f)]
            if files and not cancel.is_set():
                probe_details(files, self.svc.source_for_item,
                              lambda it: self.bridge.size_found.emit(it.id, it.size), cancel)

        threading.Thread(target=run, daemon=True).start()

    def _on_count(self, n: int, req: int):
        if req == self._req:
            self.empty_sub.setText(f"{n:,}개 찾았어요")

    def _on_listed(self, root: DriveItem | None, err: str, req: int, links: list):
        if req != self._req:
            return
        self.load_btn.setEnabled(True)
        if root is None:
            self.root_lbl.setText("")
            self.count_lbl.setText("")
            self._show_list(False, "목록을 불러오지 못했어요", err)
            log.warning("목록 실패: %s", err)
            return
        bad = root.failed_folders()
        if err:
            self._toast(f"일부 링크를 불러오지 못했어요: {err}", error=True)
        elif bad:
            log.warning("폴더 %d개를 읽지 못함: %s (%s)", len(bad), bad[0].name, bad[0].failed)
            self._toast(f"'{bad[0].name}'" + (f" 등 폴더 {len(bad)}개를" if len(bad) > 1 else " 폴더를")
                        + " 읽지 못했어요. 안에 있는 파일이 목록에 없으니 다시 불러와 주세요.", error=True)
        self.root_item = root
        if {x.id for x in links} != {x.id for x in self._links}:
            self._set_dest("")       # 다른 링크면 저장 위치를 새로 고르게 (엉뚱한 폴더에 받는 실수 방지)
        self._links = links
        self.grid.set_root(None)
        self.tree.blockSignals(True)
        self.tree.clear()
        self._id_to_items.clear()
        top = self._make_item(root, None)
        self.tree.setSortingEnabled(False)
        self.tree.addTopLevelItem(top)
        top.setExpanded(True)
        self.tree.blockSignals(False)
        self.names.clear()
        self.names.dpr = max(2.0, self.devicePixelRatioF())
        if root.is_folder and root.children:       # 폴더 이름은 위 제목에 있으므로 안쪽부터 보여줌
            self.tree.setRootIndex(self.tree.indexFromItem(top))
        files = list(root.walk_files())
        self.root_lbl.setText(root.name)
        self._show_list(True)
        self._n_files = len(files)
        self._remember_link(root, links, len(files))
        log.info("목록: %s (파일 %d개, %s)", root.name, len(files), "로그인" if root.mode == "api" else "공개 링크")
        self._recalc_folder_sizes()
        self._apply_sort()
        self.grid.set_root(top)
        self._update_summary()
        self._apply_filter(self.filter.text())

    def _make_item(self, it: DriveItem, parent: QTreeWidgetItem | None) -> QTreeWidgetItem:
        q = FileItem(parent) if parent is not None else FileItem()
        q.setText(0, it.name)
        self._set_dates(q, it)
        q.setData(0, ITEM_ROLE, it)
        q.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
        if it.is_folder:
            q.setFlags(q.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
            q.setText(3, "폴더")
            q.setForeground(3, QColor(style.MUTED))
            if it.failed:
                q.setText(1, "읽지 못함")
                q.setForeground(1, QColor(style.ERR))
                q.setToolTip(0, f"이 폴더의 목록을 다 읽지 못했어요. 다시 불러와 주세요.\n{it.failed}")
                q.setToolTip(1, it.failed)
            for c in it.children:
                self._make_item(c, q)
            if not it.children:       # 파일이 있으면 폴더 체크는 안쪽 상태로 자동 계산됨
                q.setCheckState(0, Qt.Checked)
        else:
            q.setText(1, info_text(it))
            q.setText(2, fmt_size(it.size))
            q.setText(3, _ext(it.name))
            for col in (1, 2, 3):
                q.setForeground(col, QColor(style.MUTED))
            self._id_to_items.setdefault(it.id, []).append(q)
            if it.unsupported:
                q.setFlags(q.flags() & ~Qt.ItemIsUserCheckable & ~Qt.ItemIsEnabled)
                q.setToolTip(0, "구글 형식이라 받을 수 없는 항목입니다")
                q.setCheckState(0, Qt.Unchecked)
            else:
                q.setFlags(q.flags() | Qt.ItemIsUserCheckable)
                q.setCheckState(0, Qt.Checked)
                if it.export_mime:
                    q.setToolTip(0, "구글 문서 → 오피스 파일로 내보내기")
                if it.blocked:
                    self._mark_blocked(q)
                else:
                    self._mark_received(q, first=True)
        return q

    @staticmethod
    def _set_dates(q: QTreeWidgetItem, it: DriveItem):
        muted = QColor(style.MUTED)
        for col, iso in ((4, it.modified), (5, it.uploaded)):
            if iso:
                q.setText(col, fmt_when(iso))
                q.setToolTip(col, fmt_when(iso, full=True))
            q.setForeground(col, muted)

    def _mark_blocked(self, q: QTreeWidgetItem):
        """소유자가 다운로드를 막은 파일: 표시하고 선택 해제 (받으려 해도 실패하므로)."""
        q.setText(1, "다운로드 막힘")
        q.setForeground(1, QColor(style.ERR))
        q.setCheckState(0, Qt.Unchecked)
        q.setToolTip(0, "소유자가 다운로드를 막아둔 파일이에요. 드라이브에서 보기만 할 수 있어요.\n"
                        "더블클릭하면 드라이브 미리보기를 브라우저로 열어요.")

    def _mark_received(self, q: QTreeWidgetItem, first: bool = False):
        """이미 받은 파일은 흐리게 '받음'으로 표시하고 선택을 뺀다. 받은 뒤 바뀐 파일은 '변경됨'."""
        it: DriveItem = q.data(0, ITEM_ROLE)
        if it.is_folder or it.blocked or it.unsupported:
            return
        old, it.received = it.received, self.svc.history.state(it)
        info = info_text(it)
        if it.received == old and not first:
            if not old:
                q.setText(1, info)
            else:
                q.setText(1, " · ".join(x for x in ("받음" if old == "received" else "변경됨", info) if x))
            return
        if it.received:
            rec = self.svc.history.get(it.id) or {}
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(rec.get("at", 0)))
            label = "받음" if it.received == "received" else "변경됨"
            q.setText(1, f"{label} · {info}" if info else label)
            q.setForeground(1, QColor(style.OK if it.received == "received" else style.WARN))
            q.setToolTip(0, f"{when} 받음\n{rec.get('path', '')}"
                         + ("\n그 뒤로 드라이브의 파일이 바뀌었어요" if it.received == "changed" else ""))
        elif old:
            q.setText(1, info)
            q.setForeground(1, QColor(style.MUTED))
            q.setToolTip(0, "")
        q.setForeground(0, QColor(style.DIM if it.received == "received" else style.TEXT))
        if it.received == "received":
            q.setCheckState(0, Qt.Unchecked)
        elif it.received == "changed" or old:
            q.setCheckState(0, Qt.Checked)

    def _sync_received(self):
        """받기가 끝난 파일을 열려 있는 목록에 바로 반영."""
        if self._hist_ver == self.svc.history.version:
            return
        self._hist_ver = self.svc.history.version
        fids = self.svc.history.take_changed()
        if len(fids) > 300:          # 한꺼번에 많이 바뀌었으면 전부 다시 확인
            todo = [q for qs in self._id_to_items.values() for q in qs]
        else:                        # 보통은 방금 다 받은 파일 몇 개만
            todo = [q for fid in fids for q in self._id_to_items.get(fid, ())]
        for q in todo:
            self._mark_received(q)
        self.grid.refresh_checks()

    def _on_size(self, fid: str, size):
        for q in self._id_to_items.get(fid, []):
            q.setText(2, fmt_size(size))
            it = q.data(0, ITEM_ROLE)
            self._set_dates(q, it)
            if it.blocked and q.text(1) != "다운로드 막힘":
                self._mark_blocked(q)
            self._mark_received(q)
        self.grid.refresh_checks(sizes_changed=True)
        self._folder_timer.start()
        self._summary_timer.start()

    def _recalc_folder_sizes(self):
        def rec(q: QTreeWidgetItem) -> int:
            it: DriveItem = q.data(0, ITEM_ROLE)
            if not it.is_folder:
                return it.size or 0
            total = sum(rec(q.child(i)) for i in range(q.childCount()))
            it._tot = total
            if q.parent() is None:
                self.count_lbl.setText(f"파일 {self._n_files:,}개" + (f" · {fmt_size(total)}" if total else ""))
            q.setText(2, fmt_size(total) if total else "-")
            return total

        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            rec(self.tree.topLevelItem(i))
        self.tree.blockSignals(False)
        if self.tree.sortColumn() in (1, 2, 5) and self.tree.isSortingEnabled():
            # 용량, 정보, 업로드 시각은 나중에 채워지므로 다시 정렬
            self.tree.sortItems(self.tree.sortColumn(), self.tree.header().sortIndicatorOrder())
            if self.s.sort_key != "name":
                self.grid._rebuild()

    # ================================================================ 선택
    def _iter_file_items(self):
        stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while stack:
            q = stack.pop()
            it: DriveItem = q.data(0, ITEM_ROLE)
            if it.is_folder:
                stack.extend(q.child(i) for i in range(q.childCount()))
            else:
                yield q, it

    def _selected(self):
        out = []
        for q, it in self._iter_file_items():
            if it.unsupported or q.checkState(0) != Qt.Checked:
                continue
            parts = []
            p = q.parent()
            while p is not None:
                pi = p.data(0, ITEM_ROLE)
                if not pi.virtual:   # 링크 묶음 가상 폴더 이름은 저장 경로에 넣지 않음
                    parts.append(pi.name)
                p = p.parent()
            out.append((it, os.path.join(*reversed(parts)) if parts else ""))
        return out

    def _update_summary(self):
        sel = self._selected()
        total = sum(it.size or 0 for it, _ in sel)
        unknown = sum(1 for it, _ in sel if it.size is None)
        if sel:
            extra = f" (+{unknown}개 용량 확인 중)" if unknown and self.root_item and self.root_item.mode == "public" else ""
            if getattr(self.tree, "filtering", False):
                hidden = sum(1 for q, it in self._iter_file_items()
                             if q.isHidden() and q.checkState(0) == Qt.Checked and not it.unsupported)
                extra += f" (검색에 안 보이는 {hidden:,}개 포함)" if hidden else ""
            self.sel_lbl.setText(f"{len(sel):,}개 선택 · {fmt_size(total)}{extra}")
        else:
            self.sel_lbl.setText("선택 없음" if self.root_item else "")
        self.start_btn.setEnabled(bool(sel))
        can = [q for q, it in self._iter_file_items() if q.flags() & Qt.ItemIsUserCheckable
               and not (getattr(self.tree, "filtering", False) and q.isHidden())]
        self._all_on = bool(can) and all(q.checkState(0) == Qt.Checked for q in can)
        self.all_btn.setText("선택 해제" if self._all_on else "전체 선택")
        self.grid.refresh_checks()

    def _check_all(self, on: bool):
        state = Qt.Checked if on else Qt.Unchecked
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setCheckState(0, state)

    def _toggle_selected(self):
        items = self.tree.selectedItems()
        if not items:
            return
        new = Qt.Unchecked if items[0].checkState(0) == Qt.Checked else Qt.Checked
        for q in items:
            if q.flags() & Qt.ItemIsUserCheckable:
                q.setCheckState(0, new)

    def _tree_menu(self, pos):
        items = self.tree.selectedItems()
        if not items:
            return
        m = QMenu(self)
        a1 = m.addAction("선택 항목 체크")
        a2 = m.addAction("선택 항목 체크 해제")
        m.addSeparator()
        a3 = m.addAction("모두 펼치기")
        a4 = m.addAction("모두 접기")
        from .grid import is_video
        a_play = None
        if len(items) == 1 and is_video(items[0].data(0, ITEM_ROLE)) and not items[0].data(0, ITEM_ROLE).is_folder:
            m.insertSeparator(m.actions()[0])
            a_play = QAction("재생 (미리보기)", m)
            m.insertAction(m.actions()[0], a_play)
        act = m.exec(self.tree.viewport().mapToGlobal(pos))
        m.deleteLater()
        if act in (a1, a2):
            for q in items:
                if q.flags() & Qt.ItemIsUserCheckable:
                    q.setCheckState(0, Qt.Checked if act == a1 else Qt.Unchecked)
        elif act == a3:
            self.tree.expandAll()
        elif a_play is not None and act == a_play:
            self.play_item(items[0])
        elif act == a4:
            self.tree.collapseAll()

    def _apply_sort(self, save: bool = False):
        key = self.sort_combo.currentData() or "name"
        desc = self.s.sort_desc
        self.sort_dir.setIcon(make_icon("desc" if desc else "asc"))
        self.sort_dir.setToolTip("내림차순" if desc else "오름차순")
        order = Qt.DescendingOrder if desc else Qt.AscendingOrder
        hh = self.tree.header()
        hh.blockSignals(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortItems(SORT_COLS[key], order)
        hh.setSortIndicator(SORT_COLS[key], order)
        hh.blockSignals(False)
        self.grid.set_sort(key, desc)
        if save:
            self.s.sort_key = key
            self.s.save()

    def _flip_sort(self):
        self.s.sort_desc = not self.s.sort_desc
        self._apply_sort(save=True)

    def _on_tree_sort_clicked(self, col: int, order):
        key = COL_KEYS.get(col, "name")
        self.s.sort_desc = order == Qt.DescendingOrder
        if key in dict(SORT_KEYS):
            i = [k for k, _ in SORT_KEYS].index(key)
            self.sort_combo.blockSignals(True)
            self.sort_combo.setCurrentIndex(i)
            self.sort_combo.blockSignals(False)
            self.s.sort_key = key
        self.sort_dir.setIcon(make_icon("desc" if self.s.sort_desc else "asc"))
        self.grid.set_sort(key if key in dict(SORT_KEYS) else "name", self.s.sort_desc)
        self.s.save()

    # ================================================================ 영상 미리보기
    def _tree_double(self, q: QTreeWidgetItem, _col: int):
        from .grid import is_video
        it = q.data(0, ITEM_ROLE)
        if it is not None and not it.is_folder and is_video(it):
            self.play_item(q)

    def play_item(self, q: QTreeWidgetItem):
        it = q.data(0, ITEM_ROLE)
        if it is not None and it.blocked:
            from .preview import show_blocked
            self._toast("다운로드가 막힌 파일이라 드라이브 미리보기 창으로 열었어요" if show_blocked(it.id, it.resource_key)
                        else "다운로드가 막힌 파일이라 드라이브 미리보기를 브라우저로 열었어요")
            return
        try:
            from ..stream import StreamServer
            from .player import PlayerDialog
        except ImportError as e:   # QtMultimedia 없는 빌드
            self._toast(f"이 버전에는 영상 플레이어가 없어요: {e}", error=True)
            return
        if getattr(self, "stream", None) is None:
            self.stream = StreamServer()
        if getattr(self, "player", None) is None:
            self.player = PlayerDialog(self.stream, self.svc.source_for_item, self)
        from .grid import is_video
        if self.view_stack.currentIndex() == 1:
            playlist = self.grid.visible_videos()
        else:
            par = q.parent()
            sibs = [par.child(i) for i in range(par.childCount())] if par is not None else [q]
            playlist = [c for c in sibs if not c.data(0, ITEM_ROLE).is_folder and is_video(c.data(0, ITEM_ROLE))]
        if q not in playlist:
            playlist = [q]
        self.player.open_item(q, playlist)
        self.player.show()
        self.player.raise_()
        self.player.activateWindow()

    def _set_view(self, i: int):
        self.view_group.button(i).setChecked(True)
        if self.view_stack.currentIndex() not in (i, 2):   # 2 = 안내 화면 (목록 없음)
            self.view_stack.setCurrentIndex(i)
            self._view_fades[i].play()
            self._grid_tools()
            (self._thumb_timer if i == 0 else self.grid._vis_timer).start()

    def eventFilter(self, obj, ev):
        if obj is self.dest_btn and ev.type() == QEvent.Resize:
            QTimer.singleShot(0, self._elide_dest)
        if obj is self.link and ev.type() in (QEvent.FocusIn, QEvent.FocusOut):
            # 입력칸과 버튼이 한 상자라서 포커스 테두리는 바깥 상자에 표시
            self.link_field.set_lit(ev.type() == QEvent.FocusIn)
        if (ev.type() == QEvent.MouseButtonPress
                and ev.button() in (Qt.BackButton, Qt.ForwardButton)
                and isinstance(obj, QWidget) and obj.window() is self
                and self.view_stack.currentIndex() == 1 and self.grid.isVisible()):
            if ev.button() == Qt.BackButton:
                self.grid.go_back()
            else:
                self.grid.go_forward()
            return True
        return super().eventFilter(obj, ev)

    def _apply_filter(self, text: str):
        self.grid.set_filter(text)
        text = text.strip().lower()
        self.tree.filtering = bool(text)
        self.all_btn.setToolTip("검색 중에는 보이는 파일만 선택해요" if text else "")
        self._summary_timer.start()

        def rec(q: QTreeWidgetItem) -> bool:
            it: DriveItem = q.data(0, ITEM_ROLE)
            if it.is_folder:
                vis = False
                for i in range(q.childCount()):
                    vis = rec(q.child(i)) or vis
                vis = vis or not text
                q.setHidden(not vis and q.parent() is not None)
                if text and vis:
                    q.setExpanded(True)
                return vis
            vis = not text or text in it.name.lower()
            q.setHidden(not vis)
            return vis

        for i in range(self.tree.topLevelItemCount()):
            rec(self.tree.topLevelItem(i))

    # ================================================================ 다운로드 시작
    # 저장 위치는 미리 고르지 않는다. 버튼을 누르면 바로 폴더 선택 창, 최근 폴더는 옆 화살표.
    def _set_dest(self, path: str):
        self.save_dir = path
        self.dest_btn.setProperty("empty", not path)
        self.dest_btn.style().unpolish(self.dest_btn)
        self.dest_btn.style().polish(self.dest_btn)
        self.dest_btn.setToolTip(path)
        self.recent_btn.setVisible(bool(self._recent_dirs()))
        self._elide_dest()

    def _elide_dest(self):
        fm = self.dest_btn.fontMetrics()
        self.dest_btn.setText(fm.elidedText(self.save_dir, Qt.ElideMiddle, max(60, self.dest_btn.width() - 56))
                              .replace("&", "&&") if self.save_dir else "저장 위치 선택")

    def _recent_dirs(self) -> list:
        """최근 저장 위치. NAS 는 있는지 확인하지 않는다 (꺼져 있으면 확인하는 데만 수십 초 걸려 화면이 멈춤)."""
        return [d for d in self.s.extra.get("recent_dirs", [])
                if isinstance(d, str) and (is_network_path(d) or os.path.isdir(d))]

    def _use_dest(self, d: str):
        d = os.path.normpath(d)
        self.s.last_save_dir = d
        old = self.s.extra.get("recent_dirs", [])
        self.s.extra["recent_dirs"] = ([d] + [x for x in old if x != d])[:6]
        self._set_dest(d)
        self.s.save()

    def _choose_dest(self, *_) -> bool:
        d = QFileDialog.getExistingDirectory(self, "저장 위치 선택", self.s.last_save_dir)
        if d:
            self._use_dest(d)
        return bool(d)

    def _ensure_dest(self) -> bool:
        """저장 위치를 안 골랐으면 폴더 선택 창을 띄운다. 취소하면 False."""
        return bool(self.save_dir) or self._choose_dest()

    def _keep_struct_changed(self, on: bool):
        self.s.keep_folder_structure = on
        self.underscore.setEnabled(on)
        self.s.save()

    def _underscore_changed(self, on: bool):
        self.s.folder_underscore = on
        self.s.save()

    def _off_screen(self, fn, *args):
        return off_screen(fn, *args, slow=lambda: self._toast("저장 위치의 응답을 기다리고 있어요"))

    def _start_download(self):
        if not self.root_item or self._starting:
            return
        if not self._ensure_dest():
            return
        dest = self.save_dir
        self._starting = True
        try:
            def look():
                os.makedirs(dest, exist_ok=True)
                tasks = self.svc.plan(picked, dest)
                return tasks, self.svc.shortage(tasks)
            picked = self._selected()
            got = self._off_screen(look)
            if got is None or self._closed:
                return
            tasks, short = got
            if not self._confirm_space(short):
                return
            n = self._off_screen(self.svc.start, tasks)
            if n is None or self._closed:
                return
        except OSError as e:
            self._toast(f"저장 위치를 만들 수 없어요: {e}", error=True)
            return
        finally:
            self._starting = False
        self._switch_page(1)
        self._refresh_downloads()
        self._toast(f"{n:,}개 파일을 다운로드 목록에 추가했어요" if n else "이미 다운로드 목록에 있는 파일이에요")

    def _confirm_space(self, short) -> bool:
        """받기 전에 디스크 공간 확인. 모자라면 얼마가 모자란지 알려주고 물어본다."""
        if not short:
            return True
        lines = [f"{where}  필요 {fmt_size(need)} / 남음 {fmt_size(free)} ({fmt_size(need - free)} 부족)"
                 for where, need, free in short]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("디스크 공간 부족")
        box.setText("저장할 드라이브에 공간이 모자라요.\n\n" + "\n".join(lines))
        box.setInformativeText("공간을 비우거나 저장 위치를 바꾼 뒤 받는 게 좋아요. 그대로 받으면 공간이 되는 파일까지만 받아요.")
        go = box.addButton("그대로 받기", QMessageBox.AcceptRole)
        stop = box.addButton("취소", QMessageBox.RejectRole)
        box.setDefaultButton(stop)
        box.exec()
        return box.clickedButton() is go

    # ================================================================ 링크 감시
    def _add_watch(self):
        if not self.root_item or not self._links:
            return
        if self.svc.watcher.find(self._links):
            self._toast("이미 감시 중인 링크예요")
            self._switch_page(2)
            return
        if not self._ensure_dest():
            return
        files = [f for f in self.root_item.walk_files() if not f.unsupported and not f.blocked]
        left = [f for f in files if f.received != "received"]
        box = QMessageBox(self)
        box.setWindowTitle("링크 감시")
        box.setText(f"'{self.root_item.name}'에 새로 올라오는 파일을 자동으로 받을게요.\n저장 위치: {self.save_dir}")
        only = box.addButton("새로 올라오는 것만", QMessageBox.AcceptRole)
        also = box.addButton(f"안 받은 {len(left):,}개도 지금 받기", QMessageBox.ActionRole) if left else None
        cancel = box.addButton("취소", QMessageBox.RejectRole)
        box.setDefaultButton(only)
        box.setEscapeButton(cancel)
        box.exec()
        hit = box.clickedButton()
        if hit not in (only, also) or hit is None:
            return
        self.svc.watcher.add(self.root_item.name, self._links, self.save_dir, self.s.keep_folder_structure,
                             self.s.folder_underscore, self.root_item, include_existing=hit is also)
        self._switch_page(2)
        self.watch_page.refresh()
        self._toast("감시를 시작했어요. 앱이 켜져 있는 동안 확인해요.")

    def _open_watch_link(self, url: str):
        self.link.setText(url)
        self._load()

    def _on_watch_new(self, name: str, files: list):
        text = files[0] if len(files) == 1 else f"{files[0]} 외 {len(files) - 1}개"
        self._toast(f"{name}: 새 파일 {len(files)}개를 받기 시작했어요")
        self._tray_message(f"{name}에 새 파일 {len(files)}개", text)

    def _tray_message(self, title: str, text: str):
        if self.s.notify_done and self.tray is not None:
            from PySide6.QtWidgets import QSystemTrayIcon
            self.tray.showMessage(title, text, QSystemTrayIcon.Information, 10000)

    # ================================================================ 업데이트
    def _check_update(self):
        if self.s.check_updates:
            self.updater.run()

    def _on_update_state(self):
        u = self.updater
        if not u.info:
            return
        ver = u.info["version"]
        self.update_btn.setText({"downloading": f"새 버전 받는 중 {u.progress * 100:.0f}%",
                                 "ready": f"{ver} 업데이트"}.get(u.state, f"새 버전 {ver}"))
        self.update_btn.setVisible(u.state != "idle")
        if u.state in ("ready", "found") and self.s.extra.get("update_seen") != ver:
            self.s.extra["update_seen"] = ver
            self.s.save()
            self._tray_message(f"Drivepull {ver} 준비됨" if u.state == "ready" else f"Drivepull {ver}이 나왔어요",
                               "앱 왼쪽 아래에서 업데이트할 수 있어요")

    def _show_update(self):
        u = self.updater
        info = u.info
        if not info or u.state == "downloading":
            return
        ready = u.state == "ready"
        box = QMessageBox(self)
        box.setWindowTitle("업데이트")
        box.setText(f"Drivepull {APP_VERSION} → {info['version']}")
        notes = info["notes"]
        text = notes[:900] + ("…" if len(notes) > 900 else "")
        busy = any(t.status in UNFINISHED for t in self.svc.manager.snapshot())
        if ready and busy:
            text += "\n\n받던 파일은 업데이트한 뒤 자동으로 이어받아요."
        box.setInformativeText(text)
        go = box.addButton("업데이트하고 다시 시작" if ready else "브라우저로 받기", QMessageBox.AcceptRole)
        box.addButton("나중에", QMessageBox.RejectRole)
        box.setDefaultButton(go)
        box.exec()
        if box.clickedButton() is not go:
            return
        if not ready:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl(info["url"] or info["page"]))
            return
        from ..updater import sha256
        try:
            ok = sha256(u.path) == info["sha256"]      # 받아둔 뒤 바뀌지 않았는지 실행 직전에 한 번 더
        except OSError:
            ok = False
        if not ok:
            u.state = "idle"
            self.update_btn.hide()
            self._check_update()
            self._toast("받아둔 업데이트 파일에 문제가 있어서 다시 받을게요", error=True)
            return
        self.s.extra["resume_after_update"] = [t.uid for t in self.svc.manager.snapshot()
                                               if t.status in OPEN]
        self.s.extra["updating_to"] = info["version"]
        self.update_path = str(u.path)
        self._quitting = True
        self.close()

    # ================================================================ 다운로드 목록
    def _refresh_downloads(self):
        tasks = self.svc.manager.snapshot()
        self._track_batch(tasks)
        self._sync_received()
        if self.svc.auth.expired and not self._expired_told:
            self._expired_told = True
            self._update_account()
            self._toast("구글 로그인이 만료됐어요. 왼쪽 아래에서 다시 로그인해 주세요.", error=True)
        if self._dl_reorder:        # 먼저 받기로 순서가 바뀜: 줄을 새 순서로 다시 만든다
            self._dl_reorder = False
            self.dl.clear()
            self._dl_rows.clear()
            self._dl_seen.clear()
        uids = {t.uid for t in tasks}
        gone = [uid for uid in self._dl_rows if uid not in uids]
        if len(gone) > 100:          # 한꺼번에 많이 지울 땐 (완료 항목 지우기) 하나씩 빼는 것보다 새로 만드는 게 빠름
            self.dl.clear()
            self._dl_rows.clear()
            self._dl_seen.clear()
        else:
            for uid in gone:
                q = self._dl_rows.pop(uid)
                self._dl_seen.pop(uid, None)
                idx = self.dl.indexOfTopLevelItem(q)
                if idx >= 0:
                    self.dl.takeTopLevelItem(idx)
        active = queued = done = 0
        now = time.time()
        fresh, moving = [], {}
        for t in tasks:
            if t.status in RUNNING:
                active += 1
            elif t.status in ("queued",) + PARKED:
                queued += 1
            elif t.status in ("done", "skipped"):
                done += 1
            prog = (t.done_bytes / t.size) if t.size else (1.0 if t.status in ("done", "skipped") else 0.0)
            if t.status in AFTER and t.size:
                prog = t.verify_bytes / t.size
            if t.status in ProgressDelegate.MOVING or self.dl_bar.shown.get(t.uid, prog) != prog:
                moving[t.uid] = (prog, t.status)
            # 안 바뀐 줄은 건너뜀 (대기 중인 파일이 수천 개여도 0.4초마다 전부 다시 쓰지 않게)
            seen = (t.status, t.done_bytes, t.verify_bytes, int(t.speed) >> 14, t.connections, t.error, t.note,
                    t.verified, t.size, t.dest, t.disk_wait >= SLOW_DISK, t.disk_stuck, t.unzipped, t.zip_removed,
                    int(t.retry_at - now) if t.status in PARKED else 0)
            if self._dl_seen.get(t.uid) == seen:
                continue
            self._dl_seen[t.uid] = seen
            q = self._dl_rows.get(t.uid)
            if q is None:
                q = DlItem([t.name, "", "", "", "", "", ""])
                q.setData(0, ITEM_ROLE, t.uid)
                q.setData(0, SORT_ROLE, None)
                q.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
                q.setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
                q.setTextAlignment(4, Qt.AlignRight | Qt.AlignVCenter)
                fresh.append(q)
                self._dl_rows[t.uid] = q
            q.setData(2, PROGRESS_ROLE, prog)
            q.setData(2, STATUS_ROLE, t.status)
            q.setData(1, SORT_ROLE, t.size or 0)
            q.setData(2, SORT_ROLE, round(prog, 3))
            q.setData(3, SORT_ROLE, round(t.speed / 1e5))
            q.setData(5, SORT_ROLE, ["downloading", "starting", "verifying", "moving", "unzipping", "offline", "waiting",
                                     "queued", "paused", "error", "canceled", "done", "skipped"].index(t.status)
                      if t.status in STATUS_LABEL else 99)
            q.setText(1, fmt_size(t.size))
            running = t.status in RUNNING
            q.setText(3, fmt_speed(t.speed) if running else "")
            left_bytes = (t.size - (t.verify_bytes if t.status in ("moving", "unzipping") else t.done_bytes)) \
                if t.size else 0
            eta = (left_bytes / t.speed) if (running and t.size and t.speed > 1) else None
            q.setText(4, fmt_eta(eta))
            q.setData(4, SORT_ROLE, int(eta) if eta else 10 ** 9)
            label = STATUS_LABEL.get(t.status, t.status)
            slow_disk = t.status == "downloading" and t.disk_wait >= SLOW_DISK
            if t.disk_stuck and t.status == "downloading":
                label = "저장 위치 응답 없음"
            elif slow_disk:
                label = f"{label} · 저장 위치가 느림"
            elif t.status == "downloading" and t.connections:
                label = f"{label} · {t.connections}연결"
            if t.status == "error":
                label = "오류: " + (t.error.split(".")[0].split(" (")[0] if t.error else "")
            elif t.status == "waiting":
                left = max(0, int((t.retry_at - now) // 60) + 1)
                label = f"구글 제한 · {left}분 후 재시도"
            elif t.status == "offline":
                left = max(0, int(t.retry_at - now))
                why = ("저장 위치 끊김" if t.error.startswith("저장 위치") else "구글 요청 제한"
                       if t.error.startswith("구글 요청 제한") else "구글 응답 없음" if t.error.startswith("구글")
                       else "연결 끊김")
                label = f"{why} · {left}초 후 재시도" if left < 90 else f"{why} · {left // 60 + 1}분 후 재시도"
            elif t.status == "done":
                unzip_failed = not t.unzipped and t.note.startswith("압축")
                label = ("완료 · 압축 풀고 zip 삭제" if t.zip_removed else "완료 · 압축 풂" if t.unzipped
                         else "완료 · 압축 못 풂" if unzip_failed
                         else "완료 · 검증됨" if t.verified else "완료 · 검증 안 됨")
            q.setText(5, label)
            # 색은 앞의 점에만: 받는 중 = 포인트 색, 완료 = 초록, 기다림 = 노랑, 오류 = 빨강
            dot = {"done": style.OK, "skipped": style.OK, "error": style.ERR, "waiting": style.WARN,
                   "offline": style.WARN, "verifying": style.WARN, "moving": style.WARN, "unzipping": style.WARN,
                   "canceled": style.FAINT, "paused": style.DIM, "queued": style.FAINT}.get(t.status, style.TINT)
            if t.status == "done" and not t.unzipped and t.note.startswith("압축"):
                dot = style.WARN
            q.setData(5, DOT_ROLE, dot)
            color = (style.ERR if t.status == "error" else style.TEXT if t.status in RUNNING + PARKED
                     else style.MUTED)
            q.setForeground(5, QColor(color))
            tip = t.dest + (f"\n{t.error}" if t.error else "") + (f"\n{t.note}" if t.note else "")
            if t.status == "done":
                tip += "\n" + ("드라이브의 검사값(MD5)과 같은 걸 확인했어요." if t.verified
                               else "크기만 확인했어요. 구글이 로그인 없는 공개 링크에는 검사값을 주지 않아요.\n"
                                    "구글 로그인 후 받으면 손상 검사까지 해요." if not t.md5
                               else "설정에서 손상 검사가 꺼져 있어요.")
            elif t.status == "offline" and t.error.startswith("저장 위치"):
                tip += "\n저장 위치(NAS, 외장 디스크)가 다시 연결되면 받은 곳부터 자동으로 이어받아요."
            elif t.status == "offline" and t.error.startswith("구글 요청 제한"):
                tip += "\n구글이 요청이 많다고 잠깐 막았어요. 속도를 줄이고 기다렸다가 자동으로 다시 받아요."
            elif t.status == "offline":
                tip += "\n다시 연결되면 받은 곳부터 자동으로 이어받아요."
            elif t.status == "unzipping":
                tip += "\n다 받은 zip 을 풀고 있어요. 푼 파일을 확인한 뒤에만 zip 을 지워요."
            elif t.status == "moving":
                tip += f"\n{MY_PC} 임시 폴더에 다 받은 파일을 저장 위치로 옮기고 있어요."
            if t.disk_stuck and t.status == "downloading":
                tip += "\n저장 위치(NAS, 외장 디스크)가 응답하지 않아요. 연결을 확인해 주세요. 다시 응답하면 이어서 받아요."
            elif slow_disk:
                tip += (f"\n저장 위치가 받는 속도를 못 따라가고 있어요 (기다린 시간의 {t.disk_wait * 100:.0f}%가 저장)."
                        + (f"\nNAS에 저장하는 중이면 설정의 'NAS에 저장할 때 {MY_PC}에 먼저 받고 옮기기'를 켜 보세요."
                           if not t.stage and is_network_path(t.dest) else ""))
            q.setToolTip(0, tip)
            q.setToolTip(5, tip)
        if fresh:
            # 정렬을 잠깐 끄고 한꺼번에 넣는다: 정렬은 한 번만 하고, 정렬이 켜진 채로 여러 줄을 넣으면 Qt 가 순서를 뒤집어 넣는다
            col, order = self.dl.header().sortIndicatorSection(), self.dl.header().sortIndicatorOrder()
            self.dl.setSortingEnabled(False)
            self.dl.addTopLevelItems(fresh)
            self.dl.header().setSortIndicator(col, order)
            self.dl.setSortingEnabled(True)
        n_open = active + queued
        self.seg_dl.set_count(n_open)
        spd = self.svc.manager.total_speed()
        self.dl_bar.wake(moving, uids)
        self.mark.set_active(active > 0)
        parts = []
        open_ = [t for t in tasks if t.status in OPEN]
        if len(open_) > 1 and all(t.size for t in open_):
            left = sum(max(0, t.size - t.done_bytes) for t in open_)
            parts.append(f"남은 용량 {fmt_size(left)}")
            if spd > 1:
                parts.append(f"약 {fmt_eta(left / spd)}")
        if spd > 1:
            parts.append(f"전체 {fmt_speed(spd)}")
        slowed, rest, at_once = self.svc.manager.pace()
        if slowed and (active or queued):
            # 구글이 요청이 많다고 거절함: 자동으로 줄였다가 다시 올리는 중
            parts.append(f"구글 요청 제한 · {rest}초 쉬는 중" if rest else f"구글 요청 제한 · 작은 파일 {at_once}개씩")
            if not self._pace_told:
                self._pace_told = True
                self._toast("구글이 요청이 많다고 잠깐 막았어요. 속도를 줄였다가 자동으로 다시 올려요."
                            + ("" if self.svc.api().usable else " 구글 로그인을 하면 덜 막혀요."))
        elif not slowed:
            self._pace_told = False
        if active:
            parts.append(f"진행 {active}")
        if queued:
            parts.append(f"대기 {queued}")
        if done:
            parts.append(f"완료 {done}")
        self.total_lbl.setText(" · ".join(parts) or "받는 파일이 없어요")
        # 전체 진행률: 남은 파일이 있을 때 이번 목록 전체 기준
        size = sum(t.size or 0 for t in tasks if t.status != "canceled")
        got = sum((t.size or 0) if t.status in ("done", "skipped") + AFTER else t.done_bytes
                  for t in tasks if t.status != "canceled")
        frac = got / size if size else 0.0
        self.dl_total.setVisible(bool(tasks))
        self.dl_total.set_value(frac)
        parked = next((t.status for t in tasks if t.status in PARKED), "")
        self.side_stat.setVisible(active > 0 or bool(parked))
        self.side_bar.set_value(frac)
        self.side_lbl.setText(f"{frac * 100:.0f}%" + (f" · {fmt_speed(spd)}" if spd > 1 else "") if active
                              else "자동으로 다시 시도 중" if parked == "offline" else "구글 제한 · 대기 중")
        for b in self.dl_tools:
            b.setVisible(bool(tasks))
        self.clear_btn.setVisible(any(t.status in ("done", "skipped", "canceled") for t in tasks))
        self.all_toggle.setText("모두 일시정지" if n_open else "모두 재개")
        self.all_toggle.setVisible(bool(n_open) or any(t.status in ("paused", "error") for t in tasks))
        self.empty_dl.setVisible(not tasks)
        self.dl.setVisible(bool(tasks))
        # 창 제목과 작업 표시줄 아이콘에도 진행률
        self.setWindowTitle(f"{frac * 100:.0f}% · Drivepull" if active else "Drivepull")
        if active:
            self.taskbar.set(self, frac, "normal")
        elif any(t.status == "error" for t in tasks):
            self.taskbar.set(self, max(frac, 0.02), "error")
        elif n_open or any(t.status == "paused" for t in tasks):
            self.taskbar.set(self, max(frac, 0.02), "paused")
        else:
            self.taskbar.set(self, 0.0, "none")
        if self.pages.currentIndex() == 3:
            self.history_page.refresh()

    def _dl_menu(self, pos):
        uids = [q.data(0, ITEM_ROLE) for q in self.dl.selectedItems()]
        if not uids:
            return
        m = QMenu(self)
        mine = [t for u in uids if (t := self.svc.manager.get(u))]
        a_first = m.addAction(make_icon("first", "#d8d8d8"), "먼저 받기")
        a_first.setEnabled(any(t.status in UNFINISHED and t.status not in RUNNING for t in mine))
        m.addSeparator()
        a_pause = m.addAction("일시정지")
        a_resume = m.addAction("재개 / 다시 시도")
        a_cancel = m.addAction("취소 (받던 임시 파일 삭제)")
        a_open = m.addAction("폴더 열기")
        zips = [t.uid for t in mine if t.status in ("done", "skipped") and t.dest.lower().endswith(".zip")
                and not t.zip_removed]
        a_unzip = m.addAction("압축 풀기") if zips else None
        m.addSeparator()
        a_rm = m.addAction("목록에서 삭제")
        act = m.exec(self.dl.viewport().mapToGlobal(pos))
        m.deleteLater()
        mgr = self.svc.manager
        if act == a_first:
            mgr.prioritize(uids)
            self._dl_reorder = True
            self.dl.header().setSortIndicator(-1, Qt.AscendingOrder)     # 받는 순서대로 보이게
            self._toast("먼저 받을게요. 동시에 받는 수가 찼어도 바로 시작해요.")
        elif act == a_pause:
            mgr.pause(uids)
        elif act == a_resume:
            mgr.resume(uids)
        elif act == a_cancel:
            if self._confirm_discard(uids, "취소"):
                mgr.cancel(uids)
        elif act == a_open:
            self._open_folder(uids)
        elif a_unzip is not None and act == a_unzip:
            if not mgr.unzip(zips):
                self._toast("zip 파일을 찾을 수 없어요", error=True)
        elif act == a_rm:
            if self._confirm_discard(uids, "삭제"):
                mgr.remove(uids)
        self._refresh_downloads()

    # ================================================================ 절전 방지 · 완료 알림
    def _init_tray(self):
        from PySide6.QtWidgets import QSystemTrayIcon
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        from PySide6.QtWidgets import QApplication
        icon = QApplication.windowIcon()
        if icon.isNull():
            from .logo import menu_bar_icon      # 맥 메뉴 막대 (독 아이콘은 앱에 든 것을 그대로 쓰려고 창 아이콘을 정하지 않음)
            icon = menu_bar_icon()
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("DRIVEPULL")
        self.tray.messageClicked.connect(self._bring_front)
        if not MAC:             # 맥은 누르면 메뉴가 펼쳐짐
            self.tray.activated.connect(
                lambda why: self.bring_front() if why != QSystemTrayIcon.Context else None)
        menu = QMenu(self)
        menu.addAction("열기", self.bring_front)
        menu.addAction("감시 링크 지금 확인", self.svc.watcher.check_now)
        menu.addSeparator()
        menu.addAction("종료", self._quit_from_tray)
        self.tray.setContextMenu(menu)
        self.tray.show()

    def app_state_changed(self, state):
        """맥: 창을 닫고 메뉴 막대에서 감시하는 중에 독 아이콘을 누르면 창을 다시 연다."""
        if state == Qt.ApplicationActive and self.isHidden() and not self._closed:
            self.bring_front()

    def quit_requested(self):
        """맥: ⌘Q, 독 메뉴의 종료, 로그아웃·시스템 종료. 창이 숨어 있어도 정리하고 끝낸다."""
        if self._closed:
            return
        from .. import mac
        try:
            ending = mac.session_ending()
        except Exception:  # noqa: BLE001
            ending = False
        if ending:              # 물어보느라 맥이 꺼지는 걸 막지 않는다. 받던 파일은 다음에 켜면 이어받음
            self._session_ending()
            self._closed = True
            self._dl_timer.stop()
            os._exit(0)
        self._quit_from_tray()

    def _quit_from_tray(self):
        self._quitting = True
        if not self.close():        # 받던 파일 확인 창에서 취소하면 계속 실행
            self._quitting = False

    def bring_front(self):
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def _bring_front(self):
        self.bring_front()
        self._switch_page(1)

    def _track_batch(self, tasks):
        """받기가 하나라도 진행 중이면 절전 방지, 모두 끝나면 해제하고 완료 알림."""
        busy = [t for t in tasks if t.status in OPEN]
        for t in busy:
            self._batch.add(t.uid)
        if busy and not self._batch_active:
            self._batch_active = True
            if self.s.keep_awake:
                keep_awake(True)
        elif not busy and self._batch_active:
            self._batch_active = False
            keep_awake(False)
            self._notify_batch(tasks)
            self._batch.clear()

    def _notify_batch(self, tasks):
        mine = [t for t in tasks if t.uid in self._batch]
        done = [t for t in mine if t.status in ("done", "skipped")]
        errs = [t for t in mine if t.status == "error"]
        paused = [t for t in mine if t.status in ("paused", "canceled")]
        if not done and not errs:
            return   # 사용자가 멈추거나 취소만 한 경우는 알리지 않음
        title = "다운로드 완료" if not errs else "다운로드 끝 (오류 있음)"
        msg = f"{len(done)}개 파일 · {fmt_size(sum(t.size or 0 for t in done))}"
        if errs:
            msg += f"\n오류 {len(errs)}개: {errs[0].name}" + (" 외" if len(errs) > 1 else "")
        if paused:
            msg += f"\n일시정지·취소 {len(paused)}개"
        kept = [t for t in done if not t.unzipped and t.note.startswith("압축을 풀지 못함")]
        if kept:
            msg += f"\n압축을 못 푼 zip {len(kept)}개: {kept[0].name}" + (" 외" if len(kept) > 1 else "")
        if self.s.notify_done and self.tray is not None:
            from PySide6.QtWidgets import QSystemTrayIcon
            self.tray.showMessage(title, msg, QSystemTrayIcon.Warning if errs else QSystemTrayIcon.Information,
                                  10000)
        from PySide6.QtWidgets import QApplication
        QApplication.alert(self, 0)   # 작업 표시줄 아이콘 깜빡임
        self._last_notice = (title, msg)
        self._toast(f"{title} · {msg.splitlines()[0]}", error=bool(errs))
        log.info("%s: %s", title, msg.replace("\n", " / "))

    def _row_action(self, action: str, uid: str):
        mgr = self.svc.manager
        t = mgr.get(uid)
        if not t:
            return
        if action == "toggle":
            if t.status in OPEN:
                mgr.pause([uid])
            elif t.status in ("done", "skipped"):
                self._open_folder([uid])
            else:
                mgr.resume([uid])
        elif action == "cancel":
            if self._confirm_discard([uid], "취소"):
                mgr.cancel([uid])
        elif action == "delete":
            if self._confirm_discard([uid], "삭제"):
                mgr.remove([uid])
        self._refresh_downloads()

    def _confirm_discard(self, uids, verb: str) -> bool:
        """1GB 넘게 받은 걸 버릴 땐 한 번 확인."""
        ts = [t for u in uids if (t := self.svc.manager.get(u)) and t.status in UNFINISHED]
        got = sum(t.done_bytes for t in ts)
        if got < 1024 ** 3:
            return True
        r = QMessageBox.question(
            self, f"다운로드 {verb}",
            f"{len(ts)}개 파일에서 받은 {fmt_size(got)}가 삭제되고 다시 받으려면 처음부터 받아야 해요.\n{verb}할까요?")
        return r == QMessageBox.Yes

    def _ask_leftovers(self):
        """이전 실행에서 남은 임시 파일: 이어받을지 지울지."""
        left = self.svc.manager.partial_tasks()
        if not left:
            return
        got = sum(t.done_bytes for t in left)
        box = QMessageBox(self)
        box.setWindowTitle("받다 만 파일")
        box.setText(f"이전에 받다 만 파일 {len(left)}개가 있어요 (받은 양 {fmt_size(got)}).")
        keep = box.addButton("이어받기", QMessageBox.AcceptRole)
        drop = box.addButton("임시 파일 삭제", QMessageBox.DestructiveRole)
        box.setDefaultButton(keep)
        box.exec()
        if box.clickedButton() is drop:
            n = self.svc.manager.discard_unfinished()
            self._toast(f"받다 만 파일 {n}개를 정리했어요")
        else:
            self.svc.manager.resume([t.uid for t in left])
            self._switch_page(1)
        self._refresh_downloads()

    def _open_folder(self, uids):
        t = self.svc.manager.get(uids[0]) if uids else None
        if not t:
            return
        # zip 을 풀고 지웠으면 풀린 폴더를 보여줌
        if not self._off_screen(reveal, t.unzipped if t.zip_removed and t.unzipped else t.dest) and not self._closed:
            self._toast("저장 폴더를 찾을 수 없어요", error=True)

    # ================================================================ 종료
    def closeEvent(self, e):
        if (self.s.watch_in_tray and not self._quitting and self.tray is not None
                and self.svc.watcher.active()):
            e.ignore()
            self.hide()
            if not self.s.extra.get("tray_told"):
                self.s.extra["tray_told"] = True
                self.s.save()
                if MAC:
                    self._tray_message("메뉴 막대에서 계속 감시해요", "완전히 끄려면 ⌘Q 를 누르거나 메뉴 막대 아이콘에서 종료를 누르세요")
                else:
                    self._tray_message("트레이에서 계속 감시해요", "완전히 끄려면 트레이 아이콘을 우클릭해 종료를 누르세요")
            return
        mgr = self.svc.manager
        tasks = mgr.snapshot()
        active = [t for t in tasks if t.status in RUNNING]
        unfinished = [t for t in tasks if t.status in UNFINISHED]
        discard = False
        if self.update_path:
            pass                    # 업데이트: 묻지 않고 받던 부분을 남겨둠 (다시 켜지면 이어받음)
        elif unfinished and self.s.cleanup_on_exit:
            got = sum(t.done_bytes for t in unfinished)
            box = QMessageBox(self)
            box.setWindowTitle("종료")
            box.setText(f"다 받지 못한 파일이 {len(unfinished)}개 있어요 (받은 양 {fmt_size(got)}).\n"
                        "종료하면서 임시 파일을 삭제할까요?")
            b_keep = box.addButton("남겨두고 종료 (다음에 이어받기)", QMessageBox.AcceptRole)
            b_del = box.addButton("삭제하고 종료", QMessageBox.DestructiveRole)
            b_cancel = box.addButton("취소", QMessageBox.RejectRole)
            box.setDefaultButton(b_keep)       # Enter 를 눌러도 받은 부분이 지워지지 않게
            box.setEscapeButton(b_cancel)
            box.exec()
            if box.clickedButton() not in (b_del, b_keep):
                e.ignore()
                return
            discard = box.clickedButton() is b_del
        elif active:
            r = QMessageBox.question(
                self, "다운로드 중",
                "받고 있는 파일이 있어요. 종료하면 일시정지되고, 다음에 실행하면 이어받을 수 있어요.\n종료할까요?")
            if r != QMessageBox.Yes:
                e.ignore()
                return
        self._dl_timer.stop()
        self._closed = True

        def geometry():
            self.s.window_geometry = bytes(self.saveGeometry().toHex()).decode()
            self.s.save()
        # 하나가 실패해도 나머지는 끝까지 한다: 중간에 멈추면 창만 사라지고 앱은 남아서 다시 켜지지 않게 됨
        for step in (geometry,
                     lambda: self._cancel and self._cancel.set(),
                     self.loader.shutdown,
                     lambda: keep_awake(False),
                     lambda: self.tray is not None and self.tray.hide(),
                     lambda: getattr(self, "player", None) is not None and self.player.close(),
                     lambda: getattr(self, "stream", None) is not None and self.stream.shutdown(),
                     self.svc.shutdown,          # 받던 연결을 모두 멈추고 파일을 닫은 뒤
                     lambda: discard and mgr.discard_unfinished(),
                     # 다 받은 항목(완료·이미 있음·취소됨)은 목록에서 정리 (받은 파일은 디스크에 그대로)
                     mgr.clear_finished,
                     mgr.save_queue):
            try:
                step()
            except Exception as ex:  # noqa: BLE001
                log.error("종료 중 오류", exc_info=ex)
        e.accept()
        from PySide6.QtWidgets import QApplication
        QApplication.exit(0)   # quit() 은 창 닫기를 다시 불러서 쓰지 않음

    def sizeHint(self):
        return QSize(1240, 800)
