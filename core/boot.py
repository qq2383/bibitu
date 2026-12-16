"""启动引导。两个 app 共用这一段，各家的 main.py 只有一句 `run(manifest)`。

顺序有讲究：

1. **先读 manifest** —— 之后单实例锁名、数据目录、任务栏身份都要用它，
   晚一步就会写进别的 app 的目录
2. 任务栏身份（AppUserModelID）：不设的话任务栏把窗口归到 python.exe 名下
3. QApplication + 语言/主题（控件文字和 QSS 都是构造时吃的，得在建窗前定）
4. 单实例：拿不到就退出，把已存在的那个叫到前面
5. 组装 + 启动

任何一步抛异常都弹框 + 写日志 + 返回非 0，不留半死进程。
"""

from __future__ import annotations

import ctypes
import sys
import traceback

from PySide6.QtWidgets import QApplication, QMessageBox

from . import i18n, settings
from . import config
from . import theme as th
from .app import Application
from .config import CFG
from .icons import app_icon
from .paths import log, log_path
from .single_instance import SingleInstance


def _init_taskbar_identity() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(CFG.app_id)
    except Exception as e:
        log(f"设置任务栏身份失败: {e}")


def _fatal(text: str) -> None:
    log(f"启动失败: {text}")
    try:
        box = QMessageBox()
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle(CFG.name)
        box.setText(i18n.T("{app} failed to start").format(app=CFG.name))
        box.setInformativeText(i18n.T("{error}\n\nFull log: {path}").format(
            error=text, path=log_path()))
        box.exec()
    except Exception:
        pass


def run(manifest_path: str) -> int:
    config.load(manifest_path)
    _init_taskbar_identity()

    qapp = QApplication(sys.argv)
    qapp.setApplicationName(CFG.name)
    qapp.setApplicationVersion(CFG.version)
    # macOS 上窗口图标 = 程序坞图标，PySide6 会把它写进
    # NSApplication.applicationIconImage，直接顶掉 bundle 里 1024 全档的 .icns，
    # 换成 assets 里最大只有 256 的 ico —— Dock 缩放插值后就发虚。所以 mac 不设。
    if sys.platform != "darwin":
        qapp.setWindowIcon(app_icon())

    # 关窗只是收进托盘（或由 closeEvent 自己决定退出），不能因此杀掉进程
    qapp.setQuitOnLastWindowClosed(False)

    try:
        conf = settings.load()
        i18n.scan()
        i18n.set_lang(conf["language"])
        # 显示名要在语言定下来之后设：任务是「窗口标题 - 显示名」拼出来的，
        # 先设英文名的话，中文界面里任务栏会一直挂着英文
        qapp.setApplicationDisplayName(i18n.T(CFG.name))
        palette = th.get(conf["theme"] or th.DEFAULT)
        qapp.setStyleSheet(th.qss(palette))

        guard = SingleInstance()
        if not guard.try_start():
            return 0

        app = Application(qapp, guard, conf["theme"])
        app.start()
    except Exception:
        _fatal(traceback.format_exc(limit=3))
        return 1

    code = qapp.exec()
    guard.stop()
    return code
