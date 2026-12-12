"""Windows 全局热键：RegisterHotKey + Qt 原生消息钩子。

从 hotkeys.py 原样搬来。逻辑一行没改 —— 已经验收过的 Win 行为不能动。
Mac 的实现在 mac_backend.py，由 platform_backend.py 按平台路由。

为什么不用 Qt 的 QShortcut
    QShortcut 只在**本进程有焦点**时生效，截图工具的整个意义就是
    「别的程序在前台时按一下」，所以必须是系统级热键。

为什么不用第三方库（keyboard / pynput）
    它们装键盘钩子（低层 SetWindowsHookEx），杀毒软件会拦，而且和输入法
    抢键时行为诡异。RegisterHotKey 是系统正式 API，被占用时明确返回 0，
    能如实告诉用户「这颗键被别的程序占了」。

一条钩子管所有热键
    nativeEventFilter 是进程级唯一的一条，按 wParam（注册时给的 id）分流。
    每个热键注册/注销都要重新走一遍 —— 改设置后旧 id 必须 Unregister，
    否则那颗键被本进程永久占着，别的程序再也注册不上。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter

WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x1, 0x2, 0x4, 0x8
MOD_NOREPEAT = 0x4000


class HotkeyFilter(QAbstractNativeEventFilter):
    """按 id 分流的消息钩子。装一次，绑定任意多个热键。"""

    def __init__(self) -> None:
        super().__init__()
        self._handlers: dict[int, object] = {}

    def bind(self, hk_id: int, cb) -> None:
        self._handlers[int(hk_id)] = cb

    def unbind(self, hk_id: int) -> None:
        self._handlers.pop(int(hk_id), None)

    def nativeEventFilter(self, event_type, message):  # noqa: N802 (Qt 接口)
        try:
            if event_type == b"windows_generic_MSG":
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    cb = self._handlers.get(int(msg.wParam))
                    if cb is not None:
                        cb()
                        return True, 0
        except Exception:
            # 热键处理里抛异常不能把 Qt 的事件循环带崩，吞掉记日志没意义
            # （没有可用的 log 上下文），下次按还会再抛，本进程仍活着
            pass
        return False, 0


def register(hk_id: int, mods: int, vk: int) -> bool:
    """注册一颗热键。返回 False = 被别的程序占了（或参数非法）。"""
    try:
        return bool(
            ctypes.windll.user32.RegisterHotKey(
                None, int(hk_id), int(mods) | MOD_NOREPEAT, int(vk)
            )
        )
    except Exception:
        return False


def unregister(hk_id: int) -> None:
    try:
        ctypes.windll.user32.UnregisterHotKey(None, int(hk_id))
    except Exception:
        pass
