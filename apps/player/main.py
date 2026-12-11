"""Bibitu Media 入口 —— 独立视频播放器。

与 apps/bibitu/main.py 的差别只有 manifest 那份清单：只装 media 插件，
不装 capture（没有托盘、热键、图库）；`main_window=false` 让壳连那个
「顶栏 + 页面 + 状态栏」的主窗口都不建，由 media 插件自己开一扇播放器窗。
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.boot import run  # noqa: E402  (要先改 sys.path)

if __name__ == "__main__":
    sys.exit(run(os.path.join(_HERE, "manifest.json")))
