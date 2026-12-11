# -*- coding: utf-8 -*-
"""取帧的落地：视频里的一帧 → PNG 进存档目录 → 刷新图库 → 开标注窗。

为什么单独一个模块：
    播放器是 media 插件的地盘（两个 app 共用一份），但「存到哪个目录、
    文件名怎么起、存完打开哪个窗」完全是截图工具的业务。播放器只认一个
    回调 `on_frame(img, title) -> 路径`，业务细节都在这里，播放器不用知道。

    以前这段长在 capture/video.py 里，播放器搬走时它必须留下 —— 否则
    media 插件就得反向依赖 capture，插件之间成环。
"""

from __future__ import annotations

import os

from core.paths import log


def save_frame(img, title: str = "", api=None) -> str:
    """存一张帧。成功返回绝对路径，失败返回空串（调用方负责提示）。

    存盘失败和标注窗打不开是两件事：前者要报错，后者只记日志 ——
    图已经落地了，说「取帧失败」会让人以为白按了一次。
    """
    from . import naming
    from . import settings as S

    try:
        folder = S.ensure_save_dir()
        cfg = S.load()
        tpl = cfg.get("filename_template") or naming.DEFAULT_TEMPLATE
        path = naming.unique_path(folder, tpl, ".png", title=title)
        if not img.save(path, "PNG"):
            return ""
    except Exception as e:
        log(f"[capture] 取帧存盘失败: {e}")
        return ""

    # 图库页开着的话把新帧带进去 —— 和截图存档走同一套刷新，
    # 否则用户回到图库看不到刚取的那张，会以为没存住
    try:
        from . import plugin

        if plugin._gallery is not None:
            plugin._gallery.refresh()
    except Exception as e:
        log(f"[capture] 取帧后图库刷新失败: {e}")

    try:
        from .viewer import open_paths

        open_paths([path], api, edit=True)
    except Exception as e:
        log(f"[capture] 取帧后标注窗打不开: {e}")

    return os.path.abspath(path)
