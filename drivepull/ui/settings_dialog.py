from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QSpinBox, QVBoxLayout)

from ..auth import import_client_secret, load_client_config
from ..config import Settings


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.s = settings
        self.setWindowTitle("설정")
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(14)

        t = QLabel("다운로드")
        t.setObjectName("sectionTitle")
        lay.addWidget(t)
        form = QFormLayout()
        form.setSpacing(10)
        self.auto = QCheckBox("연결 수 자동 조절")
        self.auto.setChecked(settings.auto_connections)
        self.auto.toggled.connect(self._auto_toggled)
        form.addRow(self.auto)
        self.conns = QSpinBox()
        self.conns.setRange(1, 32)
        self.conns.setValue(settings.connections_per_file)
        self.conns_lbl = QLabel()
        form.addRow(self.conns_lbl, self.conns)
        self.files = QSpinBox()
        for box in (self.conns, self.files):
            box.lineEdit().setTextMargins(10, 0, 0, 0)
        self.files.setRange(1, 10)
        self.files.setValue(settings.concurrent_files)
        form.addRow("동시에 받을 파일 수", self.files)
        lay.addLayout(form)
        self._auto_toggled(self.auto.isChecked())

        def check(attr: str, text: str, tip: str = "") -> QCheckBox:
            c = QCheckBox(text)
            c.setChecked(getattr(settings, attr))
            c.setToolTip(tip)
            lay.addWidget(c)
            return c

        self.md5 = check("verify_md5", "다 받으면 파일 손상 검사", "구글 로그인 상태에서 MD5로 비교")
        self.quota = check("quota_copy_fallback", "구글 제한에 걸리면 내 드라이브 임시 사본으로 받기",
                           "사본은 다 받거나 취소하면 자동으로 지움")
        self.cleanup = check("cleanup_on_exit", "종료할 때 받다 만 파일을 지울지 묻기", "끄면 항상 남겨서 다음에 이어받음")

        t1 = QLabel("앱")
        t1.setObjectName("sectionTitle")
        lay.addSpacing(6)
        lay.addWidget(t1)
        self.awake = check("keep_awake", "받는 동안 PC 절전 막기", "화면은 꺼져도 됨")
        self.notify = check("notify_done", "다 받으면 Windows 알림")
        self.updates = check("check_updates", "새 버전 자동으로 확인하고 미리 받아두기", "설치는 직접 누를 때만")
        self.in_tray = check("watch_in_tray", "링크 감시 중이면 창을 닫아도 트레이에서 계속")

        t2 = QLabel("구글 연결")
        t2.setObjectName("sectionTitle")
        lay.addSpacing(6)
        lay.addWidget(t2)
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
        self.key.setPlaceholderText("API 키 (선택). 로그인 없이 공개 링크 목록을 API로 읽을 때 사용")
        lay.addWidget(self.key)

        btns = QHBoxLayout()
        btns.addStretch(1)
        c = QPushButton("취소")
        c.clicked.connect(self.reject)
        ok = QPushButton("저장")
        ok.setObjectName("primary")
        ok.clicked.connect(self._save)
        btns.addWidget(c)
        btns.addWidget(ok)
        lay.addSpacing(6)
        lay.addLayout(btns)

    def _auto_toggled(self, on: bool):
        self.conns_lbl.setText("파일당 최대 연결 수" if on else "파일당 연결 수")
        self.conns.setToolTip("자동 조절이 이 값을 넘지 않음" if on else "항상 이 개수로 나눠 받음")

    def _refresh_client(self):
        cfg = load_client_config()
        if cfg:
            cid = cfg.get("installed", {}).get("client_id", "")
            self.client_lbl.setText(f"OAuth 클라이언트: {cid[:18]}…" if cid else "OAuth 클라이언트 설정됨")
        else:
            self.client_lbl.setText("OAuth 클라이언트 없음 (로그인하려면 필요)")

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
        self.s.keep_awake = self.awake.isChecked()
        self.s.notify_done = self.notify.isChecked()
        self.s.check_updates = self.updates.isChecked()
        self.s.watch_in_tray = self.in_tray.isChecked()
        self.s.concurrent_files = self.files.value()
        self.s.verify_md5 = self.md5.isChecked()
        self.s.quota_copy_fallback = self.quota.isChecked()
        self.s.api_key = self.key.text().strip()
        self.s.save()
        self.accept()
