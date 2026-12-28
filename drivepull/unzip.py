"""zip 압축 풀기: 풀고, 푼 파일이 zip 안의 것과 같은지 확인한다. zip 을 지우는 건 부른 쪽이 한다.

- 한글 파일 이름: Windows 탐색기나 예전 압축 프로그램이 만든 zip 은 이름이 CP949 로 들어 있어서 그대로 풀면 깨진다.
  UTF-8 인지, CP949 인지 보고 맞게 읽는다. 맥에서 만든 zip 의 풀어쓴 한글(NFD)은 합쳐서(NFC) 저장한다.
- Windows 탐색기가 2GB 넘는 파일을 압축할 때 쓰는 Deflate64 도 푼다 (파이썬 기본 기능에는 없음).
- 임시 폴더(<zip 이름>.drivepull_unzip)에 다 풀고 확인이 끝난 뒤에 제자리로 옮긴다. 중간에 멈추거나 실패하면 흔적을 남기지 않는다.
"""
from __future__ import annotations

import os
import shutil
import struct
import threading
import time
import zipfile
import zlib
from dataclasses import dataclass
from typing import Callable, Iterator, Optional

from .drive import safe_name
from .disk import is_network_path
from .engine import flush_file, fs_path, human_size, replace_file

TMP_SUFFIX = ".drivepull_unzip"
CHUNK = 4 << 20
DEFLATE64 = 9
SKIP_DIRS = ("__MACOSX",)               # 맥이 넣는 부가 정보 (풀 필요 없음)
SKIP_FILES = (".DS_Store",)


class UnzipError(Exception):
    """풀 수 없음. zip 파일은 그대로 둔다."""


class Stopped(Exception):
    """사용자가 멈춤."""


@dataclass
class Result:
    path: str           # 풀린 폴더 (zip 에 파일 하나만 있으면 그 파일)
    files: int
    size: int
    checked: bool       # 푼 파일을 디스크에서 다시 읽어 zip 과 같은지 확인했는지
    names_ok: bool = True   # 파일 이름을 제대로 읽었는지 (글자 방식을 알 수 없으면 False: 이름이 깨졌을 수 있음)
    whole: bool = True      # zip 안의 것을 빠짐없이 풀었는지 (zip 의 목록이 상해서 빠진 파일이 있을 수 있으면 False)


def is_zip(path: str) -> bool:
    return path.lower().endswith(".zip")


def _inflate64():
    try:
        import inflate64
        return inflate64
    except Exception:  # noqa: BLE001
        return None


def _raw_name(info: zipfile.ZipInfo) -> Optional[bytes]:
    """UTF-8 표시가 없는 이름의 원래 바이트. (표시가 있거나 파이썬이 이미 제대로 읽은 이름이면 None)"""
    if info.flag_bits & 0x800:
        return None
    try:
        return info.filename.encode("cp437")
    except UnicodeEncodeError:
        return None


def _guess_encoding(infos: list[zipfile.ZipInfo]) -> str:
    """UTF-8 표시가 없는 이름들이 실제로 어떤 글자 방식인지. 전부 맞게 읽히는 방식을 고른다."""
    raws = [r for r in (_raw_name(i) for i in infos) if r is not None and any(b > 127 for b in r)]
    if not raws:
        return "cp437"
    for enc in ("utf-8", "cp949"):
        try:
            for r in raws:
                r.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return "cp437"


def _parts(info: zipfile.ZipInfo, enc: str) -> list[str]:
    """zip 안의 경로 → 안전한 폴더·파일 이름들. 상위 폴더로 나가는 경로(..)나 절대 경로는 무시한다."""
    raw = _raw_name(info)
    name = info.filename
    if raw is not None and enc != "cp437":
        try:
            name = raw.decode(enc)
        except UnicodeDecodeError:
            pass
    out = []
    for part in name.replace("\\", "/").split("/"):
        part = part.strip()
        if part in ("", ".", ".."):
            continue
        out.append(safe_name(part))
    return out


def _folders(infos: list[zipfile.ZipInfo], enc: str) -> set[str]:
    """zip 안의 모든 폴더 경로 (소문자). 같은 이름의 파일이 있으면 파일 쪽에 번호를 붙이려고."""
    out: set[str] = set()
    for info in infos:
        parts = _parts(info, enc)
        for n in range(1, len(parts) + (1 if info.is_dir() else 0)):
            out.add("/".join(parts[:n]).lower())
    return out


