# -*- coding: utf-8 -*-
"""
Bibitu 可复用件：一张图 + 一块可编辑区域 + 一整套标注工具。

这里装的是「编辑能力」本身，不关心图从哪来、怎么显示：

    矩形 / 椭圆 / 箭头 / 画笔 / 马赛克 / 文字 / 序号（自动排号）
    颜色选择（带记忆）、选中改色、拖动、缩放、双击改字、滚轮改大小
    快照式撤销栈、Delete 删除
    OCR 取字（Windows 自带引擎）+ 像文本那样划选
    导出成图、复制到剪贴板、另存为

宿主就是一个子类，负责「背景怎么铺」和「区域怎么定」：

    class MyWindow(AnnoEditor):
        def __init__(self):
            super().__init__()                      # 工具条/色板/取字条都建好了
            self.set_photo(QPixmap("a.png"))        # 底图 + 默认整张图都是可编辑区
            self.tool_tip = "..."                   # 想加提示就重写 paint()
        def after_copy(self, img):                  # 复制完之后做什么（默认什么都不做）
            self.status.showMessage("已复制")

坐标约定（很重要）：**一切都用宿主控件坐标**，标注、选区、鼠标事件都在这一个
坐标系里。所以底图必须是 1:1 的——想缩放显示，缩放整个控件（或包一层
QGraphicsView），不要让 editor 去算缩放，否则马赛克采样和取字框全会错位。
高 DPI 由 devicePixelRatio 处理，底图是物理像素，逻辑坐标自动换算。
"""

import os
import re
import copy
import math
import time
import asyncio
import tempfile

from PySide6.QtCore import (
    Qt, QPoint, QPointF, QRect, QRectF, QSize, Signal, QEvent, QStandardPaths,
)
from PySide6.QtGui import (
    QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap, QFont,
    QFontMetricsF, QPolygonF, QBrush, QCursor, QKeyEvent,
)
from PySide6.QtWidgets import (
    QApplication, QWidget, QPushButton, QHBoxLayout, QFrame, QLabel,
    QLineEdit, QFileDialog, QSlider,
)

from . import naming
from . import hoststub as plugins

APP_NAME = "Bibitu"

# ---------------------------------------------------------------- 配置
COLORS = [
    QColor("#FF3B30"),  # 红
    QColor("#FF9500"),  # 橙
    QColor("#34C759"),  # 绿
    QColor("#0A84FF"),  # 蓝
    QColor("#FF2D95"),  # 粉
    QColor("#FFFFFF"),  # 白
]
from core.i18n import T

# 颜色名只是给 tooltip 看的，别的地方都按下标走 —— 所以这里存中文原文，
# 显示的时候过一层 T()
COLOR_NAMES = ["Red", "Orange", "Green", "Blue", "Pink", "White"]
DEFAULT_COLOR_INDEX = 0
LAST_COLOR_INDEX = DEFAULT_COLOR_INDEX   # 记住上次选的颜色，下次沿用
STROKE_WIDTH = 3
WIDTH_MIN, WIDTH_MAX = 1, 12
LAST_WIDTH = STROKE_WIDTH       # 记住上次用的线宽，下次沿用
HANDLE_SIZE = 8
MIN_SELECT = 6

# 字号 / 序号圈大小。size 存进 Shape 里，每条标注各自独立，删掉别的也不影响。
TEXT_SIZE = 15          # 文字默认字号（像素）
NUM_SIZE = 28           # 序号圆圈默认直径（像素）
SIZE_MIN, SIZE_MAX = 8, 220
TEXT_MIN_W = 24.0       # 文字框最窄宽度，再窄就只剩一个字
LAST_TEXT_SIZE = TEXT_SIZE
LAST_NUM_SIZE = NUM_SIZE


def log(msg):
    """日志钩子。宿主想接管就替换它（bibitu.py 换成了写文件）。"""
    pass


