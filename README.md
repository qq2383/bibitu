# Bibitu

<p align="center">
  <img src="assets/bibitu-logo-transparent.png" alt="Bibitu" width="150">
</p>

<p align="center"><b>Screenshot. Screen recording. Annotated gallery. Video player.</b><br>
One small desktop app for all four — on Windows and macOS.</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Qt-PySide6-41CD52?logo=qt&logoColor=white" alt="PySide6">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS-4E5866" alt="Windows / macOS">
  <img src="https://img.shields.io/badge/license-Apache%202.0-1f6feb" alt="Apache 2.0">
</p>

<p align="center">
  <img src="docs/screenshots/gallery.png" alt="Bibitu gallery" width="49%">
  <img src="docs/screenshots/player.png" alt="Bibitu Media player" width="49%">
</p>

One shell, two apps, both driven by a manifest:

| App | What it does | Plugins |
|---|---|---|
| **Bibitu** | Screenshots, recording, gallery, annotated image viewer, casual video playback | `capture` + `media` |
| **Bibitu Media** | A standalone player for local files and m3u8/HLS streams | `media` |

The only difference between the two is `manifest.json` — no product-specific branches in the code.

> Versions: Bibitu 3.0.0-dev1 · Bibitu Media 0.2.0-dev1. In daily use on Windows.
> The macOS backend (hotkeys, window picking, full-screen capture, trash) is wired up but
> **has not been verified on real hardware yet**. Recording and click-to-capture-a-window are
> Windows-only for now. Linux is import-only.

## Highlights

**Screenshots** `Alt+Q` — full-screen overlay for region capture; click to grab an entire window,
even when another window covers it; `Alt+Shift+Q` for a 3-second delay. Full annotation toolkit:
rectangle, ellipse, arrow, brush, mosaic, text, numbered steps, text extraction, pin-to-screen
and undo. Everything lands in the gallery automatically. **Pin** keeps a capture on top of
everything else so you can copy from it without switching windows.

**Screen recording** `Alt+W` — select a region, confirm, record MP4 (H.264 / 30 fps / 10-min cap),
and it goes into the same gallery. Press the hotkey again to stop. All three global hotkeys are
remappable in settings; conflicts are rejected up front instead of failing silently.

**Gallery** — a thumbnail wall of captures and recordings. Filter by All / Images / Videos or by
folder (archive, Desktop, Downloads, Pictures, plus folders you add). Six sort orders × direction
and three thumbnail sizes, all persisted. Double-click an image to annotate, a video to play, or
right-click for annotate / reveal / copy path / move to trash.

**Image viewer** — opens straight into annotation mode. Zoom follows the cursor; drag with
Space + left click, middle click or the empty area; rotate ±90° with annotations intact;
`←/→` walks the folder; `Ctrl+0` fits to the window and `Ctrl+1` returns to 1:1. Small images
stay at 1:1 — scaling up only interpolates pixels, it adds no detail.

**Video player** — play on open, frame stepping, eight speed steps from `0.5×` to `3×`, frame
export, and fullscreen with a floating control bar that hides after 2.2 seconds of mouse idle
without stealing screen space. Playback position is saved on close, on episode change and every
15 seconds, so you pick up where you left off. The left panel gives you Recent plays and a
three-level categorised library with natural sorting (`Episode 2` before `Episode 10`), drag
reordering and three play modes (sequence / loop / single).

**Network streams** — `.m3u8` goes through a local `127.0.0.1` relay by default: segment caching
on disk (2 GB cap, least-recently-read evicted) plus six prefetch threads, so scrubbing back never
re-downloads. The grey band on the seek bar shows how far you've cached. A rejected direct
connection (403 / HTML instead of media) automatically retries through the relay.

**The shell provides** — four themes (dark, light, cream, pink-white; the Windows title bar
follows), English and Simplified Chinese (English is the source language — drop in a
`lang/*.json` to add another), system tray, single-instance activation, global hotkeys and
plugin fault isolation — a broken plugin is rolled back without killing the others.

## Shortcuts

| Key | Action |
|---|---|
| `Alt+Q` | Screenshot (region) |
| `Alt+Shift+Q` | Delayed screenshot (3 s) |
| `Alt+W` | Start / stop recording |
| `Ctrl+D` | Pin image on top |
| `Ctrl+0` / `Ctrl+1` | Viewer: fit to window / actual size |
| `←` `→` | Browse images; seek ±5 s while playing |
| `Space` | Play / pause |
| `[` `]` | Speed down / up |
| `Ctrl+E` | Grab a frame (in Bibitu: save PNG and open the annotation window) |
| `Ctrl+O` / `Ctrl+U` | Player: open file / open URL |
| `F` / `Esc` | Fullscreen / exit fullscreen |
| `L` | Player: toggle the side panel |
| `Home` | Restart from the beginning (clears saved position) |
| `PageUp` / `PageDown` | Previous / next episode |

