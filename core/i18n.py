"""多语言。

沿用重构前定下的三条约定（v1.7 / v1.8 讨论结果，不改）：

1. **英文是源语言**。代码里写英文原文，外面套 T()。中文、日文、任何别的语言
   都是 lang/<code>.json 一个数据文件 —— 放进去就多一门，删掉就少一门，
   不改代码、不重新打包。
2. **语言包是配置，不是代码**。文件名就是语言代码；`_` 开头的是元信息
   （`_name` 是它自己语言里的名字）；其余是「英文原文: 译文」。
3. **漏翻不报错**，回落英文。宁可中英混排，也不要在界面上露出 key 或空白。

为什么不用 Qt 的 .ts/.qm：单人项目多一条构建链就多一处会忘，而且漏一个 .qm
整片界面就回英文，看不出哪里错了。

切换语言后，已经建好的控件文字改不了 —— 由宿主重建菜单/刷新文字。
"""

from __future__ import annotations

import json
import os

from .paths import LANG_DIRS, log

SOURCE = "en_US"          # 源语言：T() 原样返回，lang/ 删光也能跑
AUTO = "auto"             # settings 里存这个值 = 跟着系统走

_MAX_PACK = 4 * 1024 * 1024     # 单个语言包上限，防止手滑丢进一张大图卡住启动
_MAX_BASE = 3                   # _base 链最多跟三层，防止包之间互相引用成环

_lang = SOURCE
_cache: dict[str, dict[str, str]] = {}
_merged: dict[str, dict[str, str]] = {}
_packs: dict[str, dict] | None = None
_extra: list[str] = []          # 插件带的语言包目录，壳的词条优先


def shell_dirs() -> list[str]:
    """壳的语言包目录，**低优先级在前**：包内自带的先扫，程序目录里的覆盖它。
    这样用户改翻译只要往 exe 旁的 lang/ 丢同名 json，不用重打包。"""
    seen: set[str] = set()
    out: list[str] = []
    for d in reversed(LANG_DIRS):          # (APP_DIR, BUNDLE_DIR) -> 包内先
        if d in seen or not os.path.isdir(d):
            continue
        seen.add(d)
        out.append(d)
    return out


def add_pack_dir(path: str) -> None:
    """挂一个额外的语言包目录（插件用），然后重扫。

    插件自带的 zh_CN.json 只需要写自己那几条词；壳已有的词条不会被顶掉。
    """
    if path and os.path.isdir(path) and path not in _extra:
        _extra.append(path)
        scan()


# ---------------------------------------------------------------- 扫描
def _read_pack(path: str) -> dict | None:
    try:
        if os.path.getsize(path) > _MAX_PACK:
            log(f"语言包太大，跳过: {path}")
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            log(f"语言包不是对象，跳过: {path}")
            return None
        return data
    except (OSError, ValueError) as e:
        log(f"语言包读取失败，跳过 {path}: {e}")
        return None


def scan() -> dict[str, str]:
    """扫一遍 lang/（以及插件挂上来的目录）得到 {代码: 显示名}。坏包跳过，不抛异常。"""
    global _packs, _cache
    _packs = {}
    _cache = {}
    _merged.clear()

    for d, is_extra in [(p, False) for p in shell_dirs()] + [(p, True) for p in _extra]:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue

        for fn in names:
            if not fn.lower().endswith(".json") or fn.startswith("_"):
                continue
            code = fn[:-5]
            data = _read_pack(os.path.join(d, fn))
            if data is None:
                continue
            entries = {
                k: str(v)
                for k, v in data.items()
                if not k.startswith("_") and isinstance(v, str) and v
            }
            meta = {k: v for k, v in data.items() if k.startswith("_")}

            if is_extra and code in _cache:
                # 插件只能补缺，不能顶掉壳的词条
                for k, v in entries.items():
                    _cache[code].setdefault(k, v)
            else:
                _cache[code] = entries
                _packs[code] = meta

    # 源语言不依赖语言包；但它的显示名由 en_US.json 的 _name 说了算
    if SOURCE not in _packs:
        _packs[SOURCE] = {"_name": "English"}
        _cache.setdefault(SOURCE, {})

    if not _packs:
        log("lang/ 里没有可用的语言包，只有源语言")

    out = {}
    for code, meta in _packs.items():
        out[code] = str(meta.get("_name") or code)
    return out


def languages() -> dict[str, str]:
    global _packs
    if _packs is None:
        scan()
    return {c: str(m.get("_name") or c) for c, m in (_packs or {}).items()}


def _table(code: str, depth: int = 0) -> dict[str, str]:
    """取一门语言的词条表，按 _base 合并（自己优先，缺的往下找）。"""
    if code in _merged:
        return _merged[code]
    table = dict(_cache.get(code, {}))
    base = (_packs or {}).get(code, {}).get("_base")
    if isinstance(base, str) and base and base != code and depth < _MAX_BASE:
        fallback = _table(base, depth + 1)
        for k, v in fallback.items():
            table.setdefault(k, v)
    _merged[code] = table
    return table


# ---------------------------------------------------------------- 切换
def system_lang() -> str:
    """跟随系统界面语言。Qt 的 uiLanguages 比 locale 可靠，Windows 中文是
    zh-Hans-CN 这种写法。按「已装的语言包」匹配，不写死 zh/en：

    1. 精确匹配（忽略大小写、- 换 _）：ja-JP -> ja_JP
    2. 语言部分唯一命中：ja / ja-Hans-JP -> 唯一的 ja_* 包
    3. 同语言多地区时按地区对：zh-Hans-CN -> zh_CN，zh-Hant-TW -> zh_TW
    4. 都没有 -> 源语言
    """
    try:
        from PySide6.QtCore import QLocale

        tags = QLocale.system().uiLanguages()
    except Exception as e:
        log(f"取系统语言失败，用源语言: {e}")
        return SOURCE

    avail = list(languages().keys())
    for tag in tags:
        t = tag.replace("-", "_").lower()
        for code in avail:                                   # 1. 精确
            if code.lower() == t:
                return code
        parts = [p for p in t.split("_") if p]
        if not parts:
            continue
        lang = parts[0]
        same = [c for c in avail if c.lower().split("_")[0] == lang]   # 2. 同语言
        if not same:
            continue
        if len(same) == 1:
            return same[0]
        regions = [p for p in parts[1:] if len(p) == 2]                 # 3. 地区
        for r in regions:
            for c in same:
                if r in c.lower().split("_")[1:]:
                    return c
        scripts = [p for p in parts[1:] if p in ("hans", "hant")]      # 3b. 简繁（港澳台）
        if any(r in ("hk", "mo") for r in regions):
            scripts.append("hant")
        for s in scripts:
            want = "tw" if s == "hant" else "cn"
            for c in same:
                if want in c.lower().split("_")[1:]:
                    return c
        return sorted(same)[0]
    return SOURCE


def set_lang(code: str) -> str:
    """切语言。返回实际生效的代码（包不存在就回落源语言）。"""
    global _lang
    if _packs is None:
        scan()
    if code == AUTO:
        code = system_lang()
    if code not in (_packs or {}):
        if code != SOURCE:
            log(f"没有这个语言包: {code}，回落到 {SOURCE}")
        code = SOURCE
    _lang = code
    return code


def current() -> str:
    return _lang


def T(text: str) -> str:
    """翻译。源语言原样返回；查不到的词也原样返回。"""
    if _lang == SOURCE:
        return text
    return _table(_lang).get(text, text)
