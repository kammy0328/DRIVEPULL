"""링크 감시: 등록한 드라이브 폴더를 주기적으로 확인해서 새로 올라온 파일만 받는다."""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .drive import DriveItem, DriveLink, probe_public_sizes, walk_with_paths
from .engine import UNFINISHED
from .log import log
from .store import item_signature, load_json, same_file, save_json, typed

BLOCKED_RETRY = 6 * 3600     # 다운로드가 막힌 파일은 6시간마다만 다시 확인


@dataclass
class Watch:
    name: str
    links: list                      # [[kind, id, resource_key], ...]
    save_dir: str
    keep: bool = True                # 폴더 구조 유지
    underscore: bool = True
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    known: dict = field(default_factory=dict)     # 파일 ID → 마지막으로 본 상태
    blocked: dict = field(default_factory=dict)   # 파일 ID → 다시 확인할 시각
    paused: bool = False
    last_check: float = 0.0
    last_error: str = ""
    last_new: int = 0
    total_new: int = 0

    @property
    def url(self) -> str:
        out = []
        for kind, fid, rk in self.links:
            u = f"https://drive.google.com/{'file/d' if kind == 'file' else 'drive/folders'}/{fid}"
            out.append(u + (f"?resourcekey={rk}" if rk else ""))
        return "  ".join(out)


