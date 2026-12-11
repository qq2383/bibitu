# -*- coding: utf-8 -*-
"""播放器插件的装配层。

只做三件事：

1. 把「开一个播放窗」发布成服务 `media.open_video`，给 capture 用
2. 播放器 app 里自己开一个窗（manifest 写了 main_window=false，
   壳连主窗口都不建出来 —— 播放器不需要顶栏、页面切换、状态栏那一套，
   而且留着它会在「第二次启动唤起实例」时被弹出来）
3. 窗口只有一个：再打开新文件就换同一个窗里的片子，不叠一堆窗

为什么不注册成 api.pages 的页面：
    播放器要的是「整块画面 + 一条控制条」，壳的页面容器上面还有 48px 顶栏、
    下面有 32px 底栏，还会在页数 > 1 时长出切换条 —— 那三条对播放器全是噪音。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QTimer

from core.config import CFG
from core.paths import log

API_VERSION = 2
OPEN_SERVICE = "media.open_video"

_api = None
_win = None


def _forget(*_a) -> None:
    """窗口销毁后把引用清掉（C++ 对象没了，留着再调用就是 RuntimeError）。"""
    global _win
    _win = None


def open_video(paths, index: int = 0, on_frame=None) -> int:
    """打开一组本地视频/文件夹。返回收进来的视频个数（0 = 一个能播的都没有）。

    index 是「原始 paths 里的第几个」，这里换算成过滤后的位置 ——
    调用方（图库）传的是它自己那排视频的下标，两边过滤规则一致，但不能假设。
    """
    from .player import PlayerWindow, collect_videos
    from core.mediafile import is_url

    want = ""
    try:
        want = str(paths[index])
    except Exception:
        want = ""
    if want and not is_url(want):
        try:
            want = os.path.abspath(want)
        except Exception:
            want = ""
    good = collect_videos(paths)
    if not good:
        return 0
    i = good.index(want) if want in good else 0

    global _win
    if _win is not None:
        try:
            # 复用一个窗：换片子而不是叠窗。取帧按钮的存在与否在开窗时就定了
            # （同一个 app 里调用方的 on_frame 是固定的：截图工具总有、
            # 播放器 app 总没有），这里只把回调对齐，不重建按钮
            _win.on_frame = on_frame
            _win.set_paths(good, i)
            _win.show()
            _win.raise_()
            _win.activateWindow()
            return len(good)
        except RuntimeError:
            _win = None

    win = PlayerWindow(good, _api, i, on_frame)
    # 播放器 app 关窗即退；截图工具里的播放窗关掉只是关掉，进程还得留着截图
    win.quit_on_close = not CFG.main_window
    win.show()
    win.raise_()
    win.activateWindow()
    _win = win
    win.destroyed.connect(_forget)
    return len(good)


def _boot(api) -> None:
    """播放器 app 启动：开一个空窗，等人拖文件进来。

    register() 阶段禁止建控件（壳的主窗口还没建），所以推到事件循环第一轮。
    """
    global _win
    if _win is not None:
        return
    try:
        from .player import PlayerWindow

        # 播放器 app：带左侧列表（拖进来的片子排在左边，双击切换、播完接下一集）
        win = PlayerWindow([], api, 0, None, list_panel=True)
        win.quit_on_close = True
        win.show()
        win.raise_()
        win.activateWindow()
        _win = win
        win.destroyed.connect(_forget)
    except Exception as e:
        log(f"[media] 播放器窗口创建失败: {e}")


def _raise_win() -> None:
    """单实例唤起：把播放器窗提到前面（壳没有主窗口可抬）。"""
    global _win
    w = _win
    if w is None:
        return
    try:
        w.showNormal()
        w.show()
        w.raise_()
        w.activateWindow()
        w.setFocus()
    except RuntimeError:
        _win = None


def register(api) -> None:
    global _api
    _api = api

    api.publish(
        OPEN_SERVICE,
        lambda paths, index=0, on_frame=None: open_video(paths, index, on_frame),
    )

    # main_window=false = 这个 app 没有壳主窗，界面全归插件
    if not CFG.main_window:
        QTimer.singleShot(0, lambda: _boot(api))
        api.on_second_launch(_raise_win)

    api.log("播放器已就绪")
