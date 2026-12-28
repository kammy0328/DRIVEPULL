"""DRIVEPULL 실행 진입점."""
from __future__ import annotations

import logging
import os
import platform
import sys
import threading

from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from . import updater
from .config import APP_NAME, APP_VERSION, MAC, Settings, app_dir
from .log import log
from .log import setup as log_setup
from .service import Service
from .single import SingleInstance
from .ui.main_window import MainWindow
from .ui import style


def resource(name: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    return os.path.join(base, "assets", name)


class _AuthLoaded(QObject):
    done = Signal()


def selftest_player(path: str) -> int:
    """빌드된 exe 에 영상 디코더(FFmpeg 플러그인)가 들어갔는지 CI에서 확인. 성공 0."""
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
    app = QApplication(sys.argv)
    p = QMediaPlayer()
    sink = QVideoSink()
    p.setVideoSink(sink)
    frames = [0]
    sink.videoFrameChanged.connect(lambda f: frames.__setitem__(0, frames[0] + 1))
    p.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
    p.play()
    result = [3]

    def check():
        if frames[0] > 5 and p.duration() > 0:
            result[0] = 0
            app.quit()

    t = QTimer()
    t.timeout.connect(check)
    t.start(200)
    QTimer.singleShot(15000, app.quit)
    app.exec()
    try:
        with open(os.path.abspath(path) + ".selftest.txt", "w", encoding="utf-8") as f:
            f.write(f"frames={frames[0]} duration={p.duration()} result={result[0]}\n")
    except OSError:
        pass
    return result[0]


def selftest_unzip(folder: str) -> int:
    """CI: 빌드된 exe 가 zip 을 풀 수 있는지. Windows 탐색기 방식(Deflate64)과 한글 이름(CP949)까지. 성공 0."""
    import struct
    import zlib

    from . import unzip
    result = 6
    note = ""
    try:
        import inflate64
        os.makedirs(folder, exist_ok=True)
        files = {"촬영본_최종.mov".encode("cp949"): os.urandom(200_000) + b"A" * 800_000, b"memo.txt": b"hello" * 50}
        body, central = b"", []
        for name, data in files.items():
            d = inflate64.Deflater()
            comp = d.deflate(data) + d.flush()
            crc = zlib.crc32(data)
            central.append(struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, 0, 9, 0, 0x21, crc, len(comp),
                                       len(data), len(name), 0, 0, 0, 0, 0, len(body)) + name)
            body += struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, 9, 0, 0x21, crc, len(comp), len(data),
                                len(name), 0) + name + comp
        cd = b"".join(central)
        zpath = os.path.join(folder, "셀프테스트.zip")
        with open(zpath, "wb") as f:
            f.write(body + cd + struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 2, 2, len(cd), len(body), 0))
        res = unzip.extract(zpath, check=True)
        got = {n: open(os.path.join(res.path, n), "rb").read() for n in os.listdir(res.path)}
        want = {"촬영본_최종.mov": files["촬영본_최종.mov".encode("cp949")], "memo.txt": files[b"memo.txt"]}
        result = 0 if got == want and res.checked and res.names_ok else 7
        note = f"path={res.path} files={sorted(got)}"
    except Exception as e:  # noqa: BLE001
        note = repr(e)
    try:
        with open(os.path.join(folder, "selftest.txt"), "w", encoding="utf-8") as f:
            f.write(f"result={result} {note}\n")
    except OSError:
        pass
    return result


