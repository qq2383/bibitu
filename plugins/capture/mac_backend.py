"""macOS 平台后端：全局热键、窗口识别、屏幕权限、回收站。

设计约束（别改）
    1. **PyObjC 一律懒加载**，顶层只有 ctypes / Qt 和标准库。
       没装 pyobjc 的机器也要能启动，只是窗口识别和权限探测不可用。
    2. 坐标统一用**物理像素**，和 winpick.py 的约定一致。overlay 那边
       按 devicePixelRatio 除回逻辑像素，两边不能各除一次。
    3. 配置里存的还是 Win 语义的修饰位（MOD_ALT/Ctrl/Shift/Win），
       这里负责翻成 Carbon 的修饰位。settings.py / plugin.py 不用改，
       Win 那边已验收的键位逻辑一行不动。

抓图走 CoreGraphics（纯 ctypes）：CGWindowListCreateImage 支持
    · IncludingWindow 抓单窗完整内容（被挡住也抓自己的）
    · OnScreenOnly + 矩形抓录屏区域，输出 top-down BGRA
PyObjC 只负责窗口列表、前台标题和权限探测，缺失时这些都降级为空/None，
但截图和录屏本身还能用。
"""

from __future__ import annotations

import ctypes
import os

from PySide6.QtCore import QAbstractNativeEventFilter, QFile, Qt
from PySide6.QtGui import QImage

# ---------------------------------------------------------------- 热键

class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


# Carbon 常量
_HOTKEY_SIGNATURE = 0x42494249          # 'BIBI'
_EVENT_CLASS_KEYBOARD = 0x6B657962      # 'keyb'
_EVENT_HOTKEY_PRESSED = 5
_EVENT_PARAM_DIRECT = 0x2D2D2D2D        # '----'
_TYPE_EVENT_HOTKEY_ID = 0x686B6964      # 'hkid'
_NO_ERR = 0

# Win 修饰位 → Carbon 修饰位
_CARBON_CMD = 0x0100
_CARBON_SHIFT = 0x0200
_CARBON_ALT = 0x0800
_CARBON_CTRL = 0x1000

# settings.py 的 MOD_* 值
_MOD_ALT, _MOD_CONTROL, _MOD_SHIFT, _MOD_WIN = 0x1, 0x2, 0x4, 0x8

# Win VK → Mac 虚拟键码。覆盖默认热键用到的 Q/W 和常见键；
# 没映射到的键直接拒绝注册，比注册成一个错误键好。
# Mac 的字母键码不是 A=0 的顺序排列，必须显式写
_MAC_KEYCODES = {
    0x41: 0x00, 0x42: 0x0B, 0x43: 0x08, 0x44: 0x02, 0x45: 0x0E,
    0x46: 0x03, 0x47: 0x05, 0x48: 0x04, 0x49: 0x34, 0x4A: 0x38,
    0x4B: 0x28, 0x4C: 0x25, 0x4D: 0x2E, 0x4E: 0x2D, 0x4F: 0x1F,
    0x50: 0x23, 0x51: 0x0C, 0x52: 0x0F, 0x53: 0x01, 0x54: 0x11,
    0x55: 0x20, 0x56: 0x09, 0x57: 0x0D, 0x58: 0x07, 0x59: 0x10,
    0x5A: 0x06,
    0x30: 0x1D, 0x31: 0x12, 0x32: 0x13, 0x33: 0x14, 0x34: 0x15,
    0x35: 0x17, 0x36: 0x16, 0x37: 0x1A, 0x38: 0x1C, 0x39: 0x19,
    0x70: 0x7A, 0x71: 0x78, 0x72: 0x63, 0x73: 0x76, 0x74: 0x60,
    0x75: 0x61, 0x76: 0x62, 0x77: 0x64, 0x78: 0x65, 0x79: 0x6D,
    0x7A: 0x67, 0x7B: 0x6F,
    0x20: 0x31, 0x09: 0x30, 0x2E: 0x33, 0x24: 0x73, 0x23: 0x77,
    0x21: 0x74, 0x22: 0x79,
}

_CARBON = None
_HANDLER = None                  # 必须长期持有，否则 ctypes 回调会被回收
_REFS: dict[int, object] = {}    # hk_id -> EventHotKeyRef
_HANDLERS: dict[int, object] = {}  # hk_id -> callback


