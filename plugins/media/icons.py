# -*- coding: utf-8 -*-
"""顶栏 / 播放器按钮的图标。

从 capture/icons.py 搬过来的一份，只留播放器用得着的：翻集箭头、播放三态、
音量、逐帧、取帧（相机）、全屏。截图 / 录屏 / 排序那几个留在 capture 那边。

为什么不在两个插件之间共享这几行绘图代码：
    插件之间禁止 import（动态加载的模块名是 `bibitu_plugin_<名>`，互相 import
    会拿到第二份实例）。绘图函数是纯函数、不持状态，复制比共享现实。
    代价是改画法要改两处 —— 所以这里的坐标和 capture 那边保持完全一致，
    统一改的时候两边一起改。

画法：2x 渲染 + devicePixelRatio，18×18 网格；播放器按钮用实心块
（视频区是纯黑，描边线在暗底上看不见）。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF

SIZE = 24          # 顶栏按 24 显示
GRID = 18.0        # icon 函数里的绘制网格边长


def _canvas(size: int = SIZE, color: str = "#C9C9D6"):
    pm = QPixmap(int(size * 2), int(size * 2))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color))
    pen.setWidthF(1.9)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    # 18 网格 → size 逻辑像素（×2 因为底图是 2 倍图）
    k = 2.0 * size / GRID
    p.scale(k, k)
    return pm, p


def _done(pm: QPixmap, p: QPainter) -> QIcon:
    p.end()
    pm.setDevicePixelRatio(2.0)
    return QIcon(pm)


def chevron_icon(color: str = "#C9C9D6", left: bool = True) -> QIcon:
    """翻集箭头。比「‹」清楚，而且不受字体影响。"""
    pm, p = _canvas(color=color)
    if left:
        p.drawPolyline([QPointF(11.4, 4.6), QPointF(6.6, 9.0), QPointF(11.4, 13.4)])
    else:
        p.drawPolyline([QPointF(6.6, 4.6), QPointF(11.4, 9.0), QPointF(6.6, 13.4)])
    return _done(pm, p)


def play_icon(color: str = "#E6E6F0") -> QIcon:
    pm, p = _canvas(color=color)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawPolygon(QPolygonF([
        QPointF(5.4, 3.4), QPointF(14.6, 9.0), QPointF(5.4, 14.6),
    ]))
    return _done(pm, p)


def pause_icon(color: str = "#E6E6F0") -> QIcon:
    pm, p = _canvas(color=color)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(QRectF(5.2, 3.4, 3.0, 11.2), 1.0, 1.0)
    p.drawRoundedRect(QRectF(9.8, 3.4, 3.0, 11.2), 1.0, 1.0)
    return _done(pm, p)


def replay_icon(color: str = "#E6E6F0") -> QIcon:
    """播完的「再看一遍」：几乎整圈的弧 + 箭头，中间一个实心三角。"""
    import math

    pm, p = _canvas(color=color)
    r = 5.4
    rect = QRectF(9.0 - r, 9.0 - r, 2 * r, 2 * r)
    p.drawArc(rect, int(60 * 16), int(-300 * 16))
    a = math.radians(60)
    tip = QPointF(9.0 + r * math.cos(a), 9.0 - r * math.sin(a))
    dx, dy = math.sin(a), math.cos(a)          # 顺时针的切线
    head = QPolygonF([
        tip + QPointF(dx * 3.4, dy * 3.4),
        tip + QPointF(-dy * 2.4, dx * 2.4),
        tip + QPointF(dy * 2.4, -dx * 2.4),
    ])
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawPolygon(head)
    p.drawPolygon(QPolygonF([
        QPointF(7.4, 6.6), QPointF(7.4, 11.4), QPointF(11.2, 9.0),
    ]))
    return _done(pm, p)


def volume_icon(color: str = "#E6E6F0", muted: bool = False) -> QIcon:
    """喇叭 + 两道声波；静音时声波换成叉。"""
    pm, p = _canvas(color=color)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawPolygon(QPolygonF([
        QPointF(3.2, 7.2), QPointF(5.6, 7.2), QPointF(8.6, 4.0),
        QPointF(8.6, 14.0), QPointF(5.6, 10.8), QPointF(3.2, 10.8),
    ]))
    # 喇叭本体用 NoPen 画的；这里不能再从 p.pen() 取笔 —— 取回的还是
    # NoPen，声波/静音叉会整个画不出来（切静音看不出变化就是这个原因）。
    # 直接造一支新笔。
    p.setPen(QPen(QColor(color), 1.8, Qt.SolidLine, Qt.RoundCap))
    p.setBrush(Qt.NoBrush)
    if muted:
        p.drawLine(QPointF(11.2, 6.6), QPointF(15.4, 11.4))
        p.drawLine(QPointF(15.4, 6.6), QPointF(11.2, 11.4))
    else:
        p.drawArc(QRectF(7.4, 5.4, 5.0, 7.2), int(-60 * 16), int(120 * 16))
        p.drawArc(QRectF(7.0, 3.2, 8.0, 11.6), int(-55 * 16), int(110 * 16))
    return _done(pm, p)


def frame_step_icon(color: str = "#E6E6F0", back: bool = False) -> QIcon:
    """逐帧：实心三角 + 一根竖线（▶| / |◀）。

    必须和翻集用的 chevron 区分开：chevron 是细折线箭头，逐帧带竖线且是
    实心块 —— 挨着放也不会认错「换片」和「挪一帧」。
    """
    pm, p = _canvas(color=color)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    if back:
        p.drawPolygon(QPolygonF([
            QPointF(12.2, 3.8), QPointF(12.2, 14.2), QPointF(5.2, 9.0),
        ]))
        p.drawRect(QRectF(3.2, 3.6, 1.8, 10.8))
    else:
        p.drawPolygon(QPolygonF([
            QPointF(5.8, 3.8), QPointF(5.8, 14.2), QPointF(12.8, 9.0),
        ]))
        p.drawRect(QRectF(13.0, 3.6, 1.8, 10.8))
    return _done(pm, p)


def grab_icon(color: str = "#E6E6F0") -> QIcon:
    """取帧：相机。机身 + 顶部取景凸起 + 镜头，18px 下也能认出是相机。"""
    pm, p = _canvas(color=color)
    p.drawRoundedRect(2.6, 5.8, 12.8, 9.0, 1.8, 1.8)
    p.drawPolyline([
        QPointF(6.6, 5.8), QPointF(7.5, 3.6), QPointF(10.5, 3.6), QPointF(11.4, 5.8),
    ])
    p.drawEllipse(QPointF(9.0, 10.3), 2.9, 2.9)
    return _done(pm, p)


def fullscreen_icon(color: str = "#E6E6F0", exit_: bool = False) -> QIcon:
    """全屏：四角朝外扩；退出全屏：四角朝内收。

    只在「顶点放哪、臂朝哪」上区分两种状态 —— 额外加斜线的话，18px 下
    四根斜线和四角的臂会糊成一片雪花。
    """
    pm, p = _canvas(color=color)
    outer, inner, arm = 2.8, 6.4, 3.6
    for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        base = inner if exit_ else outer
        ax = base if sx > 0 else 18.0 - base
        ay = base if sy > 0 else 18.0 - base
        dx, dy = (-sx, -sy) if exit_ else (sx, sy)
        p.drawLine(QPointF(ax, ay), QPointF(ax + dx * arm, ay))
        p.drawLine(QPointF(ax, ay), QPointF(ax, ay + dy * arm))
    return _done(pm, p)


def list_icon(color: str = "#E6E6F0") -> QIcon:
    """播放列表：三条横线，左边一小方块当「条目」。"""
    pm, p = _canvas(color=color)
    for y in (4.6, 9.0, 13.4):
        p.drawRect(QRectF(3.0, y - 1.0, 2.2, 2.2))
        p.drawLine(QPointF(7.6, y), QPointF(14.8, y))
    return _done(pm, p)
