# -*- coding: utf-8 -*-
"""网络流本地中转 —— 只为 m3u8 / mpd / mp4 直链服务。

**这份是从 `bibitu_old/stream.py`（1149 行，纯标准库）搬过来的，不是重写。**
老项目里已经把坑踩完了：分片缓存、预读、AES key 改写、Range/206 透传、
127.0.0.1 随机端口、backlog 64。搬过来只改了三处：可选的 UA/Cookie、
缓存目录注释、以及这份抬头。

为什么非要有这个东西：
    Qt 的 ffmpeg 后端去取流时，请求头里只有 `User-Agent: Lavf/<版本>`，
    一个 Referer 都没有（实测抓包确认）。大量站点的播放列表会因此回 403
    或者干脆回一段 HTML 错误页 —— 播出来的现象就是「打不开」。而
    QMediaPlayer 只暴露 setSource，没有地方能塞请求头。所以只能在这儿补：
    起一个只监听 127.0.0.1 的小代理，用浏览器的 UA + 站点 Referer 去取上游，
    再把 m3u8 里每一行 URI 改写成中转地址（分片、子播放列表、AES 密钥、
    init 段全覆盖）。不是播放列表的响应原样透传，Range / 206 一并转发 ——
    mp4 直链照样能拖进度。

本地缓存 + 预读（2026-12 加，对应「能不能多线程缓存到 temp 提速」）：
    ffmpeg 取 HLS 是「一块一块顺序要」的：每块都是一次新的 TCP+TLS 握手，
    站点按单连接限速时一根连接吃不满带宽；拖回看过的地方又要整块重下。
    所以中转这层顺手做两件事：
      1. 读过的分片写进 %LOCALAPPDATA%\\Bibitu\\stream\\，同一地址再要直接读盘回；
         拖回、重播、重新打开同一个片子都不用再走网络
      2. 播放器往前播时，后台 PREFETCH_WORKERS 条线程跟着预读 AHEAD 个分片
         （只对带 #EXT-X-ENDLIST 的 VOD；直播的块还没生成，预读没有意义）。
    关于「预读要不要给播放器让路」：v2.24 之前是让的，前提是「抢同一根网线」。
    2026-12 实测这个站是按连接限速（单连接 2.66 Mbps，1/2/4/6 路叠加到
    2.66/5.13/7.27/11.60 Mbps，近似线性），播放器自己那路有独立配额，
    让路等于白扔掉 3/4 的带宽 —— 所以 v2.25 起不让了，改成多开线程抢总量。
    边界：不合并成 mp4、不保证跨次启动（清过缓存就没了）、总量有上限，
    超出按最久没读的删。

边界（写清楚，免得指望它万能）：
    · 只监听 127.0.0.1，随机端口，随播放器停掉
    · 只转发 GET / HEAD
    · Cookie 可选（start(cookie=...) 传了才转发），默认不带 —— 要登录态又
      没给 Cookie 的流照样播不了
    · 不改写 mpd（DASH 的 BaseURL 语义不同，Qt 后端本来就很少吃到）
"""

import hashlib
import os
import re
import socketserver
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler

# 用常见浏览器的 UA。站点拦 Lavf/* 是最常见的一档
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# m3u8 里带 URI 的属性：EXT-X-KEY / EXT-X-MAP / EXT-X-MEDIA / EXT-X-I-FRAME-STREAM-INF
_URI_ATTR = re.compile(r'URI="([^"]*)"')

# ---- 缓存参数。改这几个数就够，别再散到别处去
CACHE_ENABLED = True              # 默认开关；设置里 stream_cache=false 关掉
CACHE_MAX_BYTES = 2 * 1024 ** 3   # 盘上总量上限 2GB；一部两小时 1080p 约 0.5~1.2GB，
                                  # 1GB 时看到片尾会把开头挤掉，回头重看又得重下
CACHE_MAX_OBJ = 16 * 1024 * 1024  # 单块上限：更大的（mp4 直链、4K 分片）不进内存缓存
CACHE_KEEP_DAYS = 3.0             # 超过这个天数没被碰过的，下次启动清掉
AHEAD = 160                       # 预读窗口：比播放位置往前多少块。按常见的
                                  # 4~10 秒一块算是 10~25 分钟；用户实测站点单连接
                                  # 只有 3~4 Mbps，正好够 1x 播，一没缓冲就卡，
                                  # 所以宁可多下点（160 块约 100MB，2GB 上限吃得下）
PREFETCH_WORKERS = 6              # 预读线程数。站点按「每连接」限速，多开能叠加：
                                  # v2.24 实测 1/2/4/6 路 = 2.66/5.13/7.27/11.60 Mbps。
                                  # 6 路约 11.6 Mbps，够 4 倍速追片；再往上要担心
                                  # 站点按 IP 限总连接数、以及家里上行/路由扛不住，
                                  # 出问题就先降到 4
PREFETCH_TRIES = 3                # 同一块最多试几次。原来失败一次就永久放弃 ——
                                  # cursor 早推过去了，那个格子再没人填，灰带在那里
                                  # 断开、播到那里也卡（v2.26 实测窗口千疮百孔的真因）
PREFETCH_RETRY_MAX = 256          # 重试队列上限，免得上游全挂时堆成无限长
BUFFER_GAP = 2                    # 灰带允许跳过的空片数。4 秒一片，漏两片是 8 秒，
                                  # 跟 160 片的窗口比是零头；真要按严格连续算，
                                  # 漏一片就把后面几十片全遮掉，等于没有灰带
