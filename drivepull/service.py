"""엔진, 로그인, Drive API를 묶는 계층 (UI와 분리)."""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Iterable

from .auth import GoogleAuth
from .config import COPIES_PATH, HISTORY_PATH, QUEUE_PATH, WATCH_PATH, Settings
from .disk import is_network_path, shortage
from .drive import COPY_PREFIX, ApiSource, DriveAPI, DriveItem, PublicSource, cut_name, list_link
from .engine import UNFINISHED, DownloadError, DownloadManager, Listing, Task
from .log import log
from .store import CopyRegistry, History
from .watch import Watcher


NAS_NAME = 225       # NAS 의 이름 한도 255바이트에서 ".drivepull.json" 과 번호 " (12)" 자리를 뺀 것


def underscore(name: str) -> str:
    """폴더 이름 띄어쓰기를 _ 로 (연속 공백은 _ 하나, 앞뒤 공백 제거)."""
    return re.sub(r"\s+", "_", name.strip()) or name


class Service:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.auth = GoogleAuth()
        self.manager = DownloadManager(settings, self._source_for, QUEUE_PATH, self._quota_fallback)
        self.history = History(HISTORY_PATH)
        self.copies = CopyRegistry(COPIES_PATH)
        self._deleting: list[threading.Thread] = []
        self.manager._cleanup_hook = self._cleanup
        self.manager.anonymous = lambda: not self.api().usable
        self.manager._done_hook = self.history.record
        self.manager.known = self._known
        self.manager.load_queue()
        # 강제 종료 등으로 정리 못 하고 남은 완료 항목도 시작할 때 정리
        self.manager.clear_finished()
        self.watcher = Watcher(settings, WATCH_PATH, lambda lk: list_link(self.api(), lk),
                               self._watch_enqueue, self.history, self.manager)

    def api(self) -> DriveAPI:
        return DriveAPI(self.auth, self.settings.api_key)

    # ---- 소스 생성
    def _source_for(self, t: Task):
        s = t.source
        mode = s.get("mode", "api")
        if mode == "api" and not self.api().usable:
            # 로그아웃 상태면 공개 링크 방식으로 시도
            if s.get("export"):
                raise DownloadError("구글 문서 내보내기는 로그인이 필요합니다")
            return PublicSource(s["id"], s.get("rk", ""))
        if mode == "public" and self.api().usable and not s.get("export"):
            # 로그인했으면 더 안정적인 API 방식 사용
            self._fill_md5(t)
            return ApiSource(self.api(), s["id"], s.get("rk", ""))
        if mode == "public":
            return PublicSource(s["id"], s.get("rk", ""))
        if not s.get("export"):
            self._fill_md5(t)
        return ApiSource(self.api(), s["id"], s.get("rk", ""), s.get("export"))

    def _fill_md5(self, t: Task) -> None:
        """로그인 없이 불러온 목록에는 검사값이 없다. 지금은 로그인돼 있으면 받아 와서 다 받은 뒤 손상 검사를 한다."""
        if t.md5 or not t.dest or t.source.get("copied_from"):
            return
        try:
            meta = self.api().get(t.source["id"], t.source.get("rk", ""))
        except Exception:  # noqa: BLE001  못 받아도 다운로드는 그대로
            return
        if meta.get("md5Checksum") and (t.size is None or str(t.size) == str(meta.get("size", t.size))):
            t.md5 = meta["md5Checksum"]

    def _known(self, t: Task) -> bool:
        """저장 위치에 있는 파일이 이 앱으로 받은 바로 그 내용인지 (기록에 같은 파일·같은 검사값·같은 위치로 남아 있음)."""
        rec = self.history.get(t.source.get("copied_from") or t.source.get("id") or "")
        return bool(isinstance(rec, dict) and t.md5 and rec.get("md5") == t.md5.lower()
                    and os.path.normcase(rec.get("path") or "") == os.path.normcase(t.dest))

    def source_for_item(self, it: DriveItem):
        """미리보기 재생용 소스 (다운로드와 같은 규칙: 로그인했으면 API, 아니면 공개 링크)."""
        fake = Task(name=it.name, dest="", source={"mode": it.mode, "id": it.id, "rk": it.resource_key})
        return self._source_for(fake)

    # ---- 구글 제한 우회용 임시 사본
    def _quota_fallback(self, t: Task, err):
        """할당량 초과 파일을 내 드라이브에 사본으로 만든 뒤 사본을 받는다."""
        if not self.auth.logged_in or self.auth.expired:
            return None   # 로그인 안 됨 → 대기 후 자동 재시도
        api = self.api()
        orig = t.source["id"]
        try:
            meta = api.copy(orig, t.source.get("rk", ""), f"{COPY_PREFIX}{t.name}")
        except DownloadError as e:
            raise DownloadError(f"할당량 초과, 사본 생성도 실패: {e}")
        self.copies.add(meta["id"], t.name, self.auth.email)
        log.info("임시 사본 만듦: %s", t.name)
        t.source = {**t.source, "id": meta["id"], "rk": "", "mode": "api",
                    "copied_from": orig, "orig_rk": t.source.get("rk", ""), "orig_mode": t.source.get("mode", "api")}
        if meta.get("md5Checksum"):
            t.md5 = meta["md5Checksum"]
        return ApiSource(api, meta["id"])

    def _cleanup(self, t: Task) -> None:
        """작업이 끝나거나 취소·삭제되면 사본을 지운다. 삭제는 뒤에서 하고 여기서는 바로 돌아온다."""
        s = t.source
        if not s.get("copied_from"):
            return
        copy_id = s["id"]
        # 다시 받기를 누르면 원본부터 시도하도록 되돌림
        t.source = {k: v for k, v in s.items() if k not in ("copied_from", "orig_rk", "orig_mode")}
        t.source.update(id=s["copied_from"], rk=s.get("orig_rk", ""), mode=s.get("orig_mode", "api"))
        t.note = ""
        th = threading.Thread(target=self._delete_copy, args=(copy_id,), daemon=True)
        self._deleting.append(th)
        th.start()

    def _delete_copy(self, fid: str) -> bool:
        if self.auth.logged_in and self.api().delete(fid):
            self.copies.discard(fid)
            return True
        return False      # 목록에 남아 있어서 다음에 로그인할 때 다시 시도

    def sweep_copies(self) -> int:
        """로그인 직후: 지우지 못하고 남은 임시 사본 정리. 지금 받는 데 쓰는 사본은 건드리지 않는다."""
        if not self.auth.logged_in:
            return 0
        in_use = {t.source["id"] for t in self.manager.snapshot() if t.source.get("copied_from")}
        targets = set(self.copies.ids(self.auth.email))
        try:
            # 예전 버전이 기록 없이 남긴 사본. 다른 PC 에서 받는 중일 수 있어서 이틀 지난 것만
            limit = datetime.now(timezone.utc) - timedelta(days=2)
            for f in self.api().temp_copies():
                made = datetime.fromisoformat(f["createdTime"].replace("Z", "+00:00"))
                if made < limit:
                    targets.add(f["id"])
        except Exception:  # noqa: BLE001
            pass
        n = sum(self._delete_copy(fid) for fid in targets - in_use)
        if n:
            log.info("남아 있던 임시 사본 %d개 정리", n)
        return n

    # ---- 큐 추가
    def plan(self, selected: Iterable[tuple[DriveItem, str]], save_dir: str,
             keep: bool | None = None, use_underscore: bool | None = None) -> list[Task]:
        """selected: (파일 항목, 루트 기준 상대 폴더 경로). 아직 큐에 넣지는 않는다."""
        keep = self.settings.keep_folder_structure if keep is None else keep
        use_underscore = self.settings.folder_underscore if use_underscore is None else use_underscore
        tasks = []
        used: set[str] = set()
        files, folders = [], set()
        fit = (lambda x: cut_name(x, NAS_NAME)) if is_network_path(save_dir) else (lambda x: x)
        for it, rel_dir in selected:
            if it.is_folder or it.unsupported:
                continue
            parts = [fit(underscore(x) if use_underscore else x) for x in rel_dir.split(os.sep)] \
                if keep and rel_dir else []
            files.append((it, os.path.join(save_dir, *parts, fit(it.name))))
            for k in range(1, len(parts) + 1):
                folders.add(os.path.join(save_dir, *parts[:k]).lower())
        for it, dest in files:
            root_, ext = os.path.splitext(dest)
            n = 1
            # 같은 폴더에 같은 이름이 둘이거나 폴더와 이름이 같으면 번호를 붙임 (드라이브에서는 겹쳐도 되지만 PC 에서는 안 됨)
            while dest.lower() in used or dest.lower() in folders:
                dest = f"{root_} ({n}){ext}"
                n += 1
            used.add(dest.lower())
            src = {"mode": it.mode, "id": it.id, "rk": it.resource_key, "export": it.export_mime}
            if it.export_mime:
                src["mod"] = it.modified
            if self.history.state(it) == "changed":
                src["force"] = True           # 크기가 같아도 내용이 바뀐 파일은 건너뛰지 않음
            tasks.append(Task(name=it.name, dest=os.path.normpath(dest), size=it.size, md5=it.md5, source=src,
                              stage=self.stage_for(dest)))
        return tasks

    def stage_for(self, dest: str) -> str:
        """NAS 에 저장하는 파일을 먼저 받아 둘 내 PC 폴더. 설정이 꺼져 있거나 NAS 가 아니면 ""."""
        s = self.settings
        if not (s.stage_network and s.stage_dir) or not is_network_path(dest) or is_network_path(s.stage_dir):
            return ""
        return os.path.normpath(s.stage_dir)

    def shortage(self, tasks: list[Task]):
        pending = [t for t in self.manager.snapshot() if t.status in UNFINISHED]
        listed = Listing(t.part_path for t in list(tasks) + pending)
        started = lambda t: listed.size(t.part_path) is not None  # noqa: E731  받다 만 파일이 있는지
        short = shortage(tasks, pending, started)
        if short and any(t.stage for t in tasks):
            # 임시 폴더만 모자란 경우는 엔진이 그 파일을 저장 위치에 바로 받으므로 막지 않는다
            direct = [Task(name=t.name, dest=t.dest, source=t.source, size=t.size) for t in tasks]
            return shortage(direct, pending, started)
        return short

    def start(self, tasks: list[Task]) -> int:
        n = self.manager.add(tasks)
        for t in tasks:
            if t.status == "skipped":         # 이미 디스크에 있는 파일도 받은 것으로 기록
                self.history.record(t)
        return n

    def _watch_enqueue(self, selected, save_dir, keep, use_underscore) -> int:
        return self.start(self.plan(selected, save_dir, keep, use_underscore))

    def shutdown(self) -> None:
        self.watcher.stop()
        self.manager.shutdown()

    def finish(self, timeout: float = 4.0) -> None:
        """앱이 끝나기 직전: 사본 삭제를 잠깐 기다리고 기록 저장. 못 지운 사본은 다음 실행 때 정리."""
        end = time.monotonic() + timeout
        for th in self._deleting:
            th.join(max(0.0, end - time.monotonic()))
        self.history.save()
