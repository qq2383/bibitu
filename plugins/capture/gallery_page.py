"""图库页：主界面的默认内容。

左边栏是照 bibitu_old 的 gallery.py 搬的 —— 用户明确说「对齐旧的，不要创新」，
所以这里不重新设计：**「位置 / 文件夹」两组的 240px 竖栏**，条目、宽度、间距
都按旧版来。

    位置     最近截图 / 全部图片 / 视频（筛选，可选中）
    文件夹   Bibitu 存档 / 桌面 / 下载 / 图片（存在才列）+ 本次手动加的目录
    底部     + 添加文件夹

右边是缩略图网格，格宽按可用宽度**均分**（旧版 _cell_size 的做法）——
左栏吃掉 240 之后，写死格宽会让最右边露半截格子。

双击图片走 viewer.ImageWindow（和顶栏「打开」同一个窗口），不是系统看图：
截图工具双击一张图，八成是想接着标两笔、或者复制走。双击视频进内置播放器
（video.VideoWindow），同目录的视频一起排上，用 ‹ › 翻 —— 不用跳到系统播放器
再等它慢慢起。

刷新时机：截图收尾时由 plugin 调 refresh()，不用定时器轮询磁盘。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.i18n import T
from core.paths import log

from . import settings as S
from .media import VIDEO_EXTS

# media 插件发布的服务名。写死在两处（发布方 / 使用方），所以只放一行常量，
# 改名字时 grep 得到
MEDIA_OPEN = "media.open_video"

MAX_ITEMS = 300
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
EXTS = IMAGE_EXTS + VIDEO_EXTS
_THUMB = 160

# 缩略图三档。太小文件名挤成一团，太大一屏放不下几张 —— 三档够用，
# 再多用户也分不出区别
SIZES = (110, 160, 220)

# 旧版侧栏就是这个宽度，不改 —— 改了「位置 / 文件夹」两组的换行位置
# 会跟旧版对不上，用户一眼能看出来
NAV_W = 240


def sort_names(names: list[str], d: str, mode: str) -> list[str]:
    """按模式排文件名。

    排的是磁盘上的真实属性（mtime / 大小 / 文件名），不是内存里的缩略图顺序 ——
    用户在资源管理器里挪动过文件，回到这里也得对得上。取属性失败的（文件刚被
    删掉、被占用）排到末尾，不让一个坏文件把整页排序搞崩。
    """
    far = -1 if mode.endswith("desc") else 2**62

    def safe(fn):
        def key(n: str):
            try:
                return fn(os.path.join(d, n))
            except OSError:
                return far
        return key

    if mode.startswith("date"):
        k, rev = safe(os.path.getmtime), mode.endswith("desc")
    elif mode.startswith("size"):
        k, rev = safe(os.path.getsize), mode.endswith("desc")
    else:
        k, rev = (lambda n: n.casefold()), mode.endswith("desc")
    return sorted(names, key=k, reverse=rev)


def _index_of(paths: list[str], p: str) -> int:
    """在列表里找下标。找不到（刚被删/被重命名）就当第一张。"""
    try:
        return paths.index(p)
    except ValueError:
        return 0


def _count_text(n_img: int, n_vid: int) -> str:
    """纯图片时保持老文案「3 张」—— 跟旧版一致，别改成「3 个文件」。"""
    if not n_vid:
        return T("{n} items").format(n=n_img)
    if not n_img:
        return T("{n} videos").format(n=n_vid)
    return T("{a} images + {b} videos").format(a=n_img, b=n_vid)


def _video_icon(size: int) -> QIcon:
    """视频没有缩略图就画一个：圆角深底 + 播放三角。

    取首帧要拉 FFmpeg 解码，一屏几十个视频会让图库打开慢好几秒 —— 老
    gallery.py 真这么干过。截图工具的图库以图片为主，视频给个能认的标记
    就够了，点开才是正片。
    """
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QPainter, QPainterPath

    # 16:10，和常见图片缩略图的高度接近 —— 方块的话会把文件名挤出格子，
    # 视频条目就变成「只有一块播放键、没有名字」，看着像坏了
    w, h = size, int(size * 0.625)
    pm = QPixmap(w, h)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(38, 38, 46))
    p.drawRoundedRect(0, 0, w, h, w // 14, w // 14)
    p.setBrush(QColor(226, 232, 240))
    cx, cy, r = w * 0.5, h * 0.5, h * 0.22
    tri = QPainterPath(QPointF(cx - r * 0.55, cy - r))
    tri.lineTo(cx + r * 0.85, cy)
    tri.lineTo(cx - r * 0.55, cy + r)
    tri.closeSubpath()
    p.drawPath(tri)
    p.end()
    return QIcon(pm)


def _trash(path: str) -> bool:
    """扔进回收站。直接 os.remove 是不可逆的，截图工具不该有这种按钮。"""
    try:
        SHFileOperationW = ctypes.windll.shell32.SHFileOperationW
    except Exception:
        return False

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    # 双 \0 结尾才算列表结束，少一个就删不掉
    op.pFrom = os.path.abspath(path) + "\0\0"
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION
    return SHFileOperationW(ctypes.byref(op)) == 0


class GalleryPage(QWidget):
    """最近截图。壳把它塞进页面栈，切走再切回来还是同一个实例。"""

    def __init__(self, api) -> None:
        super().__init__()
        self.api = api
        self._thumb = int(S.load().get("gallery_thumb", _THUMB) or _THUMB)

        # 跟着存档目录走，还是手动指定了某个文件夹（旧版的 _fixed_dir）：
        # 手动指定之后刷新就别再读设置，否则刷一次就跳回存档目录
        self._dir = S.save_dir()
        self._fixed_dir = False
        self._filter = "all"                 # all / image / video
        # 用户在左栏自己加的目录，存在 capture.json 的 gallery_dirs 里
        self._extra_dirs = [
            (os.path.basename(str(p).rstrip("\\/")) or str(p), str(p))
            for p in S.load().get("gallery_dirs", [])
        ]
        self._grid_sz = None                 # 上次算的格子尺寸，避免自己喂自己

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_nav())

        # 网格贴着侧栏右边，不额外留边 —— 旧版就是靠 QSS 的 padding: 6px，
        # 外面再包一层 18px 的边距，缩略图会整体往里缩，跟旧版位置对不上
        right = QWidget(self)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)

        self.list = QListWidget(right)
        self.list.setViewMode(QListView.IconMode)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setMovement(QListView.Static)
        self.list.setSpacing(4)
        self.list.setUniformItemSizes(True)
        self.list.setWordWrap(False)
        self.list.setSelectionMode(QListWidget.ExtendedSelection)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.itemDoubleClicked.connect(self._open_item)
        rv.addWidget(self.list, 1)
        root.addWidget(right, 1)

        self._apply_thumb()

        self._on_theme = lambda _p: self._restyle()
        api.on_theme_changed(self._on_theme)
        # 左栏是建的时候把 T() 结果写死在按钮上的，切语言不会自己变 ——
        # 壳只负责它自己的控件，页面得自己重建
        self._on_lang = lambda _c: self._retranslate()
        api.on_language_changed(self._on_lang)
        self._restyle()
        self.refresh()

        # 首帧的视口宽度要等布局跑完才准，早算会按 0 宽排出单列
        QTimer.singleShot(0, self._apply_grid)

    # ------------------------------------------------------------------ 左栏
    def _build_nav(self) -> QWidget:
        """左侧栏。结构、宽度、间距、条目顺序全部照 bibitu_old 的 _build_nav。"""
        nav = QWidget(self)
        nav.setObjectName("nav")
        nav.setFixedWidth(NAV_W)
        self.nav = nav

        nv = QVBoxLayout(nav)
        nv.setContentsMargins(12, 14, 12, 14)
        nv.setSpacing(2)

        self._nav_titles = []       # (原文, QLabel)，切语言时按原文重翻

        def title(text, first=False):
            # 分组之间留一道空气，否则三组挤成一张清单
            if not first:
                nv.addSpacing(12)
            lb = QLabel(T(text), nav)
            lb.setObjectName("navtitle")
            nv.addWidget(lb)
            self._nav_titles.append((text, lb))

        title("Places", first=True)
        # 「全部」= 图片 + 视频一起看（原来叫「最近截图」，其实不分类型）；
        # 「图片」只要图。旧名字会让人以为这里只管截图，连录的屏都找不到
        self._filter_keys = {"all": "All", "image": "Images", "video": "Videos"}
        # 位置三行和下面文件夹行共用**一个**独家组：左栏是一个导航列，
        # 任何时候只有一行亮着才符合直觉。分开两个组会出现「全部」和
        #「Bibitu 存档」同时高亮，看着像两个选项一起选中
        self._nav_group = QButtonGroup(nav)
        self._nav_group.setExclusive(True)
        self._nav_btns = {}
        for fid, text in self._filter_keys.items():
            b = QPushButton(T(text), nav)
            b.setObjectName("navitem")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, f=fid: self.set_filter(f))
            nv.addWidget(b)
            self._nav_group.addButton(b)
            self._nav_btns[fid] = b
        self._nav_btns["all"].setChecked(True)

        title("Folder")
        self._nav_dirs = []
        holder = QWidget(nav)
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(2)
        nv.addWidget(holder)
        self._nav_dir_box = hl
        self._rebuild_dir_list()

        nv.addStretch(1)
        nv.addSpacing(6)
        add = QPushButton(T("+ Add folder"), nav)
        add.setObjectName("navadd")
        add.setCursor(Qt.PointingHandCursor)
        add.setFocusPolicy(Qt.NoFocus)
        add.clicked.connect(self._add_folder)
        nv.addWidget(add)
        self._nav_add = add
        return nav

    def _retranslate(self) -> None:
        """切语言后重翻左栏。文件夹名是 T() 过再存的，得整列重建。"""
        for key, lb in self._nav_titles:
            lb.setText(T(key))
        for fid, b in self._nav_btns.items():
            b.setText(T(self._filter_keys[fid]))
        self._nav_add.setText(T("+ Add folder"))
        self._rebuild_dir_list()
        self.refresh()

    def _folder_candidates(self):
        """固定几个常用位置，不扫注册表也不枚举磁盘。存在才列。"""
        home = os.path.expanduser("~")
        out = [(T("Bibitu archive"), S.save_dir())]
        # Pictures 目录叫「图片文件夹」：位置组里也有个「图片」，两个都叫
        # 图片时分不清哪个是筛类型、哪个是具体目录
        for label, sub in (("Desktop", "Desktop"), ("Downloads", "Downloads"),
                           ("Pictures folder", "Pictures")):
            p = os.path.join(home, sub)
            if os.path.isdir(p):
                out.append((T(label), p))
        return out

    def _save_dirs(self) -> None:
        """把用户加的目录写进 capture.json。只存路径，名字每次按 basename 现取
        —— 存名字的话改了文件夹名左栏还挂着旧名字。"""
        cfg = S.load()
        cfg["gallery_dirs"] = [p for _, p in self._extra_dirs]
        S.save(cfg)

    def _forget_dir(self, path: str) -> None:
        """从自定义目录里摘掉一条。当前正停在这个目录就退回存档目录 ——
        不然左栏没这行了，内容却还留在那，看着像卡住。"""
        self._extra_dirs = [
            (n, p) for n, p in self._extra_dirs
            if os.path.normcase(os.path.abspath(p)) != os.path.normcase(os.path.abspath(path))
        ]
        self._save_dirs()
        same = (os.path.normcase(os.path.abspath(self._dir))
                == os.path.normcase(os.path.abspath(path)))
        if same:
            # 正停在这个目录上：退回存档目录，顺便把位置行点亮 ——
            # 不然这一行没了、位置组又是灭的，左栏整片没有一个选中
            self._fixed_dir = False
            self._nav_btns[self._filter].setChecked(True)
        self._rebuild_dir_list()
        self.refresh()
        self.api.status(T("Removed from the sidebar: {name}").format(
            name=os.path.basename(path.rstrip("\\/")) or path))

    def _rebuild_dir_list(self) -> None:
        """重建左栏的文件夹列表。固定项在前，用户自己加的排在后面 ——
        加的写进设置，下次打开还在；右键能摘掉。"""
        box = self._nav_dir_box
        while box.count():
            w = box.takeAt(0).widget()
            if w is not None:
                self._nav_group.removeButton(w)
                # 先摘父再排销毁：deleteLater 要等回到事件循环才真删，
                # 这段空窗里旧行还挂在 holder 上、会画在 (0,0) 闪一下
                w.setParent(None)
                w.deleteLater()
        self._nav_dirs = self._folder_candidates() + list(self._extra_dirs)

        for label, path in self._nav_dirs:
            b = QPushButton(label, box.parentWidget())
            b.setObjectName("navitem")
            # 和位置组同一个 objectName、同一套 QSS，只是各管各的选中态
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(path)
            b.setProperty("dir_path", path)
            b.clicked.connect(lambda _=False, p=path: self._goto_dir(p))
            if any(os.path.normcase(os.path.abspath(p)) ==
                   os.path.normcase(os.path.abspath(path)) for _, p in self._extra_dirs):
                # 固定项不给菜单：存档/桌面这些不是「添加」进来的，
                # 给个删不掉的菜单项只会让人点两次
                b.setContextMenuPolicy(Qt.CustomContextMenu)
                b.customContextMenuRequested.connect(
                    lambda pos, p=path, btn=b: self._dir_menu(btn, p, pos))
            box.addWidget(b)
            self._nav_group.addButton(b)

        # 只有手动指定过目录才恢复高亮。跟随存档目录时位置行该亮着，
        # 这里点亮文件夹行会把「全部」挤掉
        if self._fixed_dir:
            self._sync_dir_checked()

    def _sync_dir_checked(self) -> None:
        """按当前目录点亮对应那一行。目录不在列表里就整组全灭。

        QButtonGroup 独家模式不允许把最后一个也取消，所以清空时临时关掉
        exclusivity —— 不关会留下「明明不在任何列出的目录里，却有一行亮着」。
        """
        cur = os.path.normcase(os.path.abspath(self._dir))
        g = self._nav_group
        hit = None
        for b in g.buttons():
            p = b.property("dir_path")
            if p and os.path.normcase(os.path.abspath(str(p))) == cur:
                hit = b
                break
        old = g.exclusive()
        g.setExclusive(False)
        for b in g.buttons():
            b.setChecked(b is hit)
        g.setExclusive(old)

    def _dir_menu(self, btn: QPushButton, path: str, pos) -> None:
        """自加目录的右键菜单。固定项不进这里（它们不是「添加」来的）。"""
        m = QMenu(self)
        act_del = m.addAction(T("Remove from the sidebar"))
        m.addSeparator()
        act_open = m.addAction(T("Open this folder in Explorer"))
        hit = m.exec(btn.mapToGlobal(pos))
        if hit is act_del:
            self._forget_dir(path)
        elif hit is act_open:
            try:
                os.startfile(path)
            except Exception as e:
                self.api.status(T("Can't open this folder: {path}").format(path=path))
                log(f"打开目录失败 {path}: {e}")

    def _goto_dir(self, path: str) -> None:
        if not os.path.isdir(path):
            self.api.status(T("This folder is gone: {path}").format(path=path))
            return
        self._dir = path
        self._fixed_dir = True       # 手动点了目录就不再跟随存档设置
        self._sync_dir_checked()     # 由「+ 添加文件夹」进来时按钮还没勾，这里补
        self.refresh()

    def _add_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, T("Choose a folder"), self._dir)
        if not d:
            return
        if all(os.path.abspath(p) != os.path.abspath(d) for _, p in self._nav_dirs):
            self._extra_dirs.append((os.path.basename(d) or d, d))
            self._save_dirs()            # 加一条就落一次盘，别等关闭才写
            self._rebuild_dir_list()
        self._goto_dir(d)

    def set_filter(self, fid: str) -> None:
        """位置组的筛选。勾选态手工同步 —— 旧版就没有用 QButtonGroup。"""
        if fid not in self._nav_btns:
            return
        self._filter = fid
        self._nav_btns[fid].setChecked(True)      # 独家组，别的行自动熄
        self.refresh()

    # ------------------------------------------------------------------ 内容
    def refresh(self) -> None:
        # 只有「跟随存档目录」模式才重读设置。手动指定了目录就别改它 ——
        # 否则刷新会跳到别处，删除也会落到别的文件夹里
        if not self._fixed_dir:
            self._dir = S.save_dir()
        d = self._dir
        cfg = S.load()
        try:
            names = [n for n in os.listdir(d) if n.lower().endswith(EXTS)]
        except OSError:
            names = []

        total = len(names)
        if self._filter == "image":
            names = [n for n in names if n.lower().endswith(IMAGE_EXTS)]
        elif self._filter == "video":
            names = [n for n in names if n.lower().endswith(VIDEO_EXTS)]
        names = sort_names(names, d, cfg.get("gallery_sort", "date_desc"))

        # 换缩略图档位后要重建条目（图标尺寸在 item 里定死了），
        # 但用户刚滚到一半，位置得留着
        bar = self.list.verticalScrollBar()
        pos = bar.value()

        self.list.clear()
        n_img = n_vid = 0
        for n in names[:MAX_ITEMS]:
            p = os.path.join(d, n)
            if n.lower().endswith(VIDEO_EXTS):
                icon = _video_icon(self._thumb)
                n_vid += 1
            else:
                pm = QPixmap(p)
                if pm.isNull():
                    # 解不出来的图别显示一个空框 —— 直接跳过
                    continue
                icon = QIcon(pm.scaled(
                    self._thumb, self._thumb, Qt.KeepAspectRatio, Qt.SmoothTransformation
                ))
                n_img += 1
            it = QListWidgetItem(icon, n)
            it.setData(Qt.UserRole, p)
            it.setToolTip(p)
            it.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            it.setSizeHint(self._cell())
            self.list.addItem(it)

        self._apply_grid()
        bar.setValue(pos)

        # 状态栏文案照旧版：数量 + 双击打开 + Delete 进回收站
        if not total:
            self.api.status(
                T("Nothing in this folder yet: {dir}").format(dir=d)
            )
        elif not names:
            self.api.status(
                T("Nothing under this filter — try another place on the left")
            )
        else:
            self.api.status(
                T("{count} · double-click to open · Delete moves to Recycle Bin").format(
                    count=_count_text(n_img, n_vid)
                )
            )

    # ------------------------------------------------------------------ 格子
    def _apply_thumb(self) -> None:
        """按档位算图标尺寸；格子尺寸交给 _apply_grid 按可用宽度均分。"""
        w = self._thumb
        h = int(w * 0.66)
        self.list.setIconSize(QSize(w, h))
        self._grid_sz = None
        self._apply_grid()

    def _apply_grid(self) -> None:
        """把格子宽度按列数均分。

        QListWidget 的 IconMode 不会自己算整除：窗口宽度不凑巧时最右边会
        露出半截格子、或者留下一条黑边。左栏 240 宽之后更明显，所以按
        floor(可用宽 / 基准宽) 算列数再均分。值没变就什么都不做 ——
        setGridSize 会再触发一次 resize，不挡就自己喂自己。
        """
        size = self._cell()
        if size == self._grid_sz:
            return
        self._grid_sz = size
        self.list.setGridSize(size)
        # 条目也得跟着改 sizeHint：IconMode 下文字的可排宽度按条目自己的宽度
        # 算，只改 gridSize 的话文件名还是按图标宽折行/省略（旧版这里踩过）
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it is not None:
                it.setSizeHint(size)

    def _cell(self) -> QSize:
        """一格的实际尺寸（含文字行）。宽按可用宽度均分，高 = 图标 + 两行文字。"""
        w = self._thumb
        icon_h = int(w * 0.66)
        vw = self.list.viewport().width()
        sp = self.list.spacing()
        base = w + 24
        if vw > base:
            # 缝也算进去，否则 4×(229+4)=932 装不下却排 4 列
            cols = max(1, (vw + sp) // (base + sp))
            cell_w = max(80, vw // cols - sp)
        else:
            cell_w = base
        return QSize(cell_w, icon_h + 48)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._apply_grid()

    # -------------------------------------------------------------- 顶栏用
    def set_sort(self, mode: str) -> None:
        """顶栏排序菜单选中的时候调。写进 capture.json，下次开还是这个排法。"""
        cfg = S.load()
        cfg["gallery_sort"] = mode
        S.save(cfg)
        self.refresh()

    def set_thumb(self, px: int) -> None:
        """缩略图档位。图标是当场 scale 出来的，改了必须整表重建。"""
        cfg = S.load()
        cfg["gallery_thumb"] = px
        S.save(cfg)
        self._thumb = int(px)
        self._apply_thumb()
        self.refresh()

    # ------------------------------------------------------------------ 交互
    def _path(self, it: QListWidgetItem) -> str:
        return it.data(Qt.UserRole) or ""

    def _images(self) -> list[str]:
        """当前列表里的图片路径，顺序就是屏幕上看到的顺序 ——
        看图窗口的 ‹ › 按这个顺序翻，用户不会觉得翻页跳来跳去。"""
        out = []
        for i in range(self.list.count()):
            p = self._path(self.list.item(i))
            if p and not p.lower().endswith(VIDEO_EXTS):
                out.append(p)
        return out

    def _videos(self) -> list[str]:
        """当前列表里的视频，顺序同上 —— 播放器的 ‹ › 按它翻。"""
        out = []
        for i in range(self.list.count()):
            p = self._path(self.list.item(i))
            if p and p.lower().endswith(VIDEO_EXTS):
                out.append(p)
        return out

    def _open_item(self, it: QListWidgetItem) -> None:
        p = self._path(it)
        if not p:
            return
        if p.lower().endswith(VIDEO_EXTS):
            # 同目录的视频一起交给播放器插件，双击哪个就从哪个开始播
            vids = self._videos() or [p]
            self._play(vids, _index_of(vids, p))
            return
        # 图片进内置标注窗口。整份列表一起交过去，才能在窗口里左右翻
        from .viewer import open_paths

        imgs = self._images()
        if not open_paths(imgs, self.api, index=_index_of(imgs, p)):
            self.api.status(T("Cannot open this image"))

    def _play(self, vids, index: int) -> None:
        """把视频交给 media 插件。播放器不在（插件被禁）就说人话，别静默。"""
        opener = self.api.request(MEDIA_OPEN)
        if opener is None:
            self.api.status(T("The media plugin is not loaded"))
            return
        if not opener(vids, index, self._frame):
            self.api.status(T("Cannot play this video"))

    def _frame(self, img, title: str) -> str:
        """播放器按下 Ctrl+E 时回调这里：存 PNG + 开标注窗。"""
        from .frames import save_frame

        return save_frame(img, title, self.api)

    def _open_many(self, paths) -> None:
        """右键「打开」可能一次选中好几个：图片批量进窗口，视频进播放器。"""
        imgs = [p for p in paths if not p.lower().endswith(VIDEO_EXTS)]
        vids = [p for p in paths if p.lower().endswith(VIDEO_EXTS)]
        if imgs:
            from .viewer import open_paths

            n = open_paths(imgs, self.api, index=0)
            self.api.status(T("Opened {n} images").format(n=n))
        if vids:
            self._play(vids, 0)

    def _menu(self, pos) -> None:
        items = self.list.selectedItems()
        if not items:
            return
        first = self._path(items[0])
        menu = QMenu(self)
        act_open = menu.addAction(T("Open"))
        act_annot = menu.addAction(T("Annotate"))
        act_show = menu.addAction(T("Show in folder"))
        act_copy = menu.addAction(T("Copy file path"))
        menu.addSeparator()
        act_del = menu.addAction(T("Move to Recycle Bin"))

        hit = menu.exec(self.list.mapToGlobal(pos))
        if hit is None:
            return
        if hit is act_open:
            self._open_many([self._path(i) for i in items])
        elif hit is act_annot:
            p = self._path(items[0])
            if p.lower().endswith(VIDEO_EXTS):
                self.api.status(T("Videos can't be annotated here"))
            else:
                from .viewer import open_paths

                imgs = self._images()
                open_paths(imgs, self.api, index=_index_of(imgs, p), edit=True)
        elif hit is act_show:
            self.api.status(T("Opened the folder in Explorer"))
            try:
                os.startfile(os.path.dirname(first))
            except Exception as e:
                self.api.status(str(e))
        elif hit is act_copy:
            from PySide6.QtWidgets import QApplication

            QApplication.clipboard().setText("\n".join(self._path(i) for i in items))
            self.api.status(T("Copied {n} paths").format(n=len(items)))
        elif hit is act_del:
            n = 0
            for it in items:
                if _trash(self._path(it)):
                    n += 1
            self.refresh()
            self.api.status(T("Moved {n} files to the Recycle Bin").format(n=n))

    # ------------------------------------------------------------------ 外观
    def _restyle(self) -> None:
        """左栏和网格的配色。左栏这段是旧版 gallery._QSS 里 #nav 那一节，
        色值换成 Palette 的字段（壳有 4 套主题，写死深色会在浅色主题上翻车）。"""
        p = self.api.palette
        self.nav.setStyleSheet(
            f"""
            QWidget#nav {{
                background: {p.bg};
                border-right: 1px solid {p.line};
            }}
            QLabel#navtitle {{
                color: {p.dim};
                font-size: 11px;
                padding: 0 8px 4px 10px;
            }}
            QPushButton#navitem {{
                background: transparent;
                border: none;
                border-radius: 8px;
                color: {p.muted};
                text-align: left;
                padding: 8px 10px;
                font-size: 13px;
            }}
            QPushButton#navitem:hover {{ background: {p.hover}; color: {p.text}; }}
            QPushButton#navitem:checked {{ background: {p.sel}; color: {p.sel_text}; }}
            QPushButton#navadd {{
                background: transparent;
                border: none;
                border-top: 1px solid {p.line};
                color: {p.muted};
                text-align: left;
                padding: 13px 10px 3px 10px;
                font-size: 12px;
            }}
            QPushButton#navadd:hover {{ color: {p.text}; }}
            """
        )
        self.list.setStyleSheet(
            f"""
            QListWidget {{ background: {p.bg}; border: none; outline: none; padding: 6px; }}
            QListWidget::item {{
                color: {p.text};
                border-radius: 8px;
                padding: 6px;
                font-size: 11px;
            }}
            QListWidget::item:hover {{ background: {p.hover}; }}
            QListWidget::item:selected {{ background: {p.sel}; color: {p.sel_text}; }}
            """
        )
        # 图标模式下文件名不是走 QSS 的 color，而是用 palette 的 Text ——
        # 系统 palette 是浅色系的，深色主题下文件名会变成深灰压在深底上，
        # 几乎看不见（实测 220 档特别明显）
        qp = self.list.palette()
        qp.setColor(QPalette.Text, QColor(p.text))
        qp.setColor(QPalette.HighlightedText, QColor(p.sel_text))
        self.list.setPalette(qp)
