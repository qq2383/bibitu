"""Mac 截图诊断 —— 请在「实际运行 app 的那个终端」里跑。

用法（仓库根目录）：
    .venv/bin/python scripts/diag_capture.py

为什么要在同一个终端跑：macOS 的屏幕录制权限是按「负责进程」判定的。
从终端启动 python 时，负责进程是终端（Terminal / iTerm / WorkBuddy 内嵌终端），
不是 python 本身。换一个终端跑，权限上下文就不一样，测不出来。

输出：
    1. 权限状态（CGPreflightScreenCaptureAccess）
    2. 抓屏存到 /tmp/bibitu-capture-diag.png —— 直接打开看是不是只有桌面
只诊断，不改任何配置。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def sec(title: str) -> None:
    print(f"\n=== {title} ===", flush=True)


sec("进程链（负责进程决定权限归属）")
pid = os.getpid()
for _ in range(4):
    try:
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm="],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except Exception:
        out = "?"
    print(f"  pid={pid}  {out}")
    try:
        pid = int(subprocess.run(
            ["ps", "-p", str(pid), "-o", "ppid="],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip())
    except Exception:
        break
    if pid <= 1:
        break

sec("屏幕录制权限")
try:
    from Quartz import CGPreflightScreenCaptureAccess
    granted = bool(CGPreflightScreenCaptureAccess())
    print("  CGPreflightScreenCaptureAccess =", granted)
    print("  =>", "有权限" if granted else
          "没有权限：这就是截图只有桌面的原因")
except Exception as e:
    print("  探测失败:", repr(e))

sec("抓屏取样")
try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QGuiApplication
    app = QApplication([])
    scr = QGuiApplication.primaryScreen()
    pm = scr.grabWindow(0)
    out = "/tmp/bibitu-capture-diag.png"
    ok = pm.save(out)
    print("  保存:", out, "OK" if ok else "失败",
          f"({pm.width()}x{pm.height()})")
    print("  打开这张图：如果只有桌面壁纸、没有其它窗口 -> 确认是权限问题")
except Exception as e:
    import traceback
    print("  抓屏失败:", repr(e))
    traceback.print_exc()

sec("诊断结束")
print("把上面整段输出 + /tmp/bibitu-capture-diag.png 发回去。", flush=True)
