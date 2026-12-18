"""主题：浅色 / 深色两套调色板 + 全局 QSS。

Qt 的样式表没有变量，所以先定义调色板，再用格式化把颜色套进同一份模板。
两套主题共用模板，改版式只需要改一处。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

LIGHT = {
    "bg": "#F3F4F2",
    "rail": "#FBFBFA",
    "surface": "#FFFFFF",
    "surface2": "#F6F6F4",
    "surface3": "#EDEDEA",
    "border": "#E4E4E0",
    "border_hi": "#C6C6C0",
    "text": "#191A1A",
    "dim": "#515351",
    "muted": "#676A67",
    "accent": "#202120",
    "accent_hi": "#383A37",
    "on_accent": "#FFFFFF",
    "rec": "#AF2D36",
    "rec_bg": "#FCECEE",
    "rec_border": "#F0C5CA",
    "cyan": "#1C746A",
    "green": "#26714C",
    "amber": "#87590D",
    "row_alt": "#FAFAF9",
}

DARK = {
    "bg": "#171917",
    "rail": "#1B1D1B",
    "surface": "#202220",
    "surface2": "#232523",
    "surface3": "#2C2F2C",
    "border": "#333632",
    "border_hi": "#50534E",
    "text": "#F1F2EE",
    "dim": "#C0C2BB",
    "muted": "#A6AAA2",
    "accent": "#F1F2EE",
    "accent_hi": "#FFFFFF",
    "on_accent": "#191A19",
    "rec": "#FF969D",
    "rec_bg": "#3B2528",
    "rec_border": "#5B3439",
    "cyan": "#80CFBE",
    "green": "#8AC5A4",
    "amber": "#E9B95E",
    "row_alt": "#222422",
}

PALETTES = {"light": LIGHT, "dark": DARK}
DEFAULT_MODE = "light"
THEME_MODES = {"light": "浅色模式", "dark": "深色模式", "system": "跟随系统"}

FONT_STACK = ('"Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", '
              '"PingFang SC", "Noto Sans CJK SC", sans-serif')   # 三个系统各挑一个，缺了往后退
MONO_STACK = '"Cascadia Mono", "Consolas", "JetBrains Mono", monospace'

PANEL_RADIUS = 12
CONTROL_RADIUS = 8
HEADER_HEIGHT = 42
TABLE_ROW_HEIGHT = 37

KIND_LABELS = {
    "chat": "弹幕", "emoji": "表情", "gift": "礼物", "member": "进场",
    "social": "关注", "like": "点赞", "user_seq": "在线", "stats": "统计",
    "control": "状态", "fansclub": "粉丝团", "room_notice": "公告",
}


_current = DEFAULT_MODE


def system_mode() -> str:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if app is not None and app.styleHints().colorScheme() == Qt.ColorScheme.Dark:
        return "dark"
    return DEFAULT_MODE


def _resolve_mode(mode: str) -> str:
    if mode == "system":
        return system_mode()
    return mode if mode in PALETTES else DEFAULT_MODE


def set_mode(mode: str) -> None:
    """记住当前主题，控件里那些没法用 QSS 表达的颜色要按它取。"""
    global _current
    _current = _resolve_mode(mode)


def current() -> str:
    return _current


def palette(mode: str = "") -> dict:
    return PALETTES[_resolve_mode(mode) if mode else _current]


def kind_colors(mode: str = "") -> dict:
    p = palette(mode)
    return {
        "chat":        p["text"],
        "emoji":       p["text"],
        "gift":        p["rec"],
        "social":      p["cyan"],
        "member":      p["muted"],
        "like":        p["muted"],
        "control":     p["amber"],
        "fansclub":    p["amber"],
        "stats":       p["muted"],
        "user_seq":    p["muted"],
        "room_notice": p["dim"],
    }


_QSS = """
* {
    font-family: %(font)s;
    font-size: 14px;
    letter-spacing: 0.28px;
}
/* 只给顶层容器上底色。给 QWidget 设 background 会让卡片里的每个 label
   都画一块窗口底色的方块，看起来到处是补丁。 */
