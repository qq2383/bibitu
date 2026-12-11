# -*- coding: utf-8 -*-
"""上次的播放列表：下次开播放器还摆在那儿，停在同一集。

存 `data/<slug>/media/plist.json`：

    {"v": 1, "items": ["e:\\片\\01.mp4", "e:\\片\\02.mp4"], "idx": 1, "mode": "order"}

为什么不塞进 media.json：
    media.json 是设置，每一项都要过 _coerce 的类型校验；列表是变长数据，
    混进去会让那份归一化逻辑变成半设置半数据。而且几百条路径写进设置里，
    改个音量也要把整张列表重写一遍。

读的时候丢掉已经不在的文件（换盘、改名、移走），别留一堆点开就报错的条目；
idx 跟着往前挪，尽量还停在同一集。URL 条目原样保留 —— 它没有「存不存在」
可查，删掉会让「上次看的那个链接」凭空消失。
"""

from __future__ import annotations

import json
import os

from core.mediafile import is_url

MAX_ITEMS = 500          # 再多也不像一个「本次要看的列表」了，是媒体库的事
MODES = ("order", "all", "one")   # 顺序播放 / 列表循环 / 单集循环


def _file() -> str:
    from core.paths import data_dir

    d = os.path.join(data_dir(), "media")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "plist.json")


def load() -> dict:
    """返回 {"items": [...], "idx": int, "mode": str}。坏了就返回空列表。"""
    empty = {"items": [], "idx": 0, "mode": "order"}
    try:
        with open(_file(), "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return empty
    if not isinstance(raw, dict):
        return empty

    items: list[str] = []
    for p in raw.get("items") or []:
        if not isinstance(p, str) or not p:
            continue
        # 目录铺开是旧版本可能留下的形态，统一按文件判定；
        # URL 没有「存不存在」可查，原样留着
        try:
            if not is_url(p) and not os.path.isfile(p):
                continue
        except OSError:
            continue
        items.append(p)
        if len(items) >= MAX_ITEMS:
            break
    if not items:
        return empty

    try:
        idx = int(raw.get("idx") or 0)
    except Exception:
        idx = 0
    mode = raw.get("mode")
    if mode not in MODES:
        mode = "order"
    return {"items": items, "idx": max(0, min(idx, len(items) - 1)), "mode": mode}


def save(items, idx: int = 0, mode: str = "order") -> bool:
    """原子写（先 .tmp 再 replace）。失败返回 False，不抛 —— 记不住列表
    不该把播放器拖垮。"""
    clean = [p for p in (items or []) if isinstance(p, str) and p][:MAX_ITEMS]
    if mode not in MODES:
        mode = "order"
    data = {"v": 1, "items": clean,
            "idx": max(0, min(int(idx or 0), max(0, len(clean) - 1))),
            "mode": mode}
    try:
        path = _file()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def clear() -> None:
    try:
        os.remove(_file())
    except OSError:
        pass
