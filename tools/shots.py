"""예시 데이터로 주요 화면을 그려 PNG 로 저장 (네트워크·설정 파일 안 씀)."""
import os
import sys
import tempfile

tmp = tempfile.mkdtemp()
os.environ["APPDATA"] = os.environ["XDG_CONFIG_HOME"] = tmp
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from PySide6.QtGui import QFont, QFontInfo  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from drivepull.config import Settings, app_dir  # noqa: E402
from drivepull.drive import DriveItem, DriveLink  # noqa: E402
from drivepull.engine import Task  # noqa: E402
from drivepull.service import Service  # noqa: E402
from drivepull.ui.main_window import MainWindow  # noqa: E402
from drivepull.ui.settings_dialog import SettingsDialog  # noqa: E402
from drivepull.ui.style import FONTS, build_qss, write_icons  # noqa: E402

out = sys.argv[1]
os.makedirs(out, exist_ok=True)
app = QApplication([])
app.setStyle("Fusion")
font = QFont(FONTS)
font.setPixelSize(13)
app.setFont(font)
app.setStyleSheet(build_qss(write_icons(app_dir())))
print("font:", QFontInfo(font).family(), app.platformName())
G = 1 << 30
s = Settings.load()
s.check_updates = False
svc = Service(s)
svc.manager._quit.set()
names = ["A001_C001_1106.mov", "A001_C002_1106.mov", "퍼포먼스_최종 확인본.mov", "업로드 가능_티저_15s.mp4", "비하인드_스틸.zip"]
files = [DriveItem(id=f"f{i}", name=n, size=(i + 3) * G, width=3840, height=2160, duration_ms=95000 + i * 7000)
         for i, n in enumerate(names)]
root = DriveItem(id="r", name="1113_전곡_스탭 전달용", is_folder=True, children=[
    DriveItem(id="d", name="업로드 가능_티저", is_folder=True, children=files[3:]), *files[:3]])
for f in files[:2]:
    svc.history.record(Task(name=f.name, dest=f.name, source={"id": f.id}, size=f.size))
svc.history.data["f1"]["size"] = 1
w = MainWindow(svc, s)
w.resize(1180, 640)
w.show()


def shot(name, x=w):
    for _ in range(30):
        app.processEvents()
    for f in w._fades + w._view_fades:
        f.anim.stop()
        f.eff.setEnabled(False)
    app.processEvents()
    x.grab().save(os.path.join(out, name + ".png"))


shot("1_empty")
w._req = 1
w._on_listed(root, "", 1, [DriveLink("folder", "r")])
w.tree.expandAll()
shot("2_list")
w._set_dest("D:\\2612_촬영본\\1113_전곡_스탭_전달용")
w._toast("감시를 시작했어요. 앱이 켜져 있는 동안 확인해요.")
w.toast.anim.setCurrentTime(9999)
w.updater.info = {"version": "9.9.9", "notes": ""}
w.updater.state = "ready"
w._on_update_state()
shot("2b_list_dest")
w.toast.hide()
for i, (st, done) in enumerate((("downloading", .4), ("paused", .3), ("done", 1), ("error", .2), ("queued", 0))):
    t = Task(name=names[i], dest=names[i], source={"id": str(i)}, size=9 * G)
    t.status, t.done_bytes = st, int(9 * G * done)
    t.speed, t.connections, t.error = (1.1e8, 16, "") if st == "downloading" else (0, 0, "디스크 공간 부족")
    svc.manager.tasks.append(t)
w._switch_page(1)
w._refresh_downloads()
shot("3_download")
svc.watcher.add("1113_전곡_스탭 전달용", [DriveLink("folder", "r")], w.save_dir, True, True, root, False)
w._switch_page(2)
shot("4_watch")
d = SettingsDialog(s, w)
d.show()
shot("5_settings", d)
os._exit(0)
