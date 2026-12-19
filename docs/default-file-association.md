# 图片默认打开方式 — 实施方案（Windows + macOS）

> 状态：两平台方案已定稿，**未实施**。本文只描述做法，不含代码改动。
> 范围：**仅 bibitu、仅图片**。视频 / media 插件归 bibitu-media 项目，不在本文内。
> 前身：Windows 篇原在 `docs/windows-default-association.md`，已合并到本文。

## 0. 目标

1. 点一个按钮 → Bibitu 成为图片默认打开程序，双击图片直接用 Bibitu 打开**指定那张图**。
2. 右键图片（Win）/ 访达「打开方式」（Mac）列表里有 Bibitu。
3. 不提权：Windows 写当前用户 HKCU；macOS 走官方 API 改 LaunchServices，都不需要管理员。

## 1. 两平台机制对照

| | Windows | macOS |
|---|---|---|
| 声明支持哪些类型 | HKCU 注册 ProgID + OpenWithProgids | Info.plist `CFBundleDocumentTypes` |
| 谁决定默认 | `HKCU\...\FileExts\.ext\UserChoice`（ProgId + **Hash 校验**） | LaunchServices 数据库，由 `NSWorkspace` 官方 API 写入 |
| 能否真一键 | 要算逆向 hash，系统可能重置 | 官方 API，系统最多弹一次同意，不算失败 |
| 收到文件路径 | 命令行 `sys.argv[1]` | `QFileOpenEvent`（macOS 独有事件） |
| 单实例转发 | 现有 `show\n` 协议要扩成 `open\t<path>` | 同左（两个平台共用一套） |
| 签名 / 索引 | 无 | adhoc 签名每次 cdhash 变，LaunchServices 会当新 app；正式版要 Developer ID + 公证 |

## 2. Windows 方案

### 2.1 三层关联（方案的地基）

| 层 | 位置 | 作用 |
|---|---|---|
| 系统关联 | `HKCR\.ext` → ProgID → `shell\open\command` | 决定默认用哪个程序 |
| 用户选择 | `HKCU\...\FileExts\.ext\UserChoice\ProgId` | 覆盖系统关联 |
| 哈希校验 | `UserChoice\Hash` | 校验 ProgId，不匹配就判定篡改、重置默认 |

推论：

- **右键菜单出现 Bibitu**：只需写 ProgID + `OpenWithProgids`，稳定、不受 hash 影响。
- **双击直接默认**：必须写 `UserChoice`，且 `Hash` 要算对；否则系统重置并把默认改成别的程序（弹「默认应用已重置」）。
- `assoc` / `ftype` 改的是系统关联，会被 UserChoice 盖掉，**不用**。
- 7-Zip 装到 Program Files 写 HKLM/HKCR 所以要管理员；我们只写 HKCU，不需要。

### 2.2 注册表写入

写之前先算 exe 路径：`sys.executable`（冻结后就是 Bibitu.exe 的绝对路径）。

```
HKCU\Software\Classes\Bibitu.Image
    (Default) = "Bibitu 图片"
HKCU\Software\Classes\Bibitu.Image\shell\open\command
    (Default) = "\"<exe绝对路径>\" \"%1\""
HKCU\Software\Classes\Applications\Bibitu.exe\shell\open\command
    (Default) = "\"<exe绝对路径>\" \"%1\""        # 让"打开方式"能列出 Bibitu
HKCU\Software\RegisteredApplications
    Bibitu = "Software\Classes\Applications\Bibitu.exe\Capabilities"
HKCU\Software\Classes\Applications\Bibitu.exe\Capabilities
    ApplicationName = "Bibitu"
    ApplicationDescription = "截图、标注与图片浏览"
    FileAssociations\.png = "Bibitu.Image"  # 每个图片扩展名一条

# 右键"打开方式"候选
HKCU\Software\Classes\.png\OpenWithProgids\Bibitu.Image = (空字符串)
# ... 对每个图片扩展名重复

# 真正设默认
HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.png\UserChoice
    ProgId = "Bibitu.Image"
    Hash   = <按 Windows 算法计算>
```

