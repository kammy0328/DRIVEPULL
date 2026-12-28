"""색·모양·글꼴.

한 가지 색의 검은 바탕 위에 반투명한 유리판(글래스)을 얹은 모양이다. 바탕과 유리판, 단추에 그라데이션을
쓰지 않는다. 유리판은 흰색을 몇 %만 섞은 한 가지 밝기이고, 위쪽 가장자리의 가는 빛 테두리로만 구분한다.
포인트 색은 설정에서 고르고, 그 색은 주 버튼, 진행 막대, 선택 표시에만 쓴다. '실버'를 고르면 전체가
무채색이 된다 (색보정 화면 옆에 둘 때).

색 값은 "#AARRGGBB" 문자열이라 QColor() 와 스타일시트에 그대로 쓸 수 있다.
"""
from __future__ import annotations

import os

# ---------------------------------------------------------------- 바탕과 유리판
CANVAS = "#070708"
SIDE = "#070708"        # 창 제목줄도 이 색
BG = CANVAS
GLASS = "#0dffffff"     # 흰색 5%: 입력칸, 카드
GLASS_HI = "#17ffffff"  # 9%: 버튼, 마우스를 올린 줄
GLASS_ON = "#24ffffff"  # 14%: 누름, 선택한 메뉴
HAIR = "#14ffffff"      # 8%: 경계선
RIM = "#30ffffff"       # 19%: 유리판 위쪽 가장자리에 맺히는 빛
SURFACE = "#17171a"     # 메뉴·안내 창처럼 따로 뜨는 판 (불투명)
SURFACE_HI = "#232327"
SURFACE_LINE = "#313136"
WELL = "#000000"        # 썸네일 바탕

TEXT = "#f5f5f7"
MUTED = "#a3a3ad"       # 보조 글자
DIM = "#7b7b85"         # 표 머리글, 이미 받은 파일 이름
FAINT = "#55555e"

OK = "#3ddc97"
WARN = "#f5b83d"
ERR = "#ff6b5e"

# 예전 이름 (그림을 직접 그리는 코드가 쓴다)
PANEL = GLASS
PANEL2 = GLASS_HI
HOVER = GLASS_ON
BORDER = HAIR
LINE = "#3dffffff"

# ---------------------------------------------------------------- 포인트 색
ACCENTS = {
    # 이름, 채움(버튼·진행 막대), 밝은 쪽(그라데이션·마우스 올림), 옅은 색(글자·아이콘), 채움 위의 글자
    "blue": ("블루", "#2f7cf6", "#5b9cff", "#84bbff", "#ffffff"),
    "violet": ("바이올렛", "#7658f5", "#9580ff", "#b5a6ff", "#ffffff"),
    "mint": ("민트", "#17c296", "#49dcb6", "#74e6c8", "#03150f"),
    "orange": ("오렌지", "#fb7a37", "#ff9b66", "#ffb088", "#1d0b02"),
    "silver": ("실버", "#e4e4ea", "#ffffff", "#d8d8df", "#0b0b0d"),
}
DEFAULT_ACCENT = "blue"
accent = DEFAULT_ACCENT
ACCENT = ACCENT_HI = TINT = ON_ACCENT = SELECT = ""


def _alpha(color: str, a: float) -> str:
    """#RRGGBB 에 투명도를 붙인 #AARRGGBB."""
    return f"#{round(a * 255):02x}{color[-6:]}"


def use_accent(key: str) -> str:
    """포인트 색을 바꾼다. 바꾼 뒤에는 build_qss() 를 다시 적용해야 한다."""
    global accent, ACCENT, ACCENT_HI, TINT, ON_ACCENT, SELECT
    accent = key if key in ACCENTS else DEFAULT_ACCENT
    _, ACCENT, ACCENT_HI, TINT, ON_ACCENT = ACCENTS[accent]
    SELECT = _alpha(ACCENT, 0.22 if accent != "silver" else 0.14)    # 선택한 줄
    return accent


use_accent(DEFAULT_ACCENT)

