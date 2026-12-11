# -*- coding: utf-8 -*-
"""
Bibitu 贴图钉屏 —— editor.AnnoEditor 的第三个宿主。

截图窗口（bibitu.py）、图片查看器（viewer_demo.py）之后，这是第三种窗口形态：
无边框、置顶、尺寸可变。标注能力和前两个完全同一份代码。

    ┌ 查看模式（默认，纯看图）
    │   左键拖  = 移动窗口（也支持右键拖，不动手就弹菜单）
    │   滚轮    = 缩放
    │   双击    = 进入标注模式
    │   右键    = 菜单（复制/另存/透明度/缩放/关闭；开着多个钉屏时多一项
    │             「关闭所有钉屏」，不必挨个右键关）
    │   Esc     = 关闭
    │
    └ 标注模式
        左键     = 画标注（矩形/椭圆/箭头/画笔/马赛克/文字/序号）
        空格+拖  = 临时移窗口（不退出标注）
        滚轮     = 改选中文字的字号
        Ctrl+滚轮= 缩放
        双击文字 = 就地改字
        Esc      = 回查看模式

独立跑：py -3.12 pin.py 图片.png
"""

import sys
import os

from PySide6.QtCore import Qt, QPoint, QTimer
from PySide6.QtGui import (
    QColor, QCursor, QGuiApplication, QImage, QPainter, QPixmap,
)
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QWidget

from .editor import AnnoEditor, APP_NAME, log
from core.i18n import T

MIN_ZOOM = 0.10
MAX_ZOOM = 4.00
ZOOM_STEP = 1.12

PINS = []          # 活着的钉屏。多个并存，关一个少一个


