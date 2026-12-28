# 맥 앱(Drivepull.app) 만들기: pyinstaller --noconfirm installer/drivepull_mac.spec
import os
import re

ROOT = os.path.dirname(SPECPATH)
VERSION = re.search(r'APP_VERSION = "([\d.]+)"', open(os.path.join(ROOT, "drivepull", "config.py"), encoding="utf-8").read()).group(1)
FOLDERS = "받은 파일을 이 위치에 저장하려면 접근 권한이 필요해요."

a = Analysis([os.path.join(ROOT, "run.py")], pathex=[ROOT],
             datas=[(os.path.join(ROOT, "assets"), "assets")],
             hiddenimports=["drivepull._client_config", "drivepull.mac"],
             excludes=["tkinter"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="Drivepull", console=False, upx=False)
files = COLLECT(exe, a.binaries, a.datas, name="Drivepull", upx=False)
app = BUNDLE(files, name="Drivepull.app", icon=os.path.join(ROOT, "assets", "icon.icns"),
             bundle_identifier="com.diap.drivepull", version=VERSION,
             info_plist={
                 "CFBundleName": "Drivepull",
                 "CFBundleDisplayName": "Drivepull",
                 "CFBundleVersion": VERSION,
                 "CFBundleDevelopmentRegion": "ko",
                 "CFBundleLocalizations": ["ko"],         # 폴더 선택 창과 앱 메뉴를 한국어로
                 "LSMinimumSystemVersion": "13.0",
                 "LSApplicationCategoryType": "public.app-category.utilities",
                 "NSHighResolutionCapable": True,
                 "NSAppSleepDisabled": True,              # 창이 가려져 있어도 받는 속도가 줄지 않게
                 "NSRequiresAquaSystemAppearance": False,
                 "NSNetworkVolumesUsageDescription": FOLDERS,
                 "NSRemovableVolumesUsageDescription": FOLDERS,
                 "NSDownloadsFolderUsageDescription": FOLDERS,
                 "NSDesktopFolderUsageDescription": FOLDERS,
                 "NSDocumentsFolderUsageDescription": FOLDERS,
             })
