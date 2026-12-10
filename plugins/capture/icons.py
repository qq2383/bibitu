"""顶栏按钮的图标：截图 / 录屏 / 打开 / 排序 / 缩略图 / 缩放 / 翻页。

和壳的齿轮同一套画法 —— 2x 渲染（画到 2 倍图再 setDevicePixelRatio），
不然高 DPI 下细线条会糊成一团。颜色每次现取 `palette.icon`，因为它跟着主题走：
深色主题给浅灰线、浅色主题给深灰线，写死任何一种都会有一半主题看不见。

各 icon 函数里的坐标是按 18×18 网格写死的（历史沿用，改坐标容易画歪），
`_canvas` 负责把这张网格等比铺到 SIZE 上 —— 所以调 SIZE 是整体放大，线条和
留白的比例都不变，只是顶栏上更醒目。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF,
)

SIZE = 24          # 顶栏按 24 显示（原来是 18，用户说不够瞩目）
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


def shot_icon(color: str = "#C9C9D6") -> QIcon:
    """截图：裁切框的四个角。比相机图标更贴「框选」这个动作。"""
    pm, p = _canvas(color=color)
    # 左上
    p.drawPolyline([QPointF(2.6, 7.0), QPointF(2.6, 2.6), QPointF(7.0, 2.6)])
    # 右上
    p.drawPolyline([QPointF(11.0, 2.6), QPointF(15.4, 2.6), QPointF(15.4, 7.0)])
    # 右下
    p.drawPolyline([QPointF(15.4, 11.0), QPointF(15.4, 15.4), QPointF(11.0, 15.4)])
    # 左下
    p.drawPolyline([QPointF(7.0, 15.4), QPointF(2.6, 15.4), QPointF(2.6, 11.0)])
    return _done(pm, p)


def record_icon(color: str = "#C9C9D6") -> QIcon:
    """录屏：圆环 + 实心点。录的时候把点换成红色，一眼看出来在录。"""
    pm, p = _canvas(color=color)
    p.drawEllipse(QPointF(9.0, 9.0), 6.3, 6.3)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QPointF(9.0, 9.0), 2.6, 2.6)
    return _done(pm, p)


def open_icon(color: str = "#C9C9D6") -> QIcon:
    """打开：相框 + 山 + 太阳。比文件夹更明确 —— 打开的是图片，不是目录。"""
    pm, p = _canvas(color=color)
    p.drawRoundedRect(2.5, 3.8, 13.0, 10.4, 2.0, 2.0)
    path = QPainterPath(QPointF(4.2, 12.6))
    path.lineTo(7.6, 8.4)
    path.lineTo(10.0, 11.0)
    path.lineTo(11.6, 9.2)
    path.lineTo(13.8, 12.6)
    p.drawPath(path)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QPointF(6.6, 6.6), 1.15, 1.15)
    return _done(pm, p)


def sort_icon(color: str = "#C9C9D6") -> QIcon:
    """排序：三条横线递减 + 向下箭头。箭头朝下 = 大的在前，符合「降序」。"""
    pm, p = _canvas(color=color)
    p.drawLine(QPointF(2.6, 4.4), QPointF(10.4, 4.4))
    p.drawLine(QPointF(2.6, 8.2), QPointF(8.0, 8.2))
    p.drawLine(QPointF(2.6, 12.0), QPointF(5.6, 12.0))
    # 箭头杆 + 头
    p.drawLine(QPointF(13.6, 5.0), QPointF(13.6, 13.4))
    p.drawPolyline([QPointF(11.2, 11.0), QPointF(13.6, 13.4), QPointF(16.0, 11.0)])
    return _done(pm, p)


def grid_icon(color: str = "#C9C9D6") -> QIcon:
    """缩略图大小：四个方块。大小档位靠点亮格数区分不直观，
    所以固定画 2×2，档位差别体现在 tooltip 文字上。"""
    pm, p = _canvas(color=color)
    s, g = 5.2, 1.6
    for i in range(2):
        for j in range(2):
            p.drawRoundedRect(2.4 + i * (s + g), 2.4 + j * (s + g), s, s, 1.2, 1.2)
    return _done(pm, p)


def plus_icon(color: str = "#C9C9D6") -> QIcon:
    """放大。用画的不用字符「+」—— 字符在 13pt 下细得认不出来（实测）。"""
    pm, p = _canvas(color=color)
    p.drawLine(QPointF(9.0, 4.2), QPointF(9.0, 13.8))
    p.drawLine(QPointF(4.2, 9.0), QPointF(13.8, 9.0))
    return _done(pm, p)


def minus_icon(color: str = "#C9C9D6") -> QIcon:
    """缩小。"""
    pm, p = _canvas(color=color)
    p.drawLine(QPointF(4.2, 9.0), QPointF(13.8, 9.0))
    return _done(pm, p)


def chevron_icon(color: str = "#C9C9D6", left: bool = True) -> QIcon:
    """翻页箭头。比「‹」清楚，而且不受字体影响。"""
    pm, p = _canvas(color=color)
    if left:
        p.drawPolyline([QPointF(11.4, 4.6), QPointF(6.6, 9.0), QPointF(11.4, 13.4)])
    else:
        p.drawPolyline([QPointF(6.6, 4.6), QPointF(11.4, 9.0), QPointF(6.6, 13.4)])
    return _done(pm, p)


def rotate_icon(color: str = "#C9C9D6", left: bool = False) -> QIcon:
    """旋转 90°：开口圆弧 + 三角箭头，开口留在正上方。

    弧扫 265°（留 95° 缺口），箭头钉在弧的起点、沿切线方向：右转的箭头在
    1 点钟位置往右下扎，左转镜像到 11 点钟往左下扎 —— 24px 下也能分出方向。
    不用「⟳」字符：中文字体里这个字形经常缺，缺了就是个空方框。
    """
    import math

    pm, p = _canvas(color=color)
    r = 5.2
    rect = QRectF(9.0 - r, 9.0 - r, 2 * r, 2 * r)
    # 缺口 95° 留在正上方；右转从缺口右边起笔画到左边（顺时针），左转镜像
    start, span = (137.5, 265.0) if left else (42.5, -265.0)
    p.drawArc(rect, int(start * 16), int(span * 16))

    a = math.radians(start)
    tip = QPointF(9.0 + r * math.cos(a), 9.0 - r * math.sin(a))
    # 顺时针（span<0）= 角度递减，切线 (sinθ, cosθ)；逆时针反过来
    dx, dy = (math.sin(a), math.cos(a)) if span < 0 else (-math.sin(a), -math.cos(a))
    # 箭头底边往回收一点，免得盖住弧线端头的圆帽
    back = QPointF(-dx * 1.2, -dy * 1.2)
    head = QPolygonF([
        tip + QPointF(dx * 6.0, dy * 6.0),
        tip + back + QPointF(-dy * 3.6, dx * 3.6),
        tip + back + QPointF(dy * 3.6, -dx * 3.6),
    ])
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawPolygon(head)
    return _done(pm, p)


def fit_icon(color: str = "#C9C9D6") -> QIcon:
    """适应窗口：四角括号（窗口）+ 中间的图块。

    不用「⤢」或「⛶」：这两个字符中文字体常缺，缺了就是空方框。四角加方块
    在 14px 下也分得清「框」和「里面的图」。
    """
    pm, p = _canvas(color=color)
    m, arm, half = 3.1, 3.6, 2.5
    x0, y0, x1, y1 = m, m, 18.0 - m, 18.0 - m
    for cx, cy, dx, dy in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        p.drawLine(QPointF(cx, cy), QPointF(cx + dx * arm, cy))
        p.drawLine(QPointF(cx, cy), QPointF(cx, cy + dy * arm))
    # 中间的图：实心小方块，不要描边 —— 1.9 的线条在这个尺寸会糊成一坨
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(QRectF(9.0 - half, 9.0 - half, 2 * half, 2 * half), 0.8, 0.8)
    return _done(pm, p)


# ---------------------------------------------------------------- 播放器
# 播放器的按钮是实心图形（三角形 / 竖条 / 喇叭），不是 1.9 的线条画法：
# 视频区是纯黑的，描边图标在暗底上几乎看不见，填充块才跳得出来。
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
    """播完的「再看一遍」：几乎整圈的弧 + 箭头，中间一个实心三角。

    弧开口朝右上、箭头在开口处 —— 和 rotate_icon 的方向感一致，不会认成
    「刷新页面」。
    """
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
    p.setBrush(QColor(color))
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
    pen = p.pen()
    pen.setWidthF(1.8)
    pen.setColor(QColor(color))
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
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

    必须和翻集用的 chevron 区分开：cheveon 是细折线箭头，逐帧带竖线且是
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
        # 进入全屏 = 四角括号（顶点贴着角、臂朝画面里）；退出全屏 = 顶点往中间挪、
        # 臂朝角，看起来像四个角在往里收
        base = inner if exit_ else outer
        ax = base if sx > 0 else 18.0 - base
        ay = base if sy > 0 else 18.0 - base
        dx, dy = (-sx, -sy) if exit_ else (sx, sy)
        p.drawLine(QPointF(ax, ay), QPointF(ax + dx * arm, ay))
        p.drawLine(QPointF(ax, ay), QPointF(ax, ay + dy * arm))
    return _done(pm, p)