## Run it

The only hard dependency is PySide6 (`pip install pyside6`). `winsdk` is optional — without it
only the text-extraction tool refuses to run.

```bat
run.bat              rem = Bibitu (apps\bibitu)
run.bat player       rem = Bibitu Media (apps\player)
```

With a console for debugging:

```bat
py -3.12 apps\bibitu\main.py
py -3.12 apps\player\main.py
```

Developed on Python 3.12.10 / PySide6 6.12.0 (QtMultimedia uses the FFmpeg backend, which is
required for frame extraction).

Portable build (onedir: `apps/`, `plugins/`, `lang/` and `assets/` sit next to the exe, so
plugins can be dropped in without rebuilding). Each run picks an empty output directory and
never overwrites a previous build:

```bat
py -3.12 scripts\build_windows.py
rem output: dist\release<N>\Bibitu\, BibituMedia\, plus matching zips
```

## Status

The shell and plugin system are complete. `capture` (screenshot / recording / gallery /
annotation) and `media` (the player core shared by both apps) are in daily use. Still missing:
subtitles and audio-track switching, DRM, exporting the playlist as m3u, video thumbnails in
the gallery and an audio plugin — see "还没接（下一步）" at the bottom of this file.

## License

Apache License 2.0 — see [LICENSE](LICENSE). Commercial use, modification and redistribution
are allowed as long as the copyright notice and license text are retained.

---

## 开发文档（中文）

下面是原有的实现笔记：目录结构、插件机制、manifest 字段、已做清单与待办。

## 结构

```
apps/
  bibitu/               入口 + manifest.json + 自己的图标
  player/
core/                   共用壳，不认识任何具体产品
  config.py             app 身份与行为（读 manifest，见下）
  boot.py               启动引导：manifest → 任务栏身份 → QApplication → 单实例
  paths.py              目录约定 + 日志（可写目录按 app 分开：data/<slug>/）
  settings.py           settings.json（跟程序目录走，不写注册表）
  icons.py              托盘/窗口图标、齿轮图标
  theme.py              4 套 Palette + QSS 生成（改颜色只改这里）
  i18n.py               多语言：英文为源语言，lang/*.json 可插拔
  qtlang.py             Qt 内置控件的翻译（qtbase_*.qm：文本框右键菜单、文件对话框）
  api.py                插件门面 ShellAPI + 顶栏按钮表 + 页面表
  plugin_loader.py      扫 plugins/ 目录、import、调 register(api)、按清单裁剪
  menus.py              菜单注册表（托盘 / 齿轮菜单的底层）
  dwm.py                Windows 标题栏配色（跟主题深浅走）
  window.py             主窗口：顶栏 / 页面栈 / 底栏
  tray.py               系统托盘：主界面·设置·退出 + 注入区
  single_instance.py    QLocalServer 单实例唤起（锁名 = app_id）
  app.py                组装层（窗口与托盘互不认识，全靠这里接线）
lang/
  en_US.json            源语言（只有 _name，词条就是代码里的英文原文）
  zh_CN.json            简体中文
  _template.json        给外人翻译用的模板，照着复制改名
plugins/                插件目录（下面每个子目录一个插件）
  capture/              截屏 / 录屏 / 图库 / 看图标注（bibitu 的主功能）
    plugin.py           托盘·顶栏·热键·图库页的装配
    video.py            —（已搬到 media 插件）
    frames.py           取帧落地：存 PNG → 刷图库 → 开标注窗
  media/                播放器内核，两个 app 共用
    plugin.py           发布服务 media.open_video / 播放器 app 自己开窗
    player.py           PlayerWindow：播放·进度·倍速·逐帧·全屏·取帧（回调注入）
    seekbar.py          自绘进度条：底槽 / 已缓存灰带 / 已播 三段 + 自己的鼠标映射
    playlist.py         左侧面板：最近播放 + 按分类分组的媒体库（名称/地址/分类）
    plist.py            上次的列表：{n,u,c} 条目 + 分类顺序（data/<slug>/media/plist.json）
    recent.py           最近播放（data/<slug>/media/recent.json，显示 10 存 20）
    hls.py              网络流转中（从 bibitu_old/stream.py 搬来，分片缓存 + 预读）
    playpos.py          播放进度库（data/<slug>/media/playpos.json）
    settings.py         播放器自己的设置（倍速 / 音量 / 窗口几何 / 折叠 / 缓存开关）
    icons.py            播放器按钮图标
  demo/                 示例插件：四个注册点各用一次，可以照抄
    plugin.py
    lang/zh_CN.json     插件自己的词条，只写它自己那几条
assets/
  bibitu.ico            原图标（托盘、窗口、任务栏）
  bibitu-256.png        原图标 png
  bibitu-logo-transparent.png  留给图库空态的大图
```

