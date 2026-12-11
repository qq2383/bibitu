"""打开图片来标注 / 浏览。

标注引擎还是 editor.AnnoEditor —— 和截图遮罩用的是同一套，所以「复制、
另存、撤销、取字、钉屏」在这里的表现和在截图里完全一样，用户不用学两遍。

这个窗口只干四件事：

    标注              打开就是编辑态，工具条直接钉在顶栏（不飘在图上挡内容）
    缩放              滚轮 / 顶栏 −＋ / 点百分比回 1:1
    旋转              顶栏两颗圆弧箭头，一次 90°，转完自动回到 fit
    翻页              ‹ 1/12 ›、←/→、PageUp/PageDown（同一目录的图一起进来）

工具条一开始就摊开：看图顺手就要画两笔是主用法，多按一次「编辑」纯属浪费。
窗口最小宽度按工具条全展开的真实需求算（_topbar_need），所以不会裁按钮。

滚轮缩放跟着鼠标位置走（鼠标指着哪儿，那儿就保持不动），这是看图软件的默认
手感；按 Ctrl 还是 Alt 都不影响，滚轮就是缩放。Shift+滚轮不缩放、改成上下滚图
（放大之后要挪位置时用）。

放大之后挪图有三条路，都能用、互不打架：
    按住空格 + 左键拖   临时抓手，松手就回到原来的工具（Photoshop 手感）
    中键拖              一直可用的抓手，不管有没有拿工具
    左键空处拖          没拿工具、也没点中标注时，左键按住空白处就是拖图
至于点中标注（拖动它）、点中控制点（改大小）、拿着形状工具（画东西）这些，
左键仍然是它们各自的用处，不会被拖图抢走。

缩放和翻页的边界：**有选中的标注时，方向键归标注**（AnnoEditor 的老行为：
微调位置），所以 Canvas 里先看 sel_shape，空着才轮到翻页。滚轮那边则相反 ——
滚轮让位给缩放，选中标注后想改线宽/字号得按着 Alt 滚（个别场景，不占默认
手势）。

注：截图遮罩（overlay）用的是没改过的 AnnoEditor，那边滚轮照旧调标注大小，
不受这里影响。

旋转只转视图里的底图，**不动原文件**：想留住方向得点「另存」。标注跟着
一起转（坐标重算，不是合进像素），所以转完还能接着改；撤销栈会清空 ——
里面存的是旧方向的坐标，留着按 Ctrl+Z 会把标注弹到错的地方。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QIcon, QImage, QPixmap, QTransform
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.config import CFG
from core.i18n import T
from core.paths import log

from . import icons
from . import naming
from . import settings as S
from .editor import AnnoEditor

ZOOM_MIN, ZOOM_MAX = 0.10, 8.0
ZOOM_STEP = 1.25
# 顶栏右侧那两组控件要 220px 左右，加上工具条 450 —— 窄于这个数就会被裁
MIN_W = 720


class Canvas(AnnoEditor):
    """单图画布：整张图就是可编辑区，不画选区那圈蓝框。"""

    # (缩放倍率, 画布内 x, 画布内 y) —— 滚轮缩放要绕着鼠标这点做，
    # 所以位置必须一起带上去，不能只发一个「放大/缩小」
    zoom_at = Signal(float, float, float)
    scroll_by = Signal(int)      # Shift+滚轮：纵向滚多少像素
    page_step = Signal(int)      # +1 / -1，←/→
    pan_by = Signal(int, int)    # 拖图：内容跟着鼠标挪多少（横向, 纵向）
    fit_req = Signal()           # Ctrl+0：缩到整图可见
    actual_req = Signal()        # Ctrl+1：回 1:1

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # 截图遮罩要那圈框告诉用户截的是哪块；看图时整张图都是可编辑区，
        # 画个框只会让人以为还能再选一块
        self.show_selection_frame = False
        self.save_dir = S.save_dir()
        self.filename_template = S.load().get("filename_template", naming.DEFAULT_TEMPLATE)
        self.image_ok = False
        # 转过 90° 但没另存：切图前要问一句，不然转好的方向一翻页就没了
        self.rotated = False
        # 拖图状态。空格按住 / 中键按住 / 左键按在空处都会走到 _panning
        self._space_down = False
        self._panning = False
        self._pan_moved = False
        self._pan_from = QPoint()

    def load(self, path: str) -> bool:
        """换底图。标注、撤销栈、取字结果一并清掉。

        不清的话上一张图的箭头会画到这张图上，另存时还会跟着写进文件 ——
        这个坑很隐蔽，因为画面看起来「只是多了点东西」。
        """
        self.shapes = []
        self.cur = None
        self.sel_shape = None
        self.history = []
        self.rotated = False
        self.ocr_words = []
        self.ocr_lines = []
        self.ocr_sel = None
        self.ocr_text = ""

        pm = QPixmap(path)
        self.image_ok = not pm.isNull()
        if self.image_ok:
            self.set_photo(pm)
        return self.image_ok

    # ---------- 引擎回调 → 转给宿主窗口
    # AnnoEditor 调的是**画布自己**的 after_*，不是窗口的。这几个方法一开始
    # 全写在 ImageWindow 上，于是按钮按下去永远走到引擎里的空实现：蓝勾能复制
    # （那是引擎自己干的活）却没有任何提示，钉屏、另存取消也一样没回响。
    # 逻辑留在窗口（提示框、焦点都在那儿），这里只做转发。
    def _host(self):
        w = self.window()
        return w if isinstance(w, ImageWindow) else None

    def after_copy(self, img: QImage) -> None:
        h = self._host()
        if h is not None:
            h.after_copy(img)

    def after_save(self, path: str, img: QImage) -> None:
        h = self._host()
        if h is not None:
            h.after_save(path, img)

    def after_save_cancel(self) -> None:
        h = self._host()
        if h is not None:
            h.after_save_cancel()

    def after_cancel(self) -> None:
        h = self._host()
        if h is not None:
            h.after_cancel()

    def after_pin(self, img: QImage) -> None:
        h = self._host()
        if h is not None:
            h.after_pin(img)

    # ---------- 旋转（90° 一档）
    def rotate(self, clockwise: bool) -> bool:
        """把底图转 90°，标注跟着一起转（坐标重算，不合并、不丢）。

        只转底图不转标注意味着箭头全错位，转完还得手动挪一遍；所以这里按
        同一个变换把每条标注的坐标也算一遍：
            顺时针 (x, y) -> (H - y, x)
            逆时针 (x, y) -> (y, W - x)
        W/H 是转之前图的宽高。90° 是整数像素映射，用 Fast 变换即可，
        Smooth 反而会把边插值成一圈软晕。
        """
        if not self.image_ok or self.pixmap.isNull():
            return False
        sel = self.selection
        if sel.isNull():
            return False
        w, h = float(sel.width()), float(sel.height())

        # 正在输入文字的输入框、已经划出来的取字框，坐标都按旧方向算的，
        # 转完就落到别处去了 —— 转之前先收掉
        if getattr(self, "le", None) is not None:
            self._cancel_text()
        if self.ocr_words:
            self._clear_ocr_layer()

        # Qt 里 rotate(90) 视觉上就是顺时针（y 轴朝下）：左上角跑到右上角
        img = self.pixmap.toImage().transformed(
            QTransform().rotate(90 if clockwise else -90), Qt.FastTransformation
        )
        if img.isNull():
            return False
        img.setDevicePixelRatio(1.0)

        def mp(p: QPointF) -> QPointF:
            return QPointF(h - p.y(), p.x()) if clockwise else QPointF(p.y(), w - p.x())

        for s in self.shapes:
            if s.kind in ("rect", "ellipse", "mosaic"):
                r = s.rect
                a, b = mp(r.topLeft()), mp(r.bottomRight())   # 对角两点转完还是对角
                s.rect = QRectF(a, b).normalized()
            elif s.kind == "arrow":
                s.p1, s.p2 = mp(s.p1), mp(s.p2)
            elif s.kind == "pen":
                s.points = [mp(p) for p in s.points]
            else:                                             # text / number
                s.pos = mp(s.pos)

        # 撤销栈里的坐标是旧方向的，留着按 Ctrl+Z 会把标注弹到错位置
        self.history = []
        self.sel_shape = None
        self.cur = None
        self.set_photo(QPixmap.fromImage(img))
        self.image_ok = True
        self.rotated = True
        return True

    # ---------- 拖图（放大之后挪位置）
    def _scroll_area(self):
        """往上找包着自己的 QScrollArea。截图遮罩里没有，返回 None。"""
        w = self.parentWidget()
        while w is not None:
            if isinstance(w, QScrollArea):
                return w
            w = w.parentWidget()
        return None

    def _can_pan(self) -> bool:
        """图比视口大、真能挪的时候才算能拖。

        图整张都看得见时滚动条范围是 0，这时拖鼠标什么都不会动，还给个
        抓手光标只会让人以为坏了 —— 干脆不给。
        """
        a = self._scroll_area()
        if a is None:
            return False
        return (a.horizontalScrollBar().maximum() > 0
                or a.verticalScrollBar().maximum() > 0)

    def _left_pan_ok(self, pos) -> bool:
        """左键按在空白处要不要当拖图。

        拿着形状工具时不算（那是画东西），点中标注 / 控制点时不算（那是改它），
        文字输入框或取字层开着时也不算。这几样都各有各的用处，抢了就没法干活。
        """
        if self.state == "viewing":
            return True
        if getattr(self, "le", None) is not None:
            return False
        if self.tool not in ("", "select"):
            return False
        if self.ocr_words:
            return False
        if not (self.color_popup.isHidden() and self.stroke_popup.isHidden()):
            return False
        ip = self._to_img(pos)
        if self._shape_handle_at(ip) >= 0:
            return False
        return self._hit_shape(ip) is None

    def _pan_start(self, pos) -> bool:
        if not self._can_pan():
            return False
        self._panning = True
        self._pan_moved = False
        self._pan_from = QPoint(pos)
        self.setCursor(Qt.ClosedHandCursor)
        return True

    def _pan_move(self, pos) -> None:
        d = QPoint(pos) - self._pan_from
        if d.isNull():
            return
        self._pan_from = QPoint(pos)
        self._pan_moved = True
        self.pan_by.emit(d.x(), d.y())

    def mousePressEvent(self, e):
        pos = e.position().toPoint()
        # 中键：不管有没有拿工具，按下去就能拖
        if e.button() == Qt.MiddleButton:
            self._pan_start(pos)
            e.accept()
            return
        if e.button() == Qt.LeftButton:
            if (self._space_down or self._left_pan_ok(pos)) and self._pan_start(pos):
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._panning:
            self._pan_move(e.position().toPoint())
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._panning and e.button() in (Qt.LeftButton, Qt.MiddleButton):
            pos = e.position().toPoint()
            self._panning = False
            # 按下又没拖动 = 就是普通点了一下空白处，该取消选中还得取消
            if not self._pan_moved and e.button() == Qt.LeftButton:
                self.anno_empty_press(self._to_img(pos))
            self.update_cursor(self._to_img(pos))
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def update_cursor(self, pos):
        """鼠标形状。能拖图的地方给抓手，按下去变抓手握紧。"""
        if self._panning:
            self.setCursor(Qt.ClosedHandCursor)
            return
        if self._space_down:
            self.setCursor(Qt.OpenHandCursor)
            return
        if self.state != "editing":
            self.setCursor(Qt.OpenHandCursor if self._can_pan() else Qt.ArrowCursor)
            return
        super().update_cursor(pos)
        if self.tool in ("", "select") and self._can_pan():
            if self._hit_shape(pos) is None and self._shape_handle_at(pos) < 0:
                self.setCursor(Qt.OpenHandCursor)

    def focusOutEvent(self, e):
        # 按着空格把窗口切走，不然回来时还以为空格是按住的状态
        self._space_down = False
        super().focusOutEvent(e)

    # ---------- 输入：滚轮缩放优先于标注，翻页让位于标注
    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if not d:
            e.ignore()
            return
        # Alt+滚轮留给标注（选中后改线宽/字号）。老项目里这是不按修饰键的
        # 默认行为，现在让位给缩放 —— 缩放是高频，改线宽一年用不了两次
        if e.modifiers() & Qt.AltModifier and self.sel_shape is not None:
            super().wheelEvent(e)
            return
        # Shift+滚轮：纵向滚图。放大到 200% 之后总得能上下挪，只靠拖滚动条
        # 太难受。不交给 QScrollArea 自己处理 —— 它会按 Qt 的惯例把 Shift
        # 当成「换成横向滚」，而这里要的是上下
        if e.modifiers() & Qt.ShiftModifier:
            self.scroll_by.emit(-d)
            e.accept()
            return
        # 一格 = 120，笔记本触控板会给出更小的增量；按增量折算倍率，
        # 否则轻轻一划就跳好几级
        factor = ZOOM_STEP ** (max(-240, min(240, d)) / 120.0)
        p = e.position()
        self.zoom_at.emit(factor, p.x(), p.y())
        e.accept()

    def keyPressEvent(self, e):
        # Ctrl+0 / Ctrl+1：看图软件的老习惯（Photoshop / 资源管理器照片查看器都这样）。
        # 先于标注判断，不然拿着工具时这两个键会被吞掉
        if e.modifiers() & Qt.ControlModifier:
            if e.key() == Qt.Key_0:
                self.fit_req.emit()
                e.accept()
                return
            if e.key() == Qt.Key_1:
                self.actual_req.emit()
                e.accept()
                return
        # 空格按住 = 临时抓手。自动重复不算，否则按住一会儿光标闪个不停
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._space_down = True
            self.setCursor(Qt.ClosedHandCursor if self._panning else Qt.OpenHandCursor)
            e.accept()
            return
        if self.sel_shape is None:
            if e.key() == Qt.Key_Left:
                self.page_step.emit(-1)
                return
            if e.key() == Qt.Key_Right:
                self.page_step.emit(1)
                return
            if e.key() == Qt.Key_PageUp:
                self.page_step.emit(-1)
                return
            if e.key() == Qt.Key_PageDown:
                self.page_step.emit(1)
                return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._space_down = False
            self.update_cursor(self._to_img(self.mapFromGlobal(QCursor.pos())))
            e.accept()
            return
        super().keyReleaseEvent(e)


class _Area(QScrollArea):
    """滚动区：滚轮一律缩放，不滚动。

    图被缩到比视口小的时候（fit 之后大多数情况都这样），画布只占中间一块，
    鼠标压在空白处时滚轮事件落到滚动区上。不接管的话「滚轮缩放」在空白处
    就失灵，用户会觉得这功能时好时坏。滚动交给滚动条和拖拽。
    """

    def __init__(self, win: "ImageWindow") -> None:
        super().__init__(win)
        self._win = win

    def viewportEvent(self, e):
        # 滚轮事件落在**视口**上，不是落在 QScrollArea 自己身上 —— 重写
        # wheelEvent 是收不到的（QAbstractScrollArea 的滚轮处理挂在视口上）
        if e.type() == QEvent.Wheel:
            if e.modifiers() & Qt.ShiftModifier:
                vb = self.verticalScrollBar()
                vb.setValue(vb.value() - e.angleDelta().y())
            else:
                self._win._wheel_zoom(e)
            return True
        return super().viewportEvent(e)


class ImageWindow(QWidget):
    """看图 / 标注窗口。整个进程只用一个，再打开新图就替换内容。"""

    def __init__(self, paths, api=None, index: int = 0, parent=None) -> None:
        super().__init__(parent, Qt.Window)
        self.api = api
        self.paths = list(paths)
        self.idx = max(0, min(index, len(self.paths) - 1))
        self._editing = True         # 打开就是编辑态，工具条直接摊在顶栏
        # 「适应窗口」是个模式：开着的时候拉窗口 / 翻页 / 旋转都会自动重算，
        # 用户一旦自己滚轮或点 ± 就退出（他有明确想看的倍率，别再替他改）
        self._fit_mode = True
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(60)
        self._fit_timer.timeout.connect(self._fit)
        self.setObjectName("main")
        self.setMinimumWidth(MIN_W)

        dpr = QGuiApplication.primaryScreen().availableGeometry()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        top = QWidget(self)
        top.setObjectName("topbar")
        top.setFixedHeight(52)          # 工具条本身 40，留上下各 6
        self._topbar = top              # toast 要贴着它下沿定位
        hb = QHBoxLayout(top)
        hb.setContentsMargins(10, 6, 10, 6)
        hb.setSpacing(6)

        self.canvas = Canvas(self)
        # 工具条从画布上摘下来钉进顶栏 —— 看图时它飘在图上会一直挡内容
        self.canvas.host_bar(top, hb)
        self.canvas.zoom_at.connect(self._zoom_at)
        self.canvas.scroll_by.connect(self._scroll_y)
        self.canvas.page_step.connect(self._page)
        self.canvas.pan_by.connect(self._pan)
        self.canvas.fit_req.connect(self._fit)
        self.canvas.actual_req.connect(self._actual_size)

        hb.addStretch(1)

        # 缩放组。左边这颗 = 适应窗口（Ctrl+0），百分比按钮兼作「回 1:1」
        self.btn_fit = self._tiny(icons.fit_icon(self._icol()), T("Fit to window (Ctrl+0)"))
        # 四角 + 中间方块比 ± 那种两笔图形细节多，14px 下四角会糊成一圈
        self.btn_fit.setIconSize(QSize(16, 16))
        # 不能直接连 self._fit：clicked 会带一个 checked=False 当第一个参数，
        # 正好喂给 fill，等于永远「不许放大」
        self.btn_fit.clicked.connect(lambda *_: self._fit())
        hb.addWidget(self.btn_fit)

        self.btn_out = self._tiny(icons.minus_icon(self._icol()), T("Zoom out"))
        self.btn_out.clicked.connect(lambda: self._zoom_by(-1))
        hb.addWidget(self.btn_out)

        self.btn_zoom = QPushButton("100%", top)
        self.btn_zoom.setObjectName("ghost")
        self.btn_zoom.setFixedHeight(30)
        self.btn_zoom.setMinimumWidth(58)
        self.btn_zoom.setFocusPolicy(Qt.NoFocus)
        self.btn_zoom.setToolTip(T("Click for 100%"))
        self.btn_zoom.clicked.connect(self._actual_size)
        hb.addWidget(self.btn_zoom)

        self.btn_in = self._tiny(icons.plus_icon(self._icol()), T("Zoom in"))
        self.btn_in.clicked.connect(lambda: self._zoom_by(1))
        hb.addWidget(self.btn_in)

        gap = QLabel("", top)
        gap.setFixedWidth(10)
        hb.addWidget(gap)

        # 翻页组
        self.btn_prev = self._tiny(icons.chevron_icon(self._icol(), True), T("Previous image"))
        self.btn_prev.clicked.connect(lambda: self._page(-1))
        hb.addWidget(self.btn_prev)

        self.lb_pos = QLabel("", top)
        self.lb_pos.setObjectName("status")
        self.lb_pos.setAlignment(Qt.AlignCenter)
        self.lb_pos.setMinimumWidth(64)
        hb.addWidget(self.lb_pos)

        self.btn_next = self._tiny(icons.chevron_icon(self._icol(), False), T("Next image"))
        self.btn_next.clicked.connect(lambda: self._page(1))
        hb.addWidget(self.btn_next)

        gap = QLabel("", top)
        gap.setFixedWidth(10)
        hb.addWidget(gap)

        # 旋转组：一次 90°，转反了再按另一颗回来（和看图软件的习惯一致）。
        # 图标比邻居大一号（18 而不是 14）—— 圆弧加箭头的细节在 14px 下会糊
        self.btn_rot_l = self._tiny(icons.rotate_icon(self._icol(), True), T("Rotate left"))
        self.btn_rot_l.setIconSize(QSize(18, 18))
        self.btn_rot_l.clicked.connect(lambda: self._rotate(False))
        hb.addWidget(self.btn_rot_l)

        self.btn_rot_r = self._tiny(icons.rotate_icon(self._icol(), False), T("Rotate right"))
        self.btn_rot_r.setIconSize(QSize(18, 18))
        self.btn_rot_r.clicked.connect(lambda: self._rotate(True))
        hb.addWidget(self.btn_rot_r)

        # 「编辑」和「另存 / 完成」占同一个位置：浏览态显示编辑，编辑态换成
        # 那一组动作键。这样顶栏宽度不会因为进出编辑来回跳
        self.btn_edit = QPushButton(T("Edit"), top)
        self.btn_edit.setObjectName("primary")
        self.btn_edit.setCursor(Qt.PointingHandCursor)
        self.btn_edit.setFocusPolicy(Qt.NoFocus)
        self.btn_edit.setToolTip(T("Show the annotation tools"))
        self.btn_edit.setFixedHeight(30)
        self.btn_edit.setMinimumWidth(64)
        self.btn_edit.clicked.connect(lambda *_: self.toggle_edit())
        hb.addWidget(self.btn_edit)

        # 另存 / 取消 / 完成 从工具条里摘出来钉在顶栏最右：工具条只管工具，
        # 动作分开摆才不会被 8 个工具挤成一串
        self.bar_actions = self.canvas.bar.take_actions()
        self.bar_actions.setParent(top)
        hb.addWidget(self.bar_actions)
        # 看图窗里「取消」没有意义 —— 关窗口有右上角那个 X；截图遮罩才需要
        # 它退出这次截图。藏掉少一颗让人犹豫的按钮
        self.canvas.bar.btn_close.hide()

        v.addWidget(top)

        # 一句话反馈：复制 / 另存 / 钉屏之后得有个回响，不然用户以为没反应。
        # 浮在图片下方居中，2 秒自己收
        self._toast_lb = QLabel(self)
        self._toast_lb.setObjectName("toast")
        self._toast_lb.setAlignment(Qt.AlignCenter)
        # 只给这颗设置样式：窗口级 setStyleSheet 会把壳的全局样式顶掉，
        # 顶栏和按钮全变系统灰。toast 深底白字在 4 套主题上都成立
        self._toast_lb.setAttribute(Qt.WA_StyledBackground, True)
        self._toast_lb.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._toast_lb.hide)

        # 窗口自己不留关闭按钮和文件名 —— 标题栏已经有文件名，右上角就能关，
        # 顶栏再放一遍只是占掉图的宽度
        self.area = _Area(self)
        self.area.setWidgetResizable(False)     # 画布自己定尺寸，别拉伸
        self.area.setAlignment(Qt.AlignCenter)
        self.area.setObjectName("content")
        self.area.setWidget(self.canvas)
        v.addWidget(self.area, 1)

        self._load_current()

        # 初始尺寸：小图贴着图开，大图按屏幕 85% 开，剩下的交给滚动条。
        # 缩放先按 1:1 设，show 之后有真实视口了再 fit —— 这时拿到的
        # viewport 尺寸才是准的，早算会用上一个窗口的数字
        #
        # 宽度下限按顶栏**编辑态**的真实需求算：工具条 + 动作键 + 缩放 + 翻页
        # 排满要 800 出头，写死 720 的话点「编辑」右边就缺一截。浏览态可以窄，
        # 但窗口开了就别让它一进去编辑就裁按钮
        need = self._topbar_need()
        self.setMinimumWidth(need)
        if self.canvas.image_ok:
            sel = self.canvas.selection
            cw, ch = max(1, sel.width()), max(1, sel.height())
            # 宽至少要放下顶栏（不然工具条被裁），高贴着图给。
            # 不要去按图的比例反推高度：宽度是被顶栏顶上去的，一推就把小图
            # 的窗口拉到满屏高，图还是那一小块，反而更空
            w = min(max(cw + 24, need), int(dpr.width() * 0.85))
            h = min(ch + 52 + 24, int(dpr.height() * 0.85))
            self.resize(w, max(h, 400))
        else:
            self.resize(need, 300)

        # 打开就进编辑态：看图顺手画两笔是主用法，别让人先找「编辑」在哪
        self.toggle_edit(True)

    # ------------------------------------------------------------ 小工具
    def _icol(self) -> str:
        """图标颜色。优先跟壳的当前主题；api 没给（单独测试）就用深色主题。"""
        try:
            return self.api.palette.icon
        except Exception:
            from core import theme as th

            return th.get("dark").icon

    def _tiny(self, icon: QIcon, tip: str = "") -> QPushButton:
        b = QPushButton(self)
        b.setObjectName("iconbtn")
        b.setFixedSize(30, 30)
        b.setIcon(icon)
        b.setIconSize(QSize(14, 14))
        b.setFocusPolicy(Qt.NoFocus)        # 焦点留给画布，方向键才翻得动页
        b.setCursor(Qt.PointingHandCursor)
        if tip:
            b.setToolTip(tip)
        return b

    # ------------------------------------------------------------ 编辑态
    def _topbar_need(self) -> int:
        """顶栏在编辑态下需要多少宽度才不被裁。

        量之前得把「只有编辑态才显示」的控件都 show 出来 —— 隐藏的控件
        不参与布局，直接取 sizeHint 会少掉工具条和整组动作键，算出来偏小，
        点开「编辑」右边就缺一截。
        """
        self._editing = True
        self.canvas.set_viewing(False)
        self.btn_edit.hide()
        self.bar_actions.show()
        top = self.btn_edit.parentWidget()
        lay = top.layout() if top is not None else None
        if lay is not None:
            lay.activate()
        need = top.sizeHint().width() if top is not None else MIN_W
        self.canvas.set_viewing(True)
        self.bar_actions.hide()
        self.btn_edit.show()
        self._editing = False
        return max(MIN_W, need + 4)

    def toggle_edit(self, on=None) -> None:
        """进 / 出标注态。

        查看态下画布不接编辑事件（AnnoEditor.set_viewing 的 viewing 分支），
        鼠标怎么点都不会画出东西；工具条和动作键一并收起。
        """
        on = (not self._editing) if on is None else bool(on)
        self._editing = on
        self.canvas.set_viewing(not on)
        self.btn_edit.setVisible(not on)
        self.bar_actions.setVisible(on)
        if on:
            self.canvas.setFocus()

    # ------------------------------------------------------------ 标注动作
    # 这四个 after_* 原来一个都没实现 —— 工具条上的钉屏和取消点了真的什么都
    # 不发生（引擎默认就是空实现）。补上之后才有回响
    def after_copy(self, img: QImage) -> None:
        # 勾 = 完成：图已经进剪贴板了（引擎在调这个回调之前就 setImage 了），
        # 窗口直接关掉 —— 看图窗是为了一张图开的，做完就该退，不用再摸右上角。
        # 不弹提示：窗口马上就没了，那行字等于没显示
        self.close()

    def after_save(self, path: str, img: QImage) -> None:
        self._toast(T("Saved: {name}").format(name=os.path.basename(path)))
        # 存过盘了，方向和标注都落地了，别再提示「还没另存」
        self.canvas.rotated = False

    def after_save_cancel(self) -> None:
        # 另存对话框点了取消：只是不存，窗口和标注都得留着
        self._toast(T("Save cancelled"))

    def after_cancel(self) -> None:
        # 看图窗里的「取消」= 退出编辑态，不是关窗 —— 关窗有右上角那个 X
        self.toggle_edit(False)

    def after_pin(self, img: QImage) -> None:
        """钉在屏幕上。钉屏是独立窗口，本窗口关掉它也不受影响。"""
        try:
            from .pin import pin_image

            pin_image(img, at=QCursor.pos())
        except Exception as e:
            log(f"[capture] 钉屏失败: {e}")
            self._toast(T("Can't pin this image: {err}").format(err=e))
            return
        self._toast(T("Pinned on screen · {w}×{h}").format(
            w=img.width(), h=img.height()))

    # ------------------------------------------------------------ 反馈
    def _toast(self, text: str, ms: int = 2200) -> None:
        """一句话回响，浮在图片下方居中，自己消失。

        底色取 menu_bg 再加一条 line 描边：这扇窗自己的背景就是 bg，
        浮层用半透明深色的话在深色主题上跟背景差 3 个色阶，等于没有 ——
        第一版就是这样，只看得到一排白字浮在图上。
        """
        try:
            pal = self.api.palette
        except Exception:
            from core import theme as th

            pal = th.get("dark")
        self._toast_lb.setStyleSheet(
            f"QLabel{{background:{pal.menu_bg};color:{pal.text};"
            f"border:1px solid {pal.line};border-radius:9px;"
            "padding:7px 15px;font-size:12px;font-family:'Microsoft YaHei';}"
        )
        self._toast_lb.setText(text)
        self._place_toast()
        self._toast_lb.show()
        self._toast_lb.raise_()
        self._toast_timer.start(ms)

    def _place_toast(self) -> None:
        lb = getattr(self, "_toast_lb", None)
        top = getattr(self, "_topbar", None)
        if lb is None or top is None:
            return
        lb.adjustSize()
        # 贴着顶栏下沿，而不是某个按钮 —— 「编辑」按钮在默认编辑态是隐藏的，
        # 隐藏控件没有真实 geometry，拿它定位会把提示压到工具条上
        lb.move(max(8, (self.width() - lb.width()) // 2),
                top.geometry().bottom() + 18)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._place_toast()
        # 适应窗口模式下窗口一改就得重算，不然拉大窗口图还停在原来的倍率，
        # 四周一圈空着。拖边框会连发 resize，攒 60ms 只算最后一次
        if self._fit_mode and self.canvas.image_ok and self.isVisible():
            self._fit_timer.start()

    # ------------------------------------------------------------ 装载
    def showEvent(self, e) -> None:
        super().showEvent(e)
        # 每次显示都重算，不是「只有第一次」：
        # 关窗口只是 hide（顶层窗口没设 WA_DeleteOnClose，对象还活着），
        # 下次从图库再打开会复用同一个窗口。旧的一次性标记拦着不让 fit，
        # 结果新图停在 1:1 —— 这就是「大图打开还是 100%」的来源。
        if self._fit_mode:
            QTimer.singleShot(0, self._fit)
        # 方向键翻页靠画布收键，焦点必须在画布上；窗口默认焦点可能落在顶栏
        self.canvas.setFocus()

    def closeEvent(self, e) -> None:
        # 关掉 = 这次看图结束。下次显示按「刚打开」处理，重新自适应
        self._fit_mode = True
        super().closeEvent(e)

    def set_paths(self, paths, index: int = 0) -> None:
        """换一批图（再打开一次时走这里，不另开窗口）。"""
        self.paths = list(paths)
        self.idx = max(0, min(index, len(self.paths) - 1))
        self._load_current()

    def _load_current(self) -> None:
        p = self.paths[self.idx]
        ok = self.canvas.load(p)

        # 标题里留文件名：顶栏省掉了它，标题栏再不给就没处看自己在看哪张
        self.setWindowTitle(
            f"{os.path.basename(p)} — {T(CFG.title)}" if ok else T("Cannot open this image")
        )
        self.lb_pos.setText(f"{self.idx + 1} / {len(self.paths)}")
        self.btn_prev.setEnabled(self.idx > 0)
        self.btn_next.setEnabled(self.idx < len(self.paths) - 1)

        self.canvas.zoom = 1.0
        if ok:
            sel = self.canvas.selection
            self.canvas.setFixedSize(sel.size())
        # 换图 = 重新打开：回到自适应。窗口正好看不见（刚 close 又被复用）时
        # 视口尺寸还是旧值，交给 showEvent 那一次算
        self._fit_mode = True
        if self.isVisible():
            self._fit()

    # ------------------------------------------------------------ 缩放
    def _zoom_by(self, direction: int) -> None:
        z = self.canvas.zoom * (ZOOM_STEP if direction > 0 else 1 / ZOOM_STEP)
        self._apply_zoom(z)

    def _zoom_at(self, factor: float, x: float, y: float) -> None:
        """滚轮缩放。x/y 是画布内坐标，换算成视口内坐标再交给 _apply_zoom。

        换算这一步不能省：滚动区已经滚了多远，画布坐标就比视口坐标多多少。
        直接用画布坐标当锚点，图一旦滚过，缩放就会往左上角跑。
        """
        hb = self.area.horizontalScrollBar().value()
        vb = self.area.verticalScrollBar().value()
        z = self.canvas.zoom * factor
        self._apply_zoom(z, anchor=QPointF(x - hb, y - vb))

    def _wheel_zoom(self, e) -> None:
        """鼠标在画布外的空白处滚轮（图比视口小时很常见）。"""
        d = e.angleDelta().y()
        if not d:
            e.ignore()
            return
        factor = ZOOM_STEP ** (max(-240, min(240, d)) / 120.0)
        self._apply_zoom(self.canvas.zoom * factor, anchor=e.position())
        e.accept()

    def _scroll_y(self, dy: int) -> None:
        vb = self.area.verticalScrollBar()
        vb.setValue(vb.value() + dy)

    def _pan(self, dx: int, dy: int) -> None:
        """拖图：内容要跟着鼠标走，所以滚动条往**反方向**推。

        某一轴上没有可滚范围（图比视口窄 / 矮）就跳过，不然 setValue
        在一个 0~0 的滚动条上空跑，用户会觉得手指按住却没反应。
        """
        hb = self.area.horizontalScrollBar()
        vb = self.area.verticalScrollBar()
        if hb.maximum() > 0:
            hb.setValue(hb.value() - dx)
        if vb.maximum() > 0:
            vb.setValue(vb.value() - dy)

    def _actual_size(self) -> None:
        self._apply_zoom(1.0)

    def _rotate(self, clockwise: bool) -> None:
        """左转 / 右转 90°。转完回到 fit —— 宽高互换之后旧的滚动位置没意义。"""
        if not self.canvas.rotate(clockwise):
            return
        sel = self.canvas.selection
        self.canvas.zoom = 1.0
        self.canvas.setFixedSize(sel.size())
        self._fit()
        if self.canvas.shapes:
            self._toast(T("Rotated · annotations turned with it"))
        else:
            self._toast(T("Rotated 90°"))

    def _fit(self, fill: bool = False) -> None:
        """缩到整图可见，并进入「适应窗口」模式。

        **只缩不放**：图比窗口大就缩到放得下，图比窗口小就保持 1:1。
        放大小图看着像「贴近看」，实际是把 720 宽的截图插值糊一层，还会因为
        按宽填满而纵向超出窗口被裁一条 —— 截图本来一个像素就是原始信息，
        放大只有坏处。要看细节用滚轮。
        """
        if not self.canvas.image_ok:
            return
        sel = self.canvas.selection
        if sel.isEmpty():
            return
        vp = self.area.viewport().size()
        if vp.width() < 20 or vp.height() < 20:
            # 刚 show、布局还没落定。等几拍再算，但别无限转 —— 视口尺寸一直
            # 拿不到就放弃，当前倍率停着总比空转好
            self._fit_try = getattr(self, "_fit_try", 0) + 1
            if self._fit_try <= 5:
                QTimer.singleShot(16, self._fit)
            return
        self._fit_try = 0
        self._fit_mode = True
        z = min(vp.width() / sel.width(), vp.height() / sel.height())
        if not fill:
            z = min(z, 1.0)
        self._apply_zoom(z, keep_center=False, from_fit=True)

    def _apply_zoom(self, z: float, keep_center: bool = True, anchor=None,
                    from_fit: bool = False) -> None:
        if not self.canvas.image_ok:
            return
        # 手动缩放 = 用户有自己想看的倍率，退出适应窗口模式，别再跟着窗口改
        if not from_fit:
            self._fit_mode = False
        z = max(ZOOM_MIN, min(ZOOM_MAX, z))
        # 1.001 这种值显示成「100%」但画布比原图多一个像素，滚动条会出现，
        # 看着像图被切了一条边。贴近 1:1 就干脆取整
        if abs(z - 1.0) < 0.015:
            z = 1.0
        old = self.canvas.zoom or 1.0
        if abs(z - old) < 1e-6:
            # 倍率没变也得把百分比写对：翻页时 canvas.zoom 会被重置成 1.0，
            # 新图若正好是 100%，这里早退的话按钮上还留着上一张的 42%
            self.btn_zoom.setText(f"{round(z * 100)}%")
            return

        hbar = self.area.horizontalScrollBar()
        vbar = self.area.verticalScrollBar()
        vp = self.area.viewport()
        ax = ay = 0.0
        if anchor is not None:
            # 锚点夹在画布范围内：鼠标停在空白处时，锚点会落到图外，
            # 不夹的话滚动条一夹取，图会被推到左上角
            ax = max(0.0, min(float(anchor.x()), float(self.canvas.width())))
            ay = max(0.0, min(float(anchor.y()), float(self.canvas.height())))
            ix = (hbar.value() + ax) / old
            iy = (vbar.value() + ay) / old
        elif keep_center:
            # 记住视口中心落在图上的哪一点，缩放后把它滚回同样的位置。
            # 不这么做的话，放大一次图就从左上角开始，得重新找刚才看的细节
            cx = (hbar.value() + vp.width() / 2) / old
            cy = (vbar.value() + vp.height() / 2) / old

        self.canvas.zoom = z
        sel = self.canvas.selection
        # 画布尺寸按缩放后的显示尺寸给，滚动条由 QScrollArea 自己算。
        # 标注坐标、马赛克采样、导出全按逻辑像素走，由 editor 的 _to_img 换算
        self.canvas.setFixedSize(
            max(1, int(sel.width() * z)), max(1, int(sel.height() * z))
        )
        self.canvas.update()

        if anchor is not None:
            hbar.setValue(int(round(ix * z - ax)))
            vbar.setValue(int(round(iy * z - ay)))
        elif keep_center:
            hbar.setValue(int(cx * z - vp.width() / 2))
            vbar.setValue(int(cy * z - vp.height() / 2))

        self.btn_zoom.setText(f"{round(z * 100)}%")
        # 能不能拖图会随缩放变（fit 时没得拖、放大后就能），光标当场换一次，
        # 不然滚完 wheel 鼠标没动，光标还停在十字上
        self.canvas.update_cursor(
            self.canvas._to_img(self.canvas.mapFromGlobal(QCursor.pos()))
        )

    # ------------------------------------------------------------ 翻页
    def _page(self, direction: int) -> None:
        i = self.idx + direction
        if not (0 <= i < len(self.paths)):
            return
        if self.canvas.shapes or self.canvas.rotated:
            # 有标没另存 / 转过角度没另存：切走就没了。宁可多问一句。
            # 按钮文字自己给 —— 壳没装 Qt 的翻译包，标准 Yes/No 会是英文
            from PySide6.QtWidgets import QMessageBox

            box = QMessageBox(self)
            box.setWindowTitle(T("Unsaved annotations"))
            box.setText(
                T("This image has annotations that were not saved. Switch anyway?")
            )
            yes = box.addButton(T("Switch anyway"), QMessageBox.YesRole)
            no = box.addButton(T("Stay here"), QMessageBox.NoRole)
            box.setDefaultButton(no)
            box.exec()
            if box.clickedButton() is not yes:
                return
        self.idx = i
        self._load_current()


# 整个进程只留一个看图窗口（Qt 只管 C++ 侧，Python 不留引用就会被回收）
_WIN: "ImageWindow | None" = None

IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.webp *.bmp)"


def open_paths(paths, api=None, index: int = 0, edit: bool = True) -> int:
    """按路径开窗口，返回收进来的张数。失效路径会被跳过。

    多张图进**同一个**窗口，用 ‹ › 翻 —— 双击图库一次开一堆窗口，
    桌面很快就堆满，翻页本来也比切窗口快。

    默认 edit=True：打开就是可标注状态。双击和右键「标注」现在是同一个结果，
    差别只在右键那条语义更明确。
    """
    global _WIN
    good = [os.path.abspath(p) for p in paths if os.path.isfile(p)]
    if not good:
        return 0

    if _WIN is not None:
        try:
            win = _WIN
            win.set_paths(good, index)
            win.toggle_edit(edit)
            win.show()
            win.raise_()
            win.activateWindow()
            return len(good)
        except RuntimeError:
            # C++ 对象已经销毁（窗口关掉后 Qt 会删掉它），重新建一个
            _WIN = None

    win = ImageWindow(good, api, index)
    win.toggle_edit(edit)
    win.show()
    win.raise_()
    win.activateWindow()
    _WIN = win
    win.destroyed.connect(_forget_win)
    return len(good)


def _forget_win(*_args) -> None:
    global _WIN
    _WIN = None


def ask_and_open(parent=None, api=None) -> int:
    """文件对话框 → 打开。起始目录用存档目录，省得每次自己翻。"""
    d = S.save_dir()
    paths, _ = QFileDialog.getOpenFileNames(
        parent, T("Open an image"), d, IMAGE_FILTER
    )
    if not paths:
        return 0
    return open_paths(paths, api)