PREFETCH_SKIP = 32                # 播放位置比预读领先这么多片时，预读直接跟过去，
                                  # 不从头补。续播/拖进度后不跟的话，会把前面几千
                                  # 个洞慢慢填满，用户根本不看，纯白下


def _origin(url: str) -> str:
    """scheme://host[:port]/ —— 站点校验 Referer 时最基本的一条。"""
    try:
        u = urllib.parse.urlsplit(url)
    except Exception:
        return ""
    if not u.scheme or not u.netloc:
        return ""
    return "%s://%s/" % (u.scheme, u.netloc)


def cache_root() -> str:
    """缓存根目录。

    放 %LOCALAPPDATA%，不放 %TEMP%。TEMP 是 Windows「存储感知 / 磁盘清理」
    的重点清理对象 —— 用户机器上整个缓存目录被清空过一次（昨天 22:22 建
    的目录、看完一部片之后里面一个文件都不剩），等于前面全白下。LOCALAPPDATA
    不会被常规清理扫到，也不影响系统盘回收那点垃圾。
    """
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Bibitu", "stream")


def _legacy_cache_root() -> str:
    """v2.23 之前放 TEMP 的那个位置。"""
    return os.path.join(tempfile.gettempdir(), "Bibitu", "stream")


_dropped_legacy = False


def _drop_legacy_cache() -> None:
    """把老位置清掉，别留一堆没人管的文件在 TEMP 里。一次进程只跑一次。"""
    global _dropped_legacy
    if _dropped_legacy:
        return
    _dropped_legacy = True
    root = _legacy_cache_root()
    if not os.path.isdir(root):
        return
    try:
        for name in os.listdir(root):
            try:
                os.remove(os.path.join(root, name))
            except Exception:
                pass
        os.rmdir(root)
    except Exception:
        pass


def cache_usage() -> tuple:
    """(占用字节数, 分片个数)。只数 .bin；.type 是配套的几字节，忽略。"""
    total = 0
    count = 0
    try:
        names = os.listdir(cache_root())
    except Exception:
        return 0, 0
    for name in names:
        if not name.endswith(".bin"):
            continue
        try:
            total += os.path.getsize(os.path.join(cache_root(), name))
            count += 1
        except Exception:
            continue
    return total, count


def clear_cache() -> int:
    """清空缓存目录，返回释放的字节数。

    播放中正在读的分片在 Windows 上删不掉，跳过就是了 —— 剩下那几块
    下次播放照样能用，别的全清。
    """
    root = cache_root()
    freed = 0
    try:
        names = os.listdir(root)
    except Exception:
        return 0
    for name in names:
        if not name.endswith(".bin"):
            continue
        p = os.path.join(root, name)
        try:
            size = os.path.getsize(p)
            os.remove(p)
        except Exception:
            continue
        freed += size
        try:
            os.remove(p[:-4] + ".type")   # 配套的 content-type，一起走
        except Exception:
            pass
    for name in names:                    # 上次被强行结束留下的半截文件
        if name.endswith(".tmp"):
            try:
                os.remove(os.path.join(root, name))
            except Exception:
                pass
    return freed


# ---------------------------------------------------------------- 磁盘缓存
class _CacheWriter:
    """边收边落盘的写句柄。字节先写 .tmp，收全了才原子换名。

    存在的意义：转发那一侧不再「整块收进内存再一次性写盘」，可以收到一块
    就发给播放器一块，同时把同一批字节灌进这里。盘写失败或中途断了就
    abort()，正式文件名永远不会出现半个分片。
    """

    def __init__(self, cache, url: str, ctype: str):
        self.cache = cache
        self.ctype = (ctype or "application/octet-stream")[:120]
        self.path, self.tpath = cache._path(url)
        self.tmp = "%s.%d.tmp" % (self.path, threading.get_ident())
        self.n = 0
        self.error = ""
        try:
            self.f = open(self.tmp, "wb")
        except Exception as e:
            self.error = "%s: %s" % (type(e).__name__, e)
            self.f = None          # 盘写不了就不缓存，转发照常

    def write(self, chunk: bytes) -> None:
        if self.f is None or not chunk:
            return
        try:
            self.f.write(chunk)
            self.n += len(chunk)
        except Exception:
            self.abort()

    def commit(self) -> None:
        if self.f is None:
            return
        try:
            self.f.close()
        except Exception:
            pass
        self.f = None
        if self.n <= 0:
            self.abort()
            return
        try:
            os.replace(self.tmp, self.path)
            tp = self.tpath + ".tmp"
            with open(tp, "w", encoding="utf-8") as g:
                g.write(self.ctype)
            os.replace(tp, self.tpath)
        except Exception:
            self.abort()
            return
        self.cache._note_written(self.n)

    def abort(self) -> None:
        if self.f is not None:
            try:
                self.f.close()
            except Exception:
                pass
            self.f = None
        try:
            os.remove(self.tmp)
        except Exception:
            pass


