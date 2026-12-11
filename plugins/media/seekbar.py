# -*- coding: utf-8 -*-
"""进度条：自绘，多画一条「已缓存」灰带（网络流才用得上）。

为什么不用 QSS 装饰的 QSlider：
    QSS 只能画三段 —— 底槽 / 已播 / 圆点。想再叠一层「已缓存到哪儿」，
    需要在已播色**之下**、底槽之上的第三条，QSS 给不了这个层。而灰带必须
    被已播色压住（0..当前位置这段看不见灰带，只在当前位置右侧露出来），
    拿两个控件叠也做不出来。

鼠标映射为什么也自己算：
    QSlider 的点击落点是用 QStyle 算的 groove rect，不同 Windows 风格下
    那个 rect 跟控件尺寸的关系不一样。自绘的槽如果按固定几何画、鼠标却按
    style 算，就会出现「看着点在 10 秒，实际跳到 8 秒」。所以两端各留
    MARGIN 像素给圆点，点哪儿就是哪儿，和画出来的完全同一套坐标。

对外接口和 QSlider 一致（setValue / setRange / value / isSliderDown，
sliderPressed / sliderMoved / sliderReleased 三个信号），播放器那边不用
改调用方式；额外多一个 set_buffered(ms)。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QSlider


class SeekBar(QSlider):
    MARGIN = 6.0        # 两端留白 = 圆点半径。拖到 0 / 末尾时圆点不出界
    GROOVE_H = 5.0      # 槽高（比 QSS 那版粗 1px：4px 在深色底上几乎看不出）
    GROOVE_H_HOVER = 7.0  # 鼠标进来时加粗，顺手给「这里能拖」的暗示

    def __init__(self, parent=None) -> None:
        super().__init__(Qt.Horizontal, parent)
        self.setMinimumWidth(40)
        self.setMouseTracking(True)
        self._buf = -1              # 已缓存到多少 ms。-1 / 0 = 不画
        self._hover = False
        # 默认色先给一套深的：真实颜色由 set_colors() 从主题灌进来，
        # 万一调用方忘了调，也不至于画出白底白线看不见
        self._c_line = "#4E4E56"    # 底槽
        self._c_buf = "#7B7B83"     # 已缓存（比底槽亮一档，比已播暗）
        self._c_accent = "#E86A8F"
        self._c_handle = "#E6E6F0"

    # ------------------------------------------------------------ 外观
    def set_colors(self, accent: str, line: str, buf: str, handle: str) -> None:
        self._c_accent = accent or self._c_accent
        self._c_line = line or self._c_line
        self._c_buf = buf or self._c_buf
        self._c_handle = handle or self._c_handle
        self.update()

    def enterEvent(self, e) -> None:
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def set_buffered(self, ms: int) -> None:
        try:
            ms = int(ms)
        except (TypeError, ValueError):
            ms = -1
        if ms <= self.minimum():
            ms = -1
        if ms != self._buf:
            self._buf = ms
            self.update()

    def sizeHint(self) -> QSize:
        return QSize(140, 18)

    def minimumSizeHint(self) -> QSize:
        return QSize(40, 18)

    def _groove_h(self) -> float:
        return self.GROOVE_H_HOVER if self._hover else self.GROOVE_H

    def _track(self) -> QRectF:
        m = self.MARGIN
        w = max(1.0, float(self.width()) - 2.0 * m)
        gh = self._groove_h()
        y = (float(self.height()) - gh) / 2.0
        return QRectF(m, y, w, gh)

    def _x_of(self, ms: int) -> float:
        lo, hi = self.minimum(), self.maximum()
        f = 0.0 if hi <= lo else (float(ms) - lo) / float(hi - lo)
        f = min(1.0, max(0.0, f))
        t = self._track()
        return t.left() + f * t.width()

    def _ms_of(self, x: float) -> int:
        lo, hi = self.minimum(), self.maximum()
        if hi <= lo:
            return lo
        t = self._track()
        f = (float(x) - t.left()) / max(1.0, t.width())
        f = min(1.0, max(0.0, f))
        return int(round(lo + f * (hi - lo)))

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        t = self._track()
        r = t.height() / 2.0
        p.setBrush(QColor(self._c_line))
        p.drawRoundedRect(t, r, r)
        lo, hi = self.minimum(), self.maximum()
        if hi <= lo:
            return          # 没有时间轴（直播 / 还没加载）：只留一条空槽
        # 已缓存画在下面，已播盖在上面 —— 顺序反了就会看到一条灰带压在
        # 粉色上面，像进度倒退
        if self._buf > lo:
            w = self._x_of(self._buf) - t.left()
            if w > 0.5:
                p.setBrush(QColor(self._c_buf))
                p.drawRoundedRect(QRectF(t.left(), t.top(), w, t.height()), r, r)
        w = self._x_of(self.value()) - t.left()
        if w > 0.5:
            p.setBrush(QColor(self._c_accent))
            p.drawRoundedRect(QRectF(t.left(), t.top(), w, t.height()), r, r)
        p.setBrush(QColor(self._c_handle))
        p.drawEllipse(QPointF(self._x_of(self.value()), t.center().y()),
                      self.MARGIN, self.MARGIN)

    # ------------------------------------------------------------ 鼠标
    def wheelEvent(self, e) -> None:
        # 滚轮默认会改 value 但不会让播放器 seek（只有 sliderReleased 才 seek），
        # 结果是条子跳一下又弹回去。直接不吃滚轮
        e.ignore()

    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.LeftButton or self.maximum() <= self.minimum():
            return
        self.setSliderDown(True)
        self.sliderPressed.emit()
        self._move_to(e.position().x())

    def mouseMoveEvent(self, e) -> None:
        if not self.isSliderDown():
            # 没按着就只是路过：给个「已缓存到哪儿」的手型提示交给 tooltip
            return
        self._move_to(e.position().x())

    def mouseReleaseEvent(self, e) -> None:
        if e.button() != Qt.LeftButton:
            return
        if self.isSliderDown():
            self.setSliderDown(False)
            self.sliderReleased.emit()

    def _move_to(self, x: float) -> None:
        v = self._ms_of(x)
        if v != self.value():
            self.setValue(v)
            self.sliderMoved.emit(v)
