"""主界面的运行日志栏目，支持按房间查看本次运行的记录。"""

from __future__ import annotations

import logging
import threading
from collections import deque

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)

from .theme import HEADER_HEIGHT
from .widgets import Card, ComboBox

LOG_LIMIT = 4000
LogLine = tuple[str, str]


class QueueLogHandler(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self._lines: deque[LogLine] = deque(maxlen=LOG_LIMIT)
        self._lock = threading.Lock()
        self.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s  %(name)-12s %(message)s",
                                            datefmt="%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:  # noqa: BLE001 - 格式化失败不能拖垮录制线程
            return
        with self._lock:
            self._lines.append((getattr(record, "room_id", ""), line))

    def drain(self, limit: int = 200) -> list[LogLine]:
        with self._lock:
            return [self._lines.popleft() for _ in range(min(limit, len(self._lines)))]


class LogPage(QWidget):
    def __init__(self):
        super().__init__()
        self._lines: deque[LogLine] = deque(maxlen=LOG_LIMIT)
        self._rooms: dict[str, int] = {}
        outer = QVBoxLayout(self)
        self.toolbar = QWidget()
        controls = QHBoxLayout(self.toolbar)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(8)
        controls.addStretch(1)
        self.scope = ComboBox()
        self.scope.setAccessibleName("日志范围")
        self.scope.addItem("软件总体", "")
        self.scope.currentIndexChanged.connect(self._render)
        self.scope.setSizeAdjustPolicy(ComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.scope.setMinimumWidth(226)
        self.scope.setMaximumWidth(400)
        self.scope.setFixedHeight(HEADER_HEIGHT)
        controls.addWidget(self.scope)
        self.open_folder = QPushButton("打开日志目录")
        self.open_folder.setObjectName("ghost")
        self.open_folder.setToolTip("打开目录可查阅保存的历史日志。")
        self.open_folder.setFixedHeight(HEADER_HEIGHT)
        self.open_folder.setCursor(Qt.PointingHandCursor)
        controls.addWidget(self.open_folder)

        card = Card()
        self.view = QPlainTextEdit()
        self.view.setObjectName("logView")
        self.view.setReadOnly(True)
        self.view.setAccessibleName("日志记录")
        self.view.setPlaceholderText("暂无日志")
        self.view.setMaximumBlockCount(LOG_LIMIT)
        card.body.addWidget(self.view, 1)
        outer.addWidget(card, 1)

    def register_room(self, room_id: str, name: str) -> None:
        label = f"{name} · {room_id}" if name else f"房间 {room_id}"
        if room_id in self._rooms:
            index = self._rooms[room_id]
            if self.scope.itemText(index) != label:
                self.scope.setItemText(index, label)
            return
        self._rooms[room_id] = self.scope.count()
        self.scope.addItem(label, room_id)

    def append_lines(self, lines: list[LogLine]) -> None:
        if not lines:
            return
        self._lines.extend(lines)
        for room_id, _text in lines:
            if room_id and room_id not in self._rooms:
                self.register_room(room_id, "")
        if not self.isVisible():
            return
        text = self._filtered(lines)
        if text:
            scroll = self.view.verticalScrollBar()
            at_end = scroll.value() >= scroll.maximum() - 2
            position = scroll.value()
            self.view.appendPlainText(text)
            scroll.setValue(scroll.maximum() if at_end else position)

    def _filtered(self, lines) -> str:
        room_id = self.scope.currentData()
        return "\n".join(text for key, text in lines if not room_id or key == room_id)

    def _render(self) -> None:
        self.scope.setToolTip(self.scope.currentText())
        self.view.setPlainText(self._filtered(self._lines))
        scroll = self.view.verticalScrollBar()
        scroll.setValue(scroll.maximum())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._render()
