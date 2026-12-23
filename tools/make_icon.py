"""assets/icon.ico, icon.png 생성 (로고 모양은 drivepull/ui/logo.py 한 곳에서만 정의)."""
import io
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from PIL import Image  # noqa: E402
from PySide6.QtCore import QBuffer, QIODevice  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

from drivepull.ui.logo import app_icon  # noqa: E402

app = QGuiApplication([])
out = os.path.join(os.path.dirname(__file__), "..", "assets")


def pil(size):
    b = QBuffer()
    b.open(QIODevice.WriteOnly)
    app_icon(size).save(b, "PNG")
    return Image.open(io.BytesIO(bytes(b.data()))).convert("RGBA")


sizes = [256, 128, 64, 48, 40, 32, 24, 20, 16]
ims = [pil(s) for s in sizes]
ims[0].save(os.path.join(out, "icon.ico"), sizes=[(s, s) for s in sizes], append_images=ims[1:])
pil(1024).save(os.path.join(out, "icon.png"))
