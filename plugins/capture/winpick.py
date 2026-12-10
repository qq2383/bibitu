# -*- coding: utf-8 -*-
"""
Bibitu 窗口识别：屏幕上都有哪些窗口、鼠标底下是哪一个。

只做一件事 —— 给截图遮罩提供「可以一键选中的窗口矩形」列表。
为什么不用 WindowFromPoint 实时问系统：我们自己的全屏遮罩盖在最上面，
问谁都只能问到自己。所以改成**遮罩弹出前枚举一次**，把矩形存下来，
鼠标在哪就用坐标去命中。

坐标一律是**物理像素**（和 GetWindowRect 一致），换算成控件坐标由调用方
按 devicePixelRatio 做 —— 这个模块不碰 Qt。
"""

import ctypes
from ctypes import wintypes

_u = ctypes.windll.user32
_dwm = ctypes.windll.dwmapi
_gdi = ctypes.windll.gdi32

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

# 这些类名是桌面壳层，盖满全屏，命中它们等于没有识别
_SKIP_CLASSES = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow", "ApplicationFrameWindow_",
    "TaskListThumbnailWnd", "ForegroundStaging",
}


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_u.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
_u.EnumWindows.restype = wintypes.BOOL
_u.IsWindowVisible.argtypes = [wintypes.HWND]
_u.IsWindowVisible.restype = wintypes.BOOL
_u.IsIconic.argtypes = [wintypes.HWND]
_u.IsIconic.restype = wintypes.BOOL
_u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
_u.GetWindowRect.restype = wintypes.BOOL
_u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_u.GetWindowLongW.restype = ctypes.c_long
_u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u.GetWindowThreadProcessId.restype = wintypes.DWORD
# 不设 restype 的话 ctypes 默认按 c_int 收返回值，64 位下句柄会被截断
_u.GetForegroundWindow.restype = wintypes.HWND
_dwm.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
]
_dwm.DwmGetWindowAttribute.restype = ctypes.c_long


def _rects(hwnd):
    """(视觉矩形, GetWindowRect 矩形)，都是物理像素。

    GetWindowRect 对 Win10/11 的窗口会把四周约 7px 的隐形拖拽边框算进去，
    截出来的图会多一圈背景。DWM 的 EXTENDED_FRAME_BOUNDS 才是眼睛看到的那条边。
    两个都返回：视觉矩形用来画选框 / 裁剪，GetWindowRect 用来对齐
    PrintWindow 抓出来的图（那张图是按 GetWindowRect 的大小画的）。
    """
    raw = RECT()
    got_raw = False
    if _u.GetWindowRect(hwnd, ctypes.byref(raw)):
        if raw.right > raw.left and raw.bottom > raw.top:
            got_raw = True
    r = RECT()
    try:
        hr = _dwm.DwmGetWindowAttribute(
            hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r))
        if hr == 0 and r.right > r.left and r.bottom > r.top:
            visual = (r.left, r.top, r.right, r.bottom)
            return visual, ((raw.left, raw.top, raw.right, raw.bottom)
                            if got_raw else visual)
    except Exception:
        pass
    if got_raw:
        v = (raw.left, raw.top, raw.right, raw.bottom)
        return v, v
    return None, None


def _visual_rect(hwnd):
    """窗口在屏幕上的**视觉**矩形（物理像素）。

    GetWindowRect 对 Win10/11 的窗口会把四周约 7px 的隐形拖拽边框算进去，
    截出来的图会多一圈背景。DWM 的 EXTENDED_FRAME_BOUNDS 才是眼睛看到的那条边。
    """
    r = RECT()
    try:
        hr = _dwm.DwmGetWindowAttribute(
            hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r))
        if hr == 0 and r.right > r.left and r.bottom > r.top:
            return (r.left, r.top, r.right, r.bottom)
    except Exception:
        pass
    r2 = RECT()
    if _u.GetWindowRect(hwnd, ctypes.byref(r2)):
        if r2.right > r2.left and r2.bottom > r2.top:
            return (r2.left, r2.top, r2.right, r2.bottom)
    return None


