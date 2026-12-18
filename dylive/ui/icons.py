"""应用图标和导航图标。窗口、托盘与打包脚本共用同一份品牌图形。"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF


ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
FRAME_CORNERS = (
    ((16, 26), (16, 16), (26, 16)),
    ((38, 16), (48, 16), (48, 26)),
    ((48, 38), (48, 48), (38, 48)),
    ((26, 48), (16, 48), (16, 38)),
)


def _stroke(color: str, width: float) -> QPen:
    pen = QPen(QColor(color), width)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    return pen


def _polyline(painter: QPainter, points: Sequence[tuple[float, float]]) -> None:
    painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))


def app_pixmap(size: int) -> QPixmap:
    """把 64 × 64 画布上的取景框与录制圆点缩放到目标尺寸。"""
    canvas = QPixmap(size, size)
    canvas.fill(Qt.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size / 64, size / 64)
    painter.setPen(QPen(QColor("#454545"), 1.2))
    painter.setBrush(QColor("#171717"))
    painter.drawRoundedRect(QRectF(1.5, 1.5, 61, 61), 15, 15)

    painter.setPen(_stroke("#FFFFFF", 4.5))
    painter.setBrush(Qt.NoBrush)
    for corner in FRAME_CORNERS:
        _polyline(painter, corner)

    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawEllipse(QPointF(32, 32), 6.7, 6.7)
    painter.end()
    return canvas


def app_icon() -> QIcon:
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(app_pixmap(size))
    return icon


def navigation_icon(name: str, color: str, *, trailing_space: int = 0) -> QIcon:
    """为不同屏幕缩放倍率绘制图标，可在右侧预留与文字的间距。"""
    icon = QIcon()
    for ratio in (1, 2, 3):
        size = 20 * ratio
        canvas = QPixmap(size + trailing_space * ratio, size)
        canvas.fill(Qt.transparent)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.scale(size / 24, size / 24)
        painter.setPen(_stroke(color, 1.8))
        if name == "add":
            _polyline(painter, ((5, 12), (19, 12)))
            _polyline(painter, ((12, 5), (12, 19)))
        elif name == "undo":
            _polyline(painter, ((9, 4), (4, 9), (9, 14)))
            arrow = QPainterPath(QPointF(4, 9))
            arrow.lineTo(14, 9)
            arrow.cubicTo(18, 9, 20, 11, 20, 15)
            arrow.cubicTo(20, 18, 18, 20, 14, 20)
            arrow.lineTo(11, 20)
            painter.drawPath(arrow)
        elif name == "monitor":
            painter.drawRoundedRect(QRectF(3, 4, 18, 12), 2.5, 2.5)
            _polyline(painter, ((7, 20), (17, 20)))
            _polyline(painter, ((12, 16), (12, 20)))
        elif name == "library":
            painter.drawRoundedRect(QRectF(4, 6, 16, 14), 2.5, 2.5)
            _polyline(painter, ((7, 3), (17, 3)))
            _polyline(painter, ((10, 11), (15, 13.5), (10, 16), (10, 11)))
        elif name == "logs":
            painter.drawRoundedRect(QRectF(5, 3, 14, 18), 2, 2)
            for y, end in ((8, 15), (12, 15), (16, 13)):
                _polyline(painter, ((9, y), (end, y)))
        elif name == "settings":
            for y, x in ((6, 9), (12, 15), (18, 10)):
                _polyline(painter, ((4, y), (x - 2, y)))
                _polyline(painter, ((x + 2, y), (20, y)))
                painter.drawEllipse(QPointF(x, y), 2, 2)
        elif name == "light":
            painter.drawEllipse(QPointF(12, 12), 4, 4)
            for points in (
                ((12, 2.5), (12, 5)), ((12, 19), (12, 21.5)),
                ((2.5, 12), (5, 12)), ((19, 12), (21.5, 12)),
                ((5.3, 5.3), (7, 7)), ((17, 17), (18.7, 18.7)),
                ((5.3, 18.7), (7, 17)), ((17, 7), (18.7, 5.3)),
            ):
                _polyline(painter, points)
        elif name == "dark":
            moon = QPainterPath(QPointF(11, 3.6))
            moon.cubicTo(4.4, 4.9, 2, 12.6, 6, 17.5)
            moon.cubicTo(10.1, 22.4, 17.6, 20.8, 20.3, 15)
            moon.cubicTo(13, 16.8, 8.3, 10.7, 11, 3.6)
            moon.closeSubpath()
            painter.drawPath(moon)
        elif name == "system":
            painter.drawEllipse(QPointF(12, 12), 7, 7)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(color))
            painter.drawPie(QRectF(5, 5, 14, 14), 90 * 16, 180 * 16)
        painter.end()
        canvas.setDevicePixelRatio(ratio)
        icon.addPixmap(canvas)
    return icon


def status_icon(active: bool) -> QIcon:
    """托盘右下角用状态点标出是否正在录制。"""
    icon = QIcon()
    for size in ICON_SIZES[:6]:
        pix = app_pixmap(size)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        diameter = max(5, round(size * 0.31))
        margin = max(1, round(size * 0.03))
        rect = QRectF(size - diameter - margin, size - diameter - margin,
                      diameter, diameter)
        painter.setPen(QPen(QColor("#FFFFFF"), max(1, round(size * 0.07))))
        painter.setBrush(QColor("#E84747") if active else QColor("#777777"))
        painter.drawEllipse(rect)
        painter.end()
        icon.addPixmap(pix)
    return icon
