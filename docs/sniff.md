# 网页视频嗅探（m3u8 解析）方案

定稿日期：2026-12-11
状态：已定，未开工

---

## 1. 目标与边界

**目标**：给播放器加一个入口 —— 贴一个剧集页地址，程序自己打开页面、拿到 m3u8 和它需要的请求头，直接开播。

**做**：免费公开站的 m3u8 解析与播放。
**不做**：会员 / 登录 / 付费墙绕过、DRM 破解、系统级抓包与 MITM。这三条是硬边界。

---

## 2. 技术选型

### 定：CDP + 系统自带 Edge

| 项 | 结论 | 理由 |
|---|---|---|
| 浏览器 | 系统 Edge（`C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`，本机已确认存在） | Win10/11 必有，零体积增长 |
| 控制方式 | CDP（Chrome DevTools Protocol），用 `PySide6.QtWebSockets.QWebSocket` 驱动 | 已确认可用；不引第三方包 |
| 打包 | 无新增 | 无 node driver、无 chromium 下载 |

**为什么不用 Playwright**：PyInstaller 打 Playwright 要把 `playwright/driver` 的 node 可执行文件和整个 chromium 一起塞进去，是典型的打包地狱；换来的只是 API 顺手一点。CDP 协议本身很稳定，自己写 300 行可控。

**为什么不用 QtWebEngine**：UA 直白地是 `QtWebEngine/6.x`，Canvas/WebGL 指纹也很假，目标站的反爬很容易识别。真 Edge 就是真浏览器，指纹是干净的。

**为什么不 headless**：headless 恰恰是最容易被识别的形态（`navigator.webdriver`、缺插件、缺 GPU 指纹）。用 `--app=` 起一个没有地址栏的可见窗口，反爬通过率和真人一致，还顺便解决了验证码 —— 让人自己点一下就行。

### 已经现成的部分（不用重做）

`plugins/media/hls.py` 已经把最后一公里做完了：

- `StreamProxy.start(url, referer, ua, cookie)`（L1069）—— **每条流独立的中转，请求头是实例级的**，正好是 per-URL
- AES-128 分片 key 请求改写（L59 附近的 URI 属性列表）
- 子播放列表 / 分片 URI 全量改写（L15 注释）
- Range / 206 透传、分片落盘缓存、6 线程预读

所以嗅探到 `{url, referer, ua, cookie}` 之后，`StreamProxy().start(...)` 一调就能出可播地址。

---

## 3. 流程

```
用户贴剧集页地址
   │
   ├─① 起 Edge：独立 profile + CDP 端口 + --app=about:blank
   │     user-data-dir = <data>/player/browser      ← 持久化，cookie 留着
   │     端口写进 <profile>/DevToolsActivePort       ← 读这个文件，不发 HTTP 探测
   │
   ├─② 连 CDP：Network.enable / Page.enable
   │
   ├─③ 两段导航（关键）
   │     Page.navigate(源站根域) → 等 loadEventFired
   │     Page.navigate(目标剧集页)      ← 此时 Referer 是根域，session 也有了
   │
   ├─④ 监听 Network.requestWillBeSent
   │     过滤：path（去掉 ?query 后）以 .m3u8 / .m3u 结尾
   │     命中：取 request.headers 里的 Referer / User-Agent / Cookie / Origin
   │
   ├─⑤ 万一没自动播：Runtime.evaluate 点常见播放按钮，两次不成就提示人工点
   │
   └─⑥ 产出 SniffResult → StreamProxy.start() → Qt FFmpeg 播 127.0.0.1 中转地址
```

**为什么要两段导航**：直接 `goto` 目标页时 Referer 是空的。这类站（苹果CMS 系）常同时校验 Referer 和 session：得先落一次根域，带着 cookie 再进剧集页，请求链条才和真人一致。

**超时**：20 秒。其中包含等人手动点播放的时间，所以比普通请求宽松。

---

## 4. 数据结构