class Watcher:
    def __init__(self, settings, path: Path, lister: Callable[[DriveLink], DriveItem],
                 enqueue: Callable, history, manager):
        self.settings = settings
        self.path = path
        self.lister = lister
        self.enqueue = enqueue            # (selected, save_dir, keep, underscore) -> 추가한 개수
        self.history = history
        self.manager = manager
        self.on_new: Callable[[Watch, list], None] = lambda w, names: None
        self.lock = threading.RLock()
        self.watches: list[Watch] = []
        for d in load_json(path, []):
            try:
                w = Watch(**typed(Watch, d))
                w.links = [[str(x or "") for x in lk] for lk in w.links if isinstance(lk, list) and len(lk) == 3]
                w.known = {k: v for k, v in w.known.items() if isinstance(v, dict)}
                w.blocked = {k: v for k, v in w.blocked.items() if isinstance(v, (int, float))}
                if w.links and w.save_dir:
                    self.watches.append(w)
            except TypeError:
                continue
        self._skipped = ""                # 이번 확인에서 읽지 못한 폴더 안내
        self.checking: set[str] = set()
        self._now: set[str] = set()       # "지금 확인" 요청
        self._wake = threading.Event()
        self._quit = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._quit.set()
        self._wake.set()
        self.save()

    def save(self) -> None:
        def dump() -> list:
            with self.lock:
                return [asdict(w) for w in self.watches]
        save_json(self.path, dump)          # 디스크에 쓰는 동안은 잠그지 않음 (화면이 기다리지 않게)

    # ---- 목록
    def snapshot(self) -> list[Watch]:
        with self.lock:
            return list(self.watches)

    def active(self) -> int:
        return sum(1 for w in self.snapshot() if not w.paused)

    def get(self, uid: str) -> Optional[Watch]:
        return next((w for w in self.snapshot() if w.uid == uid), None)

    def find(self, links: list[DriveLink]) -> Optional[Watch]:
        ids = {lk.id for lk in links}
        return next((w for w in self.snapshot() if {x[1] for x in w.links} == ids), None)

    def add(self, name: str, links: list[DriveLink], save_dir: str, keep: bool, underscore: bool,
            root: DriveItem, include_existing: bool) -> Watch:
        w = Watch(name=name, links=[[lk.kind, lk.id, lk.resource_key] for lk in links],
                  save_dir=save_dir, keep=keep, underscore=underscore)
        if not include_existing:
            # 지금 있는 파일은 이미 본 것으로 처리 → 앞으로 올라오는 것만 받음
            w.known = {it.id: item_signature(it) for it in root.walk_files() if not it.unsupported}
            w.last_check = time.time()
        with self.lock:
            self.watches.append(w)
            if include_existing:
                self._now.add(w.uid)
        self.save()
        self._wake.set()
        return w

    def remove(self, uid: str) -> None:
        with self.lock:
            self.watches = [w for w in self.watches if w.uid != uid]
        self.save()

    def set_paused(self, uid: str, on: bool) -> None:
        w = self.get(uid)
        if w:
            w.paused = on
            self.save()
            self._wake.set()

    def check_now(self, uids=None) -> None:
        with self.lock:
            self._now.update(uids if uids is not None else [w.uid for w in self.watches if not w.paused])
        self._wake.set()

    # ---- 확인
    def _loop(self) -> None:
        while not self._quit.is_set():
            every = max(1, int(getattr(self.settings, "watch_minutes", 10))) * 60
            for w in self.snapshot():
                if self._quit.is_set():
                    return
                with self.lock:
                    asked = w.uid in self._now
                    self._now.discard(w.uid)
                # PC 시계가 뒤로 바뀌어서 지난 확인이 '미래'가 되어도 확인은 계속함
                if asked or (not w.paused and not 0 <= time.time() - w.last_check < every):
                    self.check(w)
            self._wake.wait(5)
            self._wake.clear()

    def check(self, w: Watch) -> int:
        self.checking.add(w.uid)
        try:
            new = self._find_new(w)
            if self.get(w.uid) is None:
                return 0                     # 확인하는 사이에 삭제됨
            if new:
                self.enqueue(new, w.save_dir, w.keep, w.underscore)
                with self.lock:
                    w.known.update({it.id: item_signature(it) for it, _ in new})
            w.last_new = len(new)
            w.total_new += len(new)
            w.last_error = self._skipped
            if new:
                log.info("감시 %s: 새 파일 %d개", w.name, len(new))
                self.on_new(w, [it.name for it, _ in new])
            return len(new)
        except Exception as e:  # noqa: BLE001  연결 끊김 등: 다음 주기에 다시
            if (str(e) or e.__class__.__name__) != w.last_error:
                log.warning("감시 %s 확인 실패: %s", w.name, e)
            w.last_error = str(e) or e.__class__.__name__
            return 0
        finally:
            w.last_check = time.time()
            self.checking.discard(w.uid)
            self.save()

    def _find_new(self, w: Watch) -> list:
        queued = set()
        for t in self.manager.snapshot():
            if t.status in UNFINISHED:
                queued.add(t.source.get("copied_from") or t.source.get("id"))
        found, now = [], time.time()
        seen: dict[str, dict] = {}        # 한꺼번에 반영 (화면 쪽에서 저장하는 도중에 바뀌면 저장이 실패함)
        bad: list[DriveItem] = []
        for kind, fid, rk in w.links:
            root = self.lister(DriveLink(kind, fid, rk))
            bad += root.failed_folders()
            for it, rel in walk_with_paths(root):
                if it.unsupported or it.id in queued:
                    continue
                sig = item_signature(it)
                old = w.known.get(it.id)
                if old is not None and same_file(old, sig):
                    seen[it.id] = {k: sig.get(k) or old.get(k) for k in ("md5", "size", "mod")}
                    continue
                if self.history.state(it) == "received":
                    seen[it.id] = sig
                    continue
                if w.blocked.get(it.id, 0) > now:
                    continue
                found.append((it, rel))
        with self.lock:
            w.known.update(seen)
        self._skipped = f"하위 폴더 {len(bad)}개를 읽지 못함 ({bad[0].name})" if bad else ""
        # 로그인 없는 목록에는 크기와 막힘 여부가 없어서 새 파일만 따로 확인
        public = [it for it, _ in found if it.mode == "public" and it.size is None]
        if public:
            probe_public_sizes(public, lambda it: None)
        out = []
        for it, rel in found:
            with self.lock:
                if it.blocked:
                    w.blocked[it.id] = now + BLOCKED_RETRY
                    continue
                w.blocked.pop(it.id, None)
            out.append((it, rel))
        return out