要点：

- 写 `UserChoice` 前，若键已存在，先删 `Hash` 再写 `ProgId` + 新 `Hash`；只改 ProgId 不改 Hash = 被重置。
- `Hash` 算法微软未公开，社区逆向实现（SetUserFTA 一类）。**这是 Windows 侧唯一的不确定点**：
  实现时须在目标 Win10/Win11 实机验证，验证了才算完成；换系统版本要重验。
  若哈希始终算不对，退路是只做前半（右键菜单 + 注册候选），
  然后用 `ms-settings:defaultapps?registeredAppUser=Bibitu` 打开设置页让用户点最后一下。
- 绿色版移动文件夹后，`command` 里的绝对路径失效 → 按钮要能重复点、每次重算路径覆盖写入。
- 「撤销」= 删掉上面这些 HKCU 键，不碰别的应用关联。

### 2.3 文档措辞

`scripts/build_windows.py:159-163` 生成的 `README.txt` 把「不碰注册表」改成：

> 配置、日志写在 data/ 下，不写系统目录、不需要管理员。
> 「设为图片默认打开程序」只写当前用户 HKCU 的文件关联，可在设置里撤销。

`README.md` / `README.zh-CN.md` 里若有同类措辞一并改（目前搜到 `README.zh-CN.md:66` 只讲 onedir 布局，不涉及注册表）。

## 3. macOS 方案

### 3.1 声明支持图片类型

`scripts/build_macos.py:297` 那段已在用 PlistBuddy 改版本号，同一个位置（codesign **之前**）加：

```
CFBundleDocumentTypes[0].CFBundleTypeName       = "Bibitu Image"
CFBundleDocumentTypes[0].LSItemContentTypes[0]   = public.image
CFBundleDocumentTypes[0].CFBundleTypeRole        = Viewer
CFBundleDocumentTypes[0].LSHandlerRank           = Alternate
```

`LSHandlerRank` 别设 `Default`（抢默认惹人烦），用 `Alternate` 或省略。

`public.image` 是 UTI，系统自动覆盖 jpg/png/gif/... 不用逐个列扩展名；
若要按扩展名精确控制，再补 `CFBundleTypeExtensions`。

### 3.2 接收文件路径

`boot.py:60` 现在用原生 `QApplication`，macOS 上 Finder 双击图片发的是 `QFileOpenEvent`，不走 argv。
要换成子类重写 `event()`，捕获 `QEvent.Type.FileOpen`，取 `event.url().toLocalFile()`
（`file()` 不保证是本地路径，优先用 `url()` 并判 `isLocalFile()`）。

**这一段 Windows 那边也要接 argv** —— 做成一个统一的 `BibituApplication(QApplication)`：
Windows 分支读 `sys.argv[1]`，macOS 分支收 `FileOpen`，一处改两边都吃。

### 3.3 设默认（按钮点了调这个）

官方 API，macOS 12.0+（`AppKit.NSWorkspace`）：

```python
from AppKit import NSWorkspace
# 按一张真实图片推断类型，避开自己拼 UTType
NSWorkspace.sharedWorkspace().setDefaultApplicationAtURL_toOpenContentTypeOfFileAtURL_completionHandler_(
    app_url, sample_image_url, lambda err: ...
)
```

或者 `setDefaultApplication(_:toOpen: UTType.publicImage)`。
系统认为需要同意时会异步弹框，这是官方行为，不算失败。

macOS 11 及以下退回 LaunchServices 的 `LSSetDefaultRoleHandlerForContentType`（PyObjC 可调），
老机器少，建议直接标「要求 macOS 12+」。

### 3.4 坑

- **adhoc 签名**：每次打包 cdhash 变，LaunchServices 会把新版当新 app，关联可能重复或失效。
  正式发版必须 Developer ID + 公证，bundle id `com.qq2383.bibitu`（`build_macos.py:32`）从头到尾不能变。