## manifest（app 的全部差异）

`apps/<name>/manifest.json`，读不到就用默认值（能跑，但身份是 bibitu）。

| 字段 | 作用 | 缺省 |
|---|---|---|
| `app_id` | 单实例锁名 + 任务栏图标分组 | `Bibitu.Desktop.v3` |
| `slug` | 可写目录名 `data/<slug>/` | `bibitu` |
| `name` / `title` | 应用名（日志/托盘提示）/ 窗口标题 | `Bibitu` / `Bibitu`（title 写英文原文，译文放语言包） |
| `version` | 底栏与日志显示的版本 | `3.0.0-dev1` |
| `icon` | 相对 manifest 所在目录的图标 | 内置 `assets/bibitu.ico` |
| `plugins` | 白名单；`null` = 装全部；`[]` = 一个不装 | `null` |
| `start_visible` | 启动是否显示主窗（热键驱动的 app 可关） | `true` |
| `main_window` | 壳要不要建「顶栏 + 页面 + 状态栏」那个主窗。`false` = 界面全归插件（播放器），第二次启动唤起也只会抬插件的窗 | `true` |
| `close_to_tray` | 关窗 = 收托盘（`true`）/ 真退出（`false`） | `true` |
| `tray` | 要不要显示托盘图标 | `true` |

`app_id` 和 `slug` 必须两个 app 各不相同：前者决定单实例锁名（相同就会互踢），
后者决定配置目录（相同就会互相覆盖主题和插件清单）。

`plugins` 是硬白名单：目录里有但不在清单里的插件不会被 import，日志里记一句
「不在 X 的清单里，跳过」。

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

`api` 是 `app.api.ShellAPI`，五个注册点：

| 注册点 | 落在哪 | 说明 |
|---|---|---|
| `api.tray_menu` | 托盘右键菜单 | 默认进 `top` 区，也就是「打开主界面」上面 |
| `api.settings_menu` | 齿轮设置菜单 | 默认进 `main` 区（主题/语言之后、「设置…」之前） |
| `api.settings_panel` | 「设置…」点开的对话框 | 传工厂（`parent → QDialog`）+ 可选 `on_saved`；只有一个面板就直接开，多个先弹菜单选 |
| `api.bar` | 顶栏按钮 | `section="left"` / `"right"`，齿轮永远在最右 |
| `api.pages` | 主界面内容页 | 传工厂不传实例；页数 > 1 才长出切换条 |

`api.settings_menu` 是往菜单里塞一个**入口**，`api.settings_panel` 才是交出**对话框本身**。
齿轮菜单和托盘菜单的「设置…」都开注册在 `settings_panel` 里的东西 ——
插件只负责造 QDialog，什么时候 exec、关掉之后做什么（重装热键、刷界面）由壳决定。
想在别处再给一个设置入口，调 `api.open_settings()`，别自己再造一个对话框。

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

- **一仓两 app**：`core` 共用壳 + 两个 manifest；身份/图标/插件清单/关窗行为全走清单
- 主窗口 1180×760：顶栏 / 页面栈 / 底栏，深色主题
- **图库左侧栏（照 bibitu_old 搬的，240px）**：`位置` 组 = 全部（图片 + 视频）/ 图片 / 视频，
  `文件夹` 组 = Bibitu 存档 / 桌面 / 下载 / 图片文件夹（存在才列）+ 自己加的目录（落盘），
  底部 `+ 添加文件夹`。点文件夹切目录、点位置切筛选，两组合用一套选中态（一行亮），
  状态栏跟着报数量
- **主题 4 套**：深色 / 浅色 / 奶油 / 粉白，齿轮 → 主题，点了立刻换，标题栏跟着变深浅
- **多语言**：英文（源）/ 简体中文，齿轮 → 语言，可选「跟随系统」；`lang/*.json` 放进去就多一门
  界面文案走 json，Qt 自己生成的那部分（文本框右键菜单的剪切/复制/粘贴/全选、文件对话框
  的「打开/取消」）另装 PySide6 自带的 `qtbase_<code>.qm`，切语言时跟着换、切回英文就撤掉
  窗口标题也走 json：manifest 里 `title` 写英文原文（`Bibitu`），语言包给译文（`比比图`）；
  主窗切语言会立刻重设标题，看图/播放/钉屏是开窗时取当前语言
- **插件机制**：扫 `plugins/`、五个注册点、故障隔离、API 版本校验、白名单裁剪
- **设置入口**：齿轮菜单和托盘的「设置…」开的是插件注册的设置面板（截图插件交出
  「截图设置」）；只有一个面板就直接开，多面板先弹菜单选；保存失败原地报错、不关窗