QWidget { color: %(text)s; }
QMainWindow, #root { background: %(bg)s; }
QLabel { background: transparent; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }
#settingsHost { background: transparent; }
#updateDot { background: %(accent)s; border-radius: 3px; }
QDialog { background: %(bg)s; }
QDialog#closeDialog { background: transparent; }
#dialogDescription { color: %(dim)s; }
QToolTip {
    background: %(surface)s;
    color: %(text)s;
    border: 1px solid %(border_hi)s;
    border-radius: %(control_radius)dpx;
    padding: 5px 8px;
}

/* ---------- 导航与工作区 ---------- */
#sidebar {
    background: %(rail)s;
    border-right: 1px solid %(border)s;
}
#settingsNav {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: %(panel_radius)dpx;
}
QToolButton#captionButton, QToolButton#captionClose {
    background: transparent;
    border: 1px solid transparent;
    border-radius: %(control_radius)dpx;
    padding: 0;
}
QToolButton#captionButton:hover { background: %(surface3)s; }
QToolButton#captionClose:hover { background: %(rec_bg)s; border-color: %(rec_border)s; }
QToolButton#captionButton:focus, QToolButton#captionClose:focus { border-color: %(border_hi)s; }
#brandName { font-size: 19px; font-weight: 650; letter-spacing: 0.05px; }
#pageTitle { font-size: 28px; font-weight: 600; letter-spacing: 0.65px; }
#dialogTitle { font-size: 22px; font-weight: 600; letter-spacing: 0.45px; }
#dialogFooter {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: %(panel_radius)dpx;
}
QToolButton#navItem {
    background: transparent;
    border: 1px solid transparent;
    border-radius: %(control_radius)dpx;
    color: %(dim)s;
    padding: 0 8px;
    font-weight: 500;
}
QToolButton#navItem:hover {
    background: %(surface2)s;
    color: %(text)s;
}
QToolButton#navItem:checked {
    background: %(surface3)s;
    color: %(text)s;
}
QToolButton#navItem:focus { border-color: %(border_hi)s; }
QToolButton#navItem::menu-indicator {
    image: url("%(chevron_down)s");
    subcontrol-origin: padding;
    subcontrol-position: right center;
    right: 2px;
    width: 14px;
    height: 14px;
}
QToolButton#navItem[iconOnly="true"]::menu-indicator { image: none; }
#emptyMonitorMark {
    background: %(surface2)s; border: 1px solid %(border)s; border-radius: %(panel_radius)dpx;
}
#monitorEmpty { color: %(dim)s; font-size: 17px; font-weight: 500; }

QPushButton#sectionLink {
    background: transparent;
    border: 1px solid transparent;
    color: %(dim)s;
    padding: 9px 12px;
    text-align: left;
    font-weight: 400;
}
QPushButton#sectionLink:hover {
    color: %(text)s;
    background: %(surface2)s;
}
QPushButton#sectionLink:checked {
    color: %(text)s;
    background: %(surface3)s;
    font-weight: 600;
}
QPushButton#sectionLink:focus { border-color: %(border_hi)s; }

/* ---------- 输入 ---------- */
QLineEdit {
    background: %(surface2)s;
    border: 1px solid %(border)s;
    border-radius: %(control_radius)dpx;
    padding: 9px 14px;
    selection-background-color: %(accent)s;
    selection-color: %(on_accent)s;
}
QLineEdit:focus  { border: 1px solid %(accent)s; background: %(surface)s; }
QLineEdit:disabled { color: %(muted)s; background: %(surface3)s; }
QLineEdit#roomInput { background: %(surface)s; }