# ---------------------------------------------------------------- 글꼴
# Pretendard 를 앱에 넣어서 쓴다. 윤곽선만 있는 OTF 라 Windows 가 작은 글자의 획을 억지로 화소에 맞추지 않아서
# (0.8 에서 한글이 깨져 보이던 원인) 100%·125%·150% 배율 모두 고르게 나온다. 못 읽으면 맑은 고딕.
FONT_FILES = ("Pretendard-Regular.otf", "Pretendard-Medium.otf", "Pretendard-SemiBold.otf", "Pretendard-Bold.otf")
FONTS = ["Pretendard", "Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans CJK KR", "Noto Sans KR"]
FONT_FAMILY = ", ".join(f'"{f}"' for f in FONTS) + ", sans-serif"
BASE_PX = 14


def load_fonts(folder: str) -> bool:
    """앱에 든 글꼴을 등록한다. (QApplication 을 만든 뒤에 부른다)"""
    from PySide6.QtGui import QFontDatabase
    ok = False
    for name in FONT_FILES:
        path = os.path.join(folder, name)
        if os.path.exists(path) and QFontDatabase.addApplicationFont(path) >= 0:
            ok = True
    return ok


def app_font():
    from PySide6.QtGui import QFont
    f = QFont(FONTS)
    f.setPixelSize(BASE_PX)
    f.setHintingPreference(QFont.PreferNoHinting)
    f.setStyleStrategy(QFont.PreferAntialias)
    return f


def tabular(font):
    """숫자 폭을 같게 (크기·속도·시간이 줄마다 흔들리지 않게)."""
    try:
        from PySide6.QtGui import QFont
        font.setFeature(QFont.Tag("tnum"), 1)
    except Exception:  # noqa: BLE001  (구버전 Qt)
        pass
    return font


