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


ICON_BG = "#E78BA0"
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def _draw_app_icon(size: int):
    """按**目标像素尺寸**原生绘制图标：极简白兔剪影 + 深粉圆角底。

    细节越多、小尺寸越脏。按 Apple HIG「最少形状 + 清晰边缘」：深粉底 +
    白兔剪影 + 两只黑眼 + 粉鼻。

    关键：每一档都直接按目标分辨率画，不从 1024 缩。原来的做法是 sips 把
    1024 双三次缩到 16/32/64/128，白兔边缘被插值成渐变，Dock 在 1x 屏上取
    的就是这几档，看起来就是糊的。直接画，边缘是抗锯齿而不是重采样。
    """
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    s = size / 1024.0
    canvas = QImage(size, size, QImage.Format_ARGB32)
    canvas.fill(Qt.transparent)
    p = QPainter(canvas)
    p.setRenderHint(QPainter.Antialiasing, True)

    def ellipse(cx, cy, w, h, color):
        p.setBrush(QColor(color))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF((cx - w / 2) * s, (cy - h / 2) * s, w * s, h * s))

    def tilted_ellipse(cx, cy, w, h, deg, color):
        p.save()
        p.translate(QPointF(cx * s, cy * s))
        p.rotate(deg)
        p.setBrush(QColor(color))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF(-w * s / 2, -h * s / 2, w * s, h * s))
        p.restore()

    # 深粉圆角底（全幅不透明；icns 路径系统不自动加圆角，得自己画）
    p.setBrush(QColor(ICON_BG))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)

    tilted_ellipse(360, 285, 195, 430, -12, "#FFFFFF")   # 左耳
    tilted_ellipse(664, 285, 195, 430, 12, "#FFFFFF")    # 右耳
    ellipse(512, 655, 780, 610, "#FFFFFF")                # 头
    ellipse(385, 620, 110, 130, "#1A1A1A")                # 左眼（无高光）
    ellipse(639, 620, 110, 130, "#1A1A1A")                # 右眼
    ellipse(512, 730, 62, 46, ICON_BG)                    # 粉鼻（用圆点代替三角）

    p.end()
    return canvas


def _hires_icon_source() -> Path:
    """1024 源图，给 icns / 文档 / 未来缩放用。"""
    WORK.mkdir(parents=True, exist_ok=True)
    out = WORK / "bibitu-hires.png"
    _draw_app_icon(1024).save(str(out), "PNG")
    return out


def make_icns() -> Path:
    """生成 .icns：十档全部按目标像素原生绘制，不做位图缩放。"""
    _hires_icon_source()  # 顺手留一份 1024 png
    iconset = WORK / "bibitu.iconset"
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True, exist_ok=True)

    for n in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            px = n * scale
            name = f"icon_{n}x{n}{'@2x' if scale == 2 else ''}.png"
            _draw_app_icon(px).save(str(iconset / name), "PNG")
    icns = WORK / "bibitu.icns"
    subprocess.run(
        ["iconutil", "-c", "icns", str(iconset), "-o", str(icns)],
        check=True, capture_output=True,
    )
    return icns


def make_ico() -> Path:
    """生成多尺寸 .ico（Windows 任务栏 / 托盘）。

    ICO 的单边字段是 1 字节，256 已经用 0 编码，格式上限就是 256 ——
    补不了 512，Windows 也不需要更大。
    """
    import struct

    from PySide6.QtCore import QBuffer, QIODevice

    WORK.mkdir(parents=True, exist_ok=True)
    blobs = []
    for px in ICO_SIZES:
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        _draw_app_icon(px).save(buf, "PNG")
        blobs.append(bytes(buf.data()))
        buf.close()

    head = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    dirs = b""
    data = b""
    for px, blob in zip(ICO_SIZES, blobs):
        side = 0 if px >= 256 else px
        dirs += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(blob), offset)
        data += blob
        offset += len(blob)

    out = WORK / "bibitu.ico"
    out.write_bytes(head + dirs + data)
    return out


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
    # ico 跟 icns 用同一份矢量源重生，两边质感才一致；Windows 端也吃到高分辨率档
    ico = make_ico()
    shutil.copy2(ico, ROOT / "assets" / "bibitu.ico")
    shutil.copy2(ico, ROOT / "apps" / APP_SLUG / "app.ico")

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

    # 注意：不要在 bundle 内建 data/。可写文件一旦落进 Contents/MacOS，
    # 运行期写日志/设置就会破坏 ad-hoc 签名封条，Gatekeeper 拦掉双击启动。
    # core.paths.data_dir() 在 mac 打包版把数据放到
    # ~/Library/Application Support/Bibitu/<slug>/，bundle 内保持只读。

    (macos / "README.txt").write_text(
        f"{meta['name']} {version} (macOS)\n\n"
        "首次截图会要「屏幕与系统音频录制」权限，去系统设置勾上后必须重启 app。\n"
        "配置 / 日志在 ~/Library/Application Support/Bibitu/ 下。\n"
        "adhoc 签名每次重打包授权会失效，重新勾一次即可。\n",
        encoding="utf-8",
    )

    # PyInstaller 签名发生在 BUNDLE 阶段，之后我们又往 Contents/MacOS 塞了
    # plugins/lang/assets/README.txt —— 这些新增文件不在原来的签名记录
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