def _read_member(zf: zipfile.ZipFile, path: str, info: zipfile.ZipInfo) -> Iterator[bytes]:
    """zip 안의 파일 하나를 조각조각 풀어서 내놓는다. 손상됐으면 UnzipError."""
    if info.compress_type != DEFLATE64:
        try:
            with zf.open(info) as src:
                while True:
                    b = src.read(CHUNK)      # 끝까지 읽으면 zipfile 이 CRC 를 확인한다
                    if not b:
                        return
                    yield b
        except NotImplementedError as e:
            raise UnzipError(f"이 앱에서 풀 수 없는 압축 방식: {e}")
        except Exception as e:  # noqa: BLE001  압축 방식마다 손상됐을 때 내는 오류가 다름 (zlib, lzma, bz2, 이름 글자...)
            if isinstance(e, OSError) and e.errno:
                raise               # 디스크·NAS 를 읽지 못함
            raise UnzipError(f"zip 안의 파일이 손상됨: {info.filename} ({e})")
    else:
        lib = _inflate64()
        if lib is None:
            raise UnzipError("이 앱에서 풀 수 없는 압축 방식 (Deflate64)")
        crc = 0
        got = 0
        with open(fs_path(path), "rb") as f:
            f.seek(info.header_offset)
            head = f.read(30)
            if len(head) != 30 or head[:4] != b"PK\x03\x04":
                raise UnzipError(f"zip 안의 파일이 손상됨: {info.filename}")
            n, m = struct.unpack("<HH", head[26:30])
            f.seek(n + m, 1)
            dec = lib.Inflater()
            left = info.compress_size
            try:
                while left > 0:
                    b = f.read(min(1 << 20, left))
                    if not b:
                        break
                    left -= len(b)
                    out = dec.inflate(b)
                    if out:
                        crc = zlib.crc32(out, crc)
                        got += len(out)
                        yield out
            except Exception as e:  # noqa: BLE001
                raise UnzipError(f"zip 안의 파일이 손상됨: {info.filename} ({e})")
        if got != info.file_size or crc != info.CRC:
            raise UnzipError(f"zip 안의 파일이 손상됨: {info.filename}")


