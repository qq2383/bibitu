"""主窗口。

当前形态（2026-12-10）：**顶栏（插件按钮 + 设置齿轮）+ 内容页 + 底栏**。

壳自己**不摆侧栏** —— 主窗口的左侧栏是图库页自己建的，跟 bibitu_old 的
gallery.py 对齐（那边侧栏放「位置 / 文件夹」，是页面内部的控件）。壳只保留
页面栈；页数 > 1 时顶栏下面会长出一条横向切换条，只有一页时不出现。

齿轮菜单的主体在外观与语言：主题 4 套 + 语言（跟系统 / 已装的语言包）。
菜单内容由 app.menus.SETTINGS_MENU 驱动 —— 本窗口只注册自己的固定项
（appearance 分区 + 「设置…」），业务模块往 top / main 分区注入，不用改这里。
选完立刻生效，不用重启。

窗口行为（沿用重构前的约定）：
    · 启动就显示，不缩在托盘里
    · 关窗口 = 收进托盘，不退出；退出只在托盘菜单里
    · 第一次打开在屏幕正中（优先鼠标所在那块屏）
    · 位置和大小记在 settings.json，下次原样回来
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMenu,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import i18n, settings
from .config import CFG
from . import theme as th
from .api import BAR, PAGES
from .dwm import apply_dark_titlebar
from .i18n import AUTO, T
from .icons import app_icon, gear_icon
from .menus import SETTINGS_MENU, destroy
from .paths import log


def _val(v):
    """值或取值函数。"""
    return v() if callable(v) else v


def _is_dark(color: str) -> bool:
    return QColor(color).lightness() < 128


class MainWindow(QWidget):
    """主界面。只负责长相和交互，不认识托盘、不认识截图模块。"""

    theme_selected = Signal(str)
    language_selected = Signal(str)
    settings_requested = Signal()
    exit_requested = Signal()      # close_to_tray=False 的 app：关窗即退出

    def __init__(self, palette: th.Palette) -> None:
        super().__init__()
        self.palette = palette
        self.setObjectName("main")
        self.setWindowTitle(T(CFG.title or CFG.name))
        self.setWindowIcon(app_icon())
        self.setMinimumSize(880, 560)
        self.setStyleSheet(th.qss(palette))

        self._centered = False
        self.quitting = False
        self._page_index: dict[str, QWidget] = {}     # 插件页 key -> widget
        self._tab_group: QButtonGroup | None = None

        self._register_defaults()
        self._restore_geometry()

        # 壳不摆侧栏：主窗口的左侧栏属于图库页自己（跟 bibitu_old 的 gallery
        # 对齐 —— 那边侧栏是「位置 / 文件夹」，是在页面里面建的）。壳只管
        # 顶栏、页面栈、底栏三段。
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_topbar())
        root.addWidget(self._build_content(), 1)
        root.addWidget(self._build_footbar())

        self.rebuild_bar()
        self.sync_pages()

    # ------------------------------------------------------------ 顶栏
    def _build_topbar(self) -> QWidget:
        top = QWidget(self)
        top.setObjectName("topbar")
        top.setFixedHeight(48)

        h = QHBoxLayout(top)
        h.setContentsMargins(12, 8, 16, 8)
        h.setSpacing(8)

        # 左区 / 右区是插件的落点，重建顶栏时清空重填
        self._bar_left = QWidget(top)
        self._left_lay = QHBoxLayout(self._bar_left)
        self._left_lay.setContentsMargins(0, 0, 0, 0)
        self._left_lay.setSpacing(4)
        h.addWidget(self._bar_left)

        h.addStretch(1)

        self._bar_right = QWidget(top)
        self._right_lay = QHBoxLayout(self._bar_right)
        self._right_lay.setContentsMargins(0, 0, 0, 0)
        self._right_lay.setSpacing(4)
        h.addWidget(self._bar_right)

        cog = QPushButton(top)
        cog.setObjectName("iconbtn")
        cog.setIcon(gear_icon(self.palette.icon, 22))
        cog.setIconSize(QSize(22, 22))
        cog.setFixedSize(36, 32)
        cog.setCursor(Qt.PointingHandCursor)
        cog.setFocusPolicy(Qt.NoFocus)
        cog.setToolTip(T("Settings"))
        cog.clicked.connect(self._open_settings_menu)
        h.addWidget(cog)
        self.btn_settings = cog

        return top

    # ------------------------------------------------------------ 顶栏按钮
    def rebuild_bar(self) -> None:
        """按注册表重建顶栏按钮。跟托盘菜单同一个思路：每次整表读一遍，
        所以插件什么时候注册都行，切语言/切主题后调一次就全刷了。"""
        for lay in (self._left_lay, self._right_lay):
            while lay.count():
                w = lay.takeAt(0).widget()
                if w is not None:
                    destroy(w)      # 立即销毁，不留「已摘布局但还在父窗口里」的残影

        for item in BAR.items():
            host = self._bar_left if item.section == "left" else self._bar_right
            try:
                btn = self._make_bar_button(host, item)
            except Exception as e:
                log(f"顶栏按钮 {item.key} 建不出来: {e}")
                continue
            (self._left_lay if item.section == "left" else self._right_lay).addWidget(btn)

    def _make_bar_button(self, parent: QWidget, item) -> QToolButton:
        b = QToolButton(parent)
        b.setObjectName("barbtn")
        b.setCursor(Qt.PointingHandCursor)
        b.setFocusPolicy(Qt.NoFocus)

        ic = _val(item.icon) if item.icon is not None else None
        if isinstance(ic, QIcon) and not ic.isNull():
            b.setIcon(ic)
            # 24 而不是 18：顶栏是主入口，18 的细线在深色底上不够跳（用户提的）。
            # 顶栏 48 高、上下各 8 边距，剩 32 装得下 24 的图标，上下各留 4
            b.setIconSize(QSize(24, 24))
            b.setFixedSize(36, 32)
            b.setToolTip(str(_val(item.text)))
        else:
            b.setText(str(_val(item.text)))
            b.setFixedHeight(32)
            b.setToolButtonStyle(Qt.ToolButtonTextOnly)

        if item.enabled is not None:
            b.setEnabled(bool(_val(item.enabled)))

        b.clicked.connect(lambda _=False, cb=item.callback: cb())
        return b

    # ------------------------------------------------------------ 设置菜单
    def _register_defaults(self) -> None:
        """宿主固定项：外观（主题/语言）+ 「设置…」。key 带 app. 前缀，
        业务模块别覆盖；其余位置（top / main）留给业务注入。"""
        SETTINGS_MENU.add(
            lambda: T("Settings…"), self.settings_requested.emit,
            key="app.settings", section="bottom", order=10,
        )

    def _register_appearance(self) -> None:
        """主题与语言每次现建：已装的语言包可能变，勾选态也会变。"""
        SETTINGS_MENU.clear("appearance")

        themes = SETTINGS_MENU.add_menu(
            lambda: T("Theme"), key="app.theme", section="appearance", order=10
        )
        for tid, pal in th.THEMES.items():
            themes.add(
                lambda p=pal: T(p.name),
                lambda t=tid: self.theme_selected.emit(t),
                key=f"theme.{tid}",
                checkable=True,
                group="theme",
                checked=lambda t=tid: settings.load()["theme"] == t,
            )

        langs = SETTINGS_MENU.add_menu(
            lambda: T("Language"), key="app.lang", section="appearance", order=20
        )
        langs.add(
            lambda: T("Follow system"),
            lambda: self.language_selected.emit(AUTO),
            key="lang.auto",
            order=0,
            checkable=True,
            group="lang",
            checked=lambda: settings.load()["language"] == AUTO,
        )
        # 已装的语言包；源语言也列上，勾选态才完整
        for i, (code, name) in enumerate(i18n.languages().items(), start=1):
            langs.add(
                name,
                lambda c=code: self.language_selected.emit(c),
                key=f"lang.{code}",
                order=i,
                checkable=True,
                group="lang",
                checked=lambda c=code: settings.load()["language"] == c,
            )

    def _open_settings_menu(self) -> None:
        """齿轮点开的菜单。每次现建：外观两项勾选态会变，业务注入项也可能变。"""
        self._register_appearance()

        m = QMenu(self)
        SETTINGS_MENU.fill(m)

        pos = self.btn_settings.mapToGlobal(
            QPoint(self.btn_settings.width() - 8, self.btn_settings.height() + 4)
        )
        m.exec(pos)
        m.deleteLater()      # 每次点都现建，不删会在窗口下面越堆越多

    # ------------------------------------------------------------ 内容区
    def _build_content(self) -> QWidget:
        """内容区 = 一条页面切换条 + 一个页面栈。

        栈里的 0 号是内置空页（就是原来那块空图墙）。插件页从 1 号往后加。
        切换条只在插件页 ≥ 2 时出现 —— 只有一页时它是多余的。
        """
        wrap = QWidget(self)
        wrap.setObjectName("content")
        v = QVBoxLayout(wrap)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self.tabbar = QWidget(wrap)
        self.tabbar.setObjectName("tabbar")
        self.tabbar.setFixedHeight(36)
        self._tab_lay = QHBoxLayout(self.tabbar)
        self._tab_lay.setContentsMargins(12, 4, 12, 4)
        self._tab_lay.setSpacing(4)
        self.tabbar.hide()
        v.addWidget(self.tabbar)

        self.stack = QStackedWidget(wrap)
        self.stack.setObjectName("stack")

        # 内置空页：没有插件接管内容时就是它，也是「图库」将来的落点
        self.grid = QListWidget(self.stack)
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setSpacing(4)
        self.grid.setWordWrap(False)
        self.grid.setUniformItemSizes(True)
        self.grid.setSelectionMode(QListWidget.ExtendedSelection)
        self.grid.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.stack.addWidget(self.grid)

        v.addWidget(self.stack, 1)
        return wrap

    def sync_pages(self) -> None:
        """把页面注册表同步到页面栈：新 key 建页，消失的 key 拆页。

        增量而不是全量重建 —— 页里有状态（滚动位置、选中项），重建就没了。
        """
        items = PAGES.items()
        living = {it.key for it in items}

        for key in list(self._page_index):
            if key in living:
                continue
            w = self._page_index.pop(key)
            self.stack.removeWidget(w)
            destroy(w)

        for it in items:
            if it.key in self._page_index:
                continue
            try:
                w = it.factory()
            except Exception as e:
                log(f"页面 {it.key} 创建失败: {e}")
                continue
            if not isinstance(w, QWidget):
                log(f"页面 {it.key} 的工厂没返回 QWidget，跳过")
                continue
            self._page_index[it.key] = w
            self.stack.addWidget(w)

        self._ensure_current(items)
        self._rebuild_tabs(items)

    def _rebuild_tabs(self, items=None) -> None:
        items = PAGES.items() if items is None else items

        while self._tab_lay.count():
            w = self._tab_lay.takeAt(0).widget()
            if w is not None:
                destroy(w)
        if self._tab_group is not None:
            destroy(self._tab_group)     # destroy 之后必须置空，别留悬空引用
            self._tab_group = None

        self._tab_group = QButtonGroup(self.tabbar)
        self._tab_group.setExclusive(True)

        cur = self.stack.currentWidget()
        for it in items:
            b = QPushButton(str(_val(it.title)), self.tabbar)
            b.setObjectName("tab")
            b.setCheckable(True)
            b.setFixedHeight(28)
            b.setProperty("page_key", it.key)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, k=it.key: self.set_page(k))
            self._tab_group.addButton(b)
            self._tab_lay.addWidget(b)
            if self._page_index.get(it.key) is cur:
                b.setChecked(True)

        self._tab_lay.addStretch(1)
        self.tabbar.setVisible(len(items) > 1)

    def set_page(self, key: str) -> None:
        w = self._page_index.get(key)
        if w is None:
            return
        self.stack.setCurrentWidget(w)
        settings.update(page=key)
        for b in self.tabbar.findChildren(QPushButton):
            if b.property("page_key") == key:
                b.setChecked(True)

    def _ensure_current(self, items=None) -> None:
        """挑一个当前页：当前的有效就留着，否则用记住的，再否则第一个插件页。"""
        items = PAGES.items() if items is None else items
        cur = self.stack.currentWidget()
        if cur is not None and cur is not self.grid and cur in self._page_index.values():
            return

        want = str(settings.load().get("page") or "")
        if want in self._page_index:
            self.stack.setCurrentWidget(self._page_index[want])
            return

        if items:
            w = self._page_index.get(items[0].key)
            if w is not None:
                self.stack.setCurrentWidget(w)
                return

        self.stack.setCurrentWidget(self.grid)

    # ------------------------------------------------------------ 底栏
    def _build_footbar(self) -> QWidget:
        foot = QWidget(self)
        foot.setObjectName("footbar")
        foot.setFixedHeight(32)

        h = QHBoxLayout(foot)
        h.setContentsMargins(14, 0, 14, 0)
        h.setSpacing(8)

        self.lb_status = QLabel(T("Ready"), foot)
        self.lb_status.setObjectName("status")
        h.addWidget(self.lb_status, 1)

        ver = QLabel(f"v{CFG.version}", foot)
        ver.setObjectName("version")
        h.addWidget(ver)
        return foot

    def set_status(self, text: str) -> None:
        self.lb_status.setText(text)

    # ------------------------------------------------------------ 主题 / 语言
    def apply_theme(self, palette: th.Palette) -> None:
        self.palette = palette
        self.setStyleSheet(th.qss(palette))
        self.btn_settings.setIcon(gear_icon(palette.icon, 22))
        apply_dark_titlebar(self, dark=_is_dark(palette.bg))
        self.rebuild_bar()      # 插件按钮的图标按新配色重取

    def retranslate(self) -> None:
        """切语言后刷新本窗口的文字。已经建好的控件文字改不了，只能重设。"""
        # 标题也算「文字」：manifest 里的 title 是英文原文，译文在语言包里，
        # 切语言不重设的话，英文界面会一直挂着中文标题
        self.setWindowTitle(T(CFG.title or CFG.name))
        self.btn_settings.setToolTip(T("Settings"))
        self.lb_status.setText(T("Ready"))
        self.rebuild_bar()
        self._rebuild_tabs()

    # ------------------------------------------------------------ 入口
    def pick_folder(self) -> str:
        """选一个文件夹（给「打开…」或后续图库用）。取消返回空串。"""
        return QFileDialog.getExistingDirectory(self, T("Choose a folder"), "")

    # ------------------------------------------------------------ 几何
    def _restore_geometry(self) -> None:
        c = settings.load()
        self.resize(max(880, int(c["main_w"])), max(560, int(c["main_h"])))
        x, y = int(c["main_x"]), int(c["main_y"])
        if x < 0 or y < 0:
            # 从没记过位置 → 显示时居中，不交给窗口管理器（它给的默认位置像没摆好）
            return

        # 上次的位置落在哪块屏就还给哪块屏（副屏在主屏左边时 x 是负数，
        # 直接按主屏夹取会把窗口拽回主屏）
        if any(s.availableGeometry().contains(QPoint(x, y)) for s in QGuiApplication.screens()):
            self.move(x, y)
            return

        # 屏幕换过 / 副屏拔了 → 夹回主屏可见范围
        g = QGuiApplication.primaryScreen().availableGeometry()
        x = min(max(x, g.left() - 200), g.right() - 240)
        y = min(max(y, g.top()), g.bottom() - 160)
        self.move(x, y)

    def _center_on_screen(self) -> None:
        """按外框居中（move 摆的是客户区，用客户区算会偏下十几像素）。"""
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if scr is None:
            return
        g = scr.availableGeometry()
        fg = self.frameGeometry()
        self.move(
            g.left() + (g.width() - fg.width()) // 2,
            g.top() + (g.height() - fg.height()) // 2,
        )

    def _save_geometry(self) -> None:
        g = self.geometry()
        settings.update(main_x=g.x(), main_y=g.y(), main_w=g.width(), main_h=g.height())

    # ------------------------------------------------------------ 事件
    def showEvent(self, e):
        super().showEvent(e)
        if not self._centered:
            self._centered = True
            apply_dark_titlebar(self, dark=_is_dark(self.palette.bg))
            if settings.load()["main_x"] < 0:
                # show 之前 frameGeometry() 还没有边框，按它居中会偏下十几像素；
                # 再补一次（此时外框已经是真实尺寸）
                self._center_on_screen()
                QTimer.singleShot(0, self._center_on_screen)

    def closeEvent(self, e):
        """关窗行为按 manifest 分两种：

        截图/图库那类常驻型（close_to_tray=True）收进托盘，进程留着；
        播放器那类窗口型（False）直接退出 —— 一个播放器藏在托盘里没有意义。
        """
        self._save_geometry()
        if CFG.close_to_tray:
            e.ignore()
            self.hide()
            if not self.quitting:
                log("主窗口收进托盘")
            return
        self.quitting = True
        e.accept()
        self.exit_requested.emit()

    def show_main(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
