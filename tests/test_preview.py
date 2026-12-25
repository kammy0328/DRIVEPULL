"""막힌 파일 미리보기 창: 브라우저 찾기."""
import sys

import pytest

import drivepull.ui.preview as P


@pytest.mark.parametrize("cmd,want", [
    (r'"C:\Program Files\Google\Chrome\Application\chrome.exe" --single-argument %1',
     r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe --single-argument %1",
     r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ("", ""),
])
def test_exe_from_command(cmd, want):
    assert P.exe_from_command(cmd) == want


def test_find_browser_prefers_default_chromium(monkeypatch):
    reg = {("HKCU", "ProgId"): "WhaleHTML", ("HKCR", "WhaleHTML"): r'"C:\Naver\whale.exe" %1',
           ("HKLM", "chrome.exe"): r"C:\Chrome\chrome.exe"}

    def fake(root, path, name=""):
        for (r, k), v in reg.items():
            if r == root and (k == name or k in path):
                return v
        return ""
    monkeypatch.setattr(P.sys, "platform", "win32")
    monkeypatch.setattr(P, "_reg", fake)
    monkeypatch.setattr(P.os.path, "exists", lambda p: True)
    assert P.find_browser() == r"C:\Naver\whale.exe"                 # 기본 브라우저가 크로미움 계열이면 그것
    reg[("HKCU", "ProgId")], reg[("HKCR", "FirefoxURL")] = "FirefoxURL", r'"C:\Firefox\firefox.exe" -osint -url "%1"'
    assert P.find_browser() == r"C:\Chrome\chrome.exe"               # 파이어폭스는 앱 모드가 없어서 크롬으로
    del reg[("HKLM", "chrome.exe")]
    assert P.find_browser() == ""                                    # 없으면 기본 브라우저 탭으로 (부르는 쪽)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 전용")
def test_real_windows_has_an_app_mode_browser():
    import os
    exe = P.find_browser()
    assert exe and os.path.exists(exe) and os.path.basename(exe).lower() in P.APP_MODE
