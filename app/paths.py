"""路径与日志。

绿色版原则：**所有可写文件都落在 exe / 脚本所在目录**，不碰注册表、
不写 %APPDATA%。所以这里只有两个根：

    BUNDLE_DIR  只读资源（assets/），打包后指向 _MEIPASS
    APP_DIR     可写文件（settings.json / bibitu.log），永远是 exe 旁边

源码运行时两者都等于项目根目录。
"""

from __future__ import annotations

import os
import sys
import time


def _project_dir() -> str:
    """源码运行时的项目根 —— 本文件在 <root>/app/paths.py。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return _project_dir()


def _bundle_dir() -> str:
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", _app_dir())
    return _project_dir()


APP_DIR = _app_dir()
BUNDLE_DIR = _bundle_dir()
ASSETS_DIR = os.path.join(BUNDLE_DIR, "assets")
# 插件目录永远跟着可写根走：用户往 exe 旁边丢一个文件夹就装上了，
# 不用管事打包时有没有带 plugins/（没带你也能自己建）
PLUGINS_DIR = os.path.join(APP_DIR, "plugins")
SETTINGS_PATH = os.path.join(APP_DIR, "settings.json")
LOG_PATH = os.path.join(APP_DIR, "bibitu.log")

# 托盘菜单里显示的热键文案。真正的注册在后续截图模块里做，这里只用于提示。
DEFAULT_HOTKEY = "Alt+Q"


def log(msg: str) -> None:
    """写一行带时间戳的日志。pythonw 没有控制台，出问题只能靠这个文件。"""
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except OSError:
        pass
