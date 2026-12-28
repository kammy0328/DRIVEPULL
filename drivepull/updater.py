"""앱 안에서 업데이트 (GitHub Releases).

새 버전을 뒤에서 미리 받아 SHA-256 을 확인해 두고, 사용자가 누르면 앱을 끄고 설치한 뒤 다시 켠다.
- 설치판: 설치 프로그램을 조용히 실행 (Program Files 라서 Windows 권한 확인 창이 한 번 뜸)
- 단일 exe: 실행 중인 파일 이름을 바꾸고 그 자리에 새 파일을 놓음
- 맥: dmg 안의 새 앱을 옆에 복사해 두고 앱 폴더를 통째로 바꿈 (mac.py)
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

import requests

from .config import APP_VERSION, app_dir
from .log import log

LATEST = "https://api.github.com/repos/kammy0328/DRIVEPULL/releases/latest"
SETUP, PORTABLE = "DRIVEPULL_Setup.exe", "DRIVEPULL.exe"
DMG = "DRIVEPULL_Mac_{}.dmg"          # AppleSilicon | Intel
OLD_SUFFIX = ".old"


def parse_version(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False)) and sys.platform in ("win32", "darwin")


def can_apply() -> bool:
    """앱 안에서 업데이트할 수 있는지. 맥은 앱이 있는 폴더에 쓸 수 있어야 함 (dmg 안에서 바로 켠 경우 등은 안 됨)."""
    if sys.platform == "darwin":
        from . import mac
        return is_frozen() and mac.can_replace(mac.bundle())
    return is_frozen()


def asset_name(installed: bool) -> str:
    if sys.platform == "darwin":
        from . import mac
        return DMG.format(mac.arch())
    return SETUP if installed else PORTABLE


def is_installed() -> bool:
    """설치 패키지로 설치한 앱인지 (설치 폴더에 제거 프로그램이 있음)."""
    return is_frozen() and sys.platform == "win32" \
        and os.path.exists(os.path.join(os.path.dirname(sys.executable), "unins000.exe"))


def pick(data: dict, current: str = APP_VERSION, installed: bool = False) -> Optional[dict]:
    tag = data.get("tag_name", "")
    if not tag or parse_version(tag) <= parse_version(current):
        return None
    assets = {a.get("name", ""): a for a in data.get("assets", [])}
    name = asset_name(installed)
    a = assets.get(name) or {}
    url = a.get("browser_download_url", "")
    page = data.get("html_url", "")
    if not url.startswith("https://github.com/"):
        url = ""
    if not page.startswith("https://github.com/"):
        page = ""
    if not url and not page:
        return None
    digest = a.get("digest") or ""
    return {"version": tag.lstrip("v"), "notes": (data.get("body") or "").strip(), "url": url, "page": page,
            "name": name, "size": a.get("size") or 0,
            "sha256": digest[7:].lower() if digest.startswith("sha256:") else ""}


def check() -> Optional[dict]:
    """새 버전이 있으면 정보, 없거나 확인할 수 없으면 None."""
    try:
        r = requests.get(LATEST, timeout=15, headers={"Accept": "application/vnd.github+json"})
        if r.status_code != 200:
            return None
        return pick(r.json(), installed=is_installed())
    except (requests.RequestException, ValueError):
        return None


def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def download(info: dict, folder: Path, progress: Callable[[float], None] = lambda v: None) -> Path:
    """새 버전 파일을 받아 검증한다. 검증값이 없거나 다르면 예외 (절대 실행하지 않음)."""
    if not info["url"] or not info["sha256"]:
        raise ValueError("검증 정보가 없는 버전")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{info['version']}_{info['name']}"
    if dest.exists() and sha256(dest) == info["sha256"]:
        return dest
    for old in folder.iterdir():          # 지난 업데이트 파일 정리
        try:
            old.unlink()
        except OSError:
            pass
    tmp = Path(str(dest) + ".part")
    with requests.get(info["url"], stream=True, timeout=(15, 60)) as r:
        r.raise_for_status()
        total = int(r.headers.get("Content-Length") or info["size"] or 0)
        got = 0
        with open(tmp, "wb") as f:
            for c in r.iter_content(1 << 18):
                f.write(c)
                got += len(c)
                if total:
                    progress(min(1.0, got / total))
    if sha256(tmp) != info["sha256"]:
        tmp.unlink(missing_ok=True)
        raise ValueError("받은 파일이 손상됨")
    os.replace(tmp, dest)
    return dest


class Updater:
    """확인 → 미리 받기 → 준비됨. 상태가 바뀌면 on_change 를 부른다 (다른 스레드에서)."""

    def __init__(self, on_change: Callable[[], None], folder: Optional[Path] = None):
        self.on_change = on_change
        self.folder = folder or app_dir() / "update"
        self.info: Optional[dict] = None
        self.state = "idle"            # idle | found(직접 받기) | downloading | ready
        self.progress = 0.0
        self.path: Optional[Path] = None
        self._busy = threading.Lock()

    def run(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _set(self, state: str) -> None:
        self.state = state
        self.on_change()

    def _run(self) -> None:
        if not self._busy.acquire(blocking=False):
            return
        try:
            info = check()
            if info is None or (self.state == "ready" and self.info and self.info["version"] == info["version"]):
                return
            self.info = info
            log.info("새 버전 %s 발견", info["version"])
            if not can_apply() or not info["sha256"] or not info["url"]:
                self._set("found")
                return
            self._set("downloading")

            def prog(v: float) -> None:
                if v - self.progress >= 0.01 or v >= 1:
                    self.progress = v
                    self.on_change()
            self.progress = 0.0
            try:
                self.path = download(info, self.folder, prog)
                self._set("ready")
            except (requests.RequestException, OSError, ValueError) as e:
                log.warning("새 버전을 미리 받지 못함: %s", e)
                self._set("found")       # 못 받으면 브라우저로 받게 안내, 6시간 뒤 다시 시도
        finally:
            self._busy.release()


# ---------------------------------------------------------------- 적용 (앱 창이 닫히고 잠금을 푼 뒤에 부름)
def _clean_env() -> dict:
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"    # 단일 exe 가 예전 임시 폴더를 물려받지 않게
    return env


def relaunch(exe: Optional[str] = None) -> None:
    subprocess.Popen([exe or sys.executable], env=_clean_env(), close_fds=True)


def apply(path: str, installed: Optional[bool] = None) -> bool:
    """새 버전을 적용하고 앱을 다시 켠다. 실패하거나 사용자가 권한 창에서 거절하면 지금 버전을 다시 켠다."""
    if sys.platform == "darwin":
        return _apply_mac(path)
    try:
        if is_installed() if installed is None else installed:
            import ctypes
            # /update=1: 설치가 끝나면 앱을 다시 켜라는 뜻 (installer/drivepull.iss)
            rc = ctypes.windll.shell32.ShellExecuteW(None, "open", str(path),
                                                     "/SILENT /SUPPRESSMSGBOXES /NORESTART /update=1", None, 1)
            if rc > 32:
                return True
            raise OSError(f"설치 프로그램을 시작하지 못함 ({rc})")
        swap(sys.executable, str(path))
        relaunch()
        return True
    except OSError as e:
        log.error("업데이트 적용 실패: %s", e)
        relaunch()
        return False


def _apply_mac(path: str) -> bool:
    from . import mac
    app = mac.bundle()
    try:
        mac.install(str(path), app)
        return True
    except OSError as e:
        log.error("업데이트 적용 실패: %s", e)
        return False
    finally:
        try:
            mac.launch(app)
        except OSError as e:
            log.error("앱을 다시 켜지 못함: %s", e)


def swap(exe: str, new: str) -> None:
    """실행 중인 exe 는 지울 수 없지만 이름은 바꿀 수 있다. 실패하면 원래대로 되돌린다."""
    import shutil
    staged = exe + ".new"
    old = exe + OLD_SUFFIX
    try:
        shutil.copyfile(new, staged)      # 다른 드라이브일 수 있어서 먼저 옆에 복사
        if os.path.exists(old):
            os.remove(old)
        os.rename(exe, old)
        try:
            os.rename(staged, exe)
        except OSError:
            os.rename(old, exe)
            raise
    except OSError:
        try:
            os.remove(staged)             # 디스크가 가득 차는 등 실패하면 만들다 만 사본을 남기지 않음
        except OSError:
            pass
        raise


def cleanup_old() -> None:
    """지난번 업데이트에서 이름만 바꿔둔 예전 exe 삭제 (방금 꺼진 앱이 놓을 때까지 잠깐 기다림)."""
    try:        # 이미 설치한 버전의 설치 파일(약 50MB)은 지움
        for f in (app_dir() / "update").iterdir():
            if parse_version(f.name.split("_", 1)[0]) <= parse_version(APP_VERSION):
                f.unlink()
    except (OSError, ValueError):
        pass
    if not is_frozen():
        return
    if sys.platform == "darwin":
        from . import mac
        app = mac.bundle()
        if app:
            threading.Thread(target=mac.cleanup, args=(app,), daemon=True).start()
        return
    old = sys.executable + OLD_SUFFIX

    def run():
        for _ in range(20):
            if not os.path.exists(old):
                return
            try:
                os.remove(old)
                return
            except OSError:
                threading.Event().wait(1.0)
    threading.Thread(target=run, daemon=True).start()