class PinCanvas(AnnoEditor):
    """钉屏里的画布。

    和图片查看器最大的不同：**图片铺满整个控件，外面没有留白**，
    所以工具条只能浮在图的内侧，不能摆到图外去。
    """

    def __init__(self, pin, parent=None):
        super().__init__(parent)
        self.pin = pin
        self.viewing = True          # 默认纯查看，不误触标注
        self._space_down = False     # 空格按住时临时拖窗口
        self._drag_win = False
        self._move_off = QPoint()
        self._rmb_down = None
        self._rmb_moved = False

        self.hint = QLabel(self)
        self.hint.setStyleSheet(
            "QLabel{background:rgba(20,20,26,205);color:#D6D6E2;"
            "border-radius:7px;padding:6px 11px;"
            "font-family:'Microsoft YaHei';font-size:12px;}"
        )
        self.hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.hint.hide()

    # ---------- 模式
    def set_viewing(self, on):
        """查看 / 标注两种模式。引擎那部分在 AnnoEditor，这里只补钉屏自己的重排。"""
        super().set_viewing(on)
        self.pin.relayout()

    # ---------- 绘制：图铺满，不画蓝框
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(28, 28, 34))
        if self.pixmap.isNull() or self.selection.isNull():
            return
        z = self.zoom or 1.0
        if z != 1.0:
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.scale(z, z)
        p.drawPixmap(self.selection, self.pixmap)
        self.paint_annotations(p)

    # ---------- 工具条摆在图下方（画布比图高出来的那一条里）
    def _place_bar(self):
        if self.selection.isNull():
            self.bar.hide()
            return
        self.bar.adjustSize()
        bw, bh = self.bar.width(), self.bar.height()
        z = self.zoom or 1.0
        iw = int(self.selection.width() * z)
        x = max(6, (iw - bw) // 2)
        y = int(self.selection.height() * z) + 4
        self.bar.move(x, y)
        self.bar.raise_()
        if self.viewing:
            self.bar.hide()
        else:
            self.bar.show()
        if not self.color_popup.isHidden():
            self._show_colors()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.hint.isVisible():
            self._place_hint()

    def _place_hint(self):
        # 位置按**图片**算，不是按画布：标注模式下画布比图高一条，贴着画布底边会压到工具条
        self.hint.adjustSize()
        m = 12
        z = self.zoom or 1.0
        iw = int(self.selection.width() * z) if not self.selection.isNull() else self.width()
        ih = int(self.selection.height() * z) if not self.selection.isNull() else self.height()
        x = max(m, iw - self.hint.width() - m)
        y = max(m, ih - self.hint.height() - m)
        self.hint.move(min(x, max(m, self.width() - self.hint.width() - m)),
                       min(y, max(m, self.height() - self.hint.height() - m)))
        self.hint.raise_()

    def flash_hint(self, text, ms=2600):
        self.hint.setText(text)
        self._place_hint()
        self.hint.show()
        self.hint.raise_()
        QTimer.singleShot(ms, self.hint.hide)

    # ---------- 鼠标：先判窗口拖动，再交给引擎
    def _grab_window(self, e):
        self._move_off = e.globalPosition().toPoint() - self.window().frameGeometry().topLeft()

    def mousePressEvent(self, e):
        g = e.globalPosition().toPoint()
        # Tool 窗口不一定自动激活，键盘（Esc / Ctrl+T）要跟着点一下就能用
        self.pin.activateWindow()
        self.setFocus()
        if e.button() == Qt.RightButton:
            # 右键能拖窗口，松开时没怎么动才弹菜单 —— 两种用法不打架
            self._rmb_down = g
            self._rmb_moved = False
            self._grab_window(e)
            return
        if e.button() != Qt.LeftButton:
            return

        if self.viewing or self._space_down:
            self._drag_win = True
            self._grab_window(e)
            self.setCursor(Qt.ClosedHandCursor)
            self.setFocus()
            return

        if self.anno_press(e.position().toPoint()):
            return
        self.anno_empty_press(self._to_img(e.position().toPoint()))

    def mouseMoveEvent(self, e):
        g = e.globalPosition().toPoint()
        if self._drag_win or (self._rmb_down is not None and
                              (g - self._rmb_down).manhattanLength() > 3):
            self.window().move(g - self._move_off)
            if self._rmb_down is not None:
                self._rmb_moved = True
            return
        if self._rmb_down is not None:
            return
        if self.viewing:
            return
        if self.anno_move(e.position().toPoint()):
            return
        self.update_cursor(self._to_img(e.position().toPoint()))

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.RightButton:
            if not self._rmb_moved:
                self._show_menu(e.globalPosition().toPoint())
            self._rmb_down = None
            self._rmb_moved = False
            return
        if e.button() != Qt.LeftButton:
            return
        if self._drag_win:
            self._drag_win = False
            self.setCursor(Qt.OpenHandCursor if self.viewing else Qt.CrossCursor)
            return
        if self.viewing:
            return
        if self.anno_release(e.position().toPoint()):
            return
        self.update_cursor(self._to_img(e.position().toPoint()))

    def mouseDoubleClickEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        if self.viewing:
            self.set_viewing(False)
            self.pin.window().activateWindow()
            self.flash_hint(T("Annotating: drag to draw, Space+drag to move the window, "
                             "Esc to exit"))
            return
        # 引擎内部自己会把控件坐标换成图片坐标，这里原样传
        super().mouseDoubleClickEvent(e)

    def wheelEvent(self, e):
        # 查看模式滚轮一律缩放；标注模式下只有 Ctrl+滚轮缩放，
        # 普通滚轮留给「改选中文字的字号」
        if self.viewing or (e.modifiers() & Qt.ControlModifier):
            d = e.angleDelta().y()
            if d:
                self.pin.zoom_by(ZOOM_STEP if d > 0 else 1.0 / ZOOM_STEP,
                                 e.globalPosition().toPoint())
                e.accept()
            return
        super().wheelEvent(e)

    # ---------- 光标
    def update_cursor(self, pos):
        if self.viewing:
            self.setCursor(Qt.OpenHandCursor)
            return
        if self._space_down:
            self.setCursor(Qt.OpenHandCursor)
            return
        super().update_cursor(pos)

    # ---------- 键盘
    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Escape:
            if getattr(self, "le", None) is not None:
                self._cancel_text()
                return
            if self.ocr_words:
                self._clear_ocr_layer()
                return
            if not self.viewing:
                self.set_viewing(True)
                self.flash_hint(T("Back to view mode · double-click to annotate again"))
                return
            self.pin.close_pin()
            return
        if k == Qt.Key_Space and not self.viewing:
            self._space_down = True
            self.setCursor(Qt.OpenHandCursor)
            return
        if self.anno_key(e):
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_Space:
            self._space_down = False
            if not self._drag_win:
                self.setCursor(Qt.OpenHandCursor if self.viewing else Qt.CrossCursor)
        super().keyReleaseEvent(e)

    # ---------- 动作收尾：钉屏不关窗
    def after_copy(self, img):
        self.flash_hint(T("Copied {w}×{h}").format(w=img.width(), h=img.height()))

    def after_save(self, path, img):
        self.flash_hint(T("Saved {name}").format(name=os.path.basename(path)))

    def after_cancel(self):
        if not self.viewing:
            self.set_viewing(True)

    # ---------- 右键菜单
    def _show_menu(self, gpos):
        m = QMenu(self)
        m.setStyleSheet(
            "QMenu{background:#23232B;color:#E2E2EC;border:1px solid #3A3A46;"
            "border-radius:8px;padding:5px;font-family:'Microsoft YaHei';font-size:12px;}"
            "QMenu::item{padding:6px 26px 6px 12px;border-radius:5px;}"
            "QMenu::item:selected{background:#4C6FFF;}"
            "QMenu::separator{height:1px;background:#3A3A46;margin:4px 8px;}"
        )

        act = m.addAction(T("Copy image"))
        act.triggered.connect(self.on_bar_copy)
        act = m.addAction(T("Save as…"))
        act.triggered.connect(self.on_bar_save)

        m.addSeparator()

        act = m.addAction(T("Allow annotation"))
        act.setCheckable(True)
        act.setChecked(not self.viewing)
        act.triggered.connect(lambda v: self.set_viewing(not v))

        sub = m.addMenu(T("Opacity"))
        cur = int(round(self.pin.windowOpacity() * 100))
        for pct in (100, 85, 65, 45):
            a = sub.addAction(f"{pct}%")
            a.setCheckable(True)
            a.setChecked(abs(cur - pct) <= 2)
            a.triggered.connect(lambda _=False, p=pct: self.pin.set_opacity(p / 100.0))

        sub = m.addMenu(T("Zoom"))
        for pct in (25, 50, 100, 150, 200):
            a = sub.addAction(f"{pct}%")
            a.triggered.connect(lambda _=False, p=pct: self.pin.zoom_to(p / 100.0))
        a = sub.addAction(T("Fit to screen"))
        a.triggered.connect(self.pin.zoom_fit)
        a = sub.addAction(T("Actual size"))
        a.triggered.connect(lambda: self.pin.zoom_to(1.0))

        m.addSeparator()
        act = m.addAction(T("Close  Esc"))
        act.triggered.connect(self.pin.close_pin)
        # 钉屏同时开着好几个时，一个个右键关太磨人；只有一个时不出现 ——
        # 单个钉屏上摆一句「关闭所有」是噪音。
        # 走 singleShot 是因为菜单自己是这个钉屏的子控件：在它自己的
        # 动作里把父窗口 deleteLater 掉，exec() 还在跑，容易踩到野指针
        n = len(PINS)
        if n > 1:
            act = m.addAction(T("Close all pinned ({n})").format(n=n))
            act.triggered.connect(lambda: QTimer.singleShot(0, close_all))

        m.exec(gpos)
        self.setFocus()      # 菜单关掉后键盘要能继续用


class PinWindow(QWidget):
    """无边框置顶的贴图窗口。窗口尺寸 = 图片逻辑尺寸 × zoom。"""

    def __init__(self, pixmap: QPixmap, screen=None, at=None):
        flags = Qt.FramelessWindowHint | Qt.Tool
        # 设置里可以关掉置顶：钉屏挡在别的窗口上面时，关掉就能让它沉下去
        try:
            from . import settings as CFG
            if CFG.load().get("pin_on_top", True):
                flags |= Qt.WindowStaysOnTopHint
        except Exception:
            flags |= Qt.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setWindowTitle(T(APP_NAME))

        d = pixmap.devicePixelRatio() or 1.0
        self.base_w = pixmap.width() / d
        self.base_h = pixmap.height() / d
        self.zoom = 1.0
        self._screen = None

        self.canvas = PinCanvas(self, self)
        self.canvas.viewing = True
        self.canvas.set_photo(pixmap)
        self.canvas.set_viewing(True)

        self._apply_zoom()
        self._place_initial(screen, at)

    # ---------- 置顶
    def set_on_top(self, on: bool) -> bool:
        """实时切换置顶，返回是否真的改了。

        Qt 的 WindowStaysOnTopHint 只能在建窗口时给，运行中改必须重设
        flags 再 show 一次才生效；show() 会重置位置，所以先存几何再摆回去。
        """
        on = bool(on)
        flags = Qt.FramelessWindowHint | Qt.Tool
        if on:
            flags |= Qt.WindowStaysOnTopHint
        if bool(self.windowFlags() & Qt.WindowStaysOnTopHint) == on:
            return False
        geo = self.geometry()
        vis = self.isVisible()
        self.setWindowFlags(flags)
        self.setGeometry(geo)
        if vis:
            self.show()
            if on:
                self.raise_()       # 从不置顶切回来时，光 show 不会跑到最前
        return True

    # ---------- 尺寸
    def relayout(self):
        """按当前 zoom 和模式算窗口大小。

        查看模式窗口 = 图本身；标注模式在下面多留一条放工具条。
        高度只往下长，顶部不动，所以切模式时图不会跳。
        """
        z = self.zoom or 1.0
        iw = max(1, int(round(self.base_w * z)))
        ih = max(1, int(round(self.base_h * z)))
        extra = 0
        if not self.canvas.viewing:
            self.canvas.bar.adjustSize()
            extra = self.canvas.bar.height() + 10
            # 图缩得很小时工具条比图还宽，窗口得横向撑开，
            # 否则工具条两端会被裁掉，按钮点不到
            iw = max(iw, self.canvas.bar.width() + 12)
        self.canvas.setGeometry(0, 0, iw, ih + extra)
        self.setFixedSize(iw, ih + extra)
        self.canvas._place_bar()
        self.canvas.update()
        self._clamp_to_screen()

    def _clamp_to_screen(self):
        """窗口伸长后可能顶出屏幕底部，往上收一点，别让工具条跑到看不见的地方。"""
        scr = self._screen or QGuiApplication.primaryScreen()
        if scr is None:
            return
        a = scr.availableGeometry()
        x, y = self.x(), self.y()
        x = max(a.left() + 4, min(x, a.right() - self.width() - 4))
        y = max(a.top() + 4, min(y, a.bottom() - self.height() - 4))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def _apply_zoom(self):
        self.canvas.zoom = self.zoom
        self.relayout()

    def _place_initial(self, screen, at):
        scr = screen or QGuiApplication.screenAt(at or QCursor.pos())
        if scr is None:
            scr = QGuiApplication.primaryScreen()
        self._screen = scr
        avail = scr.availableGeometry()

        # 图比屏幕还大就先缩到八成，否则钉上去整天屏幕都被盖住
        mw, mh = avail.width() * 0.82, avail.height() * 0.82
        z = 1.0
        if self.base_w > mw or self.base_h > mh:
            z = min(mw / self.base_w, mh / self.base_h)
        self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, z))
        self._apply_zoom()

        p = at or QCursor.pos()
        x = p.x() + 18
        y = p.y() + 18
        x = max(avail.left() + 6, min(x, avail.right() - self.width() - 6))
        y = max(avail.top() + 6, min(y, avail.bottom() - self.height() - 6))
        self.move(int(x), int(y))

    def zoom_to(self, z, anchor=None):
        old = self.zoom
        new = max(MIN_ZOOM, min(MAX_ZOOM, float(z)))
        if abs(new - old) < 1e-4:
            return
        g = self.geometry()
        ax, ay = (anchor.x(), anchor.y()) if anchor else (g.center().x(), g.center().y())
        # 锚点落在图片里的哪个位置，缩放后还要在那个位置
        lx = (ax - g.x()) / old
        ly = (ay - g.y()) / old
        self.zoom = new
        self._apply_zoom()
        self.move(int(round(ax - lx * new)), int(round(ay - ly * new)))

    def zoom_by(self, factor, anchor=None):
        self.zoom_to(self.zoom * factor, anchor)

    def zoom_fit(self):
        scr = self._screen or QGuiApplication.primaryScreen()
        avail = scr.availableGeometry()
        z = min((avail.width() - 40) / self.base_w, (avail.height() - 40) / self.base_h)
        self.zoom_to(z)

    def set_opacity(self, v):
        self.setWindowOpacity(max(0.2, min(1.0, v)))

    # ---------- 生命周期
    def close_pin(self):
        self.hide()
        if self in PINS:
            PINS.remove(self)
        log(f"钉屏关闭，剩余 {len(PINS)} 个")
        self.deleteLater()

    def closeEvent(self, e):
        if self in PINS:
            PINS.remove(self)
        e.accept()


