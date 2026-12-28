from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QSpinBox, QVBoxLayout)

from ..auth import import_client_secret, load_client_config
from ..config import APP_VERSION, MAC, MY_PC, Settings
from ..disk import is_network_path
from ..log import log_path
from . import style
from .glass import GlassFrame, Swatches, Switch
from .msgbox import QMessageBox
from .widgets import ElideLabel, reveal


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.s = settings
        self.accent = style.accent          # 고르는 즉시 화면에 보여주고, 취소하면 되돌린다
        self.setWindowTitle("설정")
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 16)
        root.setSpacing(16)
        cols = QHBoxLayout()
        cols.setSpacing(14)
        left, right = QVBoxLayout(), QVBoxLayout()
        for c in (left, right):
            c.setSpacing(14)
            cols.addLayout(c, 1)
        root.addLayout(cols)

        def card(col, text: str) -> QVBoxLayout:
            """제목이 있는 유리판 한 장."""
            box = GlassFrame(16, 0.8)
            lay = QVBoxLayout(box)
            lay.setContentsMargins(18, 14, 18, 14)
            lay.setSpacing(6)
            t = QLabel(text)
            t.setObjectName("groupTitle")
            lay.addWidget(t)
            lay.addSpacing(2)
            col.addWidget(box)
            return lay

        def check(lay, attr: str, text: str, tip: str = "") -> Switch:
            c = Switch(text)
            c.setChecked(getattr(settings, attr))
            c.setToolTip(tip)
            lay.addWidget(c)
            return c

        # ---- 왼쪽: 다운로드
        lay = card(left, "다운로드")
        self.auto = Switch("연결 수 자동 조절")
        self.auto.setChecked(settings.auto_connections)
        self.auto.toggled.connect(self._auto_toggled)
        lay.addWidget(self.auto)
        form = QFormLayout()
        form.setContentsMargins(0, 4, 0, 6)
        form.setSpacing(8)
        form.setHorizontalSpacing(16)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.conns = QSpinBox()
        self.conns.setRange(1, 32)
        self.conns.setValue(settings.connections_per_file)
        self.conns_lbl = QLabel()
        form.addRow(self.conns_lbl, self.conns)
        self.files = QSpinBox()
        self.files.setRange(1, 10)
        self.files.setValue(settings.concurrent_files)
        form.addRow("동시에 받을 파일 수", self.files)
        self.limit = QSpinBox()
        self.limit.setRange(0, 2000)
        self.limit.setSpecialValueText("제한 없음")
        self.limit.setSuffix(" MB/s")
        self.limit.setValue(int(settings.speed_limit_mb or 0))
        self.limit.setToolTip("받는 파일 전체를 합친 속도. 다운로드 화면에서도 바로 바꿀 수 있어요.")
        form.addRow("속도 제한", self.limit)
        for box in (self.conns, self.files, self.limit):
            box.lineEdit().setTextMargins(10, 0, 0, 0)
            box.setMinimumWidth(150)
            form.labelForField(box).setMinimumHeight(box.sizeHint().height())      # 글자를 칸의 가운데 높이에
        lay.addLayout(form)
        self._auto_toggled(self.auto.isChecked())
        self.small = check(lay, "small_parallel", "작은 파일은 여러 개를 동시에 받기",
                           "32MB 이하 파일은 '동시에 받을 파일 수'와 따로 6~10개를 같이 받아요 (사진, 스틸, 시퀀스 등).\n"
                           "구글이 요청이 많다고 막으면 자동으로 줄이고 기다렸다가 다시 늘려요.")
        self.md5 = check(lay, "verify_md5", "다 받으면 파일 손상 검사 (구글 로그인 필요)",
                         "드라이브의 검사값(MD5)과 비교해요. 로그인 없는 공개 링크는 구글이 검사값을 주지 않아서 크기만 확인해요.")
        self.quota = check(lay, "quota_copy_fallback", "구글 제한에 걸리면 내 드라이브 임시 사본으로 받기",
                           "사본은 다 받거나 취소하면 자동으로 지워요")
        self.resume = check(lay, "resume_on_start", "앱을 켜면 받던 파일 이어받기",
                            f"앱이나 {'맥이' if MAC else 'PC가'} 꺼질 때 받고 있던 파일을 다음에 켰을 때 자동으로 이어받아요. 직접 멈춘 파일은 그대로 둬요.")
        self.cleanup = check(lay, "cleanup_on_exit", "종료할 때 받다 만 파일을 지울지 묻기", "끄면 항상 남겨서 다음에 이어받아요")

        lay = card(left, "zip 파일")
        self.unzip = check(lay, "unzip", "다 받으면 압축 풀기",
                           "zip 옆에 풀어요. 한글 파일 이름과 Windows 탐색기로 압축한 큰 파일도 풀어요.\n"
                           "암호가 걸렸거나 손상된 zip 은 그대로 둬요.")
        self.unzip_del = check(lay, "unzip_delete", "다 풀고 확인되면 zip 파일 삭제",
                               "푼 파일을 디스크에서 다시 읽어 zip 안의 것과 같은지 확인한 뒤에만 지워요.\n"
                               "하나라도 다르거나 못 풀면 zip 을 남겨요.")
        self.unzip.toggled.connect(self.unzip_del.setEnabled)
        self.unzip_del.setEnabled(self.unzip.isChecked())
        left.addStretch(1)

        # ---- 오른쪽: 모양, 앱, 구글 연결, NAS
        lay = card(right, "포인트 색")
        row = QHBoxLayout()
        self.swatches = Swatches(style.accent)
        self.swatches.picked.connect(self._pick_accent)
        row.addWidget(self.swatches)
        row.addSpacing(8)
        self.accent_lbl = QLabel(style.ACCENTS[style.accent][0])
        self.accent_lbl.setObjectName("muted")
        row.addWidget(self.accent_lbl)
        row.addStretch(1)
        lay.addLayout(row)

        lay = card(right, "앱")
        self.awake = check(lay, "keep_awake", f"받는 동안 {'맥이 잠들지 않게 하기' if MAC else 'PC 절전 막기'}", "화면은 꺼져도 돼요")
        self.notify = check(lay, "notify_done", "다 받으면 알림" if MAC else "다 받으면 Windows 알림")
        self.updates = check(lay, "check_updates", "새 버전 자동으로 확인하고 미리 받아두기", "설치는 직접 누를 때만 해요")
        self.in_tray = check(lay, "watch_in_tray", f"링크 감시 중이면 창을 닫아도 {'메뉴 막대' if MAC else '트레이'}에서 계속")

        lay = card(right, "구글 연결")
        row = QHBoxLayout()
        self.client_lbl = QLabel()
        self.client_lbl.setObjectName("muted")
        row.addWidget(self.client_lbl, 1)
        b = QPushButton("client_secret.json 불러오기")
        b.clicked.connect(self._import_client)
        row.addWidget(b)
        lay.addLayout(row)
        self._refresh_client()
        self.key = QLineEdit(settings.api_key)
        self.key.setPlaceholderText("API 키 (선택)")
        self.key.setToolTip("로그인 없이 공개 링크 목록을 API로 읽을 때 써요")
        lay.addSpacing(4)
        lay.addWidget(self.key)

        lay = card(right, "NAS 저장")
        self.stage_dir = settings.stage_dir
        self.stage = Switch(f"NAS에 저장할 때 {MY_PC}에 먼저 받고 옮기기")
        self.stage.setToolTip("네트워크 드라이브에 바로 받으면 느리거나 중간에 끊기는 경우에 써요.\n"
                              f"{MY_PC}의 임시 폴더에 다 받은 뒤 NAS로 옮겨요. 임시 폴더가 있는 드라이브에 받는 파일만큼 빈 공간이 필요해요.")
        self.stage.setChecked(bool(settings.stage_network and settings.stage_dir))
        self.stage.toggled.connect(self._stage_toggled)
        lay.addWidget(self.stage)
        row = QHBoxLayout()
        self.stage_lbl = ElideLabel("")
        self.stage_lbl.setObjectName("muted")
        row.addWidget(self.stage_lbl, 1)
        self.stage_btn = QPushButton("임시 폴더 선택")
        self.stage_btn.clicked.connect(self._pick_stage)
        row.addWidget(self.stage_btn)
        lay.addLayout(row)
        self._show_stage()
        right.addStretch(1)

        btns = QHBoxLayout()
        ver = QLabel(f"Drivepull {APP_VERSION}")
        ver.setObjectName("hint")
        btns.addSpacing(6)
        btns.addWidget(ver)
        logs = QPushButton("로그 폴더 열기")
        logs.setObjectName("ghost")
        logs.setToolTip("문제가 생겼을 때 원인을 찾는 기록(drivepull.log)이 있는 폴더")
        logs.clicked.connect(self._open_logs)
        btns.addWidget(logs)
        btns.addStretch(1)
        c = QPushButton("취소")
        c.clicked.connect(self.reject)
        ok = QPushButton("저장")
        ok.setObjectName("primary")
        ok.setDefault(True)
        ok.clicked.connect(self._save)
        btns.addWidget(c)
        btns.addWidget(ok)
        root.addLayout(btns)
        self.setMinimumWidth(900)

    def _pick_accent(self, key: str):
        """고르는 즉시 열려 있는 화면에 입혀서 보여준다."""
        from PySide6.QtWidgets import QApplication
        self.accent = key
        self.accent_lbl.setText(style.ACCENTS[key][0])
        style.apply(QApplication.instance(), key)

    def reject(self):
        if style.accent != self.s.accent:       # 취소: 미리 입혀 본 색을 되돌림
            from PySide6.QtWidgets import QApplication
            style.apply(QApplication.instance(), self.s.accent)
        super().reject()

    def _show_stage(self):
        self.stage_lbl.setText(self.stage_dir or "임시 폴더를 고르지 않았어요")

    def _pick_stage(self) -> bool:
        d = QFileDialog.getExistingDirectory(self, f"임시 폴더 선택 ({MY_PC}의 빠른 드라이브)", self.stage_dir)
        if not d:
            return False
        d = os.path.normpath(d)
        if is_network_path(d):
            QMessageBox.warning(self, "임시 폴더", f"임시 폴더는 NAS가 아닌 {MY_PC}의 드라이브에서 골라 주세요.")
            return False
        self.stage_dir = d
        self._show_stage()
        return True

    def _stage_toggled(self, on: bool):
        if on and not self.stage_dir and not self._pick_stage():
            self.stage.setChecked(False)       # 폴더를 고르지 않으면 켜지 않음

    def _open_logs(self):
        p = str(log_path())
        reveal(p if os.path.exists(p) else os.path.dirname(p))

    def _auto_toggled(self, on: bool):
        self.conns_lbl.setText("파일당 최대 연결 수" if on else "파일당 연결 수")
        self.conns.setToolTip("자동 조절이 이 값을 넘지 않아요" if on else "항상 이 개수로 나눠 받아요")

    def _refresh_client(self):
        cfg = load_client_config()
        if cfg:
            cid = cfg.get("installed", {}).get("client_id", "")
            self.client_lbl.setText(f"OAuth 클라이언트: {cid[:18]}…" if cid else "OAuth 클라이언트 설정됨")
        else:
            self.client_lbl.setText("OAuth 클라이언트 없음")
        self.client_lbl.setToolTip("구글 로그인에 필요해요. Google Cloud 에서 만든 데스크톱 앱 클라이언트 JSON 을 불러오세요.")

    def _import_client(self):
        p, _ = QFileDialog.getOpenFileName(self, "OAuth 클라이언트 JSON", "", "JSON (*.json)")
        if not p:
            return
        try:
            import_client_secret(p)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "불러오기 실패", str(e))
            return
        self._refresh_client()

    def _save(self):
        self.s.connections_per_file = self.conns.value()
        self.s.auto_connections = self.auto.isChecked()
        self.s.cleanup_on_exit = self.cleanup.isChecked()
        self.s.resume_on_start = self.resume.isChecked()
        self.s.speed_limit_mb = self.limit.value()
        self.s.stage_dir = self.stage_dir
        self.s.stage_network = self.stage.isChecked() and bool(self.stage_dir)
        self.s.keep_awake = self.awake.isChecked()
        self.s.notify_done = self.notify.isChecked()
        self.s.check_updates = self.updates.isChecked()
        self.s.watch_in_tray = self.in_tray.isChecked()
        self.s.concurrent_files = self.files.value()
        self.s.verify_md5 = self.md5.isChecked()
        self.s.accent = self.accent
        self.s.small_parallel = self.small.isChecked()
        self.s.unzip = self.unzip.isChecked()
        self.s.unzip_delete = self.unzip_del.isChecked()
        self.s.quota_copy_fallback = self.quota.isChecked()
        self.s.api_key = self.key.text().strip()
        self.s.save()
        self.accept()
