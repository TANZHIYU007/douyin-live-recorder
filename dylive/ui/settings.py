"""全局设置、设置页面与主播录制方案。

监测列表和设置都存在 paths.app_data_dir()/config.json —— 一个守候型工具
每次启动都要重新加房间是不能忍的。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import List

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QScrollArea, QSpinBox, QTabWidget,
                               QVBoxLayout, QWidget)

from .. import paths, runtime
from ..messages import DEFAULT_KINDS, KIND_BY_METHOD
from ..profiles import RECORDING_FIELDS, clean_profiles, clean_recording
from .theme import DEFAULT_MODE, KIND_LABELS, THEME_MODES
from .widgets import Card, ComboBox, Field, HelpBadge, fit_dialog_size, separator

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
    rooms: List[str] = field(default_factory=list)
    room_profiles: dict[str, dict] = field(default_factory=dict)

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
        legacy = paths.legacy_recordings_dir()
        if (runtime.is_frozen() or paths.recordings_dir() in roots) and legacy.is_dir():
            roots.append(legacy)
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
        known = set(cls.__dataclass_fields__)              # 忽略旧版本残留的字段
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
            if recording.get("out_dir") and Path(recording["out_dir"]) == legacy:
                recording["out_dir"] = str(paths.recordings_dir())
        return cls(**clean)

    def save(self) -> bool:
        path = config_path()
        temp_path = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 先在同目录写完整临时文件，再原子替换。断电或强退最多留下临时
            # 文件，不会把原配置截成半段、连监测房间列表一起丢掉。
            fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                        dir=str(path.parent))
            temp_path = Path(name)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(asdict(self), fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp_path, path)
            temp_path = None
            return True
        except OSError as exc:
            log.warning("保存配置失败：%s", exc)
            return False
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except OSError:
                    pass


class SettingsForm(QWidget):
    """主窗口与主播方案共用的设置表单。"""

    def __init__(self, settings: AppSettings, parent=None, *, recording_only=False, in_workspace=False):
        super().__init__(parent)
        self._settings = settings
        self._recording_only = recording_only
        self._checks: dict[str, QCheckBox] = {}

        card = Card("" if recording_only else "录制")
        self.out_edit = QLineEdit(settings.out_dir)
        self.out_edit.setCursorPosition(0)
        self.out_edit.setToolTip(settings.out_dir)
        self.out_edit.textChanged.connect(self.out_edit.setToolTip)
        browse = QPushButton("选择…")
        browse.setObjectName("ghost")
        browse.setMinimumWidth(64)
        browse.clicked.connect(self._pick_folder)
        out_row = _row([(self.out_edit, 1), (browse, 0)])
        card.body.addWidget(Field("输出目录", out_row, stretch=1))

        self.quality = _combo(QUALITIES, settings.quality)
        self.quality.setToolTip("选定画质无法获取时会自动降级。")
        self.container = ComboBox()
        self.container.addItems(["mp4", "flv", "ts", "mkv"])
        self.container.setCurrentText(settings.container)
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
        self.sub_reserve.setValue(int(settings.subtitle_reserve * 100))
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
        else:
            sections.extend(self._global_sections(settings))
            outer.addLayout(self._global_layout(sections), 1)

        # 内容滚动时，保存和取消仍然固定在底部。
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("保存")
        self.buttons.button(QDialogButtonBox.Ok).setObjectName("primary")
        self.buttons.button(QDialogButtonBox.Cancel).setText("撤销修改" if in_workspace else "取消")
        self.footer = QFrame()
        self.footer.setObjectName("dialogFooter")
        foot_lay = QHBoxLayout(self.footer)
        foot_lay.setContentsMargins(18, 12, 18, 12)
        self.status = QLabel()
        self.status.setObjectName("hint")
        foot_lay.addWidget(self.status, 1)
        foot_lay.addWidget(self.buttons)
        outer.addWidget(self.footer)
        self._status_timer = QTimer(self, singleShot=True, interval=3000)
        self._status_timer.timeout.connect(self.status.clear)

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
        return [("预览", preview), ("关闭窗口", closing), ("后台与浏览器", adv),
                ("界面", appearance), ("运行环境", environment)]

    def _global_layout(self, sections: list[tuple[str, Card]]) -> QHBoxLayout:
        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(18, 18, 18, 18)
        body.setSpacing(15)
        scroll = _section_scroll(content)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.section_nav = QFrame()
        self.section_nav.setObjectName("settingsNav")
        self.section_nav.setFixedWidth(130)
        nav_layout = QVBoxLayout(self.section_nav)
        nav_layout.setContentsMargins(12, 18, 12, 14)
        nav_layout.setSpacing(7)
        for label, section in sections:
            body.addWidget(section)
            jump = QPushButton(label)
            jump.setObjectName("sectionLink")
            jump.clicked.connect(
                lambda _checked=False, target=section:
                scroll.verticalScrollBar().setValue(target.y() - body.contentsMargins().top()))
            nav_layout.addWidget(jump)
        nav_layout.addStretch(1)
        inner = QHBoxLayout()
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(0)
        inner.addWidget(self.section_nav)
        inner.addWidget(scroll, 1)
        return inner

    def show_status(self, message: str) -> None:
        self.status.setText(message)
        self._status_timer.start()

    def _checkbox(self, field: str, text: str) -> QCheckBox:
        box = QCheckBox(text)
        box.setChecked(getattr(self._settings, field))
        self._checks[field] = box
        return box

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.section_nav is not None and hasattr(self, "footer"):
            minimum_height = self.section_nav.sizeHint().height() + self.footer.sizeHint().height()
            self.section_nav.setVisible(event.size().width() >= 590 and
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

    def apply_to(self, settings: AppSettings) -> None:
        for name, box in self._checks.items():
            setattr(settings, name, box.isChecked())
        settings.out_dir = self.out_edit.text().strip() or settings.out_dir
        settings.quality = self.quality.currentData()
        settings.container = self.container.currentText()
        settings.segment_minutes = self.segment.value()
        settings.kinds = [k for k, b in self.kind_boxes.items() if b.isChecked()] \
            or list(DEFAULT_KINDS)
        settings.subtitle_style = self.sub_style.currentData()
        settings.subtitle_size = self.sub_size.value()
        settings.subtitle_duration = float(self.sub_speed.value())
        settings.subtitle_reserve = self.sub_reserve.value() / 100.0
        settings.subtitle_delay = self.sub_delay.value()
        if self._recording_only:
            return
        settings.preview_width = self.pv_width.currentData()
        settings.preview_fps = self.pv_fps.currentData()
        settings.close_action = self.close_action.currentData()
        settings.theme = self.theme_mode.currentData()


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
