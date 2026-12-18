"""应用级更新状态随主窗口存活，重建设置表单不会丢失下载进度。"""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__, update_install, updates
from ..utils import human_size
from .widgets import Card, ElidedLabel, SectionHeading, separator

log = logging.getLogger("updates")
DAY = 86400


class _Report(QObject):
    done = Signal(object, str)
    progress = Signal(object, float)


class UpdateController(QObject):
    changed = Signal()
    restart = Signal()

    def __init__(self, settings, parent=None, *, provider=updates.check_github,
                 busy: Callable[[], bool] = lambda: False):
        super().__init__(parent)
        self.settings = settings
        self.provider = provider
        self.busy = busy
        self.variant = updates.edition()
        self.release: updates.Release | None = None
        self.staged: Path | None = None
        self.target = Path(sys.executable).resolve()
        self.phase = "idle"
        self.message = ""
        self.amount = 0
        self.speed = 0.
        self._closed = False
        self._manual = False
        self._cancel = threading.Event()
        self._report = _Report()
        self._report.done.connect(self._finished)
        self._report.progress.connect(self._progress)
        self._auto = QTimer(self, singleShot=True)
        self._auto.timeout.connect(self.auto_check)
        self._poll = QTimer(self, interval=1000)
        self._poll.timeout.connect(self._when_idle)
        self._was_busy = False

    @property
    def available(self) -> bool:
        if self.release is not None:
            return True
        tag = self.settings.available_update
        try:
            return (bool(tag) and tag != self.settings.skipped_update
                    and updates.version_key(tag) > updates.version_key(__version__))
        except updates.UpdateError:
            return False

    def schedule(self) -> None:
        self._auto.stop()
        if self.settings.auto_check_updates and not self._closed:
            self._auto.start(10_000)

    def auto_check(self) -> None:
        if self._closed or not self.settings.auto_check_updates:
            return
        now = time.time()
        last = self.settings.last_update_check
        age = now - last if 0 < last <= now else DAY
        if 0 <= age < DAY:
            self._auto.start(max(1000, int((DAY - age) * 1000)))
        elif self.phase == "idle":
            self.check(manual=False)
        else:
            self._auto.start(60_000)

    def _start(self, phase: str, work: Callable) -> None:
        self.phase = phase
        self.message = ""
        self.changed.emit()
        report, cancel = self._report, self._cancel

        def run():
            result, error = None, ""
            try:
                result = work()
            except updates.UpdateError as exc:
                error = str(exc)
            except Exception:  # 后台错误不能影响房间和队列
                log.exception("更新任务失败")
                error = "无法完成更新，请检查程序目录权限或稍后重试"
            if phase == "downloading" and result and cancel.is_set():
                update_install.cleanup(result.parent)
                result = None
            report.done.emit(result, error)

        threading.Thread(target=run, name="update-" + phase, daemon=True).start()

    def check(self, manual: bool = True) -> None:
        if self.phase != "idle" or self._closed:
            return
        self._manual = manual
        provider, variant = self.provider, self.variant
        self._start("checking", lambda: provider(variant))

    def _checked(self, release: updates.Release) -> None:
        newer = updates.version_key(release.tag) > updates.version_key(__version__)
        s = self.settings
        s.last_update_check = int(time.time())
        s.available_update = release.tag if newer else ""
        self.release = release if newer and (self._manual or s.skipped_update != release.tag) else None
        if not newer:
            self.message = ("已是最新版本" if updates.version_key(release.tag)
                            == updates.version_key(__version__) else "当前版本高于 GitHub 正式版")
        elif self.release is None:
            self.message = f"已跳过 {release.tag}"
        s.save()
        if s.auto_check_updates:
            self._auto.start(DAY * 1000)

    def skip(self) -> None:
        if self.phase == "idle" and self.release:
            self.settings.skipped_update = self.release.tag
            self.message = f"已跳过 {self.release.tag}，手动检查可再次查看"
            self.release = None
            self.settings.save()
            self.changed.emit()

    def download(self) -> None:
        if self.phase != "idle" or not self.release or not self.release.package or self._closed:
            return
        self._cancel = threading.Event()
        self.amount = self.speed = 0
        package, target = self.release.package, self.target
        cancel, progress = self._cancel, self._report.progress
        self._start("downloading", lambda: updates.download(package, target, cancel, progress.emit))

    def cancel(self) -> None:
        if self.phase == "downloading":
            self._cancel.set()
            self.message = "正在取消…"
        elif self.phase == "waiting":
            self.phase = "ready"
        else:
            return
        self.changed.emit()

    def _progress(self, amount, speed):
        if self.phase == "downloading" and not self._closed:
            self.amount, self.speed = amount, speed
            self.changed.emit()

    def _finished(self, result, error):
        if self._closed:
            if isinstance(result, Path):
                update_install.cleanup(result.parent)
            return
        previous, self.phase = self.phase, "idle"
        self.message = error
        if previous == "checking":
            if error:
                if not self._manual:
                    self.message = ""
                    log.info("自动检查更新失败，稍后重试")
                if self.settings.auto_check_updates:
                    self._auto.start(3600_000)
            else:
                self._checked(result)
        elif previous == "downloading":
            if self._cancel.is_set():
                if result:
                    update_install.cleanup(result.parent)
                self.message = "已取消下载"
            elif result:
                self.phase, self.staged = "ready", result
                self._was_busy = self.busy()
                self._poll.start()
        elif previous == "preparing":
            if error:
                self.discard()
                self.message = error
            else:
                self.phase = "ready"
                if self.busy():
                    self.message = "有新任务开始，请稍后重启"
                else:
                    self.restart.emit()
        if not self._closed:
            self.changed.emit()

    def install(self) -> None:
        if self.phase != "ready" or not self.staged or self._closed:
            return
        if self.busy():
            self.phase = "waiting"
            self.changed.emit()
            return
        path, target, sha = self.staged, self.target, self.release.package.sha256
        self._start("preparing", lambda: update_install.prepare(path, target, sha))

    def _when_idle(self):
        if self.phase not in ("ready", "waiting"):
            return
        busy = self.busy()
        if self.phase == "waiting" and not busy:
            self.phase = "ready"
            self.install()
        elif busy != self._was_busy:
            self._was_busy = busy
            self.changed.emit()

    def handoff(self) -> bool:
        if self.phase != "ready" or not self.staged or self.busy():
            return False
        try:
            update_install.handoff(self.staged, self.release.package.sha256)
        except (OSError, updates.UpdateError):
            self.message = "无法启动更新程序，请检查目录权限或前往 GitHub 下载"
            self.changed.emit()
            return False
        self.staged = None  # 辅助进程接管清理
        return True

    def discard(self):
        self._poll.stop()
        if self.staged is not None:
            update_install.cleanup(self.staged.parent)
            self.staged = None
        self.phase = "idle"
        self.message = ""
        self.changed.emit()

    def shutdown(self):
        self._closed = True
        self._auto.stop()
        self._cancel.set()
        self.discard()