def _carbon():
    global _CARBON
    if _CARBON is None:
        lib = ctypes.CDLL(
            "/System/Library/Frameworks/Carbon.framework/Carbon")
        # 注意：macOS 的 RegisterEventHotKey 是 6 参数，倒数第二个是
        # OptionBits inOptions（0 = 非独占）。漏掉它一律返回 -50 paramErr。
        lib.RegisterEventHotKey.argtypes = [
            ctypes.c_uint32, ctypes.c_uint32, _EventHotKeyID,
            ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p)]
        lib.RegisterEventHotKey.restype = ctypes.c_int32
        lib.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
        lib.UnregisterEventHotKey.restype = ctypes.c_int32
        lib.InstallEventHandler.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(_EventTypeSpec), ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p)]
        lib.InstallEventHandler.restype = ctypes.c_int32
        lib.GetApplicationEventTarget.restype = ctypes.c_void_p
        lib.GetEventParameter.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
        lib.GetEventParameter.restype = ctypes.c_int32
        _CARBON = lib
    return _CARBON


@ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p,
                  ctypes.c_void_p)
def _hotkey_proc(_callref, event, _userdata):
    """Carbon 回调里取回 id，再按 id 分流。不走 Qt 的 nativeEventFilter。"""
    try:
        hid = _EventHotKeyID()
        st = _carbon().GetEventParameter(
            event, _EVENT_PARAM_DIRECT, _TYPE_EVENT_HOTKEY_ID, None,
            ctypes.sizeof(hid), None, ctypes.byref(hid))
        if st == _NO_ERR:
            cb = _HANDLERS.get(int(hid.id))
            if cb is not None:
                cb()
    except Exception:
        pass
    return _NO_ERR


class HotkeyFilter(QAbstractNativeEventFilter):
    """和 Win 版同名同接口（bind/unbind），给 plugin.py 用。

    必须真继承 QAbstractNativeEventFilter —— plugin.py 会把它交给
    app.installNativeEventFilter()，传普通对象会 TypeError。
    Carbon 热键由系统直接分发到回调，不经过 Qt 事件，所以这里的
    nativeEventFilter 是空实现，只为接口对齐。
    """

    def __init__(self) -> None:
        super().__init__()
        self._handlers: dict[int, object] = {}

    def bind(self, hk_id: int, cb) -> None:
        _HANDLERS[int(hk_id)] = cb

    def unbind(self, hk_id: int) -> None:
        _HANDLERS.pop(int(hk_id), None)

    def nativeEventFilter(self, event_type, message):
        return False, 0


def _install_handler() -> bool:
    global _HANDLER
    if _HANDLER is not None:
        return True
    try:
        lib = _carbon()
        spec = _EventTypeSpec(_EVENT_CLASS_KEYBOARD, _EVENT_HOTKEY_PRESSED)
        ref = ctypes.c_void_p()
        st = lib.InstallEventHandler(
            lib.GetApplicationEventTarget(), _hotkey_proc, 1,
            ctypes.byref(spec), None, ctypes.byref(ref))
        if st != _NO_ERR:
            return False
        _HANDLER = ref                   # 持有引用，别让 GC 收掉
        return True
    except Exception:
        return False


def register(hk_id: int, mods: int, vk: int) -> bool:
    """注册一颗热键。失败返回 False（键位不支持 / 被占用 / Carbon 没起来）。"""
    try:
        keycode = _MAC_KEYCODES.get(int(vk))
        if keycode is None:
            return False
        carbon_mods = 0
        if mods & _MOD_ALT:
            carbon_mods |= _CARBON_ALT
        if mods & _MOD_CONTROL:
            carbon_mods |= _CARBON_CTRL
        if mods & _MOD_SHIFT:
            carbon_mods |= _CARBON_SHIFT
        if mods & _MOD_WIN:
            carbon_mods |= _CARBON_CMD
        if not _install_handler():
            return False
        hid = _EventHotKeyID(_HOTKEY_SIGNATURE, int(hk_id) & 0xFFFFFFFF)
        ref = ctypes.c_void_p()
        st = _carbon().RegisterEventHotKey(
            int(keycode), carbon_mods, hid,
            _carbon().GetApplicationEventTarget(), 0, ctypes.byref(ref))
        if st != _NO_ERR:
            return False
        _REFS[int(hk_id)] = ref
        return True
    except Exception:
        return False