# ---------------------------------------------------------------- 对外接口
def pin_image(img: QImage, dpr=None, at=None, screen=None):
    """把一张图钉到屏幕上。dpr 省略 = 跟随当前屏幕缩放（截图合成图适合这样）。"""
    if not isinstance(img, QImage) or img.isNull():
        return None
    scr = screen or QGuiApplication.screenAt(at or QCursor.pos()) or QGuiApplication.primaryScreen()
    d = dpr if dpr is not None else (scr.devicePixelRatio() or 1.0)
    copy = QImage(img)
    copy.setDevicePixelRatio(d)
    pm = QPixmap.fromImage(copy)
    if pm.isNull():
        return None

    w = PinWindow(pm, scr, at)
    PINS.append(w)
    w.show()
    w.raise_()
    w.canvas.setFocus()
    w.canvas.flash_hint(T("Drag to move · wheel to zoom · double-click to annotate · "
                                      "right-click for the menu"))
    log(f"钉屏打开 {w.width()}x{w.height()} 共 {len(PINS)} 个")
    return w


def pin_file(path, at=None):
    """从文件钉一张图。文件是逻辑像素，所以 dpr 传 1。"""
    img = QImage(path)
    if img.isNull():
        return None
    img.setDevicePixelRatio(1.0)
    return pin_image(img, dpr=1.0, at=at)


def set_on_top_all(on: bool) -> int:
    """把已经开着的钉屏全部切到置顶 / 不置顶，返回真正改动的个数。

    设置窗口保存时调它 —— 否则改完要等下一个钉屏才生效。
    """
    n = 0
    for w in list(PINS):
        try:
            if w.set_on_top(on):
                n += 1
        except Exception as e:
            log(f"切换钉屏置顶失败: {e}")
    if n:
        log(f"钉屏置顶切到{'开' if on else '关'}，改动 {n} 个")
    return n


def close_all():
    for w in list(PINS):
        w.close_pin()


def main():
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    path = sys.argv[1] if len(sys.argv) > 1 else None
    if not path:
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(
            None, T("Pin an image"), "",
            T("Images (*.png *.jpg *.jpeg *.bmp *.webp);;All files (*.*)")
        )
    if path:
        pin_file(path)
    if not PINS:
        return 0

    # 关到最后一个钉屏时自动退出
    def watch():
        if not PINS:
            app.quit()
        else:
            QTimer.singleShot(400, watch)

    QTimer.singleShot(400, watch)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
