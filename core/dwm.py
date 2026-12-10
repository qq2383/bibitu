"""标题栏配色。

Qt 自己不会跟随应用主题改标题栏：深色主题配白标题栏（或者反过来）很割裂。
Windows 10 1809+ / 11 上走 DWM 的 DWMWA_USE_IMMERSIVE_DARK_MODE（属性 20，
更早的系统是 19）。失败就算了，不影响功能。
"""

from __future__ import annotations

import ctypes
import sys

from .paths import log


def apply_dark_titlebar(widget, dark: bool = True) -> bool:
    """dark=True 深色标题栏，False 恢复浅色。成功返回 True，失败不抛异常。"""
    if sys.platform != "win32" and not sys.platform.startswith("win"):
        return False
    try:
        hwnd = int(widget.winId())
    except Exception as e:
        log(f"拿不到窗口句柄，跳过标题栏配色: {e}")
        return False

    value = ctypes.c_int(1 if dark else 0)
    last = None
    for attr in (20, 19):
        try:
            hr = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
            )
            if hr == 0:
                return True
            last = hr
        except Exception as e:
            last = e
    log(f"标题栏配色没设上（DWM 返回 {last}），不影响使用")
    return False
