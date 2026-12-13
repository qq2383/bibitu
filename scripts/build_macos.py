"""macOS 打包（PyInstaller → 单个 Bibitu.app）。

必须在 macOS 上跑：PyInstaller 不支持交叉打包，Windows / Linux 上跑不了。

产出（每次挑一个比现有 release<N> 更大的空目录，不覆盖旧产物）：
    dist/release<N>/Bibitu.app

用法（Mac 上）：
    python3.12 -m pip install pyinstaller PySide6 pyobjc
    python3.12 scripts/build_macos.py

测试阶段用 adhoc 签名即可。TCC 屏幕权限按 bundle id 记，adhoc 的 cdhash
每次构建都变，改一次代码重打一次包就要重新授权 —— 正式发版要 Developer ID
签名 + 公证，且 bundle id 从头到尾不能变（见下方 BUNDLE_ID）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "build" / "macos"
DIST = ROOT / "dist" / "release"

APP_SLUG = "bibitu"
APP_NAME = "Bibitu"
BUNDLE_ID = "com.qq2383.bibitu"

# 插件/语言包是运行时按路径加载的，静态分析看不到；PyObjC 也是懒加载
HIDDEN = (
    "asyncio",
    "socketserver",
    "http.server",
    "tempfile",
    "threading",
    # mac_backend.py 里都是函数内 import，PyInstaller 扫不到
    "Quartz",
    "AppKit",
    "Foundation",
    "objc",
    *tuple(f"core.{p.stem}" for p in sorted((ROOT / "core").glob("*.py"))
           if p.stem != "__init__"),
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
)

# Windows 专属依赖，Mac 上装不了也不该打进去
EXCLUDE = (
    "tkinter",
    "matplotlib",
    "numpy",
    "PIL",
    "pytest",
    "IPython",
    "jupyter",
    "winsdk",
    "ctypes.wintypes",
)


def entry_code(slug: str) -> str:
    return f'''"""自动生成，勿改。build_macos.py 生成。"""
import os
import sys

if getattr(sys, "frozen", False):
    ROOT = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
else:
    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.boot import run

if __name__ == "__main__":
    sys.exit(run(os.path.join(ROOT, "apps", "{slug}", "manifest.json")))
'''


def _hires_icon_source() -> Path:
    """合成 1024px 高清图标源：透明兔子 logo 叠到粉色圆角底上。

    assets/bibitu-256.png 只有 256px，icns 里的 512/1024 全靠放大，Dock 和
     Finder 大图标下糊成一团。仓库里有 1024px 的透明 logo，叠回粉底就是真
     高清源。没有透明 logo 时退回 256 那张。

    小尺寸（Dock 32px）下发虚的根因是白兔叠浅粉底对比度太低。这里做两件事：
      · 粉底从 #FFE8EE 加深到 #FFD0DE
      · 给白兔描一圈深粉边（剪影八方向微偏移铺边，再把原兔子叠回）
    这样 32px 下轮廓立得住，大尺寸也不突兀。
    """
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    fallback = ROOT / "assets" / "bibitu-256.png"
    logo = ROOT / "assets" / "bibitu-logo-transparent.png"
    out = WORK / "bibitu-hires.png"
    if not logo.exists():
        if not fallback.exists():
            raise SystemExit(f"图标源不存在：{fallback}")
        return fallback

    size = 1024
    src = QImage(str(logo))
    if src.isNull():
        return fallback
    scaled = src.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    ox, oy = (size - scaled.width()) // 2, (size - scaled.height()) // 2

    # 兔子剪影：保留原 alpha，把像素全染成描边色
    stroke = QImage(scaled.size(), QImage.Format_ARGB32)
    stroke.fill(Qt.transparent)
    sp = QPainter(stroke)
    sp.drawImage(0, 0, scaled)
    sp.setCompositionMode(QPainter.CompositionMode_SourceIn)
    sp.fillRect(stroke.rect(), QColor("#C9788F"))
    sp.end()

    canvas = QImage(size, size, QImage.Format_ARGB32)
    canvas.fill(Qt.transparent)
    p = QPainter(canvas)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.setBrush(QColor("#FFD0DE"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)

    # 八方向偏移铺出描边环：正交 off、斜向 off*0.707，宽度均匀。
    # off=22 @1024 → 32px 下约 0.7px，刚好够立住轮廓。
    off = 22
    diag = 16
    for dx, dy in (
        (off, 0), (-off, 0), (0, off), (0, -off),
        (diag, diag), (diag, -diag), (-diag, diag), (-diag, -diag),
    ):
        p.drawImage(ox + dx, oy + dy, stroke)
    p.drawImage(ox, oy, scaled)   # 原兔子叠回中心，描边只在边缘露出来
    p.end()
    WORK.mkdir(parents=True, exist_ok=True)
    canvas.save(str(out), "PNG")
    return out


def make_icns() -> Path:
    """生成 .icns（macOS 自带 sips + iconutil），优先用 1024px 高清源。"""
    src = _hires_icon_source()
    iconset = WORK / "bibitu.iconset"
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True, exist_ok=True)

    for n in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            px = n * scale
            name = f"icon_{n}x{n}{'@2x' if scale == 2 else ''}.png"
            subprocess.run(
                ["sips", "-z", str(px), str(px), str(src), "--out",
                 str(iconset / name)],
                check=True, capture_output=True,
            )
    icns = WORK / "bibitu.icns"
    subprocess.run(
        ["iconutil", "-c", "icns", str(iconset), "-o", str(icns)],
        check=True, capture_output=True,
    )
    return icns


def add_data(src: Path, dst: str) -> str:
    return f"{src}{os.pathsep}{dst}"


def build_one() -> Path:
    manifest = ROOT / "apps" / APP_SLUG / "manifest.json"
    meta = json.loads(manifest.read_text(encoding="utf-8"))
    version = meta["version"]

    work = WORK / APP_SLUG
    spec_dir = work / "spec"
    for d in (WORK, work, spec_dir):
        d.mkdir(parents=True, exist_ok=True)

    entry = work / f"entry_{APP_SLUG}.py"
    entry.write_text(entry_code(APP_SLUG), encoding="utf-8")
    icns = make_icns()

    args = [
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name", APP_NAME,
        "--icon", str(icns),
        "--osx-bundle-identifier", BUNDLE_ID,
        "--distpath", str(DIST),
        "--workpath", str(work / "pyinstaller"),
        "--specpath", str(spec_dir),
        "--paths", str(ROOT),
    ]
    for mod in HIDDEN:
        args += ["--hidden-import", mod]
    for mod in EXCLUDE:
        args += ["--exclude-module", mod]

    for src, dst in (
        (ROOT / "apps" / APP_SLUG / "manifest.json", f"apps{os.sep}{APP_SLUG}"),
        (ROOT / "lang", "lang"),
        (ROOT / "assets", "assets"),
        (ROOT / "plugins", "plugins"),
    ):
        args += ["--add-data", add_data(src, dst)]

    args.append(str(entry))

    from PyInstaller.__main__ import run as pyinstaller_run

    print(f"\n=== build {APP_NAME} {version} (macOS) ===", flush=True)
    pyinstaller_run(args)

    app = DIST / f"{APP_NAME}.app"
    if not app.exists():
        raise SystemExit(f"打包没产出 {app}，看上面的 PyInstaller 报错")

    # core.paths.APP_DIR = sys.executable 所在目录 = Contents/MacOS
    # 插件 / 语言包必须落在那儿才能被运行时扫到（_MEIPASS 里那份不够）
    macos = app / "Contents" / "MacOS"
    for name in ("plugins", "lang", "assets"):
        dst = macos / name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(
            ROOT / name, dst,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    app_res = macos / "apps" / APP_SLUG
    app_res.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "apps" / APP_SLUG / "manifest.json", app_res / "manifest.json")

    # 可写目录留空壳，首次启动自动建
    (macos / "data").mkdir(exist_ok=True)

    (macos / "README.txt").write_text(
        f"{meta['name']} {version} (macOS)\n\n"
        "首次截图会要「屏幕与系统音频录制」权限，去系统设置勾上后必须重启 app。\n"
        "配置 / 日志在 Bibitu.app/Contents/MacOS/data/ 下。\n"
        "adhoc 签名每次重打包授权会失效，重新勾一次即可。\n",
        encoding="utf-8",
    )

    # PyInstaller 签名发生在 BUNDLE 阶段，之后我们又往 Contents/MacOS 塞了
    # plugins/lang/assets/data/README.txt —— 这些新增文件不在原来的签名记录
    # 里，codesign --verify 会报 "a sealed resource is missing or invalid"，
    # 真机上可能被 Gatekeeper 拦。所有文件就位后统一重签一次。
    # 顺手把 manifest 的版本号写进 Info.plist（PyInstaller 默认写 0.0.0）。
    plist = app / "Contents" / "Info.plist"
    # PyInstaller 只生成 CFBundleShortVersionString，没有 CFBundleVersion。
    # PlistBuddy 的 Set 遇到不存在的键会报错，先 Delete（可能不存在，忽略）
    # 再 Add，两个键都保证就位。
    for key in ("CFBundleShortVersionString", "CFBundleVersion"):
        subprocess.run(
            ["/usr/libexec/PlistBuddy", "-c", f"Delete :{key}", str(plist)],
            capture_output=True,
        )
        subprocess.run(
            ["/usr/libexec/PlistBuddy", "-c",
             f"Add :{key} string {version}", str(plist)],
            check=True, capture_output=True,
        )
    subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", str(app)],
        check=True, capture_output=True,
    )
    verify = subprocess.run(
        ["codesign", "--verify", "--deep", "--strict", str(app)],
        capture_output=True, text=True,
    )
    if verify.returncode != 0:
        raise SystemExit(f"重签后校验仍失败: {verify.stderr.strip()}")
    print(f"[done] {app} (version {version}, adhoc 已重签)", flush=True)
    return app


def _fresh_dist() -> Path:
    nums = []
    for p in (ROOT / "dist").glob("release*"):
        if p.is_dir() and p.name[len("release"):].isdigit():
            nums.append(int(p.name[len("release"):]))
    return ROOT / "dist" / f"release{max(nums, default=0) + 1}"


def main() -> int:
    global DIST
    if sys.platform != "darwin":
        raise SystemExit("Mac 打包只能在 macOS 上跑（PyInstaller 不支持交叉打包）")
    DIST = _fresh_dist()
    print(f"[out] {DIST}", flush=True)
    DIST.mkdir(parents=True, exist_ok=True)
    build_one()
    return 0


if __name__ == "__main__":
    sys.exit(main())
