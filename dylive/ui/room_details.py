"""监测房间的实时数据和当前录制文件。"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QGridLayout, QListWidget,
                               QListWidgetItem, QVBoxLayout)

from ..recorder import Status
from ..room import RoomInfo
from ..utils import human_size
from .widgets import Card, StatTile, fit_dialog_size


class RoomDetailsDialog(QDialog):
    def __init__(self, room_id: str, name: str, parent=None):
        super().__init__(parent)
        self.room_id = room_id
        self.setWindowTitle("房间详情 · " + name)
        self._files: tuple[tuple[str, int], ...] | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(14)
        stats = Card("房间详情")
        grid = QGridLayout()
        grid.setSpacing(9)
        self.room_number = StatTile("房间号", room_id)
        number = self.room_number.value
        number.setToolTip(room_id + "\n右键可以复制房间号")
        number.setContextMenuPolicy(Qt.ActionsContextMenu)
        copy_number = QAction("复制房间号", number)
        copy_number.triggered.connect(self._copy_room_number)
        number.addAction(copy_number)
        self.online = StatTile("在线人数")
        self.written = StatTile("本场写入")
        self.chat_count = StatTile("已录弹幕")
        self.interactions = StatTile("礼物 / 关注")
        for index, tile in enumerate((self.room_number, self.online, self.written,
                                      self.chat_count, self.interactions)):
            grid.addWidget(tile, index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        stats.body.addLayout(grid)
        outer.addWidget(stats)

        files = Card("本场文件")
        self.files_list = QListWidget()
        self.files_list.setObjectName("filesList")
        self.files_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.files_list.setTextElideMode(Qt.ElideMiddle)
        self.files_list.setMinimumHeight(96)
        files.body.addWidget(self.files_list, 1)
        outer.addWidget(files, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText("关闭")
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        fit_dialog_size(self, QSize(560, 504), QSize(380, 416))

    def _copy_room_number(self) -> None:
        QApplication.clipboard().setText(self.room_id)

    def update_recording(self, info: RoomInfo | None, status: Status) -> None:
        self.online.set_value((info.online if info else "") or "—")
        self.written.set_value(human_size(status.total_bytes))
        self.chat_count.set_value(str(status.counts.get("chat", 0) + status.counts.get("emoji", 0)))
        self.interactions.set_value(str(status.counts.get("gift", 0) + status.counts.get("social", 0)))
        files = tuple(status.files)
        if files == self._files:
            return
        self._files = files
        self.files_list.clear()
        for name, size in files:
            item = QListWidgetItem(f"{human_size(size)}  ·  {name}")
            item.setToolTip(name)
            self.files_list.addItem(item)
        if not files:
            self.files_list.addItem("暂无文件")
