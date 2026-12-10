"""组装层。

窗口和托盘互相不认识，由这里接线：谁发什么信号、谁调谁的方法。
主题和语言的切换也在这里落地：改设置 → 生成新 QSS → 让窗口各自刷新。

菜单里的功能入口走 app.menus 的注册表，不在这里手写 QAction —— 截图、录屏、
图库这些业务接进来时，注册完自己往 TRAY_MENU / SETTINGS_MENU 里 add 就完事，
只有需要跨组件的动作（比如切主题）才回来这里处理。
"""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

from . import i18n, settings
from .config import CFG
from . import theme as th
from .i18n import T
from .paths import log
from .plugin_loader import load_all
from .single_instance import SingleInstance
from .tray import Tray
from .window import MainWindow


class Application:
    def __init__(self, qapp: QApplication, instance: SingleInstance, theme_id: str) -> None:
        self.qapp = qapp
        self.instance = instance
        self.theme_id = theme_id if theme_id in th.THEMES else th.DEFAULT
        self.palette = th.get(self.theme_id)

        # 插件挂上来的回调：(owner, cb)。带 owner 才能在卸插件时整批撤掉，
        # 否则页面销毁了回调还指着它，切个主题就崩。
        self.theme_hooks: list[tuple[str, object]] = []
        self.language_hooks: list[tuple[str, object]] = []

        self.window = MainWindow(self.palette)
        self.tray = Tray(qapp)
        self._wire()

    def _wire(self) -> None:
        w, t = self.window, self.tray
        w.theme_selected.connect(self.set_theme)
        w.language_selected.connect(self.set_language)
        w.settings_requested.connect(self.settings)

        t.show_main_requested.connect(self.show_main)
        t.settings_requested.connect(self.settings)
        t.quit_requested.connect(self.quit)
        w.exit_requested.connect(self.quit)   # close_to_tray=False 时关窗即退出

        self.instance.activated.connect(self.show_main)

    # ------------------------------------------------------------ 入口
    def start(self) -> None:
        log(f"{CFG.name} v{CFG.version} 启动 · slug={CFG.slug} theme={self.theme_id} lang={i18n.current()}")
        if CFG.load_error:
            log(CFG.load_error)
        self.load_plugins()
        if CFG.start_visible:
            self.show_main()
        else:
            log("manifest 要求启动不进主窗口（热键/托盘驱动型 app）")
        if CFG.tray:
            self.tray.show()
        else:
            log("manifest 要求不显示托盘图标")

    def load_plugins(self) -> None:
        """扫 plugins/ 装上。窗口已经建好，所以装完要刷一遍界面。"""
        loaded, failed = load_all(self)
        if not (loaded or failed):
            return
        self.refresh_ui()
        if failed:
            self.window.set_status(f"{T('Plugins failed')}: {', '.join(failed)}")

    def refresh_ui(self) -> None:
        """插件注册完（或撤掉）之后让界面跟上。托盘菜单平时靠 aboutToShow
        自动重建，但注册刚发生时要主动补一次，免得第一次弹出前是旧内容。"""
        self.tray.rebuild()
        self.window.rebuild_bar()
        self.window.sync_pages()

    def show_main(self) -> None:
        self.window.show_main()

    def settings(self) -> None:
        self.window.set_status(T("Settings window is not built yet"))
        log("设置入口被点击，窗口未实现")

    # ------------------------------------------------------------ 主题 / 语言
    def set_theme(self, theme_id: str) -> None:
        if theme_id not in th.THEMES or theme_id == self.theme_id:
            return
        self.theme_id = theme_id
        self.palette = th.get(theme_id)
        settings.update(theme=theme_id)

        self.qapp.setStyleSheet(th.qss(self.palette))   # 菜单这类顶层窗吃全局表
        self.window.apply_theme(self.palette)
        self._fire(self.theme_hooks, self.palette, "theme")
        log(f"主题切到 {theme_id}")

    def set_language(self, code: str) -> None:
        settings.update(language=code)
        real = i18n.set_lang(code)
        self.window.retranslate()
        self.tray.retranslate()
        self.qapp.setApplicationDisplayName(CFG.name)
        self._fire(self.language_hooks, real, "language")
        log(f"语言切到 {code}（实际 {real}）")

    @staticmethod
    def _fire(hooks: list, arg, what: str) -> None:
        """逐个喊插件。一个插件抛异常不能带倒别人。"""
        for _owner, cb in list(hooks):
            try:
                cb(arg)
            except Exception as e:
                log(f"{what} 回调出错: {e}")

    def drop_hooks(self, owner: str) -> int:
        """卸插件时把它的回调全摘了（插件注册表那边由 loader 自己清）。"""
        n = 0
        for lst in (self.theme_hooks, self.language_hooks):
            keep = [h for h in lst if h[0] != owner]
            n += len(lst) - len(keep)
            lst[:] = keep
        return n

    def quit(self) -> None:
        log(f"{CFG.name} 退出")
        self.window.quitting = True
        self.window._save_geometry()
        self.tray.close()
        self.instance.stop()
        self.qapp.quit()
