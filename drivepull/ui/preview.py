"""다운로드가 막힌 파일: 구글 드라이브의 미리보기 화면을 주소창·탭 없는 전용 창으로 연다.

Chrome, Edge 같은 크로미움 계열 브라우저의 앱 모드(--app)를 쓴다. 그 브라우저에 로그인돼 있으면 비공개 파일도 열린다.
맞는 브라우저가 없으면 False 를 돌려주고, 부르는 쪽이 기본 브라우저의 새 탭으로 연다.
"""
from __future__ import annotations

import ntpath
import os
import shlex
import subprocess
import sys

MAC_APPS = ("Google Chrome", "Microsoft Edge", "Whale", "Naver Whale", "Brave Browser", "Vivaldi")
APP_MODE = ("chrome.exe", "msedge.exe", "whale.exe", "brave.exe", "vivaldi.exe")     # --app 을 지원하는 브라우저


def _reg(root: str, path: str, name: str = "") -> str:
    """레지스트리 값. root: "HKCU" | "HKLM" | "HKCR". 없으면 ""."""
    try:
        import winreg
        hive = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE,
                "HKCR": winreg.HKEY_CLASSES_ROOT}[root]
        with winreg.OpenKey(hive, path) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except (OSError, ImportError, KeyError):
        return ""


def exe_from_command(cmd: str) -> str:
    """'"C:\\...\\chrome.exe" --single-argument %1' 같은 실행 명령에서 exe 경로만."""
    cmd = os.path.expandvars(cmd.strip())
    if not cmd:
        return ""
    if cmd.startswith('"'):
        return cmd[1:].split('"', 1)[0]
    low = cmd.lower()
    i = low.find(".exe")
    if i >= 0:
        return cmd[:i + 4]
    try:
        return shlex.split(cmd, posix=False)[0]
    except (ValueError, IndexError):
        return ""


def default_browser() -> str:
    prog = _reg("HKCU", r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice", "ProgId")
    return exe_from_command(_reg("HKCR", prog + r"\shell\open\command")) if prog else ""


def find_mac_browser(folders=("/Applications", "~/Applications")) -> str:
    from .. import mac
    try:
        d = mac.default_browser()
    except Exception:  # noqa: BLE001
        d = ""
    if d and os.path.splitext(os.path.basename(d.rstrip("/")))[0] in MAC_APPS:
        return d
    for name in MAC_APPS:
        for f in folders:
            p = os.path.join(os.path.expanduser(f), name + ".app")
            if os.path.isdir(p):
                return p
    return ""


def find_browser() -> str:
    """앱 모드로 열 브라우저. 기본 브라우저가 크로미움 계열이면 그것(로그인이 돼 있을 가능성이 가장 높음)."""
    if sys.platform == "darwin":
        return find_mac_browser()
    if sys.platform != "win32":
        return ""
    d = default_browser()
    if d and ntpath.basename(d).lower() in APP_MODE and os.path.exists(d):
        return d
    for name in APP_MODE:
        for root in ("HKCU", "HKLM"):
            p = _reg(root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}")
            if p and os.path.exists(p):
                return p
    return ""


def web_url(fid: str, rk: str = "", page: str = "preview") -> str:
    return f"https://drive.google.com/file/d/{fid}/{page}" + (f"?resourcekey={rk}" if rk else "")


def open_preview(fid: str, rk: str = "", size: tuple[int, int] = (1280, 760)) -> bool:
    exe = find_browser()
    if not exe:
        return False
    if exe.endswith(".app"):
        exe_args = ["/usr/bin/open", "-na", exe, "--args"]
    else:
        exe_args = [exe]
    try:
        subprocess.Popen([*exe_args, f"--app={web_url(fid, rk)}", f"--window-size={size[0]},{size[1]}"], close_fds=True)
        return True
    except OSError:
        return False


def show_blocked(fid: str, rk: str = "") -> bool:
    """전용 창으로 열었으면 True, 기본 브라우저의 새 탭으로 열었으면 False."""
    if open_preview(fid, rk):
        return True
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    QDesktopServices.openUrl(QUrl(web_url(fid, rk, "view")))
    return False