class StreamCache:
    """分片级的读穿缓存。key 用 URL 的 sha1，值就是原始字节。

    只存「非播放列表、非 Range」的响应：播放列表会变（直播尤其），
    Range 请求（mp4 拖进度）本来就只取一段，缓存了也没人复用。
    """

    def __init__(self, root: str = ""):
        self.root = root or cache_root()
        self.error = ""            # 盘不可用时的原因，调用方拿它写日志
        self.last_error = ""       # 最近一次流式写入打不开的原因
        self._lock = threading.Lock()
        self._added = 0            # 本次进程写入的字节数，用来触发清理
        self._pruning = False
        try:
            os.makedirs(self.root, exist_ok=True)
            probe = os.path.join(self.root, ".ok")
            with open(probe, "wb") as f:
                f.write(b"")
        except Exception as e:
            self.error = "%s: %s" % (type(e).__name__, e)
            self.root = ""         # 盘不可写就退化成「没有缓存」，别影响播放

    # ---- 路径
    def _key(self, url: str) -> str:
        return hashlib.sha1(url.encode("utf-8", "replace")).hexdigest()

    def _path(self, url: str):
        k = self._key(url)
        return os.path.join(self.root, k + ".bin"), os.path.join(self.root, k + ".type")

    # ---- 读
    def has(self, url: str) -> bool:
        if not self.root:
            return False
        p, _ = self._path(url)
        try:
            return os.path.getsize(p) > 0
        except Exception:
            return False

    def read(self, url: str):
        """命中返回 (body, content_type)，否则 None。"""
        if not self.root:
            return None
        p, t = self._path(url)
        try:
            with open(p, "rb") as f:
                body = f.read()
        except Exception:
            return None
        if not body:
            return None
        try:
            os.utime(p, None)      # 顺便当 LRU 的「最近用过」时间
        except Exception:
            pass
        ctype = "application/octet-stream"
        try:
            with open(t, "r", encoding="utf-8") as f:
                ctype = f.read().strip() or ctype
        except Exception:
            pass
        return body, ctype

    # ---- 写
    def begin(self, url: str, ctype: str = ""):
        """开一个流式写入句柄（见 _CacheWriter）。盘不可写就返回 None。"""
        self.last_error = ""
        if not self.root:
            self.last_error = self.error or "缓存根目录为空"
            return None
        w = _CacheWriter(self, url, ctype)
        if w.f is None:
            self.last_error = w.error or "打不开临时文件"
            return None
        return w

    def _note_written(self, n: int):
        with self._lock:
            self._added += n
            # 攒到上限的四分之一再扫一次盘：1GB 时等于原来的 256MB，
            # 上限调大就自动变稀，免得写一点就扫一遍
            due = self._added > CACHE_MAX_BYTES // 4 and not self._pruning
            if due:
                self._added = 0
                self._pruning = True
        if due:
            threading.Thread(target=self._prune_async, daemon=True,
                             name="bibitu-cache-prune").start()

    def write(self, url: str, body: bytes, ctype: str = ""):
        if not self.root or not body:
            return
        p, t = self._path(url)
        tmp = "%s.%d.tmp" % (p, threading.get_ident())
        try:
            with open(tmp, "wb") as f:
                f.write(body)
            os.replace(tmp, p)     # 原子换名：读的一侧永远看不到半个文件
            with open(t + ".tmp", "w", encoding="utf-8") as f:
                f.write((ctype or "application/octet-stream")[:120])
            os.replace(t + ".tmp", t)
        except Exception:
            for x in (tmp, t + ".tmp"):
                try:
                    os.remove(x)
                except Exception:
                    pass
            return
        self._note_written(len(body))

    def _prune_async(self):
        try:
            self.prune()
        finally:
            with self._lock:
                self._pruning = False

    # ---- 清理
    def prune(self, max_bytes: int = CACHE_MAX_BYTES,
              keep_days: float = CACHE_KEEP_DAYS):
        """按「最久没读」删到上限以内，顺手清掉过期的和上次没写完的残片。

        启动时跑一次：上一个版本/上一次播放留下的缓存不至于无限堆着。
        """
        if not self.root:
            return
        now = time.time()
        items = []
        total = 0
        try:
            names = os.listdir(self.root)
        except Exception:
            return
        for name in names:
            p = os.path.join(self.root, name)
            try:
                st = os.stat(p)
            except Exception:
                continue
            if name.startswith(".ok"):
                continue
            if name.endswith(".tmp"):
                # 半截文件（进程被杀时留下的），超过一小时就删
                if now - st.st_mtime > 3600:
                    try:
                        os.remove(p)
                    except Exception:
                        pass
                continue
            if not name.endswith(".bin"):
                continue
            total += st.st_size
            items.append((st.st_mtime, st.st_size, p, name))
        items.sort()               # 最久没读的排前面
        for mtime, size, p, name in items:
            old = now - mtime > keep_days * 86400
            if not old and total <= max_bytes:
                break
            # 只按「真的删掉了」扣账。Windows 上正被 ffmpeg / 预读线程打开的
            # 分片 os.remove 会失败：旧代码照样 total -= size，账本假降到 2G
            # 以内就收手，盘上文件一个没少 —— 实测涨到 2.85G 就是这么来的。
            gone = False
            for q in (p, p[:-4] + ".type"):
                try:
                    os.remove(q)
                    if q == p:
                        gone = True
                except Exception:
                    continue       # 这一个删不掉，再试配套的 .type
            if gone:
                total -= size      # 没删掉就不扣，循环继续找删得动的旧块


