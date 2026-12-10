# -*- coding: utf-8 -*-
"""
Bibitu 文件命名：模板展开 + 不撞名。

为什么单独一个模块（且不 import Qt）：另存对话框在 editor.py、自动存档在
bibitu.py，两边必须用同一套规则，否则「同一张图存两次得到两个不同风格的名字」。
这里只做字符串和路径，任何宿主都能直接 import。

模板占位符（settings.json 的 filename_template）
    {date}   20261202
    {time}   215642
    {seq}    001 起的三位流水号，取第一个不撞名的
    {title}  前台窗口标题（选窗口截图时用那个窗口的标题）

规则
    · 认不出来的 {xxx} 直接丢掉（当没写）
    · 展开完一个可用字符都不剩（比如模板写错了）-> 回落到 20261202_215642
    · Windows 非法字符 < > : " / \\ | ? * 和控制字符一律换成 _
    · 结尾的 . _ - 空格一并去掉，免得出现 "20261202_." 这种名字
    · 文件重名不覆盖：带 {seq} 就往后找第一个空号，不带就加 _1 _2
"""

import os
import re
import time

from core.i18n import T

APP_NAME = "Bibitu"

# 默认模板：带上程序名前缀 —— 存到 Pictures 里和别的截图混在一起时能一眼认出来
DEFAULT_TEMPLATE = "Bibitu_{date}_{time}"

MAX_STEM = 80          # 主名长度上限（不含扩展名），太长的标题要截
MAX_TITLE = 40         # {title} 单独再收一次，标题往往很长

# Windows 文件名非法字符
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")

# 设备名不能当文件名（CON.png 会开不了）
_RESERVED = {"CON", "PRN", "AUX", "NUL"}
_RESERVED |= {f"COM{i}" for i in range(1, 10)}
_RESERVED |= {f"LPT{i}" for i in range(1, 10)}

# 扩展名 -> 保存用的格式名。另存对话框、自动存档共用
FORMATS = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".webp": "WEBP",
}
IMAGE_EXTS = tuple(FORMATS)


def sanitize(text, maxlen: int = MAX_STEM) -> str:
    """把任意字符串收拾成能当文件名的主名（不含扩展名）。"""
    s = _BAD_CHARS.sub("_", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip(" ._-")
    if len(s) > maxlen:
        s = s[:maxlen].rstrip(" ._-")
    if s and s.split(".")[0].upper() in _RESERVED:
        s = "_" + s
    return s


def expand(template: str, when=None, title: str = "", seq=None) -> str:
    """模板 -> 主名。seq 为 None 时 {seq} 展开成空串。"""
    t = (template or "").strip() or DEFAULT_TEMPLATE
    when = when or time.localtime()
    vals = {
        "date": time.strftime("%Y%m%d", when),
        "time": time.strftime("%H%M%S", when),
        "title": sanitize(title, MAX_TITLE),
        "seq": f"{int(seq):03d}" if seq else "",
    }

    def sub(m):
        return vals.get(m.group(1).strip().lower(), "")

    out = sanitize(_PLACEHOLDER.sub(sub, t))
    if not out:
        # 模板整个写废了（只有占位符且都没值）：回到最保守的时间戳
        out = APP_NAME + "_" + time.strftime("%Y%m%d_%H%M%S", when)
    return out


def has_seq(template: str) -> bool:
    return "{seq}" in (template or "").lower()


def unique_path(folder: str, template: str = DEFAULT_TEMPLATE, ext: str = ".png",
                when=None, title: str = "") -> str:
    """按模板算出**第一个还不存在**的完整路径。

    带 {seq} 的模板直接找空号（001、002…），这样用户看到的是连续编号；
    不带 {seq} 的就在后面加 _1 _2 —— 两种都不覆盖已有文件。
    """
    ext = ext if str(ext).startswith(".") else "." + str(ext)
    folder = folder or "."
    when = when or time.localtime()
    tpl = (template or "").strip() or DEFAULT_TEMPLATE

    if has_seq(tpl):
        for n in range(1, 1000):
            p = os.path.join(folder, expand(tpl, when, title, seq=n) + ext)
            if not os.path.exists(p):
                return p
        # 999 张都占满了：退回普通后缀，别再往上加位数把名字撑爆

    stem = expand(tpl, when, title)
    p = os.path.join(folder, stem + ext)
    n = 1
    while os.path.exists(p):
        p = os.path.join(folder, f"{stem}_{n}{ext}")
        n += 1
    return p


def format_for(path: str) -> str:
    """扩展名 -> Qt 保存格式名。不认识的一律当 PNG。"""
    return FORMATS.get(os.path.splitext(str(path))[1].lower(), "PNG")


def save_filter() -> str:
    """另存对话框的过滤器串。顺序 = 默认选中项（PNG 在最前）。"""
    return T("PNG image (*.png);;JPEG image (*.jpg *.jpeg);;WebP image (*.webp)"
             ";;All images (*.png *.jpg *.jpeg *.webp)")
