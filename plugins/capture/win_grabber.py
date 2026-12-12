"""Windows 抓帧：GDI DIBSection。

从 recorder.py 原样搬来（Grabber 类 + ctypes 声明），一行逻辑没改。
Mac 上 recorder.py 从 platform_backend 拿不到 Grabber，录屏入口会置灰。

为什么用 DIBSection 而不是 QScreen.grabWindow
    本机实测（1600x900，无独显加速）：
        QScreen.grabWindow + toImage   720p 34.0 ms/帧 → 29 fps
        GDI BitBlt + GetDIBits         720p 20.1 ms/帧
        GDI BitBlt + CreateDIBSection  720p 17.4 ms/帧   ← 本文件采用
    grabWindow 每次都要新建 QPixmap 再整块拷贝一次；DIBSection 是让系统
    直接往我们持有的内存里画，省掉那一次拷贝。省下来的正是 30fps 的余量。
"""

import ctypes
from ctypes import wintypes

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

_SRCCOPY = 0x00CC0020
_CAPTUREBLT = 0x40000000
_DIB_RGB_COLORS = 0
_BI_RGB = 0


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class _BitmapInfo(ctypes.Structure):
    _fields_ = [("bmiHeader", _BitmapInfoHeader),
                ("bmiColors", wintypes.DWORD * 3)]


_user32.GetDC.restype = wintypes.HDC
_user32.GetDC.argtypes = [wintypes.HWND]
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
                          wintypes.DWORD]
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(_BitmapInfo),
                                    wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                    wintypes.HANDLE, wintypes.DWORD]


class Grabber:
    """抓屏幕上一块固定区域，返回 BGRA 原始字节（top-down，和视频帧同向）。

    DC 和位图**只建一次**，之后每帧只有一次 BitBlt —— 每帧重建的话
    CreateCompatibleBitmap/DeleteObject 的开销比 BitBlt 本身还大。
    """

    def __init__(self, x: int, y: int, w: int, h: int):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.size = w * h * 4
        self._sdc = _user32.GetDC(None)
        self._mdc = _gdi32.CreateCompatibleDC(self._sdc)
        bi = _BitmapInfo()
        bi.bmiHeader.biSize = ctypes.sizeof(_BitmapInfoHeader)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h        # 负 = top-down
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = _BI_RGB
        self._ptr = ctypes.c_void_p()
        self._bmp = _gdi32.CreateDIBSection(self._sdc, ctypes.byref(bi),
                                            _DIB_RGB_COLORS,
                                            ctypes.byref(self._ptr), None, 0)
        _gdi32.SelectObject(self._mdc, self._bmp)

    def grab(self) -> bytes:
        _gdi32.BitBlt(self._mdc, 0, 0, self.w, self.h, self._sdc, self.x, self.y,
                      _SRCCOPY | _CAPTUREBLT)
        return ctypes.string_at(self._ptr, self.size)

    def close(self):
        for fn, arg in ((_gdi32.DeleteObject, self._bmp),
                        (_gdi32.DeleteDC, self._mdc)):
            try:
                fn(arg)
            except Exception:
                pass
        try:
            _user32.ReleaseDC(None, self._sdc)
        except Exception:
            pass
