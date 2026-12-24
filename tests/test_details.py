"""로그인 없는 공개 링크에서도 수정일·업로드 시각·해상도·길이를 채우는지."""
from datetime import date
from pathlib import Path

import pytest

from drivepull import drive as D
from drivepull import media
from drivepull.engine import TransientError

MOV = Path(__file__).parent / "data" / "prores4444_moov_end.mov"


@pytest.mark.parametrize("text,want", [
    ("Nov 3", "2026-11-03"), ("Dec 30", "2025-12-30"), ("11/3/25", "2025-11-03"),
    ("Nov 3, 2024", "2024-11-03"), ("3:45 PM", "2026-12-24"), ("", ""), ("어제", ""), ("Feb 31", ""),
])
def test_page_date(text, want):
    today = date(2026, 12, 24) if text != "Dec 30" else date(2026, 1, 5)
    assert D.page_date(text, today) == want


def test_folder_page_has_dates_even_when_missing():
    row = ('<div class="flip-entry" id="entry-{0}" tabindex="0"><a href="https://drive.google.com/file/d/{0}/view">'
           '<div class="flip-entry-title">{1}</div></a></div>')
    page = (row.format("a" * 12, "x.mov") + '<div class="flip-entry-last-modified"><div>Nov 3</div></div></div>'
            + row.format("b" * 12, "y.mov"))
    assert [(m[2], m[3]) for m in D._ENTRY.findall(page)] == [("x.mov", "Nov 3"), ("y.mov", "")]


def moov_last() -> bytes:
    """큰 ProRes 파일처럼 영상 정보(moov)가 맨 끝에 있는 배치."""
    b = MOV.read_bytes()
    part = {k: b[o:o + n] for k, o, _, n in media._boxes(b)}
    return part[b"ftyp"] + part[b"wide"] + part[b"mdat"] + part[b"moov"]


def test_moov_at_start():
    b = MOV.read_bytes()
    assert media.media_info("a.mov", b[:4096], len(b), None) == (160, 90, 2000)      # 추가로 읽지 않음


def test_moov_at_end_and_truncated():
    b = moov_last()
    reads = []

    def fetch(a, e):
        reads.append(a)
        return b[a:e + 1]
    assert media.media_info("a.mov", b[:4096], len(b), fetch) == (160, 90, 2000) and len(reads) == 1
    assert media.media_info("a.mov", b[:4096], len(b), lambda a, e: b"") == (0, 0, 0)
    assert media.media_info("a.mov", b"garbage" * 99, 693, fetch) == (0, 0, 0)


class Resp:
    status_code = 206

    def __init__(self, data, size):
        self.data = data
        self.headers = {"Content-Range": f"bytes 0-0/{size}", "Last-Modified": "Fri, 13 Nov 2026 06:48:43 GMT"}

    def iter_content(self, n):
        yield self.data

    def close(self):
        pass


def test_probe_details_and_throttle():
    b = moov_last()
    calls = []

    class Src:
        def __init__(self, it):
            self.it = it

        def open(self, sess, a, e):
            calls.append((self.it.id, a, e))
            if a and self.it.id == "slow":
                raise TransientError("429", throttle=True)
            return Resp(b[a:e + 1], len(b))
    ok = D.DriveItem(id="ok", name="a.mov", mode="public")
    slow = D.DriveItem(id="slow", name="b.mov", mode="public")
    got = []
    D.probe_details([ok], Src, got.append)
    assert (ok.size, ok.uploaded, ok.width, ok.duration_ms) == (len(b), "2026-11-13T06:48:43Z", 160, 2000)
    D.probe_details([slow], Src, got.append)
    assert slow.size == len(b) and slow.uploaded and got == [ok, slow]      # 제한에 걸려도 용량과 날짜는 표시
    assert not D.needs_details(ok)
