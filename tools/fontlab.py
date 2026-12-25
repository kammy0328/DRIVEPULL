"""글꼴 비교: 실제 Windows 글자 그리기(DirectWrite)로 글꼴·힌팅·배율 조합을 그려서 한 장으로 모은다. (실험용)"""
import os
import subprocess
import sys

SETS = {
    "malgun": ([], "Malgun Gothic"),
    "pret_ttf": (["static/alternative/Pretendard-Regular.ttf", "static/alternative/Pretendard-Medium.ttf",
                  "static/alternative/Pretendard-SemiBold.ttf", "static/alternative/Pretendard-Bold.ttf"], "Pretendard"),
    "pret_otf": (["static/Pretendard-Regular.otf", "static/Pretendard-Medium.otf",
                  "static/Pretendard-SemiBold.otf", "static/Pretendard-Bold.otf"], "Pretendard"),
    "pret_var": (["variable/PretendardVariable.ttf"], "Pretendard Variable"),
}
CONFIGS = [("malgun", "default", ""), ("pret_ttf", "default", ""), ("pret_ttf", "none", ""), ("pret_ttf", "vertical", ""),
           ("pret_otf", "default", ""), ("pret_otf", "none", ""), ("pret_otf", "none", "gray"),
           ("pret_var", "none", ""), ("pret_ttf", "none", "gray"), ("malgun", "none", "")]
SCALES = ["1", "1.25", "1.5", "2"]
W, H = 560, 292


def render(root, key, hint, aa, out):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QPainter
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication(sys.argv[:1])
    files, family = SETS[key]
    loaded = []
    for f in files:
        i = QFontDatabase.addApplicationFont(os.path.join(root, f))
        loaded += QFontDatabase.applicationFontFamilies(i) if i >= 0 else ["FAILED"]
    pref = {"default": QFont.PreferDefaultHinting, "none": QFont.PreferNoHinting,
            "vertical": QFont.PreferVerticalHinting, "full": QFont.PreferFullHinting}[hint]

    def font(px, weight):
        f = QFont(family)
        f.setPixelSize(px)
        f.setWeight(QFont.Weight(weight))
        f.setHintingPreference(pref)
        if aa == "gray":
            f.setStyleStrategy(QFont.StyleStrategy(QFont.PreferAntialias | QFont.NoSubpixelAntialias))
        return f

    lines = [
        (24, 600, "#f5f5f7", "드라이브 링크를 붙여넣으세요"),
        (17, 600, "#f5f5f7", "1113_전곡_스탭 전달용"),
        (14, 500, "#f5f5f7", "A001_C002_1106.mov   퍼포먼스_최종 확인본.mov"),
        (14, 400, "#f5f5f7", "다운로드 중 · 16연결 · 저장 위치가 느림 · 압축 푸는 중"),
        (13, 400, "#a1a1a6", "파일 5개 · 25.0 GB · 104.9 MB/s · 1분 10초 · 3840×2160"),
        (13, 600, "#f5f5f7", "다운로드   불러오기   모두 일시정지   감시 등록"),
        (12, 400, "#a1a1a6", "창 아무 곳에서나 Ctrl+V, 또는 링크를 끌어다 놓아도 돼요. 여러 개도 한 번에 돼요."),
        (12, 500, "#8e8e93", "이름    크기    진행률    속도    남은 시간    상태    0123456789"),
        (11, 400, "#8e8e93", "받은 기록 · 링크 감시 · 설정 · 구글 로그인 · 완료 · 검증됨"),
    ]

    class P(QWidget):
        def paintEvent(self, e):
            p = QPainter(self)
            p.fillRect(self.rect(), QColor("#0b0b0d"))
            p.setRenderHint(QPainter.TextAntialiasing)
            lab = QFont("Segoe UI")
            lab.setPixelSize(11)
            p.setFont(lab)
            p.setPen(QColor("#ffb340"))
            info = QFontInfo(font(14, 400))
            p.drawText(12, 16, f"{key} / hint={hint} / aa={aa or 'default'} / x{os.environ.get('QT_SCALE_FACTOR')}"
                               f" / got={info.family()} / {','.join(sorted(set(loaded)))[:40]}")
            y = 26
            for px, wt, col, text in lines:
                p.setFont(font(px, wt))
                p.setPen(QColor(col))
                y += int(px * 1.75)
                p.drawText(14, y, text)
            p.end()
    w = P()
    w.resize(W, H)
    w.setAttribute(Qt.WA_DontShowOnScreen, True)
    w.show()
    app.processEvents()
    w.grab().save(out)
    print(out, w.devicePixelRatioF(), flush=True)


def main(root, outdir):
    from PIL import Image
    os.makedirs(outdir, exist_ok=True)
    for sc in SCALES:
        tiles = []
        for key, hint, aa in CONFIGS:
            out = os.path.join(outdir, f"t_{sc}_{key}_{hint}_{aa or 'd'}.png")
            env = dict(os.environ, QT_SCALE_FACTOR=sc)
            env.pop("QT_QPA_PLATFORM", None)
            r = subprocess.run([sys.executable, __file__, "--render", root, key, hint, aa or "-", out], env=env,
                               capture_output=True, text=True, timeout=120)
            print(r.stdout.strip()[-200:], r.stderr.strip()[-300:], flush=True)
            if os.path.exists(out):
                tiles.append(Image.open(out).convert("RGB"))
        if not tiles:
            continue
        tw, th = tiles[0].size
        cols = 2
        rows = (len(tiles) + cols - 1) // cols
        sheet = Image.new("RGB", (tw * cols + 8 * (cols + 1), th * rows + 8 * (rows + 1)), "#444444")
        for i, t in enumerate(tiles):
            sheet.paste(t, (8 + (i % cols) * (tw + 8), 8 + (i // cols) * (th + 8)))
        sheet.save(os.path.join(outdir, f"sheet_x{sc}.png"))
    for n in os.listdir(outdir):
        if n.startswith("t_"):
            os.remove(os.path.join(outdir, n))


if __name__ == "__main__":
    if sys.argv[1] == "--render":
        render(sys.argv[2], sys.argv[3], sys.argv[4], "" if sys.argv[5] == "-" else sys.argv[5], sys.argv[6])
    else:
        main(sys.argv[1], sys.argv[2])