def unregister(hk_id: int) -> None:
    ref = _REFS.pop(int(hk_id), None)
    if ref is None:
        return
    try:
        _carbon().UnregisterEventHotKey(ref)
    except Exception:
        pass


# ------------------------------------------------------- CoreGraphics 抓图
# 窗口抓图和录屏抓帧都走 CGWindowListCreateImage，纯 ctypes：
#   · 拿到的 buffer 就是 top-down BGRA，不用再翻一遍
#   · 用 IncludingWindow 抓单窗时，窗口被别的窗口挡住也能拿到自己的内容
# PyObjC 只用于窗口列表 / 前台标题 / 权限探测，不参与像素搬运。

class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGPoint)]


_CG = None
_CG_WINDOW_ON_SCREEN = 1
_CG_WINDOW_ABOVE = 2
_CG_WINDOW_BELOW = 4
_CG_WINDOW_INCLUDING = 8
_CG_IMAGE_IGNORE_FRAMING = 1
_CG_PIXEL_BGRA = 8192 | 2      # kCGBitmapByteOrder32Little | AlphaPremultipliedFirst


def _cg():
    global _CG
    if _CG is None:
        try:
            lib = ctypes.CDLL(
                "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            lib.CGWindowListCreateImage.argtypes = [
                _CGRect, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32]
            lib.CGWindowListCreateImage.restype = ctypes.c_void_p
            lib.CGImageGetWidth.argtypes = [ctypes.c_void_p]
            lib.CGImageGetWidth.restype = ctypes.c_size_t
            lib.CGImageGetHeight.argtypes = [ctypes.c_void_p]
            lib.CGImageGetHeight.restype = ctypes.c_size_t
            lib.CGColorSpaceCreateDeviceRGB.restype = ctypes.c_void_p
            lib.CGBitmapContextCreate.argtypes = [
                ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t,
                ctypes.c_size_t, ctypes.c_size_t, ctypes.c_void_p,
                ctypes.c_uint32]
            lib.CGBitmapContextCreate.restype = ctypes.c_void_p
            lib.CGContextDrawImage.argtypes = [
                ctypes.c_void_p, _CGRect, ctypes.c_void_p]
            lib.CGBitmapContextGetData.argtypes = [ctypes.c_void_p]
            lib.CGBitmapContextGetData.restype = ctypes.c_void_p
            for name in ("CGContextRelease", "CGImageRelease",
                         "CGColorSpaceRelease"):
                getattr(lib, name).argtypes = [ctypes.c_void_p]
            _CG = lib
        except Exception:
            return None
    return _CG


def _cgrect(x, y, w, h):
    return _CGRect(_CGPoint(float(x), float(y)), _CGPoint(float(w), float(h)))


def _cg_capture(rect, option, window_id):
    """返回 (BGRA bytes, w, h)；失败 None。rect = (x, y, w, h) 物理像素。"""
    lib = _cg()
    if lib is None:
        return None
    img = lib.CGWindowListCreateImage(
        _cgrect(*rect), option, int(window_id), _CG_IMAGE_IGNORE_FRAMING)
    if not img:
        return None
    w, h = int(lib.CGImageGetWidth(img)), int(lib.CGImageGetHeight(img))
    if w <= 0 or h <= 0:
        lib.CGImageRelease(img)
        return None
    cs = lib.CGColorSpaceCreateDeviceRGB()
    ctx = lib.CGBitmapContextCreate(
        None, w, h, 8, w * 4, cs, _CG_PIXEL_BGRA)
    if not ctx:
        lib.CGColorSpaceRelease(cs)
        lib.CGImageRelease(img)
        return None
    try:
        lib.CGContextDrawImage(ctx, _cgrect(0, 0, w, h), img)
        ptr = lib.CGBitmapContextGetData(ctx)
        if not ptr:
            return None
        return ctypes.string_at(ptr, w * h * 4), w, h
    finally:
        lib.CGContextRelease(ctx)
        lib.CGImageRelease(img)
        lib.CGColorSpaceRelease(cs)


