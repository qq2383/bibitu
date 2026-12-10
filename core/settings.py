"""settings.json —— 跟着程序目录走的配置。

为什么不用 QSettings：QSettings 在 Windows 上写注册表，绿色版拷走文件夹
配置就丢了，而且用户看不见也改不了。这里就是一个明文 JSON。

写盘走「先写 .tmp 再 os.replace」，避免断电/崩溃留下半个文件。
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any

from .paths import log, settings_path

DEFAULTS: dict[str, Any] = {
    # 主窗口几何。-1 表示「从没记过位置」，启动时居中
    "main_x": -1,
    "main_y": -1,
    "main_w": 1180,
    "main_h": 760,
    # 外观与语言。language 存 "auto" = 跟随系统
    "theme": "dark",
    "language": "auto",
    # 主界面当前页（插件页的 key）。空 = 自动挑
    "page": "",
    # 不加载的插件目录名（手改文件就能停用，不用删）
    "disabled_plugins": [],
    # 缩略图边长
    "thumb": 160,
}

_lock = threading.Lock()
_cache: dict[str, Any] | None = None


def _read() -> dict[str, Any]:
    """从盘上读一份。调用方自己持锁。"""
    global _cache
    if _cache is not None:
        return dict(_cache)

    data: dict[str, Any] = dict(DEFAULTS)
    try:
        with open(settings_path(), "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k, v in raw.items():
                # 只认默认表里有的键，类型也要对得上 —— 手改坏了不至于崩
                if k not in DEFAULTS:
                    continue
                if isinstance(v, type(DEFAULTS[k])):
                    data[k] = v
                elif isinstance(DEFAULTS[k], int) and isinstance(v, (int, float)):
                    data[k] = int(v)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log(f"settings.json 读取失败，改用默认值: {e}")

    _cache = data
    return dict(_cache)


def load() -> dict[str, Any]:
    """整份配置（含默认值兜底）。读不到就给默认值，不抛异常。"""
    with _lock:
        return _read()


def update(**patch: Any) -> None:
    """改若干项并立刻落盘。"""
    global _cache
    with _lock:
        data = _read()
        for k, v in patch.items():
            if k in DEFAULTS:
                data[k] = v
        _cache = data
        _write(data)


def _write(data: dict[str, Any]) -> None:
    tmp = settings_path() + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, settings_path())
    except OSError as e:
        log(f"settings.json 写入失败: {e}")
        try:
            os.remove(tmp)
        except OSError:
            pass
