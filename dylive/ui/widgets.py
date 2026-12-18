"""界面里复用的小部件。

配色尽量交给 QSS（objectName + 全局样式表），换主题时只要重新 setStyleSheet
就整体生效。只有 QSS 表达不了的地方（弹幕按类型上色）才去 theme.palette() 取。
"""

from __future__ import annotations

from collections import deque
from html import escape
from textwrap import fill
from typing import Optional, Sequence

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QPoint, QPointF,
                            QSortFilterProxyModel, QSize, Qt)
from PySide6.QtGui import (QBrush, QColor, QEnterEvent, QImage, QPainter, QPainterPath, QPen,
                           QPixmap)
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel,
                               QMenu, QSizePolicy, QToolTip, QVBoxLayout, QWidget)

from ..utils import clock
from . import theme
from .theme import KIND_LABELS

STATE_PILL = {
    "recording": ("● 录制中", "pillRec"),
    "processing": ("处理中", "pillWait"),
    "waiting":   ("守候中", "pillWait"),
    "starting":  ("启动中", "pillWait"),
    "error":     ("出错", "pillError"),
    "idle":      ("未开始", "pillOff"),
}


def rounded_pixmap(data: bytes, w: int, h: int, radius: int) -> Optional[QPixmap]:
    """把图片裁成圆角矩形，居中裁剪不变形。"""
    src = QPixmap()
    if not data or not src.loadFromData(data):
        return None
    scaled = src.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    cropped = scaled.copy(max(0, (scaled.width() - w) // 2),
                          max(0, (scaled.height() - h) // 2), w, h)

    out = QPixmap(w, h)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, w, h, radius, radius)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, cropped)
    painter.end()
    return out


def circular_pixmap(data: bytes, size: int) -> Optional[QPixmap]:
    return rounded_pixmap(data, size, size, size // 2)


def set_pill(label: QLabel, state: str) -> None:
    """按状态换 objectName，让 QSS 重新上色。"""
    text, name = STATE_PILL.get(state, STATE_PILL["idle"])
    if label.text() != text:
        label.setText(text)
    if label.objectName() != name:
        label.setObjectName(name)
        label.style().unpolish(label)
        label.style().polish(label)
        label.updateGeometry()


class ElidedLabel(QLabel):
    """一行动态文本。窄窗口中可省略中间或尾部，保留完整文本供复制和提示。"""

    def __init__(self, text: str = "", *, elide=Qt.ElideRight):
        super().__init__(text)
        self._elide = elide
        self.setTextFormat(Qt.PlainText)
        self.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

    def minimumSizeHint(self) -> QSize:
        size = super().minimumSizeHint()
        size.setWidth(0)
        return size

    def paintEvent(self, event) -> None:
        rect = self.contentsRect()
        text = self.text()
        metrics = self.fontMetrics()
        if metrics.horizontalAdvance(text) <= rect.width():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(rect, self.alignment(), metrics.elidedText(text, self._elide, rect.width()))


class HelpBadge(QWidget):
    """小号的悬停提示，图形和圆环使用同一个中心点。"""

    def __init__(self, title: str, message: str = "", *, warning: bool = False):
        super().__init__()
        self.setObjectName("helpBadge")
        self.warning = warning
        self.setFixedSize(16, 16)
        self.setAccessibleName(title)
        self.set_message(message)

    def set_message(self, message: str) -> None:
        if message == self.accessibleDescription():
            return
        lines = [line for paragraph in message.splitlines()
                 for line in fill(paragraph, width=24).split("\n")]
        wrapped = "<br>".join(f"<nobr>{escape(line)}</nobr>" for line in lines)
        self.setToolTip(f"<p>{wrapped}</p>" if message else "")
        self.setAccessibleDescription(message)

    def enterEvent(self, event: QEnterEvent) -> None:
        super().enterEvent(event)
        if self.toolTip():
            QToolTip.showText(event.globalPosition().toPoint(), self.toolTip(), self, self.rect())

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = QColor(theme.palette()["amber" if self.warning else "muted"])
        pen = QPen(color, 1.0, Qt.SolidLine, Qt.RoundCap)
        painter.setPen(pen)
        center = QPointF(8, 8)
        painter.drawEllipse(center, 6, 6)
        painter.drawLine(QPointF(8, 5), QPointF(8, 8))
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(8, 10.6), 0.8, 0.8)


class SectionHeading(QLabel):
    def __init__(self, title: str, *, style: str = "cardTitle"):
        super().__init__(title)
        self.setTextFormat(Qt.PlainText)
        self.setObjectName(style)


class PopupMenu(QMenu):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)


