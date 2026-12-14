"""应用身份与行为（一个 app = 一份 manifest.json）。

core 不认识具体产品：叫 Bibitu 还是 Bibitu Player、装哪些插件、关窗算不算
退出、要不要托盘 —— 全从 `apps/<name>/manifest.json` 读。于是两个 app 共用
一份壳，差别只落在清单文件上。

**加载时机很要紧**：boot 里第一件事就是 load()，之后才 import 其他 core 模块。
paths / single_instance 这些在构造期就要读 CFG，所以这里刻意「原地更新同一个
对象」，不做 `CFG = 新对象` —— 否则已经 `from .config import CFG` 的模块还
指着旧的空对象，症状是配置读到了但程序用的全是默认值。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


@dataclass
class AppConfig:
    # 单实例锁名、任务栏分组、数据目录都靠它区分，两个 app 绝不能同名
    app_id: str = "Bibitu.Desktop.v3"
    # 数据目录名：<程序目录>/data/<slug>/
    slug: str = "bibitu"
    name: str = "Bibitu"
    title: str = "比比图"
    version: str = "3.0.0-dev2"
    # 相对 manifest 所在目录的图标路径
    icon: str = ""
    # 插件白名单：None = 装 plugins/ 下全部；[] = 一个都不装
    plugins: list[str] | None = None
    # 启动即显示主窗，还是只留托盘（截图这类热键驱动的 app 用得上）
    start_visible: bool = True
    # 关窗口 = 收进托盘 / 真退出。播放器这类窗口型 app 应该是 False
    close_to_tray: bool = True
    # 要不要建托盘图标
    tray: bool = True
    # 壳要不要开「顶栏 + 页面 + 状态栏」那个主窗口。
    # 播放器这类 app 自己开一扇窗，壳的主窗对它全是噪音 —— 更要紧的是：
    # 壳的主窗即使不显示也在，第二次启动唤起已有实例时会把它弹出来，
    # 用户看到的就是一个空壳窗口。所以这里直接关掉，不是「启动时不显示」。
    main_window: bool = True
    # manifest 所在目录（解析 icon 用）
    root: str = ""
    # 读取失败时留一句话给 boot 写日志，不在这里写 —— 此时 paths 还不能用
    load_error: str = ""

    def plugin_allowed(self, name: str) -> bool:
        return self.plugins is None or name in self.plugins


CFG = AppConfig()

_BOOL_KEYS = ("start_visible", "close_to_tray", "tray", "main_window")
_STR_KEYS = ("app_id", "slug", "name", "title", "version", "icon")


def load(manifest_path: str) -> AppConfig:
    """读 manifest，把值灌进全局 CFG（同一个对象，不换引用）。读不到就用默认值。"""
    root = os.path.dirname(os.path.abspath(manifest_path))
    data: dict = {}
    err = ""

    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            data = raw
        else:
            err = "manifest 顶层不是对象"
    except FileNotFoundError:
        err = f"manifest 不存在: {manifest_path}"
    except (OSError, ValueError) as e:
        err = f"manifest 读取失败: {e}"

    patch: dict = {"root": root, "load_error": err}
    for k in _STR_KEYS:
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            patch[k] = v.strip()
    for k in _BOOL_KEYS:
        v = data.get(k)
        if isinstance(v, bool):
            patch[k] = v

    if "plugins" in data:
        v = data["plugins"]
        if v is None:
            patch["plugins"] = None
        elif isinstance(v, list) and all(isinstance(x, str) for x in v):
            patch["plugins"] = [x.strip() for x in v if x.strip()]

    CFG.__dict__.update(patch)
    return CFG