# ---------------------------------------------------------------- 스타일시트
def build_qss(check_svg: str) -> str:
    check_svg = check_svg.replace("\\", "/")
    folder, tail = check_svg.rsplit("/", 1) if "/" in check_svg else (".", check_svg)
    dash_svg, down_svg, right_svg, up_svg, ask_svg, info_svg, warn_svg, stop_svg = (
        f"{folder}/{tail.replace('check', n, 1)}" for n in ("dash", "down", "right", "up", "ask", "info", "warn", "stop"))
    box = f"width: 16px; height: 16px; border-radius: 5px; border: 1px solid {LINE}; background: {GLASS};"
    focus = _alpha(TINT, 0.75)
    primary, primary_hi, glass_btn = ACCENT, ACCENT_HI, GLASS_HI      # 단추도 그라데이션 없이 한 가지 색
    return f"""
* {{ font-family: {FONT_FAMILY}; font-size: {BASE_PX}px; color: {TEXT}; }}
QMainWindow, QDialog, QMessageBox {{ background: {CANVAS}; }}
QMessageBox {{
    messagebox-question-icon: url("{ask_svg}"); messagebox-information-icon: url("{info_svg}");
    messagebox-warning-icon: url("{warn_svg}"); messagebox-critical-icon: url("{stop_svg}");
}}
QMessageBox QLabel#qt_msgbox_label {{ min-width: 280px; padding: 10px 8px 12px 2px; }}
QMessageBox QLabel#qt_msgboxex_icon_label {{ padding: 10px 10px 10px 10px; }}
QMessageBox QPushButton {{ min-width: 76px; padding: 8px 16px; }}
QMessageBox QPushButton:default {{
    background: {primary}; color: {ON_ACCENT}; font-weight: 600;
    border: 1px solid {_alpha(ACCENT_HI, 0.9)}; border-top-color: {TINT};
}}
QMessageBox QPushButton:default:hover {{ background: {primary_hi}; }}
QToolTip {{ background: {SURFACE_HI}; border: 1px solid {SURFACE_LINE}; padding: 6px 9px; font-size: 13px; }}
QLabel {{ background: transparent; }}

#logo {{ font-size: 17px; font-weight: 600; }}
#muted, QLabel[muted="true"] {{ color: {MUTED}; font-size: 13px; }}
#sectionTitle {{ font-size: 15px; font-weight: 600; }}
#hint {{ color: {DIM}; font-size: 12px; }}
#badge {{
    color: {ON_ACCENT}; background: {primary}; border: none; border-radius: 12px;
    padding: 9px 12px; font-weight: 600; font-size: 13px;
}}
#badge:hover {{ background: {primary_hi}; }}
#emptyTitle {{ font-size: 30px; font-weight: 700; }}
#emptySub {{ color: {MUTED}; font-size: 15px; }}
#toast {{ background: {SURFACE_HI}; border: 1px solid {SURFACE_LINE}; border-radius: 14px; }}
#toast[error="true"] {{ background: #33201e; border-color: {_alpha(ERR, 0.7)}; }}
#strong {{ font-weight: 600; }}
#side {{ background: {_alpha("#ffffff", 0.025)}; border: none; border-right: 1px solid {_alpha("#ffffff", 0.06)}; }}
#pageTitle {{ font-size: 24px; font-weight: 700; }}
#card {{ background: {GLASS}; border: 1px solid {HAIR}; border-radius: 16px; }}
QPushButton#nav {{
    background: transparent; border: none; border-radius: 11px; text-align: left;
    padding: 10px 12px; color: {MUTED}; font-weight: 500;
}}
QPushButton#nav:hover {{ color: {TEXT}; background: transparent; }}
QPushButton#nav:checked {{ color: {TEXT}; font-weight: 600; }}
QPushButton#nav:focus {{ border: none; }}
QPushButton#soft {{ background: {GLASS_HI}; padding: 7px 14px; }}
QPushButton#soft:hover {{ background: {GLASS_ON}; }}
QPushButton#dest {{
    text-align: left; background: {GLASS}; border: 1px solid {HAIR}; border-radius: 13px; padding: 10px 14px;
}}
QPushButton#dest:hover {{ background: {GLASS_HI}; border-color: {RIM}; }}
QPushButton#dest[empty="true"] {{ background: transparent; border: 1px dashed {LINE}; color: {MUTED}; }}
QPushButton#dest[empty="true"]:hover {{ border-color: {TINT}; color: {TEXT}; background: {GLASS}; }}
#groupTitle {{ color: {DIM}; font-size: 12px; font-weight: 500; }}
QPushButton#recent {{
    background: transparent; border: none; border-radius: 12px; text-align: left;
    padding: 12px 14px; font-weight: 500;
}}
QPushButton#recent:hover {{ background: {GLASS}; }}
QPushButton[on="true"] {{ border-color: {_alpha(TINT, 0.6)}; color: {TINT}; font-weight: 600; }}
#footer {{ background: transparent; border: none; }}

QLineEdit {{
    background: {GLASS}; border: 1px solid {HAIR}; border-radius: 11px;
    padding: 8px 12px; selection-background-color: {_alpha(ACCENT, 0.55)}; selection-color: {TEXT};
}}
QLineEdit:hover {{ background: {GLASS_HI}; }}
QLineEdit:focus {{ border-color: {focus}; background: {GLASS_HI}; }}
#linkField {{ background: transparent; border: none; }}
#linkInput, #linkInput:hover, #linkInput:focus {{
    background: transparent; border: none; font-size: 15px; padding: 13px 6px 13px 16px;
}}

QPushButton {{
    background: {glass_btn}; border: 1px solid {HAIR}; border-top-color: {RIM}; border-radius: 11px;
    padding: 8px 15px; font-weight: 500;
}}
QPushButton:hover {{ background: {GLASS_ON}; border-color: {RIM}; }}
QPushButton:pressed {{ background: {GLASS}; }}
QPushButton:focus {{ border-color: {focus}; }}
QPushButton:disabled {{ color: {FAINT}; background: {GLASS}; border-color: {HAIR}; }}
QPushButton#primary {{
    background: {primary}; color: {ON_ACCENT}; font-weight: 600; padding: 9px 22px;
    border: 1px solid {_alpha(ACCENT_HI, 0.9)}; border-top-color: {TINT}; border-radius: 12px;
}}
QPushButton#primary:hover {{ background: {primary_hi}; }}
QPushButton#primary:pressed {{ background: {_alpha(ACCENT, 0.82)}; }}
QPushButton#primary:disabled {{ background: {GLASS}; color: {FAINT}; border-color: {HAIR}; }}
QPushButton#ghost {{ background: transparent; border-color: transparent; color: {MUTED}; padding: 8px 11px; }}
QPushButton#ghost:hover {{ color: {TEXT}; background: {GLASS_HI}; }}
QPushButton#seg {{
    background: transparent; border: none; border-radius: 9px; padding: 5px 11px; color: {MUTED};
}}
QPushButton#seg:hover {{ color: {TEXT}; }}
QPushButton#seg:checked {{ background: {GLASS_ON}; color: {TEXT}; }}
#segWrap {{ background: {GLASS}; border: 1px solid {HAIR}; border-radius: 12px; }}

QTreeWidget {{ background: transparent; border: none; outline: none; }}
QTreeWidget::item {{ height: 48px; border: none; padding: 0 6px; }}
QTreeWidget::item:hover {{ background: {GLASS}; }}
QTreeWidget::item:selected {{ background: {SELECT}; color: {TEXT}; }}
QTreeWidget::item:first {{ border-top-left-radius: 10px; border-bottom-left-radius: 10px; }}
QTreeWidget::item:last {{ border-top-right-radius: 10px; border-bottom-right-radius: 10px; }}
QTreeView::branch {{ background: transparent; }}
QTreeView::branch:has-children:closed {{ image: url("{right_svg}"); }}
QTreeView::branch:has-children:open {{ image: url("{down_svg}"); }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: transparent; color: {DIM}; border: none; border-bottom: 1px solid {HAIR};
    padding: 8px 6px 11px 6px; font-size: 12px; font-weight: 500;
}}
QHeaderView::section:hover {{ color: {TEXT}; }}
QTreeView::indicator, QCheckBox::indicator {{ {box} }}
QTreeView::indicator:hover, QCheckBox::indicator:hover {{ border-color: {TINT}; }}
QTreeView::indicator:checked, QCheckBox::indicator:checked {{
    background: {ACCENT}; border-color: {ACCENT_HI}; image: url("{check_svg}"); }}
QTreeView::indicator:indeterminate {{ border-color: {TINT}; image: url("{dash_svg}"); }}
QCheckBox {{ spacing: 10px; }}
QCheckBox:disabled {{ color: {FAINT}; }}

QToolButton {{ background: transparent; border: none; border-radius: 9px; padding: 4px; }}
QToolButton:hover {{ background: {GLASS_HI}; }}
QToolButton:pressed {{ background: {GLASS}; }}
QComboBox {{
    background: {GLASS}; border: 1px solid {HAIR}; border-radius: 11px; padding: 8px 12px;
    combobox-popup: 0;
}}
QComboBox:hover {{ background: {GLASS_HI}; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: url("{down_svg}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
    background: {SURFACE}; border: 1px solid {SURFACE_LINE}; border-radius: 12px;
    selection-background-color: {SURFACE_HI}; outline: none; padding: 5px;
}}
QComboBox QAbstractItemView::item {{ padding: 8px 12px; border-radius: 8px; color: {TEXT}; }}
QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover {{ background: {SURFACE_HI}; }}
QComboBoxPrivateContainer {{ background: transparent; border: none; }}
QSpinBox {{
    background: {GLASS}; border: 1px solid {HAIR}; border-radius: 11px; padding: 8px 26px 8px 12px;
}}
QSpinBox QLineEdit, QSpinBox QLineEdit:hover, QSpinBox QLineEdit:focus {{
    background: transparent; border: none; padding: 0; }}
QSpinBox:focus {{ border-color: {focus}; }}
QSpinBox::up-button, QSpinBox::down-button {{ subcontrol-origin: border; width: 24px; border: none; background: transparent; }}
QSpinBox::up-button {{ subcontrol-position: top right; margin-top: 4px; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; margin-bottom: 4px; }}
QSpinBox::up-arrow {{ image: url("{up_svg}"); width: 10px; height: 10px; }}
QSpinBox::down-arrow {{ image: url("{down_svg}"); width: 10px; height: 10px; }}
QSlider::groove:horizontal {{ height: 4px; background: {GLASS_ON}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT_HI}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; background: {TEXT}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 3px 2px; }}
QScrollBar::handle:vertical {{ background: {GLASS_ON}; border-radius: 3px; min-height: 36px; }}
QScrollBar::handle:vertical:hover {{ background: {LINE}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px 3px; }}
QScrollBar::handle:horizontal {{ background: {GLASS_ON}; border-radius: 3px; min-width: 36px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QMenu {{ background: {SURFACE}; border: 1px solid {SURFACE_LINE}; border-radius: 12px; padding: 6px; }}
QMenu::item {{ padding: 8px 18px; border-radius: 8px; }}
QMenu::indicator {{ {box} margin-left: 8px; }}
QMenu::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT_HI}; image: url("{check_svg}"); }}
QMenu::item:selected {{ background: {SURFACE_HI}; }}
QMenu::item:disabled {{ color: {DIM}; }}
QMenu::separator {{ height: 1px; background: {SURFACE_LINE}; margin: 5px 10px; }}
"""


