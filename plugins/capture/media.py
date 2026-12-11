# -*- coding: utf-8 -*-
"""向后兼容的转发层。

判定逻辑已经搬到 `core/mediafile.py`（media 插件也要用同一份，插件之间
不许互相 import）。这里只留一层转发，capture 里的 `from .media import ...`
不用改 —— 改名一次要动的引用点太多，不如留个 8 行的壳。
"""

from core.mediafile import (   # noqa: F401  (对外就是这个模块的 API)
    IMAGE_EXTS,
    VIDEO_EXTS,
    ext,
    fmt_time,
    is_image,
    is_video,
)
