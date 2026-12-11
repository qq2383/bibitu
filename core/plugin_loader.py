"""插件加载。

规则只有三条：

1. `<程序目录>/plugins/<名字>/plugin.py` 存在，就算一个插件
2. `plugin.py` 里要有 `register(api)`，`api` 是 app.api.ShellAPI
3. `API_VERSION` 不能高于壳的版本

加载时机在 QApplication 建好之后、主窗口建之前，**只 import + 调 register，
不许在这里建控件**（要建就注册工厂，等窗口去调）。

一个插件炸了不影响别的：清掉它注册过的东西、记日志、继续下一个。
不做热插拔 —— 装完重启，跟 FreeCAD 一样。Python 模块卸载不可靠，
为此投入不值得。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import traceback

from . import i18n, settings
from .config import CFG
from .api import API_VERSION, BAR, PAGES, SERVICES, ShellAPI
from .menus import SETTINGS_MENU, SETTINGS_PANELS, TRAY_MENU
from .paths import log, plugins_dir


def _mod_name(plugin: str) -> str:
    """目录名可能带 - 或空格，模块名得是标识符。"""
    safe = "".join(c if (c.isalnum() or c == "_") else "_" for c in plugin)
    return f"bibitu_plugin_{safe}"


def _purge(plugin: str, shell=None) -> None:
    """把一个插件注册过的东西全撤掉（加载失败、或将来禁用时用）。"""
    n = 0
    for reg in (TRAY_MENU, SETTINGS_MENU, SETTINGS_PANELS):
        n += reg.remove_owner(plugin)
    n += BAR.remove_owner(plugin)
    n += PAGES.remove_owner(plugin)
    n += SERVICES.remove_owner(plugin)
    if shell is not None:
        n += shell.drop_hooks(plugin)
    sys.modules.pop(_mod_name(plugin), None)
    if n:
        log(f"插件 {plugin}: 撤掉 {n} 项注册")


def _load_one(name: str, base: str, entry: str, shell) -> None:
    # 插件自带的语言包先挂上，register 里的 T() 才能查到自己的词条
    lang_dir = os.path.join(base, "lang")
    if os.path.isdir(lang_dir):
        i18n.add_pack_dir(lang_dir)

    spec = importlib.util.spec_from_file_location(
        _mod_name(name), entry, submodule_search_locations=[base]
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("拿不到模块 spec")

    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    want = int(getattr(mod, "API_VERSION", 1))
    if want > API_VERSION:
        raise RuntimeError(f"要求 API v{want}，本壳最高 v{API_VERSION}")

    register = getattr(mod, "register", None)
    if not callable(register):
        raise RuntimeError("plugin.py 里没有 register(api)")

    register(ShellAPI(name, shell))
    log(f"插件 {name} 已加载")


def load_all(shell) -> tuple[list[str], list[str]]:
    """扫 plugins/ 全部装上。返回 (装上, 失败)。"""
    try:
        names = sorted(os.listdir(plugins_dir()))
    except OSError:
        return [], []

    disabled = set(settings.load().get("disabled_plugins") or [])
    loaded: list[str] = []
    failed: list[str] = []

    for name in names:
        base = os.path.join(plugins_dir(), name)
        entry = os.path.join(base, "plugin.py")
        if not os.path.isdir(base) or not os.path.isfile(entry):
            continue
        if not CFG.plugin_allowed(name):
            log(f"插件 {name} 不在 {CFG.slug} 的清单里，跳过")
            continue
        if name in disabled:
            log(f"插件 {name} 在 settings 的禁用列表里，跳过")
            continue
        try:
            _load_one(name, base, entry, shell)
            loaded.append(name)
        except Exception:
            _purge(name, shell)
            failed.append(name)
            log(f"插件 {name} 加载失败:\n{traceback.format_exc(limit=4)}")

    if loaded or failed:
        log(f"插件: 装上 {loaded or '-'}，失败 {failed or '-'}")
    return loaded, failed


def unload(plugin: str, shell=None) -> None:
    """运行期撤掉一个插件注册的东西（只影响菜单/按钮/页，模块还在内存里）。"""
    _purge(plugin, shell)
