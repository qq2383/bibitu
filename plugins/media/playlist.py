# -*- coding: utf-8 -*-
"""播放器左边的列表：上面「最近播放」，下面「媒体库（按分类分组）」。

只做「视图」：真正的数据在 PlayerWindow（paths / names / cats / cat_order），
这里通过 set_data() 同步。反过来，这里发生的动作（双击了某一项、删了某一项、
改了名称/地址/分类）都发信号回去，由窗口改数据并落盘 —— 两处各存一份迟早
对不上。所以信号带的是**路径**而不是行号：分类之后行号被组头和空提示搅得
更乱，路径是唯一稳的钥匙。

条目三样东西：名称（显示用，可以起得比文件名好认）、地址（本地路径 / m3u8
链接）、分类（动作 / 爱情 / 纪录片…）。名称空着就退回文件名；分类空着归
「未分类」，永远排在最下面。

单击只选中，双击才播：单击就播的话，播放会把「最近播放」重新排序，双击的
第二下正好落在被顶下来的那一行上，画面会莫名其妙跳回上一条。

为什么用 QListWidget 塞「组头行」而不是 QTreeWidget：
    多级结构里只有一层是真正的父子关系，用 QTree 每个条目都要挂节点、
    缩进和行高靠 delegate 调，代码量翻倍；而这里只是「标题行 + 条目行」
    平铺，QListWidget 完全够，选中、滚动、右键、键盘都现成。

自然排序：`第2集` 排在 `第10集` 前面（详见 natural_key）。
时长：QMediaPlayer 探测出来的，放后台一个一个问，问到一条填一条。
"""

from __future__ import annotations

import json
import os
import re
import time

from PySide6.QtCore import (
    QEvent, QMimeData, QObject, QPoint, QRect, QSize, Qt, QTimer, QUrl, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QPainter, QPen,
)
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
    QPushButton, QStyledItemDelegate, QStyle, QVBoxLayout, QWidget,
)

from core.i18n import T
from core.mediafile import display_name, fmt_time, is_url

from . import settings as S

PANEL_W = 240            # 列表宽度。再宽就挤播放区了，再窄片名全是省略号
PROBE_MAX = 200          # 列表超过这个数就不探测时长了（几百次 setSource 太久）
PROBE_TIMEOUT_MS = 1800  # 单个文件等不到时长就跳过，不让一个坏文件卡住整队

ROLE_KIND = int(Qt.UserRole) + 1     # "head" / "item" / "hint"
ROLE_PATH = int(Qt.UserRole) + 2     # 条目对应的路径 / URL
ROLE_GROUP = int(Qt.UserRole) + 3    # "recent" / "list"
ROLE_CAT = int(Qt.UserRole) + 4      # 组头 / 条目所属分类（"" = 未分类）
ROLE_VIEW = int(Qt.UserRole) + 5     # 给自绘 delegate 的结构化显示数据

KIND_HEAD, KIND_ITEM, KIND_HINT = "head", "item", "hint"
# 三层：最近播放（一级）／媒体库（一级）→ 分类（二级）→ 条目（占两级的缩进）
G_RECENT, G_LIB, G_LIST = "recent", "lib", "list"

# 拖动时带的自定义格式。不用 Qt 默认的 item 序列化格式 —— 那个解出来是
# 一坨 role map，还要按行号反查路径；这里直接放路径数组，干净
MIME_MEDIA = "application/x-bibitu-media"

ROW_H = 29
HEAD_H = 28
# 缩进：分类组头缩一级，条目缩两级。QListWidget 的行是纯文本，缩进只能靠
# 空格。12px 微软雅黑一个半角空格约 3.5px，6 个空格约 21px，条目还剩
# 210px 放「序号 + 片名」，够
INDENT1 = "      "        # 分类组头
INDENT2 = "            "  # 条目


