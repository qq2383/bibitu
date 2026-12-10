# Bibitu 比比图 · 重构骨架

PySide6 模块化重写。当前阶段是**主窗口 + 系统托盘 + 主题/语言 + 插件机制**。
截图、图库这些功能还没做，它们将来以插件的形式接进来。

## 跑起来

```
run.bat
```

或手动：

```
py -3.12 main.py          # 带控制台，调试用
pyw -3.12 main.py         # 无控制台
```

需要 Python 3.12 + PySide6 6.x（本机 3.12.10 / 6.12.0）。

## 结构

```
main.py                 入口：AppUserModelID、QApplication、语言/主题初始化、单实例
app/
  __init__.py           名称与版本（i18n 初始化要先读这里）
  paths.py              目录约定 + 日志
  settings.py           settings.json（跟程序目录走，不写注册表）
  icons.py              托盘/窗口图标、齿轮图标
  theme.py              4 套 Palette + QSS 生成（改颜色只改这里）
  i18n.py               多语言：英文为源语言，lang/*.json 可插拔
  api.py                插件门面 ShellAPI + 顶栏按钮表 + 页面表
  plugin_loader.py      扫 plugins/ 目录、import、调 register(api)
  menus.py              菜单注册表（托盘 / 齿轮菜单的底层）
  dwm.py                Windows 标题栏配色（跟主题深浅走）
  window.py             主窗口：顶栏 / 页面栈 / 底栏
  tray.py               系统托盘：主界面·设置·退出 + 注入区
  single_instance.py    QLocalServer 单实例唤起
  app.py                组装层（窗口与托盘互不认识，全靠这里接线）
lang/
  en_US.json            源语言（只有 _name，词条就是代码里的英文原文）
  zh_CN.json            简体中文
  _template.json        给外人翻译用的模板，照着复制改名
plugins/                插件目录（下面每个子目录一个插件）
  demo/                 示例插件：四个注册点各用一次，可以照抄
    plugin.py
    lang/zh_CN.json     插件自己的词条，只写它自己那几条
assets/
  bibitu.ico            原图标（托盘、窗口、任务栏）
  bibitu-256.png        原图标 png
  bibitu-logo-transparent.png  留给图库空态的大图
```

## 插件

一个插件就是一个目录：

```
plugins/<名字>/plugin.py
plugins/<名字>/lang/zh_CN.json     （可选）
```

`plugin.py` 里只需要两样东西：

```python
API_VERSION = 2                     # 要的壳版本，比壳高就不装

def register(api):
    ...
```

`api` 是 `app.api.ShellAPI`，四个注册点：

| 注册点 | 落在哪 | 说明 |
|---|---|---|
| `api.tray_menu` | 托盘右键菜单 | 默认进 `top` 区，也就是「打开主界面」上面 |
| `api.settings_menu` | 齿轮设置菜单 | 默认进 `main` 区（主题/语言之后、「设置…」之前） |
| `api.bar` | 顶栏按钮 | `section="left"` / `"right"`，齿轮永远在最右 |
| `api.pages` | 主界面内容页 | 传工厂不传实例；页数 > 1 才长出切换条 |

示例（完整版见 `plugins/demo/plugin.py`）：

```python
def register(api):
    api.tray_menu.add(lambda: api.t("Say hello"), do_hello, key="demo.hello")
    api.bar.add(lambda: api.t("Demo"), do_hello, key="demo.bar",
                section="left", icon=lambda: _icon(api))
    api.settings_menu.add(lambda: api.t("Demo settings"), open_cfg, key="demo.cfg")
    api.pages.add(lambda: api.t("Demo page"), lambda: DemoPage(api), key="demo.page")
```

### 硬规矩

- **`register()` 里不许建控件**。要建就注册工厂，等壳去调。加载时机在
  `QApplication` 之后、主窗口显示之前。
- **文案用 `api.t("英文原文")`**，插件自己的词条写在自己 `lang/*.json` 里；
  跟壳撞了壳优先，插件只能补缺。