def summary(notes: str) -> str:
    """最多三条说明，不执行远端 HTML，也不在卡片中嵌入陌生链接。"""
    lines = []
    for line in notes.splitlines():
        if not line.startswith(("- ", "* ")):
            continue
        line = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", line[2:]).replace("**", "").replace("`", "")
        if line:
            lines.append("·  " + (line[:48] + "…" if len(line) > 49 else line))
        if len(lines) == 3:
            break
    return "\n".join(lines)


class UpdateCard(Card):
    def __init__(self, controller: UpdateController, auto: QCheckBox):
        super().__init__("关于与更新")
        self.controller = controller
        top = QHBoxLayout()
        labels = QVBoxLayout()
        labels.setSpacing(4)
        self.version = QLabel(f"{APP_NAME}  v{__version__}   ·   {updates.EDITIONS[controller.variant]}")
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        labels.addWidget(self.version)
        labels.addWidget(self.status)
        top.addLayout(labels, 1)
        self.check = QPushButton("检查更新")
        self.check.setObjectName("ghost")
        self.check.clicked.connect(lambda: controller.check())
        top.addWidget(self.check)
        self.body.addLayout(top)
        auto.setToolTip("启动后在后台检查 GitHub 正式版，每 24 小时检查一次。下载前会征求你的确认。")
        self.body.addWidget(auto, 0, Qt.AlignLeft)
        self.details = QWidget()
        content = QVBoxLayout(self.details)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(10)
        content.addWidget(separator())
        row = QHBoxLayout()
        self.title = SectionHeading("")
        self.meta = ElidedLabel()
        self.meta.setObjectName("hint")
        row.addWidget(self.title)
        row.addWidget(self.meta, 1)
        content.addLayout(row)
        lines = QVBoxLayout()
        lines.setSpacing(5)
        self.notes = [QLabel() for _ in range(3)]
        for label in self.notes:
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            label.setObjectName("dialogDescription")
            lines.addWidget(label)
        content.addLayout(lines)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(8)
        self.bar.setTextVisible(False)
        content.addWidget(self.bar)
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setObjectName("hint")
        content.addWidget(self.detail)
        actions = QHBoxLayout()
        self.open = QPushButton("查看发布页")
        self.open.setObjectName("ghost")
        self.open.clicked.connect(self._open)
        self.secondary = QPushButton()
        self.secondary.setObjectName("ghost")
        self.secondary.clicked.connect(self._secondary)
        self.primary = QPushButton()
        self.primary.setObjectName("primary")
        self.primary.clicked.connect(self._primary)
        actions.addWidget(self.open)
        actions.addStretch()
        actions.addWidget(self.secondary)
        actions.addWidget(self.primary)
        content.addLayout(actions)
        self.body.addWidget(self.details)
        controller.changed.connect(self.refresh)
        self.refresh()

    def _open(self):
        r = self.controller.release
        QDesktopServices.openUrl(QUrl(r.page if r else updates.RELEASES))

    def _primary(self):
        c = self.controller
        if c.phase == "ready":
            c.install()
        elif c.phase == "idle":
            c.download()

    def _secondary(self):
        c = self.controller
        if c.phase == "idle":
            c.skip()
        elif c.phase == "ready":
            c.discard()
        else:
            c.cancel()

    def refresh(self):
        c = self.controller
        r, phase = c.release, c.phase
        self.check.setEnabled(phase == "idle")
        self.check.setText("检查中…" if phase == "checking" else "检查更新")
        last = c.settings.last_update_check
        stamp = ""
        if 0 < last <= time.time():
            stamp = "上次检查 " + datetime.fromtimestamp(last).strftime("%m-%d %H:%M")
        status = c.message
        if phase == "checking":
            status = "正在检查 GitHub 正式版…"
        elif c.available and not r:
            status = status or f"发现 {c.settings.available_update}，点击检查更新获取详情"
        elif status and stamp and status == "已是最新版本":
            status += "   ·   " + stamp
        self.status.setText(status or stamp or "更新来源为 GitHub Releases")
        self.details.setVisible(bool(r))
        if not r:
            return
        p = r.package
        self.title.setText(f"发现新版本 {r.tag}")
        self.meta.setText("  ·  ".join(i for i in (r.date, human_size(p.size) if p else "") if i))
        notes = summary(r.notes).splitlines()
        for index, label in enumerate(self.notes):
            label.setText(notes[index] if index < len(notes) else "")
            label.setVisible(bool(label.text()) and phase in ("idle", "checking"))
        self.bar.setVisible(phase == "downloading")
        self.primary.setVisible(bool(p) and phase in ("idle", "ready", "checking"))
        self.primary.setEnabled(phase != "checking")
        self.primary.setText("下载更新")
        self.secondary.setVisible(phase != "preparing")
        self.secondary.setEnabled(phase != "checking")
        self.secondary.setText("跳过此版本")
        detail = ""
        if phase == "downloading":
            percent = int(100 * c.amount / p.size)
            self.bar.setValue(percent)
            detail = f"{percent}%    {human_size(c.amount)} / {human_size(p.size)}    ·    {human_size(c.speed)}/s"
            self.secondary.setText("取消下载")
        elif phase == "ready":
            busy = c.busy()
            self.title.setText(f"{r.tag} 已就绪")
            self.primary.setText("空闲后更新" if busy else "重启并更新")
            self.secondary.setText("移除下载")
            detail = ("等待停止监测并完成队列任务后才能重启。" if busy
                      else "安装包已通过校验，重启后使用新版本。")
        elif phase == "waiting":
            self.title.setText("已预约更新")
            self.secondary.setText("取消预约")
            detail = "停止所有房间监测并完成处理队列后将自动重启。"
        elif phase == "preparing":
            detail = "正在复核安装包并准备重启…"
        elif not p:
            detail = ("请前往 GitHub 查看升级方式。" if c.variant in ("source", "other")
                      else "暂未获得本版本的可校验安装包，请稍后检查或前往 GitHub 查看。")
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
