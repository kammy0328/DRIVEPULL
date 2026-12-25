"""색·모양. 색보정 작업 화면 옆에 두는 앱이라 UI 는 완전 무채색(R=G=B)이고,
색은 상태(완료·대기·오류)에만 쓴다."""
SIDE = "#101010"        # 왼쪽 메뉴, 창 제목줄
BG = "#171717"
PANEL = "#1e1e1e"
PANEL2 = "#262626"
HOVER = "#2e2e2e"
SELECT = "#333333"
BORDER = "#303030"
LINE = "#484848"        # 체크박스 테두리, 강조 경계
TEXT = "#ececec"
MUTED = "#969696"
DIM = "#7c7c7c"          # 이미 받은 파일 이름
FAINT = "#5e5e5e"
ACCENT = "#f2f2f2"      # 주 버튼, 체크, 진행 막대
ACCENT_HI = "#ffffff"
ON_ACCENT = "#161616"
WELL = "#0e0e0e"        # 썸네일 바탕
OK = "#5fbf8a"
WARN = "#d9a441"
ERR = "#e5675f"

# 맑은 고딕: 작은 한글을 Windows 에서 가장 또렷하게 그림. Pretendard·SUIT 는 100~125% 배율에서
# 가로획이 뭉개짐 (실제 Windows 렌더링 비교 결과). 굵기는 보통·굵게 두 가지뿐이라 400/700 만 쓴다.
FONTS = ["Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans CJK KR", "Noto Sans KR"]
FONT_FAMILY = ", ".join(f'"{f}"' for f in FONTS) + ", sans-serif"