- **图标颜色取 `api.palette.icon`**。壳重建顶栏时会重新调 `icon` 回调，所以
  切主题能自动跟上；页面里的文字/样式要自己监听 `api.on_theme_changed`。
- **`key` 全局唯一**，同名重复注册 = 覆盖（开发期反复注册是安全的）。
- 一个插件炸了不影响别的：壳会撤掉它注册过的全部东西、记日志、底栏提示，
  然后继续装下一个。API 版本对不上同样跳过。

### 不做的事

**没有热插拔**。装完（或改完代码）重启才生效，跟 FreeCAD 一个路子。
Python 模块卸载不可靠，为此投入不值得。停用插件不用删目录，往
`settings.json` 的 `disabled_plugins` 里加个名字就行。

### 可用的 api 成员

```
api.tray_menu / api.settings_menu   add() / add_menu() / remove()
api.bar  add(text, callback, section=, order=, icon=, enabled=, visible=)
api.pages  add(title, factory, key=, order=, visible=)
api.t(text)                        翻译
api.status(text)                   底栏提示（别自己弹窗）
api.log(msg)                       写 bibitu.log，自动带插件名前缀
api.icon(path)                     从文件加载 QIcon
api.palette / api.theme_id         当前配色
api.on_theme_changed(cb)           切主题后回调，cb(palette)
api.on_language_changed(cb)        切语言后回调，cb(语言代码)
api.off_theme_changed(cb)          动态页面销毁前撤掉
api.refresh()                      注册完想让界面立刻跟新时调
```

## 菜单分区（内部机制）

插件不用管，改壳的人要知道。两张表都是「宿主固定项 + 业务注入项」，
分区之间只要有内容就自动补分隔线，分区内按 `order` 升序：

| 菜单 | 分区顺序 | 归属 |
|---|---|---|
| 托盘 | `top` → `main` → `bottom` → `quit` | main = 打开主界面/设置…，quit = 退出 |
| 齿轮 | `top` → `appearance` → `main` → `bottom` | appearance = 主题/语言，bottom = 设置… |

两个菜单都是**每次显示前按注册表重建**（托盘用 `aboutToShow`，齿轮每次现建），
所以文案跟语言走、勾选态现问、显隐随时生效 —— 插件什么时候注册都行。

## 这一版已经做了

- 主窗口 1180×760：顶栏 / 页面栈 / 底栏，深色主题
- **主题 4 套**：深色 / 浅色 / 奶油 / 粉白，齿轮 → 主题，点了立刻换，标题栏跟着变深浅
- **多语言**：英文（源）/ 简体中文，齿轮 → 语言，可选「跟随系统」；`lang/*.json` 放进去就多一门
- **插件机制**：扫 `plugins/`、四个注册点、故障隔离、API 版本校验
- 首次启动屏幕正中（优先鼠标所在那块屏），之后位置大小记在 `settings.json`
- 关窗口 = 收进托盘，不退出；退出只在托盘菜单
- 托盘左键打开主界面，右键「打开主界面 / 设置… / 退出」
- 第二次启动唤起已有实例（不重复开托盘图标）
- 全程序零系统通知

## 还没接（下一步）

- **截屏**（拉分支做）：遮罩、选区、热键、保存 —— 以插件形式接
- 图库扫描与缩略图墙（`MainWindow.grid` 已就位，是内置空页）
- 设置窗口（齿轮菜单最后一项）
- 打包（`Bibitu.spec` / 绿色版目录）—— 到打包这步再补。注意打包时
  `plugins/` 不在 `_MEIPASS` 里，靠 `APP_DIR/plugins` 走外部目录

## 约定

- 绿色版：所有可写文件都在程序目录（`settings.json`、`bibitu.log`、`plugins/`）
- 主题/语言挂在主界面齿轮上，不占托盘菜单的位置
- **界面文字一律英文原文 + `T()`**，中文只在 `lang/zh_CN.json` 里
- **颜色一律取 `Palette` 字段**，QSS 里不许写死色值；加主题只加一个 Palette 常量
- 英文是源语言：`lang/` 整个删掉程序照样跑（只是没有别的语言）
