# -*- coding: utf-8 -*-
"""媒体类型判定 + 时间格式化。

图库（双击该开哪个窗口）和播放器（这个文件能不能播）必须用**同一份**判定：
各写一份迟早不一致 —— 图库认某个后缀、播放器不认，双击就变成没反应。

只放不需要 Qt 的纯函数，方便单独验证。
"""

import os

# 看图窗吃的是 Qt 的图片插件；gif 会只显示第一帧，但比「打不开」好
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".ico", ".tif", ".tiff")

# 播放器吃的是 Windows Media Foundation 的 decoder（H.264 / HEVC / AV1 / VP9 都行），
# 容器比编码名更能说明「能不能试一下」，所以按后缀列 —— 编不了的它会报错，
# 不会假装播。
VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".flv",
              ".m4v", ".ts", ".m2ts", ".wmv", ".mpg", ".mpeg")


def ext(path: str) -> str:
    return os.path.splitext(path or "")[1].lower()


def is_video(path: str) -> bool:
    return ext(path) in VIDEO_EXTS


def is_image(path: str) -> bool:
    return ext(path) in IMAGE_EXTS


def fmt_time(ms: int) -> str:
    """毫秒 → 3:12 / 1:02:03。

    拿不到时长时 Qt 给 -1，这里一律当 0 显示成 0:00 —— 让标签显示「-1:-1」
    比不显示还糟。
    """
    try:
        ms = int(ms)
    except (TypeError, ValueError):
        ms = 0
    if ms < 0:
        ms = 0
    total = ms // 1000
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"
