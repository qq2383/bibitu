"""Mac 热键 / 录屏诊断 —— 在 Mac 上跑，把输出整段贴给开发者。

用法（仓库根目录）：
    python3.12 scripts/diag_macos.py

用途：
    1. 判断截图热键到底是「被占用」还是「Carbon 层根本没注册成功」
    2. 试几组候选热键，看哪些能注册
    3. 确认 Mac 录屏入口为什么没有

只读诊断，不改任何配置、不写文件。
"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def sec(title: str) -> None:
    print(f"\n=== {title} ===", flush=True)


sec("平台")
print("sys.platform =", sys.platform)
print("python =", sys.executable)

sec("依赖")
for mod in ("PySide6", "Quartz", "AppKit", "Foundation"):
    try:
        __import__(mod)
        print(f"  {mod}: OK")
    except Exception as e:
        print(f"  {mod}: 缺失/失败 - {e!r}")

# ---------------------------------------------------------------- Carbon 层
CARBON_PATH = "/System/Library/Frameworks/Carbon.framework/Carbon"
sec("Carbon 框架")
lib = None
try:
    lib = ctypes.CDLL(CARBON_PATH)
    print("  加载 OK:", CARBON_PATH)
except Exception as e:
    print("  加载失败:", repr(e))
    print("  => 热键不可能注册成功，问题在框架加载，不是被占")

if lib is not None:
    class _EventTypeSpec(ctypes.Structure):
        _fields_ = [("eventClass", ctypes.c_uint32),
                    ("eventKind", ctypes.c_uint32)]

    lib.GetApplicationEventTarget.restype = ctypes.c_void_p
    target = lib.GetApplicationEventTarget()
    print("  GetApplicationEventTarget =", hex(target) if target else "NULL")

    # 用标准的 2 参数回调签名测 InstallEventHandler
    # （mac_backend.py 里用的是 3 参数，这里对比一下）
    CB2 = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p)

    @CB2
    def _cb2(_event, _userdata):
        return 0

    lib.InstallEventHandler.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(_EventTypeSpec), ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p)]
    lib.InstallEventHandler.restype = ctypes.c_int32
    spec = _EventTypeSpec(0x6B657962, 5)  # 'keyb' + kEventHotKeyPressed
    handler_ref = ctypes.c_void_p()
    st = lib.InstallEventHandler(
        target, _cb2, 1, ctypes.byref(spec), None, ctypes.byref(handler_ref))
    print("  InstallEventHandler OSStatus =", st, "(0 = 成功)")

    # 逐组测试 RegisterEventHotKey 的原始返回值
    class _EventHotKeyID(ctypes.Structure):
        _fields_ = [("signature", ctypes.c_uint32),
                    ("id", ctypes.c_uint32)]

    # 第 5 个参数是 OptionBits inOptions，漏掉它一律返回 -50 paramErr
    lib.RegisterEventHotKey.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, _EventHotKeyID,
        ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p)]
    lib.RegisterEventHotKey.restype = ctypes.c_int32
    lib.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
    lib.UnregisterEventHotKey.restype = ctypes.c_int32

    # 修饰位（Carbon）：Cmd=0x0100 Shift=0x0200 Alt/Option=0x0800 Ctrl=0x1000
    CMD, SHIFT, ALT, CTRL = 0x0100, 0x0200, 0x0800, 0x1000
    KEY_Q, KEY_W, KEY_S = 0x0C, 0x0D, 0x01

    sec("RegisterEventHotKey 逐组测试（0=成功，非0=失败）")
    combos = (
        ("当前默认 Alt+Q (Option+Q)", ALT, KEY_Q),
        ("Alt+Shift+Q", ALT | SHIFT, KEY_Q),
        ("Cmd+Option+Q", CMD | ALT, KEY_Q),
        ("Ctrl+Option+Q", CTRL | ALT, KEY_Q),
        ("Cmd+Shift+S", CMD | SHIFT, KEY_S),
        ("Alt+W", ALT, KEY_W),
    )
    for label, mods, key in combos:
        hid = _EventHotKeyID(0x42494249, 0x4449)  # 'BIBI' + id
        ref = ctypes.c_void_p()
        st = lib.RegisterEventHotKey(key, mods, hid, target, 0, ctypes.byref(ref))
        print(f"  {label:26s} -> OSStatus {st}")
        if st == 0:
            lib.UnregisterEventHotKey(ref)

# ---------------------------------------------------------------- 项目后端
sec("项目 mac_backend")
try:
    from plugins.capture import mac_backend as m

    print("  RECORDING_AVAILABLE =", m.RECORDING_AVAILABLE)
    print("  make_grabber(...)  =", m.make_grabber(0, 0, 10, 10))
    print("  _install_handler() =", m._install_handler())
    for label, mods, vk in (
        ("Alt+Q", 0x1, 0x51),
        ("Ctrl+Alt+Q", 0x1 | 0x2, 0x51),
    ):
        ok = m.register(0x4449, mods, vk)
        print(f"  mac_backend.register({label}) -> {ok}")
        if ok:
            m.unregister(0x4449)
except Exception as e:
    import traceback
    print("  导入/调用失败:", repr(e))
    traceback.print_exc()

sec("诊断结束")
print("把上面整段输出贴回去即可。", flush=True)
