"""平台后端路由：上层只认这一组接口，Win / Mac 各走各的实现。

Win 侧转发到原来的 winpick.py / win_hotkeys.py / win_grabber.py ——
那三个文件是从已验收代码原样搬出来的，**Win 行为一行没改**。

统一接口
    热键     HotkeyFilter / register(hk_id, mods, vk) / unregister(hk_id)
    窗口     foreground_title / self_pid / list_windows / clip_to_screen
             / pick_at / grab_window(handle)
    抓帧     make_grabber(x, y, w, h)  —— 不支持时返回 None
    杂项     move_to_trash(path)
             check_screen_permission() —— 只有 Mac 真做检查
             request_screen_permission() —— 触发系统授权框（Mac 之外空实现）
             open_permission_settings()
    RECORDING_AVAILABLE —— Mac 上 False，界面据此不注册录屏入口
"""

from __future__ import annotations

import sys

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

if IS_WIN:
    from . import winpick as _windows
    from .win_hotkeys import HotkeyFilter, register, unregister
    from .win_grabber import Grabber as _Grabber

    foreground_title = _windows.foreground_title
    self_pid = _windows.self_pid
    list_windows = _windows.list_windows
    clip_to_screen = _windows.clip_to_screen
    pick_at = _windows.pick_at
    grab_window = _windows.grab_window

    def make_grabber(x, y, w, h):
        return _Grabber(x, y, w, h)

    def move_to_trash(path: str) -> bool:
        """原来的 SHFileOperationW，从 gallery_page.py 原样搬来。"""
        import ctypes
        import os
        from ctypes import wintypes

        try:
            SHFileOperationW = ctypes.windll.shell32.SHFileOperationW
        except Exception:
            return False

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_uint16),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE = 3
        FOF_ALLOWUNDO = 0x0040
        FOF_NOCONFIRMATION = 0x0010
        op = SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        # 双 \0 结尾才算列表结束，少一个就删不掉
        op.pFrom = os.path.abspath(str(path)) + "\0\0"
        op.pTo = None
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION
        return SHFileOperationW(ctypes.byref(op)) == 0

    def check_screen_permission():
        return True

    def request_screen_permission() -> None:
        pass

    def open_permission_settings() -> None:
        pass

    RECORDING_AVAILABLE = True

elif IS_MAC:
    from . import mac_backend as _mac

    HotkeyFilter = _mac.HotkeyFilter
    register = _mac.register
    unregister = _mac.unregister
    foreground_title = _mac.foreground_title
    self_pid = _mac.self_pid
    list_windows = _mac.list_windows
    clip_to_screen = _mac.clip_to_screen
    pick_at = _mac.pick_at
    grab_window = _mac.grab_window
    make_grabber = _mac.make_grabber
    move_to_trash = _mac.move_to_trash
    check_screen_permission = _mac.check_screen_permission
    request_screen_permission = _mac.request_screen_permission
    open_permission_settings = _mac.open_permission_settings
    RECORDING_AVAILABLE = _mac.RECORDING_AVAILABLE

else:
    # 没打算支持 Linux，但不能让其它平台一 import 就炸。
    # 截图只留整屏 grabWindow 这一条路，窗口识别全空。
    from PySide6.QtCore import QAbstractNativeEventFilter, QFile

    class HotkeyFilter(QAbstractNativeEventFilter):
        def __init__(self):
            super().__init__()
            self._handlers = {}

        def bind(self, hk_id, cb):
            self._handlers[int(hk_id)] = cb

        def unbind(self, hk_id):
            self._handlers.pop(int(hk_id), None)

        def nativeEventFilter(self, event_type, message):
            return False, 0

    def register(_hk_id, _mods, _vk) -> bool:
        return False

    def unregister(_hk_id) -> None:
        pass

    def foreground_title() -> str:
        return ""

    def self_pid() -> int:
        import os
        return os.getpid()

    def list_windows(_exclude_pid=None, _min_size=24):
        return []

    def clip_to_screen(windows, _screen_phys):
        return list(windows)

    def pick_at(_windows, _x, _y):
        return None

    def grab_window(_handle, _max_px=8000):
        return None

    def make_grabber(_x, _y, _w, _h):
        return None

    def move_to_trash(path: str) -> bool:
        try:
            return bool(QFile.moveToTrash(str(path)))
        except Exception:
            return False

    def check_screen_permission():
        return None

    def request_screen_permission() -> None:
        pass

    def open_permission_settings() -> None:
        pass

    RECORDING_AVAILABLE = False