def selftest_ui(folder: str) -> int:
    """CI: 빌드된 exe 에 글꼴이 들어갔는지, 창이 실제로 그려지는지. 창 그림을 folder/window.png 로 남긴다. 성공 0."""
    import time

    from PySide6.QtGui import QFontInfo
    result, note = 9, ""
    try:
        os.makedirs(folder, exist_ok=True)
        app = QApplication(sys.argv)
        app.setStyle("Fusion")
        settings = Settings()                 # 저장된 설정은 읽지도 쓰지도 않음
        settings.check_updates = False
        settings.save = lambda: None
        style.apply(app, settings.accent, folder)
        family = QFontInfo(app.font()).family()
        missing = [n for n in style.FONT_FILES if not os.path.exists(os.path.join(style.assets_dir(), "fonts", n))]
        svc = Service(settings)
        svc.manager.hold = True               # 남아 있던 대기열을 받기 시작하지 않게
        win = MainWindow(svc, settings)
        win.resize(1240, 800)
        win.show()
        dark_title(win)
        for _ in range(20):
            app.processEvents()
            time.sleep(0.05)
        shot = win.grab()
        saved = shot.save(os.path.join(folder, "window.png"))
        note = (f"font={family} missing={missing} window={shot.width()}x{shot.height()} "
                f"scale={win.devicePixelRatioF()} platform={app.platformName()}")
        result = 0 if family == "Pretendard" and not missing and saved else 8
        win._dl_timer.stop()
        win.hide()
        if win.tray is not None:
            win.tray.hide()
        win.loader.shutdown()
        svc.shutdown()
    except Exception as e:  # noqa: BLE001
        note += " " + repr(e)
    try:
        with open(os.path.join(folder, "selftest.txt"), "w", encoding="utf-8") as f:
            f.write(f"result={result} {note}\n")
    except OSError:
        pass
    return result


def selftest_taskbar() -> int:
    """CI: 실제 Windows 창에서 작업 표시줄 진행률 호출이 되는지."""
    from PySide6.QtWidgets import QWidget

    from .ui.taskbar import Taskbar
    app = QApplication(sys.argv)
    w = QWidget()
    w.show()
    app.processEvents()
    tb = Taskbar()
    ok = tb.ok and tb.set(w, 0.5, "normal") and tb.set(w, 0.5, "paused") and tb.set(w, 0.0, "none")
    return 0 if ok else 5


def selftest_mac() -> int:
    """CI: 맥 기능(드라이브 구분, 절전 방지, 독 진행률, 제목줄, 종료 신호)이 빌드된 앱에서 실제로 되는지. 성공 0."""
    import subprocess

    from PySide6.QtWidgets import QWidget

    from . import mac
    from .disk import is_network_path, volume_missing
    from .engine import disk_is_hdd
    from .ui.msgbox import QMessageBox
    from .ui.taskbar import Taskbar
    out = {}

    def check(name, fn):
        try:
            out[name] = fn()
        except Exception as e:  # noqa: BLE001
            out[name] = f"오류 {e!r}"
    app = App(sys.argv)
    w = QWidget()
    w.show()
    app.processEvents()
    check("mounts", lambda: len(mac.mounts()) > 0 and mac.mount_of(os.path.expanduser("~"))[2] is True)
    check("home_is_local", lambda: not is_network_path(os.path.expanduser("~/x")))
    check("missing_volume", lambda: volume_missing("/Volumes/no_such_disk/a.mov") and not volume_missing("/Users/a"))
    check("disk", lambda: disk_is_hdd(os.path.expanduser("~")) is not None or "모름")
    check("awake", lambda: mac.keep_awake(True) and "Drivepull" in subprocess.run(
        ["/usr/bin/pmset", "-g", "assertions"], capture_output=True, text=True).stdout)
    check("awake_off", lambda: mac.keep_awake(False) and "Drivepull" not in subprocess.run(
        ["/usr/bin/pmset", "-g", "assertions"], capture_output=True, text=True).stdout)
    check("dock", lambda: Taskbar().set(w, 0.42, "normal") and Taskbar().set(w, 0, "none"))
    check("title_bar", lambda: mac.title_bar(int(w.winId()), (10, 10, 10)))
    check("not_logout", lambda: mac.session_ending() is False)
    check("motion", lambda: isinstance(mac.reduce_motion(), bool))
    check("browser", lambda: isinstance(mac.default_browser(), str))
    check("bundle", lambda: mac.bundle().endswith("Drivepull.app") and mac.can_replace(mac.bundle()))
    check("app_message_box", lambda: QMessageBox.__name__ == "_AppBox")

    def https():
        import requests
        return requests.get("https://www.google.com/generate_204", timeout=30).status_code == 204

    def login_parts():
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        return bool(Credentials and InstalledAppFlow)
    check("https", https)                       # 앱 안에 인증서 목록이 들어갔는지
    check("login_parts", login_parts)
    bad = [k for k, v in out.items() if v is not True and not (k == "disk" and v == "모름")]
    print(f"result={'실패 ' + str(bad) if bad else 0} {out} arch={mac.arch()} browser={mac.default_browser()!r}", flush=True)
    return 10 if bad else 0