- 首次启动屏幕正中（优先鼠标所在那块屏），之后位置大小记在 `data/<slug>/settings.json`
- 关窗口的行为按 manifest：`close_to_tray=true` 收进托盘（bibitu），`false` 直接退出（player）
- 托盘左键打开主界面，右键「截图 / 延时截图 / 录屏 / ─ / 打开主界面 / 设置… / 退出」
  （只留高频项：打开存档目录在图库左侧栏、打开图片在顶栏，不往托盘里堆）
- **顶栏左侧三个按钮**：截图（裁剪框）/ 录屏（圆点）/ 打开图片（相框），全部接真功能，
  图标按 24px 显示（18 太细，深色底上不够跳）
- **顶栏右侧两个**：排序（6 种：时间/文件名/大小 × 升降）、缩略图大小（110/160/220），
  紧贴齿轮。选了就写进 `data/<slug>/capture/capture.json`，下次开还是这个排法
- **截图插件（capture，主打）**：搬自 bibitu_old，全局热键 `Alt+Q` + `Alt+Shift+Q` 延时 3 秒
  + 全屏遮罩 + 单击选中整窗（被遮挡也能截它自己的内容）
  + 标注工具全套（矩形/椭圆/箭头/画笔/马赛克/文字/序号/取字/钉屏/撤销）+ 自动存档
- **录屏**：框选 → 确认条 → 录（mp4 / h264 / 30fps）→ 停止 → 存进同一个目录，10 分钟上限。
  全局热键 **`Alt+W`**（和截图的 `Alt+Q` 同一排，手腕不用挪），录制中再按一次 = 停；
  三颗热键都在设置里可换，撞键会当场拦下来
- **打开 / 看图**：打开就是**可标注状态**，工具条直接摊在顶栏。窗口最小宽度按顶栏
  编辑态的真实需求算（约 1060px），不会缺按钮。
  **打开即自适应**：图比窗口大就缩到整图可见；小图保持 1:1 **不放大** ——
  截图放大只是插值糊一层，细节并不会多出来。窗口尺寸按图给（宽至少放得下顶栏），
  不会为了「填满」把窗口撑成一片空白。
  **适应窗口是一个模式**：开着的时候拉窗口 / 翻页 / 旋转都会自动重算，用滚轮或
  `− % +` 之后就退出（你已经有自己想看的倍率，不再替你改）。
  顶栏最左那颗四角括号是**适应窗口**（`Ctrl+0`），百分比按钮点一下回 1:1（`Ctrl+1`）；
  滚轮缩放（跟着鼠标指的位置走，图比视口小时在空白处滚也认；Shift+滚轮上下滚图）；
  **放大后拖图**三条路：按住空格 + 左键拖 / 中键拖 / 没拿工具时左键直接拖空白处
  （点中标注、控制点、拿着形状工具时左键仍归它们，不会被拖图抢走）；
  **左右旋转 90°**（顶栏两颗圆弧箭头，标注跟着一起转、仍可继续编辑，转完自动回 fit；
  只改视图不改原文件，要留存得点「另存」；转过没另存的话切图前会问一句）；
  `‹ 3/12 ›` / `←/→` / `PageUp/PageDown` 翻同目录的图（单窗口复用，不越开越多）。
  **钉屏**在这扇窗里也管用（Ctrl+D / 工具条那颗图钉），复制 / 另存 / 钉屏之后图片
  下方会浮一句提示，不会点完没回响。有标注没另存时切图会先问一句
- **主界面就是图库**：截图 + 录屏的缩略图墙（视频用播放标记，不抽首帧）。
  双击图片进内置标注窗口（就是顶栏「打开」那个窗口，能接着标注/复制/另存），
  双击视频进**内置播放器**（同目录的视频一起排上，`‹ ›` 翻）；
  右键「标注」直接进编辑态，也能定位/复制路径/删到回收站，多选「打开」批量进窗口
