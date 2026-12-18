"""全局设置、设置页面与主播录制方案。

监测列表和设置都存在 paths.app_data_dir()/config.json —— 一个守候型工具
每次启动都要重新加房间是不能忍的。
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import List

from PySide6.QtCore import QObject, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QScrollArea, QSpinBox, QStyle,
                               QStyleOptionFrame, QTabWidget,
                               QVBoxLayout, QWidget)

from .. import paths, runtime, storage
from ..messages import DEFAULT_KINDS, KIND_BY_METHOD
from ..profiles import RECORDING_FIELDS, clean_profiles, clean_recording
from .theme import DEFAULT_MODE, KIND_LABELS, THEME_MODES
from .updates import UpdateCard, UpdateController
from .widgets import Card, ComboBox, ElidedLabel, Field, HelpBadge, fit_dialog_size, separator

log = logging.getLogger("settings")

ALL_KINDS = [k for k in ("chat", "emoji", "gift", "social", "member", "like",
                         "control", "fansclub", "user_seq", "stats", "room_notice")
             if k in set(KIND_BY_METHOD.values())]

SUBTITLE_STYLES = [("左下角聊天流", "chat"), ("滚动弹幕", "scroll")]


class _EnvironmentReporter(QObject):
    done = Signal(bool, str)

QUALITIES = [("原画", "origin"), ("蓝光", "FULL_HD1"), ("超清", "HD1"),
             ("高清", "SD1"), ("标清", "SD2")]

# 预览的解码宽度和帧率。都只影响窗口里那块画面，跟录下来的文件毫无关系。
PREVIEW_WIDTHS = [("流畅 480", 480), ("标准 720", 720),
                  ("清晰 960", 960), ("最高 1280", 1280)]
PREVIEW_FPS = [("跟随直播源", 0), ("最高 30", 30), ("最高 20", 20),
               ("最高 10", 10), ("省电 5", 5)]
CLOSE_ACTIONS = [("退出应用", "exit"), ("最小化", "minimize")]
STORAGE_MODES = [("程序目录（便携）", storage.PORTABLE), ("用户目录", storage.USER)]


def _nearest(options, value) -> int:
    """按数值挑最接近的一项，配置里存了个不在列表里的值也不至于错位。"""
    return min(range(len(options)), key=lambda i: abs(options[i][1] - value))


def config_path() -> Path:
    return paths.app_data_dir() / "config.json"


@dataclass
class AppSettings:
    out_dir: str = ""
    quality: str = "origin"
    container: str = "mp4"
    segment_minutes: int = 0
    record_video: bool = True
    record_danmaku: bool = True
    write_xml: bool = True
    kinds: List[str] = field(default_factory=lambda: list(DEFAULT_KINDS))
    headful: bool = False
    keep_login: bool = False
    preview: bool = True
    danmaku_preview: bool = True
    preview_width: int = 720            # 预览解码宽度，源比这窄就不放大
    preview_fps: int = 0                # 0 = 跟随直播源，不限帧
    embed_subtitle: bool = True         # 录完自动把弹幕封成软字幕
    subtitle_replace: bool = True       # 封装成功后用 mkv 替换原视频
    subtitle_style: str = "chat"        # chat 左下角聊天流 / scroll 滚动弹幕
    subtitle_size: int = 48
    subtitle_duration: float = 10.0      # 仅滚动样式使用
    subtitle_reserve: float = 0.4
    subtitle_delay: float = 0.0         # 弹幕整体后推的秒数，抵掉拉流延迟
    verbose_log: bool = False           # 日志文件里记到 DEBUG
    tray: bool = True                   # 显示系统托盘图标
    ask_on_close: bool = True
    close_action: str = "exit"
    notify_live: bool = True            # 开播/收工弹系统通知
    theme: str = DEFAULT_MODE
    auto_check_updates: bool = True
    last_update_check: int = 0
    available_update: str = ""
    skipped_update: str = ""
    rooms: List[str] = field(default_factory=list)
    room_profiles: dict[str, dict] = field(default_factory=dict)
    storage_mode: str = field(default_factory=paths.selected_storage)

    def __post_init__(self) -> None:
        if not self.out_dir:
            self.out_dir = str(runtime.default_output_dir())
        if self.theme not in THEME_MODES:
            self.theme = DEFAULT_MODE

    def effective_for(self, web_rid: str) -> "AppSettings":
        values = clean_recording(self.room_profiles.get(web_rid, {}))
        values["kinds"] = list(values.get("kinds", self.kinds))
        return replace(self, **values)

    def recording_roots(self) -> list[Path]:
        roots = [Path(self.out_dir)]
        roots.extend(Path(p["out_dir"]) for p in clean_profiles(self.room_profiles).values()
                     if "out_dir" in p)
        if runtime.is_frozen() or paths.recordings_dir() in roots:
            previous = [paths.legacy_recordings_dir(), paths.previous_recordings_dir()]
            if paths.location and (paths.location.local / storage.MARKER).exists():
                previous.extend((paths.user_recordings_dir(),
                                 paths.location.local / storage.RECORDINGS))
            roots.extend(p for p in previous if p.is_dir())
        return list(dict.fromkeys(p.resolve() for p in roots))

    # -- 落盘 -------------------------------------------------------------

    @classmethod
    def load(cls) -> "AppSettings":
        path = config_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()

        # dataclass 不会在运行时检查类型。旧版本、手改或损坏配置里若出现
        # segment_minutes="abc" 之类的值，Qt 控件 setValue 会直接抛异常。
        defaults = cls()
        known = set(cls.__dataclass_fields__) - {"storage_mode"}
        clean = {}
        for key, value in data.items():
            if key not in known:
                continue
            if key == "room_profiles":
                clean[key] = clean_profiles(value)
                continue
            default = getattr(defaults, key)
            if isinstance(default, bool):
                valid = isinstance(value, bool)
            elif isinstance(default, int):
                valid = isinstance(value, int) and not isinstance(value, bool)
            elif isinstance(default, float):
                valid = (isinstance(value, (int, float))
                         and not isinstance(value, bool))
                if valid:
                    value = float(value)
            elif isinstance(default, list):
                valid = isinstance(value, list) and all(
                    isinstance(item, str) for item in value)
            else:
                valid = isinstance(value, str)
            if valid:
                clean[key] = value
        if clean.get("close_action") not in ("exit", "minimize"):
            clean["close_action"] = "minimize" if data.get("minimize_to_tray") is True else "exit"
        legacy = paths.legacy_recordings_dir()
        for recording in (clean, *clean.get("room_profiles", {}).values()):
            if recording.get("out_dir"):
                try:
                    folder = storage.absolute_path(recording["out_dir"], paths.portable_root())
                except ValueError:
                    folder = str(paths.recordings_dir())
                recording["out_dir"] = str(paths.recordings_dir()) if Path(folder) == legacy else folder
        return cls(**clean)

    def _payload(self, *, switching: bool = False) -> dict:
        data = asdict(self)
        data.pop("storage_mode")  # 选择属于这份程序，不写进可能被多份程序共用的用户配置。
        root = paths.portable_root()
        if switching and paths.location:
            root = paths.location.local if self.storage_mode == storage.PORTABLE else None
        for item in (data, *data["room_profiles"].values()):
            value = item.get("out_dir")
            if not value:
                continue
            if switching and Path(value) in (paths.recordings_dir(), paths.previous_recordings_dir()):
                value = str(root / storage.RECORDINGS if root else paths.user_recordings_dir())
            item["out_dir"] = storage.portable_path(value, root)
        return data

    def save(self) -> bool:
        previous = paths.selected_storage()
        try:
            if paths.location:
                paths.location.select(self.storage_mode)
            storage.save_config(config_path(), self._payload())
            return True
        except OSError as exc:
            log.warning("保存配置失败：%s", exc)
            if paths.location and paths.location.selected != previous:
                try:
                    paths.location.select(previous)
                except OSError:
                    log.warning("无法恢复原存储位置")
            return False

    def finish_storage_change(self) -> None:
        if paths.location:
            paths.location.finish(lambda: self._payload(switching=True))


class _PathEdit(QLineEdit):
    """未编辑时保留盘符和末级目录，编辑、复制时始终使用完整路径。"""

    def paintEvent(self, event) -> None:
        if self.hasFocus() or self.hasSelectedText():
            return super().paintEvent(event)
        option = QStyleOptionFrame()
        self.initStyleOption(option)
        style = self.style()
        rect = style.subElementRect(QStyle.SE_LineEditContents, option, self).adjusted(2, 0, -2, 0)
        metrics = self.fontMetrics()
        if metrics.horizontalAdvance(self.text()) <= rect.width():
            return super().paintEvent(event)
        painter = QPainter(self)
        style.drawPrimitive(QStyle.PE_PanelLineEdit, option, painter, self)
        painter.setPen(option.palette.text().color())
        painter.drawText(rect, self.alignment(), metrics.elidedText(self.text(), Qt.ElideMiddle, rect.width()))


class SettingsForm(QWidget):
    """主窗口与主播方案共用的设置表单。"""

    edited = Signal(str)
    path_pending = Signal()

    def __init__(self, settings: AppSettings, parent=None, *, recording_only=False,
                 updates: UpdateController | None = None):
        super().__init__(parent)
        self._settings = settings
        self.updates = updates
        self._checks: dict[str, QCheckBox] = {}

        card = Card("" if recording_only else "录制")
        self.out_edit = _PathEdit(settings.out_dir)
        self.out_edit.setToolTip(settings.out_dir)
        self.out_edit.textChanged.connect(self.out_edit.setToolTip)
        browse = QPushButton("选择…")
        browse.setObjectName("ghost")
        browse.setMinimumWidth(64)
        browse.clicked.connect(self._pick_folder)
        location_card = None
        if recording_only:
            out_row = _row([(self.out_edit, 1), (browse, 0)])
            card.body.addWidget(Field("输出目录", out_row, stretch=1))
        else:
            location_card = self._storage_card(settings, browse)

        self.quality = _combo(QUALITIES, settings.quality)
        self.quality.setToolTip("选定画质无法获取时会自动降级。")
        self.container = _combo([(ext, ext) for ext in ("mp4", "flv", "ts", "mkv")],
                                settings.container)
        card.body.addWidget(Field("画质 / 格式",
                                  _row([(self.quality, 1), (self.container, 1)]),
                                  stretch=1))

        self.segment = QSpinBox()
        self.segment.setRange(0, 1440)
        self.segment.setSuffix(" 分钟")
        self.segment.setSpecialValueText("不分片")
        self.segment.setValue(settings.segment_minutes)
        card.body.addWidget(Field("自动分片", self.segment))

        self.cb_video = self._checkbox("record_video", "画面")
        self.cb_danmaku = self._checkbox("record_danmaku", "弹幕")
        self.cb_xml = self._checkbox("write_xml", "同时存 XML")
        self.cb_xml.setToolTip("为支持外挂弹幕的播放器保存 XML 文件。")
        card.body.addWidget(Field("内容", _row([(self.cb_video, 0), (self.cb_danmaku, 0),
                                               (self.cb_xml, 0)], stretch_end=True),
                                  stretch=1))
        kinds_card = Card("" if recording_only else "记录哪些事件")
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        self.kind_boxes = {}
        for column in range(4):
            grid.setColumnStretch(column, 1)
        for i, kind in enumerate(ALL_KINDS):
            box = QCheckBox(KIND_LABELS.get(kind, kind))
            box.setChecked(kind in settings.kinds)
            self.kind_boxes[kind] = box
            grid.addWidget(box, i // 4, i % 4)
        kinds_card.body.addWidget(grid_host)
        sub_card = Card("" if recording_only else "弹幕字幕")
        self.cb_embed = self._checkbox("embed_subtitle", "录制结束后自动封装弹幕字幕")
        self.cb_embed.setToolTip("将弹幕作为软字幕轨写入 MKV。可在录像库的处理队列查看进度。")
        self.cb_sub_replace = self._checkbox("subtitle_replace", "校验成功后删除原始视频")
        sub_card.body.addWidget(self.cb_embed)
        sub_card.body.addWidget(self.cb_sub_replace)

        self.sub_style = _combo(SUBTITLE_STYLES, settings.subtitle_style)
        self.sub_style.currentIndexChanged.connect(
            lambda _: self._sync_subtitle_controls())
        sub_card.body.addWidget(Field("弹幕样式", self.sub_style, stretch=1))

        self.sub_size = QSpinBox()
        self.sub_size.setRange(16, 120)
        self.sub_size.setSuffix(" px")
        self.sub_size.setValue(settings.subtitle_size)
        self.sub_speed = QSpinBox()
        self.sub_speed.setRange(4, 30)
        self.sub_speed.setSuffix(" 秒")
        self.sub_speed.setValue(int(settings.subtitle_duration))
        sub_card.body.addWidget(Field("字号 / 滚动时长",
                                       _row([(self.sub_size, 1), (self.sub_speed, 1)]),
                                       stretch=1))
        self.sub_reserve = QSpinBox()
        self.sub_reserve.setRange(0, 80)
        self.sub_reserve.setSuffix(" %")
        self.sub_reserve.setValue(round(settings.subtitle_reserve * 100))
        sub_card.body.addWidget(Field("下方留白", self.sub_reserve))

        # 弹幕比画面早到。WebSocket 几乎是实时的，而 FLV/HLS 要过 CDN 的缓冲，
        # 一般慢几秒 —— 不补这一下，观众还没听见主播说什么，回应已经飘过去了。
        self.sub_delay = QDoubleSpinBox()
        self.sub_delay.setRange(-30.0, 60.0)
        self.sub_delay.setSingleStep(0.5)
        self.sub_delay.setDecimals(1)
        self.sub_delay.setSuffix(" 秒")
        self.sub_delay.setValue(settings.subtitle_delay)
        sub_card.body.addWidget(Field("弹幕延迟补偿", self.sub_delay,
                                      help_text="弹幕早于画面时调大延迟补偿，弹幕偏晚时调小。"))
        self.cb_embed.toggled.connect(self._sync_subtitle_enabled)
        self._sync_subtitle_enabled(settings.embed_subtitle)
        self.recording_cards = (card, kinds_card, sub_card)
        self.section_nav = None
        self._combos = {"quality": self.quality, "container": self.container,
                        "subtitle_style": self.sub_style}
        self._numbers = {"segment_minutes": self.segment, "subtitle_size": self.sub_size,
                         "subtitle_duration": self.sub_speed, "subtitle_reserve": self.sub_reserve,
                         "subtitle_delay": self.sub_delay}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12 if recording_only else 0)
        sections = [("录制", card), ("弹幕事件" if recording_only else "事件", kinds_card),
                    ("弹幕字幕", sub_card)]
        if recording_only:
            self.recording_tabs = QTabWidget()
            for title, section in sections:
                section.set_embedded(True)
                section.body.addStretch()
                panel = Card()
                panel.body.addWidget(_section_scroll(section))
                self.recording_tabs.addTab(panel, title)
            outer.addWidget(self.recording_tabs, 1)
            # 主播方案是独立的模态编辑，仍可取消本次编辑。
            self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            self.buttons.button(QDialogButtonBox.Ok).setText("保存")
            self.buttons.button(QDialogButtonBox.Ok).setObjectName("primary")
            self.buttons.button(QDialogButtonBox.Cancel).setText("取消")
            footer = QFrame()
            footer.setObjectName("dialogFooter")
            foot_lay = QHBoxLayout(footer)
            foot_lay.setContentsMargins(18, 12, 18, 12)
            foot_lay.addStretch()
            foot_lay.addWidget(self.buttons)
            outer.addWidget(footer)
        else:
            sections.insert(0, ("存储", location_card))
            sections.extend(self._global_sections(settings))
            outer.addLayout(self._global_layout(sections), 1)
            self._combos.update(preview_width=self.pv_width, preview_fps=self.pv_fps,
                                close_action=self.close_action, theme=self.theme_mode)
            if paths.location:
                self._combos["storage_mode"] = self.storage_mode
            self._connect_edits()

    def _storage_card(self, settings: AppSettings, browse: QPushButton) -> Card:
        card = Card("存储")
        controls = []
        if paths.location:
            self.storage_mode = _combo(STORAGE_MODES, settings.storage_mode)
            self.storage_mode.setMinimumWidth(166)
            self.storage_mode.setToolTip("便携模式将配置、日志、队列和默认录像放在程序旁的 StreamRec_Data 中。"
                                         "\n正常退出后切换。登录状态和处理队列按位置独立保留。")
            self.storage_mode.currentIndexChanged.connect(self._show_storage_path)
            controls.append((self.storage_mode, 0))
        self.data_path = ElidedLabel(elide=Qt.ElideMiddle)
        self.data_path.setObjectName("hint")
        show = QPushButton("打开目录")
        show.setObjectName("ghost")
        show.clicked.connect(self._open_data)
        controls.extend([(self.data_path, 1), (show, 0)])
        card.body.addWidget(Field("数据位置", _row(controls), stretch=1))
        self.default_folder = QPushButton("恢复默认")
        self.default_folder.setObjectName("ghost")
        self.default_folder.setToolTip("恢复当前存储位置的默认录像目录，不移动已有录像。")
        self.default_folder.clicked.connect(lambda: self.out_edit.setText(str(runtime.default_output_dir())))
        out_row = _row([(self.out_edit, 1), (browse, 0), (self.default_folder, 0)])
        card.body.addWidget(Field("录像目录", out_row, stretch=1))
        self.storage_note = QLabel()
        self.storage_note.setObjectName("hint")
        self.storage_note.setTextFormat(Qt.PlainText)
        self.storage_note.setWordWrap(True)
        card.body.addWidget(self.storage_note)
        self._show_storage_path()
        return card

    def _show_storage_path(self) -> None:
        loc = paths.location
        mode = self.storage_mode.currentData() if loc else storage.USER
        root = loc.root(mode) if loc else paths.app_data_dir()
        self.data_path.setText(str(root))
        self.data_path.setToolTip(str(root))
        note = loc.warning if loc else ""
        if loc and loc.active != mode:
            action = ("使用目标目录已有的配置" if (root / "config.json").exists()
                      else "复制当前房间和设置到新目录")
            note = f"正常退出后切换，下次启动将{action}。已有录像保留在原处。"
        self.storage_note.setText(note)
        self.storage_note.setVisible(bool(note))

    def _open_data(self) -> None:
        root = Path(self.data_path.text())
        try:
            root.mkdir(parents=True, exist_ok=True)
            paths.open_in_file_manager(root)
        except OSError:
            self.storage_note.setText("无法打开该目录，请检查目录权限。")
            self.storage_note.show()

    def _global_sections(self, settings: AppSettings) -> list[tuple[str, Card]]:
        preview = Card("预览")
        self.cb_preview = self._checkbox("preview", "显示直播画面预览")
        self.cb_danmaku_preview = self._checkbox("danmaku_preview", "显示实时弹幕预览")
        self.cb_preview.setToolTip("只控制主界面的直播画面。录制内容在「录制」中单独设置。")
        self.cb_danmaku_preview.setToolTip("只控制主界面的实时弹幕。录制内容在「录制」中单独设置。")
        preview.body.addWidget(self.cb_preview)
        preview.body.addWidget(self.cb_danmaku_preview)
        preview.body.addWidget(separator())
        self.pv_width = _combo(PREVIEW_WIDTHS, settings.preview_width, nearest=True)
        self.pv_fps = _combo(PREVIEW_FPS, settings.preview_fps, nearest=True)
        for label, control in (("预览清晰度", self.pv_width), ("预览帧率", self.pv_fps)):
            control.setEnabled(settings.preview)
            self.cb_preview.toggled.connect(control.setEnabled)
            control.setToolTip("调低可减少直播画面预览的资源占用。")
            field = Field(label, control)
            control.setFixedWidth(156)
            preview.body.addWidget(field)

        closing = Card("关闭窗口")
        self.cb_ask_on_close = self._checkbox("ask_on_close", "关闭时询问如何处理")
        self.close_action = _combo(CLOSE_ACTIONS, settings.close_action)
        self.close_action.setToolTip("最小化后继续后台录制。退出应用会结束监测并保存已录制的内容。")
        self.close_action.setEnabled(not settings.ask_on_close)
        self.cb_ask_on_close.toggled.connect(lambda ask: self.close_action.setEnabled(not ask))
        closing.body.addWidget(self.cb_ask_on_close)
        closing.body.addWidget(Field("不询问时", self.close_action))
        self.close_action.setMinimumWidth(156)

        adv = Card("后台与浏览器")
        self.cb_tray = self._checkbox("tray", "显示系统托盘图标")
        self.cb_notify = self._checkbox("notify_live", "开播和收工时弹系统通知")
        for w in (self.cb_tray, self.cb_notify):
            adv.body.addWidget(w)
        self.cb_tray.toggled.connect(self._sync_tray_enabled)
        self._sync_tray_enabled(settings.tray)
        adv.body.addWidget(separator())

        self.cb_verbose = self._checkbox("verbose_log", "把 DEBUG 写入日志文件")
        adv.body.addWidget(self.cb_verbose)
        adv.body.addWidget(separator())

        self.cb_headful = self._checkbox("headful", "显示浏览器窗口")
        self.cb_login = self._checkbox("keep_login", "保持登录态")
        self.cb_headful.setToolTip("需要手动完成平台验证时可开启。重新开始监测后生效。")
        self.cb_login.setToolTip("各房间共用登录状态。重新开始监测后生效。")
        for w in (self.cb_headful, self.cb_login):
            adv.body.addWidget(w)

        appearance = Card("界面")
        self.theme_mode = _combo([(label, mode) for mode, label in THEME_MODES.items()],
                                 settings.theme)
        appearance.body.addWidget(Field("主题", self.theme_mode))

        environment = Card("运行环境")
        self._environment_reporter = _EnvironmentReporter()
        self._environment_reporter.done.connect(self._environment_checked)
        self.environment_status = QLabel()
        self.environment_status.setObjectName("hint")
        self.environment_status.hide()
        self.environment_status.setWordWrap(True)
        self.environment_check = QPushButton("立即检查")
        self.environment_check.setObjectName("ghost")
        self.environment_check.setToolTip(runtime.describe() + "\n"
                                          "检查浏览器、FFmpeg、FFprobe 以及网络连通性。")
        self.environment_check.clicked.connect(self._check_environment)
        environment.body.addWidget(self.environment_status)
        environment.body.addWidget(self.environment_check, 0, Qt.AlignLeft)
        self.cb_auto_update = self._checkbox("auto_check_updates", "自动检查更新")
        self.updates = self.updates or UpdateController(settings, self)
        self.update_card = UpdateCard(self.updates, self.cb_auto_update)
        return [("预览", preview), ("关闭窗口", closing), ("后台与浏览器", adv),
                ("界面", appearance), ("运行环境", environment), ("关于与更新", self.update_card)]

    def _global_layout(self, sections: list[tuple[str, Card]]) -> QHBoxLayout:
        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 10, 0)
        body.setSpacing(16)
        scroll = _section_scroll(content)
        self.section_scroll = scroll
        self._previous_max = 0
        scroll.verticalScrollBar().rangeChanged.connect(self._follow_update_card)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.section_nav = QFrame()
        self.section_nav.setObjectName("settingsNav")
        self.section_nav.setFixedWidth(146)
        nav_layout = QVBoxLayout(self.section_nav)
        nav_layout.setContentsMargins(10, 10, 10, 10)
        nav_layout.setSpacing(4)
        self.section_links = QButtonGroup(self.section_nav)
        self.sections = [card for _, card in sections]
        for i, (label, section) in enumerate(sections):
            body.addWidget(section)
            jump = QPushButton(label)
            jump.setObjectName("sectionLink")
            jump.setCursor(Qt.PointingHandCursor)
            jump.setCheckable(True)
            self.section_links.addButton(jump, i)
            nav_layout.addWidget(jump)
            if section is self.update_card:
                self.update_link = jump
        self.section_links.button(0).setChecked(True)
        self.section_links.idClicked.connect(self._jump_to_section)
        scroll.verticalScrollBar().valueChanged.connect(self._highlight_section)
        inner = QHBoxLayout()
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(16)
        inner.addWidget(self.section_nav, 0, Qt.AlignTop)
        inner.addWidget(scroll, 1)
        return inner

    def _jump_to_section(self, index: int) -> None:
        self.section_scroll.verticalScrollBar().setValue(self.sections[index].y())
        # 末尾多个分区可能共用同一个滚动终点，此时以点击的分区为准。
        self.section_links.button(index).setChecked(True)

    def _highlight_section(self, top: int) -> None:
        if top and top == self.section_scroll.verticalScrollBar().maximum():
            index = len(self.sections) - 1
        else:
            index = max((i for i, card in enumerate(self.sections) if card.y() <= top + 16),
                        default=0)
        self.section_links.button(index).setChecked(True)

    def _follow_update_card(self, _minimum: int, maximum: int) -> None:
        # 只在用户已经滚动到底部时跟随卡片展开，不打断其他设置的编辑。
        bar = self.section_scroll.verticalScrollBar()
        if self._previous_max > 0 and bar.value() >= self._previous_max - 2:
            bar.setValue(maximum)
        self._previous_max = maximum

    def _checkbox(self, field: str, text: str) -> QCheckBox:
        box = QCheckBox(text)
        box.setChecked(getattr(self._settings, field))
        self._checks[field] = box
        return box

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.section_nav is not None:
            minimum_height = self.section_nav.sizeHint().height()
            self.section_nav.setVisible(event.size().width() >= 720 and
                                        event.size().height() >= minimum_height)

    def _sync_tray_enabled(self, on: bool) -> None:
        self.cb_notify.setEnabled(on)

    def _sync_subtitle_enabled(self, on: bool) -> None:
        for w in (self.cb_sub_replace, self.sub_style, self.sub_size, self.sub_delay):
            w.setEnabled(on)
        self._sync_subtitle_controls()

    def _sync_subtitle_controls(self) -> None:
        scrolling = self.cb_embed.isChecked() and self.sub_style.currentData() == "scroll"
        self.sub_speed.setEnabled(scrolling)
        self.sub_reserve.setEnabled(scrolling)

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择输出目录",
                                                  self.out_edit.text())
        if folder:
            self.out_edit.setText(folder)

    def _check_environment(self) -> None:
        self.environment_check.setEnabled(False)
        self.environment_check.setText("检查中…")
        self.environment_status.setText("正在检查运行环境…")
        self.environment_status.show()

        reporter = self._environment_reporter

        def work() -> None:
            from ..selftest import run
            ok, report = run()
            reporter.done.emit(ok, report)

        threading.Thread(target=work, name="environment-check", daemon=True).start()

    def _environment_checked(self, ok: bool, report: str) -> None:
        self.environment_check.setEnabled(True)
        self.environment_check.setText("重新检查")
        self.environment_status.setText(
            "运行环境正常" if ok else "运行环境存在异常")
        self.environment_status.setToolTip(report)
        if self.isVisible():
            box = QMessageBox.information if ok else QMessageBox.warning
            box(self, "运行环境检查", report)

    def _connect_edits(self) -> None:
        for name, box in self._checks.items():
            box.toggled.connect(lambda _, key=name: self.edited.emit(key))
        for box in self.kind_boxes.values():
            box.toggled.connect(lambda _: self.edited.emit("kinds"))
        for name, combo in self._combos.items():
            combo.currentIndexChanged.connect(lambda _, key=name: self.edited.emit(key))
        for name, spin in self._numbers.items():
            spin.valueChanged.connect(lambda _, key=name: self.edited.emit(key))

        self._path_timer = QTimer(self, singleShot=True, interval=450)
        self._path_timer.timeout.connect(self._save_path)
        self.out_edit.textChanged.connect(self._path_changed)
        self.out_edit.editingFinished.connect(self.flush_path)

    def _path_changed(self) -> None:
        if self.signalsBlocked():
            return
        if self.out_edit.hasFocus():
            self._path_timer.start()
            self.path_pending.emit()
        else:
            self._save_path()

    def _save_path(self) -> None:
        self._path_timer.stop()
        if self.out_edit.text().strip():
            self.edited.emit("out_dir")

    def flush_path(self) -> None:
        """切页、关闭或更新前提交最后一次输入。清空目录时保留上次有效值。"""
        if self._path_timer.isActive():
            self._save_path()
        if self.out_edit.text() != self._settings.out_dir:
            self.sync({"out_dir"})
            self.path_pending.emit()

    def snapshot(self) -> dict:
        """只记录表单可编辑的值，不包含监测列表、主播方案和更新记录。"""
        fields = (*self._checks, *self._combos, *self._numbers, "out_dir")
        return {**{name: getattr(self._settings, name) for name in fields},
                "kinds": list(self._settings.kinds)}

    def value(self, name: str):
        if name in self._checks:
            return self._checks[name].isChecked()
        if name in self._combos:
            return self._combos[name].currentData()
        if name == "out_dir":
            return self.out_edit.text().strip() or self._settings.out_dir
        if name == "kinds":
            selected = [k for k, box in self.kind_boxes.items() if box.isChecked()]
            return selected or list(DEFAULT_KINDS)
        if name == "subtitle_reserve":
            return self.sub_reserve.value() / 100.0
        if name == "subtitle_duration":
            return float(self.sub_speed.value())
        return self._numbers[name].value()

    def sync(self, names) -> None:
        """原位回填，保留滚动位置和更新进度。各控件的启用状态仍由自身信号联动。"""
        with QSignalBlocker(self):
            for name in names:
                value = getattr(self._settings, name)
                if name in self._checks:
                    self._checks[name].setChecked(value)
                elif name in self._combos:
                    combo = self._combos[name]
                    if name in ("preview_width", "preview_fps"):
                        options = PREVIEW_WIDTHS if name == "preview_width" else PREVIEW_FPS
                        combo.setCurrentIndex(_nearest(options, value))
                    else:
                        combo.setCurrentIndex(max(0, combo.findData(value)))
                elif name == "out_dir":
                    self._path_timer.stop()
                    self.out_edit.setText(value)
                elif name == "kinds":
                    for kind, box in self.kind_boxes.items():
                        box.setChecked(kind in value)
                elif name == "subtitle_reserve":
                    self.sub_reserve.setValue(round(value * 100))
                elif name == "subtitle_duration":
                    self.sub_speed.setValue(int(value))
                else:
                    self._numbers[name].setValue(value)

    def apply_to(self, settings: AppSettings) -> None:
        for name in self.snapshot():
            setattr(settings, name, self.value(name))


class RoomProfileDialog(QDialog):
    """复用录制选项，不允许主播方案改变共享浏览器、主题或托盘。"""

    def __init__(self, settings: AppSettings, web_rid: str, name: str, parent=None):
        super().__init__(parent)
        self.web_rid = web_rid
        self.setWindowTitle("主播录制方案 · " + name)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(12)
        header = Card()
        row = QHBoxLayout()
        row.setSpacing(6)
        self.independent = QCheckBox("为此主播使用独立录制设置")
        self.independent.setChecked(bool(settings.room_profiles.get(web_rid)))
        self.help_badge = HelpBadge("独立录制设置说明",
                                    "默认跟随全局录制设置。\n"
                                    "勾选后可为此主播单独保存录制参数。\n"
                                    "下次开始监测时生效。\n"
                                    "取消勾选并保存后，恢复跟随全局。")
        row.addWidget(self.independent, 0, Qt.AlignVCenter)
        row.addWidget(self.help_badge, 0, Qt.AlignVCenter)
        row.addStretch()
        header.body.addLayout(row)
        outer.addWidget(header)
        self.form = SettingsForm(settings.effective_for(web_rid), recording_only=True)
        self.form.buttons.accepted.connect(self.accept)
        self.form.buttons.rejected.connect(self.reject)
        outer.addWidget(self.form, 1)
        fit_dialog_size(self, QSize(640, 500), QSize(480, 420))
        self.independent.toggled.connect(self._sync_independent)
        self._sync_independent(self.independent.isChecked())

    def _sync_independent(self, enabled: bool) -> None:
        for card in self.form.recording_cards:
            card.setEnabled(enabled)

    def apply_to(self, settings: AppSettings) -> None:
        if not self.independent.isChecked():
            settings.room_profiles.pop(self.web_rid, None)
            return
        snapshot = settings.effective_for(self.web_rid)
        self.form.apply_to(snapshot)
        settings.room_profiles[self.web_rid] = clean_recording(
            {key: getattr(snapshot, key) for key in RECORDING_FIELDS})


def _section_scroll(content: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setWidget(content)
    return scroll


def _combo(options, value, nearest: bool = False) -> ComboBox:
    box = ComboBox()
    for label, data in options:
        box.addItem(label, data)
    box.setCurrentIndex(_nearest(options, value) if nearest else max(0, box.findData(value)))
    return box


def _row(items, stretch_end: bool = False) -> QWidget:
    host = QWidget()
    lay = QHBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    for widget, stretch in items:
        lay.addWidget(widget, stretch)
    if stretch_end:
        lay.addStretch(1)
    return host
