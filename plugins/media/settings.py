# -*- coding: utf-8 -*-
"""media 插件自己的设置：播放倍速、音量、窗口位置大小。

为什么单独一份而不是塞进 capture 的 capture.json：
    media 插件在两个 app 里都会被装上（截图工具里播本地视频、播放器 app 里
    播片单）。共用一份配置的话，在 A app 里调的音量会跑到 B app 里去，
    而且两份 capture.json 的路径不一样，读哪一个都是错的。
    落盘在 `data/<slug>/media/media.json`，跟着 app 走，天然隔离。

不依赖 Qt：纯读写 + 范围校验。窗口几何由 player.py 用就行了。
"""

from __future__ import annotations

import json
import os

DEFAULTS = {
    # 播放倍速。档位清单在 player.RATES，这里只做范围兜底 ——
    # 不认识档位清单，免得两边各写一份、改一处漏一处
    "player_rate": 1.0,
    # 音量 0~100。下次开窗沿用：追剧的人一般不动它，
    # 但第一次把音量拖到 30 之后，每次回来都是 100 会很难受
    "player_volume": 60,
    # 窗口位置大小。-1 表示没记过，居中打开
    "win_w": 1000,
    "win_h": 640,
    "win_x": -1,
    "win_y": -1,
    # 播放器 app 的左侧列表展开着没有。收起状态也要记住：
    # 有人只想看画面，不希望每次开窗都先看见一列片名
    "panel_open": True,
    # 左侧两级列表各自的折叠状态。「最近播放」常常就那两三部轮流看，
    # 一直占着上半屏；收起来只留一行组头，把位置让给当前列表
    "recent_open": True,
    "list_open": True,
    # 「媒体库」这一整层（一级组头）的折叠状态。三级结构里它是分类的父级，
    # 收起来就只留「媒体库 N」一行，最近播放腾出位置
    "lib_open": True,
    # 分类（动作 / 爱情 …）的折叠状态：收起的分类名放这里。分类是用户
    # 自己建的，有几个不定，所以只能存「收起了哪些」，不能给每个分类一个开关
    "closed_cats": [],
    # 网络 m3u8 默认先起本地中转（hls.py）。开它不是为防盗链，是为了
    # 落盘缓存 + 多线程预读：Qt 自己取 HLS 是单连接顺序取片，站点按连接
    # 限速时吃不满带宽；走中转以后进度条上还会多一条「已缓存」灰带。
    # 关掉 = 直连优先（失败才中转），排查「卡是不是中转造成的」时用
    "hls_cache": True,
    # 防盗链中转（hls.py）：直连被拒（403/坏播放列表）时自动改走本地中转。
    # 关掉就只认直连，失败就报错 —— 排查「到底是谁的问题」时有用
    "hls_auto": True,
    # 下面三条留空 = 用默认：Referer 取源站 origin、UA 用内置浏览器串、
    # 不带 Cookie。需要登录态的站才填 Cookie
    "hls_referer": "",
    "hls_ua": "",
    "hls_cookie": "",
}

_cache: dict | None = None


def _file() -> str:
    from core.paths import data_dir

    d = os.path.join(data_dir(), "media")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "media.json")


def _coerce(key: str, val):
    dflt = DEFAULTS[key]
    if key == "player_rate":
        try:
            v = float(val)
        except Exception:
            return dflt
        return round(v, 2) if 0.25 <= v <= 4.0 else dflt
    if key in ("player_volume",):
        try:
            return max(0, min(100, int(val)))
        except Exception:
            return dflt
    if key in ("win_w", "win_h"):
        try:
            v = int(val)
        except Exception:
            return dflt
        return max(360, min(8000, v))
    if key in ("win_x", "win_y"):
        try:
            return int(val)
        except Exception:
            return dflt
    if key in ("panel_open", "recent_open", "list_open", "lib_open"):
        return bool(val)
    if key in ("hls_auto", "hls_cache"):
        return bool(val)
    if key == "closed_cats":
        if not isinstance(val, list):
            return list(dflt)
        out: list[str] = []
        for c in val:
            c = str(c).strip() if isinstance(c, str) else ""
            if c and c not in out:
                out.append(c[:40])
        return out
    if key in ("hls_referer", "hls_ua", "hls_cookie"):
        # 头字段长度给个上限：这几条会原样拼进请求头，粘一整篇 HTML 进来
        # 会让 urllib 直接抛 ValueError
        return str(val if val is not None else "").strip()[:1024]
    return dflt


def _normalize(raw) -> dict:
    out = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return out
    for k in DEFAULTS:
        if k in raw:
            out[k] = _coerce(k, raw[k])
    return out


def load(force: bool = False) -> dict:
    """读配置。进程内缓存，save() 会刷新。"""
    global _cache
    if _cache is not None and not force:
        return _cache
    raw = {}
    try:
        with open(_file(), "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        raw = {}
    _cache = _normalize(raw)
    return _cache


def save(cfg: dict) -> bool:
    """原子写：先写 .tmp 再 replace，断电不留半个文件。"""
    global _cache
    cfg = _normalize(cfg)
    try:
        path = _file()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        _cache = cfg
        return True
    except Exception:
        return False


def update(**kw) -> bool:
    """改几项。调用方拿到的仍是同一份字典，写失败返回 False 不抛。"""
    cfg = dict(load())
    cfg.update(kw)
    return save(cfg)