- **内置视频播放**（`plugins/media/player.py`，两个 app 共用一份）：打开即播，
  底部一条控制条 ——
  上一集 / 退一帧 / 播放暂停 / 进一帧 / 下一集 / 进度（可拖）/ `0:12 / 1:30` /
  倍速 / 取帧 / 静音 + 音量 / 全屏（播放器 app 尾部还多「播放模式」「列表」两颗）。
  键盘：`Space` 播放暂停、`← →` ±5 秒、`[ ]` 倍速减/加档、`Home` 回到开头、
  `Ctrl+E` 取帧、`Ctrl+O` 打开文件、`↑ ↓` 音量、`M` 静音、`F` 全屏、`Esc` 退全屏、
  `PageUp/PageDown` 换片、`L` 收放列表、`Delete` 从列表移除。
  画面上**单击**暂停（延迟 220ms 判断，不会和双击抢）、**双击**全屏。
  **全屏控制条**：挂在一个置顶的原生浮层窗上（画面铺满整屏，条压在画面底边，
  不挤占画面高度），底色取主题面板色 + 72% 不透明度，能透出底下的画面；
  鼠标停 2.2 秒整条收起、一动就回来（光标压在条上时只重新计时；暂停态不收）。
  退出全屏后条挂回原布局，恢复不透明。
  **倍速**：底栏那颗文字按钮（`0.5×`～`3×` 八档），点开菜单选，当前档打勾；
  选完写进 `media.json` 的 `player_rate`，下次开窗还是这个速度（音量、窗口位置
  大小也一起记）。**音量**拖到 0 自动静音，拉回来还原，下次开窗沿用。
  **进度记忆**（`playpos.py`）：关窗、切集、播放中每 15 秒各落一次盘，下次打开
  同一个文件接着放，浮一句「已从 0:24 继续 · 按 Home 从头」。只看了一半才算 ——
  剩不到 25 秒当看完，下次从头；40 秒以下的短片不记。`Home` 是明确要重看，
  顺手把记录清掉。记录单独存 `data/<slug>/media/playpos.json`，不混进设置。
  **取帧**（`Ctrl+E` / 底栏相机键）：只有接了 `on_frame` 回调的窗口才有 ——
  截图工具里 = 存 PNG 进存档目录并打开标注窗（`capture/frames.py`）；
  播放器 app 里不建这个按钮，媒体播放器不该挂标注入口。
  逐帧按元数据里的帧率走（读不到按 30fps 估），点完报「第 N 帧 · 几秒」。
  播完按钮变「再看一遍」，点一下从头来，同时清掉进度记录。切集 / 关窗都会
  `stop` 并释放 source，不占着文件和解码器
