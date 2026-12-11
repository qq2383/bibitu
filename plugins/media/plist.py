# -*- coding: utf-8 -*-
"""上次的播放列表：下次开播放器还摆在那儿，停在同一集。

存 `data/<slug>/media/plist.json`（v2）：

    {"v": 2,
     "items": [{"n": "第一集", "u": "e:\\片\\01.mp4", "c": "动作"}, ...],
     "idx": 1, "mode": "order", "cats": ["动作", "爱情"]}

v1 是纯路径数组 `["e:\\片\\01.mp4", ...]`，读的时候自动升级成
`{"n": "", "u": 路径, "c": ""}` —— 老数据不用手改、也不用备份。

为什么带 name / cat：
    播放器左侧已经不是「一次要看的片单」，而是一个小媒体库：条目要有
    名字（片名可以起得比文件名好认）、地址（本地路径或 m3u8 链接）、
    分类（动作 / 爱情 / 纪录片…）。三样都存下来，改名、换地址、挪分类
    才不会一重启就丢。

    `cats` 单独存分类的**顺序**：条目里只有「属于哪个分类」，「分类谁先谁后」
    是全局的，只靠条目推不出来（空分类也会凭空消失）。

为什么不塞进 media.json：
    media.json 是设置，每一项都要过 _coerce 的类型校验；列表是变长数据，
    混进去会让那份归一化逻辑变成半设置半数据。而且几百条路径写进设置里，
    改个音量也要把整张列表重写一遍。

读的时候丢掉已经不存在的本地文件（换盘、改名、移走），别留一堆点开就报错的
条目；idx 跟着往前挪，尽量还停在同一集。URL 条目原样保留 —— 它没有「存不存在」
可查，删掉会让「上次看的那个链接」凭空消失。分类名跟着条目走：条目全被剔掉
的分类会留下来当空壳（用户刚建好、还没往里放东西），这是有意的。
"""

from __future__ import annotations

import json
import os

from core.mediafile import is_url

MAX_ITEMS = 500          # 再多也不像一个「本次要看的列表」了，是媒体库的事
MAX_NAME = 120           # 名字长度上限：粘一整篇 HTML 进来也不至于撑破面板
MAX_CAT = 40
MODES = ("order", "all", "one")   # 顺序播放 / 列表循环 / 单集循环

def _empty() -> dict:
    """每次都新建一份：共用一个常量的话，调用方一改 items，
    「空列表」就被永久改脏了。"""
    return {"items": [], "idx": 0, "mode": "order", "cats": []}


def _file() -> str:
    from core.paths import data_dir

    d = os.path.join(data_dir(), "media")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "plist.json")


def _entry(raw) -> dict | None:
    """一条记录归一成 {"n", "u", "c"}。不认识的形态返回 None。"""
    if isinstance(raw, str):
        name, url, cat = "", raw, ""
    elif isinstance(raw, dict):
        name = raw.get("n") or raw.get("name") or ""
        url = raw.get("u") or raw.get("url") or raw.get("p") or raw.get("path") or ""
        cat = raw.get("c") or raw.get("cat") or raw.get("category") or ""
    else:
        return None
    if not isinstance(url, str) or not url.strip():
        return None
    return {
        "n": str(name).strip()[:MAX_NAME],
        "u": url,
        "c": str(cat).strip()[:MAX_CAT],
    }


def load() -> dict:
    """返回 {"items": [{n,u,c}], "idx": int, "mode": str, "cats": [str]}。

    坏了就返回空列表，不抛 —— 记不住列表不该把播放器拖垮。
    """
    try:
        with open(_file(), "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return _empty()
    if not isinstance(raw, dict):
        return _empty()

    items: list[dict] = []
    for it in raw.get("items") or []:
        e = _entry(it)
        if e is None:
            continue
        # URL 没有「存不存在」可查，原样留着
        try:
            if not is_url(e["u"]) and not os.path.isfile(e["u"]):
                continue
        except OSError:
            continue
        items.append(e)
        if len(items) >= MAX_ITEMS:
            break

    cats: list[str] = []
    for c in raw.get("cats") or []:
        if isinstance(c, str) and c.strip() and c.strip() not in cats:
            cats.append(c.strip()[:MAX_CAT])
    # 条目里出现、但没登记过的分类补到最后：老数据升级上来时，
    # 分类顺序没有历史可依，按第一次出现的位置排就行
    for e in items:
        if e["c"] and e["c"] not in cats:
            cats.append(e["c"])

    try:
        idx = int(raw.get("idx") or 0)
    except Exception:
        idx = 0
    mode = raw.get("mode")
    if mode not in MODES:
        mode = "order"
    if not items:
        # 库是空的，但分类是用户建的「架子」，不能跟着条目一起没了 ——
        # 刚建好分类、还没往里放东西就关掉，下次开窗得还在
        return {"items": [], "idx": 0, "mode": mode, "cats": cats}
    return {
        "items": items,
        "idx": max(0, min(idx, len(items) - 1)),
        "mode": mode,
        "cats": cats,
    }


def save(items, idx: int = 0, mode: str = "order", cats=None) -> bool:
    """原子写（先 .tmp 再 replace）。失败返回 False，不抛。

    items 可以是 [{"n","u","c"}] 或旧的纯路径数组，两种都收。
    """
    clean: list[dict] = []
    for it in items or []:
        e = _entry(it)
        if e is not None:
            clean.append(e)
        if len(clean) >= MAX_ITEMS:
            break
    if mode not in MODES:
        mode = "order"
    cat_list: list[str] = []
    for c in cats or []:
        if isinstance(c, str) and c.strip() and c.strip()[:MAX_CAT] not in cat_list:
            cat_list.append(c.strip()[:MAX_CAT])
    data = {
        "v": 2,
        "items": clean,
        "idx": max(0, min(int(idx or 0), max(0, len(clean) - 1))),
        "mode": mode,
        "cats": cat_list,
    }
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
