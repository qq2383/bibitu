"""Qt 自带控件的翻译（qtbase_*.qm）。

界面自己的文案走 `core.i18n` 的 json，这里只补 **Qt 库内部** 的文字：

    QLineEdit 右键菜单     剪切 / 复制 / 粘贴 / 删除 / 全选 / 撤销 / 重做
    QFileDialog            打开 / 取消 / 文件名 / 文件类型 …
    QMessageBox            OK / Cancel

这些字写在 Qt 库里，不是我们建的控件上的文字，所以 T() 管不到 —— 只能靠
Qt 自己的 .qm。PySide6 的 translations/ 里已经带了整套，不需要构建 Step。

规矩和 i18n 一致：找不到对应语言的 .qm 就悄悄回落英文，不报错、不空窗口。
英文（源语言）不装翻译器 —— Qt 的默认就是英文。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QLibraryInfo, QTranslator

from .paths import log

_cur: QTranslator | None = None
_cur_name = ""


def _qt_dir() -> str:
    return QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)


def _candidates(code: str) -> list[str]:
    """qtbase 的文件名。

    Qt 的命名是 qtbase_<language>[_<COUNTRY>].qm，国家码大写：zh_CN。
    我们自己的语言代码也是这个格式，但大小写可能被用户手改过，
    所以三种写法都试一遍，命中哪个算哪个。
    """
    names = []
    for c in (code, code.replace("-", "_"), code.lower(), code.upper()):
        fn = f"qtbase_{c}.qm"
        if fn not in names:
            names.append(fn)
    return names


def install(qapp, code: str) -> str:
    """给 qapp 装（或换掉）Qt 内置翻译。返回装上的文件名，没装返回空串。

    先撤上一条再装新的：QTranslator 是「叠加」的，不撤的话切两次中文、
    再切回英文，英文那一步会留着中文翻译器继续生效。
    """
    global _cur, _cur_name
    if _cur is not None:
        qapp.removeTranslator(_cur)
        _cur.deleteLater()
        _cur = None
        _cur_name = ""

    if not code or code.lower().startswith("en"):
        return ""

    base = _qt_dir()
    for fn in _candidates(code):
        path = os.path.join(base, fn)
        if not os.path.isfile(path):
            continue
        tr = QTranslator(qapp)
        if not tr.load(path):
            tr.deleteLater()
            continue
        qapp.installTranslator(tr)
        _cur = tr
        _cur_name = fn
        return fn

    log(f"Qt 内置翻译缺失: {code}（文本框右键菜单等保持英文），找过 {base}")
    return ""


def current_file() -> str:
    """现在装的是哪个 .qm（排查用）。"""
    return _cur_name
