# -*- coding: utf-8 -*-
"""播放器左边的列表：拖进来的片子排成一列，双击就播。

只做「视图」：真正的列表是 PlayerWindow.paths，这里通过 set_items() 同步。
反过来，这里发生的动作（点了某一项、删了某一项）都发信号回去，由窗口改
paths 并落盘 —— 两处各存一份列表迟早对不上。

自然排序：`第2集` 排在 `第10集` 前面。`sorted()` 的字典序会把 10 塞到 2 前面，
看剧的时候能气死人。按「目录 + 数字段拆开比」排，同目录的才比较，跨目录
保持各目录自己的顺序。

时长：QMediaPlayer 探测出来的，放后台一个一个问，问到一条填一条。
探测失败 / 超时就不显示，绝不为了一个「4:56」把列表卡住。
"""

from __future__ import annotations

import os
import re

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMenu, QPushButton, QVBoxLayout, QWidget,
)

from core.i18n import T
from core.mediafile import display_name, fmt_time, is_url

PANEL_W = 240            # 列表宽度。再宽就挤播放区了，再窄片名全是省略号
PROBE_MAX = 200          # 列表超过这个数就不探测时长了（几百次 setSource 太久）
PROBE_TIMEOUT_MS = 1800  # 单个文件等不到时长就跳过，不让一个坏文件卡住整队


