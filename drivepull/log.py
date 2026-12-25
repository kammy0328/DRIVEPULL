"""문제 추적용 로그: %APPDATA%\\DRIVEPULL\\drivepull.log (1MB 넘으면 새 파일, 이전 것 2개 보관).

파일 이름, 저장 경로, 오류 내용만 적는다. 로그인 토큰이나 쿠키는 적지 않는다.
"""
from __future__ import annotations

import logging
import logging.handlers
import sys
import threading

log = logging.getLogger("drivepull")
log.addHandler(logging.NullHandler())
log.setLevel(logging.INFO)
_ready = False


def log_path():
    from .config import app_dir
    return app_dir() / "drivepull.log"


def setup() -> None:
    """앱이 시작할 때 한 번. 처리되지 않은 오류도 로그에 남긴다."""
    global _ready
    if _ready:
        return
    _ready = True
    try:
        h = logging.handlers.RotatingFileHandler(log_path(), maxBytes=1 << 20, backupCount=2, encoding="utf-8")
    except OSError:
        return
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname).1s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)

    def hook(kind, value, tb):
        log.error("처리되지 않은 오류", exc_info=(kind, value, tb))
        sys.__excepthook__(kind, value, tb)

    def thread_hook(args):
        if args.exc_type is not SystemExit:
            log.error("스레드 오류 (%s)", getattr(args.thread, "name", "?"),
                      exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = hook
    threading.excepthook = thread_hook
