"""작은 JSON 저장소: 받은 파일 기록, 드라이브 임시 사본 목록."""
from __future__ import annotations

import json
import os
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Optional, Union, get_args, get_origin, get_type_hints

from .log import log


def load_json(path: Path, default):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def _fits(v, kind) -> bool:
    if get_origin(kind) is Union:
        return any(_fits(v, k) for k in get_args(kind))
    kind = get_origin(kind) or kind
    if isinstance(v, bool) or kind is bool:
        return isinstance(v, bool) and kind is bool
    if kind is float:
        return isinstance(v, (int, float)) and abs(v) < 1e15       # NaN, 무한대도 여기서 걸러짐
    if kind is int:
        return isinstance(v, int) and abs(v) < 1 << 62
    return isinstance(v, kind)


_hints = lru_cache(maxsize=None)(get_type_hints)


def typed(cls, d) -> dict:
    """저장된 값에서 cls(dataclass) 에 맞는 것만. 파일이 상해서 엉뚱한 값이 하나 들어 있으면
    그 줄을 그리다가 앱이 켜지지도 않는다. 빠진 값은 기본값을 쓰고, 꼭 필요한 값이 빠지면 만들 때 TypeError 가 난다."""
    kinds = _hints(cls)
    return {k: v for k, v in d.items() if k in kinds and _fits(v, kinds[k])} if isinstance(d, dict) else {}


def _flush(fd: int) -> None:
    from .engine import flush_file          # engine 이 이 파일을 불러와서 여기서는 쓸 때 불러옴
    flush_file(fd)


_file_locks: dict[str, threading.Lock] = {}
_file_locks_guard = threading.Lock()


def file_lock(path) -> threading.Lock:
    """파일마다 하나씩인 잠금."""
    key = os.path.normcase(os.path.abspath(str(path)))
    with _file_locks_guard:
        return _file_locks.setdefault(key, threading.Lock())


def save_json(path, data, indent: Optional[int] = None) -> bool:
    """임시 파일에 쓴 뒤 바꿔치기해서 저장한다. 같은 파일은 한 번에 한 스레드만 쓴다: 두 스레드가 같은 임시 파일에
    겹쳐 쓰면 내용이 섞여서 파일이 깨지고, 다음에 켤 때 목록이 통째로 사라진다.
    data 가 함수면 잠금을 잡은 뒤에 불러서, 나중에 쓰는 쪽이 그 순간의 최신 내용을 남긴다."""
    tmp = str(path) + ".tmp"
    with file_lock(path):
        try:
            if callable(data):
                data = data()
            # errors: 이모지가 중간에서 잘린 이름 하나 때문에 목록 전체가 저장되지 않는 일이 없게
            with open(tmp, "w", encoding="utf-8", errors="replace") as f:
                json.dump(data, f, ensure_ascii=False, indent=indent)
                f.flush()
                _flush(f.fileno())          # 내용이 디스크에 적히기 전에 이름만 바뀌면, 정전 때 빈 파일이 남는다
            for attempt in range(6):
                try:
                    os.replace(tmp, path)
                    return True
                except PermissionError:      # Windows: 백신 등이 파일을 잠깐 잡고 있음
                    time.sleep(0.03 * (attempt + 1))
        except OSError:
            pass
        log.warning("저장하지 못함: %s", os.path.basename(str(path)))
        return False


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
        self.data: dict[str, dict] = {k: v for k, v in load_json(path, {}).items() if self._good(v)}
        self.version = 0            # 바뀔 때마다 증가 (UI 갱신용)
        self._touched: set[str] = set()     # 지난번 take_changed() 뒤로 바뀐 파일 ID
        self._timer: Optional[threading.Timer] = None

    @staticmethod
    def _good(v) -> bool:
        return (isinstance(v, dict) and _fits(v.get("size"), Optional[int]) and _fits(v.get("at", 0), float)
                and all(isinstance(v.get(k, ""), str) for k in ("md5", "mod", "name", "path")))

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
        if not isinstance(rec, dict):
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
        def dump() -> dict:
            with self.lock:
                self._timer = None
                return dict(self.data)
        save_json(self.path, dump)          # 디스크에 쓰는 동안은 잠그지 않음 (화면이 기다리지 않게)


class CopyRegistry:
    """구글 제한 때 내 드라이브에 만든 임시 사본 목록. 지워진 게 확인될 때까지 남겨둔다."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.data: dict[str, dict] = {k: v for k, v in load_json(path, {}).items() if isinstance(v, dict)}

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
