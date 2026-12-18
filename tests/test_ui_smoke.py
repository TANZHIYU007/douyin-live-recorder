"""主窗口的人机交互冒烟测试。"""

import json
import logging

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialogButtonBox, QMessageBox, QScrollArea, QToolTip

from dylive.messages import Event
from dylive.recorder import Status
from dylive.room import RoomInfo
from dylive.ui import smoke, theme
from dylive.processing import PostProcessQueue
from dylive.ui.chrome import CloseDialog
from dylive.ui.settings import AppSettings
from dylive.ui.widgets import HelpBadge
from dylive.ui.window import MainWindow, fit_window_dimensions


def test_窗口尺寸适配常见与极小工作区():
    assert fit_window_dimensions(1920, 1040) == (1320, 860, 940, 560)
    assert fit_window_dimensions(1366, 728) == (1320, 688, 940, 560)
    assert fit_window_dimensions(1024, 728) == (984, 688, 940, 560)
    assert fit_window_dimensions(800, 560) == (760, 520, 760, 520)
    assert fit_window_dimensions(600, 400) == (600, 400, 600, 400)


@pytest.fixture
def monitor(qapp, monkeypatch, tmp_path):
    settings = AppSettings(out_dir=str(tmp_path), tray=False, rooms=[])
    queue = PostProcessQueue(tmp_path / "processing-queue.json")
    monkeypatch.setattr("dylive.ui.window.AppSettings.load", lambda: settings)
    monkeypatch.setattr("dylive.ui.window.PostProcessQueue", lambda: queue)
    monkeypatch.setattr(settings, "save", lambda: None)

    window = MainWindow()
    window.show()
    try:
        yield window
    finally:
        window._quitting = True
        window.close()


def test_主窗口真实交互流程(qapp, monitor):
    steps = smoke.exercise(monitor)
    initial_size = monitor.size()
    rid = "123456789"
    monitor._add_room(rid, RoomInfo(rid, nickname="用来检查窄窗口显示的长房间名称",
                                   title="这是一行比较长的直播标题"), start=False)
    monitor._on_tick()
    monitor.resize(1300, 780)
    qapp.processEvents()
    assert monitor.brand_name.isVisible()
    assert monitor.lower_split.indexOf(monitor.preview_card) == 0
    assert not monitor.empty_workspace.isVisible()
    assert monitor.preview_view.mapTo(monitor, QPoint()).y() == monitor.table.mapTo(monitor, QPoint()).y()
    monitor.setMinimumSize(0, 0)
    monitor.resize(870, 590)
    qapp.processEvents()
    assert not monitor.brand_name.isVisible()
    tabs = monitor.detail_tabs
    for index in range(tabs.count()):
        QTest.mouseClick(tabs.tabBar(), Qt.LeftButton, pos=tabs.tabBar().tabRect(index).center())
        assert tabs.currentIndex() == index
    assert monitor.view_filter.isVisible()
    assert monitor.monitor_page.horizontalScrollBar().maximum() == 0
    monitor._remove_selected()
    assert monitor.empty_workspace.isVisible() and not monitor.preview_area.isVisible()
    monitor.resize(initial_size)
    qapp.processEvents()
    assert "通过：主窗口已显示" in steps
    assert "通过：设置在主窗口打开" in steps
    assert "通过：侧栏主题菜单可选择跟随系统" in steps
    assert "通过：空列表开始/停止安全" in steps


