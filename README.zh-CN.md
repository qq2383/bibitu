# Bibitu

<p align="center">
  <img src="assets/bibitu-logo-transparent.png" alt="Bibitu" width="150">
</p>

<p align="center"><b>截图、录屏、图片标注、视频取帧。</b><br>
Windows / macOS 桌面工具，一套流程走完「截取 → 标注」。</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Qt-PySide6-41CD52?logo=qt&logoColor=white" alt="PySide6">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS-4E5866" alt="Windows / macOS">
  <img src="https://img.shields.io/badge/license-Apache%202.0-1f6feb" alt="Apache 2.0">
</p>

<p align="center">
  <img src="docs/screenshots/gallery.png" alt="Bibitu 图库" width="760">
</p>

[English](README.md)

## 功能

**截图** `Alt+Q` —— 全屏遮罩框选；单击抓取整窗内容，即使被别的窗口挡住也能抓它自己的；`Alt+Shift+Q` 延时 3 秒。标注工具齐全：矩形、椭圆、箭头、画笔、马赛克、文字、序号、取字、钉屏、撤销，自动存档进图库。**钉屏**让截图一直浮在最上层，不用切窗口就能抄上面的内容。

**录屏** `Alt+W` —— 框选、确认、录 MP4（H.264 / 30 fps / 10 分钟上限），存进同一个图库。再按一次热键停止。三颗全局热键都能在设置里改，撞键当场拦下，不会静默失败。

**图库** —— 截图和录屏的缩略图墙。按全部 / 图片 / 视频筛，也能按目录筛（存档、桌面、下载、图片文件夹，加上你自己加的）。6 种排序 × 升降、三档缩略图大小，选了就落盘。双击图片进标注、双击视频播放，右键标注 / 定位 / 复制路径 / 删到回收站。

**看图** —— 打开即是标注态。缩放跟着鼠标走；空格 + 左键、中键或空白处拖图；`←/→` 翻同目录图片；`Ctrl+0` 适应窗口、`Ctrl+1` 回 1:1。小图保持 1:1 —— 放大只会插值糊一层，不会多出细节。

**视频** —— 在图库里双击视频就在窗口里播，支持逐帧、倍速、进度记忆，`.m3u8` 走本地中转（分片落盘缓存 + 6 线程预读，进度条上的灰带是已缓存位置）。`Ctrl+E` 取当前帧、存 PNG 进存档目录并打开标注窗。

**壳提供** —— 四套主题（深色、浅色、奶油、粉白，Windows 标题栏跟着变深浅），中英双语（英文是源语言 —— 丢一个 `lang/*.json` 进去就能加新语言），系统托盘、单实例唤起、全局热键、插件故障隔离 —— 某个插件出问题会被整体回滚，不影响其他插件。

## 插件

Bibitu 支持插件。插件是独立的可选扩展，放在 app 旁的 `plugins/` 目录加载，不属于 Bibitu 本体。本 app 只提供加载机制和稳定接口；插件有什么功能、是否可用、使用条款，由插件提供方自己决定。

## 快捷键

| 按键 | 作用 |
|---|---|
| `Alt+Q` | 截图（框选） |
| `Alt+Shift+Q` | 延时截图（3 秒） |
| `Alt+W` | 开始 / 停止录屏 |
| `Ctrl+D` | 图片钉屏 |
| `Ctrl+0` / `Ctrl+1` | 看图：适应窗口 / 实际大小 |
| `←` `→` | 翻图片 |
| `Ctrl+E` | 取当前视频帧并打开标注 |
| 空格 + 拖动 / 中键拖动 | 平移放大后的图片 |

## 跑起来

唯一硬依赖是 PySide6（`pip install pyside6`）。`winsdk` 可选 —— 没有它只有取字功能用不了。macOS 上另装 `pyobjc-framework-Quartz pyobjc-framework-Cocoa` 才有窗口识别和权限探测；截图、热键、录屏本身走系统框架，不需要 PyObjC。

```bat
run.bat
```

带控制台调试：

```bat
py -3.12 apps\bibitu\main.py
```

在 Python 3.12.10 / PySide6 6.12.0 上开发。QtMultimedia 走 FFmpeg 后端 —— 逐帧需要它，但不用另外装 ffmpeg 可执行文件。

绿色版打包（onedir：`apps/`、`plugins/`、`lang/`、`assets/` 放在 exe 旁边，插件可以直接丢进去，不用重编）。每次打包挑一个空目录，不会覆盖之前的产物：

```bat
py -3.12 scripts\build_windows.py
rem 产物：dist\release<N>\Bibitu\ 及对应 zip
```

## 配置和数据

所有可写文件都在 `data/bibitu/` 下：`settings.json`（主题、语言、窗口位置）、`capture/capture.json`（截图设置、存档目录、图库目录、排序和缩略图大小）、`media/media.json`、`media/playpos.json`、`media/plist.json`、`media/recent.json`。流缓存放在项目外 `%LOCALAPPDATA%\Bibitu\stream\`，上限 2 GB。

## 状态

壳与插件系统在 Windows 上日常使用。macOS 上热键、整窗抓取、录屏、窗口识别和回收站已接好；窗口识别与权限探测需要 PyObjC。字幕、多音轨切换、DRM 还没做。

## 许可证

Apache License 2.0 —— 见 [LICENSE](LICENSE)。允许商用、修改、再分发，只要保留版权声明和许可证文本。
