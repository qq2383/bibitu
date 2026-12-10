"""图标。

托盘和任务栏都用 assets/bibitu.ico —— 多尺寸 ico，高 DPI 下比 png 清楚。
资源缺失时现画一个粉底圆角块，保证程序不会因为缺图标起不来。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .config import CFG
from .paths import ASSETS_DIR, log

# Material 的 gear。用 SVG 而不是字体符号：不同字体下「⚙」粗细差很多，
# 而且拿不到确定的颜色。
_GEAR_PATH = (
    "M19.14,12.94c0.04-0.3,0.06-0.61,0.06-0.94c0-0.32-0.02-0.64-0.07-0.94"
    "l2.03-1.58c0.18-0.14,0.23-0.41,0.12-0.61l-1.92-3.32c-0.12-0.22-0.37-0.29-0.59-0.22"
    "l-2.39,0.96c-0.5-0.38-1.03-0.7-1.62-0.94L14.4,2.81c-0.04-0.24-0.24-0.41-0.48-0.41"
    "h-3.84c-0.24,0-0.43,0.17-0.47,0.41L9.25,5.35C8.66,5.59,8.12,5.92,7.63,6.29"
    "L5.24,5.33c-0.22-0.08-0.47,0-0.59,0.22L2.74,8.87C2.62,9.08,2.66,9.34,2.86,9.48"
    "l2.03,1.58C4.84,11.36,4.8,11.69,4.8,12s0.02,0.64,0.07,0.94l-2.03,1.58"
    "c-0.18,0.14-0.23,0.41-0.12,0.61l1.92,3.32c0.12,0.22,0.37,0.29,0.59,0.22"
    "l2.39-0.96c0.5,0.38,1.03,0.7,1.62,0.94l0.36,2.54c0.05,0.24,0.24,0.41,0.48,0.41"
    "h3.84c0.24,0,0.44-0.17,0.47-0.41l0.36-2.54c0.59-0.24,1.13-0.56,1.62-0.94"
    "l2.39,0.96c0.22,0.08,0.47,0,0.59-0.22l1.92-3.32c0.12-0.22,0.07-0.47-0.12-0.61"
    "L19.14,12.94z M12,15.6c-1.98,0-3.6-1.62-3.6-3.6s1.62-3.6,3.6-3.6"
    "s3.6,1.62,3.6,3.6S13.98,15.6,12,15.6z"
)


def app_icon() -> QIcon:
    """窗口 / 托盘图标。

    先看 manifest 指定的（apps/<name>/app.ico），再退到内置那套。两个 app
    各自换图标就只改自己目录里的文件，不用碰代码。
    """
    cands = []
    if CFG.icon:
        cands.append(os.path.join(CFG.root, CFG.icon))
    for name in ("bibitu.ico", "bibitu-256.png"):
        cands.append(os.path.join(ASSETS_DIR, name))
    for p in cands:
        if os.path.exists(p):
            ic = QIcon(p)
            if not ic.isNull():
                return ic
    log("assets 里找不到 bibitu.ico / bibitu-256.png，改用现画的占位图标")

    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    pt = QPainter(pm)
    pt.setRenderHint(QPainter.Antialiasing)
    pt.setPen(Qt.NoPen)
    pt.setBrush(QColor("#FFE8EE"))
    pt.drawRoundedRect(0, 0, 64, 64, 14, 14)
    pt.setBrush(QColor("#E86A8F"))
    pt.drawEllipse(22, 26, 8, 8)
    pt.drawEllipse(34, 26, 8, 8)
    pt.end()
    return QIcon(pm)


def gear_icon(color: str = "#C9C9D6", size: int = 18) -> QIcon:
    """设置按钮用的齿轮。按 2x 渲染，高 DPI 下不糊。"""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'width="24" height="24"><path fill="{color}" d="{_GEAR_PATH}"/></svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    pt = QPainter(pm)
    pt.setRenderHint(QPainter.Antialiasing)
    renderer.render(pt)
    pt.end()
    pm.setDevicePixelRatio(2.0)
    return QIcon(pm)


def logo_pixmap(size: int, opacity: float = 1.0) -> QPixmap:
    """大图 logo（空态页用）。优先透明底那张 —— 带底的方形 png 缩到 130px
    在深色背景上会露出一块灰方块。"""
    pm = QPixmap()
    for name in ("bibitu-logo-transparent.png", "bibitu-256.png"):
        p = os.path.join(ASSETS_DIR, name)
        if os.path.exists(p):
            pm = QPixmap(p)
            if not pm.isNull():
                break
    if pm.isNull():
        return app_icon().pixmap(size, size)
    pm = pm.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    if opacity < 1.0:
        out = QPixmap(pm.size())
        out.fill(Qt.transparent)
        pt = QPainter(out)
        pt.setOpacity(opacity)
        pt.drawPixmap(0, 0, pm)
        pt.end()
        return out
    return pm