def _svg(size: int, path: str, color: str, width: float) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 16 16">'
            f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{width}" '
            'stroke-linecap="round" stroke-linejoin="round"/></svg>')


def _sign(color: str, glyph: str) -> str:
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 40 40">'
            f'<circle cx="20" cy="20" r="17" fill="{color}" fill-opacity="0.13" stroke="{color}" stroke-opacity="0.55" '
            f'stroke-width="1.4"/><path d="{glyph}" fill="none" stroke="{color}" stroke-width="2.6" '
            'stroke-linecap="round" stroke-linejoin="round"/></svg>')


def write_icons(folder) -> str:
    """스타일시트가 쓰는 작은 아이콘 파일을 만들고 check.svg 경로를 돌려준다. (포인트 색이 바뀌면 다시 만든다)"""
    icons = (("check.svg", _svg(16, "M4 8.2l2.6 2.6L12 5.4", "#" + ON_ACCENT[-6:], 2.2)),
             ("dash.svg", _svg(16, "M4.5 8h7", "#" + TINT[-6:], 2)),
             ("down.svg", _svg(12, "M3.5 6l4.5 4.5L12.5 6", MUTED, 2)),
             ("right.svg", _svg(12, "M6 3.5l4.5 4.5L6 12.5", MUTED, 2)),
             ("up.svg", _svg(12, "M3.5 10l4.5-4.5 4.5 4.5", MUTED, 2)),
             # 안내 창 아이콘: 동그라미 안에 가는 선 (기본 아이콘은 밝고 알록달록해서 화면과 따로 놂)
             ("ask.svg", _sign("#" + TINT[-6:], "M15.6 15.4a4.5 4.5 0 1 1 6.7 3.9c-1.4.8-2.3 1.7-2.3 3.4M20 27.6v.1")),
             ("info.svg", _sign("#" + TINT[-6:], "M20 18.5v9.2M20 12.6v.1")),
             ("warn.svg", _sign(WARN, "M20 11.8v10.4M20 27.6v.1")),
             ("stop.svg", _sign(ERR, "M14.8 14.8l10.4 10.4M25.2 14.8L14.8 25.2")))
    from pathlib import Path
    folder = Path(folder)
    for name, svg in icons:
        (folder / name.replace(".svg", f"-{accent}.svg")).write_text(svg, encoding="utf-8")
    return str(folder / f"check-{accent}.svg")


