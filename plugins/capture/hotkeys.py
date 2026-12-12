"""全局热键：按平台转发到后端。

这里留着是因为 plugin.py 已经从这里导入 HotkeyFilter / register / unregister，
改导入点会动到已验收的注册流程。真正的实现：

    Windows → win_hotkeys.py（RegisterHotKey + Qt nativeEventFilter，原样搬来）
    macOS   → mac_backend.py（Carbon RegisterEventHotKey，不需要辅助功能权限）

QShortcut 只在**本进程有焦点**时生效，截图工具必须在别的程序在前台时
也能响应，所以两边都走系统级热键。
"""

from __future__ import annotations

from .platform_backend import HotkeyFilter, register, unregister

__all__ = ["HotkeyFilter", "register", "unregister"]
