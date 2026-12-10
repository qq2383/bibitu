"""系统托盘。

托盘只剩「打开主界面 / 设置… / 退出」三项 —— 截图入口已按要求撤掉，
以后的功能入口（截图、录屏、图库…）由业务模块往 app.menus.TRAY_MENU
里注册，不用改这个文件。

左键 = 打开主界面（不是截图）。加了主界面之后还左键截图，用户永远看不到
主界面，也就不知道图存在哪。右键 = 菜单。

菜单每次弹出前按注册表重建（aboutToShow）：文案跟语言走、勾选态现问、
条目的显隐随时生效，这里不需要维护任何 QAction 状态。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .config import CFG
from .i18n import T
from .icons import app_icon
from .menus import TRAY_MENU
from .paths import log


class Tray(QSystemTrayIcon):
    show_main_requested = Signal()
    settings_requested = Signal()
    quit_requested = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(app_icon(), parent)
        self.setToolTip(f"{CFG.name} · v{CFG.version}")

        self._register_defaults()

        self.menu = QMenu()
        self.menu.aboutToShow.connect(self.rebuild)   # 弹出前重排，状态永远最新
        self.rebuild()
        self.setContextMenu(self.menu)
        self.activated.connect(self._on_activated)
        # 是否显示由 app 按 manifest 决定，这里不自己 show

        # Qt 找不到托盘区也不报错，只是图标不显示 —— 这种情况必须写日志，
        # 否则用户会以为程序没起来
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log("警告：系统托盘不可用（图标不会显示）")

    def _register_defaults(self) -> None:
        """宿主固定项。key 带 app. 前缀，业务模块别覆盖它们。"""
        TRAY_MENU.add(
            lambda: T("Open main window"), self.show_main_requested.emit,
            key="app.open", section="main", order=10,
        )
        TRAY_MENU.add(
            lambda: T("Settings…"), self.settings_requested.emit,
            key="app.settings", section="main", order=20,
        )
        TRAY_MENU.add(
            lambda: T("Quit"), self.quit_requested.emit,
            key="app.quit", section="quit", order=10,
        )

    def rebuild(self) -> None:
        TRAY_MENU.fill(self.menu)

    def retranslate(self) -> None:
        """切语言后不用逐项 setText（每次弹出都重建），只在菜单正显示时补一刀。"""
        if not self.menu.isVisible():
            return
        self.rebuild()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_main_requested.emit()

    def close(self) -> None:
        """退出前先摘图标，否则 Windows 会留一个「幽灵」图标到鼠标划过。"""
        self.hide()