def natural_key(path: str):
    """排序键：(目录, [文字/数字交替段])。数字段按数值比。"""
    p = path.replace("\\", "/")
    d, _, name = p.rpartition("/")
    stem = os.path.splitext(name)[0].casefold()
    parts = [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", stem)]
    return (d.casefold(), parts)


def sort_paths(paths) -> list[str]:
    return sorted(paths, key=natural_key)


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


class PlaylistPanel(QWidget):
    """左侧列表 + 顶部「标题 / ＋」。动作全部发给窗口处理。"""

    activated = Signal(int)          # 用户点了第 i 项 / 按了回车
    add_requested = Signal()
    url_requested = Signal()         # 打开链接（m3u8 / 直链）
    remove_requested = Signal(list)  # 要删掉的行号（升序）
    clear_requested = Signal()

    def __init__(self, pal, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("vpanel")
        self.setFixedWidth(PANEL_W)
        self._pal = pal
        self._durs: dict[str, int] = {}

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
        self.btn_add.setToolTip(T("Add video files"))
        self.btn_add.clicked.connect(lambda *_: self.add_requested.emit())
        h.addWidget(self.btn_add)
        v.addWidget(head)

        self.list = QListWidget(self)
        self.list.setObjectName("vplist")
        self.list.setFrameShape(QListWidget.NoFrame)
        self.list.setFocusPolicy(Qt.StrongFocus)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setUniformItemSizes(True)
        self.list.setSpacing(1)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.itemClicked.connect(self._on_click)
        self.list.installEventFilter(self)
        v.addWidget(self.list, 1)

        self._paint()

    # ------------------------------------------------------------ 外观
    def _paint(self) -> None:
        p = self._pal
        self.setStyleSheet(
            f"#vpanel{{background:{p.panel};border-right:1px solid {p.line};}}"
            f"#vphead{{background:{p.panel};border-bottom:1px solid {p.line};}}"
            f"QLabel#vptitle{{color:{p.muted};font-size:12px;"
            "font-family:'Microsoft YaHei';}"
            f"QPushButton#vpadd{{background:transparent;border:none;"
            f"color:{p.muted};font-size:15px;}}"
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
    def set_items(self, paths, idx: int = 0) -> None:
        """整份换掉。时长只保留还在列表里的，避免字典无限长。"""
        self.list.blockSignals(True)
        self.list.clear()
        for i, p in enumerate(paths):
            it = QListWidgetItem(self._label(i, p))
            it.setData(Qt.UserRole, p)
            it.setSizeHint(QSize(0, 29))
            it.setToolTip(self._tip(p))
            self.list.addItem(it)
        self.list.blockSignals(False)
        self._durs = {p: d for p, d in self._durs.items() if p in set(paths)}
        self.set_current(idx)
        self._start_probe(paths)

    def set_current(self, idx: int) -> None:
        """高亮「正在播的那一行」，并给它一个 ▶ 前缀。"""
        n = self.list.count()
        for i in range(n):
            it = self.list.item(i)
            p = it.data(Qt.UserRole)
            it.setText(self._label(i, p, playing=(i == idx)))
        if 0 <= idx < n:
            self.list.blockSignals(True)
            self.list.setCurrentRow(idx)
            self.list.blockSignals(False)
            self.list.scrollToItem(self.list.item(idx),
                                   QAbstractItemView.EnsureVisible)

    def count(self) -> int:
        return self.list.count()

    def shutdown(self) -> None:
        """关窗前收摊：探测队列还在跑的话，窗口没了它还在 setSource。"""
        self._prober.stop()

    def selected_rows(self) -> list[int]:
        return [i.row() for i in self.list.selectedItems()]

    def current_row(self) -> int:
        return self.list.currentRow()

    def remove_selected(self) -> None:
        rows = sorted(self.selected_rows())
        if rows:
            self.remove_requested.emit(rows)

    # ------------------------------------------------------------ 文案
    def _label(self, i: int, path: str, playing: bool = False) -> str:
        # 本地文件去掉后缀（片名里带 .mp4 太吵）；URL 保留 —— 一串
        # `.../index.m3u8` 剥完只剩「index」，好几十条全长一样，没法认
        name = display_name(path)
        stem = name if is_url(path) else os.path.splitext(name)[0]
        head = f"{i + 1:02d}  " if i < 100 else f"{i + 1}  "
        mark = "▶ " if playing else ""
        # 时长放尾巴上，右对齐做不到（单列纯文本），拿来当「这片多长」的参考够了
        d = self._durs.get(path, 0)
        tail = f"   {fmt_time(d)}" if d > 0 else ""
        return f"{mark}{head}{stem}{tail}"

    def _tip(self, path: str) -> str:
        d = self._durs.get(path, 0)
        return f"{path}\n{fmt_time(d)}" if d > 0 else path

    def _start_probe(self, paths) -> None:
        self._prober.stop()
        todo = [p for p in paths if p not in self._durs]
        if todo:
            self._prober.start(todo)

    def _on_dur(self, path: str, ms: int) -> None:
        self._durs[path] = ms
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(Qt.UserRole) == path:
                it.setText(self._label(i, path, playing=(i == self.list.currentRow())))
                it.setToolTip(self._tip(path))
                break

    # ------------------------------------------------------------ 交互
    def _on_click(self, it: QListWidgetItem) -> None:
        self.activated.emit(self.list.row(it))

    def _menu(self, pos) -> None:
        it = self.list.itemAt(pos)
        m = QMenu(self)
        if it is not None:
            row = self.list.row(it)
            m.addAction(T("Play this one"), lambda *_: self.activated.emit(row))
            m.addAction(T("Remove from list"), self.remove_selected)
            m.addSeparator()
        m.addAction(T("Add video files"), lambda *_: self.add_requested.emit())
        m.addAction(T("Open URL…"), lambda *_: self.url_requested.emit())
        m.addAction(T("Clear list"), lambda *_: self.clear_requested.emit())
        m.exec(self.list.mapToGlobal(pos))

    def eventFilter(self, obj, e) -> bool:
        if obj is self.list and e.type() == QEvent.KeyPress:
            if e.key() == Qt.Key_Delete:
                self.remove_selected()
                return True
            if e.key() in (Qt.Key_Return, Qt.Key_Enter):
                r = self.current_row()
                if r >= 0:
                    self.activated.emit(r)
                return True
        return super().eventFilter(obj, e)
