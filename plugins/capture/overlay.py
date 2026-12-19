"""全屏遮罩：选区、黑幕、窗口识别、八个控制点。

从 bibitu_old / bibitu.py 整段搬过来的（原 329~1171 行），只改了导入路径：

    CFG / cfg()   → 插件自带的 settings.py（配置落在 data/<slug>/capture/）
    winpick       → platform_backend 按平台路由（Win=winpick / Mac=mac_backend）
    pin           → 同目录模块（钉屏，缺了就是钉不上，不影响截图）

标注、取字、撤销、导出全在 editor.AnnoEditor 里，这里只负责「图从哪来、
选区怎么定」，一行没重写。
"""

from __future__ import annotations

import os
import sys
import time

from PySide6.QtCore import (
    Qt, QPoint, QRect, QRectF, QSize, Signal, QTimer, QEvent,
)
from PySide6.QtGui import (
    QBrush, QColor, QCursor, QFont, QGuiApplication, QIcon, QImage,
    QKeyEvent, QPainter, QPen, QPixmap,
)
from PySide6.QtWidgets import QApplication, QWidget

from core.i18n import T
from core.paths import log as _shell_log

from . import naming
from . import settings as CFG
from . import editor as E
from .editor import AnnoEditor


def log(msg: str) -> None:
    _shell_log(f"[capture] {msg}")


def cfg() -> dict:
    """老代码里满篇的 cfg()["xxx"]。保持原样，不逐行改。"""
    return CFG.load()


# ---------------------------------------------------------------- 全屏遮罩
def blit_window_pixmap(base: QPixmap, win_pm: QPixmap, rect, gwr,
                       dpr=1.0, origin=(0, 0)):
    """把「窗口自身的完整内容」贴回整屏底图的对应位置，返回新底图。

    rect 是视觉矩形（控件坐标，逻辑像素），gwr 是抓图对应的物理屏幕矩形
    （GetWindowRect，比视觉矩形大一圈隐形边框）。origin 是屏幕左上角的
    物理坐标（多屏时主屏不一定在 0,0）。

    两个坐标系别混：
      · **目标**用逻辑坐标 —— QPainter 画在带 dpr 的 QPixmap 上时会自己
        按 dpr 放大，再乘 dpr 就画到两倍远的地方去了。
      · **源**用抓图的像素坐标 —— 那张图是按物理屏幕尺寸画的，要先乘 dpr
        再加屏幕原点，才能对上 gwr。

    单独抽出来是因为这里最容易错 1~2px：直接 drawPixmap(rect, pm) 会把
    Win10/11 那 7px 隐形边框一起贴进去，整个画面往右下偏。
    """
    l, t, r, b = [float(v) for v in rect]
    gl, gt, gr, gb = [float(v) for v in gwr]
    ox, oy = origin
    if gr <= gl or gb <= gt or r <= l or b <= t:
        return base
    sx = win_pm.width() / (gr - gl)
    sy = win_pm.height() / (gb - gt)
    out = QPixmap(base)
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.drawPixmap(
        QRectF(l, t, r - l, b - t),
        win_pm,
        QRectF((l * dpr + ox - gl) * sx, (t * dpr + oy - gt) * sy,
               (r - l) * dpr * sx, (b - t) * dpr * sy),
    )
    p.end()
    return out