QComboBox, QAbstractSpinBox {
    background: %(surface2)s;
    border: 1px solid %(border)s;
    border-radius: %(control_radius)dpx;
    padding: 8px 12px;
    min-height: 18px;
}
QComboBox:hover, QAbstractSpinBox:hover { border-color: %(border_hi)s; }
QComboBox:focus, QComboBox:on, QAbstractSpinBox:focus { border-color: %(accent)s; }
QComboBox:disabled, QAbstractSpinBox:disabled { color: %(muted)s; background: %(surface3)s; }
QComboBox { padding-right: 28px; combobox-popup: 0; }
QComboBox#chatFilter { font-size: 13px; padding: 5px 27px 5px 10px; }
QComboBox::drop-down { subcontrol-origin: padding; border: none; width: 24px; }
QComboBox::down-arrow { image: url("%(chevron_down)s"); width: 16px; height: 16px; }
QMenu {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: %(panel_radius)dpx;
    padding: 4px;
    menu-scrollable: 1;
}
QAbstractSpinBox { padding-right: 25px; }
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {
    subcontrol-origin: border;
    width: 23px;
    border: none;
    background: transparent;
}
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {
    background: %(surface3)s;
}
QAbstractSpinBox::up-button { border-top-right-radius: %(control_inner_radius)dpx; }
QAbstractSpinBox::down-button { border-bottom-right-radius: %(control_inner_radius)dpx; }
QAbstractSpinBox::up-arrow { image: url("%(chevron_up)s"); width: 15px; height: 15px; }
QAbstractSpinBox::down-arrow { image: url("%(chevron_down)s"); width: 15px; height: 15px; }

/* ---------- 按钮 ---------- */
QPushButton {
    background: %(surface2)s;
    border: 1px solid %(border)s;
    border-radius: %(control_radius)dpx;
    min-height: 17px;
    padding: 8px 14px;
    font-weight: 500;
}
QPushButton:hover   { background: %(surface3)s; border-color: %(border_hi)s; }
QPushButton:pressed { background: %(border)s; }
QPushButton:disabled { color: %(muted)s; background: %(surface3)s; }

QPushButton#primary {
    background: %(accent)s;
    border: 1px solid %(accent)s;
    color: %(on_accent)s;
    font-weight: 600;
}
QPushButton#primary:hover   { background: %(accent_hi)s; }
QPushButton#primary:pressed { background: %(accent_hi)s; }
QPushButton#primary:disabled, QPushButton#stopBtn:disabled {
    background: %(surface2)s; border-color: %(border)s; color: %(muted)s;
}
QPushButton:focus { border-color: %(dim)s; }

QPushButton#stopBtn {
    background: %(surface)s;
    border: 1px solid %(border_hi)s;
    color: %(rec)s;
}
QPushButton#stopBtn:hover { background: %(rec_bg)s; border-color: %(rec_border)s; }

QPushButton#ghost {
    background: transparent;
    border: 1px solid %(border)s;
    padding: 8px 13px;
}
QPushButton#ghost:hover { background: %(surface2)s; }
QPushButton#ghost:disabled { color: %(muted)s; background: %(surface2)s; border-color: %(border)s; }
QPushButton::menu-indicator {
    image: url("%(chevron_down)s");
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 13px;
    height: 13px;
    right: 4px;
}
QMenu::item { padding: 8px 22px 8px 12px; border-radius: %(control_radius)dpx; }
QMenu::item:selected { background: %(surface3)s; color: %(text)s; }
QMenu::item:disabled { color: %(muted)s; }
QMenu::separator { height: 1px; margin: 4px; background: %(border)s; }
QMenu#themeMenu::item { padding-left: 30px; }
QMenu#themeMenu::indicator { width: 14px; height: 14px; left: 8px; }
QMenu#themeMenu::indicator:checked { image: url("%(menu_check)s"); }
QMenu#themeMenu::indicator:unchecked { image: none; }