def _dpr() -> float:
    try:
        from PySide6.QtGui import QGuiApplication
        screen = QGuiApplication.primaryScreen()
        return float(screen.devicePixelRatio()) if screen else 1.0
    except Exception:
        return 1.0


def _scaled_bgra(buf, w, h, target_w, target_h):
    img = QImage(buf, w, h, QImage.Format_ARGB32_Premultiplied)
    img = img.scaled(target_w, target_h, Qt.IgnoreAspectRatio,
                     Qt.SmoothTransformation)
    return bytes(img.constBits())


# ---------------------------------------------------------------- 窗口识别

def self_pid() -> int:
    return os.getpid()


def _windows():
    """Quartz 的窗口列表。失败返回空列表，不抛。"""
    try:
        from Quartz import (
            CGWindowListCopyWindowInfo, kCGWindowListOptionOnScreenOnly,
            kCGNullWindowID,
        )
        return CGWindowListCopyWindowInfo(
            kCGWindowListOptionOnScreenOnly, kCGNullWindowID) or []
    except Exception:
        return []


def list_windows(exclude_pid=None, min_size=24):
    """屏幕上的普通应用窗口。返回结构和 winpick.list_windows 对齐。

    CGWindowListCopyWindowInfo 按从前往后的顺序返回，正好满足 overlay 里
    pick_at「先命中的就是最上层」的假设。只留 layer 0（普通窗口），
    跳过桌面、菜单栏、通知这些壳层窗口。
    """
    out = []
    pid = int(exclude_pid) if exclude_pid is not None else None
    dpr = _dpr()          # CGWindowBounds 是逻辑点，overlay/clip 要物理像素
    for w in _windows():
        try:
            if int(w.get("kCGWindowLayer") or 0) != 0:
                continue
            owner_pid = int(w.get("kCGWindowOwnerPID") or 0)
            if pid is not None and owner_pid == pid:
                continue
            b = w.get("kCGWindowBounds") or {}
            x = float(b.get("X") or 0) * dpr
            y = float(b.get("Y") or 0) * dpr
            cw = float(b.get("Width") or 0) * dpr
            ch = float(b.get("Height") or 0) * dpr
            if cw < min_size or ch < min_size:
                continue
            rect = (int(round(x)), int(round(y)),
                    int(round(x + cw)), int(round(y + ch)))
            title = str(w.get("kCGWindowName") or "")
            owner = str(w.get("kCGWindowOwnerName") or "")
            out.append({
                "hwnd": int(w.get("kCGWindowNumber") or 0),
                "rect": rect,
                "gwr": rect,
                "title": title or owner,
                "cls": owner,
                "pid": owner_pid,
            })
        except Exception:
            continue
    return out


def clip_to_screen(windows, screen_phys):
    """和 winpick.clip_to_screen 完全一样的算法。"""
    sl, st, sr, sb = screen_phys
    out = []
    for w in windows:
        l, t, r, b = w["rect"]
        l, t = max(l, sl), max(t, st)
        r, b = min(r, sr), min(b, sb)
        if r - l < 16 or b - t < 16:
            continue
        nw = dict(w)
        nw["rect"] = (l, t, r, b)
        out.append(nw)
    return out


def pick_at(windows, x, y):
    for w in windows:
        l, t, r, b = w["rect"]
        if l <= x < r and t <= y < b:
            return w
    return None


def foreground_title() -> str:
    """前台应用的窗口标题，给文件名模板 {title} 用。取不到就空串。"""
    try:
        from AppKit import NSWorkspace
        pid = int(NSWorkspace.sharedWorkspace().frontmostApplication()
                  .processIdentifier())
        for w in list_windows(exclude_pid=None):
            if int(w.get("pid") or 0) == pid and w.get("title"):
                return str(w["title"])
    except Exception:
        pass
    return ""


