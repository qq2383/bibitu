"""Windows 绿色版打包（onedir）。

产出（每次自动挑一个空目录，不覆盖旧产物）：
    dist/release<N>/Bibitu/      截屏 / 看图 / 播放器
    dist/release<N>/BibituMedia/ 独立播放器
    dist/release<N>/*.zip        对应压缩包

布局刻意保持绿色版约定：exe 旁边就是 apps/、plugins/、lang/、assets/、data/。
APP_DIR = exe 所在目录（core.paths 已处理），插件可以丢在 exe 旁热装。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "build" / "windows"
DIST = ROOT / "dist" / "release"

APPS = (
    ("bibitu", "Bibitu"),
    ("player", "BibituMedia"),
)

HIDDEN = (
    # 插件是运行时按文件路径加载的，静态分析看不到它的 import。
    # Win 后端用 from ctypes import wintypes，PyInstaller 默认不收这个子模块。
    "ctypes.wintypes",
    # 插件运行时才加载，下面这些静态扫描看不到
    "asyncio",
    "socketserver",
    "http.server",
    "tempfile",
    "threading",
    "winsdk.windows.media.ocr",
    "winsdk.windows.graphics.imaging",
    "winsdk.windows.storage",
    # core 里不是每个模块都被壳静态引用到，插件却会 import（如 core.mediafile）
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

EXCLUDE = (
    "tkinter",
    "matplotlib",
    "numpy",
    "PIL",
    "pytest",
    "IPython",
    "jupyter",
)


def entry_code(slug: str) -> str:
    """冻结后的入口：manifest 从包内读，路径按 core.paths 的约定走。"""
    return f'''"""自动生成，勿改。build_windows.py 生成。"""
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


def add_data(src: Path, dst: str) -> str:
    return f"{src}{os.pathsep}{dst}"


def build_one(slug: str, exe_name: str) -> Path:
    manifest = ROOT / "apps" / slug / "manifest.json"
    meta = json.loads(manifest.read_text(encoding="utf-8"))
    version = meta["version"]

    work = WORK / slug
    spec_dir = work / "spec"
    out = DIST / exe_name
    for d in (work, spec_dir, out):
        d.mkdir(parents=True, exist_ok=True)

    entry = work / f"entry_{slug}.py"
    entry.write_text(entry_code(slug), encoding="utf-8")

    args = [
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name", exe_name,
        "--icon", str(ROOT / "apps" / slug / "app.ico"),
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
        (ROOT / "apps" / slug / "manifest.json", f"apps{os.sep}{slug}"),
        (ROOT / "apps" / slug / "app.ico", f"apps{os.sep}{slug}"),
        (ROOT / "lang", "lang"),
        (ROOT / "assets", "assets"),
        (ROOT / "plugins", "plugins"),
    ):
        args += ["--add-data", add_data(src, dst)]

    args.append(str(entry))

    from PyInstaller.__main__ import run as pyinstaller_run

    print(f"\n=== build {exe_name} {version} ===", flush=True)
    pyinstaller_run(args)

    # 运行时插件从 APP_DIR/plugins 读，必须落在 exe 旁边，不能只在 _MEIPASS 里
    dst_plugins = out / "plugins"
    if dst_plugins.exists():
        shutil.rmtree(dst_plugins)
    shutil.copytree(ROOT / "plugins", dst_plugins, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    # _MEIPASS 里已有一份只读资源；exe 旁再放一份，方便用户改语言包/图标
    for name in ("lang", "assets"):
        dst = out / name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(ROOT / name, dst)
    app_res = out / "apps" / slug
    app_res.mkdir(parents=True, exist_ok=True)
    for fn in ("manifest.json", "app.ico"):
        shutil.copy2(ROOT / "apps" / slug / fn, app_res / fn)

    # 可写目录留空壳，首次启动自动建
    (out / "data").mkdir(exist_ok=True)

    # 绿色版说明
    (out / "README.txt").write_text(
        f"{meta['name']} {version} (Windows x64)\n\n"
        "双击 exe 运行。设置、日志写在 data/ 下，不碰注册表。\n"
        "插件放在 plugins/ 下，重启生效；语言包放在 lang/ 下覆盖内置翻译。\n",
        encoding="utf-8",
    )

    zip_path = DIST / f"{exe_name}-{version}-win64.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(out.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                z.write(p, p.relative_to(out))
    print(f"[done] {out}  ->  {zip_path}", flush=True)
    return out


def _fresh_dist() -> Path:
    """每次取比现有 release<N> 更大的空目录，不覆盖旧产物。"""
    nums = []
    for p in (ROOT / "dist").glob("release*"):
        if p.is_dir() and p.name[len("release"):].isdigit():
            nums.append(int(p.name[len("release"):]))
    return ROOT / "dist" / f"release{max(nums, default=0) + 1}"


def main() -> int:
    global DIST
    DIST = _fresh_dist()
    print(f"[out] {DIST}", flush=True)
    DIST.mkdir(parents=True, exist_ok=True)
    for slug, exe_name in APPS:
        build_one(slug, exe_name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
