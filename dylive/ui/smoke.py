"""打包成品的真实 Qt 交互冒烟测试。

这不是普通的 import 检查：它会通过 Qt 的测试输入接口发送鼠标和键盘事件，
实际操作主窗口各页面。发布构建使用隔离配置目录运行，不会碰用户设置。
"""

from __future__ import annotations

import os
import json
import shutil
import tempfile
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

from .chrome import CloseDialog

REPORT_ENV = "LUMINA_GUI_SMOKE_REPORT"


def _check(condition: bool, label: str, steps: list[str]) -> None:
    if not condition:
        raise AssertionError(label)
    steps.append("通过：" + label)


def exercise(window) -> list[str]:
    """像用户一样操作一次主窗口；失败时抛出带步骤的异常。"""
    app = QApplication.instance()
    if app is None:
        raise RuntimeError("QApplication 尚未创建")
    steps: list[str] = []
    app.processEvents()

    _check(window.isVisible(), "主窗口已显示", steps)
    screen = window.screen() or QApplication.primaryScreen()
    if screen is not None:
        available = screen.availableGeometry()
        _check(window.width() <= available.width(), "窗口宽度没有超出屏幕", steps)
        _check(window.height() <= available.height(), "窗口高度没有超出屏幕", steps)

    if window.caption.isVisible():
        _check(bool(window.windowFlags() & Qt.FramelessWindowHint), "窗口按钮位于应用页眉", steps)
        QTest.mouseClick(window.maximize_btn, Qt.LeftButton)
        app.processEvents()
        _check(window.isMaximized(), "可最大化窗口", steps)
        QTest.mouseClick(window.maximize_btn, Qt.LeftButton)
        app.processEvents()
        _check(not window.isMaximized(), "可还原窗口", steps)
        QTest.mouseClick(window.minimize_btn, Qt.LeftButton)
        app.processEvents()
        _check(window.isMinimized(), "可最小化窗口", steps)
        window.showNormal()
        app.processEvents()

    # 输入框：真正发送键盘事件，但不点添加，避免访问任意直播间。
    window.input.clear()

    _check(window.library_btn.isEnabled(), "录像库入口可用", steps)
    window.input.setFocus()
    QTest.keyClicks(window.input, "123456789")
    _check(window.input.text() == "123456789", "直播间输入框可键入", steps)
    window.input.clear()

    if not window.rows:
        _check(window.empty_workspace.isVisible() and not window.preview_area.isVisible(),
               "添加房间前显示空状态", steps)
    tabs = window.detail_tabs
    if tabs.isVisible():
        for index in range(tabs.count()):
            QTest.mouseClick(tabs.tabBar(), Qt.LeftButton,
                             pos=tabs.tabBar().tabRect(index).center())
            app.processEvents()
            _check(tabs.currentIndex() == index, "预览标签 %d 可点击" % (index + 1), steps)
    if window.view_filter.isVisible():
        original_filter = window.view_filter.currentIndex()
        window.view_filter.setFocus()
        QTest.keyClick(window.view_filter, Qt.Key_End)
        _check(window.view_filter.currentIndex() == window.view_filter.count() - 1,
               "弹幕筛选可用键盘切换", steps)
        window.view_filter.setCurrentIndex(original_filter)

    title_origin = window.page_title.mapTo(window, QPoint())
    QTest.mouseClick(window.logs_btn, Qt.LeftButton)
    app.processEvents()
    _check(window.log_page.isVisible() and window.log_page.scope.currentText() == "软件总体",
           "左侧运行日志栏目可打开", steps)
    _check(window.page_title.text() == "运行日志" and window.page_title.mapTo(window, QPoint()) == title_origin,
           "运行日志标题与直播监测对齐", steps)
    QTest.mouseClick(window.monitor_btn, Qt.LeftButton)
    app.processEvents()
    _check(window.monitor_page.isVisible(), "可返回直播监测", steps)

    QTest.mouseClick(window.settings_btn, Qt.LeftButton)
    app.processEvents()
    form = window.settings_form
    _check(form.isVisible() and app.activeModalWidget() is None and window.settings_btn.isChecked(),
           "设置在主窗口打开", steps)
    _check(window.page_title.text() == "设置" and window.page_title.mapTo(window, QPoint()) == title_origin,
           "设置标题与直播监测对齐", steps)
    scroll = form.findChild(QScrollArea)
    _check(scroll is not None, "设置内容可以滚动", steps)
    form.update_link.click()
    app.processEvents()
    _check(form.update_card.check.isEnabled() and not form.update_card.details.isVisible(),
           "关于与更新默认收起，手动检查可用", steps)
    auto = form.cb_auto_update.isChecked()
    form.cb_auto_update.click()
    _check(form.cb_auto_update.isChecked() != auto and window.settings.auto_check_updates != auto,
           "切换自动检查更新会立即保存", steps)
    QTest.mouseClick(window.settings_undo, Qt.LeftButton)
    _check(form.cb_auto_update.isChecked() == window.settings.auto_check_updates == auto
           and not window.settings_undo.isEnabled(), "可撤销本次设置修改", steps)
    scroll.ensureWidgetVisible(form.cb_preview, 20, 20)
    app.processEvents()
    was_video = form.cb_preview.isChecked()
    was_chat = form.cb_danmaku_preview.isChecked()
    form.cb_preview.click()
    _check(form.cb_preview.isChecked() != was_video and form.cb_danmaku_preview.isChecked() == was_chat,
           "可独立切换直播画面预览", steps)
    form.cb_danmaku_preview.click()
    _check(form.cb_danmaku_preview.isChecked() != was_chat and form.cb_preview.isChecked() != was_video,
           "可独立切换实时弹幕预览", steps)

    scroll.ensureWidgetVisible(form.theme_mode, 20, 20)
    app.processEvents()
    dropdown = form.theme_mode
    dropdown.setCurrentIndex(dropdown.findData("light"))
    dropdown.setFocus()
    QTest.keyClick(dropdown, Qt.Key_F4)
    app.processEvents()
    _check(dropdown.options.isVisible(), "下拉菜单可展开", steps)
    QTest.keyClick(dropdown.options, Qt.Key_Down)
    QTest.keyClick(dropdown.options, Qt.Key_Down)
    QTest.keyClick(dropdown.options, Qt.Key_Return)
    _check(dropdown.currentData() == "system" and not dropdown.options.isVisible(),
           "设置页可用键盘选择跟随系统", steps)

    menu = window.theme_btn.menu()
    opened = []

    def choose_system_theme():
        opened.append(menu.isVisible())
        if menu.isVisible():
            menu.setActiveAction(window.theme_actions["system"])
            QTest.keyClick(menu, Qt.Key_Return)
            menu.hide()

    QTimer.singleShot(0, choose_system_theme)
    QTest.mouseClick(window.theme_btn, Qt.LeftButton)
    app.processEvents()
    _check(opened == [True] and window.settings.theme == "system"
           and window.theme_actions["system"].isChecked(), "侧栏主题菜单可选择跟随系统", steps)

    scroll.ensureWidgetVisible(form.cb_ask_on_close, 20, 20)
    was_asking = form.cb_ask_on_close.isChecked()
    form.cb_ask_on_close.click()
    _check(form.close_action.isEnabled() == was_asking, "可切换关闭询问及默认操作", steps)
    form.cb_ask_on_close.click()

    scroll.ensureWidgetVisible(form.cb_embed, 20, 20)
    app.processEvents()
    was_embed = form.cb_embed.isChecked()
    form.cb_embed.setFocus()
    QTest.keyClick(form.cb_embed, Qt.Key_Space)
    _check(form.cb_sub_replace.isEnabled() != was_embed, "字幕总开关会联动子选项", steps)
    if form.cb_tray.isChecked():
        scroll.ensureWidgetVisible(form.cb_tray, 20, 20)
        form.cb_tray.setFocus()
        QTest.keyClick(form.cb_tray, Qt.Key_Space)
        _check(not form.cb_tray.isChecked(), "托盘开关可操作", steps)
        _check(not form.cb_notify.isEnabled(), "关闭托盘会禁用托盘通知", steps)

    QTest.mouseClick(window.settings_undo, Qt.LeftButton)
    _check(window.settings.preview == was_video and window.settings.danmaku_preview == was_chat,
           "撤销时预览与弹幕开关同时恢复", steps)
    form.cb_preview.click()
    QTest.mouseClick(window.library_btn, Qt.LeftButton)
    app.processEvents()
    library = window.library_page
    _check(library.isVisible() and app.activeModalWidget() is None and window.library_btn.isChecked(),
           "录像库在主窗口打开", steps)
    _check(window.page_title.text() == "录像库" and window.page_title.mapTo(window, QPoint()) == title_origin,
           "录像库标题与直播监测对齐", steps)
    tabs = library.tabs
    _check(tabs.count() == 3, "录像、处理队列与弹幕搜索标签存在", steps)
    for index in range(tabs.count()):
        QTest.mouseClick(tabs.tabBar(), Qt.LeftButton, pos=tabs.tabBar().tabRect(index).center())
        _check(tabs.currentIndex() == index, "录像库标签页 %d 可点击" % (index + 1), steps)
    QTest.mouseClick(window.settings_btn, Qt.LeftButton)
    _check(form.isVisible() and window.settings.preview == form.cb_preview.isChecked() != was_video
           and not window.settings_undo.isEnabled(), "再次进入设置以已保存的选项为准", steps)
    form.cb_preview.click()
    QTest.mouseClick(window.settings_undo, Qt.LeftButton)
    _check(window.settings.preview == form.cb_preview.isChecked() != was_video,
           "撤销只恢复本次进入时的设置", steps)
    form.cb_preview.click()
    QTest.mouseClick(window.monitor_btn, Qt.LeftButton)

    _exercise_recording_features(app, steps)

    # 空列表下点开始/停止不应崩溃；有用户房间时不触碰，避免意外开录。
    if not window.rows:
        QTest.mouseClick(window.start_all_btn, Qt.LeftButton)
        QTest.mouseClick(window.stop_all_btn, Qt.LeftButton)
        app.processEvents()
        _check(window.manager.active_count == 0, "空列表开始/停止安全", steps)

    _check(window.more_btn.menu() is not None
           and len(window.more_btn.menu().actions()) >= 3,
           "低频操作已收进更多菜单", steps)

    if window.settings.ask_on_close:
        choice = []

        def cancel_close() -> None:
            dialog = app.activeModalWidget()
            if isinstance(dialog, CloseDialog):
                choice.extend((dialog.minimize_btn.text(), dialog.exit_btn.text()))
                QTest.keyClick(dialog, Qt.Key_Escape)
            elif dialog is not None:
                dialog.reject()

        QTimer.singleShot(0, cancel_close)
        if window.caption.isVisible():
            QTest.mouseClick(window.close_btn, Qt.LeftButton)
        else:
            window.close()
        _check(choice and choice[0].startswith("最小化") and choice[1] == "直接退出"
               and window.isVisible(), "关闭时可选择最小化、退出或取消", steps)

    return steps