def natural_key(path: str):
    """排序键：(目录, [文字/数字交替段])。数字段按数值比。"""
    p = path.replace("\\", "/")
    d, _, name = p.rpartition("/")
    stem = os.path.splitext(name)[0].casefold()
    parts = [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", stem)]
    return (d.casefold(), parts)


def sort_paths(paths) -> list[str]:
    return sorted(paths, key=natural_key)


class _LibList(QListWidget):
    """带拖放的分组列表。

    不用 QListWidget 自带的 InternalMove：它会在视图内部把行挪来挪去，
    行号跟着变，而真正的数据在 PlayerWindow.paths 里 —— 两边立刻对不上。
    这里只发一句「哪些路径、搬到哪个分类、插到哪一条前面」，由窗口改数据
    再整份重画。
    """

    dropped = Signal(list, str, str)        # paths, 目标分类, 插到这条前面（空 = 末尾）
    dropped_files = Signal(list, str, str)  # 外部拖进来的文件路径，落点同上

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._drop_info = None       # 拖放落点提示 (kind, row)，交给 delegate 画

    def mimeData(self, items):         # noqa: N802  (Qt 命名)
        paths = [
            it.data(ROLE_PATH) for it in items
            if it.data(ROLE_KIND) == KIND_ITEM and it.data(ROLE_GROUP) == G_LIST
        ]
        m = QMimeData()
        if paths:
            m.setData(MIME_MEDIA, json.dumps(paths).encode("utf-8"))
        return m

    def drop_target(self, pos: QPoint):
        """落点 → (分类, 插到哪条前面)。None = 这个位置不收。

        规则：
        - 最近播放      不收（那是按时间自动排的，塞进去没意义）
        - 媒体库根组头  收，归「未分类」，放末尾
        - 某分类组头    收，归那个分类，放末尾
        - 某一个条目    收，归它所在分类，插到它前面（顺手就能排序）
        - 空白          收，归「未分类」，放末尾
        """
        it = self.itemAt(pos)
        if it is None:
            return ("", "")
        kind = it.data(ROLE_KIND)
        if kind == KIND_HEAD:
            g = it.data(ROLE_GROUP) or ""
            if g == G_RECENT:
                return None
            if g == G_LIB:
                return ("", "")
            return (it.data(ROLE_CAT) or "", "")
        if kind == KIND_ITEM:
            if it.data(ROLE_GROUP) == G_RECENT:
                return None
            cat = it.data(ROLE_CAT) or ""
            p = it.data(ROLE_PATH) or ""
            # 上半区 = 插到它前面；下半区 = 插到它后面（也就是下一条前面）。
            # 不这么分的话，「往下拖一格」会插到自己前面，看着像没反应
            rect = self.visualItemRect(it)
            if pos.y() <= rect.center().y():
                return (cat, p)
            nxt = self.item(self.row(it) + 1)
            if (nxt is not None
                    and nxt.data(ROLE_KIND) == KIND_ITEM
                    and nxt.data(ROLE_GROUP) == G_LIST
                    and (nxt.data(ROLE_CAT) or "") == cat):
                return (cat, nxt.data(ROLE_PATH) or "")
            return (cat, "")
        return None

    def _wants(self, md) -> bool:
        return md.hasFormat(MIME_MEDIA) or md.hasUrls()

    def dragEnterEvent(self, e):       # noqa: N802
        if self._wants(e.mimeData()):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):        # noqa: N802
        tgt = self.drop_target(e.position().toPoint())
        if tgt is None:
            self.set_drop_hint(None)
            e.ignore()
            return
        # 算出落点对应哪一行：插到某条前面 → 那条画插入线；插到分类末尾 → 高亮组头
        hint = None
        cat, before = tgt
        if before:
            for r in range(self.count()):
                it = self.item(r)
                if (it.data(ROLE_KIND) == KIND_ITEM
                        and it.data(ROLE_PATH) == before):
                    hint = ("line", r)
                    break
        if hint is None:
            for r in range(self.count()):
                it = self.item(r)
                if (it.data(ROLE_KIND) == KIND_HEAD
                        and (it.data(ROLE_CAT) or "") == cat
                        and it.data(ROLE_GROUP) == G_LIST):
                    hint = ("head", r)
                    break
        if hint is None and not cat:
            # 落「未分类/媒体库」：高亮媒体库根组头
            for r in range(self.count()):
                it = self.item(r)
                if it.data(ROLE_KIND) == KIND_HEAD and it.data(ROLE_GROUP) == G_LIB:
                    hint = ("head", r)
                    break
        self.set_drop_hint(hint)
        e.setDropAction(Qt.MoveAction if e.mimeData().hasFormat(MIME_MEDIA)
                        else Qt.CopyAction)
        e.accept()

    def dropEvent(self, e):            # noqa: N802
        self.set_drop_hint(None)
        md = e.mimeData()
        tgt = self.drop_target(e.position().toPoint())
        if tgt is None:
            e.ignore()
            return
        if md.hasUrls():
            # 资源管理器拖进来的文件 / 文件夹：交给窗口摊平、筛选、落库
            paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            if paths:
                self.dropped_files.emit(paths, tgt[0], tgt[1])
            e.acceptProposedAction()
            return
        try:
            raw = bytes(md.data(MIME_MEDIA))
            paths = json.loads(raw.decode("utf-8"))
        except Exception:
            e.ignore()
            return
        if paths:
            self.dropped.emit(list(paths), tgt[0], tgt[1])
        e.accept()
        # 不调 super()：调了 Qt 会自己再把行挪一遍，和上面发出去的指令打架

    # -- 拖放视觉反馈 --------------------------------------------------
    def set_drop_hint(self, info) -> None:
        """_(kind, row)_ 或 None。dragMoveEvent 每次落点变化时更新，触发重绘。"""
        if info != self._drop_info:
            self._drop_info = info
            self.viewport().update()

    def dragLeaveEvent(self, e):       # noqa: N802
        self.set_drop_hint(None)
        super().dragLeaveEvent(e)