def _listed(path: str) -> Optional[int]:
    """zip 끝부분에 적힌 "안에 든 항목 수". 알 수 없으면 None."""
    try:
        with open(fs_path(path), "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 65557))
            tail = f.read()
    except OSError:
        return None
    i = tail.rfind(b"PK\x05\x06")
    if i < 0 or len(tail) < i + 22:
        return None
    n = struct.unpack("<H", tail[i + 10:i + 12])[0]
    return None if n == 0xFFFF else n        # 65535 는 "다른 곳에 적음" (zip64)


def _unique(path: str) -> str:
    if not os.path.lexists(fs_path(path)):
        return path
    root, ext = os.path.splitext(path)
    i = 1
    while os.path.lexists(fs_path(f"{root} ({i}){ext}")):
        i += 1
    return f"{root} ({i}){ext}"


def _rmtree(path: str) -> None:
    for _ in range(3):      # Windows 는 방금 닫은 파일이 잠깐 잠겨 있을 수 있음
        shutil.rmtree(fs_path(path), ignore_errors=True)
        if not os.path.lexists(fs_path(path)):
            return
        time.sleep(0.2)


def extract(zip_path: str, stop: threading.Event | None = None,
            progress: Callable[[int, int], None] | None = None, check: bool = True) -> Result:
    """zip 을 그 옆에 푼다.

    check=True 면 다 푼 뒤 푼 파일을 디스크에서 다시 읽어서 zip 에 적힌 검사값(CRC)과 같은지 확인한다
    (zip 을 지워도 되는지 판단하는 용도). 푸는 도중의 손상 검사와 크기 확인은 항상 한다.
    progress(한 일, 전체): 바이트 단위. 확인까지 하면 전체는 푼 크기의 두 배.
    """
    stop = stop or threading.Event()
    parent = os.path.dirname(os.path.abspath(zip_path))
    stem = os.path.splitext(os.path.basename(zip_path))[0].rstrip(". ") or "zip"
    try:
        zf = zipfile.ZipFile(fs_path(zip_path))
    except OSError as e:
        raise UnzipError(f"zip 파일을 열 수 없음 ({e})")
    except Exception as e:  # noqa: BLE001  손상된 자리에 따라 여러 종류의 오류가 남
        raise UnzipError(f"zip 파일이 아니거나 손상됨 ({e})")
    tmp = os.path.join(parent, stem + TMP_SUFFIX)
    try:
        infos = zf.infolist()
        count = _listed(zip_path)
        complete = count is None or count == len(infos) % 65536    # 목록이 상하면 일부 파일이 아예 안 보일 수 있음
        enc = _guess_encoding(infos)
        folders = _folders(infos, enc)
        plan: list[tuple[zipfile.ZipInfo, list[str]]] = []
        dirs: list[list[str]] = []
        seen: set[str] = set()
        lib64 = None
        for info in infos:
            parts = _parts(info, enc)
            if not parts and not info.is_dir() and info.file_size:
                complete = False        # 이름이 없는 파일 (풀 수 없음)
            if not parts or (parts[0] in SKIP_DIRS and (len(parts) > 1 or info.is_dir())) or parts[-1] in SKIP_FILES:
                continue
            if info.is_dir():
                dirs.append(parts)
                continue
            if info.flag_bits & 0x1:
                raise UnzipError("암호가 걸린 zip")
            if info.compress_type == DEFLATE64:
                lib64 = lib64 or _inflate64()
                if lib64 is None:
                    raise UnzipError("이 앱에서 풀 수 없는 압축 방식 (Deflate64)")
            elif info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2,
                                            zipfile.ZIP_LZMA):
                raise UnzipError(f"이 앱에서 풀 수 없는 압축 방식 ({info.compress_type})")
            # 이름을 고치고 나서 겹치는 경우 (대소문자만 다른 이름 등) 번호를 붙임
            key = "/".join(parts).lower()
            if key in seen or key in folders:       # 같은 이름의 파일이나 폴더가 이미 있음
                root, ext = os.path.splitext(parts[-1])
                i = 1
                while (k := "/".join(parts[:-1] + [f"{root} ({i}){ext}"]).lower()) in seen or k in folders:
                    i += 1
                parts = parts[:-1] + [f"{root} ({i}){ext}"]
                key = "/".join(parts).lower()
            seen.add(key)
            plan.append((info, parts))
        if not plan:
            raise UnzipError("zip 안에 파일이 없음")
        total = sum(i.file_size for i, _ in plan)
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < total + (64 << 20):
            raise UnzipError(f"공간이 모자람 (필요 {human_size(total)}, 남음 {human_size(free)})")

        _rmtree(tmp)           # 지난번에 풀다 만 흔적
        remote = is_network_path(parent)
        done = 0
        whole = total * (2 if check else 1) or 1

        def tick(n: int) -> None:
            nonlocal done
            done += n
            if progress:
                progress(done, whole)

        try:
            os.makedirs(fs_path(tmp), exist_ok=True)
            for parts in dirs:
                os.makedirs(fs_path(os.path.join(tmp, *parts)), exist_ok=True)
            made = set()
            for info, parts in plan:
                if stop.is_set():
                    raise Stopped()
                folder = os.path.join(tmp, *parts[:-1])
                if folder not in made:
                    os.makedirs(fs_path(folder), exist_ok=True)
                    made.add(folder)
                out_path = os.path.join(folder, parts[-1])
                with open(fs_path(out_path), "wb") as out:
                    for b in _read_member(zf, zip_path, info):
                        if stop.is_set():
                            raise Stopped()
                        out.write(b)
                        tick(len(b))
                    if check:
                        out.flush()
                        flush_file(out.fileno(), remote)      # 확인하기 전에 저장 위치에 끝까지 적히게 함 (NAS 등)
                try:
                    stamp = time.mktime(info.date_time + (0, 0, -1))
                    os.utime(fs_path(out_path), (stamp, stamp))
                except (OSError, ValueError, OverflowError):
                    pass
            # 확인: 크기는 항상, check 면 디스크에서 다시 읽어서 zip 의 검사값과 비교
            for info, parts in plan:
                out_path = os.path.join(tmp, *parts)
                if os.path.getsize(fs_path(out_path)) != info.file_size:
                    raise UnzipError(f"푼 파일의 크기가 다름: {parts[-1]}")
                if not check:
                    continue
                crc = 0
                with open(fs_path(out_path), "rb") as f:
                    while True:
                        if stop.is_set():
                            raise Stopped()
                        b = f.read(CHUNK)
                        if not b:
                            break
                        crc = zlib.crc32(b, crc)
                        tick(len(b))
                if crc != info.CRC:
                    raise UnzipError(f"푼 파일이 zip 안의 것과 다름: {parts[-1]}")
            # 제자리로: 맨 위에 폴더나 파일이 하나뿐이면 그대로 zip 옆에, 여러 개면 zip 이름의 폴더에 담아서
            tops = {p[0] for _, p in plan} | {d[0] for d in dirs}
            if len(tops) == 1:
                top = next(iter(tops))
                final = _unique(os.path.join(parent, top))
                replace_file(os.path.join(tmp, top), final, os.rename)
                _rmtree(tmp)
            else:
                final = _unique(os.path.join(parent, stem))
                replace_file(tmp, final, os.rename)
        except BaseException as e:
            _rmtree(tmp)
            if isinstance(e, OSError):
                raise UnzipError(f"저장 위치에 쓸 수 없음 ({e})")
            raise
        odd = enc == "cp437" and any((r := _raw_name(i)) is not None and any(b > 127 for b in r) for i, _ in plan)
        return Result(final, len(plan), total, check, not odd, complete)
    finally:
        zf.close()

