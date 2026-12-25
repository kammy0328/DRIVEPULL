"""예시 데이터로 주요 화면을 그려 PNG 로 저장 (네트워크·설정 파일 안 씀)."""
import os
import sys
import tempfile
import time

tmp = tempfile.mkdtemp()
os.environ["APPDATA"] = os.environ["XDG_CONFIG_HOME"] = tmp
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from PySide6.QtGui import QColor, QFontInfo, QImage, QLinearGradient, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from drivepull.config import Settings, app_dir  # noqa: E402
from drivepull.drive import DriveItem, DriveLink  # noqa: E402
from drivepull.engine import Task  # noqa: E402
from drivepull.service import Service  # noqa: E402
from drivepull.ui.main_window import MainWindow  # noqa: E402
from drivepull.ui.settings_dialog import SettingsDialog  # noqa: E402
from drivepull.ui import style  # noqa: E402

out = sys.argv[1]
os.makedirs(out, exist_ok=True)
app = QApplication([])
app.setStyle("Fusion")
style.apply(app, os.environ.get("DP_ACCENT", "blue"), app_dir())
print("font:", QFontInfo(app.font()).family(), app.platformName())
G = 1 << 30
s = Settings.load()
s.check_updates = False
now = int(time.time())
s.extra["recent_links"] = [
    {"name": "1113_전곡_스탭 전달용", "url": "https://drive.google.com/drive/folders/r", "n": 5, "at": now - 7200},
    {"name": "2612_OMAKASE_촬영본_A캠", "url": "https://drive.google.com/drive/folders/a", "n": 148, "at": now - 86400 * 2},
    {"name": "ILLIT_POP_MV_클린본 전달", "url": "https://drive.google.com/drive/folders/b", "n": 12, "at": now - 86400 * 9},
]
svc = Service(s)
svc.manager._quit.set()
names = ["A001_C001_1106.mov", "A001_C002_1106.mov", "퍼포먼스_최종 확인본.mov", "업로드 가능_티저_15s.mp4", "비하인드_스틸.zip"]
files = [DriveItem(id=f"f{i}", name=n, size=(i + 3) * G, width=3840, height=2160, duration_ms=95000 + i * 7000,
                   modified=f"2026-11-0{i + 1}", uploaded=f"2026-11-13T06:4{i}:12Z")
         for i, n in enumerate(names)]
files[4].width = files[4].height = files[4].duration_ms = 0
root = DriveItem(id="r", name="1113_전곡_스탭 전달용", is_folder=True, children=[
    DriveItem(id="d", name="업로드 가능_티저", is_folder=True, modified="2026-11-12", children=files[3:]), *files[:3]])
for f in files[:2]:
    svc.history.record(Task(name=f.name, dest="D:\\2612_촬영본\\1113_전곡_스탭_전달용\\" + f.name,
                            source={"id": f.id}, size=f.size))
for i in range(6):
    svc.history.record(Task(name=f"B00{i + 1}_C01{i}_1201.mov", dest=f"Y:\\2612_OMAKASE\\A캠\\B00{i + 1}_C01{i}_1201.mov",
                            source={"id": f"h{i}"}, size=(i + 2) * 3 * G))
    svc.history.data[f"h{i}"]["at"] = now - 86400 * (i + 1) - i * 977
svc.history.data["f1"]["size"] = 1
w = MainWindow(svc, s)
w.resize(1240, 720)
for i, f in enumerate(files[:4]):          # 예시 썸네일 (무늬만)
    im = QImage(480, 270 if i != 3 else 853, QImage.Format_RGB32)
    p = QPainter(im)
    g = QLinearGradient(0, 0, im.width(), im.height())
    g.setColorAt(0, QColor.fromHsv(200 + i * 40, 90, 170))
    g.setColorAt(1, QColor.fromHsv(20 + i * 30, 120, 60))
    p.fillRect(im.rect(), g)
    p.end()
    w.loader.mem[f.id] = im
w.show()


def shot(name, x=w):
    end = time.time() + 0.8           # 움직임이 끝난 뒤의 화면
    while time.time() < end:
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
w._set_view(1)
shot("2c_grid")
w._set_view(0)
rows = (("downloading", .4), ("offline", .3), ("done", 1), ("done", 1), ("error", .2), ("queued", 0), ("paused", .6),
        ("moving", 1), ("downloading", .7))