class _RowDelegate(QStyledItemDelegate):
    """左栏自绘：分组层级靠颜色/缩进/徽标区分，不动 item.text()。

    text 保持原样是故意的 —— 冒烟脚本靠它断言分组结构和播放标记；这里只
    改「怎么画」，数据仍以 role 为准，两者互不干扰。
    """

    def __init__(self, lst: _LibList, pal, parent=None) -> None:
        super().__init__(parent or lst)
        self._list = lst
        self._pal = pal

    def _font(self, px: int, bold: bool = False) -> QFont:
        f = QFont("Microsoft YaHei")
        f.setPixelSize(px)
        f.setBold(bold)
        return f

    def _right_text(self, p: QPainter, rect: QRect, text: str,
                    color: str, px: int) -> None:
        p.setFont(self._font(px))
        p.setPen(QColor(color))
        p.drawText(QRect(rect.right() - 34, rect.top(), 26, rect.height()),
                   Qt.AlignRight | Qt.AlignVCenter, text)

    def paint(self, painter, option, index) -> None:
        pal = self._pal
        rect = option.rect
        v = index.data(ROLE_VIEW) or {}
        kind = v.get("k", "")

        p = painter
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)

        # 全程自绘：绝不能调 super().paint() —— 基类会把 it.text()（带缩进、
        # 序号、时长的完整行）画一遍，再叠上这里的文字就是两遍，糊成一团。
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        if selected:
            p.fillRect(rect, QColor(pal.sel))
        elif hovered:
            p.fillRect(rect, QColor(pal.hover))

        # 拖放落点：插入线画在目标行上沿，目标分类头画一条强调底纹
        info = getattr(self._list, "_drop_info", None)
        if info and info[1] == index.row():
            if info[0] == "line":
                p.setPen(QPen(QColor(pal.accent), 2))
                y = rect.top() + 1
                p.drawLine(QPoint(rect.left() + 6, y),
                           QPoint(rect.right() - 8, y))
            else:
                p.fillRect(QRect(rect.left() + 2, rect.top() + 1,
                                 rect.width() - 4, rect.height() - 2),
                           QColor(pal.menu_sel))

        if kind == "head":
            self._paint_head(p, rect, v, selected)
        elif kind == "item":
            self._paint_item(p, rect, v, selected)
        elif kind == "hint":
            p.setFont(self._font(11))
            p.setPen(QColor(pal.dim))
            p.drawText(QRect(rect.left() + 14, rect.top(),
                             rect.width() - 20, rect.height()),
                       Qt.AlignLeft | Qt.AlignVCenter, v.get("text", ""))
        p.restore()

    def _paint_head(self, p: QPainter, rect: QRect, v: dict,
                    selected: bool) -> None:
        pal = self._pal
        level = v.get("level", 0)
        if level == 0:
            # 一级组头：左侧强调色竖条 + 加粗标题
            p.fillRect(QRect(rect.left() + 6, rect.top() + 6,
                             3, rect.height() - 12), QColor(pal.accent))
            p.setFont(self._font(12, True))
            p.setPen(QColor(pal.text))
            p.drawText(QRect(rect.left() + 16, rect.top(),
                             rect.width() - 56, rect.height()),
                       Qt.AlignLeft | Qt.AlignVCenter,
                       f"{v.get('arrow', '')}  {v.get('text', '')}")
        else:
            # 分类头：缩进、次要色、小箭头
            p.setFont(self._font(12, True))
            p.setPen(QColor(pal.muted))
            p.drawText(QRect(rect.left() + 20, rect.top(),
                             rect.width() - 60, rect.height()),
                       Qt.AlignLeft | Qt.AlignVCenter,
                       f"{v.get('arrow', '')}  {v.get('text', '')}")
        n = v.get("n", 0)
        if n:
            self._right_text(p, rect, str(n), pal.dim, 11)

    def _paint_item(self, p: QPainter, rect: QRect, v: dict,
                    selected: bool) -> None:
        pal = self._pal
        recent = v.get("group") == G_RECENT
        x = rect.left() + (14 if recent else 38)
        avail = rect.width() - 34 - 26

        # 正在播的 ▶ 用强调色
        if v.get("mark"):
            p.setFont(self._font(11, True))
            p.setPen(QColor(pal.accent))
            p.drawText(QRect(x, rect.top(), 16, rect.height()),
                       Qt.AlignLeft | Qt.AlignVCenter, "▶")
            x += 17
            avail -= 17

        color = pal.sel_text if selected else pal.text
        p.setFont(self._font(12))
        p.setPen(QColor(color))
        p.drawText(QRect(x, rect.top(), avail, rect.height()),
                   Qt.AlignLeft | Qt.AlignVCenter, v.get("text", ""))

        d = v.get("dur", "")
        if d:
            self._right_text(p, rect, d, pal.sel_text if selected else pal.dim, 11)


class _Prober(QObject):
    """一个独立的 QMediaPlayer，专门排队问时长。"""

    got = Signal(str, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._p = QMediaPlayer(self)
        self._p.durationChanged.connect(lambda *_: self._check())
        self._p.mediaStatusChanged.connect(self._on_status)
        self._p.errorOccurred.connect(lambda *_: self._advance())
        self._queue: list[str] = []
        self._cur = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._advance)

    def start(self, paths) -> None:
        self._queue = list(paths)[:PROBE_MAX]
        self._cur = ""
        self._timer.stop()
        self._advance()

    def stop(self) -> None:
        self._queue = []
        self._cur = ""
        self._timer.stop()
        try:
            self._p.stop()
            self._p.setSource(QUrl())
        except Exception:
            pass

    def _on_status(self, status) -> None:
        if status == QMediaPlayer.LoadedMedia:
            self._check()

    def _check(self) -> None:
        if not self._cur:
            return
        d = self._p.duration()
        if d > 0:
            path, self._cur = self._cur, ""
            self.got.emit(path, int(d))
            # 别在 durationChanged 的回调里直接 setSource —— 后端还在收尾，
            # 挪到下一轮事件循环再换片
            QTimer.singleShot(0, self._advance)

    def _advance(self) -> None:
        self._timer.stop()
        self._cur = ""
        while self._queue:
            p = self._queue.pop(0)
            if not os.path.isfile(p):
                continue
            self._cur = p
            try:
                self._p.setSource(QUrl.fromLocalFile(p))
            except Exception:
                self._cur = ""
                continue
            self._timer.start(PROBE_TIMEOUT_MS)
            return
        try:
            self._p.stop()
            self._p.setSource(QUrl())
        except Exception:
            pass