def assets_dir() -> str:
    import sys
    base = getattr(sys, "_MEIPASS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
    return os.path.join(base, "assets")


def title_bar(win) -> None:
    """창 제목줄을 바탕과 같은 색으로 (맥, Windows 11. Windows 10 은 어두운 제목줄까지만)."""
    import sys
    if sys.platform == "darwin":
        from PySide6.QtGui import QGuiApplication

        from .. import mac
        try:
            if QGuiApplication.platformName() == "cocoa":
                mac.title_bar(int(win.winId()), tuple(int(SIDE.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)))
        except Exception:  # noqa: BLE001
            pass
        return
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = ctypes.c_void_p(int(win.winId()))
        rgb = SIDE.lstrip("#")
        color = int(rgb[4:6] + rgb[2:4] + rgb[0:2], 16)      # COLORREF 는 BGR
        for attr, val in ((20, 1), (35, color)):             # 어두운 제목줄, 제목줄 색
            v = ctypes.c_int(val)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), 4)
    except Exception:  # noqa: BLE001
        pass


def _popup_filter():
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtWidgets import QComboBox, QDialog, QMainWindow, QMenu, QStyledItemDelegate

    class Popups(QObject):
        """메뉴와 펼친 목록의 창은 네모라서 둥근 테두리 밖 모서리에 바탕색이 남는다. 창 바탕을 투명하게 해서 없앤다."""

        def eventFilter(self, obj, ev):
            kind = ev.type()
            if kind == QEvent.Show:
                if isinstance(obj, (QDialog, QMainWindow)) and obj.isWindow():
                    title_bar(obj)                 # 안내 창·설정 창의 제목줄도 본문과 같은 색으로
                return False
            if kind != QEvent.Polish:
                return False
            if isinstance(obj, QMenu) or obj.metaObject().className() == "QComboBoxPrivateContainer":
                obj.setWindowFlag(Qt.FramelessWindowHint, True)
                obj.setWindowFlag(Qt.NoDropShadowWindowHint, True)
                obj.setAttribute(Qt.WA_TranslucentBackground, True)
            elif isinstance(obj, QComboBox) and not obj.property("dpItems"):
                obj.setProperty("dpItems", True)
                obj.setItemDelegate(QStyledItemDelegate(obj))      # 펼친 목록의 줄 모양이 스타일시트를 따르게
            return False

    return Popups


