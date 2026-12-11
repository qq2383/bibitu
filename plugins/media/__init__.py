# -*- coding: utf-8 -*-
"""media 插件 —— 播放器内核 + 播放器 app 的窗口。

两个 app 都挂它：

    bibitu（截图工具）  plugins = ["capture", "media"]
        capture 的图库双击视频 → api.request("media.open_video")(...)，
        并把「存 PNG + 开标注」作为 on_frame 传进来
    player（播放器 app） plugins = ["media"]，start_visible=false
        插件自己在事件循环第一轮开一个空窗（拖文件进去就能播）

插件之间只走 api.publish / api.request，不互相 import —— 见 core/api.py。
"""