def _fetch_bytes(url: str, cfg: dict, limit: int = CACHE_MAX_OBJ):
    """预读线程用的取数：只要小块，超上限就截断（截断的不写缓存）。"""
    headers = {
        "User-Agent": cfg.get("ua") or UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if cfg.get("referer"):
        headers["Referer"] = cfg["referer"]
    if cfg.get("cookie"):
        headers["Cookie"] = cfg["cookie"]
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=25) as resp:
        ctype = resp.headers.get("Content-Type") or "application/octet-stream"
        body = resp.read(limit)
    return body, ctype


# ---------------------------------------------------------------- 预读
class _Prefetcher:
    """跟着播放位置往前预读几块，把分片落进磁盘缓存。

    不让路（v2.25 起）：站点按连接限速，播放器自己那一路有独立配额，
    预读多开线程抢的是剩下的总量，不是从播放器碗里夹菜（v2.24 实测
    1/2/4/6 路叠加到 2.66/5.13/7.27/11.60 Mbps）。原来的「播放器有请求
    在飞就停」看着保险，实际是白扔带宽：拖进度时播放器只那一小块要等，
    后面几十块全靠预读提前备好，停下反而更容易卡。

    播放位置怎么知道：播放器要哪一块，我们就记它的序号（note），
    预读永远只跑在「播放位置 + AHEAD」以内 —— 既够挡住抖动，又不会
    一口气把整部片子拖下来（用户看到一半跳走就白下了）。
    """

    def __init__(self, cache, cfg=None, log=None):
        self.cache = cache
        self.cfg = cfg or {}        # 和 handler 共用同一份：UA / Referer 只写一处
        self.log = log
        self._urls = []
        self._idx = {}
        self._acc = []              # 时长前缀和，len = len(urls) + 1
        self._cursor = 0            # 下一个要预读的序号
        self._play = -1             # 播放器最近要过的序号
        self._lock = threading.Lock()
        self._retry = deque()       # 失败的块排这儿重来（见 _requeue）
        self._tries = {}            # url -> 已经失败过几次
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads = []
        self.done = 0
        self.fail = 0

    # ---- 播放器那边调
    def set_playlist(self, urls, durs=None):
        urls = [u for u in urls if u]
        if not urls:
            return
        with self._lock:
            if urls == self._urls:
                return
            self._urls = urls
            self._idx = {u: i for i, u in enumerate(urls)}
            self._acc = self._prefix(durs, len(urls))
            self._cursor = 0
            self._play = -1
            self._retry.clear()     # 换了片子，上一部没下完的作废
            self._tries.clear()
        self._ensure_threads()
        self._wake.set()

    @staticmethod
    def _prefix(durs, n):
        """时长前缀和。给的时长跟分片数对不上（多/少/全是 0）就作废 ——
        「已缓存到哪」宁可整条不画，也不能画一条错的时间。"""
        if not durs or len(durs) != n:
            return []
        acc = [0.0]
        for d in durs:
            try:
                d = float(d)
            except Exception:
                return []
            if d <= 0:
                return []
            acc.append(acc[-1] + d)
        return acc

    def note(self, url):
        """播放器要了一块：预读位置跟着挪，别在它后面磨蹭。"""
        with self._lock:
            i = self._idx.get(url)
            if i is None:
                return
            if i > self._play:
                self._play = i
            # 播放器直接跳到很后面（续播、拖进度条）：预读也该跟过去，不能
            # 还从头一片片铺。否则重开程序后从中段续播，预读会先把前面几千
            # 个洞一路补上来 —— 用户根本不会回头看那些，纯白下（2GB 上限
            # 也扛不住）。往回留 8 片，刚播过的那点还够拖回去
            if i - self._cursor > PREFETCH_SKIP:
                self._cursor = max(0, i - 8)
            if i + 1 > self._cursor:
                self._cursor = i + 1

    # ---- 线程
    def _ensure_threads(self):
        self._threads = [t for t in self._threads if t.is_alive()]
        while len(self._threads) < PREFETCH_WORKERS:
            t = threading.Thread(target=self._run, daemon=True,
                                 name="bibitu-prefetch-%d" % len(self._threads))
            t.start()
            self._threads.append(t)

    def _run(self):
        while not self._stop.is_set():
            url = self._next()
            if url is None:
                self._wake.wait(0.25)
                self._wake.clear()
                continue
            if self._stop.is_set():
                return
            if self.cache is not None and self.cache.has(url):
                continue
            try:
                body, ctype = _fetch_bytes(url, self.cfg)
            except Exception:
                self.fail += 1
                self._requeue(url)
                continue
            if not body:
                self._requeue(url)
                continue
            self.done += 1
            if self.cache is not None:
                self.cache.write(url, body, ctype)

    def _requeue(self, url):
        """这一块没下成，排回队尾重来。

        原来失败就直接跳过了，可 cursor 已经推过去，那个格子在本次播放里
        再没人填：灰带正好在那里断开（v2.26 实测就是从 1594 那片断的），
        播到那里也只能现拉。试够次数就认栽，不跟坏块死磕。
        """
        with self._lock:
            n = self._tries.get(url, 0) + 1
            if n > PREFETCH_TRIES or len(self._retry) >= PREFETCH_RETRY_MAX:
                self._tries.pop(url, None)
                return
            self._tries[url] = n
            self._retry.append(url)
        self._wake.set()
        time.sleep(0.2)             # 失败多半是上游抽了，别立刻撞回去

    def _next(self):
        """拿下一块的地址。没有可干的活就返回 None。

        _cursor 的推进在锁里做，几个线程各拿各的，不会撞同一块。
        重试队列优先：那是已经漏掉的洞，比继续往前铺新块更值钱。
        """
        with self._lock:
            if self._retry:
                return self._retry.popleft()
            if not self._urls or self._cursor >= len(self._urls):
                return None
            if self._cursor > self._play + AHEAD:
                return None
            url = self._urls[self._cursor]
            self._cursor += 1
            return url

    def buffered(self):
        """「已连续缓存到第几秒」，给播放器的灰带用。

        返回 (已缓存到多少秒, 全片多少秒)；说不准就返回 None —— 调用方
        拿 None 是不画，不是画满。判据是「从当前播放位置往后，一路连续
        有盘」，跳一段就像网页播放器那条灰带一样断开重算。

        当前正在播的那一片常常还没落盘（边收边发，收完才改名），所以
        允许跳过开头一两个，不然灰带永远长不出来。

        中间也允许跳 BUFFER_GAP 个空片：4 秒一片，漏两片就是 8 秒，跟
        160 片的窗口比是零头。按严格连续算的话漏一片就把后面几十片全
        遮掉 —— 实测就是这个让灰带只剩 5 个像素宽，看着像「没有」。
        """
        with self._lock:
            urls, acc, i0 = self._urls, self._acc, self._play
        cache = self.cache
        if cache is None or not urls or not acc:
            return None
        n = len(urls)
        i0 = max(0, min(n - 1, i0))
        i = i0
        while i < n and not cache.has(urls[i]):
            if i - i0 >= 2:
                return None
            i += 1
        if i >= n:
            return None
        last = i
        while last + 1 < n:
            if cache.has(urls[last + 1]):
                last += 1
                continue
            k = last + 1
            while k < n and not cache.has(urls[k]) and k - last <= BUFFER_GAP:
                k += 1
            if k < n and cache.has(urls[k]):
                last = k             # 跳过小洞，接着往后数
                continue
            break
        return acc[last + 1], acc[-1]

    def stop(self):
        self._stop.set()
        self._wake.set()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):        # 别往 stderr 刷屏
        pass

    def _note(self, msg):
        """出错时说一声。日志函数由调用方注入（stream 自己不认识 editor）。"""
        fn = self.server.cfg.get("log")     # type: ignore[attr-defined]
        if fn is None:
            return
        try:
            fn(msg)
        except Exception:
            pass

    # ---- 入口
    def do_GET(self):
        self._serve_inner(head_only=False)

    def do_HEAD(self):
        self._serve_inner(head_only=True)

    # ---- 实现
    def _serve_inner(self, head_only: bool):
        cfg = self.server.cfg                     # type: ignore[attr-defined]
        self._ranged = False      # _raw 会读它；早退的路径也得有个值
        parts = urllib.parse.urlsplit(self.path)
        # /s 或 /s.<ext>。扩展名只是给 ffmpeg 的 hls demuxer 看的（见 _wrap_url），
        # 服务端不按它办事，真取哪个地址全看 u=
        if not (parts.path == "/s"
                or urllib.parse.unquote(parts.path.rsplit("/", 1)[-1]).startswith("s.")):
            self._plain(404, "not found")
            return
        q = urllib.parse.parse_qs(parts.query)
        target = (q.get("u") or [""])[0]
        if not target.lower().startswith(("http://", "https://")):
            self._note("拒绝非 http 目标: %r" % target[:120])
            self._plain(400, "bad target")
            return

        rng = (self.headers.get("Range") or "").strip()
        if _whole_range(rng):
            # 「bytes=0-」是「要整个文件」，不是拖进度：剥掉按普通 GET 取。
            # 留着它上游必回 206，读缓存和写缓存两条路都被 206/Range 挡住
            rng = ""
        self._ranged = bool(rng)
        cache = cfg.get("cache")

        # 预读位置靠播放器的请求推 —— 只要它要的是列表里的块
        pf = cfg.get("pf")
        if pf is not None:
            pf.note(target)

        # 读过的最好走磁盘。带 Range 的不走（半块缓存没人复用，还会答错字节数）
        if cache is not None and not rng and not head_only:
            hit = cache.read(target)
            if hit is not None:
                body, ctype = hit
                self._send_bytes(200, ctype, body, False)
                return

        # 播放列表另有一层短缓存：这个站一条媒体列表 361KB、拉一趟 1.6~2.9 秒，
        # 重开窗口/续播跳转都躲不过它。表里只有「确认是 #EXTM3U 的响应」，
        # 所以这里不必先分辨类型，命中就是列表
        if not rng and not head_only:
            pl = _pl_cache_get(target)
            if pl is not None:
                self._serve_playlist(pl[0], pl[1], pl[2], head_only=False)
                return

        headers = {
            "User-Agent": cfg["ua"],
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        if cfg["referer"]:
            headers["Referer"] = cfg["referer"]
        if cfg.get("cookie"):
            headers["Cookie"] = cfg["cookie"]
        if rng:
            headers["Range"] = rng

        req = urllib.request.Request(target, headers=headers, method="GET")
        try:
            resp = urllib.request.urlopen(req, timeout=25)
        except urllib.error.HTTPError as e:
            # 把上游的状态码原样透传：让播放器看到 403 而不是「文件损坏」
            self._note("上游 %d %s ← %s" % (e.code, e.reason or "", target[:120]))
            self.send_response(e.code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            body = ("upstream %d %s" % (e.code, e.reason or "")).encode("utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if not head_only:
                try:
                    self.wfile.write(body)
                except Exception:
                    pass
            self.close_connection = True
            return
        except Exception as e:
            self._note("上游取流失败 %s ← %s" % (e, target[:120]))
            self._plain(502, "upstream failed: %s" % e)
            return

        try:
            self._relay(resp, target, head_only)
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def _relay(self, resp, target, head_only):
        cfg = self.server.cfg
        final = resp.geturl() or target

        # 判断「是不是播放列表」只看正文头 7 字节（#EXTM3U），不看后缀也不看
        # Content-Type —— 两者都会骗人：把 .m3u8 重定向到 mp4 的站、
        # Content-Type 写 mpegurl 实际回二进制的站都真实存在。
        # 只读 4KB 而不是整个读进来：万一真是个大文件，不至于先把内存吃光。
        try:
            head = resp.read(4096)
        except Exception as e:
            self._plain(502, "read failed: %s" % e)
            return
        # 带 BOM 的播放列表也认。注意 probe 只用于判断：不是播放列表时
        # 回放的还是原始 head —— 少 3 个字节会跟上游的 Content-Length 对不上
        probe = head[3:] if head.startswith(b"\xef\xbb\xbf") else head
        if not probe.startswith(b"#EXTM3U"):
            self._raw(resp, target, head, head_only)
            return

        try:
            body = probe + resp.read()
        except Exception as e:
            self._plain(502, "read failed: %s" % e)
            return

        ctype = resp.headers.get("Content-Type") or "application/vnd.apple.mpegurl"

        # 先记缓存再发正文。原来的顺序是「发完再记」，看着更稳，其实留了个
        # 窗口：正文一进 socket，客户端就能返回，紧接着的下一次请求可能抢在
        # 写表之前到达 —— 6 路预读一起抢 CPU 时这个窗口足以让「重开窗口本该
        # 命中」变成又拉一趟 1.6 秒。_pl_cache_put 只是写内存，放前面没有代价
        text = body.decode("utf-8", "replace")
        if "#EXTINF" in text:
            ttl = _PL_TTL_VOD if "#EXT-X-ENDLIST" in text else 0.0
        else:
            ttl = _PL_TTL_MASTER
        _pl_cache_put(target, body, ctype, final, ttl)
        self._serve_playlist(body, ctype, final, head_only)

    def _serve_playlist(self, raw: bytes, ctype: str, final: str, head_only: bool):
        """把列表原文改写成本端口的地址发出去，顺便把分片表喂给预读。

        上游原文 → 当前端口的地址这件事每次都要重做：缓存的原文里没有端口，
        而端口每个 StreamProxy 实例都不同。
        """
        cfg = self.server.cfg
        text = raw.decode("utf-8", "replace")
        out, segs, durs = _rewrite(text, final, cfg["wrap"])
        self._send_bytes(200, ctype or "application/vnd.apple.mpegurl",
                         out.encode("utf-8"), head_only)

        # 直播播放列表没有 ENDLIST：分片还在生成，预读没有意义。
        # 顺便把缓存也关掉 —— 直播的分片以后不会再看第二遍，写盘纯浪费。
        # 只有「媒体播放列表」（有 #EXTINF）才判直播：主播放列表列的是子列表，
        # 它天生没有 ENDLIST，照它判会把点播误认成直播、整条流的缓存全废
        if "#EXTINF" in text:
            cfg["live"] = "#EXT-X-ENDLIST" not in text
            pf = cfg.get("pf")
            if pf is not None and not cfg["live"] and len(segs) > 1:
                pf.set_playlist(segs, durs)

    def _raw(self, resp, target: str, head: bytes, head_only: bool):
        """非播放列表：原样透传，Range / 206 都保留。

        边收边发：每 64KB 到账就立刻写给播放器，不再整块收完再吐。
        TS 是 188 字节一包的裸流，播放器拿到头几十 KB 就能开始解复用、
        出画；一个 700KB 的分片按 3~4Mbps 要 1.5 秒才收完，等整块就是
        干等 1.5 秒黑屏。缓存仍在后台同步落盘（先写 .tmp、长度对上才换
        名），命中率不受影响。
        """
        status = getattr(resp, "status", 200) or 200
        cfg = self.server.cfg
        cache = cfg.get("cache")
        clen = resp.headers.get("Content-Length")
        try:
            size = int(clen) if clen and clen.isdigit() else -1
        except Exception:
            size = -1

        # 只有「小对象、非 Range、非直播」才顺手缓存。大文件（整片 mp4）
        # 照旧纯透传 —— 不能为了缓存把一个 2GB 的文件先收进内存；现在连
        # 小对象也不在内存里攒了，边发边写盘
        cw = None
        if (cache is not None and not head_only and not self._ranged
                and status != 206 and not cfg.get("live")
                and 0 <= size <= CACHE_MAX_OBJ):
            # 键用「播放器要的地址」而不是重定向后的：播放器下次要的还是
            # 原地址，用 geturl() 存的话永远命中不了
            cw = cache.begin(target, resp.headers.get("Content-Type") or "")
            if cw is None and not getattr(self, "_cw_warned", False):
                # 一次请求只说一句，不然一个片子几十块能把日志刷爆
                self._cw_warned = True
                self._note("缓存写入打不开：%s" % (cache.last_error or "未知"))

        if status == 206:
            self.send_response(206)
        else:
            self.send_response(200)
        # Content-Length 用上游原值：边发的时候播放器得知道总共多长。
        # 实收短了（上游断流）就是短读 + 关连接，播放器自己会判出错；
        # 这跟早先「把长度改写成实收字节」是两回事，绝不能混
        for k in ("Content-Type", "Content-Length", "Content-Range",
                  "Accept-Ranges", "Last-Modified", "ETag"):
            v = resp.headers.get(k)
            if v:
                self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if head_only:
            return

        got = 0
        try:
            if head:
                self.wfile.write(head)
                got += len(head)
                if cw is not None:
                    cw.write(head)
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                got += len(chunk)
                if cw is not None:
                    cw.write(chunk)
        except Exception:
            # 播放器断了（seek 走了）或上游断流：半块留着没用，扔掉
            if cw is not None:
                cw.abort()
            return
        if cw is not None:
            if size >= 0 and got != size:
                cw.abort()         # 上游声称的长度没到，半块不入缓存
            else:
                cw.commit()

    def _send_bytes(self, code, ctype, body: bytes, head_only: bool):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if not head_only:
            try:
                self.wfile.write(body)
            except Exception:
                pass

    def _plain(self, code, text):
        self._send_bytes(code, "text/plain; charset=utf-8",
                         (text + "\n").encode("utf-8"), False)


# ffmpeg 的 hls demuxer 会按「URL 里最后一个 . 之后、到字符串结尾」判断分片类型，
# 不在下面这份白名单里就整条流判 Invalid data（libavformat/hls.c 的
# allowed_segment_extensions）。中转地址长成 /s?u=<编码后的原地址>，路径既没有
# 扩展名、原地址里那个 ".ts" 后面还跟着 %3Fhash=...，两头都匹配不上 ——
# 于是所有走中转的 m3u8 都被 ffmpeg 拒掉，报 Error.FormatError。
# 所以路径必须写成 /s.<ext>，而且 u= 里的 . 也得编码掉，让最后一个 . 落在路径上。
_SEG_EXTS = frozenset((
    "aac", "ac3", "eac3", "dts", "m4v", "m4a", "mp4", "m4s", "mp3",
    "ogg", "ogv", "ts", "mts", "m2ts", "vtt", "webvtt", "vob", "vp9", "m3u8",
))


def _seg_ext(url: str) -> str:
    """取上游地址的扩展名；白名单外的（.key、无扩展名、.flv 之类）一律给 ts。

    ffmpeg 只拿它过白名单，真正怎么解封装靠内容探测，给 ts 不会误导。
    """
    path = urllib.parse.urlsplit(url).path
    tail = path.rsplit("/", 1)[-1]
    ext = tail.rsplit(".", 1)[-1].lower() if "." in tail else ""
    return ext if ext in _SEG_EXTS else "ts"


def _whole_range(v: str) -> bool:
    """这个 Range 是不是「整个对象」的意思。

    Qt/ffmpeg 对 HLS 的每个分片都发 `Range: bytes=0-` —— 它的意思是「我要
    从头开始的全部内容」，不是拖进度。把这个头透传给上游，上游就会回 206，
    而 206 既不满足「完整对象」的写缓存条件、读缓存那一支也要求无 Range：
    结果是播放器下的每一块都存不下来、也永远命不中（2026-12-10 实测：
    带此头时盘上只有预读线程写的 2 块）。

    真正的分段请求（`bytes=33554432-`，跳到大文件中间）不算，照旧透传。
    """
    m = re.fullmatch(r"\s*bytes\s*=\s*0\s*-\s*", v or "", re.I)
    return m is not None


def _wrap_url(base: str, url: str) -> str:
    q = urllib.parse.quote(url, safe="").replace(".", "%2E")
    return "%s/s.%s?u=%s" % (base, _seg_ext(url), q)


def _rewrite(text: str, base: str, wrap):
    """把播放列表里所有相对/绝对 URI 换成中转地址。

    返回 (改写后的文本, 分片上游地址列表, 每片时长列表)。后两列给预读和
    「已缓存到哪」用 —— 只收独立成行的 URI（媒体播放列表里就是分片），
    不碰 #EXT-X-KEY 那种属性行。

    时长取自它**前面**那条 #EXTINF（HLS 规范：#EXTINF 描述紧随其后的那个
    分片）。缺时长的片子记 0：宁可时间条粗一点，也不能让第 800 片和
    53:22 对不上。
    """
    out = []
    segs = []
    durs = []
    pending = 0.0             # 最近一条 #EXTINF 的时长，等下一个 URI 认领
    for line in text.splitlines():
        s = line.strip()
        if not s:
            out.append(line)
            continue
        if s.startswith("#"):
            if s.upper().startswith("#EXTINF:"):
                try:
                    pending = float(s.split(":", 1)[1].split(",", 1)[0])
                except Exception:
                    pending = 0.0
                if pending < 0 or pending > 600:
                    pending = 0.0
            if 'URI="' in s:
                out.append(_URI_ATTR.sub(
                    lambda m: 'URI="%s"' % wrap(urllib.parse.urljoin(base, m.group(1))),
                    line))
            else:
                out.append(line)
        else:
            u = urllib.parse.urljoin(base, s)
            segs.append(u)
            durs.append(pending)
            pending = 0.0
            out.append(wrap(u))
    return "\n".join(out) + "\n", segs, durs


# ---------------------------------------------------------------- 播放列表缓存
# 点播的 m3u8 是静态的，但很重：这个站 1738 片、361KB，一次要 1.6~2.9 秒。
# 重开播放器、续播跳转都得重新拉一遍，用户感觉到的「怎么还要缓冲」大半是它。
# 按类型分开处理：
#   · 有 #EXTINF 且有 #EXT-X-ENDLIST → 点播，内容不会变，留两分钟
#   · 有 #EXTINF 但没有 ENDLIST     → 直播，一秒都不能留
#   · 没有 #EXTINF（主播放列表）    → 留 15 秒，够覆盖一次开窗，又不会拖住
#                                      「换清晰度」这种要刷新的时候
# 存上游**原文**，不存改写结果：改写后带 127.0.0.1:端口，而端口每个
# StreamProxy 实例都不一样，存下来下次必错。
_PL_TTL_VOD = 120.0
_PL_TTL_MASTER = 15.0
_PL_KEEP = 24
_pl_lock = threading.Lock()
_pl_cache = {}       # target -> (到期 monotonic, 原文, ctype, 重定向后的地址)


def _pl_cache_get(target: str):
    now = time.monotonic()
    with _pl_lock:
        item = _pl_cache.get(target)
        if item is None:
            return None
        exp, raw, ctype, final = item
        if now > exp:
            _pl_cache.pop(target, None)
            return None
    return raw, ctype, final


def _pl_cache_put(target: str, raw: bytes, ctype: str, final: str, ttl: float):
    if ttl <= 0 or not raw:
        return
    now = time.monotonic()
    with _pl_lock:
        if len(_pl_cache) >= _PL_KEEP:
            for k, v in list(_pl_cache.items()):
                if v[0] <= now:
                    _pl_cache.pop(k, None)
            if len(_pl_cache) >= _PL_KEEP:
                k = min(_pl_cache, key=lambda x: _pl_cache[x][0])
                _pl_cache.pop(k, None)
        _pl_cache[target] = (now + ttl, raw, ctype, final)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    # 默认 backlog 只有 5：HLS 一次并发拉 4~6 个分片（外加 AES key、init 段）
    # 很容易把这个队列打满，多出来的连接直接被拒 —— 现象就是「播两秒卡一下」
    request_queue_size = 64


class StreamProxy:
    """一条流一个实例：绑定 127.0.0.1 的随机端口，只服务这一次播放。"""

    def __init__(self):
        self._srv = None
        self._thread = None
        self._cache = None
        self._pf = None
        self.base = ""
        self.referer = ""
        self.error = ""

    # ---- 生命周期
    def start(self, url: str, referer: str = "", on_log=None,
              cache: bool = CACHE_ENABLED, prefetch: bool = True,
              ua: str = "", cookie: str = "") -> str:
        """起服务。返回 base 地址（失败返回空串，原因在 self.error）。

        ua / cookie 留空就用内置浏览器 UA、不带 Cookie。Referer 留空时退到
        源站 origin —— 站点校验 Referer 时最基本的一条。
        """
        self.stop()
        self.referer = (referer or "").strip() or _origin(url)
        self.base = ""

        def wrap(u: str) -> str:
            return _wrap_url(self.base, u)

        try:
            srv = _Server(("127.0.0.1", 0), _Handler)
        except OSError as e:
            self.error = "本地端口开不出来：%s" % e
            return ""

        cfg = {"ua": (ua or "").strip() or UA, "referer": self.referer,
               "cookie": (cookie or "").strip(),
               "wrap": wrap, "log": on_log, "live": False}
        if cache:
            self._cache = StreamCache()
            cfg["cache"] = self._cache
            if self._cache.error:
                # 盘不可用会让整条流默默失去缓存，必须说一声
                if on_log:
                    try:
                        on_log("缓存不可用：%s" % self._cache.error)
                    except Exception:
                        pass
            _drop_legacy_cache()       # 老版本放在 TEMP 的那一份，清掉
            if prefetch:
                # 「翻过去只看第一帧」的场景别预读：用户只是扫一眼，
                # 后面十几块下下来也没人看，白占带宽
                self._pf = _Prefetcher(self._cache, cfg, on_log)
                cfg["pf"] = self._pf
            # 上一次播放留下的缓存：进程内只清一次，别每个片都扫盘
            global _prune_started
            if not _prune_started:
                _prune_started = True
                threading.Thread(target=self._cache.prune, daemon=True,
                                 name="bibitu-cache-prune").start()

        srv.cfg = cfg
        self._srv = srv
        port = srv.server_address[1]
        self.base = "http://127.0.0.1:%d" % port
        self._thread = threading.Thread(target=srv.serve_forever,
                                        kwargs={"poll_interval": 0.2},
                                        daemon=True, name="bibitu-stream")
        self._thread.start()
        return self.base

    def wrap(self, url: str) -> str:
        return _wrap_url(self.base, url)

    @property
    def cache_enabled(self) -> bool:
        return self._cache is not None

    def buffered(self):
        """已缓存到第几秒（秒, 全片秒）；没有预读/直播/拿不准就 None。"""
        pf = self._pf
        if pf is None:
            return None
        try:
            return pf.buffered()
        except Exception:
            return None

    def stop(self):
        if self._pf is not None:
            try:
                self._pf.stop()
            except Exception:
                pass
            self._pf = None
        self._cache = None
        srv, self._srv = self._srv, None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        self._thread = None


_prune_started = False
