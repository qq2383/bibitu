"""core —— 多个桌面 app 共用的壳。

    config          app 身份与行为（从 apps/<name>/manifest.json 读）
    paths           路径与日志（可写目录按 app 分开）
    settings        跟目录走的 JSON 配置
    icons           图标
    theme           配色与 QSS
    dwm             深色标题栏
    window          主窗口（顶栏 + 页面栈 + 底栏）
    tray            系统托盘
    menus           菜单注入注册表
    api             插件门面（ShellAPI）
    plugin_loader   扫描 plugins/ 并调用 register(api)
    single_instance 单实例唤起
    boot            启动引导（两个 app 共用）
    app             组装层

产品名、图标、装哪些插件、关窗算不算退出，全部在 manifest 里 —— 这个包
不认识任何具体产品。
"""

# 壳自身的版本（与各 app 的版本无关，app 的版本在 manifest 里）
CORE_VERSION = "3.0.0-dev1"

__all__ = ["CORE_VERSION"]