- **播放器 app（Bibitu Media）**：`run.bat player`，manifest 里 `main_window=false`，
  插件自己开一扇窗；空窗会提示「把视频拖进来 · Ctrl+O 打开文件 · Ctrl+U 打开链接」。
  面板右上角「＋」点开是个菜单：**添加视频文件 / 打开链接…**（不再一按就弹文件框）。
  「打开链接」是可拖大的多行输入框（长 m3u8 地址任意位置折行，不再一行截断）。
  续播是静默的 —— 不弹提示，进度自动接上。
  **主题 / 语言**：控制条**最右端**齿轮「外观」按钮，菜单里选主题（深色/浅色/奶油/粉色）
  和语言（跟随系统 / 已装语言包），当前项打勾。播放器 app 没壳主窗口和托盘，这是它唯一的
  切换入口；切换立即整窗重绘（控制条、侧栏、进度条、图标、文字都跟着变），和设置写同一处。
  **左侧面板**（240px）：开关放在控制条**最左端**「列表」按钮（带按下态）和 `L` 快捷键，
  面板顶上不放收起按钮，免得误点把侧栏搞没。每次启动都展开，收起只在本次窗口有效，
  不写盘（避免下次打开「列表没了」）。左边缘也不留常驻窄边。上面「最近播放」，
  下面按分类分组的媒体库；一级组头带强调色竖条、二级分类缩进、正在播的 ▶ 用
  强调色、时长用弱色右对齐 ——

  ```
  ▾  最近播放        3    ← 一级组头可点，收起成一行；右边是条数
     流浪地球 2       2:05
  ▾  媒体库          4    ← 一级组头：整层可收，空库时也是拖放落点
      ▾  动作        2    ← 二级：分类组头，缩进一级
         01  流浪地球 2   2:05   ← 条目缩进两级
         02  疾速追杀 4   2:11
      ▾  爱情        1
         03  爱在黎明破晓前 1:49
      ▸  纪录片      1    ← 折起来了，只留一行
  ```

  - **条目三样东西**：名称（显示用，可以起得比文件名好认）、地址（本地路径或
    m3u8 链接）、分类。右键「编辑名称 / 地址 / 分类…」改这三样；名称留空退回
    文件名，分类留空归「未分类」并永远排在最后。改地址时进度和「最近播放」
    一起搬过去，不会丢「刚看到一半」
  - **分类**：右键组头或空白处「新建分类…」；组头还能重命名、删除。分类只是
    给条目贴标签，**播放顺序 = 面板从上到下**：分类顺序优先、同分类内保持原
    顺序、未分类垫底。所以挪了分类，列表会跟着重排，但当前播的那条不跳。
    删分类不删条目（里面退回未分类），清空列表也不删分类架子 —— 那是用户
    自己建的目录结构
  - **拖放整理**：媒体库里的条目可以拖到分类组头 / 媒体库组头（归「未分类」）/
    另一条目上；从资源管理器拖文件 / 文件夹进来也能直接落到目标分类（只追加、
    不自动开播）。拖到条目**上半截 = 插到它前面**，下半截 = 插到它后面，一次拖
    多条保持相对顺序；拖到空白处 = 归未分类并放末尾。最近播放是按时间自动排的，
    不收拖放。拖动时目标行会画一条强调色插入线、落到分类时高亮那个组头，
    松开前就能看清会插到哪。三层组头都能单击折叠，状态写进 `media.json`，下次开窗照样
  - **最近播放**（`recent.py`）：打开过的片子自动排在最前，显示 **10 条**、
    文件里留 **20 条**（换盘/改名的会被剔掉，留余量让显示区常满）。十条正好
    一屏（一行 29px），再多就成了第二个列表，失去「最近」的意义。点其中一项：
    已经在库里就直接播，不在库里就**加进库**再播 —— 不拿它所在目录去覆盖整库，
    否则分好的类、起好的名字会一次清掉；右键可「从最近播放移除 / 清空」，
    都不动磁盘文件
  - 拖文件 / 文件夹进来都是**追加**（递归取可播文件）。要清空请用右键「清空列表」
  - 自然排序：`第2集` 在 `第10集` 前面，不按字典序（同分类内保持这个顺序）
  - 单击只选中、双击才播（单击就播会让「最近播放」重排，双击的第二下落到
    挪上来的那一行上，画面莫名其妙跳回去 —— 真实踩过）。`Delete` 从所在的组
    移除（不删文件）；右键「播放这一项 / 编辑名称·地址·分类 / 移除 / 清空」
  - 每项后面挂时长：后台排一个探测队列一个一个问（`PROBE_TIMEOUT_MS` 1.8 秒放弃），
    探不到就不显示，绝不为了个时长把列表卡住。最近播放那组不探测 —— 直接读记录里
    上次拿到的时长
  - **连播**：底栏那颗模式文字按钮在「顺序 / 循环 / 单集」之间轮换 ——
    顺序 = 播完接下一集、到末尾停；循环 = 末尾回第一集；单集 = 原地重播。
    连播只在带列表的窗口里生效，图库点进来的窗口播完就是播完
  - **列表持久化**（`plist.py`）：关窗落 `data/<slug>/media/plist.json`（v2：
    `{"items":[{"n","u","c"}], "cats":[...]}`），重开列表、名字、分类、停在哪一集、
    播放模式全恢复；恢复时不自动出声，也不弹续播提示。
    已经不在的文件读的时候自动剔掉；老版本那种纯路径数组读进来自动升级
  - **链接 / m3u8**：`Ctrl+U`（或列表右键「打开链接」）粘地址就能播，剪贴板里
    已经是 http(s) 链接时自动预填到可拉伸的多行输入框（长链接完整可见）。`.m3u8` / `.m3u` 也算可播文件，拖进来、
    图库双击都能用。**直播流**（没有 ENDLIST、`duration=0`）没有进度条、
    不能拖也不能逐帧，进度库直接拒记 —— 这些都走现有的直播分支，
    没有额外开关
  - **网络流本地中转**（`hls.py`）：网络上的 `.m3u8` **默认先起一个
    `127.0.0.1:随机端口` 的中转**，播放器只跟中转说话。起它不是为了防盗链，
    是为了它附带的两件事：**分片落盘缓存**（`%LOCALAPPDATA%\Bibitu\stream\`，
    2GB 上限、按最久没读的删）和 **6 线程预读**（窗口 160 片，跟着播放位置走）。
    Qt 自己取 HLS 是一块接一块的单连接，站点按连接限速时一根连接吃不满带宽，
    拖回去看过的地方还得整块重下；走中转以后这两条都没了。
    **进度条上的灰带就是「已经缓存到哪儿」**（鼠标停上去显示 `已缓存到 3:20`），
    灰带按「从当前位置往后一路连续有盘」算，跳一段就断开重算 —— 和网页播放器一致。
    中转会把 m3u8 里每条 URI（分片 / 子列表 / AES key / init 段）改写成中转地址，
    Range 与 206 透传，所以 mp4 直链也照样能拖。直连被拒（403 / 上游回一段 HTML）
    时也会自动起同一个中转再试一次，浮一句「直连被拒 · 正在改走本地中转重试」
  - `media.json` 里的三个开关：`hls_cache=false` 让 m3u8 回到「直连优先」
    （失败再按 `hls_auto` 决定要不要中转）—— 排查「卡是不是中转造成的」时用；
    `hls_auto=false` 关掉失败后的兜底；`hls_referer` / `hls_ua` / `hls_cookie`
    可覆盖默认头（要登录态才填 Cookie）
- **左栏自定义文件夹**：`+ 添加文件夹` 加进来的目录写进 `capture.json` 的
  `gallery_dirs`，下次打开还在；右键那一行能「从左栏移除」（当前正停在里面就退回存档目录）。
  固定项（存档/桌面/下载/图片文件夹）没有删除菜单
- 第二次启动唤起已有实例；**两个 app 互不干扰**（锁名不同，可同时跑）
- 全程序零系统通知

## 技术上已经验证过的（2026-12-10）

视频能不能播是这套架构的前提，先测了再动结构：

- PySide6 6.12 的 QtMultimedia **默认走 FFmpeg 后端**（`QT_MEDIA_BACKEND` 不用设）
- 本机 5 个 mp4（h264 + aac，360×656 ~ 1472×860）全部正常：duration、分辨率、首帧都对
- 抽帧能力：FFmpeg 后端 3 秒收 78–90 帧，MediaFoundation 后端只有 3 帧 —— 要抽帧必须用 FFmpeg
- 音频：wav 与 mp4 里的 aac 都能播
- 体积代价：`avcodec-63` 等 5 个 DLL + `ffmpegmediaplugin.dll` 共约 20MB
- **HLS（2026-12-11 补测）**：本地 `index.m3u8`+`.ts` 切片、`http://` VOD、
  多码率 `master.m3u8` 全部能播，duration 正确、`seekable=True` 且 seek 生效；
  无 ENDLIST 的直播流 `duration=0 / seekable=False`。**不用加任何依赖、
  不用 ffmpeg 子进程**