def _class_name(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    _u.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _title(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    _u.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _visible_to_user(hwnd):
    """看不见的窗口一律跳过：隐藏、最小化、挂在别的虚拟桌面（cloaked）。"""
    if not _u.IsWindowVisible(hwnd):
        return False
    if _u.IsIconic(hwnd):
        return False
    cloaked = ctypes.c_int(0)
    try:
        if _dwm.DwmGetWindowAttribute(
                hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked),
                ctypes.sizeof(cloaked)) == 0 and cloaked.value:
            return False
    except Exception:
        pass
    if _class_name(hwnd) in _SKIP_CLASSES:
        return False
    return True


def list_windows(exclude_pid=None, min_size=24):
    """屏幕上可以选中的窗口，**按 Z 序从上到下**（上层在前）。

    返回 [{"hwnd", "rect": (l, t, r, b) 物理像素, "title", "cls"}]。
    """
    out = []

    def cb(hwnd, _lparam):
        try:
            if not _visible_to_user(hwnd):
                return True
            ex = _u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if ex & WS_EX_TOOLWINDOW:          # 工具窗口（含我们自己的钉屏菜单）
                return True
            if exclude_pid is not None:
                pid = wintypes.DWORD(0)
                _u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == exclude_pid:
                    return True
            r, gwr = _rects(hwnd)
            if r is None:
                return True
            l, t, rr, bb = r
            if rr - l < min_size or bb - t < min_size:
                return True
            out.append({"hwnd": int(hwnd), "rect": r, "gwr": gwr,
                        "title": _title(hwnd), "cls": _class_name(hwnd)})
        except Exception:
            pass
        return True

    _u.EnumWindows(_ENUM_PROC(cb), 0)
    return out


def clip_to_screen(windows, screen_phys):
    """裁到屏幕内，去掉完全在屏幕外的。screen_phys = (l, t, r, b)。"""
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
    """鼠标底下是哪个窗口。windows 必须是 Z 序（上层在前）——先命中的就是最上面那个。"""
    for w in windows:
        l, t, r, b = w["rect"]
        if l <= x < r and t <= y < b:
            return w
    return None


def self_pid():
    return ctypes.windll.kernel32.GetCurrentProcessId()


def foreground_title() -> str:
    """当前前台窗口的标题，给文件名模板 {title} 用。

    **必须在截图遮罩弹出之前调用**：遮罩一 show 就成了前台窗口，
    那时候问到的标题会是 "Bibitu" 自己的。取不到就返回空串。
    """
    try:
        hwnd = _u.GetForegroundWindow()
        if not hwnd:
            return ""
        t = _title(hwnd).strip()
        # 别把自己的窗口标题写进文件名里（图库 / 查看器 / 设置窗）
        if t and (t.startswith("Bibitu") or t.endswith("Bibitu")):
            return ""
        return t
    except Exception:
        return ""


# ---------------------------------------------------------------- 单独抓一个窗口
# 屏幕底图是遮罩弹出前整体抓的，里面的内容就是「那一刻屏幕上显示的」。
# hover 到一个被别的窗口盖住的窗口时，底图里那块是盖它的那个窗口，
# 单击选中后截出来的是错的内容。WindowFromPoint 帮不上（我们先铺满了全屏），
# 所以走 PrintWindow：让窗口把自己的客户区画到我们的内存位图里，
# 跟它当前被谁盖着、露没露出来全没关系。
PW_RENDERFULLCONTENT = 0x00000002

BI_RGB = 0


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER),
                ("bmiColors", wintypes.DWORD * 3)]


_gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi.CreateCompatibleDC.restype = wintypes.HDC
_gdi.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
_gdi.CreateDIBSection.restype = wintypes.HBITMAP
_gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi.SelectObject.restype = wintypes.HGDIOBJ
_gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi.DeleteObject.restype = wintypes.BOOL
_gdi.DeleteDC.argtypes = [wintypes.HDC]
_gdi.DeleteDC.restype = wintypes.BOOL
_gdi.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
_gdi.GetDeviceCaps.restype = ctypes.c_int
_u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_u.PrintWindow.restype = wintypes.BOOL
_u.GetDC.argtypes = [wintypes.HWND]
_u.GetDC.restype = wintypes.HDC
_u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_u.ReleaseDC.restype = ctypes.c_int
_gdi.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                        ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
                        wintypes.DWORD]
_gdi.BitBlt.restype = wintypes.BOOL


def grab_window(hwnd, max_px=8000):
    """让窗口把自己画出来，返回 (buf, w, h, gwr)。

    buf 是**自上而下、每像素 4 字节 BGRA** 的原始像素，正好能直接喂
    QImage(..., Format_RGB32)。gwr 是 GetWindowRect（含 Win10/11 那圈
    约 7px 的隐形拖拽边框），调用方要按它把「视觉矩形」对齐到图里。

    失败返回 None。注意：PrintWindow 返回成功也可能给一张全黑的图
    （GPU 直画的窗口），是否可用由调用方自己看像素判断。
    """
    r = RECT()
    if not _u.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0 or w > max_px or h > max_px:
        return None

    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h        # 负高度 = 自上而下，省得再翻一遍
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    bits = ctypes.c_void_p()
    hdc = _gdi.CreateCompatibleDC(None)
    if not hdc:
        return None
    hbm = _gdi.CreateDIBSection(hdc, ctypes.byref(bmi), 0,
                               ctypes.byref(bits), None, 0)
    if not hbm or not bits:
        _gdi.DeleteDC(hdc)
        return None
    old = _gdi.SelectObject(hdc, hbm)
    try:
        ok = _u.PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT)
        if not ok:
            ok = _u.PrintWindow(hwnd, hdc, 0)
        if not ok:
            return None
        buf = ctypes.string_at(bits, w * h * 4)
    except Exception:
        return None
    finally:
        _gdi.SelectObject(hdc, old)
        _gdi.DeleteObject(hbm)
        _gdi.DeleteDC(hdc)
    return buf, w, h, (r.left, r.top, r.right, r.bottom)


def grab_screen(hwnd, rect):
    """从屏幕 DC 上 BitBlt 一块（物理像素）。PrintWindow 拿不到时的兜底。

    rect = (l, t, r, b)，屏幕绝对坐标。返回 (buf, w, h) 或 None。
    只能拿到**当前屏幕上真实可见**的像素 —— 被别的窗口盖住的部分是盖它的
    那个窗口，所以这个兜底只在「窗口本来就在最上层」时才有意义。
    """
    l, t, r, b = [int(v) for v in rect]
    w, h = r - l, b - t
    if w <= 0 or h <= 0:
        return None
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    bits = ctypes.c_void_p()
    hdc = _gdi.CreateCompatibleDC(None)
    if not hdc:
        return None
    hbm = _gdi.CreateDIBSection(hdc, ctypes.byref(bmi), 0,
                               ctypes.byref(bits), None, 0)
    if not hbm or not bits:
        _gdi.DeleteDC(hdc)
        return None
    old = _gdi.SelectObject(hdc, hbm)
    src = _u.GetDC(None)
    try:
        ok = _gdi.BitBlt(hdc, 0, 0, w, h, src, l, t, 0x00CC0020)  # SRCCOPY
        if not ok:
            return None
        buf = ctypes.string_at(bits, w * h * 4)
    except Exception:
        return None
    finally:
        _u.ReleaseDC(None, src)
        _gdi.SelectObject(hdc, old)
        _gdi.DeleteObject(hbm)
        _gdi.DeleteDC(hdc)
    return buf, w, h