def grab_window(handle, max_px=8000):
    """抓单个窗口的完整内容，返回 (buf, w, h, gwr)，失败 None。

    buf 是 top-down BGRA；gwr 是物理像素矩形，和 winpick.grab_window 对齐。
    IncludingWindow 让被遮挡的窗口也能抓到自己的内容。
    """
    # IncludingWindow 单独用会返回 NULL；必须配 OnScreenBelowWindow：
    # 取「这扇窗 + 它下面的窗」，上面挡着它的窗就被排除 —— 正是要的效果。
    dpr = _dpr()
    gwr = (0, 0, 0, 0)
    try:
        for win in _windows():
            if int(win.get("kCGWindowNumber") or 0) != int(handle):
                continue
            b = win.get("kCGWindowBounds") or {}
            x, y = float(b.get("X") or 0) * dpr, float(b.get("Y") or 0) * dpr
            cw, ch = float(b.get("Width") or 0) * dpr, float(b.get("Height") or 0) * dpr
            gwr = (int(round(x)), int(round(y)),
                   int(round(x + cw)), int(round(y + ch)))
            break
    except Exception:
        pass
    if gwr[2] <= gwr[0] or gwr[3] <= gwr[1]:
        return None
    res = _cg_capture(
        (gwr[0], gwr[1], gwr[2] - gwr[0], gwr[3] - gwr[1]),
        _CG_WINDOW_BELOW | _CG_WINDOW_INCLUDING, handle)
    if not res:
        return None
    buf, w, h = res
    if w > max_px or h > max_px:
        scale = float(max_px) / max(w, h)
        buf = _scaled_bgra(buf, w, h, max(1, int(w * scale)),
                           max(1, int(h * scale)))
        w, h = max(1, int(w * scale)), max(1, int(h * scale))
    return buf, w, h, gwr


# ---------------------------------------------------------------- 权限 / 回收站

def check_screen_permission():
    """True = 有屏幕录制权限，False = 没有，None = 探测不了（没装 pyobjc）。

    只信 CGPreflightScreenCaptureAccess。别再用 CGWindowListCreateImage 实抓兜底：
    没权限时抓桌面层照样返回一张非空图，会把「没权限」误判成「有权限」，
    结果就是弹一个只有桌面的坏遮罩、还不给任何提示 —— 正是用户踩过的坑。
    preflight 才是 TCC 的权威答案。
    """
    try:
        from Quartz import CGPreflightScreenCaptureAccess
        return bool(CGPreflightScreenCaptureAccess())
    except Exception:
        return None


def request_screen_permission() -> None:
    """触发 macOS 的屏幕录制授权框。

    CGPreflightScreenCaptureAccess 只探测、不弹框；之前代码预检失败就 return，
    App 从来没真正请求过，系统自然不会给授权提示。这个函数只在需要时调一次，
    让 TCC 有机会把 Bibitu 列进「屏幕与系统音频录制」。用户点了允许后仍需重启
    App（屏幕录制权限在进程启动时判定）。
    """
    try:
        from Quartz import CGRequestScreenCaptureAccess
        CGRequestScreenCaptureAccess()
    except Exception:
        pass


def open_permission_settings() -> None:
    """打开「屏幕与系统音频录制」那一页。"""
    try:
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        QDesktopServices.openUrl(QUrl(
            "x-apple.systempreferences:com.apple.preference.security"
            "?Privacy_ScreenCapture"))
    except Exception:
        pass


def move_to_trash(path: str) -> bool:
    """Qt 自带的跨平台回收站接口。"""
    try:
        return bool(QFile.moveToTrash(str(path)))
    except Exception:
        return False


class _Grabber:
    """录屏抓帧。入参是逻辑像素，CoreGraphics 要物理像素，出帧回到逻辑尺寸。"""

    def __init__(self, x, y, w, h):
        self.w, self.h = int(w), int(h)
        self.size = self.w * self.h * 4
        dpr = _dpr()
        self.rect = (int(round(x * dpr)), int(round(y * dpr)),
                     int(round(w * dpr)), int(round(h * dpr)))

    def grab(self) -> bytes:
        res = _cg_capture(self.rect, _CG_WINDOW_ON_SCREEN, 0)
        if not res:
            return b"\x00" * self.size
        buf, w, h = res
        if (w, h) == (self.w, self.h):
            return buf
        return _scaled_bgra(buf, w, h, self.w, self.h)

    def close(self):
        pass


def make_grabber(x, y, w, h):
    if _cg() is None:
        return None
    try:
        return _Grabber(x, y, w, h)
    except Exception:
        return None


RECORDING_AVAILABLE = _cg() is not None