def build_qss(check_svg: str) -> str:
    check_svg = check_svg.replace("\\", "/")
    dash_svg = check_svg.replace("check.svg", "dash.svg")
    down_svg = check_svg.replace("check.svg", "down.svg")
    right_svg = check_svg.replace("check.svg", "right.svg")
    up_svg = check_svg.replace("check.svg", "up.svg")
    box = f"width: 15px; height: 15px; border-radius: 4px; border: 1px solid {LINE}; background: transparent;"
    return f"""
* {{ font-family: {FONT_FAMILY}; font-size: 13px; color: {TEXT}; }}
QMainWindow, QDialog, QMessageBox, #root {{ background: {BG}; }}
QToolTip {{ background: {PANEL2}; border: 1px solid {LINE}; padding: 6px 8px; }}

#logo {{ font-size: 16px; font-weight: 700; }}
#muted, QLabel[muted="true"] {{ color: {MUTED}; }}
#sectionTitle {{ font-size: 16px; font-weight: 700; }}
#badge {{ color: {ON_ACCENT}; background: {ACCENT}; border-radius: 8px; padding: 7px 12px; font-weight: 700; }}
#emptyTitle {{ font-size: 22px; font-weight: 700; }}
#toast {{ background: #303030; border: 1px solid {LINE}; border-radius: 10px; }}
#toast[error="true"] {{ background: #3a2523; border-color: {ERR}; }}
#strong {{ font-weight: 700; }}
#side {{ background: {SIDE}; }}
#pageTitle {{ font-size: 20px; font-weight: 700; }}
QPushButton#nav {{
    background: transparent; border: none; border-radius: 8px; text-align: left;
    padding: 9px 10px; color: {MUTED};
}}
QPushButton#nav:hover {{ color: {TEXT}; }}
QPushButton#nav:checked {{ color: {TEXT}; font-weight: 700; }}
QPushButton#nav:focus {{ border: none; }}
QPushButton#soft {{ background: #333333; padding: 6px 13px; }}
QPushButton#soft:hover {{ background: #3d3d3d; }}
QPushButton#dest {{ text-align: left; background: {PANEL2}; padding: 9px 12px; }}
QPushButton#dest:hover {{ background: #303030; }}
QPushButton#dest[empty="true"] {{ background: transparent; border: 1px solid {LINE}; }}
QPushButton#dest[empty="true"]:hover {{ border-color: {MUTED}; background: {PANEL2}; }}
#groupTitle {{ color: {MUTED}; font-size: 12px; }}
QPushButton#recent {{ background: transparent; text-align: left; padding: 10px 12px; }}
QPushButton#recent:hover {{ background: {PANEL2}; }}
QPushButton[on="true"] {{ border-color: {LINE}; font-weight: 700; }}
#footer {{ background: {PANEL}; border: 1px solid #292929; border-radius: 12px; }}

QLineEdit {{
    background: {PANEL2}; border: 1px solid transparent; border-radius: 8px;
    padding: 7px 11px; selection-background-color: {LINE};
}}
QLineEdit:hover {{ background: #2a2a2a; }}
QLineEdit:focus {{ border-color: #6a6a6a; }}
#linkField {{ background: {PANEL2}; border: 1px solid transparent; border-radius: 12px; }}
#linkField[focused="true"] {{ border-color: #6a6a6a; }}
#linkInput, #linkInput:hover, #linkInput:focus {{
    background: transparent; border: none; font-size: 14px; padding: 12px 6px 12px 14px;
}}

QPushButton {{
    background: {PANEL2}; border: 1px solid transparent; border-radius: 8px;
    padding: 7px 13px; font-weight: 400;
}}
QPushButton:hover {{ background: {HOVER}; }}
QPushButton:pressed {{ background: {PANEL}; }}
QPushButton:focus {{ border-color: #6a6a6a; }}
QPushButton:disabled {{ color: {FAINT}; }}
QPushButton#primary {{ background: {ACCENT}; color: {ON_ACCENT}; font-weight: 700; padding: 8px 18px; }}
QPushButton#primary:hover {{ background: {ACCENT_HI}; }}
QPushButton#primary:pressed {{ background: #d4d4d4; }}
QPushButton#primary:disabled {{ background: {PANEL2}; color: {FAINT}; }}
QPushButton#ghost {{ background: transparent; color: {MUTED}; padding: 7px 9px; }}
QPushButton#ghost:hover {{ color: {TEXT}; background: {PANEL2}; }}
QPushButton#seg {{ background: transparent; border: none; border-radius: 6px; padding: 4px 9px; color: {MUTED}; }}
QPushButton#seg:hover {{ color: {TEXT}; }}
QPushButton#seg:checked {{ background: #3a3a3a; color: {TEXT}; }}
#segWrap {{ background: {PANEL2}; border: none; border-radius: 8px; }}

QTreeWidget {{
    background: {BG}; border: none; outline: none;
}}
QTreeWidget::item {{ height: 43px; border: none; padding: 0 5px; }}
QTreeWidget::item:hover {{ background: {PANEL}; }}
QTreeWidget::item:selected {{ background: {SELECT}; color: {TEXT}; }}
QTreeView::branch {{ background: transparent; }}
QTreeView::branch:has-children:closed {{ image: url("{right_svg}"); }}
QTreeView::branch:has-children:open {{ image: url("{down_svg}"); }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: {BG}; color: {MUTED}; border: none; border-bottom: 1px solid #262626;
    padding: 8px 6px 10px 6px; font-size: 12px; font-weight: 400;
}}
QHeaderView::section:hover {{ color: {TEXT}; }}
QTreeView::indicator, QCheckBox::indicator {{ {box} }}
QTreeView::indicator:hover, QCheckBox::indicator:hover {{ border-color: {MUTED}; }}
QTreeView::indicator:checked, QCheckBox::indicator:checked {{
    background: {ACCENT}; border-color: {ACCENT}; image: url("{check_svg}"); }}
QTreeView::indicator:indeterminate {{ border-color: {MUTED}; image: url("{dash_svg}"); }}
QCheckBox {{ spacing: 8px; }}
QCheckBox:disabled {{ color: {FAINT}; }}

QToolButton {{ background: transparent; border: none; border-radius: 6px; padding: 3px; }}
QToolButton:hover {{ background: {HOVER}; }}
QToolButton:pressed {{ background: {PANEL}; }}
QComboBox {{ background: {PANEL2}; border: 1px solid transparent; border-radius: 8px; padding: 7px 11px; }}
QComboBox:hover {{ background: {HOVER}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox::down-arrow {{ image: url("{down_svg}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {PANEL2}; border: 1px solid {LINE}; selection-background-color: #3a3a3a; outline: none; }}
QSpinBox {{ background: {PANEL2}; border: 1px solid transparent; border-radius: 8px; padding: 7px 26px 7px 11px; }}
QSpinBox QLineEdit, QSpinBox QLineEdit:hover, QSpinBox QLineEdit:focus {{
    background: transparent; border: none; padding: 0; }}
QSpinBox:focus {{ border-color: #6a6a6a; }}
QSpinBox::up-button, QSpinBox::down-button {{ subcontrol-origin: border; width: 24px; border: none; background: transparent; }}
QSpinBox::up-button {{ subcontrol-position: top right; margin-top: 3px; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; margin-bottom: 3px; }}
QSpinBox::up-arrow {{ image: url("{up_svg}"); width: 10px; height: 10px; }}
QSpinBox::down-arrow {{ image: url("{down_svg}"); width: 10px; height: 10px; }}
QSlider::groove:horizontal {{ height: 3px; background: #3a3a3a; border-radius: 1px; }}
QSlider::sub-page:horizontal {{ background: {MUTED}; border-radius: 1px; }}
QSlider::handle:horizontal {{ width: 12px; height: 12px; margin: -5px 0; border-radius: 6px; background: {ACCENT}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #3a3a3a; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #555555; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #3a3a3a; border-radius: 3px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QMenu {{ background: {PANEL2}; border: 1px solid {LINE}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 7px 18px; border-radius: 6px; }}
QMenu::indicator {{ {box} margin-left: 8px; }}
QMenu::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url("{check_svg}"); }}
QMenu::item:selected {{ background: #3a3a3a; }}
QMenu::item:disabled {{ color: {MUTED}; }}
QMenu::separator {{ height: 1px; background: {LINE}; margin: 4px 8px; }}
"""


def _svg(size: int, path: str, color: str, width: float) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 16 16">'
            f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{width}" '
            'stroke-linecap="round" stroke-linejoin="round"/></svg>')


CHECK_SVG = _svg(16, "M4 8.2l2.6 2.6L12 5.4", ON_ACCENT, 2.2)
DASH_SVG = _svg(16, "M4.5 8h7", ACCENT, 2)
DOWN_SVG = _svg(12, "M3.5 6l4.5 4.5L12.5 6", MUTED, 2)
UP_SVG = _svg(12, "M3.5 10l4.5-4.5 4.5 4.5", MUTED, 2)
RIGHT_SVG = _svg(12, "M6 3.5l4.5 4.5L6 12.5", MUTED, 2)


def write_icons(folder) -> str:
    """QSS 가 쓰는 작은 아이콘 파일을 만들고 check.svg 경로를 돌려준다."""
    for name, svg in (("check.svg", CHECK_SVG), ("dash.svg", DASH_SVG), ("down.svg", DOWN_SVG),
                      ("right.svg", RIGHT_SVG), ("up.svg", UP_SVG)):
        (folder / name).write_text(svg, encoding="utf-8")
    return str(folder / "check.svg")