```python
SniffResult = {
    "url":     "https://.../index.m3u8",   # 命中地址
    "referer": "https://.../yhplay/xxx.html",
    "ua":      "Mozilla/5.0 ...",
    "cookie":  "PHPSESSID=...",
    "origin":  "https://host",
    "page":    "用户贴进来的剧集页",        # 媒体库以后要存这个，不是 m3u8
    "at":      1765...,
}
```

**站点规则记忆** `data/player/media/sites.json`：

```json
{"host": {"referer_tpl": "https://host/", "ua": "...", "ok": 3, "fail": 0}}
```

同类站第二次进来，直接复用上次成功的 referer / ua，省掉一轮试错。但 **m3u8 本身不能复用** —— 带时效签名，每次必须重新解析。

**媒体库本轮不动**。只加字段不改结构，等分类那批验收完再统一改成「存页面地址、播时解析」。

---

## 5. 改动清单

| 文件 | 位置 | 改动 |
|---|---|---|
| `core/single_instance.py` | L37 `probe.write(b"show\n")` / L64 `_read` | 支持带 payload：`play\t<json>\n`。新增 `message = Signal(str)`；`show` 仍兼容旧行为 |
| `plugins/media/sniff.py` | 新建，约 320 行 | CDP 客户端 + 嗅探流程。可单独跑：`python -m plugins.media.sniff <url>` |
| `plugins/media/player.py` | L1374 `_proxy_start` | 加 `headers: dict \| None` 参数，优先级：per-URL > settings 全局 > 内置 UA |
| `plugins/media/player.py` | L1161 `open_url` | 对话框加「从网页解析」；结果回填后走 `_proxy_start` |
| `plugins/media/settings.py` | — | 加 `sniff_visible`（默认 True）、`sniff_timeout`（默认 20000） |
| `plugins/media/lang/zh_CN.json` | — | 嗅探相关文案 |

其它：剪贴板监听（P4）放播放器进程内，`QClipboard.dataChanged`，默认关，托盘里开关。

---

## 6. 分期与验收

| 期 | 内容 | 工期 |
|---|---|---|
| P1 | 单实例带参 + `_proxy_start(headers)` | 0.5 天 |
| P2 | CDP 客户端 + 嗅探，命令行可独立验证 | 2 天 |
| P3 | 播放器接入（入口、进度、失败提示） | 1 天 |
| P4 | 剪贴板监听 + 站点规则记忆 | 1.5 天 |
| P5 | 打包 + 冒烟 | 1 天 |

合计 6 天（熟练工口径，不含现学 CDP；现学按翻倍算 12~15 天）。

**P1 独立可验收**：手工构造一次 `show` 之外的消息，确认 URL 能送进已开窗口。
**P2 独立可验收**：命令行跑三个不同建站系统的站，打印 `SniffResult`。

**验收标准**：

1. 三个不同建站系统的免费站（苹果CMS 系 / 自研 / 带 Cloudflare 的），都能出 m3u8 且**连续播 3 分钟不 403**
2. 失败必须给中文可读原因（超时 / 需人工点播放 / DRM / 网络错误），不静默失败
3. 播放器退出后，带本程序 profile 的 `msedge.exe` 进程数为 0
4. 同站第二次嗅探 < 5 秒
5. 第二次双击 exe 带 URL 参数，URL 能送进已开窗口并开播

---

## 7. 风险

| 风险 | 应对 |
|---|---|
| 站点用 Widevine DRM | 抓到 m3u8 也是黑屏。**明确提示"该站受 DRM 保护，不支持"，不硬扛** |
| AES-128 加密分片 | hls.py 已支持 key 转发，但**必须先拿一个有效样本跑通**再往下做 |
| Edge 被卸载（极少） | 兜底找 Chrome；都没有则提示用户 |
| 自动点播放失效（站改版） | 可见窗口人工点兜底，不追求全自动 |
| 站点反爬识别出自动化 | `--app=` + 独立 profile + 真 UA；仍失败就降级为"用户在自己浏览器里点开，程序只做监听" |

---

## 8. 不在本方案内

- 系统级抓包、根证书、MITM
- DRM 解密
- 会员 / 登录 / 付费墙
- 批量下载整部剧（先解决"能播"，下载是另一个议题）
