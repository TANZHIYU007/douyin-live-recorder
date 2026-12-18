"""主窗口：左侧监测列表，右侧选中房间的预览和弹幕。

线程模型：
  * 每个房间一个 Recorder 线程（manager.py），所有房间共用一个 Chromium；
  * 弹幕先进各房间自己的队列，由 UI 计时器按批取走 —— 高频房间每秒几十条，
    逐条发信号会把事件循环压垮；
  * 一次性结果（解析房间号、头像下载完）走 Qt 信号，跨线程由 Qt 排队投递。
"""

from __future__ import annotations

import logging
import sys
import threading
from collections import deque
from dataclasses import asdict, replace
from pathlib import Path
from typing import Dict, List, Optional

import requests
from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QFont
from PySide6.QtWidgets import (QApplication, QBoxLayout, QButtonGroup, QFrame, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QSizePolicy,
                               QScrollArea, QSplitter, QStackedWidget, QTabWidget,
                               QTableView, QToolButton, QVBoxLayout, QWidget, QFileDialog)

from .. import APP_NAME, APP_TITLE
from .. import room as room_mod
from .. import paths, runtime, subtitle, update_install, video
from ..manager import PROCESSING, RECORDING, RoomManager
from ..processing import PostProcessQueue
from ..recorder import Options
from ..utils import (UA, add_rotating_file_log, clock, log_dir,
                     quiet_noisy_loggers, setup_console)
from ..utils import human_size as _human
from . import theme
from .chrome import CloseDialog, WorkspaceWindow
from .first_run import ensure_runtime
from .icons import app_icon, app_pixmap, navigation_icon
from .library import RecordingLibraryPage
from .logs import LogPage, QueueLogHandler
from .preview_feed import PreviewFeed
from .room_details import RoomDetailsDialog
from .settings import AppSettings, RoomProfileDialog, SettingsForm
from .tray import Tray
from .updates import UpdateController
from .widgets import (Card, ComboBox, DanmakuModel, ElidedLabel, KindFilter, PopupMenu, PreviewView,
                      RoomHeader, RoomRow, SectionHeading, separator)

log = logging.getLogger("ui")

# 弹幕面板的显示档位，只影响看什么，不影响存什么
VIEW_FILTERS = [
    {"chat", "emoji"},
    {"chat", "emoji", "gift", "social", "fansclub"},
    None,
]

SPLIT_GAP = 16
SIDEBAR_BREAKPOINT = 1140
PREVIEW_BREAKPOINT = 650
MIN_TABLE_WIDTH = 326
VIDEO_HELP = ("选中正在录制的房间可预览直播画面。"
              "可在设置中的「预览」调整画面清晰度、帧率和显示开关。")
CHAT_HELP = ("「聊天与互动」包含聊天、表情、礼物、关注和粉丝团。"
             "要选择写入哪些事件，请到设置中的「记录哪些事件」。")


def fit_window_dimensions(available_width: int,
                          available_height: int) -> tuple[int, int, int, int]:
    """按屏幕工作区算出宽、高和最小宽高，供窗口与兼容性测试共用。"""
    width = min(max(640, min(1320, available_width - 40)), available_width)
    height = min(max(480, min(860, available_height - 40)), available_height)
    return width, height, min(940, width), min(560, height)


class Bridge(QObject):
    """一次性事件的信号出口，可以从任意线程 emit。"""

    room_resolved = Signal(str, object, bool)  # 房间号、房间信息、是否手动添加
    resolve_failed = Signal(str)
    avatar_ready = Signal(str, bytes)


class _DetailsPanel(QWidget):
    width_changed = Signal(int)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.width_changed.emit(event.size().width())


class _PageHeaders(QStackedWidget):
    """页眉只为当前页的工具留出空间。"""

    def sizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.sizeHint() if page is not None else QSize()

    def minimumSizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else QSize()