- **首次索引**：新装的 app 没被 LaunchServices 索引时，`setDefaultApplication` 可能找不到目标，
  首次启动后跑一次 `lsregister -R` 或让系统自己刷新。
- **打包**：PyInstaller 加 hidden import `UniformTypeIdentifiers`、`AppKit`、`Foundation`（后者已在 HIDDEN 里）。

## 4. 共用部分：参数接收链路

设成默认后，双击图片会把路径交给 app。当前代码接不住：

| 位置 | 现状 | 要改成 |
|---|---|---|
| `core/boot.py:60` | `QApplication(sys.argv)` 后忽略参数 | 换 `BibituApplication`：Win 读 `sys.argv[1]`（去引号），Mac 收 `QFileOpenEvent` |
| `core/single_instance.py:37` | 第二实例只发 `show\n` | 协议扩成 `open\t<绝对路径>\n`，已开实例收到后打开图 |
| `plugins/capture/gallery_page.py` | `open_files()` 只从文件对话框取 | 加一个按路径直接打开 / 定位到该图的入口 |

不改这三处，现象是「双击启动了 Bibitu，但没打开那张图」——等于没做。

## 5. 改动清单

| 文件 | 改什么 |
|---|---|
| `core/file_assoc.py`（新增，跨平台） | Win 写 HKCU + hash；Mac 调 NSWorkspace API；统一 `associate()` / `disassociate()` |
| `apps/bibitu/manifest.json` | 加 `file_associations` 图片扩展名清单（唯一来源） |
| `core/boot.py` | 换 `BibituApplication`，接 argv / FileOpen，把路径交给 Application |
| `core/single_instance.py` | `show` 协议扩成 `open\t<path>`，收到后打开图 |
| `plugins/capture/prefs.py` | 加「设为默认 / 撤销关联」两个按钮，按平台调对应实现 |
| `plugins/capture/gallery_page.py` | 加按路径直接打开、定位到该图的方法 |
| `scripts/build_windows.py` | README.txt 措辞 |
| `scripts/build_macos.py` | Info.plist 加 `CFBundleDocumentTypes`；补 hidden import |
| `README.md` / `README.zh-CN.md` | 如有同类措辞同步改 |

图片扩展名清单复用 `core/mediafile.py:13` 的 `IMAGE_EXTS`
（png/jpg/jpeg/bmp/webp/gif/ico/tif/tiff），并在 manifest 里作为唯一来源，避免两处各写一份。

## 6. 风险与限制

- **Hash（Win）**：唯一不确定点，须实机验证；系统大版本更新可能失效（弹「默认应用已重置」），
  此时右键菜单仍可用，用户可重跑一次按钮或去系统设置手动指定。
- **签名（Mac）**：adhoc 每次 cdhash 变，关联可能失效；正式版要 Developer ID + 公证。
- **绿色版路径（Win）**：exe 移动后关联失效，需重新点按钮。
- **多用户（Win）**：只影响当前用户，别的用户各点一次。
- **权限**：全程不提权；公司策略锁了注册表 / LaunchServices 时，按钮报错并提示，不静默失败。
- **视频 / media**：不在本文范围，归 bibitu-media 项目。

## 7. 验收标准

1. Win10/11 点按钮后，双击 `.png` / `.jpg` → 启动 Bibitu 并打开该图（不是只启动空窗口）。
2. Win 右键 `.png` →「打开方式」里有 Bibitu。
3. macOS 12+ 点按钮后，访达双击图片 → 用 Bibitu 打开该图；「打开方式」列表有 Bibitu。
4. 进程已开时双击另一张图 → 不新开托盘图标，已开窗口打开新图（两平台都验）。
5. 点「撤销关联」→ 关联消失，系统默认回到原程序。
6. 全程无 UAC / 管理员提权；失败时有明确提示，不假装成功。
