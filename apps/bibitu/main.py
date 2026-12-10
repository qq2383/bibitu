"""Bibitu 入口 —— 截屏 / 看图 / 播放。

这一层薄到只有一句：把同目录下的 manifest 交给 core 跑。产品差异全在
manifest.json 里，代码不用碰。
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