def _exercise_recording_features(app, steps):
    """覆盖独立方案与播放器的打包依赖；合成媒体路径由构建验证环境提供。"""
    from ..library import scan_library
    from ..replay import save_metadata
    from .replay import ReplayDialog
    from .settings import AppSettings, RoomProfileDialog

    settings = AppSettings()
    profile = RoomProfileDialog(settings, "123", "测试主播")
    profile.show()
    profile.independent.setFocus()
    QTest.keyClick(profile.independent, Qt.Key_Space)
    _check(profile.form.quality.isEnabled(), "独立录制方案可启用", steps)
    profile.form.quality.setCurrentIndex(profile.form.quality.findData("HD1"))
    tabs = profile.form.recording_tabs
    _check(tabs.count() == 3, "主播方案包含三个录制标签页", steps)
    QTest.mouseClick(tabs.tabBar(), Qt.LeftButton, pos=tabs.tabBar().tabRect(2).center())
    app.processEvents()
    _check(tabs.currentIndex() == 2 and profile.form.sub_style.isVisible(),
           "可切换主播方案的弹幕字幕设置", steps)
    profile.apply_to(settings)
    _check(settings.effective_for("123").quality == "HD1" and settings.quality == "origin",
           "独立方案不改变全局设置", steps)
    profile.reject()

    with tempfile.TemporaryDirectory(prefix="lumina-replay-smoke-") as tmp:
        prefix = Path(tmp) / "20261020_200000_测试回放"
        prefix.with_suffix(".jsonl").write_text(json.dumps({"offset": .5, "user_name": "用户",
            "content": "回放测试", "kind": "chat"}), encoding="utf-8")
        media = os.environ.get("LUMINA_GUI_SMOKE_MEDIA", "")
        if media:
            path = prefix.with_suffix(".mp4")
            shutil.copyfile(media, path)
            save_metadata(prefix, "123", [{"file": path.name, "start": 0, "duration": 4}], {})
        dialog = ReplayDialog(scan_library(Path(tmp))[0])
        frames = []
        dialog.video.videoSink().videoFrameChanged.connect(lambda frame: frames.append(frame.isValid()))
        dialog.audio.setMuted(True)
        dialog.show()

        def wait(predicate):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not predicate():
                app.processEvents()
                QTest.qWait(20)
            return predicate()

        try:
            _check(wait(lambda: dialog.model.rowCount() == 1), "回放窗口可读取弹幕", steps)
            dialog.search.setText("用户")
            app.processEvents()
            _check(dialog.model.rowCount() == 1, "回放搜索可用", steps)
            if media:
                _check(wait(lambda: dialog.player.isSeekable()), "回放视频可定位", steps)
                dialog.seek_event(.5)
                _check(wait(lambda: any(frames) and dialog.player.position() >= 500),
                       "成品播放器可解码视频并按弹幕跳转", steps)
        finally:
            dialog.reject()
        _check(dialog.player.source().isEmpty(), "关闭回放会释放媒体文件", steps)


def _write_report(text: str) -> None:
    target = os.environ.get(REPORT_ENV, "")
    if not target:
        return
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def schedule(window) -> None:
    """主窗口进入事件循环后执行，并用进程退出码报告结果。"""
    app = QApplication.instance()

    def run() -> None:
        try:
            steps = exercise(window)
            _write_report("\n".join(steps) + "\n")
            code = 0
        except Exception:  # noqa: BLE001 - 成品测试需要完整失败报告
            _write_report(traceback.format_exc())
            code = 2
        window._quitting = True
        window.close()
        app.exit(code)

    QTimer.singleShot(500, run)
