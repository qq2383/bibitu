"""Bibitu 比比图 —— 截图 / 看图 / 播放 三合一的绿色桌面工具。

重构版（v3）从零搭骨架，模块拆分：
    paths          路径与日志
    settings       跟目录走的 JSON 配置
    icons          图标
    theme          配色与 QSS
    dwm            深色标题栏
    window         主窗口
    tray           系统托盘
    single_instance 单实例唤起
    app            组装层
"""

APP_NAME = "Bibitu"
APP_TITLE = "比比图"
APP_VERSION = "3.0.0-dev1"

# 单个可执行文件的身份，用于任务栏图标分组与单实例命名
APP_ID = "Bibitu.Desktop.v3"

__all__ = ["APP_NAME", "APP_TITLE", "APP_VERSION", "APP_ID"]