class ComboBox(QComboBox):
    """用与操作菜单相同的弹出面板展示下拉选项。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.options = PopupMenu(self)
        self.options.triggered.connect(self._select_option)
        self.options.aboutToHide.connect(super().hidePopup)

    def showPopup(self) -> None:
        menu = self.options
        menu.clear()
        current = None
        for row in range(self.count()):
            action = menu.addAction(self.itemIcon(row), self.itemText(row).replace("&", "&&"))
            index = self.model().index(row, self.modelColumn(), self.rootModelIndex())
            action.setEnabled(bool(index.flags() & Qt.ItemIsEnabled))
            action.setData(row)
            if row == self.currentIndex():
                current = action
        if current is not None:
            menu.setActiveAction(current)
        menu.setMinimumWidth(self.width())
        position = self.mapToGlobal(QPoint(0, self.height() + 4))
        screen = self.screen()
        if screen is not None and position.y() + menu.sizeHint().height() > screen.availableGeometry().bottom():
            position.setY(self.mapToGlobal(QPoint()).y() - menu.sizeHint().height() - 4)
        menu.popup(position)

    def hidePopup(self) -> None:
        self.options.hide()
        super().hidePopup()

    def _select_option(self, action) -> None:
        index = action.data()
        self.setCurrentIndex(index)
        self.activated.emit(index)
        self.textActivated.emit(self.currentText())


class Card(QFrame):
    """带标题的圆角卡片，内容塞进 self.body。"""

    MARGINS = (16, 14, 16, 14)

    def __init__(self, title: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(*self.MARGINS)
        outer.setSpacing(12)

        if title:
            outer.addWidget(SectionHeading(title))

        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(12)
        outer.addLayout(self.body)

    def set_embedded(self, embedded: bool) -> None:
        """放进标签页时沿用外层卡片的边框和留白。"""
        name = "embeddedPreview" if embedded else "card"
        if name == self.objectName():
            return
        self.setObjectName(name)
        margins = (0, 3, 0, 0) if embedded else self.MARGINS
        self.layout().setContentsMargins(*margins)
        self.style().unpolish(self)
        self.style().polish(self)


class StatTile(QFrame):
    """一个指标：大号数值 + 说明文字。"""

    def __init__(self, label: str, value: str = "—"):
        super().__init__()
        self.setObjectName("statTile")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 10)
        lay.setSpacing(4)
        self.value = ElidedLabel(value)
        self.value.setObjectName("statValue")
        caption = ElidedLabel(label)
        caption.setObjectName("statLabel")
        lay.addWidget(caption)
        lay.addWidget(self.value)

    def set_value(self, text: str) -> None:
        if text != self.value.text():
            self.value.setText(text)
            self.value.setToolTip(text)


class PreviewView(QWidget):
    """实时画面。

    自己画，不用 QLabel + setPixmap：早先的版本为了让竖屏画面不留黑边，会在
    resizeEvent 里反过来改自己的 maximumWidth，结果和布局系统互相触发，宽度要
    好几轮才收敛，缩放窗口时肉眼可见地抖。自绘就没有这个反馈环 —— 控件老实
    占满分给它的位置，画面按比例居中缩放，尺寸永远一次到位。

    有画面时用深色填充留边，等待画面时用主题色显示当前状态。
    """

    BACKDROP = "#161716"
    DEFAULT_ASPECT = 9 / 16         # 抖音默认竖屏

    def __init__(self, hint: str = "暂无直播画面"):
        super().__init__()
        self.setObjectName("preview")
        self.setMinimumSize(120, 90)
        # 高度跟着宽度按画面比例走。用 Qt 原生的 heightForWidth，而不是自己在
        # resizeEvent 里改尺寸 —— 后者会和布局互相触发，之前就因为这个抖过。
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._hint = hint
        self._frame: Optional[QPixmap] = None
        self._scaled: Optional[QPixmap] = None   # 按当前控件尺寸缩好的那一份
        self._aspect = self.DEFAULT_ASPECT

    def hasHeightForWidth(self) -> bool:
        return self.sizePolicy().hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        if self._frame is None:
            return max(90, min(180, int(width * 0.70)))
        return max(90, int(width / self._aspect))

    def show_image(self, img: QImage) -> None:
        """收下一帧已经解好码的画面。解码在别的线程做完了，这里只贴图。"""
        if img.isNull() or img.height() <= 0:
            return
        self._set_frame(QPixmap.fromImage(img))

    def show_frame(self, data: bytes) -> None:
        """从原始字节收一帧。只有测试和静态图会走这条路。"""
        pix = QPixmap()
        if not pix.loadFromData(data) or pix.height() <= 0:
            return
        self._set_frame(pix)

    def _set_frame(self, pix: QPixmap) -> None:
        first_frame = self._frame is None
        self._frame = pix
        self._scaled = None
        aspect = pix.width() / pix.height()
        if first_frame or abs(aspect - self._aspect) > 0.01:
            self._aspect = aspect       # 横屏/竖屏切换，让布局重算高度
            self.updateGeometry()
        self.update()

    def clear_frame(self, hint: str = "") -> None:
        hint = hint or self._hint
        if self._frame is None and hint == self._hint:
            return          # 已经是这个样子了，别每 120ms 白重绘一次
        had_frame = self._frame is not None
        self._frame = None
        self._scaled = None
        self._hint = hint
        self._aspect = self.DEFAULT_ASPECT
        if had_frame:
            self.updateGeometry()
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._scaled = None

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        rect = self.rect()
        path = QPainterPath()
        radius = theme.CONTROL_RADIUS
        path.addRoundedRect(rect.x(), rect.y(), rect.width(), rect.height(), radius, radius)
        painter.setClipPath(path)

        if self._frame is None:
            colors = theme.palette()
            painter.fillPath(path, QColor(colors["surface2"]))
            painter.setPen(QPen(QColor(colors["border"]), 2))
            painter.drawPath(path)
            painter.setPen(QColor(colors["muted"]))
            painter.drawText(rect.adjusted(10, 6, -10, -6),
                             Qt.AlignCenter | Qt.TextWordWrap, self._hint)
            return
        painter.fillPath(path, QColor(self.BACKDROP))

        # 缩放结果缓存起来：paintEvent 不只在新帧到达时触发（遮挡、切主题、
        # 滚动都会触发），每次都重缩一遍纯属白干
        if self._scaled is None:
            self._scaled = self._frame.scaled(rect.size(), Qt.KeepAspectRatio,
                                              Qt.SmoothTransformation)
        scaled = self._scaled
        painter.drawPixmap((rect.width() - scaled.width()) // 2,
                           (rect.height() - scaled.height()) // 2, scaled)


class RoomRow(QWidget):
    """监测列表中的头像、昵称、状态与录制时长。"""

    AVATAR = 32

    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 7, 8, 7)
        lay.setSpacing(8)

        self.avatar = QLabel()
        self.avatar.setFixedSize(self.AVATAR, self.AVATAR)
        self.avatar.setAlignment(Qt.AlignCenter)
        self._reset_avatar()
        lay.addWidget(self.avatar, 0, Qt.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(4)
        self.name = ElidedLabel("—")
        self.name.setObjectName("rowName")
        self.pill = QLabel()
        self.pill.setObjectName("pillOff")
        col.addWidget(self.name)
        status = QHBoxLayout()
        status.setSpacing(7)
        status.addWidget(self.pill, 0, Qt.AlignVCenter)
        self.meta = ElidedLabel()
        self.meta.setObjectName("rowMeta")
        status.addWidget(self.meta, 1)
        col.addLayout(status)
        lay.addLayout(col, 1)

    def _reset_avatar(self) -> None:
        self.avatar.setStyleSheet(
            "background: %s; color: %s; border-radius: %dpx; font-weight: 600;"
            % (theme.palette()["border"], theme.palette()["dim"], self.AVATAR // 2))

    def set_avatar(self, data: bytes) -> None:
        pix = circular_pixmap(data, self.AVATAR)
        if pix:
            self.avatar.setPixmap(pix)

    def update_row(self, name: str, state: str, meta: str) -> None:
        if name != self.name.text():
            self.name.setText(name)
            self.name.setToolTip(name)
            if self.avatar.pixmap().isNull():
                self.avatar.setText(name[:1])
        if meta != self.meta.text():
            self.meta.setText(meta)
        self.meta.setVisible(bool(meta))
        set_pill(self.pill, state)

    def sizeHint(self) -> QSize:
        return QSize(182, 65)


class RoomHeader(QWidget):
    """当前房间的名称、标题、录制状态和时长。"""

    AVATAR = 52

    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        self.avatar = QLabel()
        self.avatar.setFixedSize(self.AVATAR, self.AVATAR)
        self.avatar.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.avatar, 0, Qt.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(5)
        self.nickname = ElidedLabel()
        self.nickname.setObjectName("nickname")
        col.addWidget(self.nickname)
        self.title = QLabel()
        self.title.setObjectName("roomTitle")
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        title_policy = self.title.sizePolicy()
        title_policy.setHorizontalPolicy(QSizePolicy.Ignored)
        self.title.setSizePolicy(title_policy)
        col.addWidget(self.title)
        status = QHBoxLayout()
        status.setSpacing(9)
        self.pill = QLabel()
        self.pill.setObjectName("pillOff")
        self.pill.setAlignment(Qt.AlignCenter)
        status.addWidget(self.pill)
        self.elapsed = QLabel()
        self.elapsed.setObjectName("roomElapsed")
        status.addWidget(self.elapsed)
        self.notice = HelpBadge("录制提示", warning=True)
        status.addWidget(self.notice)
        status.addStretch(1)
        col.addLayout(status)
        lay.addLayout(col, 1)
        self.show_empty()

    def _reset_avatar(self) -> None:
        self.avatar.setStyleSheet(
            "background: %s; color: %s; border-radius: %dpx; font-weight: 600;"
            % (theme.palette()["border"], theme.palette()["dim"], self.AVATAR // 2))

    def set_avatar(self, data: bytes) -> None:
        pix = circular_pixmap(data, self.AVATAR)
        if pix:
            self.avatar.setPixmap(pix)

    def clear_avatar(self) -> None:
        self.avatar.setPixmap(QPixmap())
        self._reset_avatar()

    def show_room(self, nickname: str, title: str, state: str, elapsed: float) -> None:
        if self.nickname.text() != nickname:
            self.nickname.setText(nickname)
            self.nickname.setToolTip(nickname)
        if self.title.text() != title:
            self.title.setText(title)
            self.title.setToolTip(title)
        self.title.setVisible(bool(title))
        if self.avatar.pixmap().isNull():
            self.avatar.setText(nickname[:1])
        set_pill(self.pill, state)
        self.pill.show()
        recording = state == "recording"
        self.elapsed.setText(clock(elapsed) if recording else "")
        self.elapsed.setVisible(recording)

    def set_notice(self, message: str) -> None:
        self.notice.set_message(message)
        self.notice.setVisible(bool(message))

    def show_empty(self) -> None:
        self.nickname.setText("未选择房间")
        self.nickname.setToolTip("")
        self.title.clear()
        self.title.setToolTip("")
        self.title.hide()
        self.clear_avatar()
        self.avatar.setText("–")
        self.pill.hide()
        self.elapsed.hide()
        self.set_notice("")


class DanmakuModel(QAbstractTableModel):
    """弹幕表格。用 deque 存最近若干条，超出上限从头裁。"""

    HEADERS = ("时间", "类型", "用户", "内容")

    def __init__(self, limit: int = 3000):
        super().__init__()
        self._rows: deque = deque()
        self._limit = limit
        self._colors = theme.kind_colors()

    # -- Qt 接口 ----------------------------------------------------------

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        ev = self._rows[index.row()]
        col = index.column()

        if role == Qt.DisplayRole:
            if col == 0:
                return clock(ev.offset)
            if col == 1:
                return KIND_LABELS.get(ev.kind, ev.kind)
            if col == 2:
                return ev.user_name or "—"
            # 进场/关注这类消息的正文本来就是「昵称 来了」，昵称已经在上一列了
            text = ev.content
            if (ev.kind in ("member", "social", "like", "gift", "fansclub")
                    and ev.user_name and text.startswith(ev.user_name)):
                text = text[len(ev.user_name):].lstrip(" ：:") or text
            return text
        if role == Qt.ForegroundRole:
            key = ev.kind if col == 3 else "member"
            return QBrush(QColor(self._colors.get(key, self._colors["room_notice"])))
        if role == Qt.ToolTipRole and col == 3:
            return ev.content
        return None

    # -- 自用 -------------------------------------------------------------

    def extend(self, events: Sequence) -> None:
        if not events:
            return
        events = list(events)[-self._limit:]

        overflow = len(self._rows) + len(events) - self._limit
        if overflow > 0:
            drop = min(overflow, len(self._rows))
            self.beginRemoveRows(QModelIndex(), 0, drop - 1)
            for _ in range(drop):
                self._rows.popleft()
            self.endRemoveRows()

        start = len(self._rows)
        self.beginInsertRows(QModelIndex(), start, start + len(events) - 1)
        self._rows.extend(events)
        self.endInsertRows()

    def replace(self, events: Sequence) -> None:
        self.beginResetModel()
        self._rows = deque(list(events)[-self._limit:])
        self.endResetModel()

    def clear(self) -> None:
        self.beginResetModel()
        self._rows.clear()
        self.endResetModel()

    def restyle(self) -> None:
        self._colors = theme.kind_colors()
        if self._rows:
            self.dataChanged.emit(self.index(0, 0),
                                  self.index(len(self._rows) - 1, len(self.HEADERS) - 1),
                                  [Qt.ForegroundRole])

    def event_at(self, row: int):
        return self._rows[row] if 0 <= row < len(self._rows) else None


class KindFilter(QSortFilterProxyModel):
    """按事件类型过滤弹幕列表。kinds 为 None 表示不过滤。"""

    def __init__(self):
        super().__init__()
        self.kinds: Optional[set] = None

    def set_kinds(self, kinds: Optional[Sequence[str]]) -> None:
        updated = set(kinds) if kinds is not None else None
        # Qt 6.9 起用 begin/endFilterChange；旧版 PySide6 继续走兼容接口。
        if hasattr(self, "beginFilterChange") and hasattr(self, "endFilterChange"):
            self.beginFilterChange()
            self.kinds = updated
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self.kinds = updated
            self.invalidateRowsFilter()

    def filterAcceptsRow(self, row: int, parent: QModelIndex) -> bool:
        if self.kinds is None:
            return True
        ev = self.sourceModel().event_at(row)
        return ev is not None and ev.kind in self.kinds


def fit_dialog_size(dialog: QWidget, preferred: QSize, minimum: QSize) -> None:
    """按工作区限制对话框的初始大小，给系统标题栏留出空间。"""
    screen = dialog.screen()
    width, height = preferred.width(), preferred.height()
    if screen is not None:
        available = screen.availableGeometry()
        width = min(width, max(1, available.width() - 32))
        height = min(height, max(1, available.height() - 52))
    dialog.setMinimumSize(min(width, minimum.width()), min(height, minimum.height()))
    dialog.resize(width, height)


class Field(QWidget):
    """一行设置：左标签 + 右控件。"""

    def __init__(self, label: str, widget: QWidget, stretch: int = 0, width: int = 112,
                 *, help_text: str = ""):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        text = QLabel(label)
        text.setObjectName("fieldLabel")
        text.setBuddy(widget)
        heading = QWidget()
        heading.setMinimumWidth(width)
        heading.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        title = QHBoxLayout(heading)
        title.setContentsMargins(0, 0, 0, 0)
        title.setSpacing(4)
        title.addWidget(text)
        if help_text:
            title.addWidget(HelpBadge(label, help_text), 0, Qt.AlignVCenter)
            widget.setAccessibleDescription(help_text)
        title.addStretch(1)
        lay.addWidget(heading)
        lay.addWidget(widget, stretch)
        if not stretch:
            widget.setMinimumWidth(114)
            lay.addStretch(1)


def separator() -> QFrame:
    line = QFrame()
    line.setObjectName("sep")
    line.setFixedHeight(1)
    line.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    return line