class _EditDialog(QDialog):
    """编辑一个条目：名称 / 地址 / 分类。分类可以直接敲新的。"""

    def __init__(self, parent, name: str, url: str, cat: str, cats) -> None:
        super().__init__(parent)
        self.setWindowTitle(T("Edit item"))
        self.setMinimumWidth(460)
        f = QFormLayout(self)
        f.setContentsMargins(16, 14, 16, 12)
        f.setSpacing(10)

        self.ed_name = QLineEdit((name or "").strip(), self)
        self.ed_name.setPlaceholderText(T("Blank = use the file name"))
        self.ed_url = QLineEdit((url or "").strip(), self)
        self.ed_url.setMinimumWidth(330)

        self.cb_cat = QComboBox(self)
        self.cb_cat.setEditable(True)      # 敲一个新名字就等于新建分类
        self.cb_cat.addItem(T("Uncategorized"), "")
        for c in cats or []:
            self.cb_cat.addItem(c, c)
        j = self.cb_cat.findData((cat or "").strip())
        if j >= 0:
            self.cb_cat.setCurrentIndex(j)
        else:
            self.cb_cat.setEditText((cat or "").strip())

        f.addRow(T("Name"), self.ed_name)
        f.addRow(T("Address"), self.ed_url)
        f.addRow(T("Category"), self.cb_cat)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def cat_value(self) -> str:
        """选中的分类。手敲的新名字要当分类名，不能拿「未分类」的显示文字充数。"""
        i = self.cb_cat.currentIndex()
        txt = self.cb_cat.currentText().strip()
        if i >= 0 and txt == self.cb_cat.itemText(i):
            return str(self.cb_cat.itemData(i) or "")
        return txt

    def values(self) -> tuple[str, str, str]:
        return (self.ed_name.text().strip(),
                self.ed_url.text().strip(),
                self.cat_value())


