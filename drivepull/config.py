"""앱 경로, 설정 저장/불러오기."""
from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .store import save_json

APP_NAME = "DRIVEPULL"
APP_VERSION = "0.18.0"
MAC = sys.platform == "darwin"
MY_PC = "내 맥" if MAC else "내 PC"


def app_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


SETTINGS_PATH = app_dir() / "settings.json"
QUEUE_PATH = app_dir() / "queue.json"
TOKEN_PATH = app_dir() / "token.bin"            # 로그인 정보 (Windows 는 계정으로 암호화, 맥은 이 계정만 읽을 수 있는 파일)
LEGACY_TOKEN_PATH = app_dir() / "token.json"    # 0.11 까지 쓰던 평문 파일: 읽은 뒤 암호화하고 지움
CLIENT_SECRET_PATH = app_dir() / "client_secret.json"
HISTORY_PATH = app_dir() / "history.json"
COPIES_PATH = app_dir() / "drive_copies.json"
WATCH_PATH = app_dir() / "watch.json"


@dataclass
class Settings:
    connections_per_file: int = 16   # 자동 조절이 켜져 있으면 최대값
    auto_connections: bool = True
    concurrent_files: int = 3
    verify_md5: bool = True
    quota_copy_fallback: bool = True
    keep_folder_structure: bool = True
    cleanup_on_exit: bool = True     # 종료 시 받다 만 파일 정리
    folder_underscore: bool = True   # 저장할 때 폴더 이름의 띄어쓰기를 _ 로
    keep_awake: bool = True          # 다운로드 중 PC 절전 방지
    notify_done: bool = True         # 다운로드 끝나면 Windows·맥 알림
    check_updates: bool = True       # 새 버전 자동 확인·미리 받기
    watch_minutes: int = 10          # 링크 감시 확인 간격(분)
    watch_in_tray: bool = False      # 감시 중이면 창을 닫아도 트레이에서 계속
    resume_on_start: bool = True     # 앱을 켜면 받던 파일을 이어받기
    speed_limit_mb: int = 0          # 전체 속도 제한 (초당 MB, 0 = 제한 없음)
    stage_network: bool = False      # NAS(네트워크 드라이브)에 저장할 때 내 PC 임시 폴더에 먼저 받고 옮기기
    stage_dir: str = ""              # 그 임시 폴더
    small_parallel: bool = True      # 작은 파일(32MB 이하)은 여러 개를 동시에 받기 (구글이 제한하면 자동으로 줄임)
    nas_confirm: bool = True         # NAS 에 바로 받을 때 NAS 에 적힌 걸 확인한 곳까지만 진행 상태로 기록 (설정 화면에는 없음)
    unzip: bool = True               # 다 받은 zip 은 압축 풀기
    unzip_delete: bool = True        # 다 풀고 푼 파일을 확인한 뒤 zip 파일 삭제
    accent: str = "blue"             # 포인트 색: blue | violet | mint | orange | silver
    sort_key: str = "name"           # name | size | type | modified
    sort_desc: bool = False
    api_key: str = ""
    last_save_dir: str = ""          # 폴더 선택 창이 처음 여는 위치 (자동으로 고르지는 않음)
    window_geometry: str = ""
    extra: dict = field(default_factory=dict)

    _lock = threading.Lock()

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        names = {f.name for f in fields(cls)}
        for k, v in data.items() if isinstance(data, dict) else ():
            if k not in names:
                continue
            old = getattr(s, k)
            # 종류가 다른 값은 버리고 기본값을 씀 (파일이 상해도 앱은 켜지게)
            if isinstance(old, bool) or isinstance(v, bool):
                ok = isinstance(old, bool) and isinstance(v, bool)
            elif isinstance(old, int):
                ok = isinstance(v, (int, float))
                v = int(v) if ok and v == v and abs(v) < 1e9 else old
            else:
                ok = isinstance(v, type(old))
            if ok:
                setattr(s, k, v)
        for k, kind in (("recent_links", list), ("recent_dirs", list)):
            if not isinstance(s.extra.get(k, kind()), kind):
                s.extra.pop(k)
        if not s.extra.get("v2"):
            # 0.2 이하 기본값(8)은 자동 조절 최대값으로 쓰기엔 낮아서 16으로 올린다
            if s.connections_per_file == 8:
                s.connections_per_file = 16
            s.extra["v2"] = True
        if not s.last_save_dir:
            s.last_save_dir = str(Path.home() / "Downloads")
        s.connections_per_file = max(1, min(32, int(s.connections_per_file)))
        s.concurrent_files = max(1, min(10, int(s.concurrent_files)))
        s.speed_limit_mb = max(0, min(2000, int(s.speed_limit_mb)))
        return s

    def save(self) -> None:
        """저장하지 못해도 예외를 내지 않는다 (창을 닫는 도중에 멈추면 앱이 꺼지지도 켜지지도 않게 됨)."""
        with self._lock:
            save_json(SETTINGS_PATH, lambda: {k: v for k, v in asdict(self).items() if not k.startswith("_")},
                      indent=2)