def _korean_buttons(parent):
    from PySide6.QtCore import QTranslator

    class Words(QTranslator):
        """Qt 가 만드는 기본 단추(Yes, No, OK...)의 글자. 번역 파일을 따로 싣지 않고 쓰는 것만 옮긴다."""
        WORDS = {"OK": "확인", "&OK": "확인", "&Yes": "예", "&No": "아니요", "Yes": "예", "No": "아니요",
                 "Cancel": "취소", "&Cancel": "취소", "Close": "닫기", "&Close": "닫기", "Save": "저장", "&Save": "저장",
                 "Open": "열기", "&Open": "열기", "Apply": "적용", "Retry": "다시 시도", "Ignore": "무시",
                 "Discard": "버리기", "Don't Save": "저장 안 함", "Show Details...": "자세히", "Hide Details...": "접기",
                 # 입력칸 오른쪽 클릭 메뉴
                 "&Undo": "실행 취소", "&Redo": "다시 실행", "Cu&t": "잘라내기", "&Copy": "복사", "&Paste": "붙여넣기",
                 "Delete": "삭제", "Select All": "모두 선택"}
        WHERE = ("QPlatformTheme", "QDialogButtonBox", "QMessageBox", "QLineEdit", "QWidgetTextControl")

        def translate(self, context, source, disambiguation=None, n=-1):
            # 옮길 말이 없으면 None(= 번역 없음). 빈 문자열을 돌려주면 Qt 는 그걸 번역으로 받아들여 글자가 사라진다.
            if context in self.WHERE:
                return self.WORDS.get(source)
            return None

        def isEmpty(self):
            return False

    return Words(parent)


def _Popups(app):
    return _popup_filter()(app)


def apply(app, key: str | None = None, icon_dir=None) -> None:
    """글꼴, 포인트 색, 스타일시트를 앱에 입힌다. 포인트 색을 바꿀 때도 다시 부르면 열려 있는 화면에 바로 반영된다."""
    if not getattr(app, "_dp_fonts", False):
        load_fonts(os.path.join(assets_dir(), "fonts"))
        app._dp_fonts = True
        app.setFont(app_font())
        app._dp_popups = _Popups(app)       # 메뉴 모서리를 둥글게 (네모난 창 바탕을 투명하게)
        app.installEventFilter(app._dp_popups)
        app._dp_words = _korean_buttons(app)  # 안내 창의 Yes / No / OK 를 한글로
        app.installTranslator(app._dp_words)
    if key is not None:
        use_accent(key)
    if icon_dir is None:
        from ..config import app_dir
        icon_dir = app_dir()
    app.setStyleSheet(build_qss(write_icons(icon_dir)))
    for w in app.allWidgets():
        sync = getattr(w, "sync_icon", None)       # 포인트 색을 쓰는 아이콘 다시 그리기
        if sync:
            sync()
        w.update()