/* ---------- 卡片 ---------- */
#card {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: %(panel_radius)dpx;
}
#cardTitle {
    color: %(text)s;
    font-size: 15px;
    font-weight: 600;
    letter-spacing: 0.4px;
}
#nickname   { font-size: 22px; font-weight: 600; }
#roomTitle  { color: %(dim)s; font-size: 14px; }
#hint       { color: %(muted)s; font-size: 13px; }
#sep        { background: %(border)s; }
#roomCount {
    color: %(dim)s;
    background: %(surface2)s;
    border-radius: %(control_radius)dpx;
    font-size: 12px;
    padding: 4px 7px;
}
#roomSummary { color: %(dim)s; font-size: 13px; }
#roomElapsed, #rowMeta {
    color: %(muted)s;
    font-family: %(mono)s;
    font-size: 12px;
    letter-spacing: 0;
}

#statTile {
    background: %(surface2)s;
    border-radius: %(control_radius)dpx;
}
#statValue { font-size: 21px; font-weight: 600; }
#fieldLabel { color: %(dim)s; }
#rowName { font-size: 14px; font-weight: 600; }
#statLabel { color: %(muted)s; font-size: 12px; }

#pillLive {
    background: rgba(18, 148, 90, 0.12);
    color: %(green)s;
    border-radius: %(control_radius)dpx; padding: 2px 8px;
    font-size: 12px; font-weight: 500;
}
#pillOff {
    background: %(surface3)s;
    color: %(muted)s;
    border-radius: %(control_radius)dpx; padding: 2px 8px;
    font-size: 12px; font-weight: 500;
}
#pillRec {
    background: %(rec_bg)s;
    color: %(rec)s;
    border-radius: %(control_radius)dpx; padding: 2px 8px;
    font-size: 12px; font-weight: 500;
}
#pillWait {
    background: rgba(180, 112, 11, 0.12);
    color: %(amber)s;
    border-radius: %(control_radius)dpx; padding: 2px 8px;
    font-size: 12px; font-weight: 500;
}
#pillError {
    background: %(rec_bg)s;
    color: %(rec)s;
    border-radius: %(control_radius)dpx; padding: 2px 8px;
    font-size: 12px; font-weight: 500;
}

/* ---------- 房间列表 ---------- */
QListWidget {
    background: transparent;
    border: none;
    outline: none;
}
#roomList::item {
    background: transparent;
    border: 1px solid transparent;
    border-radius: %(control_radius)dpx;
    margin: 0 0 4px 0;
}
#roomList::item:hover {
    background: %(surface2)s;
}
#roomList::item:selected {
    background: %(surface3)s;
    border: 1px solid %(border_hi)s;
}
#roomList QLabel#pillRec, #roomList QLabel#pillOff,
#roomList QLabel#pillWait, #roomList QLabel#pillError {
    background: transparent;
    padding: 0;
}

/* 文件列表是紧凑的纯文本行，不要房间列表那种大卡片外框 */
#filesList { background: transparent; }
#filesList::item {
    background: transparent;
    border: none;
    border-radius: 0;
    margin: 0;
    padding: 5px 3px;
    color: %(dim)s;
    font-size: 13px;
}
#filesList::item:hover, #filesList::item:selected {
    background: transparent; border: none; color: %(text)s;
}

#preview {
    background: #101215;
    border: 1px solid %(border)s;
    border-radius: %(control_radius)dpx;
    color: %(muted)s;
}

/* ---------- 勾选 ---------- */
QCheckBox { spacing: 9px; }
QCheckBox::indicator {
    width: 16px; height: 16px;
    border-radius: 5px;
    border: 1px solid %(border_hi)s;
    background: %(surface)s;
}
QCheckBox::indicator:hover   { border-color: %(dim)s; }
QCheckBox::indicator:checked {
    background: %(accent)s; border-color: %(accent)s; image: url("%(check)s");
}
QCheckBox:disabled { color: %(muted)s; }

/* ---------- 标签页 ---------- */
QTabWidget::pane { border: none; background: transparent; }
QTabBar::tab {
    background: transparent;
    color: %(muted)s;
    padding: 7px 13px;
    margin: 0 4px 6px 0;
    border-radius: %(control_radius)dpx;
    font-weight: 500;
}
QTabBar::tab:hover    { color: %(dim)s; }
QTabBar::tab:selected { background: %(surface3)s; color: %(text)s; font-weight: 600; }