class MainWindow(WorkspaceWindow):
    def __init__(self):
        super().__init__()
        self.settings = AppSettings.load()
        theme.set_mode(self.settings.theme)

        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(app_icon())
        self._fit_to_screen()

        self.bridge = Bridge()
        self.log_handler = QueueLogHandler()
        logging.getLogger().addHandler(self.log_handler)

        self.post_queue = PostProcessQueue()
        self.manager = self._make_manager()
        self.selected: Optional[str] = None
        self.rows: Dict[str, RoomRow] = {}
        self.items: Dict[str, QListWidgetItem] = {}
        self.feeds: Dict[str, deque] = {}       # rid -> 界面这边留的弹幕历史
        self.avatars: Dict[str, bytes] = {}
        self.preview_feed = PreviewFeed(self)
        self._ffmpeg = ""
        self.room_details: RoomDetailsDialog | None = None
        self.settings_form: SettingsForm | None = None
        self._settings_entry: dict = {}

        # 上一次看到的状态，用来认出「开播了」和「收工了」这两个瞬间
        self._room_states: Dict[str, str] = {}
        # 录制中最后一次看到的时长和大小 —— 收工通知要报这两个数，
        # 而那时候 recorder 已经把状态清掉了
        self._last_take: Dict[str, tuple] = {}
        self._quitting = False
        self._retiring = []
        self.updates = UpdateController(self.settings, self, busy=self._update_busy)

        self._build()
        self._connect()
        self._apply_view_filter()
        self.tray = self._make_tray()
        self.updates.changed.connect(self._show_update_badge)
        self.updates.restart.connect(self._install_update)
        self._show_update_badge()

        self.tick = QTimer(self)
        self.tick.timeout.connect(self._on_tick)
        self.tick.start(120)

        for rid in self.settings.rooms:
            self._add_room(rid, start=False)
        if self.settings.rooms:
            threading.Thread(target=self._refresh_saved_rooms,
                             args=(list(self.settings.rooms),),
                             name="ui-restore", daemon=True).start()
        self._log(f"{APP_NAME} 已就绪。")

    def _fit_to_screen(self) -> None:
        """在小屏和高缩放笔记本上也保证整个主窗口可见。"""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            self.resize(1320, 860)
            self.setMinimumSize(940, 560)
            return
        available = screen.availableGeometry()
        width, height, minimum_width, minimum_height = fit_window_dimensions(
            available.width(), available.height())
        self.setMinimumSize(minimum_width, minimum_height)
        self.resize(width, height)

    # -- 组装 -------------------------------------------------------------

    def _login_dir(self) -> str:
        return str(paths.app_data_dir() / "chrome-data") if self.settings.keep_login else ""

    def _make_manager(self) -> RoomManager:
        return RoomManager(self._make_options, headless=not self.settings.headful,
                           user_data_dir=self._login_dir(), post_queue=self.post_queue)

    def _sync_browser(self) -> None:
        if not any(entry.active for entry in self._retiring):
            self.manager.configure_browser(headless=not self.settings.headful,
                                           user_data_dir=self._login_dir())

    def _make_options(self, web_rid: str) -> Options:
        s = self.settings.effective_for(web_rid)
        return Options.from_mapping(
            asdict(s),
            target=web_rid,
            out_dir=Path(s.out_dir),
            segment_seconds=s.segment_minutes * 60,
            kinds=tuple(s.kinds),
            show_console=False,
            headless=not s.headful,
            watch=True,                 # 监测列表天然就是守候模式
        )

    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_sidebar())

        body = QWidget()
        layout = QVBoxLayout(body)
        self.workspace_layout = layout
        monitor_toolbar = self._build_toolbar()

        self.workspace_split = QSplitter(Qt.Horizontal)
        self.workspace_split.setChildrenCollapsible(False)
        self.workspace_split.setHandleWidth(SPLIT_GAP)
        self.rooms_card = self._build_left()
        self.workspace_split.addWidget(self.rooms_card)
        self.workspace_split.addWidget(self._build_right())
        self.workspace_split.setStretchFactor(0, 0)
        self.workspace_split.setStretchFactor(1, 1)
        self.workspace_split.setSizes([252, 800])
        layout.addWidget(self.workspace_split, 1)
        viewport = QScrollArea()
        viewport.setFrameShape(QFrame.NoFrame)
        viewport.setWidgetResizable(True)
        viewport.setWidget(body)
        self.monitor_page = viewport
        self.log_page = LogPage()
        self.library_page = RecordingLibraryPage(self.settings, self.post_queue)
        self.settings_page = QWidget()
        self.settings_layout = QVBoxLayout(self.settings_page)

        self.workspace = QStackedWidget()
        self.page_headers = _PageHeaders()
        pages = (
            (self.monitor_page, monitor_toolbar, "直播监测"),
            (self.library_page, self.library_page.toolbar, "录像库"),
            (self.log_page, self.log_page.toolbar, "运行日志"),
            (self.settings_page, self._build_settings_toolbar(), "设置"),
        )
        self.page_titles = [title for _page, _toolbar, title in pages]
        for page, toolbar, _title in pages:
            self.workspace.addWidget(page)
            self.page_headers.addWidget(toolbar)
        self.page_headers.currentChanged.connect(self.page_headers.updateGeometry)

        header = QWidget()
        header.setProperty("captionDrag", True)
        self.page_title = SectionHeading(self.page_titles[0], style="pageTitle")
        self.page_title.setFixedHeight(theme.HEADER_HEIGHT)
        self.header_layout = QGridLayout(header)
        self.header_layout.setHorizontalSpacing(14)
        self.header_layout.setVerticalSpacing(10)
        self.header_layout.setColumnStretch(1, 1)
        self.header_layout.addWidget(self.page_title, 0, 0, Qt.AlignLeft | Qt.AlignVCenter)
        self.header_layout.addWidget(self.build_caption(), 0, 2, Qt.AlignVCenter)
        self._toolbar_stacked = None
        self.workspace.currentChanged.connect(self._sync_page_header)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(header)
        content_layout.addWidget(self.workspace, 1)
        outer.addWidget(content, 1)
        self.setCentralWidget(root)
        self._resize_workspace(self.width())
        self._refresh_counts()

    def _build_sidebar(self) -> QWidget:
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        lay = QVBoxLayout(self.sidebar)
        lay.setContentsMargins(12, 25, 12, 18)
        lay.setSpacing(5)

        brand_host = QWidget()
        brand_host.setProperty("captionDrag", True)
        brand = QHBoxLayout(brand_host)
        brand.setContentsMargins(3, 0, 0, 0)
        brand.setSpacing(8)
        icon = QLabel()
        icon.setFixedSize(34, 34)
        ratio = self.devicePixelRatioF()
        mark = app_pixmap(round(34 * ratio))
        mark.setDevicePixelRatio(ratio)
        icon.setPixmap(mark)
        icon.setAccessibleName(APP_NAME)
        self.brand_name = QLabel(APP_NAME)
        self.brand_name.setObjectName("brandName")
        brand.addWidget(icon)
        brand.addWidget(self.brand_name)
        brand.addStretch(1)
        lay.addWidget(brand_host)
        lay.addSpacing(24)

        self.monitor_btn = self._nav_button("直播监测")
        self.library_btn = self._nav_button("录像库")
        self.logs_btn = self._nav_button("运行日志")
        self.settings_btn = self._nav_button("设置")
        self.update_dot = QFrame(self.settings_btn)
        self.update_dot.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.update_dot.setObjectName("updateDot")
        self.update_dot.setFixedSize(6, 6)
        self.update_dot.hide()
        self.navigation = QButtonGroup(self)
        for button in (self.monitor_btn, self.library_btn, self.logs_btn, self.settings_btn):
            button.setCheckable(True)
            self.navigation.addButton(button)
        self.monitor_btn.setChecked(True)
        for button in (self.monitor_btn, self.library_btn, self.logs_btn):
            lay.addWidget(button)
        lay.addStretch(1)
        lay.addWidget(separator())
        self.theme_btn = self._nav_button(theme.THEME_MODES[self.settings.theme])
        theme_menu = PopupMenu(self.theme_btn)
        theme_menu.setObjectName("themeMenu")
        theme_menu.setMinimumWidth(142)
        theme_group = QActionGroup(theme_menu)
        self.theme_actions = {}
        for mode, label in theme.THEME_MODES.items():
            action = theme_menu.addAction(label)
            action.setData(mode)
            action.setCheckable(True)
            theme_group.addAction(action)
            self.theme_actions[mode] = action
        self.theme_actions[self.settings.theme].setChecked(True)
        theme_group.triggered.connect(self._choose_theme)
        self.theme_btn.setMenu(theme_menu)
        self.theme_btn.setPopupMode(QToolButton.InstantPopup)
        lay.addWidget(self.theme_btn)
        lay.addWidget(self.settings_btn)
        self._sidebar_compact = None
        return self.sidebar

    @staticmethod
    def _nav_button(text: str) -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setObjectName("navItem")
        button.setAccessibleName(text)
        button.setToolTip(text)
        button.setCursor(Qt.PointingHandCursor)
        button.setFixedHeight(42)
        button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        return button

    def _refresh_sidebar_icons(self) -> None:
        colors = theme.palette()
        preference = self.settings.theme
        label = theme.THEME_MODES[preference]
        description = "主题 · " + label
        if preference == "system":
            description += "（当前为%s）" % theme.THEME_MODES[theme.current()]
        self.theme_btn.setText(label)
        self.theme_btn.setToolTip(description)
        self.theme_btn.setAccessibleName(description)
        for button, glyph in (
            (self.monitor_btn, "monitor"), (self.library_btn, "library"),
            (self.logs_btn, "logs"), (self.settings_btn, "settings"),
            (self.theme_btn, preference),
        ):
            spacing = 0 if self._sidebar_compact else 7
            button.setIcon(navigation_icon(glyph, colors["text"], trailing_space=spacing))
            button.setIconSize(QSize(20 + spacing, 20))
        self.add_btn.setIcon(navigation_icon("add", colors["on_accent"]))
        self.settings_undo.setIcon(navigation_icon("undo", colors["dim"]))
        self.empty_mark.setPixmap(navigation_icon("monitor", colors["dim"]).pixmap(24))

    def _resize_workspace(self, width: int) -> None:
        compact = width < SIDEBAR_BREAKPOINT
        if compact != self._sidebar_compact:
            self._sidebar_compact = compact
            self.sidebar.setFixedWidth(64 if compact else 166)
            self.update_dot.move(30 if compact else 122, 8 if compact else 18)
            margin = 16 if compact else 24
            top = 17 if compact else 22
            self.header_layout.setContentsMargins(margin, top, margin, 16)
            for layout in (self.workspace_layout, self.library_page.layout(),
                           self.log_page.layout(), self.settings_layout):
                layout.setContentsMargins(margin, 0, margin, margin)
            self.brand_name.setVisible(not compact)
            style = Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextBesideIcon
            for button in (self.monitor_btn, self.library_btn, self.logs_btn,
                           self.settings_btn, self.theme_btn):
                button.setToolButtonStyle(style)
            self.theme_btn.setProperty("iconOnly", compact)
            self.theme_btn.style().unpolish(self.theme_btn)
            self.theme_btn.style().polish(self.theme_btn)
            self._refresh_sidebar_icons()
        self._position_page_tools(width)

    def _sync_page_header(self, index: int) -> None:
        self.page_title.setText(self.page_titles[index])
        self.page_headers.setCurrentIndex(index)
        self._position_page_tools(self.width())

    def _position_page_tools(self, width: int) -> None:
        stacked = width < 720 and self.workspace.currentWidget() in (self.monitor_page, self.log_page)
        if stacked == self._toolbar_stacked:
            return
        self._toolbar_stacked = stacked
        self.header_layout.removeWidget(self.page_headers)
        if stacked:
            self.header_layout.addWidget(self.page_headers, 1, 0, 1, 3)
        else:
            self.header_layout.addWidget(self.page_headers, 0, 1)
        self.input.setMaximumWidth(520 if stacked else 356)

    def _build_settings_toolbar(self) -> QWidget:
        bar = QWidget()
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.settings_status = ElidedLabel()
        self.settings_status.setObjectName("hint")
        self.settings_status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._status_timer = QTimer(self, singleShot=True, interval=2200)
        self._status_timer.timeout.connect(self.settings_status.clear)
        self.settings_undo = QPushButton("撤销修改")
        self.settings_undo.setObjectName("ghost")
        self.settings_undo.setIconSize(QSize(17, 17))
        self.settings_undo.setCursor(Qt.PointingHandCursor)
        self.settings_undo.setToolTip("恢复到本次进入设置时的选项")
        self.settings_undo.setEnabled(False)
        self.settings_undo.clicked.connect(self._undo_settings)
        row.addWidget(self.settings_status, 1)
        row.addWidget(self.settings_undo)
        return bar

    def _build_toolbar(self) -> QWidget:
        bar = QWidget()
        add_room = QHBoxLayout(bar)
        add_room.setContentsMargins(0, 0, 0, 0)
        add_room.setSpacing(8)
        add_room.addStretch()
        self.input = QLineEdit()
        self.input.setPlaceholderText("输入抖音直播间号或链接")
        self.input.setObjectName("roomInput")
        self.input.setAccessibleName("直播间地址")
        self.input.setMinimumWidth(180)
        self.input.setMaximumWidth(356)
        self.input.setFixedHeight(theme.HEADER_HEIGHT)
        self.input.setClearButtonEnabled(True)
        add_room.addWidget(self.input, 1)

        self.add_btn = QPushButton("添加房间")
        self.add_btn.setObjectName("primary")
        self.add_btn.setMinimumWidth(112)
        self.add_btn.setIconSize(QSize(17, 17))
        self.add_btn.setFixedHeight(theme.HEADER_HEIGHT)
        self.add_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.add_btn.setCursor(Qt.PointingHandCursor)
        add_room.addWidget(self.add_btn)
        return bar

    def _build_left(self) -> QWidget:
        panel = Card()
        panel.setMinimumWidth(204)
        panel.setMaximumWidth(360)
        panel.layout().setContentsMargins(14, 15, 14, 14)
        lay = panel.body

        head = QHBoxLayout()
        title = SectionHeading("房间列表")
        self.count_label = QLabel("0 个")
        self.count_label.setObjectName("roomCount")
        head.addWidget(title, 1)
        head.addWidget(self.count_label, 0, Qt.AlignVCenter)
        lay.addLayout(head)
        lay.addWidget(separator())

        self.room_list = QListWidget()
        self.room_list.setObjectName("roomList")
        self.room_list.setAccessibleName("监测房间")
        self.room_list.setSelectionMode(QListWidget.SingleSelection)
        self.room_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.room_list.setSpacing(0)

        lay.addWidget(self.room_list, 1)

        lay.addWidget(separator())
        self.summary = ElidedLabel("录制中 0 个")
        self.summary.setObjectName("roomSummary")
        lay.addWidget(self.summary)
        batch = QHBoxLayout()
        batch.setSpacing(8)
        self.start_all_btn = QPushButton("全部开始")
        self.start_all_btn.setObjectName("ghost")
        self.stop_all_btn = QPushButton("全部停止")
        self.stop_all_btn.setObjectName("stopBtn")
        for button in (self.start_all_btn, self.stop_all_btn):
            button.setFixedHeight(36)
            button.setCursor(Qt.PointingHandCursor)
            batch.addWidget(button, 1)
        lay.addLayout(batch)
        return panel

    def _build_room_actions(self) -> QHBoxLayout:
        self.toggle_btn = QPushButton("开始")
        self.toggle_btn.setObjectName("primary")
        self.toggle_btn.setFixedHeight(40)
        self.toggle_btn.setMinimumWidth(76)
        self.toggle_btn.setEnabled(False)
        self.toggle_btn.setAccessibleName("开始或停止选中的房间")
        self.details_btn = QPushButton("详情")
        self.details_btn.setObjectName("ghost")
        self.details_btn.setFixedHeight(40)
        self.details_btn.setEnabled(False)
        self.details_btn.setAccessibleName("房间详情")
        self.details_btn.setToolTip("查看房间号、在线人数、本场写入量及文件。")
        self.more_btn = QPushButton("更多")
        self.more_btn.setObjectName("ghost")
        self.more_btn.setFixedHeight(40)
        self.more_btn.setMinimumWidth(70)
        self.more_btn.setAccessibleName("房间与文件操作")
        self.open_action = QAction("打开录制目录", self)
        self.profile_action = QAction("此主播的录制方案…", self)
        self.profile_action.setEnabled(False)
        self.subtitle_action = QAction("补做弹幕版…", self)
        self.remove_action = QAction("移除房间", self)
        self.remove_action.setEnabled(False)
        self._add_room_menu(self.more_btn)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        for button in (self.details_btn, self.more_btn, self.toggle_btn):
            button.setCursor(Qt.PointingHandCursor)
            actions.addWidget(button)
        return actions

    def _add_room_menu(self, button: QPushButton) -> None:
        menu = PopupMenu(button)
        menu.addAction(self.open_action)
        menu.addAction(self.profile_action)
        menu.addAction(self.subtitle_action)
        menu.addSeparator()
        menu.addAction(self.remove_action)
        button.setMenu(menu)

    def _build_right(self) -> QWidget:
        panel = _DetailsPanel()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(SPLIT_GAP)

        self.focus_card = Card()
        self.focus_card.layout().setContentsMargins(18, 16, 18, 16)
        self.room_heading = QBoxLayout(QBoxLayout.LeftToRight)
        self.room_heading.setSpacing(12)
        self.header = RoomHeader()
        self.room_heading.addWidget(self.header, 1)
        self.room_heading.addLayout(self._build_room_actions())
        self.focus_card.body.addLayout(self.room_heading)
        lay.addWidget(self.focus_card)

        self.preview_card = self._build_preview_card()
        self.danmaku_card = self._build_danmaku_card()
        self.lower_split = QSplitter(Qt.Horizontal)
        self.lower_split.setChildrenCollapsible(False)
        self.lower_split.setHandleWidth(SPLIT_GAP)
        self.lower_split.addWidget(self.preview_card)
        self.lower_split.addWidget(self.danmaku_card)
        self.lower_split.setStretchFactor(0, 0)
        self.lower_split.setStretchFactor(1, 1)

        self.detail_tabs = QTabWidget()
        tabs_card = Card()
        tabs_card.body.addWidget(self.detail_tabs, 1)
        self.preview_area = QStackedWidget()
        self.preview_area.addWidget(self.lower_split)
        self.preview_area.addWidget(tabs_card)
        self._compact_preview = False
        self._compact_tab = 0
        self._side_preview_width = 292
        self._preview_aspect = 0.0
        self._shown_previews = (False, False)
        lay.addWidget(self.preview_area, 1)
        self.empty_workspace = Card()
        empty_more = QPushButton("更多")
        empty_more.setObjectName("ghost")
        empty_more.setMinimumWidth(self.more_btn.minimumWidth())
        empty_more.setFixedHeight(self.more_btn.minimumHeight())
        empty_more.setAccessibleName("文件操作")
        empty_more.setCursor(Qt.PointingHandCursor)
        self._add_room_menu(empty_more)
        self.empty_workspace.body.addWidget(empty_more, 0, Qt.AlignRight)
        self.empty_workspace.body.addStretch(1)
        self.empty_mark = QLabel()
        self.empty_mark.setAlignment(Qt.AlignCenter)
        self.empty_mark.setObjectName("emptyMonitorMark")
        self.empty_mark.setFixedSize(56, 56)
        self.empty_workspace.body.addWidget(self.empty_mark, 0, Qt.AlignHCenter)
        empty = QLabel("暂无监测房间")
        empty.setObjectName("monitorEmpty")
        empty.setAlignment(Qt.AlignCenter)
        empty.setWordWrap(True)
        self.empty_workspace.body.addWidget(empty)
        self.empty_workspace.body.addStretch(1)
        lay.addWidget(self.empty_workspace, 1)
        lay.addStretch()

        self.details_panel = panel
        panel.width_changed.connect(self._arrange_details)
        self._arrange_details(panel.width())
        return panel

    def _build_danmaku_card(self) -> Card:
        card = Card()
        self.model = DanmakuModel()
        self.filter = KindFilter()
        self.filter.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setObjectName("liveChat")
        self.table.setAccessibleName("实时弹幕")
        self.table.setModel(self.filter)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(theme.TABLE_ROW_HEIGHT)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.setVerticalScrollMode(QTableView.ScrollPerItem)
        self.table.setWordWrap(False)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.ensurePolished()
        fm = self.table.fontMetrics()
        widths = (
            fm.horizontalAdvance("00:00:00") + 39,
            fm.horizontalAdvance("粉丝团") + 19,
            fm.horizontalAdvance("用户12345") + 20,
        )
        header.setMinimumSectionSize(38)
        for col, width in enumerate(widths):
            header.setSectionResizeMode(col, QHeaderView.Interactive if col == 2
                                        else QHeaderView.Fixed)
            header.resizeSection(col, width)
        header.setSectionResizeMode(3, QHeaderView.Stretch)

        self.view_filter = ComboBox()
        self.view_filter.addItems(["只看聊天", "聊天与互动", "全部事件"])
        self.view_filter.setCurrentIndex(1)
        self.view_filter.setObjectName("chatFilter")
        self.view_filter.setAccessibleName("显示哪些弹幕事件")
        self.view_filter.setToolTip(CHAT_HELP)
        header_widget = QWidget()
        header_widget.setFixedHeight(36)
        heading = QHBoxLayout(header_widget)
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(8)
        self.chat_heading = SectionHeading("实时弹幕")
        heading.addWidget(self.chat_heading)
        heading.addStretch(1)
        heading.addWidget(self.view_filter, 0, Qt.AlignVCenter)
        card.body.addWidget(header_widget)
        card.body.addWidget(self.table, 1)
        return card

    def _build_preview_card(self) -> Card:
        card = Card()
        card.setMinimumWidth(194)
        self.video_heading = SectionHeading("直播画面")
        self.video_heading.setFixedHeight(36)
        card.body.addWidget(self.video_heading)
        self.preview_view = PreviewView()
        card.body.addWidget(self.preview_view, 1)
        return card

    def _arrange_details(self, width: int) -> None:
        heading_direction = QBoxLayout.TopToBottom if width < 526 else QBoxLayout.LeftToRight
        self.room_heading.setDirection(heading_direction)
        show_video, show_chat = self.settings.preview, self.settings.danmaku_preview
        both = show_video and show_chat
        compact = both and width < PREVIEW_BREAKPOINT
        self._arrange_preview(compact)

        policy = self.preview_view.sizePolicy()
        follow_aspect = both and not compact
        if policy.hasHeightForWidth() != follow_aspect:
            policy.setHeightForWidth(follow_aspect)
            self.preview_view.setSizePolicy(policy)
        if not compact:
            self.preview_card.setVisible(show_video)
            self.danmaku_card.setVisible(show_chat)
            if both and self._shown_previews != (show_video, show_chat):
                self._restore_preview_split()
        self._shown_previews = (show_video, show_chat)
        has_room = self.selected is not None
        self.focus_card.setVisible(has_room)
        self.preview_area.setVisible(has_room and (show_video or show_chat))
        self.empty_workspace.setVisible(not has_room)

    def _restore_preview_split(self) -> None:
        width = self._side_preview_width
        rest = max(MIN_TABLE_WIDTH, self.lower_split.width() - width - SPLIT_GAP)
        self.lower_split.setSizes([width, rest])

    def _arrange_preview(self, compact: bool) -> None:
        if self._compact_preview == compact:
            return
        self._compact_preview = compact
        self.video_heading.setVisible(not compact)
        self.chat_heading.setVisible(not compact)
        cards = (self.preview_card, self.danmaku_card)
        for card in cards:
            card.set_embedded(compact)
        if compact:
            sizes = self.lower_split.sizes()
            if len(sizes) == 2 and all(sizes):
                self._side_preview_width = sizes[0]
            self.detail_tabs.addTab(self.preview_card, "直播画面")
            self.detail_tabs.addTab(self.danmaku_card, "实时弹幕")
            self.detail_tabs.setTabToolTip(0, VIDEO_HELP)
            self.detail_tabs.setCurrentIndex(self._compact_tab)
            self.preview_area.setCurrentIndex(1)
        else:
            self._compact_tab = self.detail_tabs.currentIndex()
            for index, card in enumerate(cards):
                self.detail_tabs.removeTab(self.detail_tabs.indexOf(card))
                self.lower_split.insertWidget(index, card)
            self.lower_split.setStretchFactor(0, 0)
            self.lower_split.setStretchFactor(1, 1)
            self.preview_area.setCurrentWidget(self.lower_split)
            self._restore_preview_split()

    def _connect(self) -> None:
        self.add_btn.clicked.connect(self._on_add)
        self.input.returnPressed.connect(self._on_add)
        self.monitor_btn.clicked.connect(self._focus_monitor)
        self.logs_btn.clicked.connect(self._show_logs)
        self.details_btn.clicked.connect(self._open_room_details)
        self._theme_connection = QApplication.styleHints().colorSchemeChanged.connect(
            self._system_theme_changed)
        self.settings_btn.clicked.connect(self._open_settings)
        self.library_btn.clicked.connect(self._open_library)
        self.start_all_btn.clicked.connect(self._start_all)
        self.stop_all_btn.clicked.connect(self._stop_all)
        self.toggle_btn.clicked.connect(self._toggle_selected)
        self.remove_action.triggered.connect(self._remove_selected)
        self.open_action.triggered.connect(self._open_folder)
        self.profile_action.triggered.connect(self._open_profile)
        self.log_page.open_folder.clicked.connect(self._open_log_folder)
        self.subtitle_action.triggered.connect(self._embed_subtitles)
        self.preview_feed.frame.connect(self._on_preview_frame)
        self.room_list.currentItemChanged.connect(self._on_selection)
        self.view_filter.currentIndexChanged.connect(self._apply_view_filter)
        self.bridge.room_resolved.connect(self._on_room_resolved)
        self.bridge.resolve_failed.connect(self._on_resolve_failed)
        self.bridge.avatar_ready.connect(self._on_avatar)

    def _make_tray(self) -> Tray:
        return Tray(self, on_show=self._show_from_tray,
                    on_start_all=self._start_all, on_stop_all=self._stop_all,
                    on_quit=self._quit_from_tray,
                    enabled=self.settings.tray)

    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit_from_tray(self) -> None:
        """从托盘菜单退出程序。"""
        self._quitting = True
        try:
            self._show_from_tray()      # 可能还要弹「有房间在录，确定退出吗」
            self.close()
        finally:
            self._quitting = False

    # -- 房间增删 ---------------------------------------------------------

    def _on_add(self) -> None:
        target = self.input.text().strip()
        if not target:
            self.input.setFocus()
            return
        if not self.add_btn.isEnabled():
            return
        self.add_btn.setEnabled(False)
        self.add_btn.setText("解析中")
        threading.Thread(target=self._resolve_worker, args=(target,),
                         name="ui-resolve", daemon=True).start()

    def _resolve_worker(self, target: str) -> None:
        try:
            sess = room_mod.make_session()
            rid = room_mod.parse_target(target, sess)
            info = room_mod.fetch(rid, sess)
        except Exception as exc:            # noqa: BLE001 - 报给界面
            self.bridge.resolve_failed.emit(str(exc))
            return
        self.bridge.room_resolved.emit(rid, info, True)

    def _on_room_resolved(self, rid: str, info, manual: bool) -> None:
        known = rid in self.rows
        if not manual and not known:
            return
        if manual:
            self.add_btn.setEnabled(True)
            self.add_btn.setText("添加房间")
            self.input.clear()
        self._add_room(rid, info=info, start=manual and not known)
        if manual:
            self._select(rid)
            if not known:
                self._log("已添加房间 %s（%s）" % (rid, info.nickname or "未知"), rid)

    def _on_resolve_failed(self, message: str) -> None:
        self.add_btn.setEnabled(True)
        self.add_btn.setText("添加房间")
        self._log("添加失败：%s" % message)
        QMessageBox.warning(self, APP_NAME, "解析直播间失败：\n%s" % message)

    def _add_room(self, rid: str, info=None, start: bool = False) -> None:
        if start:
            self._sync_browser()
        entry = self.manager.add(rid)
        if info is not None:
            entry.info = info
            if info.avatar and rid not in self.avatars:
                threading.Thread(target=self._avatar_worker, args=(rid, info.avatar),
                                 name="ui-avatar", daemon=True).start()

        if rid in self.rows:
            # 已经在列表里（多半是配置恢复的），只补信息，别再建一行
            if rid == self.selected:
                self._refresh_detail(entry)
            if start:
                entry.start()
            return

        row = RoomRow()
        item = QListWidgetItem(self.room_list)
        item.setData(Qt.UserRole, rid)
        item.setSizeHint(row.sizeHint())
        self.room_list.addItem(item)
        self.room_list.setItemWidget(item, row)
        self.rows[rid] = row
        self.items[rid] = item
        self.feeds[rid] = deque(maxlen=3000)
        self.log_page.register_room(rid, entry.info.nickname if entry.info else "")

        if self.selected is None:
            self._select(rid)
        self._persist_rooms()
        self._refresh_counts()
        if start:
            entry.start()

    def _refresh_saved_rooms(self, rids: List[str]) -> None:
        """配置里恢复的房间只有房间号，后台补一次昵称/头像/开播状态。"""
        sess = room_mod.make_session()
        for rid in rids:
            try:
                info = room_mod.fetch(rid, sess)
            except Exception:               # noqa: BLE001 - 补信息失败无所谓
                continue
            if info.ok:
                self.bridge.room_resolved.emit(rid, info, False)

    def _avatar_worker(self, rid: str, url: str) -> None:
        try:
            resp = requests.get(url, headers={"User-Agent": UA}, timeout=10)
            resp.raise_for_status()
        except requests.RequestException:
            return
        self.bridge.avatar_ready.emit(rid, resp.content)

    def _on_avatar(self, rid: str, data: bytes) -> None:
        self.avatars[rid] = data
        row = self.rows.get(rid)
        if row is not None:
            row.set_avatar(data)
        if rid == self.selected:
            self.header.set_avatar(data)

    def _remove_selected(self) -> None:
        rid = self.selected
        if not rid:
            return
        entry = self.manager.get(rid)
        if entry is not None and entry.active:
            answer = QMessageBox.question(
                self, APP_NAME, "这个房间还在录，确定移除吗？（会先正常收尾）")
            if answer != QMessageBox.Yes:
                return
        self.manager.remove(rid)
        if entry is not None and entry.active:
            self._retiring.append(entry)
        item = self.items.pop(rid, None)
        if item is not None:
            self.room_list.takeItem(self.room_list.row(item))
        self.rows.pop(rid, None)
        self.feeds.pop(rid, None)
        self.avatars.pop(rid, None)
        if self.preview_feed.rid == rid:
            self._stop_preview()
        self._persist_rooms()
        self._refresh_counts()
        self._log("已移除房间 %s" % rid, rid)
        if self.room_list.count() and self.room_list.currentItem() is None:
            self.room_list.setCurrentRow(0)
        if self.selected == rid:
            self._on_selection(self.room_list.currentItem(), None)

    def _persist_rooms(self) -> None:
        self.settings.rooms = [r.web_rid for r in self.manager.rooms()]
        self.settings.save()

    # -- 选择与启停 -------------------------------------------------------

    def _select(self, rid: str) -> None:
        item = self.items.get(rid)
        if item is not None:
            self.room_list.setCurrentItem(item)

    def _on_selection(self, current, _previous) -> None:
        self.selected = current.data(Qt.UserRole) if current is not None else None
        self._arrange_details(self.details_panel.width())
        self._stop_preview()
        self.preview_view.clear_frame("暂无直播画面")
        self.header.clear_avatar()
        entry = self.manager.get(self.selected or "")
        self._refresh_detail(entry)
        data = self.avatars.get(self.selected or "")
        if data:
            self.header.set_avatar(data)
        self._load_danmaku_history()

    def _load_danmaku_history(self) -> None:
        events = self.feeds.get(self.selected or "", ()) if self.settings.danmaku_preview else ()
        self.model.replace(events)
        self.table.scrollToBottom()

    def _room_name(self, entry) -> str:
        if entry.info and entry.info.nickname:
            return entry.info.nickname
        item = self.items.get(entry.web_rid)
        return "房间 %d" % (self.room_list.row(item) + 1) if item is not None else "直播间"

    def _toggle_selected(self) -> None:
        entry = self.manager.get(self.selected or "")
        if entry is None:
            return
        if entry.active:
            entry.stop()
            self._log("正在停止 %s…" % entry.display_name(), entry.web_rid)
        else:
            self._sync_browser()
            entry.start()
            self._log("开始监测 %s" % entry.display_name(), entry.web_rid)

    def _start_all(self) -> None:
        self._sync_browser()
        started = self.manager.start_all()
        self._log("已启动 %d 个房间的监测。" % started if started else "所有房间都已在运行。")

    def _stop_all(self) -> None:
        self.manager.stop_all()
        self._log("正在停止全部房间，等 ffmpeg 收尾…")

    # -- 设置与主题 -------------------------------------------------------

    def _open_room_details(self) -> None:
        entry = self.manager.get(self.selected or "")
        if entry is None:
            return
        dialog = RoomDetailsDialog(entry.web_rid, self._room_name(entry), self)
        self.room_details = dialog
        try:
            self._refresh_detail(entry)
            dialog.exec()
        finally:
            self.room_details = None
            dialog.deleteLater()

    def _open_library(self) -> None:
        self._show_workspace(self.library_page, self.library_btn)

    def _open_profile(self) -> None:
        entry = self.manager.get(self.selected or "")
        if entry is None:
            return
        dialog = RoomProfileDialog(self.settings, entry.web_rid, entry.display_name(), self)
        if dialog.exec() == RoomProfileDialog.Accepted:
            dialog.apply_to(self.settings)
            self.settings.save()
            self._log("%s 的录制方案已保存，停止后重新开始生效。" % entry.display_name(),
                      entry.web_rid)

    def _open_settings(self) -> None:
        if self.workspace.currentWidget() is self.settings_page:
            return
        if self.settings_form is None:
            form = SettingsForm(self.settings, updates=self.updates)
            self.settings_form = form
            form.edited.connect(self._setting_edited)
            form.path_pending.connect(self._refresh_undo)
            self.settings_layout.addWidget(form)
        self._settings_entry = self.settings_form.snapshot()
        self.settings_undo.setEnabled(False)
        self.settings_status.clear()
        self._show_workspace(self.settings_page, self.settings_btn)
        if self.updates.available:
            QTimer.singleShot(0, self.settings_form.update_link.click)

    def _show_update_badge(self) -> None:
        available = self.updates.available
        self.update_dot.setVisible(available)
        self.settings_btn.setToolTip("设置 · 有可用更新" if available else "设置")

    def _update_busy(self) -> bool:
        # 房间从列表移除后，线程仍可能在收尾或提交字幕任务。
        return bool(self.manager.active_count or self._retiring or not self.add_btn.isEnabled()
                    or not self.post_queue.wait_until_idle(timeout=0)
                    or QApplication.activeModalWidget() or QApplication.activePopupWidget())

    def _install_update(self) -> None:
        if self._update_busy():
            return
        if self.settings_form:
            self.settings_form.flush_path()
        if self.settings.save() is False:
            self.updates.message = "设置保存失败，已暂停更新"
            return
        if self.updates.handoff():
            self._quitting = True
            self.close()

    def _refresh_undo(self) -> None:
        form = self.settings_form
        self.settings_undo.setEnabled(form.snapshot() != self._settings_entry
                                      or form.out_edit.text() != self.settings.out_dir)

    def _setting_edited(self, name: str) -> None:
        self._commit_settings({name: self.settings_form.value(name)})

    def _undo_settings(self) -> None:
        self._commit_settings(self._settings_entry, undo=True)

    def _commit_settings(self, values: dict, *, undo: bool = False) -> None:
        """控件只提交自己的字段。撤销一次写入全部改动，并复用相同的运行时联动。"""
        before = replace(self.settings)
        changed = {k: v for k, v in values.items() if getattr(before, k) != v}
        vars(self.settings).update(changed)
        ok = not changed or self.settings.save() is not False
        if not ok:
            vars(self.settings).update({k: getattr(before, k) for k in changed})
            self.theme_actions[before.theme].setChecked(True)
            self._log("设置保存失败，保留原设置。")
        elif changed:
            self._apply_settings(before)

        form = self.settings_form
        if form is not None:
            if undo or not ok:
                form.sync(values)
            else:
                # 事件全不选时回落到默认值，主题还可能从左侧菜单更改。
                form.sync(values.keys() & {"kinds", "theme"})
            self._refresh_undo()
        if self.workspace.currentWidget() is self.settings_page and (changed or undo):
            if ok:
                self.settings_status.setText("已撤销本次修改" if undo else "已自动保存")
            else:
                self.settings_status.setText("保存失败，已保留原设置")
            self._status_timer.start(2200 if ok else 6000)

    def _apply_settings(self, before: AppSettings) -> None:
        if self.settings.auto_check_updates != before.auto_check_updates:
            self.updates.schedule()

        if before.theme != self.settings.theme:
            self._apply_theme(self.settings.theme)

        if before.tray != self.settings.tray:
            self.tray.hide()
            self.tray = self._make_tray()
            app = QApplication.instance()
            if app is not None:
                app.setQuitOnLastWindowClosed(not self.tray.available)
            self._log("托盘图标已%s。" % ("打开" if self.settings.tray else "关闭"))

        if before.verbose_log != self.settings.verbose_log:
            # 只是换个处理器的级别，立刻生效，不用重启
            add_rotating_file_log(self.settings.verbose_log)
            self._log("详细日志已%s。" % ("打开" if self.settings.verbose_log else "关闭"))

        if (before.headful, before.keep_login) != (self.settings.headful, self.settings.keep_login):
            if self.manager.active_count or self._retiring:
                self._log("浏览器选项已改，停止并重新开始后生效。")
            else:
                self._sync_browser()
                self._log("浏览器选项已生效。")
        if (before.preview != self.settings.preview
                or before.danmaku_preview != self.settings.danmaku_preview):
            self._arrange_details(self.details_panel.width())
        if before.danmaku_preview != self.settings.danmaku_preview:
            self._load_danmaku_history()
        if before.preview and not self.settings.preview:
            self._stop_preview()
            self.preview_view.clear_frame("暂无直播画面")
        elif (before.preview_width, before.preview_fps) != (self.settings.preview_width,
                                                           self.settings.preview_fps):
            # 宽度和帧率是 ffmpeg 的启动参数，只能重开一路才生效
            self._stop_preview()
            self.preview_view.clear_frame("正在按新设置重连…")

    def _show_workspace(self, page: QWidget, button: QToolButton) -> None:
        if self.workspace.currentWidget() is self.settings_page and page is not self.settings_page:
            self.settings_form.flush_path()
        if page is not self.monitor_page:
            self._stop_preview()
        button.setChecked(True)
        self.workspace.setCurrentWidget(page)

    def _focus_monitor(self) -> None:
        self._show_workspace(self.monitor_page, self.monitor_btn)
        target = self.room_list if self.rows else self.input
        target.setFocus()

    def _show_logs(self) -> None:
        self.log_page.append_lines(self.log_handler.drain())
        self._show_workspace(self.log_page, self.logs_btn)

    def _choose_theme(self, action: QAction) -> None:
        self._commit_settings({"theme": action.data()})

    def _system_theme_changed(self) -> None:
        if self.settings.theme == "system":
            self._apply_theme("system")

    def _apply_theme(self, mode: str) -> None:
        theme.set_mode(mode)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.stylesheet())
        self.theme_actions[mode].setChecked(True)
        self._refresh_sidebar_icons()
        self.refresh_caption()
        self.preview_view.update()
        self.model.restyle()
        self.header._reset_avatar()
        data = self.avatars.get(self.selected or "")
        if data:
            self.header.set_avatar(data)
        for rid, row in self.rows.items():
            row._reset_avatar()
            if rid in self.avatars:
                row.set_avatar(self.avatars[rid])

    # -- 预览 -------------------------------------------------------------

    def _ensure_ffmpeg(self) -> str:
        if not self._ffmpeg:
            try:
                self._ffmpeg = video.find_ffmpeg()
            except RuntimeError as exc:
                self._log("找不到 ffmpeg：%s" % exc)
        return self._ffmpeg

    def _sync_preview(self, rid: str, entry) -> None:
        """预览只跟着当前选中的房间跑，切走就停，省资源。"""
        want = (self.settings.preview and self.preview_view.isVisible() and not self.isMinimized()
                and entry is not None
                and entry.state == RECORDING and entry.info is not None
                and entry.info.living)
        if not want:
            self._stop_preview()
            # 提示语每次都刷新：只在「刚停掉一路流」时才改的话，切到一个
            # 没在录的房间会留着上一个房间的「正在连接画面…」，看着像卡住了
            self.preview_view.clear_frame(
                "该房间未在录制" if entry is not None else
                "暂无直播画面")
            return
        if self.preview_feed.rid == rid and self.preview_feed.alive:
            return

        self._stop_preview()
        ffmpeg = self._ensure_ffmpeg()
        # 预览刻意拿最低画质：几百 kbps，解码开销可以忽略
        url = entry.info.pick("标清", "flv")
        if not ffmpeg or not url:
            return
        self._sync_preview_target()
        self.preview_feed.start(ffmpeg, url, rid,
                                width=self.settings.preview_width,
                                fps=self.settings.preview_fps)
        self.preview_view.clear_frame("正在连接画面…")

    def _sync_preview_target(self) -> None:
        """告诉解码线程画面最终要多宽，缩放就在它那边顺手做掉。

        算的是物理像素（乘 devicePixelRatio），高分屏上才不会先缩小再放大。
        """
        ratio = self.preview_view.devicePixelRatioF() or 1.0
        width = max(self.preview_view.width(), 240)
        self.preview_feed.set_target_width(int(width * ratio))

    def _on_preview_frame(self, img) -> None:
        """新帧到了就画一次 —— 节奏跟着直播源走，不再受定时器牵制。"""
        if self.settings.preview and self.preview_view.isVisible():
            self.preview_view.show_image(img)
            self._fit_preview_column()

    def _fit_preview_column(self) -> None:
        """按画面比例给预览列分一个合适的宽度。

        横屏（游戏直播）和竖屏（手机直播）差别太大：同样 264px 宽，竖屏高
        470px 刚好，横屏只有 148px，小得看不清。所以让列宽跟着比例走。

        只在比例真的变了才调一次 —— 不是每帧都调，否则用户拖过的分割线会
        被一直覆盖回去。
        """
        aspect = self.preview_view._aspect
        if (self._compact_preview or not self.settings.danmaku_preview
                or abs(aspect - self._preview_aspect) < 0.01):
            return
        self._preview_aspect = aspect

        total = self.lower_split.width()
        avail_h = max(120, self.lower_split.height() - 56)
        want = int(avail_h * aspect) + 32
        share = 0.54 if aspect >= 1.0 else 0.40
        want = min(want, int(total * share), total - MIN_TABLE_WIDTH - SPLIT_GAP)
        want = max(220, want)
        self.lower_split.setSizes([want, max(MIN_TABLE_WIDTH, total - want - SPLIT_GAP)])

    def _stop_preview(self) -> None:
        self.preview_feed.stop()

    # -- 定时刷新 ---------------------------------------------------------

    def _on_tick(self) -> None:
        if self._retiring:
            self._retiring = [entry for entry in self._retiring if entry.active]
        self.log_page.append_lines(self.log_handler.drain())

        # 所有房间的弹幕都要收，不然切回去就断档了
        for entry in self.manager.rooms():
            events = entry.buffer.drain()
            if not events:
                continue
            feed = self.feeds.setdefault(entry.web_rid, deque(maxlen=3000))
            feed.extend(events)
            if entry.web_rid == self.selected and self.settings.danmaku_preview:
                bar = self.table.verticalScrollBar()
                at_bottom = bar.value() == bar.maximum()
                self.model.extend(events)
                if at_bottom:
                    self.table.scrollToBottom()

        self._refresh_rows()

        entry = self.manager.get(self.selected or "")
        self._refresh_detail(entry)
        if self.selected:
            self._sync_preview(self.selected, entry)
        # 画面不在这里取 —— 定时器和直播源的帧间隔对不上，画面节奏会忽快忽
        # 慢，而且同一张图会被反复解码。改由 PreviewFeed 按帧推过来。

    def _refresh_rows(self) -> None:
        recording = 0
        for entry in self.manager.rooms():
            row = self.rows.get(entry.web_rid)
            if row is None:
                continue
            st = entry.status()
            state = entry.state
            if state == RECORDING:
                recording += 1
            row.update_row(self._room_name(entry), state,
                           clock(st.elapsed) if state == RECORDING else "")
            if entry.info and entry.info.nickname:
                self.log_page.register_room(entry.web_rid, entry.info.nickname)
            self._note_state(entry, state, st)

        self._refresh_counts()
        summary = "录制中 %d 个" % recording
        if summary != self.summary.text():
            self.summary.setText(summary)
            self.summary.setToolTip(summary)
        self.tray.set_active(recording > 0, summary)
        entry = self.manager.get(self.selected or "")
        active = bool(entry and entry.active)
        self.toggle_btn.setText("停止" if active else "开始")
        style = "stopBtn" if active else "primary"
        if self.toggle_btn.objectName() != style:
            self.toggle_btn.setObjectName(style)
            self.toggle_btn.style().unpolish(self.toggle_btn)
            self.toggle_btn.style().polish(self.toggle_btn)
        self.toggle_btn.setEnabled(entry is not None)
        self.remove_action.setEnabled(entry is not None)
        self.profile_action.setEnabled(entry is not None)

    def _note_state(self, entry, state: str, st) -> None:
        """认出「开播了」和「收工了」这两个瞬间，该通知就通知。

        守候的意义就是人不用盯着，那这两个时刻就得主动推过来。只在状态真的
        翻转时发 —— 按每 120ms 的刷新频率，少判一下就是刷屏。
        """
        rid = entry.web_rid
        before = self._room_states.get(rid)
        self._room_states[rid] = state

        if state == RECORDING:
            # 收工通知要报时长和大小，而那时 recorder 已经把状态清掉了，
            # 所以趁在录的时候一直记着最后一眼看到的数
            self._last_take[rid] = (st.elapsed, st.total_bytes)

        if before is None or before == state or not self.settings.notify_live:
            return

        name = entry.display_name()
        if state == RECORDING:
            title = (entry.info.title if entry.info else "") or ""
            self.tray.notify("开播了 · %s" % name,
                             (title[:40] + "，已开始录制") if title else "已开始录制")
            self._log("【开播】%s 开始录制" % name, rid)
        elif before == RECORDING:
            elapsed, size = self._last_take.pop(rid, (0.0, 0))
            detail = "本场 %s，%s" % (clock(elapsed), _human(size))
            if state == PROCESSING:
                self.tray.notify("录完了 · %s" % name, detail + "，正在封装弹幕字幕…")
            else:
                self.tray.notify("收工 · %s" % name, detail + "，继续守候下一场")
            self._log("【收工】%s %s" % (name, detail), rid)

    def _refresh_counts(self) -> None:
        count = len(self.rows)
        active = self.manager.active_count
        self.count_label.setText("%d 个" % count)
        self.rooms_card.setVisible(bool(count))
        self.start_all_btn.setEnabled(active < count)
        self.stop_all_btn.setEnabled(active > 0)

    def _refresh_detail(self, entry) -> None:
        self.details_btn.setEnabled(entry is not None)
        if entry is None:
            self.header.show_empty()
            self.toggle_btn.setEnabled(False)
            return
        st = entry.status()
        if st.info is not None and st.info is not entry.info:
            entry.info = st.info
        info = entry.info
        self.header.show_room(self._room_name(entry), info.title if info else "",
                              entry.state, st.elapsed)
        self.header.set_notice(entry.error or st.danmaku_note)
        dialog = self.room_details
        if dialog is not None and dialog.room_id == entry.web_rid:
            dialog.update_recording(info, st)

    def _apply_view_filter(self) -> None:
        self.filter.set_kinds(VIEW_FILTERS[self.view_filter.currentIndex()])
        self.table.scrollToBottom()

    # -- 杂项 -------------------------------------------------------------

    def _embed_subtitles(self) -> None:
        """挑一场历史录像的弹幕文件，加入持久化处理队列。"""
        picked, _ = QFileDialog.getOpenFileName(
            self, "选择要补做弹幕版的录像（选它的 .jsonl 弹幕文件）",
            self.settings.effective_for(self.selected or "").out_dir, "弹幕记录 (*.jsonl)")
        if not picked:
            return
        jsonl = Path(picked)
        videos = subtitle.find_videos(jsonl.with_suffix(""))
        if not videos:
            QMessageBox.warning(self, APP_NAME,
                                "同目录下没找到对应的视频文件：\n%s*" % jsonl.stem)
            return
        from ..profiles import clean_recording
        from ..replay import read_metadata, saved_offsets
        prefix = jsonl.with_suffix("")
        s = replace(self.settings, **clean_recording(read_metadata(prefix).get("recording")))
        try:
            task = self.post_queue.enqueue_subtitles(
                jsonl.with_suffix(""), jsonl, videos,
                saved_offsets(prefix, videos, self.post_queue.latest_for(prefix)),
                style=subtitle.Style.from_options(s),
                replace=s.subtitle_replace,
            )
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, APP_NAME, "加入处理队列失败：\n%s" % exc)
            return
        self._log("已加入处理队列：%s（%d 个片段，任务 %s）"
                  % (jsonl.stem, len(videos), task.id[:8]))

    def _open_folder(self) -> None:
        path = Path(self.settings.effective_for(self.selected or "").out_dir)
        path.mkdir(parents=True, exist_ok=True)
        paths.open_in_file_manager(path)

    def _open_log_folder(self) -> None:
        path = log_dir()
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, "打不开日志目录：\n%s" % exc)
            return
        paths.open_in_file_manager(path)

    def _log(self, text: str, room_id: str = "") -> None:
        log.info("%s", text, extra={"room_id": room_id})

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "header_layout"):
            self._resize_workspace(event.size().width())
            self._sync_preview_target()

    def closeEvent(self, event) -> None:
        if self.settings_form:
            self.settings_form.flush_path()
        active = self.manager.active_count
        if not self._quitting:
            action = self.settings.close_action
            if self.settings.ask_on_close:
                dialog = CloseDialog(self.tray.available, active, self)
                choice = dialog.exec()
                dialog.deleteLater()
                if choice == CloseDialog.Rejected:
                    event.ignore()
                    return
                action = "exit" if choice == CloseDialog.Accepted else "minimize"
            if action == "minimize":
                event.ignore()
                self._stop_preview()
                if self.tray.available:
                    self.hide()
                    self.tray.explain_hidden_once()
                else:
                    self.showMinimized()
                return

        elif active:
            answer = QMessageBox.question(
                self, APP_NAME,
                "还有 %d 个房间在运行，确定退出吗？\n（会先让 ffmpeg 正常收尾）"
                % active)
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        self.updates.shutdown()
        QObject.disconnect(self._theme_connection)
        self.tick.stop()
        self.library_page.shutdown()
        self._stop_preview()
        self.settings.save()
        self.tray.hide()
        self.manager.shutdown(timeout=120)   # 先让所有录制器正常收尾并把任务入队
        # 处理队列已持久化。正在处理的任务最多等两秒；来不及结束就由下次
        # 启动自动恢复，不能为了一个长视频让窗口看起来怎么都关不掉。
        self.post_queue.shutdown(timeout=2)
        if paths.location and paths.location.active != paths.location.selected:
            try:
                self.settings.finish_storage_change()
            except OSError:
                log.exception("切换存储位置失败")
                QMessageBox.warning(self, APP_NAME, "无法切换存储位置，原配置已保留。请检查目标目录权限。")
        logging.getLogger().removeHandler(self.log_handler)
        event.accept()
        # 托盘模式下 quitOnLastWindowClosed 是关掉的（见 main()），
        # 不显式叫一声进程就留在那儿了
        app = QApplication.instance()
        if app is not None:
            app.quit()


