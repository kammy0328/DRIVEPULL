"""새 버전 확인 (GitHub Releases). 알려주기만 하고 앱을 직접 바꾸지는 않는다."""
from __future__ import annotations

import os
import re
import sys
from typing import Optional

import requests

from .config import APP_VERSION

LATEST = "https://api.github.com/repos/kammy0328/DRIVEPULL/releases/latest"


def parse_version(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def is_installed() -> bool:
    """설치 패키지로 설치한 앱인지 (설치 폴더에 제거 프로그램이 있음)."""
    return bool(getattr(sys, "frozen", False)) and \
        os.path.exists(os.path.join(os.path.dirname(sys.executable), "unins000.exe"))


def pick(data: dict, current: str = APP_VERSION, installed: bool = False) -> Optional[dict]:
    tag = data.get("tag_name", "")
    if not tag or parse_version(tag) <= parse_version(current):
        return None
    assets = {a.get("name", ""): a.get("browser_download_url", "") for a in data.get("assets", [])}
    order = ("DRIVEPULL_Setup.exe", "DRIVEPULL.exe") if installed else ("DRIVEPULL.exe", "DRIVEPULL_Setup.exe")
    url = next((assets[n] for n in order if assets.get(n)), data.get("html_url", ""))
    if not url.startswith("https://github.com/"):
        return None
    return {"version": tag.lstrip("v"), "notes": (data.get("body") or "").strip(), "url": url}


def check() -> Optional[dict]:
    """새 버전이 있으면 정보, 없거나 확인할 수 없으면 None."""
    try:
        r = requests.get(LATEST, timeout=15, headers={"Accept": "application/vnd.github+json"})
        if r.status_code != 200:
            return None
        return pick(r.json(), installed=is_installed())
    except (requests.RequestException, ValueError):
        return None