/* ---------- 表格 ---------- */
QTableView {
    background: %(surface)s;
    border: none;
    gridline-color: transparent;
    selection-background-color: %(surface3)s;
    selection-color: %(text)s;
    alternate-background-color: %(row_alt)s;
    outline: none;
}
QTableView::item { padding: 6px 10px; border: none; }
QHeaderView::section {
    background: %(surface)s;
    color: %(muted)s;
    border: none;
    border-bottom: 1px solid %(border)s;
    padding: 9px 10px;
    font-size: 13px;
    font-weight: 500;
}
#liveChat {
    border: 1px solid %(border)s;
    border-radius: %(control_radius)dpx;
}
#liveChat QHeaderView::section {
    background: %(surface2)s;
    padding: 8px 9px;
}

QPlainTextEdit {
    background: %(surface)s;
    border: none;
    color: %(text)s;
    font-family: %(mono)s;
    font-size: 13px;
    padding: 8px;
    letter-spacing: 0;
}
#logView {
    background: %(surface2)s;
    border: 1px solid %(border)s;
    border-radius: %(control_radius)dpx;
    padding: 12px;
}

#replayVideo { background: #161716; border-radius: %(control_radius)dpx; }
#replayChat {
    background: %(surface2)s;
    border: 1px solid %(border)s;
    border-radius: %(control_radius)dpx;
    font-family: %(font)s;
    font-size: 14px;
    letter-spacing: 0.28px;
}
QSlider::groove:horizontal { height: 4px; border-radius: 2px; background: %(border_hi)s; }
QSlider::sub-page:horizontal { background: %(accent)s; border-radius: 2px; }
QSlider::handle:horizontal {
    background: %(accent)s; width: 12px; margin: -4px 0; border-radius: 6px;
}

QProgressBar {
    background: %(surface2)s; border: none; border-radius: 4px;
}
QProgressBar::chunk { background: %(accent)s; border-radius: 4px; }

/* ---------- 滚动条 ---------- */
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 2px 2px 0; }
QScrollBar::handle:vertical {
    background: %(border_hi)s; border-radius: 5px; min-height: 32px;
}
QScrollBar::handle:vertical:hover { background: %(muted)s; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0 2px 2px 2px; }
QScrollBar::handle:horizontal {
    background: %(border_hi)s; border-radius: 5px; min-width: 32px;
}
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

/* 分隔条只在这里定颜色。宽度必须用 setHandleWidth() 设 —— QSS 的 width
   对 QSplitter::handle 不生效，写在这里会误以为留了间距，实际是 0。 */
QSplitter::handle { background: transparent; }
QSplitter::handle:hover { background: %(border)s; }
"""


def _control_icons(mode: str) -> dict[str, str]:
    """生成跟随主题的对勾和箭头，供 Qt 样式表使用。"""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF

    colors = palette(mode)
    icons = {}
    check = ((3.5, 8.2), (6.6, 11.3), (12.5, 4.8))
    for name, color, points in (
        ("check", colors["on_accent"], check),
        ("menu_check", colors["text"], check),
        ("chevron_down", colors["dim"], ((4.5, 6.5), (8, 10), (11.5, 6.5))),
        ("chevron_up", colors["dim"], ((4.5, 9.5), (8, 6), (11.5, 9.5))),
    ):
        path = Path(tempfile.gettempdir()) / f"streamrec_{mode}_{name}.png"
        pix = QPixmap(32, 32)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.scale(2, 2)
        pen = QPen(QColor(color), 1.85)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))
        painter.end()
        icons[name] = path.as_posix() if pix.save(str(path)) else ""
    return icons


def stylesheet(mode: str = "") -> str:
    mode = _resolve_mode(mode) if mode else _current
    icons = _control_icons(mode)
    values = dict(palette(mode), font=FONT_STACK, mono=MONO_STACK,
                  panel_radius=PANEL_RADIUS, control_radius=CONTROL_RADIUS,
                  control_inner_radius=CONTROL_RADIUS - 1, **icons)
    return _QSS % values