def dark_title(win) -> None:
    """창 제목줄을 바탕과 같은 색으로."""
    style.title_bar(win)


class App(QApplication):
    """맥의 ⌘Q·로그아웃은 창 닫기가 아니라 앱에 직접 온다. 창에 넘겨서 받던 파일을 정리하고 끝나게 한다."""
    window = None

    def event(self, e):
        if MAC and e.type() == QEvent.Quit and self.window is not None:
            e.ignore()
            self.window.quit_requested()
            return True
        return super().event(e)


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest-player":
        return selftest_player(sys.argv[2])
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest-unzip":
        return selftest_unzip(sys.argv[2])
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest-update":
        return 0 if updater.apply(os.path.abspath(sys.argv[2])) else 4   # CI: 실제 교체·재실행 확인
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("diap.drivepull")
        except Exception:  # noqa: BLE001
            pass
    if len(sys.argv) >= 2 and sys.argv[1] == "--selftest-taskbar":
        return selftest_taskbar()
    if len(sys.argv) >= 2 and sys.argv[1] == "--selftest-mac":
        return selftest_mac()
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest-ui":
        return selftest_ui(sys.argv[2])
    log_setup()
    log.info("시작: Drivepull %s (%s, %s)", APP_VERSION, platform.platform(),
             "소스" if not updater.is_frozen() else "맥 앱" if MAC
             else "설치판" if updater.is_installed() else "단일 실행 파일")
    app = App(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    try:
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark)     # 안내 창의 제목줄도 어둡게
    except AttributeError:
        pass
    app.setQuitOnLastWindowClosed(False)   # 트레이로 숨긴 동안 안내 창을 닫아도 꺼지지 않게 (종료는 창이 직접)
    icon = resource("icon.ico")
    if os.path.exists(icon) and not MAC:        # 맥은 앱에 든 아이콘을 그대로 (바꾸면 독 아이콘이 다른 앱보다 커짐)
        app.setWindowIcon(QIcon(icon))

    updater.cleanup_old()
    single = SingleInstance()
    if not single.acquire():
        return 0          # 이미 켜져 있음: 그 창을 앞으로 가져오고 끝

    settings = Settings.load()
    style.apply(app, settings.accent, app_dir())      # 글꼴, 포인트 색, 스타일시트
    svc = Service(settings)
    svc.manager.hold = True      # 저장된 로그인을 확인한 뒤에 받기 시작 (비공개 파일을 공개 링크 방식으로 받으려다 실패하지 않게)
    win = MainWindow(svc, settings)
    if settings.window_geometry:
        try:
            win.restoreGeometry(QByteArray.fromHex(settings.window_geometry.encode()))
        except Exception:  # noqa: BLE001
            pass
    single.activated.connect(win.bring_front)
    app.window = win
    win.show()
    if MAC:
        app.applicationStateChanged.connect(win.app_state_changed)
    dark_title(win)

    # 저장된 로그인 토큰은 백그라운드에서 확인 (오프라인이어도 창이 바로 뜨게)
    sig = _AuthLoaded()
    sig.done.connect(win.auth_ready)

    def boot():
        try:
            svc.auth.load()
        finally:
            sig.done.emit()
        svc.watcher.start()
        svc.sweep_copies()

    threading.Thread(target=boot, daemon=True, name="boot").start()
    code = app.exec()
    svc.finish()
    log.info("종료")
    single.release()
    if win.update_path:            # "업데이트하고 다시 시작"을 누른 경우
        updater.apply(win.update_path)
    return code


def run() -> None:
    """앱을 실행하고, 끝나면 프로세스를 바로 끝낸다.
    그냥 돌아가면 파이썬이 뒤에서 응답을 기다리는 작업(썸네일, 파일 정보 읽기)이 끝날 때까지 1분 가까이 남아 있다.
    그동안 실행 파일이 잠겨 있어서 업데이트 설치가 실패할 수 있다. 저장할 것은 main() 안에서 모두 저장했다."""
    try:
        code = main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
    except BaseException:  # noqa: BLE001
        sys.excepthook(*sys.exc_info())
        code = 1
    for f in (logging.shutdown, *(s.flush for s in (sys.stdout, sys.stderr) if s is not None)):
        try:
            f()
        except Exception:  # noqa: BLE001
            pass
    os._exit(code or 0)


if __name__ == "__main__":
    run()