- **没验证**：mkv / HEVC / mov / 内嵌字幕 / 多音轨（本机没有这类素材），
  以及需要 Referer/UA 的防盗链源（Qt 给不了请求头）

## 截图插件（plugins/capture）

整个插件是把 bibitu_old 的截屏核心搬过来再套壳，不是重写：

| 文件 | 来源 | 改了什么 |
|---|---|---|
| `overlay.py` | bibitu.py 329~1171 行 | 只换 import；`CFG`/`cfg()` 指向插件自己的 settings |
| `editor.py` | editor.py 2683 行 | 只换 import（`naming` 改相对、`plugin_host` 换空实现、`T` 接壳） |
| `naming.py` | naming.py | `from i18n import T` → `core.i18n` |
| `winpick.py` | winpick.py | 原样 |
| `pin.py` | pin.py | 只换 import（钉屏） |
| `settings.py` | settings.py 407 行 | `_app_base()` 改指 `data/<slug>/capture/`，配置文件名 `capture.json` |
| `prefs.py` | prefs.py 只抽截图段 | 新写：热键录制 / 存档目录 / 自动存档 / 命名模板 |
| `recorder.py` | recorder.py 559 行 | 只换 `T` 的 import（录屏本体，没动一行逻辑） |
| `record.py` | App 里 6 个方法 | 新写：把录制流程串成对象（框选→确认条→录→停） |
| `viewer.py` | viewer_demo.py 26KB 抽骨架 | 看图 / 标注窗：默认编辑态、滚轮缩放、拖图、左右旋转、同目录翻页 |
| `gallery_page.py` | — | 新写：缩略图墙（老 gallery.py 56KB 绑着 viewer/播放器，没搬） |
| `frames.py` | — | 新写：取帧落地（存 PNG → 刷图库 → 开标注窗），从旧 video.py 里抽出来 |
| `media.py` | media.py 152 行 | 只剩转发层，判定逻辑已搬到 `core/mediafile.py` |

**media 插件**（两个 app 共用，2026-12 从 capture/video.py 抽出来）：

| 文件 | 来源 | 改了什么 |
|---|---|---|
| `player.py` | capture/video.py 822 行 | 砍掉 capture 依赖：取帧改成 `on_frame(img, title)` 回调注入；无回调时不建取帧按钮；加空窗提示、拖放、Ctrl+O、窗口几何记忆；倍速/音量存 `media.json` |
| `playlist.py` | — | 新写：左侧两级列表（最近播放 / 当前列表）+ 自然排序 + 折叠 + 时长探测队列 + 右键菜单 |
| `plist.py` | — | 新写：上次的列表 / 停在哪集 / 播放模式（`plist.json`） |
| `recent.py` | — | 新写：最近播放（`recent.json`，显示 10 存 20，剔掉已不在的文件） |
| `seekbar.py` | — | 新写：自绘进度条 —— 底槽 / 已缓存 / 已播三段 + 自己的鼠标映射 |
| `hls.py` | bibitu_old/stream.py 1149 行 | **整份搬过来**，只加可选的 `ua` / `cookie` 参数、改抬头；分片缓存、预读、AES key 改写、Range 透传都是老的现成实现 |
| `playpos.py` | capture/playpos.py | 目录改 `data/<slug>/media/`，跟 app 走；键支持 URL |
| `settings.py` | — | 新写：`media.json`（倍速 / 音量 / 窗口几何 / 列表折叠 / `hls_*`），不做热键那套 |
| `icons.py` | capture/icons.py 播放器段 | 原样复制 8 个绘图函数 + 补一个列表图标（插件间不许 import，复制比共享现实） |

