"""路径与日志。

绿色版原则：可写文件都落在**程序目录**下，不碰注册表、不写 %APPDATA%。

    BUNDLE_DIR   只读资源（assets/、lang/），打包后指向 _MEIPASS
    APP_DIR      程序根（exe / 项目根），永远是磁盘上真实那个
    data/<slug>  每个 app 自己的可写目录（settings.json / app.log）

多 app 共用一份壳之后，可写目录必须按 slug 分开 —— 否则播放器的主题
设置会把截图工具的插件清单覆盖掉。

源码运行时 APP_DIR = 项目根（core 的上一级）。

macOS 打包版例外：APP_DIR 落在 .app bundle 内部（Contents/MacOS），
可写文件放这里会破坏 ad-hoc 签名封条，Gatekeeper 直接拦掉双击启动。
所以 mac 打包版把 data/ 放到 ~/Library/Application Support/Bibitu/ 下，
bundle 内不再产生任何运行期写入；Windows / 源码运行维持绿色版约定。
"""

from __future__ import annotations

import os
import shutil
import sys
import time

from .config import CFG


def _project_dir() -> str:
    """源码运行时的项目根 —— 本文件在 <root>/core/paths.py。"""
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

# 语言包跟着可写根走（用户改翻译不用重打包）；打包没带就回退到包内
LANG_DIRS = (os.path.join(APP_DIR, "lang"), os.path.join(BUNDLE_DIR, "lang"))
ASSETS_DIR = os.path.join(BUNDLE_DIR, "assets")


def _mac_data_root() -> str:
    """mac 打包版的可写根。放 bundle 外，运行期写文件不碰签名。"""
    return os.path.join(
        os.path.expanduser("~/Library/Application Support"), "Bibitu")


_migration_done = False


def _migrate_mac_data(dst: str) -> None:
    """把旧版写在 bundle 内的 data/<slug>/ 搬到新位置（只搬一次）。

    老用户升级后设置不丢；新装用户没有旧目录，什么都不做。搬完不删源目录 ——
    它在签名 bundle 里，删了反而又破封条，留着只是几个无关紧要的旧文件。

    用 _migration_done 兜底：下面要调 log()，而 log() → log_path() → data_dir()
    会绕回来；失败时 dst 可能还没建出来，没有这个标志会无限递归。
    """
    global _migration_done
    if _migration_done:
        return
    _migration_done = True
    src = os.path.join(APP_DIR, "data", CFG.slug)
    if not os.path.isdir(src) or os.path.exists(dst):
        return
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        # 复制不移动：源目录在签名 bundle 里，删/改它都会再破封条
        shutil.copytree(src, dst, dirs_exist_ok=True)
        log(f"数据目录已从 bundle 迁到 {dst}")
    except OSError as e:
        log(f"数据目录迁移失败，用新目录继续: {e}")


def data_dir() -> str:
    """当前 app 的可写目录。第一次用的时候建出来。"""
    if getattr(sys, "frozen", False) and sys.platform == "darwin":
        d = os.path.join(_mac_data_root(), CFG.slug)
        _migrate_mac_data(d)
    else:
        d = os.path.join(APP_DIR, "data", CFG.slug)
    os.makedirs(d, exist_ok=True)
    return d


def settings_path() -> str:
    return os.path.join(data_dir(), "settings.json")


def log_path() -> str:
    return os.path.join(data_dir(), f"{CFG.slug}.log")


def plugins_dir() -> str:
    """插件目录永远跟着程序根走：往 exe 旁边丢一个文件夹就算装上，
    不用管打包时有没有把 plugins/ 塞进包里（没塞也能自己建）。"""
    return os.path.join(APP_DIR, "plugins")


DEFAULT_HOTKEY = "Alt+Q"


def log(msg: str) -> None:
    """写一行带时间戳的日志。pythonw 没有控制台，出问题只能靠这个文件。"""
    try:
        with open(log_path(), "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except OSError:
        pass