names += ["B001_C010_1201.mov", "B002_C011_1201.mov", "B003_C012_1201.mov", "B004_C013_1201.mov"]
for i, (st, done) in enumerate(rows):
    t = Task(name=names[i], dest=names[i], source={"id": str(i)}, size=9 * G)
    t.status, t.done_bytes = st, int(9 * G * done)
    t.verified, t.retry_at = i == 2, time.time() + 41
    t.speed, t.connections, t.error = (1.1e8, 16, "") if st == "downloading" else (0, 0, "디스크 공간 부족")
    if st == "moving":
        t.verify_bytes, t.speed, t.stage = int(9 * G * .35), 1.05e8, "D:\\임시"
    if i == 8:
        t.disk_wait, t.speed, t.connections = 0.82, 4.1e7, 8
    svc.manager.tasks.append(t)
w._switch_page(1)
w._refresh_downloads()
shot("3_download")
svc.watcher.add("1113_전곡_스탭 전달용", [DriveLink("folder", "r")], w.save_dir, True, True, root, False)
w._switch_page(2)
shot("4_watch")
w._switch_page(3)
shot("4b_history")
s.speed_limit_mb = 30
w._show_limit()
w._switch_page(1)
w._refresh_downloads()
shot("3b_download_limit")
# 0.15: 저장 위치 끊김, 구글 요청 제한, zip 압축 풀기
s.speed_limit_mb = 0
w._show_limit()
ts = svc.manager.tasks
ts[1].error = "저장 위치에 닿지 않습니다: [WinError 64] 지정된 네트워크 이름을 더 이상 사용할 수 없습니다"
ts[4].status, ts[4].error, ts[4].retry_at = "offline", "구글 요청 제한: 요청 제한 (429)", time.time() + 20
ts[2].name = ts[2].dest = "비하인드_스틸.zip"
ts[2].unzipped, ts[2].zip_removed, ts[2].note = "Y:\\2612_OMAKASE\\비하인드_스틸", True, "압축 풂: 파일 214개 → 비하인드_스틸 · 푼 파일을 확인하고 zip 파일 삭제"
ts[3].name = ts[3].dest = "LUT_모음.zip"
ts[3].note = "압축을 풀지 못함: 암호가 걸린 zip (zip 파일은 그대로 있어요)"
ts[7].name = ts[7].dest = "A캠_프록시.zip"
ts[7].status, ts[7].stage, ts[7].verify_bytes, ts[7].speed = "unzipping", "", int(9 * G * .55), 2.1e8
svc.manager.pacer.hit()
w.dl.clear()
w._dl_rows.clear()
w._dl_seen.clear()
w._refresh_downloads()
w.toast.anim.setCurrentTime(9999)
shot("3c_download_015")
w.toast.hide()
svc.manager.pacer.hits = 0
d = SettingsDialog(s, w)
d.show()
shot("5_settings", d)
d.close()

# 실제 화면을 찍는다: 제목줄 색, 메뉴·펼친 목록의 투명한 모서리, 안내 창은 창을 그림으로 옮겨서는 알 수 없다
if app.platformName() == "windows":
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMenu, QMessageBox

    from drivepull.app import dark_title

    def screen(name):
        end = time.time() + 0.6
        while time.time() < end:
            app.processEvents()
        pm = app.primaryScreen().grabWindow(0)
        print("screen:", name, pm.width(), pm.height())
        pm.save(os.path.join(out, name + ".png"))

    def close_menus():
        for x in app.topLevelWidgets():
            if isinstance(x, QMenu) and x.isVisible():
                x.close()

    w.move(20, 20)
    w.raise_()
    w.activateWindow()
    dark_title(w)
    w._switch_page(1)
    screen("9a_screen_window")
    row = w.dl.topLevelItem(2)
    w.dl.setCurrentItem(row)
    QTimer.singleShot(500, lambda: (screen("9b_screen_menu"), close_menus()))
    w._dl_menu(w.dl.visualItemRect(row).center())
    box = QMessageBox(QMessageBox.Question, "받다 만 파일", "받다 만 파일 3개(12.4 GB)를 지울까요?\n남겨두면 다음에 이어받아요.",
                      parent=w)
    box.addButton("남겨두기", QMessageBox.RejectRole)
    box.setDefaultButton(box.addButton("지우기", QMessageBox.AcceptRole))
    box.show()
    dark_title(box)
    screen("9c_screen_ask")
    box.close()
    w._switch_page(0)
    w._set_view(1)
    w.sort_combo.showPopup()
    screen("9d_screen_combo")
os._exit(0)