class Overlay(AnnoEditor):
    """截图用的全屏遮罩。

    选区、黑幕、八个控制点是截图特有的；标注、取字、撤销、导出都在
    AnnoEditor 里，这里一行不重写。想搞图片浏览/图库，照着
    viewer_demo.py 继承 AnnoEditor 就行，不用抄这里。
    """

    finished = Signal()
    # 录制模式：框选完成就把矩形交出去，自己不截也不存
    area_selected = Signal(QRect, str)
    # 录制确认阶段拖 handle / 挪选区后发，宿主据此更新录制矩形和确认条位置
    selection_changed = Signal(QRect)

    def __init__(self, record_mode=False):
        super().__init__()
        self.record_mode = bool(record_mode)
        # 前台窗口标题要在遮罩弹出**之前**拿：遮罩一 show 就成了前台窗口，
        # 那时候再问只能问到自己（名字模板里的 {title} 会变成 "Bibitu"）。
        self.shot_title = ""
        try:
            from . import platform_backend as winpick
            self.shot_title = winpick.foreground_title()
        except Exception:
            pass
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setCursor(Qt.CrossCursor)

        self.screen = QGuiApplication.primaryScreen()
        geo = self.screen.geometry()
        self.setGeometry(geo)
        self.pixmap = self.screen.grabWindow(0)      # 底图 = 当前屏幕
        # 底图铺满整个控件，选区只是其中一块 —— 取字/导出/马赛克都得从
        # 屏幕坐标 (0,0) 起算，不能让 _src_rect 自己按选区左上角去推
        self.pixmap_origin = QPoint(0, 0)
        # 原始底图留一份。hover 到被遮挡的窗口时会把那个窗口的内容重画到
        # pixmap 上，窗口一换就得能退回干净的全屏图。
        self._base_pixmap = self.pixmap
        self._cap_cache = {}         # hwnd -> (QPixmap, 抓取时刻)
        self._cap_timer = QTimer(self)
        self._cap_timer.setSingleShot(True)
        self._cap_timer.setInterval(140)     # 鼠标快速划过一串窗口时别每个都抓
        self._cap_timer.timeout.connect(self._apply_hover_capture)
        self._ox = self._oy = 0      # 屏幕原点（物理像素）

        self.state = "idle"          # idle / selecting / editing / drawing
        self.selection = QRect()     # 用户框出来的区域（= 可编辑区域）
        self.anchor = QPoint()
        self.drag_handle = -1        # 0..7 控制点，-1 无
        self.moving = False
        self.move_off = QPoint()
        self._orig_sel = QRect()
        self.last_saved = None       # 这一次截图的落盘路径
        self.pinned = False          # 这一次是钉住了还是复制了，收尾提示要看它
        # 另存对话框从存档目录开始，省得每次自己翻。
        # 注意跟「自动存档」开关无关：关了自动存，另存也该落在同一个地方。
        self.save_dir = CFG.ensure_save_dir()
        self.filename_template = cfg()["filename_template"]

        # 窗口识别：遮罩弹出前先把屏幕上的窗口问一遍存下来。
        # 等遮罩铺满全屏再问，WindowFromPoint 之类只会问到自己。
        self.win_list = []           # [{"rect": (l,t,r,b) 控件坐标, "title", "cls", ...}]
        self.hover_win = None        # 鼠标底下那个窗口
        self.press_win = None        # 按下时锁存，松开判定「是单击还是拖框」
        self.free_select = False     # 这次按下已经变成自由框选了
        # 当前底图上「透视」的是哪个窗口（底图被换成它自己的完整内容）。
        # 只有「单击选中整窗」时才会有值，选区一变就必须清掉 —— 见 _drop_persp。
        self._persp_win = None
        self._wp = None              # 平台窗口后端（懒加载，mouseMove 里不能每帧 import）
        self.load_windows()
        self._update_hover(QCursor.pos())

    # ---------- 窗口识别
    @staticmethod
    def _as_qrect(t) -> QRect:
        """(l, t, r, b) 独占外沿 -> QRect。

        注意别写成 QRect(*t)：QRect 的第三四个参数是宽高，不是 right/bottom，
        直接塞会得到一个宽 1246、高 783 的怪框。
        """
        l, t0, r, b = t
        return QRect(l, t0, r - l, b - t0)

    def load_windows(self):
        """枚举屏幕上的窗口，把物理像素矩形换成控件坐标。

        全屏遮罩铺在 (0,0)，控件是逻辑像素（高分屏要除 dpr），
        所以统一从 pixmap 的物理尺寸推 dpr，不另算。
        """
        self.win_list = []
        try:
            from . import platform_backend as winpick
            self._wp = winpick
            dpr = self.pixmap.devicePixelRatio() or 1.0
            g = self.screen.geometry()
            ox, oy = g.x() * dpr, g.y() * dpr
            self._ox, self._oy = ox, oy
            pw, ph = self.pixmap.width(), self.pixmap.height()
            raw = winpick.list_windows(exclude_pid=winpick.self_pid())
            raw = winpick.clip_to_screen(raw, (ox, oy, ox + pw, oy + ph))
            for w in raw:
                l, t, r, b = w["rect"]
                nw = dict(w)
                nw["rect"] = (int(round((l - ox) / dpr)), int(round((t - oy) / dpr)),
                              int(round((r - ox) / dpr)), int(round((b - oy) / dpr)))
                self.win_list.append(nw)
            log(f"窗口识别：{len(self.win_list)} 个可选窗口")
        except Exception as e:
            log(f"窗口识别不可用: {e}")

    def _update_hover(self, pos):
        """鼠标划到哪就亮哪个窗口。只改高亮，**不动底图**，也不动选区。

        底图必须一直是真实的屏幕内容。用户是照着眼前看到的画面框选的，
        一旦把某个窗口换成「它自己的完整内容」，框出来就不是屏幕上那一块了 ——
        两个窗口叠在一起时最明显：画面上层窗口明明还在，框出来却是下层的。

        所以 hover 阶段只把窗口图**抓进缓存**（为单击时的 0ms 出图做准备），
        真正贴图留到「单击确认要这个窗口」那一刻。
        """
        w = None
        if self._wp is not None and self.win_list:
            w = self._wp.pick_at(self.win_list, pos.x(), pos.y())
        if w is not self.hover_win:
            self.hover_win = w
            self._restore_base()          # 万一还留着上一次的透视，先退回去
            self.update()
            if w is not None:
                self._cap_timer.start()   # 预热缓存，不进画面
            else:
                self._cap_timer.stop()
        self.setCursor(Qt.PointingHandCursor if w else Qt.CrossCursor)

    # ---------- 窗口单独抓取
    def _restore_base(self):
        """把 pixmap 退回干净的整屏底图（之前 hover 时贴过窗口内容）。"""
        if self.pixmap is not self._base_pixmap:
            self.pixmap = self._base_pixmap
            self.update()

    @staticmethod
    def _looks_flat(img: QImage) -> bool:
        """整张图是不是同一个颜色（PrintWindow 对 GPU 直画的窗口会给全黑）。"""
        w, h = img.width(), img.height()
        if w < 4 or h < 4:
            return True
        first = img.pixel(1, 1)
        for yy in range(4):
            for xx in range(4):
                if img.pixel(int(xx * (w - 1) / 3), int(yy * (h - 1) / 3)) != first:
                    return False
        return True

    def _window_pixmap(self, w):
        """取这个窗口的「完整内容」图（不受遮挡）。拿不到返回 None。"""
        hwnd = int(w.get("hwnd") or 0)
        if not hwnd or self._wp is None:
            return None
        now = time.time()
        hit = self._cap_cache.get(hwnd)
        if hit and now - hit[1] < 3.0:       # 3 秒内复用，视频窗口也能跟上
            return hit[0]
        try:
            res = self._wp.grab_window(hwnd)
        except Exception as e:
            log(f"抓窗口失败: {e}")
            self._cap_cache[hwnd] = (None, now)
            return None
        if not res:
            self._cap_cache[hwnd] = (None, now)
            return None
        buf, cw, ch, gwr = res
        img = QImage(buf, cw, ch, QImage.Format_RGB32).copy()
        if img.isNull() or self._looks_flat(img):
            log(f"窗口不支持单独抓取（内容为空）: {w.get('title')!r}")
            self._cap_cache[hwnd] = (None, now)
            return None
        pm = QPixmap.fromImage(img)
        self._cap_cache[hwnd] = (pm, now)
        if len(self._cap_cache) > 8:          # 别把几十个窗口的图全攒在内存里
            oldest = min(self._cap_cache, key=lambda k: self._cap_cache[k][1])
            self._cap_cache.pop(oldest, None)
        return pm

    def _apply_capture(self, w) -> bool:
        """把窗口的完整内容贴回底图。成功返回 True。

        只有「用户单击确认要这个窗口」时才调用 —— 这一刻他的意图是明确的，
        画面换成该窗口的完整内容是在兑现这个意图，而不是篡改他正在框选的画面。
        之后一切照旧：高亮、单击选中、取字、马赛克、导出都是从 self.pixmap
        上按矩形取图，改了这一张图，下游全对。"""
        if not w:
            return False
        pm = self._window_pixmap(w)
        if pm is None:
            self._persp_win = None        # 抓不到就明确作废，别留着旧标记
            return False
        dpr = self._base_pixmap.devicePixelRatio() or 1.0
        gwr = w.get("gwr") or w["rect"]
        self.pixmap = blit_window_pixmap(self._base_pixmap, pm, w["rect"],
                                        gwr, dpr, (self._ox, self._oy))
        self._persp_win = w
        # 截的是哪个窗口，名字模板里的 {title} 就该是它的标题
        if w.get("title"):
            self.shot_title = w["title"]
        self.update()
        return True

    def _drop_persp(self):
        """选区不再是「那个窗口」了 —— 透视作废，退回真实屏幕。

        拖一下控点、把选区挪走、方向键微调、重新拉框，任何一样都意味着
        「我要的是屏幕上这一块」，而不是那个窗口本身。此时必须还原底图，
        否则导出的图会一半是窗口完整内容、一半是屏幕实际内容，而且用户
        根本看不出来。幂等，没透视时只做一次身份比较。
        """
        self._persp_win = None
        self._restore_base()

    def _apply_hover_capture(self):
        """hover 停留够久：只把窗口图抓进缓存，**不改画面**。

        单击选中整窗时就能直接用这份缓存 0ms 出图，而框选阶段看到的
        永远还是真实屏幕。
        """
        w = self.hover_win
        if w is not None:
            self._window_pixmap(w)

    def _snap(self, rect: QRect) -> QRect:
        """拖框时四条边往附近 8px 内的窗口边缘吸。

        差几个像素就会把隔壁窗口的一条边截进来，这是最常见的返工原因。
        """
        if not self.win_list:
            return rect
        xs, ys = [], []
        for w in self.win_list:
            l, t, r, b = w["rect"]
            xs += [l, r]
            ys += [t, b]

        def near(v, cands):
            hit = None
            for c in cands:
                d = abs(v - c)
                if d <= 8 and (hit is None or d < hit[0]):
                    hit = (d, c)
            return hit[1] if hit else None

        l, t = rect.left(), rect.top()
        r, b = rect.right() + 1, rect.bottom() + 1
        nl, nr = near(l, xs), near(r, xs)
        nt, nb = near(t, ys), near(b, ys)
        l = nl if nl is not None else l
        r = nr if nr is not None else r
        t = nt if nt is not None else t
        b = nb if nb is not None else b
        if r <= l:
            l, r = r, l
        if b <= t:
            t, b = b, t
        # (l,t,r,b) 里的 r/b 是独占外沿，转成 QRect 的宽高时不能再减 1，
        # 否则每吸一次就悄悄缩掉一个像素。
        return QRect(l, t, r - l, b - t)

    # ---------- 绘制
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        # 1. 底图
        p.drawPixmap(self.rect(), self.pixmap)

        # 2. 暗幕
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))

        # 窗口识别高亮：鼠标停在哪就先把那个窗口提亮（还没按下，不算选区）。
        # 按下但还没拖出阈值时也保持它 —— 否则单击的一瞬间高亮会闪一下。
        # 光有蓝框分不清是哪个窗口（几个大小相近的窗口叠在一起时尤其明显），
        # 所以在框内左上角写一句窗口标题。
        hover = None
        hover_w = None
        if self.press_win is not None and not self.free_select:
            hover_w = self.press_win
        elif self.state == "idle" and self.hover_win is not None:
            hover_w = self.hover_win
        if hover_w is not None:
            hover = self._as_qrect(hover_w["rect"])
            p.drawPixmap(hover, self.pixmap, self._phys(hover))
            p.setPen(QPen(QColor("#4C6FFF"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRect(hover.adjusted(0, 0, -1, -1))
            self._paint_win_title(p, hover, hover_w.get("title"))
            self._paint_size(
                p, hover,
                T("Release to select the whole window (including hidden parts)")
                if self.press_win else
                T("Click to select the whole window (including hidden parts)"))
            return

        sel = self.selection
        if sel.isNull() or sel.width() < 1:
            self._paint_hint(p)
            return

        # 3. 选区恢复亮度
        p.drawPixmap(sel, self.pixmap, self._phys(sel))

        # 4. 标注 + 选中虚框 + 取字高亮（全在 editor 里）
        self.paint_annotations(p)

        # 5. 边框 + 尺寸提示
        p.setPen(QPen(QColor("#4C6FFF"), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawRect(sel.adjusted(0, 0, -1, -1))

        # 录屏确认阶段（done）遮罩不收，也得让用户看见 handle 才能调框
        if self.state in ("editing", "done"):
            self._paint_handles(p)
            # 这时候画面里是那个窗口的完整内容，不是屏幕上看到的（它可能被
            # 盖着）。明说一句，免得用户以为截错了。
            self._paint_size(p, sel, T("Full window content (not what's on screen)")
                             if self._persp_win is not None else "")

    def _paint_hint(self, p):
        p.setPen(QPen(QColor(255, 255, 255, 200)))
        f = QFont("Microsoft YaHei", 12)
        p.setFont(f)
        tip = T("\n\nDrag to select a region    ·    Right-click or Esc to cancel")
        if self.win_list:
            tip = T("\n\nHover a window and click to grab it whole"
                   "    ·    Drag to select any region"
                   "    ·    Right-click or Esc to cancel")
        p.drawText(self.rect(), Qt.AlignHCenter | Qt.AlignTop, tip)

    def _paint_win_title(self, p, rect, title):
        """在窗口框内左上角写标题。空标题就什么都不画。

        为什么要有：框选阶段看到的是真实屏幕，hover 只是把某个窗口提亮。
        几个大小相近的窗口叠在一起（浏览器 + 编辑器 + 资源管理器）时，
        蓝框落在哪儿、框的是谁，光看轮廓真猜不出来。
        """
        title = (title or "").strip()
        if not title:
            return
        pad = 8
        f = QFont("Microsoft YaHei", 10)
        p.setFont(f)
        fm = p.fontMetrics()
        # 能用的宽度：不超过窗口本身，也不超过屏幕（贴着右边缘的窗口不甩出去）
        avail = min(rect.width() - pad * 2, self.width() - 2 * pad - 4)
        if avail < 48:
            return
        txt = fm.elidedText(title, Qt.ElideRight, avail)
        w = fm.horizontalAdvance(txt) + pad * 2
        h = fm.height() + 6
        x = max(4, min(rect.x() + 8, self.width() - w - 4))
        y = max(4, min(rect.y() + 8, self.height() - h - 4))
        box = QRect(x, y, w, h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(35, 35, 43, 230))
        p.drawRoundedRect(box, 5, 5)
        p.setPen(QPen(QColor(232, 232, 240)))
        p.drawText(box, Qt.AlignCenter, txt)

    def _paint_size(self, p, sel, tail=""):
        txt = f"{sel.width()} × {sel.height()}"
        if tail:
            txt += "   " + tail
        f = QFont("Consolas", 10)
        p.setFont(f)
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(txt) + 14
        h = fm.height() + 8
        x = sel.x() + 2
        y = sel.y() - h - 4 if sel.y() - h - 4 > 0 else sel.y() + 4
        # 贴着屏幕右缘的选区，提示框会甩到屏幕外，往回压一下
        x = max(2, min(x, self.width() - w - 2))
        box = QRect(x, y, w, h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(35, 35, 43, 230))
        p.drawRoundedRect(box, 5, 5)
        p.setPen(QPen(QColor(232, 232, 240)))
        p.drawText(box, Qt.AlignCenter, txt)

    def _handle_rects(self):
        sel = self.selection
        s = E.HANDLE_SIZE
        h = s // 2
        pts = [
            QPoint(sel.left(), sel.top()), QPoint(sel.center().x(), sel.top()),
            QPoint(sel.right(), sel.top()), QPoint(sel.right(), sel.center().y()),
            QPoint(sel.right(), sel.bottom()), QPoint(sel.center().x(), sel.bottom()),
            QPoint(sel.left(), sel.bottom()), QPoint(sel.left(), sel.center().y()),
        ]
        return [QRect(pt.x() - h, pt.y() - h, s, s) for pt in pts]

    def _paint_handles(self, p):
        for r in self._handle_rects():
            p.setPen(QPen(QColor("#4C6FFF"), 1.5))
            p.setBrush(QBrush(QColor("#FFFFFF")))
            p.drawRect(r)

    # ---------- 退回 / 退出
    def _back_to_idle(self):
        """回到「可以重新选窗口」的状态：清选区、清标注，窗口识别接回来。

        Esc 和右键共用。history 也要清 —— 只清 shapes 不清撤销栈的话，
        退回来画一笔再按 Ctrl+Z，会把上一轮的形状捞回来。
        """
        self.state = "idle"
        self.selection = QRect()
        self.shapes.clear()
        self.history.clear()
        self.sel_shape = None
        self.drag_handle = -1
        self.moving = False
        self.bar.hide()
        self.color_popup.hide()
        self.press_win = None
        self.free_select = False
        self._drop_persp()            # 底图退回真实屏幕
        # 强行走一次重新识别：按之前鼠标可能已经挪到别的窗口上了
        self.hover_win = None
        self._update_hover(self.mapFromGlobal(QCursor.pos()))
        self.update()

    def _right_click(self):
        """右键：能退一步就退一步，退无可退才退出截屏。

        1. 已经选中了东西（整窗 / 框选区域）→ 退回「可以重新选窗口」
        2. 什么都还没选 → 直接退出截屏
        中间那几层（文字框、色板、取字层、选中的标注）先各收一层 ——
        跟 Esc 是同一套分级，省得右键按下去人没了。
        """
        if self.state == "done":
            return
        if getattr(self, "le", None) is not None:
            self._commit_text()
            return
        if not self.color_popup.isHidden():
            self.color_popup.hide()
            return
        if self.ocr_words:
            self._clear_ocr_layer()
            return
        if self.sel_shape is not None:
            self.sel_shape = None
            self.update()
            return
        if self.state in ("editing", "selecting", "drawing"):
            self._back_to_idle()
            return
        self.close_overlay()

    # ---------- 鼠标
    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            # 左键还按着（正在拖框、拉控点、画形状）时右键不算数，
            # 免得手一滑把整次截图干掉
            if not (e.buttons() & Qt.LeftButton):
                self._right_click()
            return
        if e.button() != Qt.LeftButton:
            return
        # 输入框 / 色板要优先于选区控制点，否则点控制点时输入框收不掉
        if getattr(self, "le", None) is not None:
            self._commit_text()
            return
        if not self.color_popup.isHidden():
            self.color_popup.hide()
            return
        pos = e.position().toPoint()

        if self.state == "done":
            # 录屏确认阶段：遮罩不收，只让拖 handle / 挪整框，不碰标注、不重画框。
            # 这样画完还能调整大小和位置，宿主靠 selection_changed 跟着更新录制区。
            for i, r in enumerate(self._handle_rects()):
                if r.adjusted(-3, -3, 3, 3).contains(pos):
                    self.drag_handle = i
                    self.anchor = pos
                    self._orig_sel = QRect(self.selection)
                    return
            if self.selection.contains(pos):
                self.moving = True
                self.move_off = pos - self.selection.topLeft()
            return

        if self.state == "editing":
            # 记一次按下前的状态，双击改字时用来回滚误画的形状
            self._press_len = len(self.shapes)
            self._press_hist = len(self.history)
            # 1. 选区自己的控制点
            for i, r in enumerate(self._handle_rects()):
                if r.adjusted(-3, -3, 3, 3).contains(pos):
                    self._drop_persp()      # 拉边改大小 = 不再要那个窗口了
                    self.drag_handle = i
                    self.anchor = pos
                    self._orig_sel = QRect(self.selection)
                    return
            # 2. 标注 / 取字层（editor 里一整套）
            if self.anno_press(pos):
                return
            # 3. 选区里点空白
            if self.selection.contains(pos):
                self._drop_persp()          # 整体挪走同理
                self.sel_shape = None
                self.moving = True
                self.move_off = pos - self.selection.topLeft()
                self.update()
                return
            # 4. 选区外点击
            if self.ocr_words:
                self._clear_ocr_layer()
                return
            if self.sel_shape is not None:
                # 先只是取消选中，别把标注和选区一起清掉
                self.sel_shape = None
                self.update()
                return
            if self.shapes:
                # 有标注时点外面不算「重来」，否则手一滑辛苦画的就没了。
                # 真想重来按 Esc 两次。
                return
            self.shapes.clear()
            self.history.clear()
            self.bar.hide()
            self._drop_persp()
            self.selection = QRect()
            self.state = "selecting"
            self.anchor = pos
            self.press_win = None
            self.free_select = False
            self.update()
            return

        # idle / selecting
        # 记住按下时鼠标底下是哪个窗口：松开时若没拖动，就选中整个窗口
        self.press_win = self.hover_win if self.state == "idle" else None
        self.free_select = False
        self.state = "selecting"
        self.anchor = pos
        self.selection = QRect(pos, pos)
        self.bar.hide()
        self.update()

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()

        if self.state == "idle":
            self._update_hover(pos)
            return

        if self.state == "selecting":
            if not self.free_select:
                if self.press_win is not None:
                    # 在窗口上按下还没拖开：继续亮着那个窗口，
                    # 等鼠标决定是单击（选整窗）还是拖框（自由框选）
                    if (pos - self.anchor).manhattanLength() <= 5:
                        self.update()
                        return
                    self.hover_win = None
                    self.setCursor(Qt.CrossCursor)
                    # 一拖开就说明他不要那个整窗了，要的是手画的这块。
                    # 底图必须当场退回真实屏幕，否则框出来是「窗口完整内容」
                    # 和「屏幕实际内容」拼在一起的假图。
                    self._drop_persp()
                self.free_select = True
            rect = QRect(self.anchor, pos).normalized()
            self.selection = self._snap(rect)
            self.update()
            return

        if self.drag_handle >= 0:
            self._resize_by_handle(pos)
            if self.state == "done":
                self.selection_changed.emit(QRect(self.selection))
            self.update()
            return

        if self.moving:
            tl = pos - self.move_off
            d = tl - self.selection.topLeft()
            if not d.isNull():
                self.selection.moveTo(tl)
                # 标注是屏幕绝对坐标，选区整体挪了，标注得跟着挪
                for s in self.shapes:
                    s.move_by(d.x(), d.y())
            # done 态是录屏确认阶段，不能弹截图的标注工具条
            if self.state != "done":
                self._place_bar()
            if self.state == "done":
                self.selection_changed.emit(QRect(self.selection))
            self.update()
            return

        # 标注拖动 / 拉伸 / 画形状 / 划字
        if self.anno_move(pos):
            return
        self.update_cursor(pos)

    def update_cursor(self, pos):
        if self.state in ("editing", "done"):
            cursors = [Qt.SizeFDiagCursor, Qt.SizeVerCursor, Qt.SizeBDiagCursor,
                       Qt.SizeHorCursor, Qt.SizeFDiagCursor, Qt.SizeVerCursor,
                       Qt.SizeBDiagCursor, Qt.SizeHorCursor]
            for i, r in enumerate(self._handle_rects()):
                if r.adjusted(-3, -3, 3, 3).contains(pos):
                    self.setCursor(cursors[i])
                    return
        super().update_cursor(pos)

    def anno_empty_press(self, pos):
        """截图窗口里点空白 = 拖整个选区（图库里是取消选中）。"""
        self.sel_shape = None
        self.moving = True
        self.move_off = pos - self.selection.topLeft()
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        pos = e.position().toPoint()

        if self.state == "selecting":
            if self.press_win is not None and not self.free_select:
                # 单击：整个窗口进选区。
                # 这一刻必须**同步**把这个窗口单独抓一遍 —— 它可能被别的窗口
                # 盖着，底图里那块是盖它的那个窗口，直接截会截错内容。
                self._cap_timer.stop()
                self._apply_capture(self.press_win)
                self.selection = self._as_qrect(self.press_win["rect"])
                self.press_win = None
                self.hover_win = None
                self.free_select = False
                if self.record_mode:
                    self._handoff_record()
                    return
                self.state = "editing"
                self.setCursor(Qt.ArrowCursor)
                self._place_bar()
                self.bar.show()
                self.update()
                return
            self.press_win = None
            self.free_select = False
            if (self.selection.width() < E.MIN_SELECT
                    or self.selection.height() < E.MIN_SELECT):
                self.state = "idle"
                self.selection = QRect()
                self._update_hover(pos)
                self.update()
                return
            if self.record_mode:
                self._handoff_record()
                return
            self.state = "editing"
            self.setCursor(Qt.ArrowCursor)
            self._place_bar()
            self.bar.show()
            self.update()
            return

        if self.drag_handle >= 0:
            self.drag_handle = -1
            if self.state != "done":
                self._place_bar()
            self.update()
            return

        if self.moving:
            self.moving = False
            self.update()
            return

        if self.anno_release(pos):
            return

    # ---------- 选区调整
    def _resize_by_handle(self, pos):
        o = self._orig_sel
        x1, y1, x2, y2 = o.left(), o.top(), o.right(), o.bottom()
        i = self.drag_handle
        if i in (0, 6, 7):
            x1 = pos.x()
        if i in (2, 3, 4):
            x2 = pos.x()
        if i in (0, 1, 2):
            y1 = pos.y()
        if i in (4, 5, 6):
            y2 = pos.y()
        self.selection = QRect(QPoint(x1, y1), QPoint(x2, y2)).normalized()

    # ---------- 键盘（截图特有的 Esc / 方向键挪选区，其余交给 editor）
    def keyPressEvent(self, e):
        # 录制框已交出去、正等确认条：这 200ms 里 Esc 不该收遮罩（会让框
        # 提前消失，且确认条照弹 = 状态错乱）。取消走确认条自己的 Esc。
        if self.state == "done":
            return
        k = e.key()
        mod = e.modifiers()

        if k == Qt.Key_Escape:
            if self.ocr_words:
                self._clear_ocr_layer()
                return
            if self._close_ocr_box():
                return
            if not self.color_popup.isHidden():
                self.color_popup.hide()
                return
            if self.state == "idle":
                self.close_overlay()
            elif self.state == "editing":
                if self.sel_shape is not None:
                    # 先只是取消选中，别一下把整个选区丢掉
                    self.sel_shape = None
                    self.update()
                    return
                # 回到 idle 就把窗口识别接回来（按 Esc 前鼠标可能已经挪了）。
                # _back_to_idle 里会先清掉 hover，强制走一次重新识别 —— 否则
                # 停在同一个窗口上不会触发，屏幕上还留着上一次贴进去的内容。
                self._back_to_idle()
            else:
                self.close_overlay()
            return

        # 没选中标注时，方向键挪选区
        if (self.state == "editing" and self.sel_shape is None
                and k in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down)):
            step = 10 if (mod & Qt.ShiftModifier) else 1
            d = {Qt.Key_Left: QPoint(-step, 0), Qt.Key_Right: QPoint(step, 0),
                 Qt.Key_Up: QPoint(0, -step), Qt.Key_Down: QPoint(0, step)}[k]
            self._drop_persp()
            self.selection.translate(d)
            self._place_bar()
            self.update()
            return

        super().keyPressEvent(e)

    # ---------- 输出
    def render(self):
        """导出前再核一次透视是否还成立。

        改选区有好几条路（拖控点、整体挪、方向键、重新拉框），漏掉任何一条
        都会导出一张「半边是窗口完整内容、半边是屏幕实际内容」的假图。
        这里做最后一道闸：选区一旦不等于那个窗口的矩形，就当没透视过。
        """
        if self._persp_win is not None:
            if self.selection != self._as_qrect(self._persp_win["rect"]):
                self._drop_persp()
        return super().render()

    def _render(self):
        """老名字，测试和外部脚本在用。"""
        return self.render()

    def _autosave(self, img):
        """落盘一份。返回保存路径，失败返回 None。

        名字走和另存同一套模板（settings.filename_template），
        naming.unique_path 保证不覆盖已有文件。
        """
        if not cfg()["auto_save"]:
            return None
        save_dir = CFG.save_dir()
        try:
            os.makedirs(save_dir, exist_ok=True)
            path = naming.unique_path(
                save_dir, self.filename_template, ".png", title=self.shot_title)
            if not self.save_image(img, path):
                return None
            log(f"自动保存: {path}")
            return path
        except Exception as e:
            log(f"自动保存失败: {e}")
            return None

    def after_copy(self, img):
        self.last_saved = self._autosave(img)
        self.close_overlay()

    def after_save(self, path, img):
        self.last_saved = path
        self.close_overlay()

    def after_pin(self, img):
        """钉在屏幕上，然后退出截图。钉屏是独立窗口，截图窗口关掉它也还在。"""
        self.last_saved = self._autosave(img)
        self.pinned = True
        try:
            from .pin import pin_image
            pin_image(img, at=QCursor.pos())
        except Exception as e:
            log(f"钉屏失败: {e}")
            self.pinned = False
        self.close_overlay()

    def after_cancel(self):
        self.close_overlay()

    def _handoff_record(self):
        """录制模式：框完就交差 —— 不进标注状态、不存图。

        顺序不能反：先发矩形，宿主才拿得到录哪块。

        这里**不立刻 close_overlay**：框是画在遮罩上的，一收遮罩框就没了，
        而确认条要等 200ms（Windows 等桌面还原）才弹，中间是裸屏空窗。
        保持遮罩显示 = 框一直在，等确认条弹出就位后由宿主收遮罩。
        done 态会忽略 Esc / 右键，这两个键交给确认条处理。
        """
        self.state = "done"
        self.area_selected.emit(QRect(self.selection), self.shot_title)

    def copy_and_close(self):
        self.on_bar_copy()

    def save(self):
        self.on_bar_save()

    def close_overlay(self):
        self._cap_timer.stop()
        self._cap_cache.clear()
        self.bar.hide()
        self.color_popup.hide()
        self.ocr_box.hide()
        if getattr(self, "le", None):
            self.le.blockSignals(True)
            self.le.hide()
            self.le = None
        self.hide()
        self.finished.emit()
