"""Bibitu 比比图 —— 程序入口。

跑法：
    pythonw main.py          （无控制台，桌面用）
    python main.py           （有控制台，调试用）
    run.bat                  （自动挑一个装了 PySide6 的 Python）
"""

from __future__ import annotations

import ctypes
import sys
import traceback

from PySide6.QtWidgets import QApplication, QMessageBox

from app import APP_ID, APP_NAME, APP_VERSION, i18n, settings
from app import theme as th
from app.app import Application
from app.icons import app_icon
from app.paths import LOG_PATH, log
from app.single_instance import SingleInstance


def _init_taskbar_identity() -> None:
    """不设 AppUserModelID 的话，任务栏会把窗口归到 python.exe 名下，
    显示的是 Python 图标，而不是兔子。"""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception as e:
        log(f"设置任务栏身份失败: {e}")


def _fatal(text: str) -> None:
    log(f"启动失败: {text}")
    try:
        box = QMessageBox()
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle(APP_NAME)
        box.setText(f"{APP_NAME} 启动失败")
        box.setInformativeText(f"{text}\n\n完整日志：{LOG_PATH}")
        box.exec()
    except Exception:
        pass


def main() -> int:
    _init_taskbar_identity()

    qapp = QApplication(sys.argv)
    qapp.setApplicationName(APP_NAME)
    qapp.setApplicationDisplayName(APP_NAME)
    qapp.setApplicationVersion(APP_VERSION)
    qapp.setWindowIcon(app_icon())

    # 主窗口关掉只是收进托盘，不能因此退出进程
    qapp.setQuitOnLastWindowClosed(False)

    # 语言和主题要在建窗口之前定下来：控件文字和 QSS 都是构造时吃的
    conf = settings.load()
    i18n.scan()
    i18n.set_lang(conf["language"])
    palette = th.get(conf["theme"])
    qapp.setStyleSheet(th.qss(palette))

    guard = SingleInstance()
    if not guard.try_start():
        return 0

    try:
        app = Application(qapp, guard, conf["theme"])
        app.start()
    except Exception:
        _fatal(traceback.format_exc(limit=3))
        guard.stop()
        return 1

    code = qapp.exec()
    guard.stop()
    return code


if __name__ == "__main__":
    sys.exit(main())