# ---------------------------------------------------------------- 标注数据
def dist_point_seg(pt: QPointF, a: QPointF, b: QPointF) -> float:
    """点到线段的距离。命中检测用。"""
    ax, ay = a.x(), a.y()
    dx, dy = b.x() - ax, b.y() - ay
    if dx == 0 and dy == 0:
        return math.hypot(pt.x() - ax, pt.y() - ay)
    t = ((pt.x() - ax) * dx + (pt.y() - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(pt.x() - (ax + t * dx), pt.y() - (ay + t * dy))


class Shape:
    """一条标注。坐标是宿主控件的逻辑坐标。"""

    __slots__ = ("kind", "color", "width", "rect", "p1", "p2", "points",
                 "text", "pos", "size", "num", "maxw")

    def __init__(self, kind, color, width=STROKE_WIDTH):
        self.kind = kind
        self.color = QColor(color)
        self.width = width
        self.rect = QRectF()
        self.p1 = QPointF()
        self.p2 = QPointF()
        self.points = []
        self.text = ""
        self.pos = QPointF()
        self.size = 0        # 文字字号 / 序号直径；0 = 用当时的默认值
        self.num = 0         # 序号值，只有 kind == "number" 有意义
        self.maxw = 0.0      # 文字框宽度；0 = 不换行（单行排到底）

    # ---- 编辑用：字体、包围盒、命中、平移
    def font(self) -> QFont:
        f = QFont("Microsoft YaHei")
        # size 优先；老快照里没有 size（0）就退回到按线宽推算
        f.setPixelSize(int(self.size) if self.size else max(14, int(self.width * 6)))
        return f

    def font_size(self) -> int:
        return int(self.size) if self.size else max(14, int(self.width * 6))

    def text_rect(self) -> QRectF:
        """文字标注的绘制矩形。

        没有 maxw 时退化成单行（宽 = 文本自然宽），绘制走 drawText(pos, ...)，
        和以前逐像素一致；有 maxw 时按这个宽度自动换行，绘制走
        drawText(rect, TextWordWrap)。

        两种情况下 rect.top() 都等于基线减 ascent，所以拖角、命中、导出
        三处的包围盒是同一个东西。
        """
        fm = QFontMetricsF(self.font())
        top = self.pos.y() - fm.ascent()
        w = float(self.maxw or 0.0)
        if w > 4.0:
            body = self.text or " "
            need = fm.boundingRect(
                QRectF(0, 0, w, 100000.0),
                int(Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap),
                body,
            )
            return QRectF(self.pos.x(), top, w, max(need.height(), fm.height()))
        w = fm.horizontalAdvance(self.text or " ")
        return QRectF(self.pos.x(), top, w, fm.height())

    def bbox(self) -> QRectF:
        k = self.kind
        if k in ("rect", "ellipse", "mosaic"):
            return self.rect.normalized()
        if k == "arrow":
            return QRectF(self.p1, self.p2).normalized()
        if k == "pen":
            if not self.points:
                return QRectF()
            xs = [p.x() for p in self.points]
            ys = [p.y() for p in self.points]
            return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
        if k == "text":
            return self.text_rect()
        if k == "number":
            d = self.num_diameter()
            return QRectF(self.pos.x() - d / 2, self.pos.y() - d / 2, d, d)
        return QRectF()

    def num_diameter(self) -> float:
        return float(self.size) if self.size else float(NUM_SIZE)

    def hit(self, pt: QPointF, tol: float = 7.0) -> bool:
        k = self.kind
        if k in ("rect", "mosaic"):
            return self.rect.normalized().adjusted(-tol, -tol, tol, tol).contains(pt)
        if k == "ellipse":
            r = self.rect.normalized()
            rx, ry = r.width() / 2 + tol, r.height() / 2 + tol
            if rx <= 0 or ry <= 0:
                return False
            c = r.center()
            return ((pt.x() - c.x()) / rx) ** 2 + ((pt.y() - c.y()) / ry) ** 2 <= 1.0
        if k == "arrow":
            return dist_point_seg(pt, self.p1, self.p2) <= tol + self.width
        if k == "pen":
            if not self.points:
                return False
            if len(self.points) == 1:
                return dist_point_seg(pt, self.points[0], self.points[0]) <= tol + self.width
            for i in range(len(self.points) - 1):
                if dist_point_seg(pt, self.points[i], self.points[i + 1]) <= tol + self.width:
                    return True
            return False
        if k == "text":
            return self.bbox().adjusted(-tol, -tol, tol, tol).contains(pt)
        if k == "number":
            c = self.pos
            r = self.num_diameter() / 2 + tol
            return ((pt.x() - c.x()) ** 2 + (pt.y() - c.y()) ** 2) <= r * r
        return False

    def move_by(self, dx: float, dy: float):
        d = QPointF(dx, dy)
        if self.kind in ("rect", "ellipse", "mosaic"):
            self.rect = self.rect.translated(dx, dy)
        elif self.kind == "arrow":
            self.p1 += d
            self.p2 += d
        elif self.kind == "pen":
            self.points = [p + d for p in self.points]
        else:
            self.pos += d


def draw_shape(p: QPainter, s: Shape):
    pen = QPen(s.color, s.width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if s.kind == "rect":
        p.drawRect(s.rect)
    elif s.kind == "ellipse":
        p.drawEllipse(s.rect)
    elif s.kind == "mosaic":
        # 真正的像素化要读底图，在 _preview_mosaic / _paint_mosaic 里做，
        # 这里只画个虚线框
        dash = QPen(s.color, 1, Qt.DashLine)
        p.setPen(dash)
        p.drawRect(s.rect)
    elif s.kind == "arrow":
        p.drawLine(s.p1, s.p2)
        # 箭头两翼
        ang = math.atan2(s.p2.y() - s.p1.y(), s.p2.x() - s.p1.x())
        L = 12 + s.width * 3
        for da in (math.radians(25), math.radians(-25)):
            p.drawLine(
                s.p2,
                QPointF(s.p2.x() - L * math.cos(ang - da), s.p2.y() - L * math.sin(ang - da)),
            )
    elif s.kind == "pen":
        if len(s.points) >= 2:
            p.drawPolyline(QPolygonF(s.points))
        elif len(s.points) == 1:
            p.drawPoint(s.points[0])
    elif s.kind == "text":
        p.setFont(s.font())
        body = s.text
        if s.maxw and s.maxw > 4.0:
            # 有框宽就按框换行。Qt 的 TextWordWrap 对中文按字断，对英文按词断，
            # 正好是我们要的行为。
            r = s.text_rect()
            flags = int(Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap)
            p.setPen(QPen(QColor(0, 0, 0, 90), 2))
            p.drawText(r, flags, body)
            p.setPen(QPen(s.color))
            p.drawText(r, flags, body)
        else:
            # 描边让文字在浅背景上也看得清
            p.setPen(QPen(QColor(0, 0, 0, 90), 2))
            p.drawText(s.pos, body)
            p.setPen(QPen(s.color))
            p.drawText(s.pos, body)
    elif s.kind == "number":
        draw_number(p, s)


def _contrast_text(c: QColor) -> QColor:
    """数字在圆底上要看得清：亮底配深字，暗底配白字。"""
    lum = (c.red() * 299 + c.green() * 587 + c.blue() * 114) / 1000
    return QColor("#1A1A22") if lum > 175 else QColor("#FFFFFF")


def draw_number(p: QPainter, s: Shape):
    """序号：白描边圆圈 + 色底 + 居中数字。

    外圈白边是关键 —— 不然画在深色或花背景上，圆圈边界就糊没了。
    """
    d = s.num_diameter()
    r = QRectF(s.pos.x() - d / 2, s.pos.y() - d / 2, d, d)

    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    # 1. 白外圈
    p.setBrush(QBrush(QColor(255, 255, 255, 235)))
    p.drawEllipse(r)
    # 2. 色底（往里收一圈，露出白边）
    ring = max(2.0, d * 0.11)
    p.setBrush(QBrush(s.color))
    p.drawEllipse(r.adjusted(ring, ring, -ring, -ring))

    # 3. 数字
    txt = str(s.num or 1)
    f = QFont("Microsoft YaHei")
    # 两位数要缩一点，否则挤出去
    f.setPixelSize(max(9, int(d * (0.56 if len(txt) < 2 else 0.46))))
    f.setBold(True)
    p.setFont(f)
    p.setPen(QPen(_contrast_text(s.color)))
    p.drawText(r, Qt.AlignCenter, txt)
    p.restore()


# ---------------------------------------------------------------- OCR
# Windows 10/11 自带 OCR 引擎，走 WinRT。不用装 Tesseract，不联网。
# 依赖 winsdk（pip install winsdk）；没装也不影响标注，只在按取字时提示。
_CJK = r"\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef"
_CJK_GAP = re.compile(rf"(?<=[{_CJK}])\s+(?=[{_CJK}])")


def clean_ocr_line(t: str) -> str:
    """收拾 Windows OCR 的输出。

    它对中文是一个字一个 word，拼出来是「第 二 行 中 文」，
    所以要把汉字之间的空格吃掉；汉字和英文/数字之间的空格保留。
    """
    s = t
    # 反复替换，因为「：截 图」这种相邻对第一次替换后会露出新的一对
    for _ in range(3):
        s2 = _CJK_GAP.sub("", s)
        if s2 == s:
            break
        s = s2
    # 千分位空格：1 280 -> 1280。只认后面正好三位，别把两个年份粘成 20262026
    s = re.sub(r"(?<=\d)\s(?=\d{3}(?!\d))", "", s)
    # 数字之间的中点/全角句点还原成小数点：1280．00 / 1 280 · 00
    s = re.sub(r"(?<=\d)\s*[．。·•‧・]\s*(?=\d)", ".", s)
    # 字母数字之间孤零零一个「一」多半是连字符被认成汉字：A 一 8891 -> A-8891
    s = re.sub(r"(?<=[A-Za-z0-9])\s*[一‐‑–—]\s*(?=[A-Za-z0-9])", "-", s)
    return s.strip()


def ocr_image(img: QImage):
    """识别一张图。

    返回 (整段文本, 词表)，词表是 [(QRectF, 文字), ...]，坐标是**图像像素**，
    调用方自己换算到屏幕坐标。中文在这里是一个字一个词，所以天然能按字划选。
    """
    try:
        from winsdk.windows.media.ocr import OcrEngine
        from winsdk.windows.graphics.imaging import BitmapDecoder
        from winsdk.windows.storage import StorageFile, FileAccessMode
    except ImportError as e:
        raise RuntimeError(T(
            "OCR components are missing. Install with:\n"
            "    pip install winsdk"
        )) from e

    eng = OcrEngine.try_create_from_user_profile_languages()
    if eng is None:
        raise RuntimeError(T("No OCR language pack available. "
                             "Add one in Windows Settings > Language"))

    # 放大 2 倍再识别。Windows OCR 对界面小字（9~12px）基本认不出来 ——
    # 实测 1x 得到「wwwjyctv.com」缺个点，2x 才得到「www.jyctv.com」。
    # 整屏实测只多 0.07 秒，代价可以忽略。上限 4200 防止 4K 全屏撑爆。
    scale = 2.0
    long_side = max(img.width(), img.height())
    if long_side * scale > 4200:
        scale = max(1.0, 4200.0 / long_side)
    if scale > 1.0:
        img = img.scaled(int(img.width() * scale), int(img.height() * scale),
                         Qt.IgnoreAspectRatio, Qt.SmoothTransformation)

    # WinRT 只能从文件或流读，落一个临时文件最省事
    fd, tmp = tempfile.mkstemp(suffix=".png", prefix="bibitu_ocr_")
    os.close(fd)
    try:
        if not img.save(tmp, "PNG"):
            raise RuntimeError(T("Failed to write the temporary file"))
        log(f"OCR 输入 {img.width()}x{img.height()} | {eng.recognizer_language.language_tag}")

        async def _run():
            f = await StorageFile.get_file_from_path_async(tmp)
            stream = await f.open_async(FileAccessMode.READ)
            dec = await BitmapDecoder.create_async(stream)
            bmp = await dec.get_software_bitmap_async()
            return await eng.recognize_async(bmp)

        res = asyncio.run(_run())
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    words = []
    for ln in res.lines:
        for w in ln.words:
            r = w.bounding_rect
            # 识别用的是放大后的图，坐标要缩回原图尺度
            words.append((QRectF(r.x / scale, r.y / scale,
                                 r.width / scale, r.height / scale), w.text))

    # 全选文本也用词表拼，保证「全选」和「划选全部」结果完全一致。
    text = join_ocr_words(words)
    return text, words


def group_ocr_rows(items):
    """按视觉上的行分组，行内从左到右、行间从上到下。

    [[(rect, text), ...], ...]。不能只按 y 排序 —— 同一行的字基线会差几个
    像素，排出来会错行。所以先按垂直中心贪心归行，行内再按 x 排。

    划选要「从起点字到终点字之间的全选」，这依赖阅读顺序，所以词表本身
    也按这个顺序排，选中的就是一段连续下标。
    """
    if not items:
        return []
    rows = []
    items = sorted(items, key=lambda i: (i[0].center().y(), i[0].x()))
    # 容差用中位字高，不能用单个词自己的高度：标点（. 、·）的框又扁又小，
    # 拿它自己的高度去比，会把「1280.00」拆成两行
    hs = sorted(r.height() for r, _ in items)
    med_h = hs[len(hs) // 2] if hs else 12.0
    tol = max(4.0, med_h * 0.6)

    for r, t in items:
        cy = r.center().y()
        for row in rows:
            if abs(cy - row["cy"]) < tol:
                row["items"].append((r, t))
                row["cy"] = sum(i[0].center().y() for i in row["items"]) / len(row["items"])
                break
        else:
            rows.append({"cy": cy, "items": [(r, t)]})

    rows.sort(key=lambda x: x["cy"])
    for row in rows:
        row["items"].sort(key=lambda i: i[0].x())
    return [row["items"] for row in rows]


def join_ocr_words(items):
    """把一堆散词重新拼成多行文本，按视觉上的行和左右顺序。"""
    out = []
    for row in group_ocr_rows(items):
        line = ""
        prev = None
        for r, t in row:
            if prev is not None:
                pr, pt = prev
                gap = r.left() - pr.right()
                # 两个数字块贴得近 = 本来就是一个数被 OCR 切开了（123 拆成 1 / 23），
                # 直接接上；否则补空格，中文之间的空格后面 clean_ocr_line 会收掉
                tight = (gap < max(3.0, r.height() * 0.45)
                         and pt[-1:].isdigit() and t[:1].isdigit())
                if not tight:
                    line += " "
            line += t
            prev = (r, t)
        out.append(clean_ocr_line(line))
    return "\n".join(x for x in out if x)


# ---------------------------------------------------------------- 图标
def make_icon(kind, color="#E6E6EE", size=20):
    """画矢量图标。用字符当图标会因字体不同而大小不一，所以自己画。"""
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)

    col = QColor(color)
    pen = QPen(col, 1.7)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if kind == "rect":
        p.drawRoundedRect(QRectF(3.2, 5.2, 13.6, 9.6), 1.8, 1.8)

    elif kind == "ellipse":
        p.drawEllipse(QRectF(3.2, 5.2, 13.6, 9.6))

    elif kind == "arrow":
        p.drawLine(QPointF(4.8, 15.2), QPointF(15.2, 4.8))
        p.drawLine(QPointF(15.2, 4.8), QPointF(9.4, 5.6))
        p.drawLine(QPointF(15.2, 4.8), QPointF(14.4, 10.6))

    elif kind == "pen":
        path = QPainterPath(QPointF(3.4, 12.4))
        path.cubicTo(QPointF(5.6, 5.0), QPointF(8.0, 15.6), QPointF(10.4, 9.6))
        path.cubicTo(QPointF(12.4, 4.6), QPointF(14.2, 13.4), QPointF(16.6, 7.4))
        p.setPen(QPen(col, 2.0))
        p.drawPath(path)

    elif kind == "mosaic":
        # 实心方块再用 Clear 切出格线，比画一堆小方块更像马赛克
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(col))
        p.drawRoundedRect(QRectF(4.0, 4.0, 12.0, 12.0), 1.6, 1.6)
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.setPen(QPen(QColor(0, 0, 0), 1.0))
        for t in (8.0, 12.0):
            p.drawLine(QPointF(t, 4.0), QPointF(t, 16.0))
            p.drawLine(QPointF(4.0, t), QPointF(16.0, t))
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)

    elif kind == "swatch":
        # 当前颜色：实心圆 + 一圈深灰描边，白块在深色条上也能看出边界
        p.setPen(QPen(QColor("#7A7A8A"), 1.3))
        p.setBrush(QBrush(col))
        p.drawEllipse(QRectF(4.6, 4.6, 10.8, 10.8))

    elif kind == "text":
        p.drawLine(QPointF(4.8, 5.4), QPointF(15.2, 5.4))
        p.drawLine(QPointF(10.0, 5.4), QPointF(10.0, 15.2))

    elif kind == "number":
        # 圆里一个 1：竖线 + 左下小撇
        p.drawEllipse(QRectF(3.6, 3.6, 12.8, 12.8))
        p.drawLine(QPointF(10.0, 7.2), QPointF(10.0, 13.0))
        p.drawLine(QPointF(8.2, 8.8), QPointF(10.0, 7.2))

    elif kind == "undo":
        # 回转箭头：开口朝右下，箭头尖压在弧的左下端点
        p.drawArc(QRectF(4.8, 5.4, 10.8, 10.8), 330 * 16, 215 * 16)
        p.drawLine(QPointF(4.9, 11.8), QPointF(2.5, 8.4))
        p.drawLine(QPointF(4.9, 11.8), QPointF(8.5, 9.2))

    elif kind == "stroke":
        # 笔触：三条从细到粗的横线，一眼看出是「粗细」
        for i, w in enumerate((1.2, 2.4, 4.2)):
            p.setPen(QPen(col, w, Qt.SolidLine, Qt.RoundCap))
            y = 5.6 + i * 4.6
            p.drawLine(QPointF(4.2, y), QPointF(15.8, y))

    elif kind == "ocr":
        # 取字：方框 + 三条横线
        p.drawRoundedRect(QRectF(3.4, 4.4, 13.2, 11.2), 1.6, 1.6)
        p.drawLine(QPointF(6.4, 8.0), QPointF(13.6, 8.0))
        p.drawLine(QPointF(6.4, 10.6), QPointF(13.6, 10.6))
        p.drawLine(QPointF(6.4, 13.0), QPointF(10.6, 13.0))

    elif kind == "pin":
        # 图钉：帽 + 梯形身体 + 针
        p.drawRoundedRect(QRectF(6.2, 3.2, 7.6, 3.0), 1.4, 1.4)
        p.drawPolyline(QPolygonF([
            QPointF(6.8, 6.8), QPointF(13.2, 6.8),
            QPointF(11.2, 11.2), QPointF(8.8, 11.2), QPointF(6.8, 6.8),
        ]))
        p.drawLine(QPointF(10.0, 11.2), QPointF(10.0, 16.6))

    elif kind == "save":
        # 软盘
        p.drawRoundedRect(QRectF(3.6, 3.6, 12.8, 12.8), 1.6, 1.6)
        p.drawRect(QRectF(7.0, 3.6, 6.0, 4.6))
        p.drawRect(QRectF(6.0, 11.0, 8.0, 5.4))

    elif kind == "close":
        p.drawLine(QPointF(5.4, 5.4), QPointF(14.6, 14.6))
        p.drawLine(QPointF(14.6, 5.4), QPointF(5.4, 14.6))

    elif kind == "check":
        p.setPen(QPen(col, 2.1))
        p.drawPolyline(QPolygonF([QPointF(4.6, 10.4), QPointF(8.4, 14.2),
                                  QPointF(15.6, 6.0)]))

    elif kind == "select":
        # 鼠标指针：一个尖角 + 一段尾巴，标准的「选择」符号
        p.setPen(QPen(col, 1.5))
        p.drawPolyline(QPolygonF([
            QPointF(5.2, 3.6), QPointF(5.2, 15.8), QPointF(8.6, 12.4),
            QPointF(10.9, 16.6), QPointF(12.7, 15.7), QPointF(10.4, 11.6),
            QPointF(14.8, 11.2), QPointF(5.2, 3.6),
        ]))

    elif kind == "trash":
        # 垃圾桶：盖子 + 桶身 + 两道竖线
        p.drawLine(QPointF(4.4, 6.4), QPointF(15.6, 6.4))
        p.drawPolyline(QPolygonF([
            QPointF(8.0, 6.4), QPointF(8.0, 4.4), QPointF(12.0, 4.4),
            QPointF(12.0, 6.4),
        ]))
        p.drawPolyline(QPolygonF([
            QPointF(5.8, 6.4), QPointF(6.8, 16.2), QPointF(13.2, 16.2),
            QPointF(14.2, 6.4),
        ]))
        p.drawLine(QPointF(8.9, 9.2), QPointF(9.1, 13.6))
        p.drawLine(QPointF(11.1, 9.2), QPointF(10.9, 13.6))

    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------- 浮动工具条
class _TrashBtn(QPushButton):
    """工具条上的删除键：无外框、红色纯图标，hover 提亮。

    没有选中标注时置灰（深红）—— 一直是亮红色会让用户以为随时能点。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setIconSize(QSize(20, 20))
        self.setFixedSize(32, 30)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(T("Delete the selected annotation (Delete)"))
        self.setStyleSheet("QPushButton{background:transparent;border:none;}"
                           "QPushButton:hover{background:transparent;}")
        self._refresh()

    def _refresh(self):
        if not self.isEnabled():
            c = "#5C3B42"
        elif self.underMouse():
            c = "#FF7078"
        else:
            c = "#C9535A"
        self.setIcon(make_icon("trash", c))

    def enterEvent(self, e):
        self._refresh()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._refresh()
        super().leaveEvent(e)


class ToolBar(QWidget):
    sig_tool = Signal(str)
    sig_undo = Signal()
    sig_copy = Signal()
    sig_save = Signal()
    sig_esc = Signal()
    sig_swatch = Signal()
    sig_stroke = Signal()
    sig_ocr = Signal()
    sig_pin = Signal()
    sig_delete = Signal()

    # 顺序照微信：形状在前，工具在后，中间隔开
    TOOLS = [
        ("select", "Select: click an annotation to drag / recolor / resize / delete it"),
        ("rect", "Rectangle"),
        ("ellipse", "Ellipse"),
        ("arrow", "Arrow"),
        ("pen", "Pen"),
        ("mosaic", "Mosaic"),
        ("text", "Text"),
        ("number", "Number: click to drop 1, 2, 3… automatically"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        if parent is None:
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.current = None
        self.color_index = LAST_COLOR_INDEX
        self._btns = {}

        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 5, 7, 5)
        lay.setSpacing(1)

        # 颜色按钮在最左，和微信一致
        self._btn_color = QPushButton(self)
        self._btn_color.setIcon(make_icon("swatch", COLORS[self.color_index].name()))
        self._btn_color.setIconSize(QSize(20, 20))
        self._btn_color.setFixedSize(32, 30)
        self._btn_color.setToolTip(
            T("Color: {name}").format(name=T(COLOR_NAMES[self.color_index])))
        self._btn_color.setCursor(Qt.PointingHandCursor)
        self._btn_color.setFocusPolicy(Qt.NoFocus)
        self._btn_color.clicked.connect(self.sig_swatch.emit)
        lay.addWidget(self._btn_color)

        # 笔触：线宽 / 字号 / 颜色三合一。颜色单独保留一个快捷按钮，
        # 因为改色是最高频的动作，不该每次都多开一层面板。
        self._btn_stroke = QPushButton(self)
        self._btn_stroke.setIcon(make_icon("stroke"))
        self._btn_stroke.setIconSize(QSize(20, 20))
        self._btn_stroke.setFixedSize(30, 30)
        self._btn_stroke.setToolTip(T("Stroke: width / text size / color"))
        self._btn_stroke.setCursor(Qt.PointingHandCursor)
        self._btn_stroke.setFocusPolicy(Qt.NoFocus)
        self._btn_stroke.clicked.connect(self.sig_stroke.emit)
        lay.addWidget(self._btn_stroke)

        self._sep(lay)

        for key, tip in self.TOOLS:
            b = self._mk_btn(key, T(tip), checkable=True)
            b.clicked.connect(lambda _=False, k=key: self._pick(k))
            lay.addWidget(b)
            self._btns[key] = b

        self._sep(lay)

        b = self._mk_btn("undo", T("Undo (Ctrl+Z)"))
        b.clicked.connect(self.sig_undo.emit)
        lay.addWidget(b)

        self._btn_del = _TrashBtn(self)
        self._btn_del.setEnabled(False)
        self._btn_del.clicked.connect(self.sig_delete.emit)
        lay.addWidget(self._btn_del)

        b = self._mk_btn("ocr", T("Grab text: OCR the selection (Ctrl+T)"))
        b.clicked.connect(self.sig_ocr.emit)
        lay.addWidget(b)

        b = self._mk_btn("pin", T("Pin on screen (Ctrl+D)"))
        b.clicked.connect(self.sig_pin.emit)
        lay.addWidget(b)

        # 动作组：另存 / 取消 / 完成。默认排在工具条右端 —— 截图遮罩就是
        # 要它跟着选区走。图片查看器会调 take_actions() 把这整块摘出去，
        # 单独钉在顶栏最右边（工具条在左、动作在右，中间留空）。
        self._actions = QWidget(self)
        self._actions.setObjectName("barActions")
        al = QHBoxLayout(self._actions)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(1)
        lay.addWidget(self._actions)
        # 这条竖线是「工具｜动作」的分界，动作组搬走时得跟着一起走，
        # 不然留在工具条尾巴上像根没来由的刺。
        self._sep(al)

        b = self._mk_btn("save", T("Save as (Ctrl+S)"))
        b.clicked.connect(self.sig_save.emit)
        al.addWidget(b)

        b = self._mk_btn("close", T("Cancel (Esc)"))
        b.clicked.connect(self.sig_esc.emit)
        al.addWidget(b)
        # 看图窗会把这颗藏掉（那儿的「取消」指关窗口，窗口自己有右上角 X），
        # 截图遮罩还要它，所以只留个引用给宿主，不在这儿判断
        self.btn_close = b

        # 完成永远是蓝底，和微信一致
        ok = QPushButton(self._actions)
        ok.setObjectName("ok")
        ok.setIcon(make_icon("check", "#FFFFFF"))
        ok.setIconSize(QSize(20, 20))
        ok.setFixedSize(40, 30)
        ok.setToolTip(T("Copy and close (Enter)"))
        ok.setCursor(Qt.PointingHandCursor)
        ok.setFocusPolicy(Qt.NoFocus)
        ok.clicked.connect(self.sig_copy.emit)
        al.addWidget(ok)
        self.ok_btn = ok

        self.setStyleSheet("""
            ToolBar { background: #23232B; border-radius: 10px; }
            QPushButton {
                background: transparent; border: none; border-radius: 5px;
            }
            QPushButton:hover { background: #34343F; }
            QPushButton:checked { background: #4C6FFF; }
            QPushButton#ok { background: #4C6FFF; }
            QPushButton#ok:hover { background: #5B79FF; }
        """)
        # 动作组会被宿主搬出 ToolBar；父控件一换，上面那份样式表就不再管它了，
        # 不补一份会变成系统默认的白底按钮。这里只写按钮，不写底色 ——
        # 到了顶栏要透出顶栏自己的深色。
        self._actions.setStyleSheet("""
            QWidget#barActions { background: transparent; }
            QPushButton {
                background: transparent; border: none; border-radius: 5px;
            }
            QPushButton:hover { background: #34343F; }
            QPushButton#ok { background: #4C6FFF; }
            QPushButton#ok:hover { background: #5B79FF; }
        """)
        self.adjustSize()

    def take_actions(self) -> QWidget:
        """把右侧三个动作键（另存 / 取消 / 完成）整块摘出来交给宿主。

        查看器用它把动作钉到窗口最右边，工具条留在左边；截图遮罩不调它，
        默认就跟着工具条浮在选区下方。
        """
        lay = self.layout()
        if lay is not None:
            lay.removeWidget(self._actions)
        self._actions.setParent(None)
        self.adjustSize()
        return self._actions

    def _sep(self, lay):
        f = QFrame(self)
        f.setFixedSize(1, 18)
        f.setStyleSheet("background: #3C3C48;")
        lay.addSpacing(6)
        lay.addWidget(f)
        lay.addSpacing(6)

    def _mk_btn(self, icon_kind, tip, checkable=False):
        b = QPushButton(self)
        b.setIcon(make_icon(icon_kind))
        b.setIconSize(QSize(20, 20))
        b.setFixedSize(32, 30)
        b.setToolTip(tip)
        b.setCheckable(checkable)
        b.setCursor(Qt.PointingHandCursor)
        b.setFocusPolicy(Qt.NoFocus)   # 不抢键盘焦点，Enter/Esc 要留给宿主
        return b

    def _pick(self, key):
        if self.current == key:
            self.current = None
        else:
            self.current = key
        for k, b in self._btns.items():
            b.setChecked(k == self.current)
        self.sig_tool.emit(self.current or "")

    def set_color_index(self, i):
        self.color_index = i
        self._btn_color.setIcon(make_icon("swatch", COLORS[i].name()))
        self._btn_color.setToolTip(
            T("Color: {name}").format(name=T(COLOR_NAMES[i])))

    def set_del_enabled(self, on: bool):
        """有没有选中标注。工具条上那个垃圾桶跟着亮/灭。"""
        if self._btn_del.isEnabled() == on:
            return
        self._btn_del.setEnabled(on)
        self._btn_del._refresh()

    def color_btn_rect(self) -> QRect:
        """颜色按钮在父控件（宿主）坐标系里的矩形，用来定位色板。"""
        return self._btn_color.geometry().translated(self.pos())

    def reset(self):
        self.current = None
        for b in self._btns.values():
            b.setChecked(False)

    def set_docked(self, on=True):
        """嵌进宿主顶栏时改成「融入背景」的样子：没有圆角深色底板。

        浮动模式（截图遮罩）需要那块 10px 圆角的底，不然悬在图上像贴纸；
        钉在顶栏时它自己就是一条栏，再叠一个圆角框反而难看。
        """
        self._docked = bool(on)
        if not on:
            return
        self.setStyleSheet("""
            ToolBar { background: transparent; }
            QPushButton {
                background: transparent; border: none; border-radius: 5px;
            }
            QPushButton:hover { background: #34343F; }
            QPushButton:checked { background: #4C6FFF; }
            QPushButton#ok { background: #4C6FFF; }
            QPushButton#ok:hover { background: #5B79FF; }
        """)


class ColorPopup(QWidget):
    """色板。

    做成宿主的子控件，而不是独立的 Qt 弹窗 —— 独立弹窗会抢焦点，
    而且和宿主、工具条之间的层叠顺序不好控。子控件最省事。
    """

    sig_pick = Signal(int)

    CELL = 22
    GAP = 8
    PAD = 9

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_StyledBackground, True)

        n = len(COLORS)
        self.setFixedSize(
            n * self.CELL + (n - 1) * self.GAP + self.PAD * 2,
            self.CELL + self.PAD * 2,
        )

        self._btns = []
        for i, c in enumerate(COLORS):
            b = QPushButton(self)
            b.setCheckable(True)
            b.setFixedSize(self.CELL, self.CELL)
            b.move(self.PAD + i * (self.CELL + self.GAP), self.PAD)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)   # 不抢焦点，Enter/Esc 留给宿主
            b.setToolTip(T(COLOR_NAMES[i]))
            # 选中框要跟色块本身拉开对比：白块配蓝框，其余配白框，
            # 否则蓝块套蓝框、白块套白框，等于没标选中
            lum = (c.red() * 299 + c.green() * 587 + c.blue() * 114) / 1000
            hot = "#4C6FFF" if lum > 200 else "#FFFFFF"
            b.setStyleSheet(
                f"QPushButton{{background:{c.name()};"
                f"border:2px solid transparent;border-radius:6px;}}"
                f"QPushButton:hover{{border:2px solid {hot};}}"
                f"QPushButton:checked{{border:2px solid {hot};}}"
            )
            b.clicked.connect(lambda _=False, idx=i: self.sig_pick.emit(idx))
            self._btns.append(b)

        self.setStyleSheet(
            "ColorPopup{background:#23232B;border-radius:10px;"
            "border:1px solid #42424F;}"
        )
        self.hide()

    def set_current(self, i):
        for k, b in enumerate(self._btns):
            b.setChecked(k == i)

    def mousePressEvent(self, e):
        e.accept()     # 别让点击漏到宿主上，否则会毁掉当前选区


class StrokePanel(QWidget):
    """笔触面板：线宽 + 字号 + 颜色，三样放在一处。

    为什么不塞进工具条：那条已经 16 个按钮了，再加两根滑杆必然挤爆；
    而且滑杆要显示「现在是多少」，浮在图上比挤在条里看得清。

    作用对象分两种，和滚轮改粗细是同一套手感：
        有选中标注  → 改这一条
        没有选中    → 改下次新建的默认值
    """

    sig_width = Signal(int)
    sig_size = Signal(int)
    sig_color = Signal(int)

    W = 248
    SIZE_SLIDER_MAX = 96      # 滑杆只管到 96，再大用滚轮；日常够用又不至于难拖准

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedWidth(self.W)

        from PySide6.QtWidgets import QVBoxLayout
        lay = QVBoxLayout(self)
        lay.setContentsMargins(13, 11, 13, 11)
        lay.setSpacing(7)

        # 传的是 key 不是标题：标题要跟着语言变，逻辑分支不能跟着变
        self.lab_w, self.sld_w = self._slider_row(lay, "width", WIDTH_MIN, WIDTH_MAX)
        self.lab_s, self.sld_s = self._slider_row(lay, "size", SIZE_MIN, self.SIZE_SLIDER_MAX)

        # 颜色：一小排方块。只有 6 种，没必要再做「最近用过」——
        # 全摆出来比猜用户最近点了哪个更有用。
        crow = QHBoxLayout()
        crow.setSpacing(7)
        crow.setContentsMargins(0, 4, 0, 0)
        self._swatches = []
        for i, c in enumerate(COLORS):
            b = QPushButton(self)
            b.setCheckable(True)
            b.setFixedSize(20, 20)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(T(COLOR_NAMES[i]))
            lum = (c.red() * 299 + c.green() * 587 + c.blue() * 114) / 1000
            hot = "#4C6FFF" if lum > 200 else "#FFFFFF"
            b.setStyleSheet(
                f"QPushButton{{background:{c.name()};"
                f"border:2px solid transparent;border-radius:5px;}}"
                f"QPushButton:hover{{border:2px solid {hot};}}"
                f"QPushButton:checked{{border:2px solid {hot};}}"
            )
            b.clicked.connect(lambda _=False, idx=i: self.sig_color.emit(idx))
            crow.addWidget(b)
            self._swatches.append(b)
        crow.addStretch(1)
        lay.addLayout(crow)

        self.setStyleSheet("""
            StrokePanel { background:#23232B; border-radius:10px;
                          border:1px solid #42424F; }
            QLabel { color:#B9BCCB; font-family:'Microsoft YaHei'; font-size:12px;
                     background:transparent; }
            QSlider::groove:horizontal { height:4px; background:#3C3C48;
                                         border-radius:2px; }
            QSlider::sub-page:horizontal { background:#4C6FFF; border-radius:2px; }
            QSlider::handle:horizontal { width:12px; height:12px; margin:-5px 0;
                                         border-radius:6px; background:#E6E6EE; }
            QSlider::handle:horizontal:hover { background:#FFFFFF; }
            QSlider::groove:horizontal:disabled { background:#2E2E38; }
            QSlider::sub-page:horizontal:disabled { background:#3C3C48; }
            QSlider::handle:horizontal:disabled { background:#5A5A66; }
        """)
        self.hide()

    @staticmethod
    def _title(key) -> str:
        """滑杆标题。只有显示走翻译，key 永远是 width / size。"""
        return T("Width") if key == "width" else T("Text size")

    def _slider_row(self, lay, key, lo, hi):
        lab = QLabel(self)
        sld = QSlider(Qt.Horizontal, self)
        sld.setRange(lo, hi)
        sld.setFocusPolicy(Qt.NoFocus)
        sld.setCursor(Qt.PointingHandCursor)
        sld.setToolTip(T("{title} (drag to adjust, or use the wheel on a selection)").format(
            title=self._title(key)))
        sld.valueChanged.connect(
            lambda v, k=key: self._emit(k, v)
        )
        lay.addWidget(lab)
        lay.addWidget(sld)
        return lab, sld

    def _emit(self, key, v):
        self._refresh_label(key, v)
        if key == "width":
            self.sig_width.emit(int(v))
        else:
            self.sig_size.emit(int(v))

    def _refresh_label(self, key, v):
        lab = self.lab_w if key == "width" else self.lab_s
        unit = "px" if key == "width" else T("pt")
        lab.setText(f"{self._title(key)}　{int(v)} {unit}")

    def set_state(self, color_index, width, size, has_width, has_size):
        """宿主每次打开面板前调它，把「现在是什么样」摆出来。

        has_width / has_size：当前选中的标注吃不吃这一项。文字没有线宽、
        矩形没有字号，不适用的那根滑杆就置灰 —— 比藏起来更好，位置不会跳。
        """
        for w in (self.sld_w, self.sld_s):
            w.blockSignals(True)
        self.sld_w.setValue(max(WIDTH_MIN, min(WIDTH_MAX, int(width))))
        self.sld_s.setValue(max(SIZE_MIN, min(self.SIZE_SLIDER_MAX, int(size))))
        for w in (self.sld_w, self.sld_s):
            w.blockSignals(False)

        self.sld_w.setEnabled(bool(has_width))
        self.sld_s.setEnabled(bool(has_size))
        # 标签跟着一起变暗：滑杆灰了但标题还亮着，看着像「能点但点不动」
        self.lab_w.setStyleSheet("color:%s;" % ("#C8CBD8" if has_width else "#5C5C68"))
        self.lab_s.setStyleSheet("color:%s;" % ("#C8CBD8" if has_size else "#5C5C68"))
        self._refresh_label("width", self.sld_w.value())
        self._refresh_label("size", self.sld_s.value())

        for i, b in enumerate(self._swatches):
            b.setChecked(i == color_index)

    def set_color_index(self, i):
        for k, b in enumerate(self._swatches):
            b.setChecked(k == i)

    def mousePressEvent(self, e):
        e.accept()     # 别让点击漏到宿主上，否则会毁掉当前选区


class OcrBox(QWidget):
    """取字状态条。

    只报「复制了多少字」和怎么继续操作，不做大浮层 —— 取字是边看原图边划，
    一块面板压在画面上正好挡住要选的字。识别结果正文在剪贴板里，够用了。

    点一下这条 = 复制全部识别结果（划选之后想回到「整段」不用再按 Ctrl+A）。
    """

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.NoFocus)      # 外层不抢焦点，Enter/Esc 留给宿主
        self.clickable = False               # 没有可复制的正文时点它不该有反应

        lay = QHBoxLayout(self)
        lay.setContentsMargins(13, 0, 13, 0)
        lay.setSpacing(0)
        self._lay = lay
        self._actions = []                   # 插件挂上来的按钮

        self.lab = QLabel(self)
        self.lab.setStyleSheet(
            "QLabel{color:#E6E6F0;background:transparent;"
            "font-family:'Microsoft YaHei';font-size:12px;}"
        )
        lay.addWidget(self.lab)

        self.setStyleSheet(
            "OcrBox{background:#23232B;border-radius:8px;border:1px solid #4C6FFF;}"
        )
        self.hide()

    def add_action(self, label, cb):
        """在状态条右边挂一个小按钮（插件用，见 plugins.py）。

        按钮是这条状态条的子控件，所以点它不会触发「点条复制全文」——
        子控件先吃掉 press，父控件的 mousePressEvent 不会跑。
        """
        b = QPushButton(label, self)
        b.setCursor(Qt.PointingHandCursor)
        b.setFocusPolicy(Qt.NoFocus)
        b.setToolTip(label)
        b.setStyleSheet(
            "QPushButton{background:#3A3A48;color:#E6E6F0;border:none;"
            "border-radius:5px;padding:3px 9px;margin-left:8px;"
            "font-family:'Microsoft YaHei';font-size:11px;}"
            "QPushButton:hover{background:#4C6FFF;color:#FFFFFF;}"
        )
        b.clicked.connect(lambda _=False: cb())
        self._lay.addWidget(b)
        self._actions.append(b)
        self.resize(self.sizeHint())
        return b

    def clear_actions(self):
        for b in self._actions:
            self._lay.removeWidget(b)
            b.deleteLater()
        self._actions = []

    def set_tip(self, text):
        self.lab.setText(text)
        self.resize(self.sizeHint())

    def set_clickable(self, on: bool):
        self.clickable = bool(on)
        self.setCursor(Qt.PointingHandCursor if on else Qt.ArrowCursor)
        self.setToolTip(T("Click to copy all recognized text") if on else "")

    def sizeHint(self) -> QSize:
        extra = sum(b.sizeHint().width() + 8 for b in self._actions)
        return QSize(self.lab.sizeHint().width() + 30 + extra, 34)

    def mousePressEvent(self, e):
        super().mousePressEvent(e)
        e.accept()      # 点框里不要穿透到宿主
        if e.button() == Qt.LeftButton and self.clickable:
            self.clicked.emit()


# ---------------------------------------------------------------- 编辑器
class AnnoEditor(QWidget):
    """图片标注编辑器。宿主继承它，只负责底图和可编辑区域。

    子类通常只需要：
        set_photo(pixmap, region)      换图
        paint_*                        想把底图铺成什么样（覆盖 paintEvent）
        after_copy / after_save        动作做完之后干什么
    """

    # 标注 / 取字相关的事件都已在此处理完，返回 True 表示宿主不用再管
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self.pixmap = QPixmap()      # 底图（物理像素）
        self.selection = QRect()     # 可编辑区域，宿主坐标
        self.state = "idle"          # idle / editing / drawing
        self.shapes = []
        self.cur = None              # 正在画的 Shape
        self.tool = ""
        self.anchor = QPoint()
        self.sel_shape = None        # 选中的标注下标
        self.drag_shape = False      # 正在拖动标注
        self.shape_handle = -1       # 选中标注的控制点
        self.last_pos = QPoint()
        self.history = []            # 撤销栈：shapes 快照
        self.handle = None           # 文字输入框
        self.save_dir = ""           # 另存对话框的起始目录，宿主可以改
        # 另存 / 自动存档的主名模板（见 naming.py）。宿主按设置灌进来，
        # 这里是「没接设置时」的默认值，保证单独用 editor 也能存出合理名字。
        self.filename_template = naming.DEFAULT_TEMPLATE
        self.shot_title = ""          # 截图时前台窗口的标题，供模板 {title} 用
        # 显示缩放。只影响「画出来多大」和「鼠标坐标怎么换算」，
        # 不动任何数据（标注坐标、selection、马赛克采样一律按图片逻辑像素存）。
        # 截图和图片查看器都是 1.0；贴图钉屏才真正用它。
        self.zoom = 1.0

        # 选区那圈蓝框。截图窗口要它（告诉用户截的是哪块），
        # 看图窗口不要 —— 整张图就是选区，画个框只是碍眼。
        self.show_selection_frame = True

        # 底图左上角在控件坐标系里的位置。None = 贴着 selection 左上角
        # （图片查看器 / 钉屏：pixmap 就是选区那张图）。
        # 截图遮罩里 pixmap 是整个屏幕，宿主必须设成 QPoint(0, 0)。
        self.pixmap_origin = None

        # 取字层：识别出的词（宿主坐标，已按阅读顺序排好）+ 当前选中区间
        self.ocr_words = []          # [(QRectF, text), ...] 阅读顺序
        self.ocr_lines = []          # [[词下标, ...], ...] 每个视觉行一组
        self.ocr_sel = None          # (i0, i1) 闭区间；None = 没选
        self.ocr_drag = False
        self.ocr_anchor_idx = 0
        self.ocr_text = ""           # 最近一次识别的全文（点状态条 = 复制它）

        self.bar = ToolBar(self)
        # 工具条默认浮在选区下方（截图遮罩要的行为）。图库/图片查看器会调
        # host_bar() 把它摘下来钉到窗口顶栏 —— 看图时工具条不该挡图。
        self._bar_hosted = False
        self.bar.sig_tool.connect(self._on_tool)
        self.bar.sig_undo.connect(self.undo)
        self.bar.sig_copy.connect(self.on_bar_copy)
        self.bar.sig_save.connect(self.on_bar_save)
        self.bar.sig_esc.connect(self.on_bar_cancel)
        self.bar.sig_swatch.connect(self._toggle_colors)
        self.bar.sig_stroke.connect(self._toggle_stroke)
        self.bar.sig_ocr.connect(self.do_ocr)
        self.bar.sig_pin.connect(self.on_bar_pin)
        self.bar.sig_delete.connect(self.delete_selected)
        self.bar.hide()

        self.color_popup = ColorPopup(self)
        self.color_popup.sig_pick.connect(self._pick_color)

        self.stroke_popup = StrokePanel(self)
        self.stroke_popup.sig_width.connect(self._set_stroke_width)
        self.stroke_popup.sig_size.connect(self._set_stroke_size)
        self.stroke_popup.sig_color.connect(self._pick_color)

        self.ocr_box = OcrBox(self)
        self.ocr_box.clicked.connect(self._ocr_copy_all)
        self.ocr_box.hide()
        self._bound_actions = []     # 已经挂到状态条上的插件动作，避免重复加按钮
        try:
            plugins.set_notifier(self._plugin_notify)
        except Exception:
            pass

    # ---------- 宿主接口
    def set_photo(self, pixmap: QPixmap, region: QRect = None):
        """换底图。region 省略 = 整张图都归编辑。"""
        self.pixmap = pixmap
        if region is None:
            d = pixmap.devicePixelRatio() or 1.0
            region = QRect(0, 0, int(pixmap.width() / d), int(pixmap.height() / d))
        self.selection = QRect(region)
        if not self.selection.isNull():
            self.state = "editing"
        self._place_bar()
        self.update()

    def after_copy(self, img: QImage):
        """复制到剪贴板之后。默认什么都不做。"""

    def after_save(self, path: str, img: QImage):
        """另存成功之后。默认什么都不做。"""

    def after_cancel(self):
        """点取消 / 按 Esc 之后。默认什么都不做。"""

    def after_save_cancel(self):
        """另存对话框点了「取消」。

        默认跟 after_cancel 一样（截图窗口里取消保存就是退出这次截图），
        但看图窗口得分开 —— 取消保存要是把整个窗口关掉，用户会骂人。
        """
        self.after_cancel()

    def after_pin(self, img: QImage):
        """点「钉住」之后。默认什么都不做 —— 不支持钉屏的宿主就是没反应。"""

    # ---------- 坐标换算
    def _dpr(self) -> float:
        return self.pixmap.devicePixelRatio() or 1.0

    def _phys(self, r: QRect) -> QRect:
        d = self._dpr()
        return QRect(int(r.x() * d), int(r.y() * d),
                     int(r.width() * d), int(r.height() * d))

    def _src_rect(self, r: QRectF) -> QRect:
        """逻辑矩形 -> 底图里的像素矩形，**绝对坐标**，可直接喂 pixmap.copy。

        底图有两种摆法，所以起点不能写死：
          - 图片查看器 / 钉屏：pixmap 就是选区那张图，左上角贴着 selection
            左上角（pixmap_origin = None）。
          - 截图遮罩：pixmap 是整屏，选区只是其中一块，左上角在 (0,0)
            （Overlay 里显式设 pixmap_origin = QPoint(0,0)）。

        重构时这里一度按「相对选区」算，导致截图模式下取字/导出/mosaic 预览
        都去屏幕左上角取图 —— 取字框和导出内容全错位。
        """
        d = self._dpr()
        o = self.pixmap_origin
        if o is None:
            o = self.selection.topLeft()
        return QRect(int(round((r.x() - o.x()) * d)),
                     int(round((r.y() - o.y()) * d)),
                     int(round(r.width() * d)),
                     int(round(r.height() * d)))

    def _rel_rect(self, r: QRectF, base: QRectF) -> QRect:
        """r 相对于 base 左上角（逻辑坐标）的像素矩形。

        用来在**已经裁剪过**的底图上再取一小块（马赛克采样），
        这种图没有 pixmap_origin 的概念。
        """
        d = self._dpr()
        return QRect(int(round((r.x() - base.x()) * d)),
                     int(round((r.y() - base.y()) * d)),
                     int(round(r.width() * d)),
                     int(round(r.height() * d)))

    def _to_img(self, pos) -> QPoint:
        """控件坐标 -> 图片逻辑坐标。zoom=1 时原样返回，行为零变化。"""
        z = self.zoom or 1.0
        if z == 1.0:
            return pos
        return QPoint(int(round(pos.x() / z)), int(round(pos.y() / z)))

    def _to_widget(self, pos) -> QPoint:
        """图片逻辑坐标 -> 控件坐标。摆子控件（工具条、输入框）时用。"""
        z = self.zoom or 1.0
        if z == 1.0:
            return QPoint(pos)
        return QPoint(int(round(pos.x() * z)), int(round(pos.y() * z)))

    # ---------- 绘制
    def paintEvent(self, e):
        """默认画法：深底 + 底图铺满可编辑区 + 标注 + 蓝框。

        宿主想画别的（比如截图窗口的黑幕），自己重写 paintEvent，
        再调 paint_annotations() 就行。
        """
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(24, 24, 30))
        if self.pixmap.isNull() or self.selection.isNull():
            return
        z = self.zoom or 1.0
        if z != 1.0:
            # 缩小显示必须开平滑，否则字边全是锯齿；放大也一并受益
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.scale(z, z)
        p.drawPixmap(self.selection, self.pixmap)
        self.paint_annotations(p)
        if not self.show_selection_frame:
            return
        # 线宽除 z：放大时边框不该跟着变粗
        p.setPen(QPen(QColor("#4C6FFF"), 1.5 / z))
        p.setBrush(Qt.NoBrush)
        p.drawRect(self.selection.adjusted(0, 0, -1, -1))

    def paint_annotations(self, p: QPainter):
        """所有标注 + 选中虚框 + 取字高亮。宿主画完底图之后调它。"""
        for s in self.shapes:
            if s.kind == "mosaic":
                self._preview_mosaic(p, s)
            else:
                draw_shape(p, s)
        if self.cur is not None:
            if self.cur.kind == "mosaic":
                self._preview_mosaic(p, self.cur)
            else:
                draw_shape(p, self.cur)

        if self.sel_shape is not None and 0 <= self.sel_shape < len(self.shapes):
            self._paint_shape_sel(p, self.shapes[self.sel_shape])

        if self.ocr_words:
            self._paint_ocr_words(p)

        # 垃圾桶只在选中标注时可点（paint 里同步，省得每个 sel_shape 赋值处都补一行）
        self.bar.set_del_enabled(self.sel_shape is not None)

    def _shape_handle_rects(self, s):
        """选中标注的控制点：矩形类四个角，箭头两个端点，文字四个角（只改宽度）。"""
        h = HANDLE_SIZE // 2
        pts = []
        if s.kind in ("rect", "ellipse", "mosaic"):
            r = s.rect.normalized()
            pts = [(r.left(), r.top()), (r.right(), r.top()),
                   (r.left(), r.bottom()), (r.right(), r.bottom())]
        elif s.kind == "arrow":
            pts = [(s.p1.x(), s.p1.y()), (s.p2.x(), s.p2.y())]
        elif s.kind == "text":
            r = s.text_rect()
            pts = [(r.left(), r.top()), (r.right(), r.top()),
                   (r.left(), r.bottom()), (r.right(), r.bottom())]
        return [QRect(int(x) - h, int(y) - h, HANDLE_SIZE, HANDLE_SIZE) for x, y in pts]

    def _paint_shape_sel(self, p, s):
        r = s.bbox()
        if r.width() < 1 and r.height() < 1:
            return
        p.setPen(QPen(QColor("#4C6FFF"), 1.2, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawRect(r.adjusted(-3, -3, 3, 3))
        self._paint_style_badge(p, s)
        for hr in self._shape_handle_rects(s):
            p.setPen(QPen(QColor("#4C6FFF"), 1.5))
            p.setBrush(QBrush(QColor("#FFFFFF")))
            p.drawRect(hr)

    def _paint_style_badge(self, p, s):
        """选中标注时在旁边标一句「现在多粗 / 多大」。

        以前字号和线宽只能靠滚轮盲调，屏幕上没有任何地方告诉你当前是多少，
        用户根本不知道有这个能力。把这行数字摆在选中框边上，能力才算露出来。

        尺寸要除以 zoom：这里的 painter 已经 scale 过了，不除的话图一放大
        徽标就跟着变成巨无霸。
        """
        txt = (f"{T('Text size')} {s.font_size()}" if s.kind in ("text", "number")
               else f"{T('Width')} {s.width}")
        z = self.zoom or 1.0
        f = QFont("Microsoft YaHei")
        f.setPixelSize(max(8, int(round(12 / z))))
        fm = QFontMetricsF(f)
        pad = 6 / z
        w = fm.horizontalAdvance(txt) + pad * 2
        h = fm.height() + 2 / z
        r = s.bbox()
        x = r.right() + 6 / z
        y = r.top() - h - 3 / z
        if y < 1:                       # 顶到边了就跟框同一个上沿
            y = r.top()
        if x + w > self.width() / z:    # 右边出界就往左收
            x = max(0.0, r.right() - w)

        box = QRectF(x, y, w, h)
        p.save()
        p.setFont(f)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(35, 35, 43, 235))
        p.drawRoundedRect(box, 4 / z, 4 / z)
        p.setPen(QColor("#CFD3E6"))
        p.drawText(box, int(Qt.AlignCenter), txt)
        p.restore()

    # ---------- 取字层绘制
    def _ocr_bands(self):
        """把选中的词按行合成连续色带。

        一行只画一条，从这一行第一个选中词的左边到最后一个词的右边 —— 字与字
        之间的空隙也一起盖住，才像文字被选中。一个词一个方块画出来太碎，
        看着像马赛克，不像文字选区。
        """
        if self.ocr_sel is None:
            return []
        i0, i1 = self.ocr_sel
        bands = []
        for idxs in self.ocr_lines:
            hit = [i for i in idxs if i0 <= i <= i1]
            if not hit:
                continue
            rs = [self.ocr_words[i][0] for i in hit]
            left = min(r.left() for r in rs) - 1.0
            right = max(r.right() for r in rs) + 1.0
            top = min(r.top() for r in rs) - 1.0
            bot = max(r.bottom() for r in rs) + 1.0
            bands.append(QRectF(left, top, right - left, bot - top))
        return bands

    def _paint_ocr_words(self, p):
        """取字层。

        只有选中的字盖一层淡蓝，没选中的一个字都不画 —— 微信的「提取文字」
        就是这样。给每个认出来的词描虚线框，只会把原图糊成一堆格子，
        反而看不清底下到底写的什么。
        """
        bands = self._ocr_bands()
        if not bands:
            return
        p.save()
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(76, 111, 255, 112))
        for br in bands:
            p.drawRect(br)
        p.restore()

    def _ocr_row_bands(self):
        """每一行的垂直包围盒 [(top, bottom), ...]，下标和 ocr_lines 对齐。"""
        bands = []
        for idxs in self.ocr_lines:
            rs = [self.ocr_words[i][0] for i in idxs]
            if not rs:
                bands.append((0.0, 0.0))
                continue
            bands.append((min(r.top() for r in rs), max(r.bottom() for r in rs)))
        return bands

    def _ocr_index_at(self, pos):
        """鼠标位置对应的词下标 —— 当文本插入点用。

        分两步：**先定行，再定列**。
        之前是「到所有词框的距离里挑最小」，纵向给 3 倍权重 —— 那只是在
        赌行距够大；行挨得密一点、或者鼠标走在两行之间，就会突然跳到隔壁
        行去，手感是「选中的字跟我拖的地方错开了」。
        现在行先定死，行内再怎么左右移动都不会跨行。
        """
        if not self.ocr_words or not self.ocr_lines:
            return None
        pt = QPointF(pos)

        bands = self._ocr_row_bands()
        # 1) 鼠标落在哪一行：先看 y 是否落在行带里（多行重叠时取横向更近的那行）
        inside = [j for j, (t, b) in enumerate(bands) if t - 1.0 <= pt.y() <= b + 1.0]
        if inside:
            def x_gap(j):
                rs = [self.ocr_words[i][0] for i in self.ocr_lines[j]]
                return min(self._h_gap(pt.x(), r) for r in rs)
            k = min(inside, key=x_gap)
        else:
            # 2) 不在任何行里（行间空隙、上下空白）：取垂直最近的一行，
            #    但离得太远就当没命中 —— 免得点到图片空白处还去选一段远处的字
            k = min(range(len(bands)),
                    key=lambda j: min(abs(pt.y() - bands[j][0]), abs(pt.y() - bands[j][1])))
            t, b = bands[k]
            h = max(1.0, b - t)
            if min(abs(pt.y() - t), abs(pt.y() - b)) > h * 1.6:
                return None

        # 3) 行内按 x 找最近的词
        best, bd = self.ocr_lines[k][0], None
        for i in self.ocr_lines[k]:
            r = self.ocr_words[i][0]
            if r.left() <= pt.x() <= r.right():
                return i
            d = min(abs(pt.x() - r.left()), abs(pt.x() - r.right()))
            if bd is None or d < bd:
                bd, best = d, i
        return best

    @staticmethod
    def _h_gap(x, r):
        """鼠标 x 到词框的横向距离，在框内是 0。"""
        if r.left() <= x <= r.right():
            return 0.0
        return min(abs(x - r.left()), abs(x - r.right()))

    def _ocr_sel_items(self):
        """当前选中的词，按阅读顺序。"""
        if self.ocr_sel is None:
            return []
        i0, i1 = self.ocr_sel
        return [self.ocr_words[i] for i in range(i0, i1 + 1)
                if 0 <= i < len(self.ocr_words)]

    def _clear_ocr_layer(self):
        self.ocr_words = []
        self.ocr_lines = []
        self.ocr_sel = None
        self.ocr_drag = False
        self.ocr_text = ""
        plugins.set_current_text("")
        self._close_ocr_box()
        self.setCursor(Qt.ArrowCursor if not self.tool else Qt.CrossCursor)
        self.update()

    # ---------- 命中
    def _hit_shape(self, pos):
        """返回点中的标注下标，后画的优先（叠在上面）。"""
        pt = QPointF(pos)
        for i in range(len(self.shapes) - 1, -1, -1):
            if self.shapes[i].hit(pt):
                return i
        return None

    def _shape_handle_at(self, pos):
        if self.sel_shape is None or not (0 <= self.sel_shape < len(self.shapes)):
            return -1
        for i, r in enumerate(self._shape_handle_rects(self.shapes[self.sel_shape])):
            if r.adjusted(-3, -3, 3, 3).contains(pos):
                return i
        return -1

    # ---------- 鼠标（宿主可以直接用，也可以先用 super() 再补自己的逻辑）
    def anno_press(self, pos) -> bool:
        """标注 / 取字相关的按下。返回 True = 吃掉了。"""
        if self.state != "editing":
            return False
        pos = self._to_img(pos)
        # 文字输入框开着时点别处 = 结束输入。输入框是子控件，
        # 点在它上面事件不会走到这里，所以不必判断坐标。
        if getattr(self, "le", None) is not None:
            self._commit_text()
            return True
        # 色板 / 笔触面板开着时，点任何地方只关面板，不动机选区和标注
        if not self.color_popup.isHidden() or not self.stroke_popup.isHidden():
            self.color_popup.hide()
            self.stroke_popup.hide()
            return True
        # 选中标注的控制点
        h = self._shape_handle_at(pos)
        if h >= 0:
            self.shape_handle = h
            self.anchor = pos
            self.drag_moved = False
            self._push_history()
            return True
        # 取字层开着：在图上拖就是划字，优先于画新标注
        if self.ocr_words:
            i = self._ocr_index_at(pos)
            if i is None:
                # 点在离文字很远的地方：当作点空白，把选区放掉，
                # 不要拿一个远处最近的字来锚定（会莫名其妙选上一段）
                self.ocr_sel = None
                self.update()
                return True
            self.ocr_drag = True
            self.ocr_anchor_idx = i
            self.ocr_sel = (i, i)
            self.setCursor(Qt.IBeamCursor)
            self.setFocus()
            self.update()
            return True
        # 拿着工具就落笔（"select" 是选择模式，不落笔，直接往下走命中判断）
        if self.tool and self.tool != "select":
            self._begin_shape(pos)
            return True
        # 没选工具时，看是不是点在已有标注上
        idx = self._hit_shape(pos)
        if idx is not None:
            self.sel_shape = idx
            self.drag_shape = True
            self.anchor = pos
            self.last_pos = pos
            self.drag_moved = False
            self._push_history()
            self.update()
            return True
        return False

    def anno_move(self, pos) -> bool:
        """标注拖动 / 拉伸 / 画形状 / 划字。返回 True = 吃掉了。"""
        pos = self._to_img(pos)
        if self.ocr_drag:
            i = self._ocr_index_at(pos)
            if i is not None:
                a = self.ocr_anchor_idx
                # 区间选择：起点到终点之间的字全选上。鼠标走斜线也照样跨行连续，
                # 和文本编辑器里拖选一个手感 —— 不是「框住谁算谁」。
                self.ocr_sel = (a, i) if a <= i else (i, a)
                self.update()
            return True

        if self.state == "drawing" and self.cur is not None:
            if self.cur.kind in ("rect", "ellipse", "mosaic"):
                self.cur.rect = QRectF(QPointF(self.anchor), QPointF(pos)).normalized()
            elif self.cur.kind == "arrow":
                self.cur.p2 = QPointF(pos)
            elif self.cur.kind == "pen":
                self.cur.points.append(QPointF(pos))
            self.update()
            return True

        if self.shape_handle >= 0 and self.sel_shape is not None:
            self._resize_shape(pos)
            self.drag_moved = True
            self.update()
            return True

        if self.drag_shape and self.sel_shape is not None:
            d = pos - self.last_pos
            if not d.isNull():
                self.shapes[self.sel_shape].move_by(d.x(), d.y())
                self.last_pos = pos
                self.drag_moved = True
                self.update()
            return True
        return False

    def anno_release(self, pos) -> bool:
        """松开鼠标。返回 True = 吃掉了。"""
        pos = self._to_img(pos)
        if self.ocr_drag:
            self.ocr_drag = False
            self._ocr_copy_sel()
            self.setCursor(Qt.IBeamCursor)
            self.update()
            return True

        if self.state == "drawing" and self.cur is not None:
            ok = True
            if self.cur.kind in ("rect", "ellipse", "mosaic"):
                ok = self.cur.rect.width() > 2 and self.cur.rect.height() > 2
            elif self.cur.kind == "arrow":
                ok = (abs(self.cur.p2.x() - self.cur.p1.x()) +
                      abs(self.cur.p2.y() - self.cur.p1.y())) > 6
            elif self.cur.kind == "pen":
                ok = len(self.cur.points) > 1
            if ok:
                self._push_history()
                self.shapes.append(self.cur)
                self.sel_shape = len(self.shapes) - 1
            self.cur = None
            self.state = "editing"
            self._place_bar()
            self.update()
            return True

        if self.shape_handle >= 0:
            self.shape_handle = -1
            if not getattr(self, "drag_moved", False):
                self._pop_history()      # 没真的拉动，撤掉这条空记录
            self.update()
            return True

        if self.drag_shape:
            self.drag_shape = False
            if not getattr(self, "drag_moved", False):
                self._pop_history()
            self.update()
            return True
        return False

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        pos = e.position().toPoint()
        if self.anno_press(pos):
            return
        self.anno_empty_press(pos)

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        if self.anno_move(pos):
            return
        self.update_cursor(self._to_img(pos))

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        if self.anno_release(e.position().toPoint()):
            return
        self.update_cursor(self._to_img(e.position().toPoint()))

    def mouseDoubleClickEvent(self, e):
        """双击文字标注就地改字；取字层里双击取整个词。"""
        if e.button() != Qt.LeftButton or self.state != "editing":
            return
        if getattr(self, "le", None):
            return
        pos = self._to_img(e.position().toPoint())
        if self.ocr_words:
            i = self._ocr_index_at(pos)
            if i is not None:
                self.ocr_sel = (i, i)
                self._ocr_copy_sel()
                self.update()
            return

        # 双击前那一下 press 可能已经误画了一个极小形状（手抖几像素就会），
        # 而且它盖在最上层会挡住真正的命中对象，所以先回滚再判断命中
        n = getattr(self, "_press_len", None)
        if n is not None and len(self.shapes) > n:
            del self.shapes[n:]
            nh = getattr(self, "_press_hist", None)
            if nh is not None:
                del self.history[nh:]

        idx = self._hit_shape(pos)
        if idx is None:
            self.update()
            return
        self.sel_shape = idx
        if self.shapes[idx].kind == "text":
            self._ask_text(pos, edit_index=idx)
        self.update()

    def anno_empty_press(self, pos):
        """点在空白处（没落笔、没命中标注）。默认 = 取消选中。"""
        self.sel_shape = None
        self.update()

    def update_cursor(self, pos):
        """鼠标形状。宿主有额外热区就重写它。"""
        if self.state != "editing":
            self.setCursor(Qt.CrossCursor)
            return
        if self._shape_handle_at(pos) >= 0:
            self.setCursor(Qt.SizeFDiagCursor)
        elif self.selection.contains(pos):
            if self.ocr_words:
                self.setCursor(Qt.IBeamCursor)      # 提示这里能当文本选
            else:
                self.setCursor(Qt.ArrowCursor if self.tool else Qt.SizeAllCursor)
        else:
            self.setCursor(Qt.CrossCursor)

    def wheelEvent(self, e):
        """选中标注后：文字/序号滚轮改大小，线状标注滚轮改线宽。"""
        if self.state != "editing":
            return
        if self.sel_shape is None or not (0 <= self.sel_shape < len(self.shapes)):
            return
        s = self.shapes[self.sel_shape]
        d = e.angleDelta().y()
        if not d:
            return
        if s.kind in ("text", "number"):
            self._bump_size(s, 1 if d > 0 else -1)
            e.accept()
        elif s.kind in ("rect", "ellipse", "mosaic", "arrow", "pen"):
            self._bump_width(s, 1 if d > 0 else -1)
            e.accept()

    def _bump_width(self, s, direction):
        """direction > 0 变粗，< 0 变细。"""
        global LAST_WIDTH
        cur = s.width or STROKE_WIDTH
        new = max(WIDTH_MIN, min(WIDTH_MAX, cur + direction))
        if new == cur:
            return
        now = time.time()
        if now - getattr(self, "_width_t", 0) > 0.8:
            self._push_history()
        self._width_t = now
        s.width = new
        LAST_WIDTH = new        # 下一个新标注沿用这个粗细
        self.update()

    def _bump_size(self, s, direction):
        """direction > 0 放大，< 0 缩小。"""
        global LAST_TEXT_SIZE, LAST_NUM_SIZE
        cur = s.size or (NUM_SIZE if s.kind == "number" else TEXT_SIZE)
        step = max(1, int(round(cur * 0.12)))
        new = max(SIZE_MIN, min(SIZE_MAX, int(cur + step * direction)))
        if new == cur:
            return
        # 同一串滚轮只压一条撤销记录，否则滚十下就把 60 步的栈吃光了
        now = time.time()
        if now - getattr(self, "_size_t", 0) > 0.8:
            self._push_history()
        self._size_t = now
        s.size = new
        # 记住手感：下一个新标注默认就用这个大小
        if s.kind == "text":
            LAST_TEXT_SIZE = new
        else:
            LAST_NUM_SIZE = new
        self.update()

    # ---------- 标注缩放
    def _resize_shape(self, pos):
        """拖矩形类标注的角点、或箭头的端点。"""
        if self.sel_shape is None or not (0 <= self.sel_shape < len(self.shapes)):
            return
        s = self.shapes[self.sel_shape]
        if s.kind in ("rect", "ellipse", "mosaic"):
            r = s.rect.normalized()
            i = self.shape_handle
            x1, y1, x2, y2 = r.left(), r.top(), r.right(), r.bottom()
            if i == 0:      # 左上
                x1, y1 = pos.x(), pos.y()
            elif i == 1:    # 右上
                x2, y1 = pos.x(), pos.y()
            elif i == 2:    # 左下
                x1, y2 = pos.x(), pos.y()
            elif i == 3:    # 右下
                x2, y2 = pos.x(), pos.y()
            s.rect = QRectF(QPointF(x1, y1), QPointF(x2, y2)).normalized()
        elif s.kind == "arrow":
            if self.shape_handle == 0:
                s.p1 = QPointF(pos)
            else:
                s.p2 = QPointF(pos)
        elif s.kind == "text":
            # 文字只认左右。上下拖没有意义 —— 高度由字号和换行自然撑开，
            # 硬改会变成「框变高了但字没动」，看着像坏了。
            if not s.maxw:
                # 第一次拖角：把当前自然宽度固定成框宽，再从这个宽度开始改
                s.maxw = max(TEXT_MIN_W, s.text_rect().width())
            r = s.text_rect()
            if self.shape_handle in (0, 2):        # 拖左边：右边界钉住
                right = r.right()
                nx = min(float(pos.x()), right - TEXT_MIN_W)
                s.maxw = max(TEXT_MIN_W, right - nx)
                s.pos.setX(nx)
            else:                                  # 拖右边：左边界钉住
                s.maxw = max(TEXT_MIN_W, float(pos.x()) - r.left())

    # ---------- 工具
    def _on_tool(self, key):
        # 工具条按钮是 NoFocus，点它不会让输入框失焦，得手动收掉
        if getattr(self, "le", None) is not None:
            self._commit_text()
        if self.ocr_words:
            self._clear_ocr_layer()
        self.tool = key
        # 拿起工具就先把选中放掉，免得虚线框和画笔混在一起
        self.sel_shape = None
        self.setCursor(Qt.CrossCursor if key and key != "select" else Qt.ArrowCursor)
        self.update()

    def _begin_shape(self, pos):
        if self.tool in ("", "select"):
            return
        c = COLORS[self.bar.color_index]
        s = Shape(self.tool, c, LAST_WIDTH)
        s.p1 = QPointF(pos)
        if self.tool in ("rect", "ellipse", "mosaic"):
            s.rect = QRectF(QPointF(pos), QPointF(pos))
            self.anchor = pos
        elif self.tool == "arrow":
            s.p2 = QPointF(pos)
            self.anchor = pos
        elif self.tool == "pen":
            s.points = [QPointF(pos)]
        elif self.tool == "text":
            self._ask_text(pos)
            return
        elif self.tool == "number":
            # 序号是「点一下落一个」，不用拖，落下就完事
            half = LAST_NUM_SIZE / 2 + 1
            sel = self.selection
            x, y = pos.x(), pos.y()
            # 贴着边点的时候把圆心拉回来，别让圆圈一半露在选区外
            if sel.width() > LAST_NUM_SIZE + 4 and sel.height() > LAST_NUM_SIZE + 4:
                x = max(sel.left() + half, min(x, sel.right() - half))
                y = max(sel.top() + half, min(y, sel.bottom() - half))
            s.pos = QPointF(x, y)
            s.size = LAST_NUM_SIZE
            s.num = self._next_num()
            self._push_history()
            self.shapes.append(s)
            self.sel_shape = len(self.shapes) - 1
            self.update()
            return
        self.cur = s
        self.state = "drawing"
        self.update()

    def _next_num(self):
        """下一个序号 = 现有最大号 + 1。

        不维护自增计数器是有意的：撤销、删除之后从现存标注重算，
        号码自然接得上，不会出现「删了 3，下一个变 5」。
        """
        n = 1
        for s in self.shapes:
            if s.kind == "number" and s.num >= n:
                n = s.num + 1
        return n

    # ---------- 文字输入
    def _ask_text(self, pos, edit_index=None):
        # 上一个输入框如果还开着（先双击改字、又点了文字工具），
        # 直接覆盖 self.le 会让旧框变成孤儿控件挂在屏幕上、永远关不掉
        if getattr(self, "le", None) is not None:
            self._commit_text()

        self._text_edit_idx = edit_index
        self._text_edit_pos = QPoint(pos)
        self.le = QLineEdit(self)
        self.le.setStyleSheet(
            "QLineEdit{background:rgba(30,30,38,200);color:#fff;"
            "border:1px solid #4C6FFF;border-radius:4px;padding:3px 6px;}"
        )
        if edit_index is not None and 0 <= edit_index < len(self.shapes):
            s = self.shapes[edit_index]
            self.le.setText(s.text)
            r = s.bbox()
            z = self.zoom or 1.0
            at = self._to_widget(QPoint(int(r.left()), int(r.top())))
            self.le.move(at.x() - 5, at.y() - 4)
            self.le.resize(max(190, int(r.width() * z) + 24), 30)
        else:
            self.le.move(self._to_widget(pos))
            self.le.resize(190, 30)
        # 输入框字号跟目标字号走，但夹在 11~24 之间 —— 太大框会撑破屏幕
        if edit_index is not None and 0 <= edit_index < len(self.shapes):
            fs = self.shapes[edit_index].font_size()
        else:
            fs = LAST_TEXT_SIZE
        ef = QFont("Microsoft YaHei")
        ef.setPixelSize(max(11, min(24, int(fs))))
        self.le.setFont(ef)
        self.le.show()
        self.le.setFocus()
        self.le.selectAll()
        self.le.returnPressed.connect(self._commit_text)
        self.le.editingFinished.connect(self._commit_text)
        self.le.installEventFilter(self)

    def eventFilter(self, obj, ev):
        # 输入框有焦点时键盘事件不会到编辑器，Esc 得在这里拦
        if ev.type() == QEvent.KeyPress:
            le = getattr(self, "le", None)
            if le is not None and obj is le and ev.key() == Qt.Key_Escape:
                self._cancel_text()
                return True
        return super().eventFilter(obj, ev)

    def _cancel_text(self):
        """丢弃这次输入，不留标注也不留框。"""
        le = getattr(self, "le", None)
        if le is None:
            return False
        le.blockSignals(True)
        le.hide()
        le.deleteLater()
        self.le = None
        self._text_edit_idx = None
        self.setFocus()
        self.update()
        return True

    def _commit_text(self):
        if getattr(self, "le", None) is None:
            return
        t = self.le.text().strip()
        # 先断信号：hide()/deleteLater() 会再触发一次 editingFinished，会递归进来
        self.le.blockSignals(True)
        self.le.hide()
        self.le.deleteLater()
        self.le = None
        idx = getattr(self, "_text_edit_idx", None)
        self._text_edit_idx = None
        pos = getattr(self, "_text_edit_pos", QPoint(0, 0))

        if idx is not None and 0 <= idx < len(self.shapes):
            # 改已有文字：改空等于删掉
            self._push_history()
            if t:
                self.shapes[idx].text = t
                self.sel_shape = idx
            else:
                self.shapes.pop(idx)
                self.sel_shape = None
        elif t:
            self._push_history()
            s = Shape("text", COLORS[self.bar.color_index], 3)
            s.size = LAST_TEXT_SIZE
            s.pos = QPointF(pos.x(), pos.y() + int(LAST_TEXT_SIZE * 1.15))
            s.text = t
            self.shapes.append(s)
            self.sel_shape = len(self.shapes) - 1
        self.setFocus()
        self.update()

    def delete_selected(self):
        if self.sel_shape is None or not (0 <= self.sel_shape < len(self.shapes)):
            return False
        self._push_history()
        self.shapes.pop(self.sel_shape)
        self.sel_shape = None
        self.update()
        return True

    # ---------- 撤销栈
    def _push_history(self):
        self.history.append([copy.deepcopy(s) for s in self.shapes])
        if len(self.history) > 60:
            self.history.pop(0)

    def _pop_history(self):
        if self.history:
            self.history.pop()

    def undo(self):
        self.sel_shape = None
        if self.history:
            self.shapes = self.history.pop()
        elif self.shapes:
            self.shapes.pop()
        self.update()

    # ---------- 查看 / 编辑两种模式
    def set_viewing(self, on):
        """查看模式下引擎不接事件，怎么点都不会画出东西，工具条也收起。

        钉屏一直用它（贴图默认只看，双击才进标注）；图片查看器打开就是
        编辑态，只有「复制完退出编辑」这类场景会切到查看模式。
        """
        self.viewing = bool(on)
        if self.viewing:
            if getattr(self, "le", None) is not None:
                self._cancel_text()
            self.tool = ""
            self.sel_shape = None
            self.bar.reset()
            self.bar.hide()
            self.color_popup.hide()
            self._clear_ocr_layer()
            self.state = "viewing"       # anno_* 见到非 editing 会直接返回 False
            self.setCursor(Qt.OpenHandCursor)
        else:
            self.state = "editing"
            # hosted 模式（工具条钉在宿主顶栏）下 _place_bar 直接返回，
            # 显隐得自己管，否则「编辑」按下去工具条还是不见
            self.bar.show()
            self._place_bar()
            self.setCursor(Qt.CrossCursor)
            self.setFocus()
        self.update()

    # ---------- 工具条定位
    def host_bar(self, container, layout=None):
        """把工具条从画布上摘下来，嵌进宿主的顶栏。

        默认是「浮在选区下方」—— 那是截图遮罩要的：选区在哪儿工具条跟到哪儿。
        但看图的时候图是满窗口的，工具条飘来飘去会挡住内容，钉在顶栏才像
        用户已经会用的那套（Windows 照片查看器）。
        """
        self._bar_hosted = True
        self.bar.set_docked(True)
        self.bar.setParent(container)
        if layout is not None:
            layout.addWidget(self.bar)
        self.bar.show()
        # 色板必须盖在**整个窗口**上。留在画布上会被 QScrollArea 裁掉，
        # 画布一滚动位置还会漂。用 container 的窗口而不是 self.window()：
        # 调这个方法时画布可能还没被塞进滚动区，window() 会返回自己。
        win = container.window() if container is not None else None
        if win is not None and win is not self:
            for pop in (self.color_popup, self.stroke_popup):
                pop.setParent(win)
                # 换了父控件，Qt 不会自动重新套一遍样式表 —— 不 polish 一下
                # 面板会变成系统默认的白底，跟深色界面撞在一起。
                st = pop.style()
                st.unpolish(pop)
                st.polish(pop)
                pop.hide()
                pop.raise_()
        return self.bar

    def _place_bar(self):
        if self._bar_hosted:
            # 位置由宿主的布局管，这里插不了手；也不能 hide ——
            # selection 为空时（图库里刚打开、还没点任何地方）工具条要一直在
            return
        if self.selection.isNull():
            self.bar.hide()
            return
        self.bar.adjustSize()
        bw, bh = self.bar.width(), self.bar.height()
        z = self.zoom or 1.0
        sel = QRect(int(self.selection.x() * z), int(self.selection.y() * z),
                    int(self.selection.width() * z), int(self.selection.height() * z))
        x = sel.left()
        y = sel.bottom() + 10
        if y + bh > self.height():
            y = sel.top() - bh - 10
        if y < 0:
            y = sel.bottom() + 10
        x = max(4, min(x, self.width() - bw - 4))
        self.bar.move(x, y)
        self.bar.raise_()
        self.bar.show()
        if not self.color_popup.isHidden():
            self._show_colors()
        if not self.stroke_popup.isHidden():
            self._show_stroke()

    # ---------- 颜色
    def _toggle_colors(self):
        if not self.color_popup.isHidden():
            self.color_popup.hide()
        else:
            self._show_colors()

    def _show_colors(self):
        if self.bar.isHidden() and not self._bar_hosted:
            return
        pop = self.color_popup
        pop.set_current(self.bar.color_index)
        self._place_popup(pop, self.bar._btn_color)

    # ---------- 笔触
    def _toggle_stroke(self):
        if not self.stroke_popup.isHidden():
            self.stroke_popup.hide()
        else:
            self._show_stroke()

    def _stroke_target(self):
        """改谁：选中标注就改它，没选中就改「下次新建的默认值」。"""
        if self.sel_shape is not None and 0 <= self.sel_shape < len(self.shapes):
            return self.shapes[self.sel_shape]
        return None

    def _show_stroke(self):
        if self.bar.isHidden() and not self._bar_hosted:
            return
        pop = self.stroke_popup
        s = self._stroke_target()
        if s is None:
            pop.set_state(LAST_COLOR_INDEX, LAST_WIDTH, LAST_TEXT_SIZE, True, True)
        else:
            is_text = s.kind in ("text", "number")
            pop.set_state(self._color_index_of(s.color), s.width or LAST_WIDTH,
                          s.font_size(), not is_text, is_text)
        self._place_popup(pop, self.bar._btn_stroke)

    @staticmethod
    def _color_index_of(c: QColor) -> int:
        for i, col in enumerate(COLORS):
            if col.name() == c.name():
                return i
        return -1

    def _set_stroke_width(self, v):
        global LAST_WIDTH
        v = int(v)
        s = self._stroke_target()
        # 文字和序号不存在「线宽」这回事（序号那个圆是固定描边）。
        # 面板上滑杆已经置灰了，这里再拦一道，防止别处误发信号改坏数据。
        if s is not None and s.kind in ("text", "number"):
            return
        LAST_WIDTH = v                     # 记住手感，和滚轮改粗细一个规矩
        if s is None or s.width == v:      # 没选中 = 只改下次新建的默认值
            return
        # 拖滑杆会连着来几十次，用时间窗合成一条撤销记录
        now = time.time()
        if now - getattr(self, "_width_t", 0) > 0.8:
            self._push_history()
        self._width_t = now
        s.width = v
        self.update()

    def _set_stroke_size(self, v):
        global LAST_TEXT_SIZE, LAST_NUM_SIZE
        v = int(v)
        s = self._stroke_target()
        if s is None:
            LAST_TEXT_SIZE = v
            return
        # 矩形/箭头/画笔没有字号，同理拦一道
        if s.kind not in ("text", "number"):
            return
        if s.size == v:
            return
        now = time.time()
        if now - getattr(self, "_size_t", 0) > 0.8:
            self._push_history()
        self._size_t = now
        s.size = v
        if s.kind == "text":
            LAST_TEXT_SIZE = v
        else:
            LAST_NUM_SIZE = v
        self.update()

    def _place_popup(self, pop, btn):
        """把浮动面板摆在某个工具条按钮的正下方（放不下就翻到上方）。

        定位一律走**全局坐标再换回面板父控件**的坐标系：
        工具条可能在画布里浮动，也可能被宿主钉在窗口顶栏，两种都要对。
        """
        par = pop.parentWidget() or self
        gp = btn.mapToGlobal(QPoint(btn.width() // 2, 0))
        base = par.mapFromGlobal(gp)
        pw, ph = pop.width(), pop.height()
        x = base.x() - pw // 2
        y = base.y() + btn.height() + 6
        # 下面放不下就翻到按钮上方
        if y + ph > par.height() - 4:
            y = base.y() - ph - 6
        x = max(4, min(x, max(4, par.width() - pw - 4)))
        y = max(4, min(y, max(4, par.height() - ph - 4)))

        pop.move(x, y)
        pop.raise_()
        pop.show()

    def _pick_color(self, i):
        global LAST_COLOR_INDEX
        LAST_COLOR_INDEX = i
        self.bar.set_color_index(i)
        # 手上正选着一条标注，就把颜色也换掉 —— 这是最顺手的改色方式
        if self.sel_shape is not None and 0 <= self.sel_shape < len(self.shapes):
            self._push_history()
            self.shapes[self.sel_shape].color = QColor(COLORS[i])
            self.update()
        self.color_popup.hide()
        # 从笔触面板点的颜色：面板留着，把它的色块选中状态同步过来
        if not self.stroke_popup.isHidden():
            self.stroke_popup.set_color_index(i)
        else:
            self.setFocus()      # 焦点还给编辑器，Enter/Esc 还能用

    # ---------- OCR
    def do_ocr(self):
        """识别可编辑区域里的文字。取的是原图，不含标注。"""
        if self.state != "editing" or self.selection.isNull():
            return
        if getattr(self, "le", None) is not None:
            self._commit_text()

        # 上一次的词表先清掉：这次要是没认出来，不能留着旧的让人照着划
        self.ocr_words = []
        self.ocr_lines = []
        self.ocr_sel = None
        self.ocr_text = ""           # 全文也要清，否则状态条一点就复粘上次的字
        plugins.set_current_text("")

        sel = self.selection
        d = self._dpr()
        img = self.pixmap.copy(self._src_rect(QRectF(sel))).toImage()
        img.setDevicePixelRatio(1.0)
        if img.width() < 4 or img.height() < 4:
            return

        QApplication.setOverrideCursor(QCursor(Qt.WaitCursor))
        QApplication.instance().processEvents()
        try:
            text, words = ocr_image(img)
        except Exception as e:
            log(f"OCR 失败: {e}")
            QApplication.restoreOverrideCursor()
            self._show_ocr_error(str(e))
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()

        if not text.strip() or not words:
            self._show_ocr_error(T("No text recognized in this area.\n"
                                   "Try a larger selection, or avoid image backgrounds / noisy screens."))
            return

        # 词框是图像像素坐标，换回宿主坐标，才能跟着区域走。
        # 顺手按阅读顺序重排：划选选的是「一段连续下标」，顺序错了就会选串行。
        words = [(QRectF(sel.x() + r.x() / d, sel.y() + r.y() / d,
                         r.width() / d, r.height() / d), t)
                 for r, t in words]
        self.ocr_words = []
        self.ocr_lines = []
        for row in group_ocr_rows(words):
            idxs = []
            for item in row:
                idxs.append(len(self.ocr_words))
                self.ocr_words.append(item)
            if idxs:
                self.ocr_lines.append(idxs)
        self.ocr_sel = None      # 一进来不高亮，从干净状态开始划 —— 和微信一样

        QApplication.clipboard().setText(text)
        self.ocr_text = text         # 留着给「点状态条复制全文」
        plugins.set_current_text(text)
        n = len(text.replace("\n", ""))
        log(f"OCR 成功 {n} 字 / {len(words)} 词")
        self._show_ocr_bar(f"已复制全部 {n} 字 · 拖选词 · 点条复制全文 · Esc 退出")
        self.update()

    def _show_ocr_bar(self, tip, clickable=None):
        """把状态条摆在可编辑区域下方；下面放不下就翻到上方，左右别出屏。

        clickable 省略 = 有全文就点得动（错误提示那类没有全文，点了没反应）。
        """
        box = self.ocr_box
        self._bind_plugin_actions()
        box.set_tip(tip)
        box.set_clickable(bool(self.ocr_text.strip()) if clickable is None else clickable)
        z = self.zoom or 1.0
        sel = QRect(int(self.selection.x() * z), int(self.selection.y() * z),
                    int(self.selection.width() * z), int(self.selection.height() * z))
        bw, bh = box.width(), box.height()
        x = max(6, min(sel.left(), self.width() - bw - 6))
        y = sel.bottom() + 8
        if y + bh > self.height() - 6:
            y = sel.top() - bh - 8
        if y < 6:
            y = max(6, min(sel.bottom() + 8, self.height() - bh - 6))
        box.move(x, y)
        box.raise_()
        box.show()

    def _show_ocr_error(self, msg):
        self._show_ocr_bar(msg.replace("\n", " ") + T(" · Esc to close"), clickable=False)

    # ---------- 插件挂载（见 plugins.py）
    def _bind_plugin_actions(self):
        """把插件注册的文字动作挂到状态条上。

        每次显示状态条都对齐一次：插件可能在运行时才注册动作（比如先读到
        配置才发现可用），不能只在启动时挂一遍。
        """
        try:
            acts = plugins.text_actions()
        except Exception as e:
            log(f"读插件动作失败: {e}")
            return
        if acts == self._bound_actions:
            return
        self.ocr_box.clear_actions()
        for label, cb, _pid in acts:
            self.ocr_box.add_action(label, lambda _cb=cb: self._run_plugin_action(_cb))
        self._bound_actions = list(acts)

    def _run_plugin_action(self, cb):
        """跑插件回调。插件崩了不能把标注里正在做的事带走，所以异常全吃掉。"""
        try:
            cb()
        except Exception as e:
            log(f"插件动作出错: {e}")
            self._show_ocr_bar(f"插件出错：{e}", clickable=False)

    def _plugin_notify(self, text):
        """插件借宿主的提示条说一句话。状态条没开就只记日志。"""
        if self.ocr_box.isVisible():
            self._show_ocr_bar(str(text))
        else:
            log(f"[plugin] {text}")

    def _ocr_copy_all(self):
        """点状态条 = 把识别出的**全文**重新放进剪贴板。

        划选复制之后用户常常想「还是要整段」，以前得 Ctrl+A 再点一次；
        现在点条子就回去了，而且不动当前选区（想继续划还是原来那段）。
        """
        text = self.ocr_text
        if not text.strip():
            return
        QApplication.clipboard().setText(text)
        plugins.set_current_text(text)
        n = len(text.replace("\n", ""))
        self._show_ocr_bar(f"已复制全部 {n} 字 · 继续拖可改选 · Esc 退出")
        self.setFocus()      # 焦点还给编辑器，Esc / Ctrl+A 还能用
        log(f"OCR 点条复制全文 {n} 字")

    def _ocr_copy_sel(self):
        """划选结束：把选中的词按行拼起来进剪贴板。"""
        items = self._ocr_sel_items()
        txt = join_ocr_words(items) if items else ""
        if not txt.strip():
            return
        QApplication.clipboard().setText(txt)
        plugins.set_current_text(txt)
        n = len(txt.replace("\n", ""))
        self._show_ocr_bar(f"已复制 {n} 字 · 点条复制全文 · 继续拖可改选 · Esc 退出")
        self.setFocus()
        log(f"OCR 划选 {n} 字 / {len(items)} 词")

    def _close_ocr_box(self):
        if not self.ocr_box.isHidden():
            self.ocr_box.hide()
            self.setFocus()
            return True
        return False

    # ---------- 输出
    def render(self) -> QImage:
        """把可编辑区域 + 标注合成一张图。没有图或区域为空返回空 QImage。"""
        sel = self.selection
        if sel.isNull() or self.pixmap.isNull():
            return QImage()
        d = self._dpr()
        src = self._src_rect(QRectF(sel))
        img = self.pixmap.copy(src).toImage()
        if img.isNull():
            return QImage()
        img.setDevicePixelRatio(1.0)
        base = img.copy()            # 干净底图，马赛克只从这里取样
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.scale(d, d)
        p.translate(-sel.x(), -sel.y())
        for s in self.shapes:
            if s.kind == "mosaic":
                self._paint_mosaic(p, s, base, sel, d)
            else:
                draw_shape(p, s)
        p.end()
        return img

    def _paint_mosaic(self, p, s, base, sel, d):
        """把一块区域像素化。

        必须是「从原图缩小再放大」，不能从已经糊过的画布取像素 ——
        否则来回涂同一处，像素被反复平均，最后变成一坨纯色。
        """
        r = s.rect.normalized()
        if r.width() < 2 or r.height() < 2:
            return

        src = self._rel_rect(r, QRectF(sel)).intersected(base.rect())
        if src.width() < 2 or src.height() < 2:
            return

        block = max(6, int(8 * d))          # 马赛克块大小，跟随缩放
        small = base.copy(src).scaled(
            max(1, src.width() // block),
            max(1, src.height() // block),
            Qt.IgnoreAspectRatio,
            Qt.SmoothTransformation,        # 缩小要取平均色，否则白色笔画会被抽成离散白斑
        )

        p.save()
        p.resetTransform()                  # 切回图像像素坐标，省掉换算
        p.setRenderHint(QPainter.SmoothPixmapTransform, False)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.drawImage(QRectF(src), small)
        p.restore()

    def _preview_mosaic(self, p, s):
        """画面上的马赛克实时预览。

        draw_shape 对马赛克只画一个虚线框，真正糊掉的画面必须在这里贴上去，
        否则拖完框在屏幕上什么效果都看不到，得导出才知道糊成什么样。
        """
        r = s.rect.normalized()
        if r.width() < 2 or r.height() < 2:
            return
        src = self.pixmap.copy(self._src_rect(r))
        if src.isNull() or src.width() < 2 or src.height() < 2:
            return

        block = max(6, int(8 * self._dpr()))
        small = src.scaled(
            max(1, src.width() // block),
            max(1, src.height() // block),
            Qt.IgnoreAspectRatio,
            Qt.SmoothTransformation,
        )
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform, False)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.drawImage(r, small.toImage())
        p.restore()

        # 虚线框标出这块是马赛克区域，不然和原图糊成一片看不出边界
        p.save()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(s.color, 1, Qt.DashLine))
        p.drawRect(r)
        p.restore()

    # ---------- 动作（工具条 / 快捷键都走这里，宿主重写 after_* 收尾）
    def on_bar_copy(self):
        img = self.render()
        if img.isNull():
            return
        QApplication.clipboard().setImage(img)
        self.after_copy(img)

    def _save_start_dir(self) -> str:
        """另存对话框的起始目录，**保证是真实存在的目录**。

        QFileDialog 拿到不存在的目录不报错，只悄悄退回进程当前目录；
        打包后 cwd 就是 exe 所在文件夹，用户看到的就是「定位不到设置里
        的文件夹，跑到程序目录去了」。所以这里逐个验，验不过就换下一个。
        """
        cands = []
        if self.save_dir:
            p = os.path.abspath(os.path.expanduser(self.save_dir))
            if not os.path.isdir(p):
                try:
                    os.makedirs(p, exist_ok=True)   # 存图的目录，建出来是合理的
                except Exception:
                    pass
            if os.path.isdir(p):
                cands.append(p)
        for loc in (QStandardPaths.PicturesLocation, QStandardPaths.HomeLocation):
            p = QStandardPaths.writableLocation(loc)
            if p:
                cands.append(p)
        for p in cands:
            if p and os.path.isdir(p):
                return p
        return ""

    def default_save_path(self, ext: str = ".png") -> str:
        """按命名模板算一个「现在存不会覆盖任何东西」的默认路径。

        另存对话框拿它当预填名；自动存档也走同一套规则（宿主调 naming）。
        """
        start = self._save_start_dir()
        tpl = getattr(self, "filename_template", naming.DEFAULT_TEMPLATE)
        title = getattr(self, "shot_title", "")
        p = naming.unique_path(start or os.getcwd(), tpl, ext, title=title)
        return p

    def save_image(self, img: QImage, path: str) -> bool:
        """按扩展名决定格式存盘。JPG 要先去 alpha（否则 Qt 存出来偏色）。"""
        fmt = naming.format_for(path)
        try:
            if fmt == "JPEG":
                # 截图本身没有 alpha，但标注层理论上可能带；JPEG 不支持透明，
                # 不转格式会存成黑底
                return bool(img.convertToFormat(QImage.Format_RGB32).save(
                    path, "JPEG", 92))
            if fmt == "WEBP":
                return bool(img.save(path, "WEBP", 92))
            return bool(img.save(path, "PNG"))
        except Exception as e:
            log(f"保存失败 {path}: {e}")
            return False

    def on_bar_save(self):
        img = self.render()
        if img.isNull():
            return
        default_name = self.default_save_path(".png")
        path, _ = QFileDialog.getSaveFileName(
            self, T("Save image"), default_name, naming.save_filter(),
        )
        if not path:
            self.after_save_cancel()
            return
        # 没写扩展名（或写了 .txt 这种）就补 .png：存图不让人填格式
        if os.path.splitext(path)[1].lower() not in naming.IMAGE_EXTS:
            path += ".png"
        if self.save_image(img, path):
            log(f"另存: {path}")
            self.after_save(path, img)

    def on_bar_cancel(self):
        self.after_cancel()

    def on_bar_pin(self):
        img = self.render()
        if img.isNull():
            return
        self.after_pin(img)

    # ---------- 键盘
    def anno_key(self, e: QKeyEvent) -> bool:
        """标注 / 取字相关的按键。返回 True = 吃掉了。"""
        k = e.key()
        mod = e.modifiers()

        if k in (Qt.Key_Delete, Qt.Key_Backspace):
            if self.delete_selected():
                return True

        if k in (Qt.Key_Return, Qt.Key_Enter):
            # 取字层开着时 Enter 是「退出取字」，不能走复制图片 ——
            # 那会把刚划好的文字从剪贴板顶掉
            if self.ocr_words:
                self._clear_ocr_layer()
                return True
            self.on_bar_copy()
            return True

        if k == Qt.Key_S and (mod & Qt.ControlModifier):
            self.on_bar_save()
            return True

        if k == Qt.Key_Z and (mod & Qt.ControlModifier):
            self.undo()
            return True

        if k == Qt.Key_T and (mod & Qt.ControlModifier):
            self.do_ocr()
            return True

        if k == Qt.Key_D and (mod & Qt.ControlModifier):
            self.on_bar_pin()
            return True

        # 取字层里 Ctrl+A = 全选所有认出来的字
        if k == Qt.Key_A and (mod & Qt.ControlModifier) and self.ocr_words:
            self.ocr_sel = (0, len(self.ocr_words) - 1)
            self._ocr_copy_sel()
            self.update()
            return True

        # [ ] 调字号 / 序号大小 / 线宽，等价于滚轮
        if k in (Qt.Key_BracketLeft, Qt.Key_BracketRight):
            if self.sel_shape is not None and 0 <= self.sel_shape < len(self.shapes):
                s = self.shapes[self.sel_shape]
                up = 1 if k == Qt.Key_BracketRight else -1
                if s.kind in ("text", "number"):
                    self._bump_size(s, up)
                    return True
                if s.kind in ("rect", "ellipse", "mosaic", "arrow", "pen"):
                    self._bump_width(s, up)
                    return True

        # 方向键微调选中的标注
        if k in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            if self.sel_shape is not None and 0 <= self.sel_shape < len(self.shapes):
                step = 10 if (mod & Qt.ShiftModifier) else 1
                d = {Qt.Key_Left: QPoint(-step, 0), Qt.Key_Right: QPoint(step, 0),
                     Qt.Key_Up: QPoint(0, -step), Qt.Key_Down: QPoint(0, step)}[k]
                self._push_history()
                self.shapes[self.sel_shape].move_by(d.x(), d.y())
                self.update()
                return True
        return False

    def keyPressEvent(self, e: QKeyEvent):
        if self.anno_key(e):
            return
        super().keyPressEvent(e)
