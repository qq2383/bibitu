# -*- coding: utf-8 -*-
"""最近播放：左侧面板最上面那一组，跨启动都留着。

存 `data/<slug>/media/recent.json`：

    {"v": 1, "items": [{"p": "e:\\片\\01.mp4", "at": 1765440000, "dur": 1439000}]}

放几条：
    显示 RECENT_SHOW 条（10）—— 一屏 29px 一行正好十行，不用滚动就把
    「最近看过的」一眼扫完；再多就变成第二个列表，失去「最近」的意义。
    文件里留 RECENT_KEEP 条（20）—— 换盘、改名的条目读的时候会被剔掉，
    只存 10 条的话剔两条就只剩 8 条，显示区经常不满。多留十条当余量。

和 playpos 的分工：
    playpos 记「这个片看到第几秒」（键是路径，量大）；
    recent 记「最近打开过哪几个」（有序、小、给人看）。
    两者都按路径存，但 recent 不需要 400 条上限那套，也不需要过期 ——
    它就是十来个名字，留着不占什么。

URL 条目原样保留（本地文件才查 isfile）：一个链接没有「存不存在」可查，
删掉会让「上次看的那个流」凭空消失。
"""

from __future__ import annotations

import json
import os
import time

from core.mediafile import is_url

RECENT_SHOW = 10         # 面板显示几条
RECENT_KEEP = 20         # 文件里留几条（显示的余量）
MAX_URL = 2048           # 一条路径 / 链接的长度上限，防粘一整篇 HTML 进来


def _file() -> str:
    from core.paths import data_dir

    d = os.path.join(data_dir(), "media")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "recent.json")


def _clean(raw) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for e in raw or []:
        if not isinstance(e, dict):
            continue
        p = e.get("p")
        if not isinstance(p, str) or not p or len(p) > MAX_URL:
            continue
        k = p.lower() if is_url(p) else os.path.normcase(os.path.abspath(p))
        if k in seen:
            continue
        try:
            if not is_url(p) and not os.path.isfile(p):
                continue
        except OSError:
            continue
        seen.add(k)
        try:
            at = int(e.get("at") or 0)
        except Exception:
            at = 0
        try:
            dur = max(0, int(e.get("dur") or 0))
        except Exception:
            dur = 0
        out.append({"p": p, "at": at, "dur": dur})
        if len(out) >= RECENT_KEEP:
            break
    return out


def load() -> list[dict]:
    """[{p, at, dur}]，最近的在最前。坏了就当空的，不抛。"""
    try:
        with open(_file(), "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return []
    if not isinstance(raw, dict):
        return []
    return _clean(raw.get("items"))


def _save(items) -> list[dict]:
    items = _clean(items)
    try:
        path = _file()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"v": 1, "items": items}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception:
        pass
    return items


def touch(path: str, dur: int = 0) -> list[dict]:
    """把这一条挪到最前（已存在就去重），顺手更新时长。

    dur 传 0 表示「不知道，别改」—— 打开的那一刻 duration 还没出来，
    这时候写个 0 会把上次记的时长擦掉。
    """
    if not path:
        return load()
    items = load()
    k = path.lower() if is_url(path) else os.path.normcase(os.path.abspath(path))
    old = None
    keep: list[dict] = []
    for e in items:
        ek = (e["p"].lower() if is_url(e["p"])
              else os.path.normcase(os.path.abspath(e["p"])))
        if ek == k:
            old = e
            continue
        keep.append(e)
    d = int(dur or 0)
    if d <= 0 and old is not None:
        d = old.get("dur", 0)
    keep.insert(0, {"p": path, "at": int(time.time()), "dur": d})
    return _save(keep)


def set_dur(path: str, dur: int) -> list[dict]:
    """只更新这一条的时长（durationChanged 时补上），不改顺序、不落盘两次。"""
    if not path or int(dur or 0) <= 0:
        return load()
    items = load()
    k = path.lower() if is_url(path) else os.path.normcase(os.path.abspath(path))
    hit = False
    for e in items:
        ek = (e["p"].lower() if is_url(e["p"])
              else os.path.normcase(os.path.abspath(e["p"])))
        if ek == k:
            if e.get("dur") == int(dur):
                return items         # 一样就别写盘（durationChanged 会来好几次）
            e["dur"] = int(dur)
            hit = True
            break
    return _save(items) if hit else items


def rename(old: str, new: str) -> list[dict]:
    """条目改了地址（媒体库里编辑「地址」这一栏）：历史里那一行跟着改。

    不跟着改的话，最近播放会留一条指向旧地址的死条目，点开就报错。
    """
    if not old or not new or old == new:
        return load()
    items = load()
    hit = False
    for e in items:
        if e["p"] == old:
            e["p"] = new
            hit = True
    return _save(items) if hit else items


def drop(paths) -> list[dict]:
    """从最近播放里去掉几条（不碰磁盘文件）。"""
    ks = set()
    for p in paths or []:
        if not p:
            continue
        ks.add(p.lower() if is_url(p) else os.path.normcase(os.path.abspath(p)))
    if not ks:
        return load()
    keep = [
        e for e in load()
        if (e["p"].lower() if is_url(e["p"])
            else os.path.normcase(os.path.abspath(e["p"]))) not in ks
    ]
    return _save(keep)


def clear() -> None:
    _save([])


def shown(items, n: int = RECENT_SHOW) -> list[dict]:
    """面板用的那几条。"""
    return list(items or [])[:n]