插件间调用走 `api.publish` / `api.request`（`core/api.py` 的 `SERVICES`）——
插件是动态加载的，`import` 兄弟插件会拿到第二份实例，图标/缓存/单例全分叉。

**配置落点**：`data/<slug>/capture/capture.json`（截图设置）、
`data/<slug>/media/media.json`（播放器设置，含 `hls_*` 三条请求头与两个缓存开关）、
`data/<slug>/media/playpos.json`（进度）、`data/<slug>/media/plist.json`（上次的列表）、
`data/<slug>/media/recent.json`（最近播放）。
分片缓存不在项目目录里：`%LOCALAPPDATA%\Bibitu\stream\`（2GB 上限，
别放进 TEMP —— 磁盘清理会把它整份清掉）。

热键为什么必须是系统级而不是 `QShortcut`：截图要在别的程序在前台时响应，
QShortcut 出了本窗口就失效。注册失败（被输入法/别的软件占）要说人话，不能静默。

### 平台支持（2026-12-12）

只做 **Windows + macOS**，Linux 只保证 import 不崩、整屏截图能用，不承诺体验。
上层只认 `platform_backend.py` 这一组接口，平台差异全在后端：

| 文件 | 职责 |
|---|---|
| `platform_backend.py` | 按 `sys.platform` 路由：Win / Mac / 其他 |
| `winpick.py`、`win_hotkeys.py`、`win_grabber.py` | Windows 原实现，从已验收代码原样搬出，行为没改 |
| `mac_backend.py` | Carbon 热键 + Quartz 窗口识别 + 权限探测 + `QFile.moveToTrash` |

Mac 已接：全局热键（`RegisterEventHotKey`，**不需要辅助功能权限**）、窗口识别、
整屏截图（Qt `grabWindow`）、回收站、权限探测与系统设置引导。
Mac 未接：**录屏**（入口不注册）、单击抓整窗（退化成在整屏底图上框选那块区域）。

macOS 权限必须用户自己点（系统不让代码代劳）：「系统设置 → 隐私与安全性 →
屏幕与系统音频录制」勾上后**要重启 app**。adhoc 签名的 cdhash 每次构建都变，
TCC 会当成另一个应用、授权反复失效；正式发版要用 Developer ID 签名 + 公证，
且 bundle id 从头到尾不能改。

**Mac 侧代码尚未在真机验证**（本机只有 Windows）。权限弹窗、Retina 坐标、
全屏空间这三样虚拟机和 CI 都验不出来，必须在 Mac 上实测。

## 还没接（下一步）

- **字幕 / 音轨**：外挂 srt/vtt 自动同名加载、时间轴偏移、多音轨切换都还没做。
  QMediaPlayer 的轨道接口很窄（`setActiveAudioTrack` 之类），要先确认 FFmpeg
  后端认不认，再决定是自己叠字幕还是交给 QML 那套
- **DRM / 加密 m3u8**：Widevine / PlayReady 不行；AES-128 的 key 地址中转已经
  会改写（`EXT-X-KEY:URI=`），但还没拿真实加密源验过
- 列表还缺：拖拽排序、按文件夹分组、把列表存成 m3u 文件、拖 URL 进窗口
- 最近播放只按「打开过」记，没有「继续看」的进度提示（进度在 `playpos.json`，
  但面板上没显示「看到 42%」）；要的话下一轮加
- 中转的 `hls_referer` / `hls_ua` / `hls_cookie` 目前只能改 `media.json`，
  还没有设置页（media 插件还没注册设置面板）
- 图库里视频抽首帧（老 gallery.py 用 FFmpeg，一屏几十个视频会让打开慢好几秒，先不做）
- 截图插件的图库还没有相册分组、拖拽排序、批量重命名
- **audio 插件**：播放列表 + `mutagen` 读 ID3（Qt 的元数据支持太窄）
- 截图后处理：马赛克以外的模糊/贴纸之类，等用上再说
- 打包：两个 spec（`bibitu.spec` / `player.spec`）。注意 `plugins/` 不在 `_MEIPASS`
  里，靠 `APP_DIR/plugins` 走外部目录，插件才能独立于主程序更新

## 约定

- 绿色版：所有可写文件都在程序目录（`settings.json`、`bibitu.log`、`plugins/`）
- 主题/语言挂在主界面齿轮上，不占托盘菜单的位置
- **界面文字一律英文原文 + `T()`**，中文只在 `lang/zh_CN.json` 里
- **颜色一律取 `Palette` 字段**，QSS 里不许写死色值；加主题只加一个 Palette 常量
- 英文是源语言：`lang/` 整个删掉程序照样跑（只是没有别的语言）