def main(argv: Optional[List[str]] = None) -> int:
    setup_console()
    paths.set_app_identity()
    # 根 logger 开到 DEBUG，各处理器自己再挑：界面只要 INFO，日志文件
    # 按「详细日志」这个开关决定要不要收 DEBUG
    logging.basicConfig(level=logging.DEBUG, handlers=[logging.NullHandler()],
                        force=True)
    quiet_noisy_loggers()

    args = list(argv if argv is not None else sys.argv)
    smoke_test = "--smoke-test-gui" in args
    args = [arg for arg in args if arg != "--smoke-test-gui"]
    app = QApplication(args)
    app.setStyle("Fusion")
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setWindowIcon(app_icon())

    saved = AppSettings.load()
    logfile = add_rotating_file_log(saved.verbose_log)
    if logfile:
        logging.getLogger("ui").info("日志写到 %s", logfile)
    theme.set_mode(saved.theme)
    app.setStyleSheet(theme.stylesheet())
    app.setFont(QFont(paths.ui_font(), 9))

    error = ensure_runtime()
    if error:
        QMessageBox.critical(None, APP_NAME, "运行环境准备失败：\n%s" % error)
        return 1
    runtime.apply_env()

    window = MainWindow()
    # 有托盘时窗口可以被收起来，这时候「最后一个窗口没了」不代表该退出；
    # 退出统一由 closeEvent 末尾显式发起
    app.setQuitOnLastWindowClosed(not window.tray.available)
    window.show()
    if not smoke_test:
        folder, failed = update_install.acknowledge_start()
        if folder:
            QTimer.singleShot(5000, lambda: update_install.cleanup(folder))
            if failed:
                window.updates.message = "更新未完成，已恢复原版本"
                window._log(window.updates.message)
        window.updates.schedule()
    if smoke_test:
        # 不是只 import：真正发送鼠标/键盘事件操作主窗口和设置对话框。
        from .smoke import schedule
        schedule(window)
    return app.exec()
