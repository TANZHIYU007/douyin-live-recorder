"""将 Windows 窗口按钮放进应用页眉，保留系统拖动和缩放。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QDialog,
                               QHBoxLayout, QLabel, QLineEdit, QMainWindow, QPushButton,
                               QToolButton, QVBoxLayout, QWidget)

from .. import APP_NAME, paths
from . import theme
from .widgets import Card, SectionHeading

WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
HTCLIENT = 1
HTCAPTION = 2
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2
RESIZE_HITS = (
    (13, 12, 14),  # 上方三个缩放区
    (10, 0, 11),
    (16, 15, 17),
)


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("monitor", wintypes.RECT),
        ("work", wintypes.RECT),
        ("flags", wintypes.DWORD),
    ]


if paths.WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _user32.SetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.IsZoomed.argtypes = [wintypes.HWND]
    _user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    _user32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
    _user32.MonitorFromRect.restype = wintypes.HMONITOR
    _user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MonitorInfo)]
    _dwmapi = ctypes.WinDLL("dwmapi")
    _dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                            ctypes.c_void_p, wintypes.DWORD]


class _CaptionButton(QToolButton):
    """按当前屏幕的物理像素绘制，横竖线在缩放后仍落在像素线上。"""

    def __init__(self, label: str, glyph: str, callback, *, destructive: bool = False):
        super().__init__()
        self.glyph = glyph
        self.setObjectName("captionClose" if destructive else "captionButton")
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.setFixedSize(38, theme.HEADER_HEIGHT)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(callback)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        ratio = self.devicePixelRatioF()
        stroke = max(1, round(1.35 * ratio))
        offset = 0.5 if stroke % 2 else 0
        pen = QPen(QColor(theme.palette()["text"]), stroke, Qt.SolidLine, Qt.FlatCap)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.scale(1 / ratio, 1 / ratio)
        painter.translate(round(self.width() * ratio / 2) + offset,
                          round(self.height() * ratio / 2) + offset)
        half = round(6 * ratio)
        if self.glyph == "minimize":
            width = round(7 * ratio)
            painter.drawLine(-width, 0, width, 0)
        elif self.glyph == "maximize":
            painter.drawRect(-half, -half, 2 * half, 2 * half)
        elif self.glyph == "restore":
            step = round(3 * ratio)
            side = 2 * half - step
            painter.drawRect(-half, -half + step, side, side)
            painter.drawLine(-half + step, -half, half, -half)
            painter.drawLine(half, -half, half, half - step)
        else:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.drawLine(-half, -half, half, half)
            painter.drawLine(-half, half, half, -half)


class CloseDialog(QDialog):
    MINIMIZE = 2

    def __init__(self, to_tray: bool, active_rooms: int, parent: QWidget):
        super().__init__(parent, Qt.Dialog | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setObjectName("closeDialog")
        self.setWindowTitle(f"关闭 {APP_NAME}")
        self.setAttribute(Qt.WA_TranslucentBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        card = Card()
        card.layout().setContentsMargins(22, 18, 22, 18)
        card.body.setSpacing(14)
        card.body.addWidget(SectionHeading("关闭窗口", style="dialogTitle"))
        text = "最小化后，监测和录制会继续在后台运行。"
        if active_rooms:
            text += f"\n退出会停止 {active_rooms} 个房间，并保存已录制的内容。"
        details = QLabel(text)
        details.setObjectName("dialogDescription")
        details.setWordWrap(True)
        card.body.addWidget(details)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setObjectName("ghost")
        self.cancel_btn.clicked.connect(self.reject)
        self.exit_btn = QPushButton("直接退出")
        self.exit_btn.setObjectName("stopBtn")
        self.exit_btn.clicked.connect(self.accept)
        self.minimize_btn = QPushButton("最小化到托盘" if to_tray else "最小化到任务栏")
        self.minimize_btn.setObjectName("primary")
        self.minimize_btn.setDefault(True)
        self.minimize_btn.clicked.connect(lambda: self.done(self.MINIMIZE))
        for button in (self.cancel_btn, self.exit_btn, self.minimize_btn):
            actions.addWidget(button)
        card.body.addLayout(actions)
        layout.addWidget(card)
        self.resize(440, self.sizeHint().height())


class WorkspaceWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self._custom_frame = paths.WINDOWS
        self._frame_handle = None
        self.caption = None
        if self._custom_frame:
            self.setWindowFlag(Qt.FramelessWindowHint)

    def build_caption(self) -> QWidget:
        self.caption = QWidget()
        layout = QHBoxLayout(self.caption)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        if not self._custom_frame:
            self.caption.hide()
            return self.caption
        self.minimize_btn = _CaptionButton("最小化", "minimize", self.showMinimized)
        self.maximize_btn = _CaptionButton("最大化", "maximize", self._toggle_maximized)
        self.close_btn = _CaptionButton("关闭", "close", self.close, destructive=True)
        for button in (self.minimize_btn, self.maximize_btn, self.close_btn):
            layout.addWidget(button)
        self.refresh_caption()
        return self.caption

    def _toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def refresh_caption(self) -> None:
        if not hasattr(self, "maximize_btn"):
            return
        maximized = self.isMaximized()
        label = "还原" if maximized else "最大化"
        self.maximize_btn.setAccessibleName(label)
        self.maximize_btn.setToolTip(label)
        self.maximize_btn.glyph = "restore" if maximized else "maximize"
        for button in (self.minimize_btn, self.maximize_btn, self.close_btn):
            button.update()

    def showEvent(self, event) -> None:
        if self._custom_frame and QApplication.platformName() == "windows":
            hwnd = int(self.winId())
            if hwnd != self._frame_handle:
                self._frame_handle = hwnd
                style = _user32.GetWindowLongW(hwnd, -16)  # GWL_STYLE
                # WS_THICKFRAME | WS_SYSMENU | WS_MAXIMIZEBOX | WS_MINIMIZEBOX
                _user32.SetWindowLongW(hwnd, -16, style | 0x000F0000)
                # SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
                _user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)
                preference = ctypes.c_int(DWMWCP_ROUND)
                _dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
                                             ctypes.byref(preference), ctypes.sizeof(preference))
        super().showEvent(event)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            self.refresh_caption()

    def nativeEvent(self, event_type, message):
        if self._frame_handle is None or event_type != b"windows_generic_MSG":
            return super().nativeEvent(event_type, message)
        msg = wintypes.MSG.from_address(int(message))
        if msg.hWnd != self._frame_handle:
            return super().nativeEvent(event_type, message)
        if msg.message == WM_NCCALCSIZE:
            # 最大化时限制客户区，给任务栏和屏幕边界留出空间。
            if _user32.IsZoomed(msg.hWnd):
                rect = wintypes.RECT.from_address(msg.lParam)
                info = _MonitorInfo(size=ctypes.sizeof(_MonitorInfo))
                monitor = _user32.MonitorFromRect(ctypes.byref(rect), 2)
                if _user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                    rect.left = max(rect.left, info.work.left)
                    rect.top = max(rect.top, info.work.top)
                    rect.right = min(rect.right, info.work.right)
                    rect.bottom = min(rect.bottom, info.work.bottom)
            return True, 0
        if msg.message == WM_NCHITTEST:
            return True, self._hit_test(msg)
        return super().nativeEvent(event_type, message)

    def _hit_test(self, msg) -> int:
        x = ctypes.c_short(msg.lParam & 0xFFFF).value
        y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
        ratio = self.devicePixelRatioF()
        if not _user32.IsZoomed(msg.hWnd) and not self.isFullScreen():
            rect = wintypes.RECT()
            _user32.GetWindowRect(msg.hWnd, ctypes.byref(rect))
            edge = max(4, round(6 * ratio))
            col = 0 if x < rect.left + edge else 2 if x >= rect.right - edge else 1
            row = 0 if y < rect.top + edge else 2 if y >= rect.bottom - edge else 1
            hit = RESIZE_HITS[row][col]
            if hit:
                return hit
        point = wintypes.POINT(x, y)
        if _user32.ScreenToClient(msg.hWnd, ctypes.byref(point)):
            widget = self.childAt(QPoint(int(point.x / ratio), int(point.y / ratio)))
            while widget is not None and widget is not self:
                if isinstance(widget, (QAbstractButton, QLineEdit, QComboBox)):
                    break
                if isinstance(widget, QLabel) and widget.textInteractionFlags() & (
                        Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard):
                    break
                if widget.property("captionDrag"):
                    return HTCAPTION
                widget = widget.parentWidget()
        return HTCLIENT
