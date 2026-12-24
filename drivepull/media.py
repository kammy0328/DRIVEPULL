"""영상·사진 파일의 앞부분만 읽어 해상도와 길이를 알아낸다 (MP4/MOV, PNG, JPEG)."""
from __future__ import annotations

import os
import struct
from typing import Callable, Optional

HEAD = 64 << 10          # 처음 읽는 크기
MORE = 256 << 10         # moov 가 뒤에 있을 때 추가로 읽는 크기
MOVIE = {"mov", "mp4", "m4v", "3gp"}
STILL = {"png", "jpg", "jpeg"}


def readable(name: str) -> bool:
    return os.path.splitext(name)[1].lstrip(".").lower() in MOVIE | STILL


def _boxes(b: bytes, off: int = 0, end: Optional[int] = None):
    """(종류, 시작, 머리 크기, 전체 크기). 잘린 데이터도 읽을 수 있는 데까지."""
    end = len(b) if end is None else min(end, len(b))
    while off + 8 <= end:
        n, kind = struct.unpack(">I4s", b[off:off + 8])
        head = 8
        if n == 1:
            if off + 16 > end:
                return
            n = struct.unpack(">Q", b[off + 8:off + 16])[0]
            head = 16
        if n < head:             # 0 = 파일 끝까지
            return
        yield kind, off, head, n
        off += n


def _moov(b: bytes, off: int, end: int) -> tuple[int, int, int]:
    w = h = ms = 0
    for kind, o, hd, n in _boxes(b, off, end):
        p = o + hd
        if kind == b"mvhd" and len(b) >= p + 32:
            if b[p] == 1:
                scale, dur = struct.unpack(">IQ", b[p + 20:p + 32])
            else:
                scale, dur = struct.unpack(">II", b[p + 12:p + 20])
            if scale and dur < 1 << 60 and dur != 0xFFFFFFFF:
                ms = round(dur * 1000 / scale)
        elif kind == b"trak" and not w:
            for k2, o2, hd2, n2 in _boxes(b, p, o + n):
                q = o2 + hd2
                m = q + (52 if len(b) > q and b[q] == 1 else 40)      # 회전 행렬 위치
                if k2 == b"tkhd" and len(b) >= m + 44:
                    tw, th = (x >> 16 for x in struct.unpack(">II", b[m + 36:m + 44]))
                    if tw and th:
                        a = struct.unpack(">i", b[m:m + 4])[0]
                        w, h = (th, tw) if a == 0 else (tw, th)       # 90도 돌려 찍은 세로 영상
    return w, h, ms


def _movie(head: bytes, size: int, fetch: Callable[[int, int], bytes]) -> tuple[int, int, int]:
    buf, base = head, 0
    for _ in range(3):
        nxt = None
        for kind, o, hd, n in _boxes(buf):
            if kind == b"moov":
                res = _moov(buf, o + hd, o + n)
                if (res[0] and res[2]) or o == 0 or o + n <= len(buf):
                    return res
                nxt = base + o               # 잘려서 다 못 읽음: 여기서부터 다시
                break
            nxt = base + o + n
        if nxt is None or nxt <= base or nxt + 8 > size:
            return 0, 0, 0
        buf, base = fetch(nxt, min(size, nxt + MORE) - 1), nxt
    return 0, 0, 0


def _still(b: bytes) -> tuple[int, int, int]:
    if b[:8] == b"\x89PNG\r\n\x1a\n" and len(b) >= 24:
        return (*struct.unpack(">II", b[16:24]), 0)
    if b[:2] == b"\xff\xd8":
        i = 2
        while i + 9 <= len(b) and b[i] == 0xFF:
            m = b[i + 1]
            if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", b[i + 5:i + 9])
                return w, h, 0
            i += 2 + struct.unpack(">H", b[i + 2:i + 4])[0]
    return 0, 0, 0


def media_info(name: str, head: bytes, size: int, fetch: Callable[[int, int], bytes]) -> tuple[int, int, int]:
    """(가로, 세로, 길이 ms). 모르면 0. fetch(시작, 끝)은 끝을 포함한 구간을 읽는다."""
    if os.path.splitext(name)[1].lstrip(".").lower() in STILL:
        return _still(head)
    return _movie(head, size, fetch)
