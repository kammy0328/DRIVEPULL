"""작은 JSON 저장소: 받은 파일 기록, 드라이브 임시 사본 목록."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Optional


def load_json(path: Path, default):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def save_json(path: Path, data) -> None:
    tmp = Path(str(path) + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def signature(md5: Optional[str], size: Optional[int], modified: str = "") -> dict:
    return {"md5": (md5 or "").lower(), "size": size, "mod": modified or ""}


def same_file(a: dict, b: dict) -> bool:
    """같은 드라이브 파일의 두 시점이 같은 내용인지. 비교할 정보가 없으면 같다고 본다."""
    if a.get("md5") and b.get("md5"):
        return a["md5"] == b["md5"]
    if a.get("size") is not None and b.get("size") is not None:
        return a["size"] == b["size"]
    if a.get("mod") and b.get("mod") and a.get("size") is None and b.get("size") is None:
        return a["mod"] == b["mod"]      # 구글 문서: 크기·MD5 가 없어서 수정 시각으로 비교
    return True


def item_signature(it) -> dict:
    return signature(it.md5, it.size, it.modified if it.export_mime else "")


class History:
    """받은 파일 기록. 드라이브 파일 ID 기준이라 파일을 옮기거나 이름을 바꿔도 알아본다."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.data: dict[str, dict] = load_json(path, {})
        self.version = 0            # 바뀔 때마다 증가 (UI 갱신용)
        self._touched: set[str] = set()     # 지난번 take_changed() 뒤로 바뀐 파일 ID
        self._timer: Optional[threading.Timer] = None

    def record(self, t) -> None:
        fid = t.source.get("copied_from") or t.source.get("id")
        if not fid:
            return
        with self.lock:
            self.data[fid] = {**signature(t.md5, None if t.source.get("export") else t.size,
                                          t.source.get("mod", "")),
                              "name": t.name, "at": int(time.time()),
                              # zip 을 풀고 지웠으면 풀린 폴더를 기억 (기록에서 폴더를 열 수 있게)
                              "path": t.unzipped if getattr(t, "zip_removed", False) and t.unzipped else t.dest}
            self.version += 1
            self._touched.add(fid)
            if self._timer is None:     # 작은 파일이 많아도 2초에 한 번만 저장
                self._timer = threading.Timer(2.0, self.save)
                self._timer.daemon = True
                self._timer.start()

    def state(self, it) -> str:
        """"" = 안 받음, "received" = 받음, "changed" = 받은 뒤 드라이브에서 내용이 바뀜."""
        with self.lock:
            rec = self.data.get(it.id)
        if rec is None:
            return ""
        return "received" if same_file(rec, item_signature(it)) else "changed"

    def get(self, fid: str) -> Optional[dict]:
        with self.lock:
            return self.data.get(fid)

    def take_changed(self) -> set[str]:
        """지난번에 물어본 뒤로 기록이 바뀐 파일 ID. (화면이 바뀐 파일만 다시 그리게)"""
        with self.lock:
            got, self._touched = self._touched, set()
            return got

    def items(self) -> list[tuple[str, dict]]:
        with self.lock:
            return [(k, v) for k, v in self.data.items() if isinstance(v, dict)]

    def forget(self, fids) -> None:
        with self.lock:
            for f in fids:
                self.data.pop(f, None)
                self._touched.add(f)
            self.version += 1
        self.save()

    def save(self) -> None:
        with self.lock:
            self._timer = None
            save_json(self.path, self.data)


class CopyRegistry:
    """구글 제한 때 내 드라이브에 만든 임시 사본 목록. 지워진 게 확인될 때까지 남겨둔다."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.data: dict[str, dict] = load_json(path, {})

    def add(self, fid: str, name: str, account: str) -> None:
        with self.lock:
            self.data[fid] = {"name": name, "account": account, "at": int(time.time())}
            save_json(self.path, self.data)

    def discard(self, fid: str) -> None:
        with self.lock:
            if self.data.pop(fid, None) is not None:
                save_json(self.path, self.data)

    def ids(self, account: str) -> list[str]:
        with self.lock:
            return [k for k, v in self.data.items() if not v.get("account") or v["account"] == account]
