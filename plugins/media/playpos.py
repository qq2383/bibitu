# -*- coding: utf-8 -*-
"""本地视频的播放进度：记住每个片子看到哪，下次打开接着放。

为什么塞进 media 插件自己的目录而不是 capture 那份配置：
    那份配置是「用户设置」，每次改热键 / 主题都要整份重写；播放进度是
    高频变动的运行时数据，混进去会让设置文件每 15 秒被写一次，还有两处
    同时写的风险。单独一个 playpos.json，写坏了最多丢进度，不影响启动。
    放 media 目录还有个好处：播放器 app 和截图 app 各有各的进度，
    互不干扰（data/<slug>/media/ 两边分开）。

为什么用路径当键：
    本地视频没有稳定 id（改名 = 换片），相对路径又依赖 cwd。用绝对路径
    最直白；文件没了就当成没记录，过期条目顺手清掉。
"""

from __future__ import annotations

import json
import os
import time

from core.mediafile import is_url

MAX_ITEMS = 400          # 再多就只有坏处：查找变慢、文件变大，没人翻这么久以前的片子
KEEP_DAYS = 120          # 两个月没碰过的记录自动清掉
SAVE_EVERY_MS = 15000    # 播放中落盘的节流间隔（由 player.py 的定时器控制）

# 续播门槛：太靠前（刚开场）或太靠后（已经看完）都不值得跳，
# 跳了反而让人以为片子放错了
RESUME_MIN_MS = 8000
RESUME_TAIL_MS = 25000
MIN_DUR_MS = 40000       # 40 秒以下的短片不记进度：一集看完也就一次

_cache: dict | None = None
_dirty = False


def _file() -> str:
    from core.paths import data_dir

    d = os.path.join(data_dir(), "media")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "playpos.json")


def _key(path: str) -> str:
    """本地文件按绝对路径归一；URL 原样当键（abspath 会把 URL 拆成一团乱码）。"""
    try:
        if is_url(path):
            return str(path).strip()
        return os.path.normcase(os.path.abspath(path))
    except Exception:
        return path


def _load() -> dict:
    global _cache
    if _cache is not None:
        return _cache
    _cache = {}
    try:
        with open(_file(), "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return _cache
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, dict):
        return _cache
    now = int(time.time())
    for k, v in items.items():
        # 每条 [位置ms, 总长ms, 写入时刻]。结构不对就丢，不让一个坏条目
        # 影响别的片子的进度
        if not isinstance(v, list) or len(v) < 3:
            continue
        try:
            pos, dur, at = int(v[0]), int(v[1]), int(v[2])
        except Exception:
            continue
        if pos < 0 or dur <= 0 or at <= 0:
            continue
        if now - at > KEEP_DAYS * 86400:
            continue
        _cache[str(k)] = [pos, dur, at]
    return _cache


def get(path: str) -> int:
    """上次看到的位置（毫秒）。没记录 / 看完过 / 不值得跳 → 0。"""
    rec = _load().get(_key(path))
    if not rec:
        return 0
    pos, dur, _at = rec
    if dur < MIN_DUR_MS:
        return 0
    if pos < RESUME_MIN_MS or pos > dur - RESUME_TAIL_MS:
        return 0
    return pos


def put(path: str, pos_ms: int, dur_ms: int) -> None:
    """记一个位置。只改内存，落盘由 flush() 统一做（播放中每 15 秒一次）。"""
    global _dirty
    if dur_ms <= 0 or pos_ms < 0:
        return
    if dur_ms < MIN_DUR_MS:
        return
    items = _load()
    k = _key(path)
    old = items.get(k)
    # 位置没变就别标脏：暂停着不动的时候，定时器每次都写盘没意义
    if old and old[0] == pos_ms and old[1] == dur_ms:
        return
    items[k] = [int(pos_ms), int(dur_ms), int(time.time())]
    _dirty = True
    if len(items) > MAX_ITEMS:
        # 溢出就删最久没碰的几条（at 最小），不是删最早打开的
        for kk in sorted(items, key=lambda x: items[x][2])[: len(items) - MAX_ITEMS]:
            items.pop(kk, None)


def rename(old: str, new: str) -> None:
    """条目地址变了：把进度换个键，别让「刚看到 42 分钟」白丢。"""
    global _dirty
    if not old or not new or old == new:
        return
    items = _load()
    rec = items.pop(_key(old), None)
    if rec is not None:
        items[_key(new)] = rec
        _dirty = True


def drop(path: str) -> None:
    """看完了 / 用户要求从头：把记录清掉，下次不跳。"""
    global _dirty
    if _load().pop(_key(path), None) is not None:
        _dirty = True


def flush(force: bool = False) -> bool:
    """内存里的进度写进文件。返回是否真的写了。"""
    global _dirty
    if not _dirty and not force:
        return False
    path = _file()
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"v": 1, "items": _load()}, f, ensure_ascii=False)
        os.replace(tmp, path)
        _dirty = False
        return True
    except Exception:
        # 写不进去就算了：进度是便利，不该因此弹错误框
        return False