class PlaylistPanel(QWidget):
    """左侧列表 + 顶部「标题 / ＋」。动作全部发给窗口处理。"""

    activated = Signal(str)              # 点了某个条目 / 按了回车 → 路径
    add_requested = Signal()
    url_requested = Signal()             # 打开链接（m3u8 / 直链）
    remove_requested = Signal(list)      # 从当前列表移除（路径）
    recent_remove_requested = Signal(list)   # 从最近播放移除（路径）
    clear_requested = Signal()
    recent_clear_requested = Signal()
    # 改了名称 / 分类 / 地址。地址可能被改（信号里是**原**路径）
    meta_edited = Signal(str, str, str, str)
    cat_new_requested = Signal()
    cat_rename_requested = Signal(str)
    cat_delete_requested = Signal(str)
    # 拖进某个分类：paths、目标分类（"" = 未分类）、插到哪条前面（"" = 末尾）
    dropped_cat = Signal(list, str, str)
    files_dropped = Signal(list, str, str)   # 外部文件拖进分类（同上落点）

    def __init__(self, pal, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("vpanel")
        self.setFixedWidth(PANEL_W)
        self._palette = pal
        self._durs: dict[str, int] = {}
        self._recent: list[dict] = []
        self._paths: list[str] = []
        self._names: dict[str, str] = {}
        self._cats: dict[str, str] = {}
        self._cat_order: list[str] = []
        self._cur = -1
        self._head_at: dict[str, float] = {}   # 各组头上次单击的时刻（挡双击的第二下）
        self._list_items: list[QListWidgetItem | None] = []

        cfg = S.load()
        # 折叠状态记在 media.json：收起「最近播放」的人，下次开窗不该又展开
        self._recent_open = bool(cfg.get("recent_open", True))
        # 媒体库整块也能收：库里分类多了以后，只想看最近播放的时候有用
        # 老配置里只有 list_open：三层之前它管的就是「下面那一段」，
        # 升级过来直接继承，不然用户收起的列表会自己展开
        self._lib_open = bool(cfg.get("lib_open", cfg.get("list_open", True)))
        self._closed: set[str] = {str(c) for c in (cfg.get("closed_cats") or [])}

        self._prober = _Prober(self)
        self._prober.got.connect(self._on_dur)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        head = QWidget(self)
        head.setObjectName("vphead")
        head.setFixedHeight(40)
        h = QHBoxLayout(head)
        h.setContentsMargins(12, 0, 8, 0)
        h.setSpacing(6)

        self.lb_title = QLabel(T("Playlist"), head)
        self.lb_title.setObjectName("vptitle")
        h.addWidget(self.lb_title)
        h.addStretch(1)

        self.btn_add = QPushButton("＋", head)
        self.btn_add.setObjectName("vpadd")
        self.btn_add.setFixedSize(26, 26)
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.setFocusPolicy(Qt.NoFocus)
        self.btn_add.setToolTip(T("Add video files / URL"))
        self.btn_add.clicked.connect(self._add_menu)
        h.addWidget(self.btn_add)
        v.addWidget(head)

        self.list = _LibList(self)
        self.list.setObjectName("vplist")
        self.list.setFrameShape(QListWidget.NoFrame)
        self.list.setFocusPolicy(Qt.StrongFocus)
        # 自绘分组层级 / 播放标记 / 拖放落点；数据仍走 role 和 it.text()
        self._delegate = _RowDelegate(self.list, pal, self.list)
        self.list.setItemDelegate(self._delegate)
        # 多选：整理分类常常一次搬好几条。组头没开 Selectable，选不进去
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        # 拖放全部自己处理（_LibList.dropEvent）—— DragDrop 而不是 InternalMove，
        # 后者会让 Qt 自己搬行，和 paths 的真相打架
        self.list.setDragEnabled(True)
        self.list.setAcceptDrops(True)
        self.list.setDropIndicatorShown(True)
        self.list.setDragDropMode(QAbstractItemView.DragDrop)
        self.list.setDefaultDropAction(Qt.MoveAction)
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        # 不能开 uniformItemSizes：组头 28px、条目 29px、空提示 25px，
        # 三种高度混排。开了以后所有行都按第一个 item 的高度渲染，组头会被
        # 扯成条目那么高、空提示压扁。每行都给了 sizeHint，逐个算不费事
        self.list.setUniformItemSizes(False)
        self.list.setSpacing(1)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.itemClicked.connect(self._on_click)
        self.list.itemDoubleClicked.connect(self._on_double)
        self.list.dropped.connect(self.dropped_cat)
        self.list.dropped_files.connect(self.files_dropped)
        self.list.installEventFilter(self)
        v.addWidget(self.list, 1)

        self._paint()

    # ------------------------------------------------------------ 外观
    def restyle(self, pal) -> None:
        """切主题：delegate 与条目前景色都吃自绘配色，必须换引用后重画。"""
        self._palette = pal
        if hasattr(self, "_delegate"):
            self._delegate._pal = pal
        self._paint()
        # 条目前景（时长/数量）是 setForeground 写死的，重建一遍
        self._rebuild()
        self.list.viewport().update()

    def retranslate(self) -> None:
        """切语言：顶栏文案重建 + 条目文字重算。"""
        self._paint()
        self._rebuild()
        self.list.viewport().update()

    def _paint(self) -> None:
        p = self._palette
        self.setStyleSheet(
            f"#vpanel{{background:{p.panel};border-right:1px solid {p.line};}}"
            f"#vphead{{background:{p.panel};border-bottom:1px solid {p.line};}}"
            f"QLabel#vptitle{{color:{p.muted};font-size:12px;"
            "font-family:'Microsoft YaHei';}"
            f"QPushButton#vpadd{{background:transparent;"
            f"border:none;color:{p.muted};font-size:16px;}}"
            f"QPushButton#vpadd:hover{{color:{p.accent};}}"
            f"QListWidget#vplist{{background:{p.panel};border:none;"
            f"color:{p.text};font-size:12px;font-family:'Microsoft YaHei';"
            "outline:none;padding:4px 0;}"
            f"QListWidget#vplist::item{{padding:5px 10px;border-radius:4px;}}"
            f"QListWidget#vplist::item:hover{{background:{p.hover};}}"
            f"QListWidget#vplist::item:selected{{background:{p.sel};"
            f"color:{p.sel_text};}}"
            "QScrollBar:vertical{width:8px;background:transparent;margin:0;}"
            f"QScrollBar::handle:vertical{{background:{p.line};"
            "border-radius:4px;min-height:24px;}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{"
            "height:0;}"
        )

    # ------------------------------------------------------------ 数据
    def set_data(self, paths, idx: int = 0, recent=None,
                 names=None, cats=None, cat_order=None) -> None:
        """整份重画。paths = 当前库（也是播放顺序），recent = 最近播放（[{p,dur}]）。"""
        self._paths = [p for p in (paths or [])]
        self._cur = idx
        self._recent = list(recent or [])
        self._names = dict(names or {})
        self._cats = dict(cats or {})
        self._cat_order = list(cat_order or [])
        # 时长只保留还在列表里的，避免字典无限长
        alive = set(self._paths)
        self._durs = {p: d for p, d in self._durs.items() if p in alive}
        self._rebuild()
        self._start_probe(self._paths)

    def update_recent(self, recent, names=None, cats=None) -> None:
        """只重画「最近播放」那一段，下面分类的行和高亮原地不动。

        切一集就会记录一次最近播放 —— 整表重画的话会把用户正在看的列表
        滚动位置拽回当前项，看着像闪了一下。
        """
        self._recent = list(recent or [])
        if names is not None:
            self._names = dict(names)
        if cats is not None:
            self._cats = dict(cats)
        if self.list.count() == 0:
            self._rebuild()
            return
        self.list.blockSignals(True)
        # 先把第一段（最近播放，含组头和空提示）整个抽掉
        while self.list.count():
            it = self.list.item(0)
            # 三层以后「最近播放」到「媒体库」组头为止。拿分类组头当边界
            # 会在空库（只有媒体库头 + 拖放提示，没有分类头）时把下面整段
            # 一起删掉，列表就再也看不到落点了
            if (it.data(ROLE_KIND) == KIND_HEAD
                    and it.data(ROLE_GROUP) == G_LIB):
                break
            self.list.takeItem(0)
        for k, it in enumerate(self._recent_rows()):
            self.list.insertItem(k, it)
        self.list.blockSignals(False)

    def set_current(self, idx: int) -> None:
        """高亮「正在播的那一行」，并给它一个 ▶ 前缀。"""
        self._cur = idx
        for i, it in enumerate(self._list_items):
            if it is None or self.list.row(it) < 0 or i >= len(self._paths):
                continue
            it.setText(self._label(i, self._paths[i], playing=(i == idx)))
        # 键盘上下键跟着走：列表焦点在面板里的时候，当前行得是选中的那个
        if 0 <= idx < len(self._list_items):
            it = self._list_items[idx]
            if it is not None and self.list.row(it) >= 0:
                self.list.blockSignals(True)
                self.list.setCurrentItem(it)
                self.list.blockSignals(False)
                self.list.scrollToItem(it, QAbstractItemView.EnsureVisible)

    def count(self) -> int:
        return len(self._paths)

    def shutdown(self) -> None:
        """关窗前收摊：探测队列还在跑的话，窗口没了它还在 setSource。"""
        self._prober.stop()

    def current_path(self) -> str:
        it = self.list.currentItem()
        if it is not None and it.data(ROLE_KIND) == KIND_ITEM:
            return it.data(ROLE_PATH) or ""
        return ""

    def selected_paths(self) -> list[str]:
        return [
            it.data(ROLE_PATH) for it in self.list.selectedItems()
            if it.data(ROLE_KIND) == KIND_ITEM and it.data(ROLE_PATH)
        ]

    def remove_selected(self) -> None:
        """删除键 / 右键「移除」：按条目所属的组分别发信号。"""
        recent, cur = [], []
        for it in self.list.selectedItems():
            if it.data(ROLE_KIND) != KIND_ITEM:
                continue
            p = it.data(ROLE_PATH)
            if not p:
                continue
            (recent if it.data(ROLE_GROUP) == G_RECENT else cur).append(p)
        if recent:
            self.recent_remove_requested.emit(recent)
        if cur:
            self.remove_requested.emit(cur)

    # ------------------------------------------------------------ 结构
    def _rebuild(self) -> None:
        bar = self.list.verticalScrollBar()
        keep = bar.value()
        self.list.blockSignals(True)
        self.list.clear()
        for it in self._recent_rows():
            self.list.addItem(it)
        self._list_items = [None] * len(self._paths)
        self._add_library()
        self.list.blockSignals(False)
        bar.setValue(keep)
        self.set_current(self._cur)

    def _recent_rows(self) -> list[QListWidgetItem]:
        rows: list[QListWidgetItem] = []
        rows.append(self._make_head(G_RECENT, T("Recent plays"), len(self._recent)))
        if not self._recent_open:
            return rows
        if not self._recent:
            rows.append(self._make_hint(T("Nothing played yet")))
            return rows
        for e in self._recent:
            rows.append(self._make_item(G_RECENT, e.get("p") or "",
                                        self._label_recent(e)))
        return rows

    def _group_by_cat(self) -> list[tuple[str, list[int]]]:
        """[(分类, [paths 下标...])]。分类按登记顺序，没登记的按首次出现，
        未分类永远垫底。登记了但一条都没有的分类也留着（刚建好的空壳）。"""
        groups: list[tuple[str, list[int]]] = [
            (c, []) for c in self._cat_order if c
        ]
        at = {c: k for k, (c, _i) in enumerate(groups)}
        for i, p in enumerate(self._paths):
            c = (self._cats.get(p) or "").strip()
            if c not in at:
                at[c] = len(groups)
                groups.append((c, []))
            groups[at[c]][1].append(i)
        return sorted(groups, key=lambda g: (1, 0) if not g[0] else (0, at[g[0]]))

    def _add_library(self) -> None:
        """媒体库（一级）→ 分类（二级）→ 条目（缩进两级）。

        空库也要把「媒体库 0」这一层画出来：那是「往这儿拖」的落点，
        没有了它，面对空面板不知道能拖到哪。
        """
        self._add_head(G_LIB, T("Library"), len(self._paths), level=0)
        if not self._lib_open:
            return
        if not self._paths and not self._cat_order:
            self._add_hint(T("Empty · drop files here, right-click to add a category"))
            return
        for cat, idxs in self._group_by_cat():
            self._add_head(G_LIST, cat or T("Uncategorized"), len(idxs),
                           cat=cat, level=1)
            if cat in self._closed:
                continue
            for i in idxs:
                it = self._add_item(G_LIST, self._paths[i],
                                    self._label(i, self._paths[i],
                                                playing=(i == self._cur)),
                                    cat=cat)
                self._list_items[i] = it
        if not self._paths:
            self._add_hint(T("Empty · drop files here, then drag them into a category"))

    def _add_head(self, group: str, text: str, n: int, cat: str = "",
                  level: int = 0) -> QListWidgetItem:
        it = self._make_head(group, text, n, cat, level)
        self.list.addItem(it)
        return it

    def _add_hint(self, text: str) -> QListWidgetItem:
        it = self._make_hint(text)
        self.list.addItem(it)
        return it

    def _add_item(self, group: str, path: str, text: str,
                  cat: str = "") -> QListWidgetItem:
        it = self._make_item(group, path, text, cat)
        self.list.addItem(it)
        return it

    def _make_head(self, group: str, text: str, n: int,
                   cat: str = "", level: int = 0) -> QListWidgetItem:
        arrow = "▾" if self._is_open(group, cat) else "▸"
        body = f"{arrow}  {text}    {n}" if n else f"{arrow}  {text}"
        pad = INDENT1 if level >= 1 else ""
        it = QListWidgetItem(f"{pad}{body}")
        it.setData(ROLE_KIND, KIND_HEAD)
        it.setData(ROLE_GROUP, group)
        it.setData(ROLE_CAT, cat)
        it.setData(ROLE_VIEW, {"k": "head", "arrow": arrow,
                               "text": text, "n": n, "level": level})
        it.setSizeHint(QSize(0, HEAD_H))
        it.setForeground(QColor(self._palette.muted))
        # 组头只能点，不能被选中 —— 否则按 Delete 会把「标题」当条目删
        it.setFlags(Qt.ItemIsEnabled)
        it.setToolTip(T("Click to fold / unfold · right-click for more"))
        return it

    def _make_hint(self, text: str) -> QListWidgetItem:
        it = QListWidgetItem(f"   {text}")
        it.setData(ROLE_KIND, KIND_HINT)
        it.setData(ROLE_VIEW, {"k": "hint", "text": text})
        it.setSizeHint(QSize(0, ROW_H - 4))
        it.setForeground(QColor(self._palette.dim))
        it.setFlags(Qt.NoItemFlags)
        return it

    def _make_item(self, group: str, path: str, text: str,
                   cat: str = "") -> QListWidgetItem:
        it = QListWidgetItem(text)
        it.setData(ROLE_KIND, KIND_ITEM)
        it.setData(ROLE_PATH, path)
        it.setData(ROLE_GROUP, group)
        it.setData(ROLE_CAT, cat)
        # 从 _label 生成的文本里拆出「名称 / 时长 / 是否正在播」，只给自绘用；
        # it.text() 原文不动，冒烟脚本照旧能读到带序号和 ▶ 的完整行
        body = text.strip()
        mark = body.startswith("▶")
        if mark:
            body = body[1:].strip()
        dur = ""
        m = re.search(r"\s{2,}(\d+:\d+(?::\d+)?)$", body)
        if m:
            dur, body = m.group(1), body[:m.start()]
        body = re.sub(r"^\d+\s+", "", body)   # 库条目的「01  」序号
        it.setData(ROLE_VIEW, {"k": "item", "group": group,
                               "text": body, "mark": mark, "dur": dur})
        it.setSizeHint(QSize(0, ROW_H))
        it.setToolTip(self._tip(path))
        # 库里能拖走（整理分类）；最近播放是自动排的，不给拖
        if group == G_LIST:
            # 不要 ItemIsDropEnabled：落点判断由 _LibList.dropEvent 做
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled)
        else:
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        return it

    def _is_open(self, group: str, cat: str = "") -> bool:
        if group == G_RECENT:
            return self._recent_open
        if group == G_LIB:
            return self._lib_open
        return cat not in self._closed

    def _toggle(self, group: str, cat: str = "") -> None:
        if group == G_RECENT:
            self._recent_open = not self._recent_open
            S.update(recent_open=self._recent_open)
        elif group == G_LIB:
            self._lib_open = not self._lib_open
            S.update(lib_open=self._lib_open)
        else:
            if cat in self._closed:
                self._closed.discard(cat)
            else:
                self._closed.add(cat)
            S.update(closed_cats=sorted(self._closed))
        self._rebuild()

    # ------------------------------------------------------------ 文案
    def _name_of(self, path: str) -> str:
        """用户起的名字优先；没起就用文件名（URL 保留后缀）。"""
        n = (self._names.get(path) or "").strip()
        if n:
            return n
        name = display_name(path)
        return name if is_url(path) else os.path.splitext(name)[0]

    def _label(self, i: int, path: str, playing: bool = False) -> str:
        head = f"{i + 1:02d}  " if i < 100 else f"{i + 1}  "
        mark = "▶ " if playing else ""
        d = self._durs.get(path, 0)
        tail = f"   {fmt_time(d)}" if d > 0 else ""
        return f"{INDENT2}{mark}{head}{self._name_of(path)}{tail}"

    def _label_recent(self, e: dict) -> str:
        path = e.get("p") or ""
        d = self._durs.get(path, 0) or int(e.get("dur") or 0)
        tail = f"   {fmt_time(d)}" if d > 0 else ""
        return f"{self._name_of(path)}{tail}"

    def _tip(self, path: str) -> str:
        lines = []
        n = (self._names.get(path) or "").strip()
        if n:
            lines.append(n)
        lines.append(path)
        d = self._durs.get(path, 0)
        if d > 0:
            lines.append(fmt_time(d))
        return "\n".join(lines)

    def _start_probe(self, paths) -> None:
        self._prober.stop()
        todo = [p for p in paths if p not in self._durs and not is_url(p)]
        if todo:
            self._prober.start(todo)

    def _on_dur(self, path: str, ms: int) -> None:
        self._durs[path] = ms
        for i, it in enumerate(self._list_items):
            if it is None or i >= len(self._paths) or self._paths[i] != path:
                continue
            if self.list.row(it) < 0:
                continue
            it.setText(self._label(i, path, playing=(i == self._cur)))
            it.setToolTip(self._tip(path))
        # 最近播放里可能有同一部片子，时长也一并补上
        for r in range(self.list.count()):
            it = self.list.item(r)
            if (it.data(ROLE_KIND) == KIND_ITEM
                    and it.data(ROLE_GROUP) == G_RECENT
                    and it.data(ROLE_PATH) == path):
                it.setText(self._label_recent({"p": path, "dur": ms}))
                it.setToolTip(self._tip(path))

    # ------------------------------------------------------------ 交互
    def _on_click(self, it: QListWidgetItem) -> None:
        """单击：组头折叠 / 条目只选中。

        条目**不**在单击时播放。单击就播的话，播放会把「最近播放」重新
        排序，双击的第二下正好落在被顶下来的那一行上 —— 于是刚切到别的
        片子，画面又跳回上一条（真实踩过）。播放统一走双击 / 回车 / 右键。
        """
        if it is None or it.data(ROLE_KIND) != KIND_HEAD:
            return
        group = it.data(ROLE_GROUP) or ""
        cat = it.data(ROLE_CAT) or ""
        # 双击组头会连来两次单击：折了又开，白闪一下。同一个组头 300ms 内的
        # 第二下不算（两个组头挨着各点一次是两个动作，不能互相挡）
        key = f"{group}|{cat}"
        now = time.monotonic()
        if now - self._head_at.get(key, 0.0) < 0.3:
            return
        self._head_at[key] = now
        self._toggle(group, cat)

    def _on_double(self, it: QListWidgetItem) -> None:
        if it is not None and it.data(ROLE_KIND) == KIND_ITEM:
            self.activated.emit(it.data(ROLE_PATH) or "")

    def _edit(self, path: str) -> None:
        dlg = _EditDialog(self, self._names.get(path, ""), path,
                          self._cats.get(path, ""), self._cat_order)
        if dlg.exec() != QDialog.Accepted:
            return
        name, url, cat = dlg.values()
        self.meta_edited.emit(path, name, cat, url)

    def _add_menu(self) -> None:
        """右上角「＋」：弹出添加方式，不再一按就直接开文件框。"""
        m = QMenu(self)
        m.addAction(T("Add video files"),
                    lambda *_: self.add_requested.emit())
        m.addAction(T("Open URL…"),
                    lambda *_: self.url_requested.emit())
        m.exec(self.btn_add.mapToGlobal(
            QPoint(0, self.btn_add.height())))

    def _menu(self, pos) -> None:
        it = self.list.itemAt(pos)
        kind = it.data(ROLE_KIND) if it is not None else ""
        group = it.data(ROLE_GROUP) if it is not None else ""
        cat = (it.data(ROLE_CAT) or "") if it is not None else ""
        m = QMenu(self)
        if kind == KIND_ITEM:
            # 右键落在哪一条，就先把选中挪过去：「移除」动的是选中项，
            # 不挪的话右键一条、删掉的是上一次选中的另一条
            if not it.isSelected():
                self.list.setCurrentItem(it)
            p = it.data(ROLE_PATH) or ""
            m.addAction(T("Play this one"), lambda *_: self.activated.emit(p))
            if group == G_LIST:
                m.addAction(T("Edit name / address / category…"),
                            lambda *_: self._edit(p))
            if group == G_RECENT:
                m.addAction(T("Remove from recent"), self.remove_selected)
            else:
                m.addAction(T("Remove from list"), self.remove_selected)
            m.addSeparator()
        elif kind == KIND_HEAD:
            if group == G_RECENT:
                m.addAction(T("Clear recent"),
                            lambda *_: self.recent_clear_requested.emit())
            else:
                m.addAction(T("New category…"),
                            lambda *_: self.cat_new_requested.emit())
                if cat:
                    m.addAction(T("Rename category…"),
                                lambda *_: self.cat_rename_requested.emit(cat))
                    m.addAction(T("Delete category"),
                                lambda *_: self.cat_delete_requested.emit(cat))
                m.addAction(T("Clear list"), lambda *_: self.clear_requested.emit())
            m.addSeparator()
        else:
            m.addAction(T("New category…"),
                        lambda *_: self.cat_new_requested.emit())
            m.addSeparator()
        m.addAction(T("Add video files"), lambda *_: self.add_requested.emit())
        m.addAction(T("Open URL…"), lambda *_: self.url_requested.emit())
        m.exec(self.list.mapToGlobal(pos))

    def eventFilter(self, obj, e) -> bool:
        if obj is self.list and e.type() == QEvent.KeyPress:
            if e.key() == Qt.Key_Delete:
                self.remove_selected()
                return True
            if e.key() in (Qt.Key_Return, Qt.Key_Enter):
                p = self.current_path()
                if p:
                    self.activated.emit(p)
                return True
        return super().eventFilter(obj, e)