def test_跟随系统主题实时刷新且保留用户选择(qapp, monitor, monkeypatch, tmp_path):
    monkeypatch.setattr("dylive.ui.settings.config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(monitor.settings, "save", lambda: AppSettings.save(monitor.settings))
    monkeypatch.setattr(theme, "system_mode", lambda: "light")
    monitor.settings_btn.click()
    form = monitor.settings_form
    form.cb_preview.setChecked(False)
    monitor.theme_actions["system"].trigger()
    assert monitor.settings.theme == form.theme_mode.currentData() == "system"
    assert not form.cb_preview.isChecked() and not monitor.settings.preview
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["theme"] == "system"
    assert theme.current() == "light"

    monkeypatch.setattr(theme, "system_mode", lambda: "dark")
    qapp.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
    assert theme.current() == "dark"
    assert monitor.settings.theme == "system" and monitor.theme_actions["system"].isChecked()
    assert "当前为深色模式" in monitor.theme_btn.toolTip()

    form.theme_mode.setCurrentIndex(form.theme_mode.findData("light"))
    qapp.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
    assert monitor.settings.theme == theme.current() == "light"
    assert monitor.theme_actions["light"].isChecked()

    monkeypatch.setattr(monitor.settings, "save", lambda: False)
    monitor.theme_actions["dark"].trigger()
    assert monitor.settings.theme == theme.current() == "light"
    assert monitor.theme_actions["light"].isChecked()


def test_预览开关独立且房间数据由详情显示(qapp, monitor, monkeypatch):
    monitor.tick.stop()
    info = RoomInfo("123456789", nickname="山间电台", title="直播标题", online="246")
    monitor._add_room(info.web_rid, info, start=False)
    entry = monitor.manager.get(info.web_rid)
    status = Status(info=info, counts={"chat": 7, "emoji": 2},
                    files=[("片段.mp4", 3 * 1024 ** 2)])
    monkeypatch.setattr(entry, "status", lambda: status)
    monitor._on_tick()
    assert info.web_rid not in monitor.header.title.text()
    assert "246" not in monitor.rows[info.web_rid].meta.text()
    assert "已写入" not in monitor.summary.text()

    result = []

    def inspect_details():
        dialog = qapp.activeModalWidget()
        try:
            result.append((dialog.room_number.value.text(), dialog.online.value.text(),
                           dialog.chat_count.value.text(), dialog.files_list.count()))
        finally:
            dialog.reject()

    QTimer.singleShot(0, inspect_details)
    monitor.details_btn.click()
    assert result == [(info.web_rid, "246", "9", 1)]

    for video, danmaku in ((False, False), (True, False), (False, True), (True, True)):
        monitor.settings_btn.click()
        form = monitor.settings_form
        form.cb_preview.setChecked(video)
        form.cb_danmaku_preview.setChecked(danmaku)
        assert monitor.settings_page.isVisible() and qapp.activeModalWidget() is None
        monitor.monitor_btn.click()
        qapp.processEvents()
        assert monitor.settings.preview == video
        assert monitor.settings.danmaku_preview == danmaku
        assert monitor.settings.record_video and monitor.settings.record_danmaku
        assert monitor.preview_area.isVisible() == (video or danmaku)
        if not monitor._compact_preview:
            assert monitor.preview_card.isVisible() == video
            assert monitor.danmaku_card.isVisible() == danmaku
        if not video and not danmaku:
            entry.buffer.write(Event(10, 2, "chat", "Chat", content="隐藏期间的弹幕"))
            monitor._on_tick()
            assert monitor.model.rowCount() == 0
    assert monitor.model.rowCount() == 1


def test_自动保存与按进入时撤销(qapp, monitor, monkeypatch, tmp_path):
    cfg = tmp_path / "config.json"
    monkeypatch.setattr("dylive.ui.settings.config_path", lambda: cfg)
    writes = []

    def save():
        writes.append(monitor.settings.theme)
        return AppSettings.save(monitor.settings)

    monkeypatch.setattr(monitor.settings, "save", save)
    monitor.settings_btn.click()
    form = monitor.settings_form
    assert not form.findChildren(QDialogButtonBox)
    assert not monitor.settings_undo.isEnabled()
    first = form.snapshot()
    form.cb_preview.click()
    form.quality.setCurrentIndex(1)
    form.segment.setValue(5)
    form.sub_reserve.setValue(58)
    form.kind_boxes["like"].click()
    monitor.theme_actions["dark"].trigger()
    assert monitor.settings_undo.isEnabled() and not form.pv_fps.isEnabled()
    assert len(writes) == 6
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert not data["preview"] and data["segment_minutes"] == 5
    assert data["subtitle_reserve"] == 0.58 and data["theme"] == "dark"
    assert "like" in data["kinds"]
    monitor.settings.rooms = ["new-room"]
    monitor.settings.room_profiles["123"] = {"quality": "HD1"}
    monitor.settings.skipped_update = "v1.8.0"
    monitor.settings.last_update_check = 123
    monitor.settings_btn.click()  # 仍在当前页，起点不能被覆盖
    form.update_link.click()
    qapp.processEvents()
    bar = form.section_scroll.verticalScrollBar()
    top = bar.value()
    monitor.settings_undo.click()
    qapp.processEvents()
    assert not monitor.settings_undo.isEnabled() and len(writes) == 7
    assert bar.value() == top and form.snapshot() == first
    assert form.pv_fps.isEnabled() and form.sub_reserve.value() == 40
    assert theme.current() == form.theme_mode.currentData() == "light"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["rooms"] == ["new-room"] and data["room_profiles"]["123"]["quality"] == "HD1"
    assert data["skipped_update"] == "v1.8.0" and data["last_update_check"] == 123
    assert data["preview"] and data["theme"] == "light"
    form.cb_preview.click()
    monitor.logs_btn.click()
    monitor.settings_btn.click()
    assert not monitor.settings_undo.isEnabled()
    form.cb_preview.click()
    monitor.settings_undo.click()
    assert not form.cb_preview.isChecked() and not monitor.settings.preview


def test_手输路径切页前提交且撤销不残留定时器(qapp, monitor, tmp_path):
    monitor.settings_btn.click()
    form = monitor.settings_form
    form.out_edit.setFocus()
    qapp.processEvents()
    path = str(tmp_path / "移动 硬盘" / "Recordings")
    form.out_edit.setText(path)
    assert monitor.settings_undo.isEnabled()
    monitor.monitor_btn.click()
    assert monitor.settings.out_dir == path
    monitor.settings_btn.click()
    form.out_edit.setFocus()
    form.out_edit.setText(path + "_other")
    monitor.settings_undo.click()
    QTest.qWait(520)
    assert form.out_edit.text() == monitor.settings.out_dir == path
    assert not monitor.settings_undo.isEnabled()


def test_保存失败不会把已经生效的修改一起丢掉(monitor, monkeypatch):
    monitor.settings_btn.click()
    form = monitor.settings_form
    form.cb_preview.click()
    monkeypatch.setattr(monitor.settings, "save", lambda: False)
    form.cb_ask_on_close.click()
    assert monitor.settings.ask_on_close and not form.close_action.isEnabled()
    monitor.settings_undo.click()
    assert monitor.settings_undo.isEnabled() and not form.cb_preview.isChecked()
    assert not monitor.settings.preview


def test_少量提示悬停即显示且自动保存失败恢复原值(qapp, monitor, monkeypatch):
    assert not any(badge.isVisible() for badge in monitor.findChildren(HelpBadge))
    monitor.settings_btn.click()
    form = monitor.settings_form
    badges = form.findChildren(HelpBadge)
    assert len(badges) == 1
    badge = badges[0]
    form.findChild(QScrollArea).ensureWidgetVisible(badge)
    qapp.processEvents()
    center = badge.rect().center()
    qapp.sendEvent(badge, QHelpEvent(QEvent.ToolTip, center, badge.mapToGlobal(center)))
    assert QToolTip.isVisible() and "延迟补偿" in QToolTip.text()
    QToolTip.hideText()

    before = monitor.settings.preview
    monkeypatch.setattr(monitor.settings, "save", lambda: False)
    form.cb_preview.setChecked(not before)
    assert monitor.settings.preview == form.cb_preview.isChecked() == before
    assert "保存失败" in monitor.settings_status.text()
    assert not monitor.settings_undo.isEnabled()


def test_日志栏目按房间号筛选同名主播(qapp, monitor):
    for rid in ("111", "222"):
        monitor._add_room(rid, RoomInfo(rid, nickname="同名主播"), start=False)
    for room_id, message in (("", "全局记录"), ("111", "甲房间"), ("222", "乙房间")):
        record = logging.LogRecord("test", logging.INFO, __file__, 0, message, (), None)
        record.room_id = room_id
        monitor.log_handler.emit(record)
    monitor.logs_btn.click()
    qapp.processEvents()
    page = monitor.log_page
    assert page.isVisible() and not monitor.monitor_page.isVisible()
    assert page.scope.currentText() == "软件总体"
    assert all(text in page.view.toPlainText() for text in ("全局记录", "甲房间", "乙房间"))
    page.scope.setCurrentIndex(page.scope.findData("111"))
    assert "甲房间" in page.view.toPlainText() and "乙房间" not in page.view.toPlainText()
    page.scope.setCurrentIndex(page.scope.findData("222"))
    assert "乙房间" in page.view.toPlainText() and "全局记录" not in page.view.toPlainText()
    monitor.monitor_btn.click()
    assert monitor.monitor_page.isVisible() and not page.isVisible()


@pytest.mark.parametrize("to_tray", [False, True])
def test_关闭询问的最小化保留后台工作(qapp, monitor, monkeypatch, to_tray):
    monkeypatch.setattr(monitor.tray, "available", to_tray)
    tray_notices = []
    monkeypatch.setattr(monitor.tray, "explain_hidden_once", lambda: tray_notices.append(True))
    labels = []

    def minimize():
        dialog = qapp.activeModalWidget()
        if isinstance(dialog, CloseDialog):
            labels.append(dialog.minimize_btn.text())
            dialog.minimize_btn.click()

    QTimer.singleShot(0, minimize)
    assert not monitor.close()
    assert labels == ["最小化到托盘" if to_tray else "最小化到任务栏"]
    assert monitor.tick.isActive()
    assert bool(tray_notices) == to_tray
    assert monitor.isHidden() if to_tray else monitor.isMinimized()


def test_退出选择包含正在录制时的确认(qapp, monitor, monkeypatch):
    shutdown = []
    confirmations = []
    monkeypatch.setattr(type(monitor.manager), "active_count", property(lambda _manager: 1))
    monkeypatch.setattr(monitor.manager, "shutdown", lambda **_kw: shutdown.append(True))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *_args: (confirmations.append(True), QMessageBox.Yes)[1])

    def choose_exit():
        dialog = qapp.activeModalWidget()
        if isinstance(dialog, CloseDialog):
            dialog.exit_btn.click()

    QTimer.singleShot(0, choose_exit)
    assert monitor.close() and monitor.isHidden()
    assert shutdown == [True] and confirmations == []


def test_关闭询问关闭后使用设置中的动作(qapp, monitor, monkeypatch):
    monitor.settings_btn.click()
    form = monitor.settings_form
    form.cb_ask_on_close.setChecked(False)
    form.close_action.setCurrentIndex(form.close_action.findData("minimize"))
    assert not monitor.settings.ask_on_close and monitor.settings.close_action == "minimize"

    monkeypatch.setattr("dylive.ui.window.CloseDialog", lambda *_args: pytest.fail("不该出现询问窗口"))
    assert not monitor.close() and monitor.isMinimized()
    monitor.showNormal()
    monitor.settings.close_action = "exit"
    with monkeypatch.context() as active:
        active.setattr(type(monitor.manager), "active_count", property(lambda _manager: 1))
        active.setattr(QMessageBox, "question", lambda *_args: pytest.fail("应直接执行默认的退出操作"))
        assert monitor.close() and monitor.isHidden()
