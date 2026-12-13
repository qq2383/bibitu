# -*- coding: utf-8 -*-
"""播放器窗口 —— 一份代码，两个 app 用。

调用方两种：

    · 截图工具（capture）：图库双击视频 → `on_frame` 传进来，Ctrl+E 把当前帧
      变成 PNG 存进存档目录并开标注窗，也就是「取帧」那条链路
    · 播放器 app（本插件自带）：`on_frame=None` → 取帧按钮直接不出现，
      Ctrl+E 也按不动。媒体播放器上挂个「打开标注窗」是错的

为什么单独一扇窗而不是塞进看图窗：视频要的是播放器骨架（进度条、播放态、
音量、全屏），看图窗那套标注工具一个都用不上。

交互（沿用旧播放器的约定，用户已经形成肌肉记忆）：

    Space / 点画面        播放、暂停
    ← →                  后退、前进 5 秒
    [ ]                   倍速 减 / 加一档
    Home                 回到开头（同时清掉「上次看到哪」）
    Ctrl+E               取这一帧（只有接了 on_frame 的窗口才有）
    Ctrl+O               打开文件
    ↑ ↓                  音量 ±5
    M                    静音
    F / 双击画面          全屏、退出全屏。全屏只留画面：左侧列表收起，控制条
                          留在布局里，鼠标停 2.2 秒自动收（画面顺势涨满），
                          一动就回来；暂停时不收。控制条不做浮层 ——
                          QVideoWidget 是原生窗口，浮层会被视频吃掉
    Esc                  退出全屏；不在全屏就关窗
    ‹ › / PgUp PgDn      上一个 / 下一个视频
    L                     收起 / 展开左侧列表（只有播放器 app 有列表）
    Delete               从列表里去掉选中项（不删文件）
    ◀| |▶ 底栏按钮        逐帧挪一格

进度会记：关窗、切集、播放中每 15 秒各落一次盘（playpos.py），下次打开
同一个文件接着放；已经看到末尾的（剩不到 25 秒）当成看完，下次从头。

播放列表（list_panel=True 时才有）：左侧上面「最近播放」（最近打开过的十来条，
跨启动留着），下面是**按分类分组的媒体库**（动作 / 爱情 / 未分类…）。每个条目
三样东西：名称（可以起得比文件名好认）、地址（本地路径或 m3u8 链接）、分类；
右键「编辑名称 / 地址 / 分类」就能改，右键组头可以建分类、改分类名、删分类。
paths 的顺序（= 面板从上到下）就是播放顺序，分类只是把相邻的归到一起。
条目可拖到别的分类 / 插到某条前面，外部文件也能直接拖到分类上；一律追加，
不整批替换。双击即播，播完按播放模式接下一集。
列表存在 plist.json（名字和分类一起存），关掉重开还在，停在同一集。

只播本地文件**和 http(s)/rtsp 链接**：m3u8（HLS）交给 Qt 自带的 FFmpeg
后端拉，本地的切片目录和 http VOD 都验过。网络上的 .m3u8 默认先起一个
127.0.0.1 的中转（hls.py）—— 不为防盗链，而是为了它附带的**落盘缓存 +
6 线程预读**：Qt 自己取 HLS 是一块接一块的单连接，站点按连接限速时吃不满
带宽，拖回去看过的地方还要重下一遍。走中转以后进度条上会多一条灰带，
就是「已经缓存到哪儿」。直连失败（403 之类）也走同一个中转兜底。
"""

from __future__ import annotations

import os

from PySide6.QtCore import (QElapsedTimer, QEvent, QPoint, QRect, QSize, Qt,
                            QTimer, QUrl)
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPalette, QTextOption
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSlider, QVBoxLayout, QWidget,
)

from core import theme as th
from core.config import CFG
from core.i18n import T
from core.mediafile import display_name, fmt_time, is_hls, is_url, is_video
from core.paths import log

from . import icons
from . import playpos
from . import plist
from . import recent
from . import settings as S
from .playlist import PANEL_W, PlaylistPanel, sort_paths
from .seekbar import SeekBar

STEP_MS = 5000          # ← → 一次跳几秒
VOL_STEP = 5
DEFAULT_VOL = 60
FALLBACK_FRAME_MS = 33  # 帧率读不到时按 30fps 估，只影响逐帧步长
SAY_MS = 2600           # 画面提示条挂多久
SAVE_POS_MS = playpos.SAVE_EVERY_MS   # 播放中多久落一次进度
RESUME_TRIES = 8        # 续播最多重发几次 seek（每次间隔 150ms ≈ 追 1.2 秒）
RESUME_RETRY_MS = 150
MIN_W = 660             # 控制条能塞下的最小宽度（再加列表宽度）
BUF_TICK_MS = 1200      # 多久问一次中转「缓到第几秒了」。每次要 stat 上百个
                        # 分片文件，比 0.5 秒省；灰带本来也是慢慢长的
FS_IDLE_MS = 2200       # 全屏里鼠标停多久把控制条收起来
FS_WATCH_MS = 200       # 全屏里多久看一眼光标动没动（不靠鼠标事件，见 _fs_watch_tick）
BAR_H = 56              # 控制条高度；全屏浮层也按这个高贴在屏幕底边
PROXY_RETIRE_MS = 600   # 换片后旧中转再活多久才真关（让后端先放开那条 socket）

# 播放模式：顺序（播完这集接下一集，到末尾停）/ 列表循环 / 单集循环
MODES = ("order", "all", "one")
MODE_TEXT = {"order": "Order", "all": "Loop", "one": "One"}
MODE_TIP = {
    "order": "Play mode: next in list, stop at the end",
    "all": "Play mode: loop the whole list",
    "one": "Play mode: repeat this one",
}

# 倍速档位。0.5 起：再慢就听不清人声；3x 封顶：再快 Qt 后端就开始丢帧
RATES = (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 3.0)

VIDEO_FILTER = ("Videos (*.mp4 *.mkv *.mov *.webm *.avi *.flv *.m4v *.ts "
                "*.m2ts *.wmv *.mpg *.mpeg *.m3u8 *.m3u);;All files (*.*)")


def _playable(p) -> bool:
    """能进列表的东西：本地存在的文件，或者一个 http(s)/rtsp 链接。"""
    try:
        return is_url(p) or os.path.isfile(p)
    except OSError:
        return False


def _canon(p) -> str:
    """本地路径归一到绝对路径；URL 原样（abspath 会把 URL 拆乱）。"""
    if is_url(p):
        return str(p)
    try:
        return os.path.abspath(p)
    except Exception:
        return str(p)


def collect_videos(paths) -> list[str]:
    """把文件/文件夹混着的一堆路径摊平成可播文件清单（递归取文件夹）。

    URL 原样收下（没有「存不存在」可查，拉不动由播放器报错）。
    排序交给调用方：单窗播放按给进来的顺序翻，播放列表那边要自然排序。
    """
    out: list[str] = []
    for p in paths:
        try:
            if is_url(p):
                out.append(str(p))
            elif os.path.isdir(p):
                for root, _dirs, files in os.walk(p):
                    for f in files:
                        q = os.path.join(root, f)
                        if is_video(q):
                            out.append(os.path.abspath(q))
            elif os.path.isfile(p) and is_video(p):
                out.append(os.path.abspath(p))
        except OSError:
            continue
    return out


class _UrlDialog(QDialog):
    """贴 m3u8 / 直链用的宽输入框。

    QInputDialog.getText 只有一行、宽度写死，长链接粘进去全是省略号，
    改一个字符得横向拖半天。这里换成可拉伸的多行框 + 任意位置折行，
    窗口本身也能拖大；内容仍按单条地址处理。
    """

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(T("Open URL"))
        self.setMinimumWidth(560)
        self.resize(660, 200)

        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(10)
        v.addWidget(QLabel(T("Video or m3u8 address:"), self))

        self.edit = QPlainTextEdit(self)
        self.edit.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.edit.setWordWrapMode(QTextOption.WrapAnywhere)
        self.edit.setPlainText(text)
        v.addWidget(self.edit, 1)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.edit.setFocus()

    def value(self) -> str:
        """折进来的换行/空白不是地址的一部分。"""
        return "".join(self.edit.toPlainText().split())


class _FloatingBar(QWidget):
    """全屏控制条的宿主：一个贴屏幕底边的原生工具窗。

    QVideoWidget 在 Windows 上是原生窗口，普通 QWidget 浮层会被它盖住
    （raise_() 也没用）。所以全屏时把控制条摘出来塞进这个原生顶层窗口，
    靠 WindowStaysOnTopHint 压在视频上面；退出全屏再挂回主布局。
    """

    def __init__(self, owner: "PlayerWindow") -> None:
        super().__init__(
            None,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus,
        )
        self._owner = owner
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)

    def focusInEvent(self, e) -> None:
        # 哪怕系统硬把焦点塞过来，也立刻还给播放器：空格 / 方向键要走主窗
        self._owner.activateWindow()
        self._owner.setFocus()
        super().focusInEvent(e)


class PlayerWindow(QWidget):
    """一扇窗播一段（同目录的视频一起进来，用 ‹ › 翻）。"""

    def __init__(self, paths=None, api=None, index: int = 0,
                 on_frame=None, list_panel: bool = False, parent=None) -> None:
        super().__init__(parent, Qt.Window)
        self.api = api
        # on_frame(img, title) -> 存好的绝对路径 / None。None 表示这个窗口
        # 不接取帧业务（播放器 app），按钮和快捷键一起关掉
        self.on_frame = on_frame
        self.quit_on_close = False      # 播放器 app 关窗即退；截图工具里不退出
        # list_panel：这个窗口带不带左侧列表。只有播放器 app 带 ——
        # 截图工具是从图库点进来的，列表由图库负责，再套一层是重复
        self.list_panel = list_panel
        self.panel = None
        self.bar = None           # 控制条；全屏时摘出布局，塞进原生浮层窗
        self.stage = None         # 画面 + 控制条那列布局，摘/挂控制条用
        self._fs_host = None      # 全屏浮层宿主，首次进全屏时才建
        self._fs_panel = False    # 全屏里列表的独立状态（默认收起，不写盘）
        self._mode = "order"
        self._restored = False    # 列表是从上次的 plist.json 恢复的（不自动播）
        # 排序要和 set_paths 一致：调用方给的下标是「它那排里的第几个」，
        # 排完顺序变了就得按路径重新找回同一个文件
        _want = ""
        try:
            _want = str((paths or [])[index])
        except Exception:
            _want = ""
        if not is_url(_want):
            try:
                _want = os.path.abspath(_want)
            except Exception:
                _want = ""
        # 本地路径统一成绝对路径（顺带把 `\` 和 `/` 混用的写法归一）：
        # 列表成员判断全是字符串相等，两种写法混着来就会出现「点了一下
        # 明明在列表里的片子，却被当成新文件、按目录重铺了一遍列表」
        self.paths = [_canon(p) for p in (paths or []) if _playable(p)]
        if self.list_panel:
            self.paths = sort_paths(self.paths)
            self.idx = self.paths.index(_want) if _want in self.paths else 0
        else:
            self.idx = max(0, min(index, len(self.paths) - 1)) if self.paths else 0
        self._seeking = False       # 拖进度条时别让 positionChanged 抢方向盘
        self._ended = False         # 播完了：按钮换成「重播」
        # 取帧：QVideoWidget 的 sink 在 macOS 上播完/暂停后会清掉 videoFrame()
        # （实测播完 videoFrame().isValid()==False），所以出帧时自己缓存一份
        # QImage，取帧时优先用它。节流到 100ms 一次，播放时开销可忽略。
        self._frame_cache = None    # 最近一帧的独立 QImage
        self._frame_cache_ms = 0    # 上次缓存的时间戳（QElapsedTimer 的 msecsSinceStart）
        self._frame_clock = QElapsedTimer()
        self._frame_clock.start()
        self._fresh = False         # 当前这帧是不是本片的（切集后先置 False）
        self._hinted = False        # 本片是否已经提示过「Ctrl+E 取帧」
        self._frame_rate = 0.0      # 元数据里的帧率，读不到就 0（按 30fps 估）
        self._frame_ms = FALLBACK_FRAME_MS
        # 续播：duration 还没出来时 setPosition 会被后端丢掉（那时它还不知道
        # 片长），先记着目标，等 durationChanged 再落地
        self._resume_plan = 0
        self._resume_try = 0        # 正在追的目标；落地后清 0
        self._resume_left = 0       # 还能追几次，别无限重发
        # 防盗链 / 缓存中转：网络 m3u8 默认先起一个 127.0.0.1 的小代理
        self._proxy = None
        self._proxy_tried = False   # 这个源已经试过中转了，别再试第二回
        self._cache_on = False      # 当前这条流是走中转的（进度条才画灰带）
        # 已经摘下来、还在等延迟关闭的中转（换片后要让后端先松开 socket）
        self._retiring: list = []
        # 最近播放：面板最上面那一组。数据在 recent.py，这里只留一份镜像
        # 给面板用（重建列表时不用再读盘）
        self._recent: list[dict] = []
        # 媒体库的元数据：条目名（显示用）、所属分类、分类顺序。
        # paths 仍是唯一事实来源（播放顺序 = 面板从上到下），这三份只是
        # 挂在路径旁边的标签 —— 播放那套逻辑一行都不用碰
        self._names: dict[str, str] = {}
        self._cats: dict[str, str] = {}
        self._cat_order: list[str] = []
        cfg = S.load()
        try:
            self._rate = float(cfg.get("player_rate") or 1.0)
        except Exception:
            self._rate = 1.0
        if self._rate not in RATES:
            self._rate = 1.0
        try:
            self._volume = int(cfg.get("player_volume"))
        except Exception:
            self._volume = DEFAULT_VOL
        if not (0 <= self._volume <= 100):
            self._volume = DEFAULT_VOL
        # 静音前的音量：静音时滑条归零，取消静音回到这里。程序化归零不写盘，
        # self._volume 始终是「用户真正设定的音量」，下次启动不会被静音带成 0。
        self._pre_mute_volume = self._volume if self._volume > 0 else DEFAULT_VOL
        # 侧栏每次启动都展开。以前会把收起状态写盘，结果下次打开「列表没了」，
        # 还得找按钮——底部那个按钮本来就是临时切一下用的，不该跨进程记住。
        self._panel_open = True
        # 上次的列表：只有播放器 app 自己开的那扇窗才恢复。从图库点进来的
        # 窗口列表由调用方给，恢复一份「上次的」会把这次要看的片子顶掉
        if self.list_panel and not self.paths:
            last = plist.load()
            if last["items"]:
                # plist 里条目是 {n, u, c}：地址进 paths，名字和分类拆到
                # 旁边两张表。paths 保持字符串数组，播放逻辑照旧
                self.paths = [e["u"] for e in last["items"]]
                self._names = {e["u"]: e["n"] for e in last["items"] if e["n"]}
                self._cats = {e["u"]: e["c"] for e in last["items"] if e["c"]}
                self._cat_order = list(last["cats"])
                self.idx = last["idx"]
                self._mode = last["mode"]
                self._restored = True
            elif last["cats"]:
                # 库空着但也得把分类架子摆回来（建好分类还没放东西）
                self._cat_order = list(last["cats"])
                self._mode = last["mode"]

        self.setObjectName("main")
        # 660 是控制条的下限：比 600 多出的 60 给了倍速按钮，
        # 再窄下去进度条会被挤到几十像素，拖不准。列表展开时再加一个列表宽
        self.setMinimumSize(MIN_W, 380)
        self.setWindowTitle(T(CFG.title))
        # 默认的 QWidget 不接键盘（NoFocus），空格 / 方向键全按不动
        self.setFocusPolicy(Qt.StrongFocus)
        # 窗口底色给黑：视频是叠加层，抓图 / 首帧没到时露出来的是窗口背景，
        # 主题的浅灰一片白，开窗瞬间像闪了一下。改调色板而不是窗口级
        # setStyleSheet —— 后者会把壳的全局样式顶掉，按钮全变系统灰
        _pal = self.palette()
        _pal.setColor(QPalette.Window, QColor("#000000"))
        self.setPalette(_pal)
        self.setAutoFillBackground(True)
        # 拖入文件 / 文件夹（播放器 app 的主入口就是这个）
        self.setAcceptDrops(True)
        # 鼠标 tracking 一起打开：窗口自己那点背景区（全屏时基本被视频盖住）
        # 也能收到 MouseMove，事件这条路能走就走，走不通还有 QCursor 兜底
        self.setMouseTracking(True)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(self._volume / 100.0)
        # 倍速在 setSource 前后设都行，但必须每片都设：换 source 后
        # playbackRate 会被后端重置回 1.0（Qt 6 的行为）
        self.player.setPlaybackRate(self._rate)

        self.video = QVideoWidget(self)
        self.video.setFocusPolicy(Qt.NoFocus)   # 键盘全给窗口，空格才按得动
        # 全屏要「鼠标一动就把控制条喊回来」，没有按下时的 MouseMove 也得收到
        self.video.setMouseTracking(True)
        self.video.installEventFilter(self)
        # 没出画面之前（刚打开、切集、解码失败）窗口底色是主题的浅色，
        # 一帧都没进来时整片白得刺眼。视频区固定黑底，和播放器一致
        self.video.setStyleSheet("background:#000000;")
        self.video.setAspectRatioMode(Qt.KeepAspectRatio)
        self.player.setVideoOutput(self.video)

        # 接帧：QVideoWidget 内部那个 sink 是现成的，借来听一耳朵就行，
        # 不用自己 setVideoSink（那样会顶掉 widget 的显示通路）
        self._sink = None
        try:
            self._sink = self.video.videoSink()
            self._sink.videoFrameChanged.connect(self._on_frame)
        except Exception:
            self._sink = None       # 老 Qt 没有 videoSink()：取帧会提示没画面

        # 空窗提示：播放器 app 启动时手上没有文件，得告诉人能干什么。
        # 它和提示条一样是浮层，摆在视频区正中
        self._empty = QLabel(self)
        self._empty.setObjectName("vempty")
        self._empty.setAlignment(Qt.AlignCenter)
        self._empty.setWordWrap(True)
        self._empty.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._empty.setStyleSheet(
            "QLabel#vempty{color:#8A8A9A;font-size:13px;"
            "font-family:'Microsoft YaHei';background:transparent;}"
        )
        self._empty.hide()

        # 画面上的提示条：取帧「存哪了」「第几帧」得当场说一声，
        # 控制条上没地方塞长句子。做成浮动 QLabel 叠在画面下沿
        self._toast = QLabel(self)
        self._toast.setObjectName("vtoast")
        self._toast.setAlignment(Qt.AlignCenter)
        self._toast.setWordWrap(True)
        self._toast.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._toast.setStyleSheet(self._toast_style())
        self._toast.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._toast.hide)

        # 进度落盘：只在播放中跑，暂停时 position 不动，写了也是同一个值
        self._pos_timer = QTimer(self)
        self._pos_timer.setInterval(SAVE_POS_MS)
        self._pos_timer.timeout.connect(self._save_pos)

        # 续播的追击定时器。必须是 self 的子对象：singleShot(ms, self.method)
        # 在窗口销毁后还会触发一次，对象已析构就崩
        self._rtimer = QTimer(self)
        self._rtimer.setSingleShot(True)
        self._rtimer.timeout.connect(self._resume_tick)

        # 缓存灰带：只在走中转时跑，问中转「连续缓到第几秒了」。本地文件
        # 不需要（磁盘就是缓存），直连也没有这个概念
        self._buf_timer = QTimer(self)
        self._buf_timer.setInterval(BUF_TICK_MS)
        self._buf_timer.timeout.connect(self._tick_buf)

        # 全屏自动收条：鼠标停 FS_IDLE_MS 不动，把整个浮层窗藏掉，
        # 一动鼠标立刻回来。浮层不占布局，收放不会让画面跟着变高变矮
        self._fs_bar_timer = QTimer(self)
        self._fs_bar_timer.setSingleShot(True)
        self._fs_bar_timer.setInterval(FS_IDLE_MS)
        self._fs_bar_timer.timeout.connect(self._fs_idle)

        # 光标的看门定时器：全屏里只靠鼠标事件叫不回来 —— QWidget 只有在
        # 开了 mouse tracking 或按着键时才把 MouseMove 交给 mouseMoveEvent，
        # 事件还可能被视频那块（不同后端渲染方式不一样）吃掉。直接盯
        # QCursor.pos() 最实在：只要坐标变了就把条喊出来，跟事件无关
        self._fs_pos = QCursor.pos()
        self._fs_watch = QTimer(self)
        self._fs_watch.setInterval(FS_WATCH_MS)
        self._fs_watch.timeout.connect(self._fs_watch_tick)

        # 单击画面 = 播放/暂停，双击 = 全屏。两者会连着来（双击也发单击），
        # 所以单击压在 220ms 的定时器里：这段时间内来了第二击就只当双击
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(220)
        self._click_timer.timeout.connect(self.toggle)

        # 布局：左边列表（可选）+ 右边「画面 / 控制条」。
        # 右边这列故意不套一层 QWidget：套了以后 video 的父对象就不是窗口，
        # 提示条（窗口的子控件）按 video.geometry() 定位会整体偏一个列表宽
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        if self.list_panel:
            self.panel = PlaylistPanel(self._pal(), self)
            self.panel.setVisible(self._panel_open)
            self.panel.activated.connect(self._play_path)
            self.panel.add_requested.connect(self.open_files)
            self.panel.url_requested.connect(self.open_url)
            self.panel.remove_requested.connect(self._remove_paths)
            self.panel.recent_remove_requested.connect(self._drop_recent)
            self.panel.clear_requested.connect(self._clear_list)
            self.panel.recent_clear_requested.connect(self._clear_recent)
            # 媒体库：改名 / 改地址 / 改分类、建分类、改分类名、删分类
            self.panel.meta_edited.connect(self._meta_edited)
            self.panel.cat_new_requested.connect(self._cat_new)
            self.panel.cat_rename_requested.connect(self._cat_rename)
            self.panel.cat_delete_requested.connect(self._cat_delete)
            self.panel.dropped_cat.connect(self._drop_to_cat)
            self.panel.files_dropped.connect(self._files_to_cat)
            root.addWidget(self.panel)
        stage = QVBoxLayout()
        stage.setContentsMargins(0, 0, 0, 0)
        stage.setSpacing(0)
        stage.addWidget(self.video, 1)
        self.stage = stage
        # 控制条由 _build_bar() 造好；全屏时从这段布局摘出去塞进浮层窗，
        # 退出全屏再挂回来（顺序记在 self.stage 里）
        self.bar = self._build_bar()
        stage.addWidget(self.bar)
        root.addLayout(stage, 1)

        self.player.positionChanged.connect(self._on_pos)
        self.player.durationChanged.connect(self._on_dur)
        self.player.playbackStateChanged.connect(lambda *_: self._sync_play())
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.metaDataChanged.connect(self._read_rate)
        self.player.errorOccurred.connect(self._on_error)

        self._restore_geometry()
        self._centered_once = False     # 居中只在第一次显示时做一次

        if self.panel is not None:
            # 最近播放只在播放器 app 里用得上；图库点进来的窗口列表由
            # capture 给，左边也没有面板
            self._recent = recent.load()
            self._sync_panel()
        self._apply_min_width()
        self._sync_panel_visuals()   # 控制条「列表」按钮的按下态跟初始配置对齐

        # 主题/语言跟着壳走。用 api 的回调而不是自己 import core 全局 ——
        # 切主题是壳统一发令（写盘 + 换 QSS + 通知所有插件），这里只管重绘自己。
        if api is not None:
            api.on_theme_changed(lambda *_: self._restyle())
            api.on_language_changed(lambda *_: self._retranslate())

        if self.paths:
            cur = self.paths[self.idx] if self.idx < len(self.paths) else ""
            if self._restored and is_url(cur):
                # 网络流不在启动那一刻预开：会白占一路连接、白拉前几块，
                # 还容易撞出「Error reading HTTP response」。列表、高亮、
                # 续播点都留住，按空格 / 双击再真去拉（见 _show_resume_item）
                self._show_resume_item(cur)
            else:
                # 本地片恢复出来也不自动出声（可能只是打开看一眼），画面停在
                # 续播点；调用方指定要播的片子才自动播。不再弹「上次停在这里」
                # 那句提示 —— 列表高亮 + 画面本身已经说清楚了
                self._load(self.idx, autoplay=not self._restored)
        else:
            self._show_empty()

    # ------------------------------------------------------------ 控制条
    def _build_bar(self) -> QWidget:
        bar = QWidget(self)
        bar.setObjectName("vbar")
        bar.setFixedHeight(BAR_H)
        h = QHBoxLayout(bar)
        h.setContentsMargins(10, 0, 10, 0)
        h.setSpacing(8)

        # 侧栏开关放控制条最左端：它管的是左侧栏，左下角对着左上角，位置对应更顺。
        # 带字 + 按下态，一眼看出列表开没开。之前在左边缘留常驻窄边太丑，已撤掉。
        self.btn_list = None
        if self.list_panel:
            p = self._pal()
            self.btn_list = QPushButton(T("List"), bar)
            self.btn_list.setObjectName("vlist")
            self.btn_list.setFixedSize(46, 34)
            self.btn_list.setIcon(icons.list_icon())
            self.btn_list.setIconSize(QSize(16, 16))
            self.btn_list.setCheckable(True)
            self.btn_list.setFocusPolicy(Qt.NoFocus)
            self.btn_list.setCursor(Qt.PointingHandCursor)
            self.btn_list.setStyleSheet(
                "QPushButton{background:transparent;border:none;"
                f"color:{p.text};font-size:12px;font-family:'Microsoft YaHei';}}"
                f"QPushButton:checked{{background:{p.hover};"
                f"color:{p.accent};border-radius:4px;}}"
                f"QPushButton:hover{{color:{p.accent};}}"
            )
            self.btn_list.clicked.connect(lambda *_: self._toggle_panel())
            h.addWidget(self.btn_list)

        self.btn_prev = self._btn(icons.chevron_icon(self._icol(), True), T("Previous video"))
        self.btn_prev.clicked.connect(lambda *_: self._step(-1))
        h.addWidget(self.btn_prev)

        # 逐帧贴在播放键两侧：取帧常常要先「退一帧 / 进一帧」把画面停准，
        # 光靠 ← → 的 5 秒粒度对不上
        self.btn_back = self._btn(
            icons.frame_step_icon("#E6E6F0", back=True), T("Back one frame")
        )
        self.btn_back.clicked.connect(lambda *_: self.step_frame(-1))
        h.addWidget(self.btn_back)

        self.btn_play = self._btn(icons.play_icon(), T("Play / Pause (Space)"), 40)
        self.btn_play.clicked.connect(self.toggle)
        h.addWidget(self.btn_play)

        self.btn_fwd = self._btn(icons.frame_step_icon(), T("Forward one frame"))
        self.btn_fwd.clicked.connect(lambda *_: self.step_frame(1))
        h.addWidget(self.btn_fwd)

        self.btn_next = self._btn(icons.chevron_icon(self._icol(), False), T("Next video"))
        self.btn_next.clicked.connect(lambda *_: self._step(1))
        h.addWidget(self.btn_next)

        # 进度条自绘（seekbar.py）：底槽 / 已缓存灰带 / 已播 三段叠在一起，
        # QSS 只能给两段，画不出「缓到哪儿」。鼠标映射也在那边一起管了
        self.slider = SeekBar(bar)
        self.slider.setObjectName("vseek")
        self.slider.setRange(0, 0)
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.slider.sliderPressed.connect(self._seek_start)
        self.slider.sliderMoved.connect(self._seek_drag)
        self.slider.sliderReleased.connect(self._seek_done)
        h.addWidget(self.slider, 1)

        self.lb_time = QLabel("0:00 / 0:00", bar)
        self.lb_time.setObjectName("vtime")
        self.lb_time.setFocusPolicy(Qt.NoFocus)
        h.addWidget(self.lb_time)

        # 倍速：用文字按钮不用图标 —— 「1.5×」比任何图标都直白，而且
        # 一眼能看出当前档位，不用点开才知道
        self.btn_rate = QPushButton(f"{self._rate:g}×", bar)
        self.btn_rate.setObjectName("vrate")
        self.btn_rate.setFixedSize(46, 34)
        self.btn_rate.setFocusPolicy(Qt.NoFocus)
        self.btn_rate.setCursor(Qt.PointingHandCursor)
        self.btn_rate.setToolTip(T("Playback speed ([ / ])"))
        # 颜色必须写进 inline 样式：控件自己的样式表优先级高于 _paint_bar 里
        # 的 #vbar QPushButton#vrate，不写就退回系统灰，深色底上糊成一团
        self.btn_rate.setStyleSheet(
            "QPushButton{background:transparent;border:none;"
            f"color:{self._pal().text};"
            "font-size:12px;font-family:'Microsoft YaHei';}"
            f"QPushButton:hover{{color:{self._pal().accent};}}"
        )
        self.btn_rate.clicked.connect(lambda *_: self._rate_menu())
        h.addWidget(self.btn_rate)

        # 取帧放在时间右一边：看完画面、停准了再点，顺手。
        # 没接 on_frame 的窗口（播放器 app）直接不建这个按钮 —— 灰着的按钮
        # 比没有更让人困惑
        self.btn_grab = None
        if self.on_frame is not None:
            self.btn_grab = self._btn(icons.grab_icon(), T("Grab frame  Ctrl+E"))
            self.btn_grab.clicked.connect(self.take_frame)
            h.addWidget(self.btn_grab)

        # 喇叭和音量条打成一组、间距压到 2px（其余按钮仍是 8px）——
        # 这俩是一件事的两半，挨紧了才看得出是「音量」，分开摆像两个控件
        vol_box = QHBoxLayout()
        vol_box.setContentsMargins(0, 0, 0, 0)
        vol_box.setSpacing(2)
        self.btn_vol = self._btn(icons.volume_icon(self._icol()), T("Mute (M)"))
        self.btn_vol.clicked.connect(self.toggle_mute)
        vol_box.addWidget(self.btn_vol)

        self.vol = QSlider(Qt.Horizontal, bar)
        self.vol.setObjectName("vvol")
        self.vol.setFixedWidth(64)
        self.vol.setRange(0, 100)
        self.vol.setValue(self._volume)
        self.vol.setFocusPolicy(Qt.NoFocus)
        self.vol.valueChanged.connect(self._set_volume)
        vol_box.addWidget(self.vol)
        h.addLayout(vol_box)

        self.btn_fs = self._btn(icons.fullscreen_icon(), T("Full screen (F)"))
        self.btn_fs.clicked.connect(self.toggle_full)
        h.addWidget(self.btn_fs)

        # 播放模式 / 列表开关只有带列表的窗口才有（播放器 app）。
        # 模式用文字按钮，理由同倍速：「顺序 / 循环 / 单集」三个词比任何
        # 循环图标都好认，不用点开也知道当前是什么
        self.btn_mode = None
        if self.list_panel:
            self.btn_mode = QPushButton("", bar)
            self.btn_mode.setObjectName("vmode")
            self.btn_mode.setFixedSize(46, 34)
            self.btn_mode.setFocusPolicy(Qt.NoFocus)
            self.btn_mode.setCursor(Qt.PointingHandCursor)
            self.btn_mode.setStyleSheet(
                "QPushButton{background:transparent;border:none;"
                f"color:{self._pal().text};"
                "font-size:12px;font-family:'Microsoft YaHei';}"
                f"QPushButton:hover{{color:{self._pal().accent};}}"
            )
            self.btn_mode.clicked.connect(lambda *_: self._cycle_mode())
            h.addWidget(self.btn_mode)
            self._sync_mode()

        # 外观（主题 / 语言）：播放器 app 没壳主窗、没托盘，齿轮菜单够不着，
        # 所以在控制条自己放一个。截图工具里那扇播放窗也带，切主题同步重绘。
        from core.icons import gear_icon

        self.btn_look = self._btn(gear_icon(self._icol(), 18), T("Appearance"))
        self.btn_look.clicked.connect(lambda *_: self._appearance_menu())
        h.addWidget(self.btn_look)

        self._paint_bar(bar)
        QTimer.singleShot(0, self._fit_bar)
        return bar

    def _paint_bar(self, bar: QWidget, floating: bool = False) -> None:
        """控制条现取主题色。只给这一块设样式 —— 窗口级 setStyleSheet 会把
        壳的全局样式顶掉，顶栏/按钮全变系统灰（看图窗踩过这个坑）。

        floating=True（全屏浮层）：底色取主题面板色但压到 72% 不透明度，
        让底下画面透出来一点；去掉上边框，视觉上就是压在画面上的一条。

        进度条不在 QSS 里 —— 它是自绘的（seekbar.SeekBar），颜色从
        set_colors() 灌进去。这里留一条 QSlider#vseek 的 QSS 反而会干扰
        自绘控件的 sizeHint，所以整段不写。
        """
        p = self._pal()
        if floating:
            c = QColor(p.panel)
            bg = f"rgba({c.red()},{c.green()},{c.blue()},184)"
            edge = "none"
        else:
            bg = p.panel
            edge = f"1px solid {p.line}"
        bar.setStyleSheet(
            f"#vbar{{background:{bg};border-top:{edge};}}"
            f"#vbar QLabel#vtime{{color:{p.muted};font-size:12px;"
            "font-family:'Microsoft YaHei';min-width:82px;}"
            f"QSlider#vvol::groove:horizontal{{height:3px;background:{p.line};"
            "border-radius:2px;}"
            f"QSlider#vvol::sub-page:horizontal{{background:{p.muted};"
            "border-radius:2px;}"
            f"QSlider#vvol::handle:horizontal{{width:10px;height:10px;"
            f"margin:-4px 0;border-radius:5px;background:{p.text};}}"
        )
        # 三段底色都从 panel 往 text 派生（theme.mix）：底槽 22%、已缓存 45%。
        # 不能直接拿 p.line / p.scroll 当槽和灰带 —— 深色主题下 p.line 放在
        # p.panel 上只差 3% 亮度、p.scroll 只差 9%，4px 高的条子肉眼等于没画
        # （用户报「缓存进度看不到」就是这么来的）。按比例混，四套主题都有层次
        self.slider.set_colors(
            p.accent,
            th.mix(p.panel, p.text, 0.22),
            th.mix(p.panel, p.text, 0.45),
            p.text,
        )

    def _btn(self, icon, tip: str = "", size: int = 34) -> QPushButton:
        b = QPushButton(self)
        b.setObjectName("iconbtn")
        b.setFixedSize(size, size)
        b.setIcon(icon)
        b.setIconSize(QSize(18, 18) if size <= 34 else QSize(22, 22))
        b.setFocusPolicy(Qt.NoFocus)
        b.setCursor(Qt.PointingHandCursor)
        b.setStyleSheet("QPushButton{background:transparent;border:none;}")
        if tip:
            b.setToolTip(tip)
        return b

    def _pal(self):
        try:
            return self.api.palette
        except Exception:
            from core import theme as th

            return th.get("dark")

    def _icol(self) -> str:
        return self._pal().icon

    # ------------------------------------------------------------ 播放控制
    def set_paths(self, paths, index: int = 0) -> None:
        """整批换片。list_panel 的窗口顺手自然排序 —— 拖一个剧集文件夹进来，
        `第10集` 不该跑到 `第2集` 前面；排完再按分类归拢（分类顺序优先，
        同分类内保持自然顺序，未分类垫底）。"""
        want = ""
        try:
            want = str(paths[index])
        except Exception:
            want = ""
        if not is_url(want):
            try:
                want = os.path.abspath(want)
            except Exception:
                want = ""
        good = [p for p in paths if _playable(p)]
        if self.list_panel:
            good = self._cat_sorted(sort_paths(good))
            i = good.index(want) if want in good else 0
        else:
            i = max(0, min(index, len(good) - 1)) if good else 0
        # 换 paths 之前先把上一段的进度记下来：换完再记，file/时长/位置
        # 三者对不上，会把旧片的位置写到新片头上
        self._save_pos()
        self.paths = good
        self.idx = i
        self._restored = False
        # 已经不在这批里的条目，名字 / 分类跟着扔：留着只会在下次撞名
        alive = set(good)
        self._names = {p: n for p, n in self._names.items() if p in alive}
        self._cats = {p: c for p, c in self._cats.items() if p in alive}
        self._sync_panel()
        self._save_list()
        self._load(i, autoplay=True, save_prev=False)

    # ---- 媒体库：名字 / 地址 / 分类
    def _cat_sorted(self, paths) -> list[str]:
        """按分类摆：分类照 _cat_order 的顺序，同分类内保持传进来的相对顺序，
        未分类垫底。sorted 是稳定排序，所以组内顺序不会被搅。"""
        if not self._cats:
            return list(paths)
        order = self._cat_order

        def rank(p: str):
            c = self._cats.get(p) or ""
            if not c:
                return (1, 0)
            try:
                return (0, order.index(c))
            except ValueError:
                return (0, len(order))

        return sorted(paths, key=rank)

    def _apply_cat_order(self) -> None:
        """分类变了以后重排 paths，并把 idx 钉回原来那一条（不能让画面跳到
        别的片子上去）。"""
        cur = self.paths[self.idx] if 0 <= self.idx < len(self.paths) else ""
        new = self._cat_sorted(self.paths)
        if new != self.paths:
            self.paths = new
        if cur and cur in self.paths:
            self.idx = self.paths.index(cur)

    def _sync_panel(self) -> None:
        if self.panel is None:
            return
        self.panel.set_data(self.paths, self.idx, self._recent_shown(),
                            self._names, self._cats, self._cat_order)

    def _load(self, i: int, autoplay: bool = True, save_prev: bool = True) -> None:
        if not self.paths:
            self._show_empty()
            return
        # 先把上一段的进度记下来：这会儿 self.idx 还指着旧片，
        # 等下面改完 idx，存的就是新片的位置了（0）—— 等于白丢
        if save_prev:
            self._save_pos()
        # 换片时先把旧 source 松开、再去收旧中转。反过来的话，关掉本地
        # 服务器的那一刻 FFmpeg 可能正在那条 socket 上读分片，控制台就会冒
        # 「Error reading HTTP response: Error number -138」，紧接着又是一句
        # 「Could not open media」——新片还没开就先背上一条错
        self.player.stop()
        self.player.setSource(QUrl())
        # 中转还得再等一会儿才关：Qt 的 FFmpeg 后端在工作线程上收尾，
        # 立刻 shutdown 仍可能撞上它最后一次读（见 _proxy_stop 的 delay）
        self._proxy_stop(delay_ms=PROXY_RETIRE_MS)
        self._proxy_tried = False
        self.idx = max(0, min(i, len(self.paths) - 1))
        p = self.paths[self.idx]
        self._ended = False
        # 换片就把上一段的最后一帧作废：新片还没出画面时按 Ctrl+E，
        # 必须说「还没有画面」，而不是把上一个视频的尾巴存下来
        self._fresh = False
        self._frame_cache = None    # 切集清掉上一片的最后一帧
        self._hinted = False
        self._frame_rate = 0.0
        self._frame_ms = FALLBACK_FRAME_MS
        self._resume_plan = playpos.get(p)
        self._resume_try = 0
        self._resume_left = 0
        self.slider.setValue(0)
        self.slider.set_buffered(-1)
        self.slider.setToolTip("")
        self.lb_time.setText("0:00 / 0:00")
        self.setWindowTitle(f"{display_name(p)} — {T(CFG.title)}")
        # 本地文件转 file:// URL；http(s) / rtsp 原样交给 FFmpeg 后端去拉。
        # 网络 m3u8 默认先起本地中转 —— 不是为防盗链，是为了它附带的落盘缓存
        # 和 6 线程预读：Qt 自己取 HLS 是一块接一块的单连接，站点按连接限速
        # 时一根连接吃不满带宽，拖回去看过的地方还得整块重下
        self._cache_on = False
        src = QUrl(p) if is_url(p) else QUrl.fromLocalFile(os.path.abspath(p))
        if is_hls(p) and bool(S.load().get("hls_cache", True)):
            base = self._proxy_start(p)
            if base:
                src = QUrl(self._proxy.wrap(p))
                self._cache_on = True
        self.player.setSource(src)
        # 换 source 会把 playbackRate 打回 1.0，每片都得重设
        self.player.setPlaybackRate(self._rate)
        self.btn_prev.setEnabled(self.idx > 0)
        self.btn_next.setEnabled(self.idx < len(self.paths) - 1)
        if self.panel is not None:
            self.panel.set_current(self.idx)
        self._hide_empty()
        if autoplay:
            self.player.play()
        self._sync_play()
        if self._cache_on:
            self._buf_timer.start()
        else:
            self._buf_timer.stop()
        # 最近播放只记「打开过」，不记看到哪儿（那是 playpos 的事）。
        # duration 这会儿还没出来，dur 传 0 = 别动上次记的时长
        self._recent_touch(p)
        self._save_list()

    def _step(self, delta: int) -> None:
        if len(self.paths) < 2:
            return
        self._load(self.idx + delta, autoplay=True)

    # ------------------------------------------------------------ 播放列表
    def _play_path(self, path: str) -> None:
        """列表里双击了一个条目 / 按了回车（路径由面板给）。

        在库里 → 直接切过去。不在（「最近播放」里的旧条目）→ **加进库**再播：
        现在是媒体库，拿「这个文件所在的目录」去覆盖整张列表，等于把用户分
        好的类、起好的名字一次清掉 —— 点一条旧记录不该有这种后果。
        """
        if not path:
            return
        p = _canon(path)
        if p in self.paths:
            self._activate(self.paths.index(p))
            return
        if not _playable(p):
            self._say(T("That file is no longer there"))
            return
        self.paths.append(p)
        self._apply_cat_order()
        self._sync_panel()
        self._save_list()
        self._load(self.paths.index(p), autoplay=True)

    # ------------------------------------------------------------ 媒体库
    def _meta_edited(self, path: str, name: str, cat: str, url: str) -> None:
        """面板里改了「名称 / 地址 / 分类」。地址可能被改 —— 信号给的是原地址。"""
        old = _canon(path or "")
        if old not in self.paths:
            return
        name = (name or "").strip()[:120]
        cat = (cat or "").strip()[:40]
        new = _canon((url or "").strip()) if (url or "").strip() else old
        was_current = self.paths.index(old) == self.idx
        moved = False
        if new != old:
            if not _playable(new):
                self._say(T("That address is not playable"))
                return
            if new in self.paths:
                # 地址已经在库里：不制造两条一样的，只改名字 / 分类
                new = old
            else:
                # 换地址：进度、最近播放跟着换键，不然「刚看到一半」白丢
                self._save_pos()
                i = self.paths.index(old)
                self.paths[i] = new
                if old in self._names:
                    self._names[new] = self._names.pop(old)
                if old in self._cats:
                    self._cats[new] = self._cats.pop(old)
                playpos.rename(old, new)
                self._recent = recent.rename(old, new)
                moved = True
        if name:
            self._names[new] = name
        else:
            self._names.pop(new, None)
        if cat:
            self._cats[new] = cat
            if cat not in self._cat_order:
                self._cat_order.append(cat)
        else:
            self._cats.pop(new, None)
        self._apply_cat_order()
        self._sync_panel()
        self._save_list()
        if moved and was_current:
            # 正在播的那条换了地址：旧 source 已经指错地方，重开一条
            self._load(self.idx, autoplay=True, save_prev=False)

    def _cat_new(self, name=None) -> None:
        """新建分类。name 为空就往用户要一个（面板右键走这条）。"""
        if name is None:
            name, ok = QInputDialog.getText(self, T("New category"),
                                            T("Category name:"))
            if not ok:
                return
        name = (name or "").strip()[:40]
        if not name:
            return
        if name in self._cat_order:
            self._say(T("Category already exists"))
            return
        self._cat_order.append(name)
        self._sync_panel()
        self._save_list()
        self._say(T("Category added: {name}").format(name=name))

    def _cat_rename(self, cat: str, name=None) -> None:
        """改分类名。name 为空就弹窗（面板右键走这条）。"""
        cat = (cat or "").strip()
        if not cat:
            return
        if name is None:
            name, ok = QInputDialog.getText(self, T("Rename category"),
                                            T("New name:"), text=cat)
            if not ok:
                return
        name = (name or "").strip()[:40]
        if not name or name == cat:
            return
        if name in self._cat_order:
            self._say(T("Category already exists"))
            return
        for p, c in list(self._cats.items()):
            if c == cat:
                self._cats[p] = name
        self._cat_order = [name if c == cat else c for c in self._cat_order]
        self._sync_panel()
        self._save_list()

    def _cat_delete(self, cat: str, ask: bool = True) -> None:
        """删分类（条目退回未分类）。ask=False 给测试用，不弹确认框。"""
        cat = (cat or "").strip()
        if not cat:
            return
        n = sum(1 for c in self._cats.values() if c == cat)
        if ask and QMessageBox.question(
            self, T("Delete category"),
            T("Delete category {name}? {n} items go back to Uncategorized. "
              "Files are not touched.").format(name=cat, n=n),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        # 只删分类，不动里面的条目：它们退回「未分类」，还在库里
        for p, c in list(self._cats.items()):
            if c == cat:
                self._cats.pop(p, None)
        self._cat_order = [c for c in self._cat_order if c != cat]
        self._apply_cat_order()
        self._sync_panel()
        self._save_list()
        self._say(T("Category removed: {name}").format(name=cat))

    def _files_to_cat(self, paths, cat: str, before: str = "") -> None:
        """资源管理器把文件 / 文件夹直接拖到左侧某个分类上。"""
        good = collect_videos(paths)
        if not good:
            self._say(T("No playable video in what you dropped"))
            return
        self._drop_to_cat(good, cat, before)

    def _drop_to_cat(self, paths, cat: str, before: str = "") -> None:
        """面板里把条目拖到某个分类 / 某条前面。

        面板只说「谁搬到哪、插谁前面」，真正的顺序在 self.paths 里。这里
        先改分类、再按插入点重排，最后 _apply_cat_order 把同类聚拢 —— 稳定
        排序保留组内相对顺序，所以「插到这条前面」落盘后仍然是前面。

        外部拖进来的新文件也走这里：先追加进库，再按同一个落点归类和排序。
        当前正在播的那条只换位置、不换 source，idx 跟着它走，画面不跳。
        """
        cat = (cat or "").strip()[:40]
        if not paths:
            return
        # 面板重画会顺手把视图滚到「正在播的那一条」（_rebuild → set_current）。
        # 整理分类时人正盯着目标分类，滚回播放项就等于「接收分类没刷新」——
        # 先记下当前滚动位置，同步完再放回去
        keep_scroll = (self.panel.list.verticalScrollBar().value()
                       if self.panel is not None else 0)
        by = {_canon(p): p for p in self.paths}
        moving: list[str] = []
        seen: set[str] = set()
        for raw in paths:
            key = _canon(raw)
            p = by.get(key)
            if p is None:
                # 从外面拖进来的新文件：先入库，再跟着走同一套落点规则
                p = key
                if not p or not _playable(p):
                    continue
                self.paths.append(p)
                by[key] = p
            if p not in seen:
                seen.add(p)
                moving.append(p)
        if not moving:
            return
        if cat and cat not in self._cat_order:
            self._cat_order.append(cat)
        for p in moving:
            if cat:
                self._cats[p] = cat
            else:
                self._cats.pop(p, None)

        old = list(self.paths)
        remain = [p for p in old if p not in seen]
        anchor = by.get(_canon(before), "") if before else ""
        if anchor in remain:
            at = remain.index(anchor)
        elif anchor in seen:
            # 拖到自己身上：算它在原列表的位置，别让条目莫名跑到末尾
            base = old.index(anchor)
            at = base - sum(1 for p in old[:base] if p in seen)
        else:
            at = len(remain)
        remain[at:at] = moving

        cur = old[self.idx] if 0 <= self.idx < len(old) else ""
        self.paths = remain
        self._apply_cat_order()
        if cur in self.paths:
            self.idx = self.paths.index(cur)
        # 真 QDrag 还没从 dropEvent 返回时 Qt 内部仍握着旧的视图状态；
        # 当场 clear()+重建会有概率留下一块没重绘的区域（分类头数字变了、
        # 原来的条目却看不见，要等下一次选中/滚动才冒出来）。推迟到这一轮
        # 事件循环结束再重画，并强制刷一次视口
        if self.panel is not None:
            QTimer.singleShot(0, lambda: self._finish_drop_sync(keep_scroll))
        else:
            self._sync_panel()
        self._save_list()

    def _finish_drop_sync(self, keep_scroll: int) -> None:
        """拖放落幕后再重画面板：保滚动位置 + 强制刷新视口。"""
        if self.panel is None:
            return
        self._sync_panel()
        self.panel.list.verticalScrollBar().setValue(keep_scroll)
        self.panel.list.viewport().repaint()

    def _activate(self, i: int) -> None:
        """激活第 i 项（双击 / 回车 / 右键「播放这一集」）。

        正在放这一条就什么都不做 —— 双击不该把它重开一遍，更不该被当成
        「双击暂停」。暂停着就接着放；播完（Stopped）再双击 = 从头再来。
        """
        if i == self.idx and not self.player.source().isEmpty():
            st = self.player.playbackState()
            if st == QMediaPlayer.PlayingState:
                return
            if st == QMediaPlayer.PausedState:
                self.toggle()
                return
        self._load(i, autoplay=True)

    # ---- 最近播放
    def _recent_shown(self) -> list[dict]:
        return recent.shown(self._recent)

    def _recent_touch(self, path: str, dur: int = 0) -> None:
        """把这一条顶到「最近播放」最前。没有面板的窗口不记（图库点进来的
        那些不该混进播放器 app 的历史里）。"""
        if self.panel is None:
            return
        self._recent = recent.touch(path, dur)
        self.panel.update_recent(self._recent_shown(), self._names, self._cats)

    def _drop_recent(self, paths) -> None:
        if self.panel is None:
            return
        self._recent = recent.drop(paths)
        self.panel.update_recent(self._recent_shown(), self._names, self._cats)

    def _clear_recent(self) -> None:
        if self.panel is None or not self._recent:
            return
        if QMessageBox.question(
            self, T("Clear recent"),
            T("Remove all recent plays? The files are not deleted."),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        recent.clear()
        self._recent = []
        self.panel.update_recent([])

    def _apply_min_width(self) -> None:
        # 用 _panel_open 而不是 panel.isVisible()：窗口还没 show() 的时候
        # 子控件的 isVisible() 恒为 False，会把列表宽度漏掉
        w = MIN_W + (PANEL_W if self.panel is not None and self._panel_open else 0)
        self.setMinimumSize(w, 380)

    def _sync_panel_visuals(self) -> None:
        """控制条那个「列表」按钮就是开关：按下=显示，弹起=隐藏。

        全屏用 _fs_panel，窗口用 _panel_open；退出全屏时按钮跟着窗口态回去。
        """
        if self.panel is None:
            return
        show = self._fs_panel if self.isFullScreen() else self._panel_open
        self.panel.setVisible(show)
        if self.btn_list is not None:
            self.btn_list.setChecked(show)
            self.btn_list.setToolTip(
                T("Hide playlist (L)") if show else T("Show playlist (L)")
            )

    def _toggle_panel(self) -> None:
        if self.panel is None:
            return
        if self.isFullScreen():
            # 全屏里的列表是另一份状态：默认收起，按钮 / L 可以临时展开看，
            # 但**不写盘**、也不动 panel_open —— 退出全屏还是用户原来那样
            self._fs_panel = not self._fs_panel
            self._sync_panel_visuals()
            self._say(T("Playlist shown") if self._fs_panel else T("Playlist hidden"))
            return
        self._panel_open = not self._panel_open
        self._sync_panel_visuals()
        self._apply_min_width()
        QTimer.singleShot(0, self._place_toast)   # 侧栏一开合，画面区的 x 偏移就变了
        self._say(T("Playlist shown") if self._panel_open else T("Playlist hidden"))

    def _sync_mode(self) -> None:
        if self.btn_mode is None:
            return
        self.btn_mode.setText(T(MODE_TEXT[self._mode]))
        self.btn_mode.setToolTip(T(MODE_TIP[self._mode]))

    def _cycle_mode(self) -> None:
        i = MODES.index(self._mode) if self._mode in MODES else 0
        self._mode = MODES[(i + 1) % len(MODES)]
        self._sync_mode()
        self._say(T("Play mode: {mode}").format(mode=T(MODE_TEXT[self._mode])))
        self._save_list()

    def _auto_next(self) -> bool:
        """一集播完，按模式决定接哪一集。True = 已经换了片接着播。

        只有带列表的窗口才连播：图库点进来的窗口只播你点的那一段，
        播完突然跳到目录里的下一个文件会让人莫名其妙。
        """
        n = len(self.paths)
        if n == 0 or not self.list_panel:
            return False
        if self._mode == "one":
            self._load(self.idx, autoplay=True)
            return True
        if self.idx + 1 < n:
            self._load(self.idx + 1, autoplay=True)
            return True
        if self._mode == "all":
            self._load(0, autoplay=True)
            return True
        return False

    def _save_list(self) -> None:
        if not self.list_panel:
            return
        if not self.paths:
            # 空库也要写：分类的「架子」还在，不能跟着条目一起没了
            plist.save([], 0, self._mode, self._cat_order)
            return
        # 落盘要把名字和分类一起写：只存路径的话，改过的片名、分好的类
        # 一重启就没了（分了个寂寞）
        items = [
            {"n": self._names.get(p, ""), "u": p, "c": self._cats.get(p, "")}
            for p in self.paths
        ]
        plist.save(items, self.idx, self._mode, self._cat_order)

    def _remove_paths(self, paths) -> None:
        """从当前列表里去掉几项（按路径，面板两级之后行号不可靠）。
        只动列表，不碰磁盘上的文件。"""
        if not self.paths:
            return
        drop = {p for p in (paths or []) if isinstance(p, str) and p}
        if not drop:
            return
        cur = self.paths[self.idx] if self.idx < len(self.paths) else ""
        keep = [p for p in self.paths if p not in drop]
        self._save_pos()            # 按旧列表记下当前进度，再动列表
        if not keep:
            self._stop_and_clear()
            return
        if cur in keep:
            # 删的是别的项：正在播的那一段原样放着，一秒都不该断
            self.paths = keep
            self.idx = keep.index(cur)
            for p in drop:
                self._names.pop(p, None)
                self._cats.pop(p, None)
            self._sync_panel()
            self._save_list()
            return
        # 删掉的正是正在播的那集：顶上来的那一集接着播
        old = self.idx
        self.player.stop()
        self.paths = keep
        self.idx = min(old, len(keep) - 1)
        for p in drop:
            self._names.pop(p, None)
            self._cats.pop(p, None)
        self._sync_panel()
        self._load(self.idx, autoplay=True, save_prev=False)

    def _clear_list(self) -> None:
        if not self.paths:
            return
        if QMessageBox.question(
            self, T("Clear list"),
            T("Remove all {n} items from the list? Files are not deleted.")
            .format(n=len(self.paths)),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._stop_and_clear()

    def _stop_and_clear(self) -> None:
        self._save_pos()
        self.player.stop()
        self.player.setSource(QUrl())
        self._proxy_stop()
        self._proxy_tried = False
        self.paths = []
        self.idx = 0
        self._restored = False
        self._names.clear()
        self._cats.clear()
        # 分类名留着：清空的是片子，不是「动作 / 爱情」这套架子
        self._sync_panel()
        self._show_empty()
        self._save_list()

    def toggle(self) -> None:
        if not self.paths:
            self.open_files()
            return
        if self.player.source().isEmpty():
            # 启动时只摆了「上次停在哪」还没真开（网络源，见 _show_resume_item）。
            # 第一次按空格就是「开播」，别当成暂停去 toggle 一个空 source
            self._load(self.idx, autoplay=True)
            return
        if self._ended:
            # 播完了再点：从头再来
            self._ended = False
            self.player.setPosition(0)
            self.player.play()
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _seek_by(self, ms: int) -> None:
        # 用户自己动手找位置了：待续播的目标作废，别等 duration 来了
        # 又把人拽回上次看到的地方
        self._cancel_resume()
        dur = self.player.duration()
        pos = self.player.position() + ms
        if dur > 0:
            pos = max(0, min(pos, dur))
        self.player.setPosition(max(0, pos))
        self._on_pos(self.player.position())

    def step_frame(self, n: int) -> None:
        """逐帧 = seek 一个帧间隔。暂停后 setPosition，后端会重绘一帧。

        直播流 duration 是 0，seek 没意义 —— 直接说明白，别让人按了没反应。
        """
        dur = self.player.duration()
        if dur <= 0:
            if self.player.playbackState() == QMediaPlayer.PlayingState:
                self._say(T("Live streams have no timeline — frame stepping "
                            "needs a paused recording"))
            else:
                self._say(T("Not loaded yet, or this is a live stream — "
                            "frame stepping needs seekable VOD"))
            return
        self._cancel_resume()
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        step = max(1, self._frame_ms)
        pos = max(0, min(dur - 1, self.player.position() + n * step))
        self.player.setPosition(pos)
        idx = int(round(pos / step)) + 1
        note = "" if self._frame_rate else T(" (frame rate unknown, assuming 30fps)")
        self._say(T("Frame {idx} · {pos:.2f}s{note}").format(
            idx=idx, pos=pos / 1000, note=note))

    def take_frame(self) -> None:
        """当前帧交给 on_frame 处理（截图工具里 = 存 PNG + 开标注）。"""
        if self.on_frame is None:
            self._say(T("This window cannot grab frames"))
            return
        img = self._current_image()
        if img is None or img.isNull():
            self._say(T("No frame yet — wait until the video plays"))
            return
        title = ""
        if self.paths:
            title = os.path.splitext(display_name(self.paths[self.idx]))[0]
        try:
            path = self.on_frame(img, title)
        except Exception as e:
            self._say(T("Frame grab failed: {err}").format(err=e))
            return
        if not path:
            self._say(T("Save failed: cannot write to the archive folder"))
            return
        self._say(T("Frame grabbed → {name}").format(name=os.path.basename(path)))

    def open_files(self) -> None:
        """选文件打开。播放器 app 的 Ctrl+O 和空窗点击都走这里。"""
        files, _ = QFileDialog.getOpenFileNames(
            self, T("Open video"), "", T(VIDEO_FILTER)
        )
        good = collect_videos(files)
        if not good:
            return
        if self.paths:
            self.set_paths(self.paths + good, len(self.paths))
        else:
            self.set_paths(good, 0)

    def open_url(self) -> None:
        """粘一个 m3u8 / 直链地址来播。

        Qt 只把 URL 交给 FFmpeg 后端，给不了 Referer/UA；需要防盗链的站会
        403，那种由 hls.py 的本地中转兜底（播放列表里默认就走它）。
        """
        clip = (QGuiApplication.clipboard().text() or "").strip()
        dlg = _UrlDialog(clip if is_url(clip) else "", self)
        if dlg.exec() != QDialog.Accepted:
            return
        url = dlg.value()
        if not url:
            return
        if not is_url(url):
            # 粘进来的可能是本地路径或 file:// 链接，走统一入口再筛一遍
            good = collect_videos([url])
            if not good:
                self._say(T("That is neither a link nor a playable video file"))
                return
            url = good[0]
        if self.paths:
            self.set_paths(self.paths + [url], len(self.paths))
        else:
            self.set_paths([url], 0)

    def _sync_vol_icon(self) -> None:
        """按当前静音态重画喇叭图标和提示。切主题也走这儿，颜色跟着主题走。"""
        muted = self.audio.isMuted()
        self.btn_vol.setIcon(icons.volume_icon(self._icol(), muted))
        self.btn_vol.setToolTip(T("Unmute (M)") if muted else T("Mute (M)"))

    def _set_slider(self, v: int) -> None:
        """程序化设滑条：屏蔽 valueChanged，免得归零/还原被当成用户拖动写盘。"""
        blocked = self.vol.blockSignals(True)
        try:
            self.vol.setValue(v)
        finally:
            self.vol.blockSignals(blocked)

    def toggle_mute(self) -> None:
        if not self.audio.isMuted():
            # 静音：记住当前音量，滑条归零（只动显示，音量值先不写盘）
            if self.vol.value() > 0:
                self._pre_mute_volume = self.vol.value()
            self.audio.setMuted(True)
            self._set_slider(0)
        else:
            # 取消静音：滑条回到静音前的音量
            self.audio.setMuted(False)
            self.audio.setVolume(self._pre_mute_volume / 100.0)
            self._set_slider(self._pre_mute_volume)
        self._sync_vol_icon()

    def _set_volume(self, v: int) -> None:
        # 用户手动拖动滑条（程序化设值走 _set_slider，信号被挡，不会进来）
        self.audio.setVolume(v / 100.0)
        if v == 0:
            if not self.audio.isMuted():
                self.audio.setMuted(True)
        else:
            self._pre_mute_volume = v
            if self.audio.isMuted():
                self.audio.setMuted(False)
        self._sync_vol_icon()
        # v=0 是静音态（可能是用户拖到底），不写盘 —— 否则下次启动音量成了 0。
        # 真正设定值是最后一次 >0 的拖动，已经存在 _volume。
        if v > 0 and v != self._volume:
            self._volume = v
            S.update(player_volume=v)

    def toggle_full(self) -> None:
        if self.isFullScreen():
            self._leave_full()
        else:
            self._enter_full()

    def _ensure_fs_host(self) -> "_FloatingBar":
        """浮层宿主懒加载：不看全屏的窗口连这个原生窗都不建。"""
        if self._fs_host is None:
            self._fs_host = _FloatingBar(self)
            h = QHBoxLayout(self._fs_host)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(0)
        return self._fs_host

    def _fs_bar_geometry(self) -> QRect:
        """贴窗口当前所在屏幕的底边（多屏时别跑到另一块屏上去）。"""
        scr = self.screen() or QGuiApplication.primaryScreen()
        g = scr.geometry()
        return QRect(g.x(), g.y() + g.height() - BAR_H, g.width(), BAR_H)

    def _enter_full(self) -> None:
        """全屏 = 画面铺满整屏，控制条摘出布局、浮在画面底边。

        QVideoWidget 是原生窗口，普通 QWidget 浮层会被它盖住（raise_() 也没用），
        所以控制条挂到一个原生工具窗上，靠置顶压在视频上面。这样收放条
        不再挤占画面高度，和网页播放器那种「压在画面上的控制条」一致。
        """
        self.showFullScreen()
        self.btn_fs.setIcon(icons.fullscreen_icon(exit_=True))
        self.btn_fs.setToolTip(T("Exit full screen (Esc)"))
        self._fs_panel = False
        self._sync_panel_visuals()

        host = self._ensure_fs_host()
        self.stage.removeWidget(self.bar)
        self.bar.setParent(host)
        host.layout().addWidget(self.bar)
        host.setGeometry(self._fs_bar_geometry())
        self._paint_bar(self.bar, floating=True)
        host.show()
        host.raise_()
        QTimer.singleShot(0, self._fit_bar)
        QTimer.singleShot(0, self._place_toast)   # 画面区变成整屏，空窗提示跟着居中

        self._wake_fs()
        self._fs_pos = QCursor.pos()
        self._fs_watch.start()

    def _leave_full(self) -> None:
        self.showNormal()
        self.btn_fs.setIcon(icons.fullscreen_icon())
        self.btn_fs.setToolTip(T("Full screen (F)"))
        self._fs_watch.stop()
        self._fs_bar_timer.stop()
        if self._fs_host is not None:
            self._fs_host.hide()
            self._fs_host.layout().removeWidget(self.bar)
            self.bar.setParent(self)
            self.stage.addWidget(self.bar)
            self._paint_bar(self.bar)
            QTimer.singleShot(0, self._fit_bar)
            QTimer.singleShot(0, self._place_toast)   # 画面区缩回窗口，重新居中
        self._fs_panel = False
        self._sync_panel_visuals()   # 全屏期间怎么折腾都还原到窗口态的配置

    def _wake_fs(self) -> None:
        """有鼠标动 / 按键：把浮层放出来，重新开始计时。

        只放浮层，不碰光标 —— 条要是没露出来（另一种渲染后端、或者抢焦点失败），
        至少鼠标还在，不至于连点哪儿都看不见。
        """
        if not self.isFullScreen():
            return
        self._fs_pos = QCursor.pos()
        if self._fs_host is not None and not self._fs_host.isVisible():
            self._fs_host.show()
            self._fs_host.raise_()
        self._fs_bar_timer.start()

    def _fs_watch_tick(self) -> None:
        """全屏里的光标看门狗：坐标一变就喊控制条回来。

        不依赖鼠标事件 —— QVideoWidget 是原生窗口，MouseMove 会不会转发给
        上级/过滤器，各平台不一样；直接盯 QCursor.pos() 最实在。
        """
        if not self.isFullScreen():
            self._fs_watch.stop()
            return
        if QCursor.pos() != self._fs_pos:
            self._wake_fs()
        # 点回画面会让主窗（也是置顶窗）跳到浮层前面，把条盖住；
        # 浮层露着的时候定期抬一下 Z 序，保证它一直压在视频上
        if self._fs_host is not None and self._fs_host.isVisible():
            self._fs_host.raise_()

    def _fs_idle(self) -> None:
        """全屏里闲置到点：把整个浮层藏起来，画面本来就是铺满的不用再涨。

        光标正压在浮层上（人要去点按钮，但手停了）就只重新计时、不收，
        否则会把用户准备点的按钮从脚底下抽走。
        """
        if not self.isFullScreen():
            return
        # 暂停着的时候不收条：人正停在画面上看细节（取帧、找时间点），
        # 把条收掉等于让人猜「接下来点哪儿」
        if self.player.playbackState() != QMediaPlayer.PlayingState:
            self._fs_bar_timer.start()
            return
        host = self._fs_host
        if host is None or not host.isVisible():
            return
        if host.geometry().contains(QCursor.pos()):
            self._fs_bar_timer.start()
            return
        host.hide()

    # ------------------------------------------------------------ 状态回填
    def _on_pos(self, ms: int) -> None:
        if self._seeking:
            return
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        self.lb_time.setText(
            f"{fmt_time(ms)} / {fmt_time(self.player.duration())}"
        )

    def _on_dur(self, ms: int) -> None:
        self.slider.setRange(0, max(0, ms))
        # 时长出来了，顺手补进「最近播放」那条记录：面板重开时能直接显示
        # 「1:23:45」，不用再起一个播放器去探。set_dur 内部同值不写盘，
        # durationChanged 连发好几次也不会把磁盘敲热
        if self.panel is not None and self.paths and ms > 0:
            self._recent = recent.set_dur(self.paths[self.idx], ms)
            self.panel.update_recent(self._recent_shown(), self._names, self._cats)
        # 续播在这里落地：setSource 那一刻后端还不知道片长，那时 seek 会被忽略
        if self._resume_plan:
            plan, self._resume_plan = self._resume_plan, 0
            if 0 < plan < ms:
                # 续播静默落地：不再弹「已从 x 继续」这类提示
                self._resume_seek(plan)

    def _resume_seek(self, plan: int) -> None:
        """把续播位置真的跳过去。

        durationChanged 刚发时后端往往还没进入可 seek 的状态，setPosition
        会被静默丢掉（实测跳完停在 1 秒）。所以先发一次，再检查位置有没有
        到位，没到就重发，最多 RESUME_TRIES 次；到位了立刻停手，
        不能一直拽着不放 —— 用户自己往后拖的时候还在追就成抢方向盘了。
        """
        self._resume_try = plan
        self._resume_left = RESUME_TRIES
        self.player.setPosition(plan)
        self._rtimer.start(RESUME_RETRY_MS)

    def _resume_tick(self) -> None:
        if not self._resume_try:
            return
        if abs(self.player.position() - self._resume_try) < 1200:
            self._resume_try = 0
            self._on_pos(self.player.position())
            return
        self._resume_left -= 1
        if self._resume_left <= 0:
            self._resume_try = 0     # 追不上就算了：从头播也比卡着强
            return
        self.player.setPosition(self._resume_try)
        self._rtimer.start(RESUME_RETRY_MS)

    def _cancel_resume(self) -> None:
        """用户自己动位置了，续播作废。"""
        self._resume_plan = 0
        self._resume_try = 0

    def _on_status(self, status) -> None:
        if status == QMediaPlayer.EndOfMedia:
            # 看完了就把记录清掉：下次再双击应该从头，而不是停在尾声
            self._drop_pos()
            # 列表里还有下一集就直接接上（顺序 / 循环 / 单集三种模式）
            if self._auto_next():
                return
            self._ended = True
            self._sync_play()
        elif status == QMediaPlayer.InvalidMedia:
            # 网络源最常见的失败就是这个：403 或收到一段 HTML。先试中转
            if self._maybe_proxy_retry():
                return
            self.setWindowTitle(T("Cannot play this video"))

    def _on_error(self, err, msg: str) -> None:
        if err == QMediaPlayer.NoError:
            return
        if self._maybe_proxy_retry():
            return
        # 只改标题：错误串是解码器原文（长英文），塞进时间标签会把控制条撑变形
        self.setWindowTitle(T("Cannot play this video"))

    # ------------------------------------------------------------ 网络流转中
    def _proxy_start(self, url: str) -> str:
        """起一个只服务这条流的本地中转，返回 base 地址（失败空串）。"""
        from . import hls

        cfg = S.load()
        px = hls.StreamProxy()
        base = px.start(
            url,
            referer=str(cfg.get("hls_referer") or ""),
            ua=str(cfg.get("hls_ua") or ""),
            cookie=str(cfg.get("hls_cookie") or ""),
            on_log=lambda m: log(f"[media:hls] {m}"),
        )
        if not base:
            log(f"[media:hls] 起不来: {px.error}")
            return ""
        self._proxy = px
        return base

    def _proxy_stop(self, delay_ms: int = 0) -> None:
        """收掉当前这条流的中转。

        delay_ms > 0 时只「摘掉引用」（不再画灰带、不再上报），真正关服务
        推迟到 delay_ms 之后 —— 换片那一刻后端还在读旧 socket，立刻 shutdown
        会撞出 `Error reading HTTP response`。窗口关掉时走 delay_ms=0。
        """
        px, self._proxy = self._proxy, None
        self._cache_on = False
        self._buf_timer.stop()
        self.slider.set_buffered(-1)
        if px is None:
            return
        if delay_ms > 0:
            self._retiring.append(px)
            QTimer.singleShot(delay_ms, lambda p=px: self._retire(p))
            return
        self._hard_stop(px)

    def _retire(self, px) -> None:
        if px in self._retiring:
            self._retiring.remove(px)
            self._hard_stop(px)

    @staticmethod
    def _hard_stop(px) -> None:
        try:
            px.stop()
        except Exception:
            pass

    def _tick_buf(self) -> None:
        """问中转「连续缓到第几秒了」，喂给进度条画灰带。

        中转拿不准（没有预读、直播、或者分片表还没到手）就返回 None ——
        那时候一律不画，绝不画一条「看着快满了其实没缓」的假灰带。
        """
        px = self._proxy
        if px is None or not self._cache_on:
            self.slider.set_buffered(-1)
            return
        try:
            r = px.buffered()
        except Exception:
            r = None
        if not r:
            self.slider.set_buffered(-1)
            self.slider.setToolTip("")
            return
        end, total = r
        try:
            ms = int(float(end) * 1000)
        except Exception:
            return
        self.slider.set_buffered(ms)
        self.slider.setToolTip(T("Cached up to {t}").format(t=fmt_time(ms)))

    def _maybe_proxy_retry(self) -> bool:
        """直连播不了时改走本地中转。True = 已经重试，调用方别再报错。

        只对 http(s)/rtsp 的源、只试一次（中转再失败就是源真的没了）。
        Referer 默认取源站 origin —— 这一条能救掉大半「403 播不了」。
        """
        if self._proxy is not None or self._proxy_tried:
            return False
        if not self.paths or not bool(S.load().get("hls_auto", True)):
            return False
        p = self.paths[self.idx]
        if not is_url(p):
            return False
        self._proxy_tried = True
        if not self._proxy_start(p):
            self._say(T("Direct play was refused and the local relay could not start"))
            return False
        self._say(T("Direct play was refused · retrying via the local relay"))
        self._cache_on = True
        self.player.setSource(QUrl(self._proxy.wrap(p)))
        self.player.setPlaybackRate(self._rate)
        self.player.play()
        self._buf_timer.start()
        return True

    def _on_frame(self, frame) -> None:
        """sink 每次出帧都经过这里。

        macOS 上 sink 在播放停止后会清掉 videoFrame()，等到人暂停下来点取帧
        时已经拿不到了（实测播完 isValid()==False）。所以出帧时缓存一份独立
        QImage。节流到 100ms，30fps 下每秒只拷 10 帧，开销可忽略。
        """
        if not frame.isValid():
            return
        self._fresh = True
        now = self._frame_clock.elapsed()
        if now - self._frame_cache_ms >= 100 or self._frame_cache is None:
            try:
                img = frame.toImage()
                if not img.isNull():
                    self._frame_cache = img.copy()
                    self._frame_cache_ms = now
            except Exception:
                pass
        self._hide_empty()
        if not self._frame_rate:
            self._read_rate()
        if self.on_frame is not None and not self._hinted:
            # 只提示一次：取帧藏在图标里，不说一句没人会去点它。
            # 只提 Ctrl+E 这一条 —— 一次说三条键位等于什么都没说
            self._hinted = True
            self._say(T("Space plays / pauses · Ctrl+E grabs the current frame"))

    def _current_image(self):
        """当前画面的 QImage；还没有画面就 None。

        **sink 优先，缓存兜底** —— 顺序不能反：
        - Windows 的 sink 一直有帧，实时读到的就是屏幕上那一帧（缓存那份被
          100ms 节流堵过，比画面最多旧约 3 帧，取帧对不上标注点）；
        - Mac 上 sink 暂停/播完会清空，videoFrame() 的 isValid() 变 False，
          这时才落回缓存那份。
        """
        if not self._fresh:
            return None
        f = None
        if self._sink is not None:
            try:
                f = self._sink.videoFrame()
            except Exception:
                f = None
        if f is not None and f.isValid():
            img = f.toImage()
            if not img.isNull():
                return img
        if self._frame_cache is not None and not self._frame_cache.isNull():
            return self._frame_cache
        return None

    def _read_rate(self) -> None:
        """帧率只能从元数据读：QVideoFrame.streamFrameRate() 实测返回 0。"""
        try:
            rate = float(
                self.player.metaData().value(QMediaMetaData.VideoFrameRate) or 0
            )
        except Exception:
            rate = 0.0
        if 1.0 <= rate <= 240.0:
            self._frame_rate = rate
            self._frame_ms = max(4, int(round(1000.0 / rate)))

    # ------------------------------------------------------------ 画面提示
    def _say(self, text: str) -> None:
        """画面下沿一条短提示。2.6 秒后自己收，不常驻挡画面。"""
        self._toast.setText(text)
        # 短句按文字宽度贴着放，长句才限宽换行 —— 统一 620 宽的话，
        # 「第 40 帧 · 1.3s」这种短句会拖成一条空黑带，看着像弹窗没加载完
        natural = self._toast.fontMetrics().horizontalAdvance(text) + 30
        cap = min(int(self.video.width() * 0.86), 620)
        self._toast.setFixedWidth(max(120, min(natural, cap)))
        self._toast.adjustSize()     # 定宽之后按换行算高
        self._place_toast()
        self._toast.show()
        self._toast.raise_()
        self._toast_timer.start(SAY_MS)

    def _empty_text(self) -> str:
        return T("Drop a video here · Ctrl+O opens a file · Ctrl+U opens a link")

    def _toast_style(self) -> str:
        return (
            "QLabel#vtoast{background:rgba(12,12,16,205);color:#EDEDF4;"
            "border-radius:8px;padding:7px 14px;font-size:12px;"
            "font-family:'Microsoft YaHei';}"
        )

    def _show_empty(self) -> None:
        self._empty.setText(self._empty_text())
        self._empty.adjustSize()
        # 先 show 再定位：_place_toast() 只摆「已经可见」的空窗提示，
        # 顺序反了它会一直停在 (0,0)，正好压在左侧栏顶部的按钮上
        self._empty.show()
        self._empty.raise_()
        self._place_toast()
        QTimer.singleShot(0, self._place_toast)   # 首帧布局可能还没算出来
        self.setWindowTitle(T(CFG.title))
        self.btn_play.setIcon(icons.play_icon())
        self.btn_prev.setEnabled(False)
        self.btn_next.setEnabled(False)
        self.lb_time.setText("0:00 / 0:00")
        self.slider.setRange(0, 0)
        self.slider.set_buffered(-1)

    def _show_resume_item(self, path: str) -> None:
        """上次停在一条网络流：只摆状态，不拉流、不出提示。

        启动时就 setSource(中转地址) 有个实际代价：FFmpeg 会立刻建连接、
        拉分片表，哪怕人根本不打算接着看；而这个「试开」失败时控制台会吐
        `Error reading HTTP response`，列表明明高亮着却不播，看着像坏了。
        所以这里只把标题、时间、续播点摆出来，第一次按空格 / 双击才真拉。
        「上次停在这里 · 按空格播放」那句浮层已经去掉 —— 列表高亮和时间
        已经表达了同一件事，再弹一句反而挡画面。
        """
        self.setWindowTitle(f"{display_name(path)} — {T(CFG.title)}")
        pos = playpos.get(path)
        self._hide_empty()
        # 这一条还没开，按钮得说「播放」；上一集/下一集按列表位置给
        self.btn_play.setIcon(icons.play_icon())
        self.btn_prev.setEnabled(self.idx > 0)
        self.btn_next.setEnabled(self.idx < len(self.paths) - 1)
        self.lb_time.setText(f"{fmt_time(pos)} / 0:00" if pos > 0 else "0:00 / 0:00")
        self.slider.setRange(0, 0)
        self.slider.set_buffered(-1)
        self.slider.setToolTip("")

    def _hide_empty(self) -> None:
        if self._empty.isVisible():
            self._empty.hide()

    def _place_toast(self) -> None:
        g = self.video.geometry()
        if g.width() < 8 or g.height() < 8:
            return
        self._toast.move(
            g.x() + (g.width() - self._toast.width()) // 2,
            g.y() + max(0, g.height() - self._toast.height() - 28),
        )
        if self._empty.isVisible():
            self._empty.move(
                g.x() + (g.width() - self._empty.width()) // 2,
                g.y() + (g.height() - self._empty.height()) // 2,
            )

    # ------------------------------------------------------------ 倍速 / 进度
    def _rate_menu(self) -> None:
        m = QMenu(self)
        for r in RATES:
            a = m.addAction(f"{r:g}×")
            a.setCheckable(True)
            a.setChecked(abs(r - self._rate) < 1e-3)
            a.triggered.connect(lambda *_, rr=r: self._set_rate(rr))
        # 从按钮上方弹：控制条贴着窗口底边，往下弹会出屏。
        # exec() 收的是全局坐标，别再混一个 move() —— 两个一起用位置会飘
        g = self.btn_rate.mapToGlobal(QPoint(0, 0))
        m.exec(QPoint(g.x() - 2, g.y() - m.sizeHint().height() - 6))

    def _build_appearance_menu(self, m: QMenu) -> None:
        """填外观菜单内容。拆出来是为了能离屏验证，不必弹真菜单卡事件循环。"""
        api = self.api
        if api is None:
            return

        # 主题
        try:
            themes = api.themes()
            cur_theme = api.theme_id
        except Exception:
            themes, cur_theme = {}, ""
        if themes:
            tm = m.addMenu(T("Theme"))
            for tid, name in themes.items():
                a = tm.addAction(name)
                a.setCheckable(True)
                a.setChecked(tid == cur_theme)
                a.triggered.connect(lambda *_, t=tid: api.set_theme(t))

        # 语言（含「跟随系统」）
        try:
            langs = api.languages()
            cur_lang = api.language_id()
        except Exception:
            langs, cur_lang = {}, ""
        if langs:
            lm = m.addMenu(T("Language"))
            for code, name in langs.items():
                a = lm.addAction(name)
                a.setCheckable(True)
                a.setChecked(code == cur_lang)
                a.triggered.connect(lambda *_, c=code: api.set_language(c))

    def _appearance_menu(self) -> None:
        """在外观按钮上方弹出菜单。控制条贴底边，往下弹会出屏。"""
        if self.api is None:
            return
        m = QMenu(self)
        self._build_appearance_menu(m)
        g = self.btn_look.mapToGlobal(QPoint(0, 0))
        m.exec(QPoint(g.x() - 2, g.y() - m.sizeHint().height() - 6))

    def _restyle(self) -> None:
        """切主题后整窗重绘：控制条 / 图标 / 侧栏 / 进度条 / 标题栏。"""
        p = self._pal()
        if self.bar is not None:
            self._paint_bar(self.bar, floating=self.isFullScreen())
        # 图标：chevron 吃主题色，列表/倍速/外观的齿轮按新色重画
        from core.icons import gear_icon

        if getattr(self, "btn_prev", None) is not None:
            self.btn_prev.setIcon(icons.chevron_icon(p.icon, True))
            self.btn_next.setIcon(icons.chevron_icon(p.icon, False))
        if getattr(self, "btn_list", None) is not None:
            self.btn_list.setIcon(icons.list_icon(p.icon))
            self.btn_list.setStyleSheet(
                "QPushButton{background:transparent;border:none;"
                f"color:{p.text};font-size:12px;font-family:'Microsoft YaHei';}}"
                f"QPushButton:checked{{background:{p.hover};"
                f"color:{p.accent};border-radius:4px;}}"
                f"QPushButton:hover{{color:{p.accent};}}"
            )
        if getattr(self, "btn_rate", None) is not None:
            self.btn_rate.setStyleSheet(
                "QPushButton{background:transparent;border:none;"
                f"color:{p.text};"
                "font-size:12px;font-family:'Microsoft YaHei';}"
                f"QPushButton:hover{{color:{p.accent};}}"
            )
        if getattr(self, "btn_mode", None) is not None:
            self.btn_mode.setStyleSheet(
                "QPushButton{background:transparent;border:none;"
                f"color:{p.text};font-size:12px;font-family:'Microsoft YaHei';}}"
                f"QPushButton:hover{{color:{p.accent};}}"
            )
        if getattr(self, "btn_look", None) is not None:
            self.btn_look.setIcon(gear_icon(p.icon, 18))
        # 喇叭图标跟着主题重画，且保留当前静音态（叉 / 声波）
        if getattr(self, "btn_vol", None) is not None:
            self._sync_vol_icon()
        if getattr(self, "slider", None) is not None:
            from core import theme as th

            self.slider.set_colors(
                p.accent,
                th.mix(p.panel, p.text, 0.22),
                th.mix(p.panel, p.text, 0.45),
                p.text,
            )
        if self.panel is not None:
            self.panel.restyle(p)
        if self._toast is not None:
            self._toast.setStyleSheet(self._toast_style())
        self.update()

    def _retranslate(self) -> None:
        """切语言后刷新已建控件的文字。"""
        if getattr(self, "btn_list", None) is not None:
            self.btn_list.setText(T("List"))
            self.btn_list.setToolTip(
                T("Hide playlist (L)") if self._panel_open else T("Show playlist (L)")
            )
        if getattr(self, "btn_prev", None) is not None:
            self.btn_prev.setToolTip(T("Previous video"))
            self.btn_next.setToolTip(T("Next video"))
            self.btn_back.setToolTip(T("Back one frame"))
            self.btn_fwd.setToolTip(T("Forward one frame"))
            self.btn_play.setToolTip(T("Play / Pause (Space)"))
            self.btn_vol.setToolTip(
                T("Unmute (M)") if self.audio.isMuted() else T("Mute (M)")
            )
            self.btn_fs.setToolTip(
                T("Exit full screen (Esc)") if self.isFullScreen() else T("Full screen (F)")
            )
        if getattr(self, "btn_rate", None) is not None:
            self.btn_rate.setToolTip(T("Playback speed ([ / ])"))
        if getattr(self, "btn_look", None) is not None:
            self.btn_look.setToolTip(T("Appearance"))
        self._sync_mode()
        if self.panel is not None:
            self.panel.retranslate()
        if self._empty is not None and not self.paths:
            self._empty.setText(self._empty_text())

    def _set_rate(self, r: float) -> None:
        self._rate = r
        self.player.setPlaybackRate(r)
        self.btn_rate.setText(f"{r:g}×")
        # 存进设置：看短剧的人常年 1.5x，下次开窗不该又回到 1.0
        S.update(player_rate=r)
        self._say(T("Playback speed {rate}×").format(rate=f"{r:g}"))

    def _cycle_rate(self, step: int) -> None:
        try:
            i = RATES.index(self._rate)
        except ValueError:
            i = RATES.index(1.0)
        self._set_rate(RATES[max(0, min(len(RATES) - 1, i + step))])

    def _save_pos(self) -> None:
        if not self.paths:
            return
        # Stopped 状态下 position() 恒为 0（stop 会归零），这时候记等于
        # 把「看过一半」擦成「没看过」。关窗前那次保存发生在 stop() 之前，
        # 所以不会被这条挡住
        if self.player.playbackState() == QMediaPlayer.StoppedState:
            return
        dur = self.player.duration()
        if dur > 0:
            playpos.put(self.paths[self.idx], self.player.position(), dur)
        playpos.flush()

    def _drop_pos(self) -> None:
        if self.paths:
            playpos.drop(self.paths[self.idx])
            playpos.flush()

    def _sync_play(self) -> None:
        if self._ended:
            icon = icons.replay_icon()
        elif self.player.playbackState() == QMediaPlayer.PlayingState:
            icon = icons.pause_icon()
        else:
            icon = icons.play_icon()
        self.btn_play.setIcon(icon)
        # 进度定时器只在真正播放时跑：暂停时 position 不动，
        # 写下去也是同一个数，白耗 IO
        state = self.player.playbackState()
        if state == QMediaPlayer.PlayingState:
            if not self._pos_timer.isActive():
                self._pos_timer.start()
        else:
            self._pos_timer.stop()
            # 只在「暂停」时补记一次。Stopped 绝对不能记 —— stop() 会把
            # position 归零，而且换片时 setSource 也会先停一下：那一下
            # 记下去就是把 0 或者旧片的位置写进新片的记录里（踩过）
            if state == QMediaPlayer.PausedState:
                self._save_pos()

    def _seek_start(self) -> None:
        self._seeking = True

    def _seek_drag(self, v: int) -> None:
        self.lb_time.setText(f"{fmt_time(v)} / {fmt_time(self.player.duration())}")

    def _seek_done(self) -> None:
        self._seeking = False
        self._cancel_resume()
        self.player.setPosition(self.slider.value())

    def _restart(self) -> None:
        """回到开头，顺手把「上次看到哪」清掉 —— 用户点了 Home 就是
        明确要重新看，下次打开不该又跳回半路。"""
        self._cancel_resume()
        self._ended = False
        self.player.setPosition(0)
        self._drop_pos()
        self._sync_play()
        self._say(T("From the beginning"))

    # ------------------------------------------------------------ 窗口几何
    def _restore_geometry(self) -> None:
        cfg = S.load()
        w = max(660, int(cfg.get("win_w") or 1000))
        h = max(380, int(cfg.get("win_h") or 640))
        self.resize(w, h)
        x, y = int(cfg.get("win_x")), int(cfg.get("win_y"))
        if x < 0 or y < 0:
            return      # 没记过位置：交给 show 时居中
        if any(s.availableGeometry().contains(QPoint(x, y))
               for s in QGuiApplication.screens()):
            self.move(x, y)
            return
        # 屏幕换过 / 副屏拔了 → 夹回主屏可见范围
        g = QGuiApplication.primaryScreen().availableGeometry()
        self.move(min(max(x, g.left() - 200), g.right() - 240),
                  min(max(y, g.top()), g.bottom() - 160))

    def _save_geometry(self) -> None:
        g = self.geometry()
        S.update(win_x=g.x(), win_y=g.y(), win_w=g.width(), win_h=g.height())

    def _center_on_screen(self) -> None:
        """按外框居中（move 摆的是客户区，用客户区算会偏下十几像素）。"""
        scr = QGuiApplication.screenAt(self.pos()) or QGuiApplication.primaryScreen()
        if scr is None:
            return
        g = scr.availableGeometry()
        fg = self.frameGeometry()
        self.move(g.left() + (g.width() - fg.width()) // 2,
                  g.top() + (g.height() - fg.height()) // 2)

    # ------------------------------------------------------------ 输入
    def eventFilter(self, obj, e) -> bool:
        # 画面上的鼠标：单击 toggle（延迟到确定不是双击），双击切全屏
        if obj is self.video:
            if e.type() == QEvent.MouseMove:
                self._wake_fs()
                return False
            if e.type() == QEvent.MouseButtonPress:
                self._wake_fs()
                return False
            if e.type() == QEvent.MouseButtonDblClick:
                self._click_timer.stop()
                self.toggle_full()
                return True
            if e.type() == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
                self._click_timer.start()
                return True
        return super().eventFilter(obj, e)

    def mouseMoveEvent(self, e) -> None:
        self._wake_fs()
        super().mouseMoveEvent(e)

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        good = collect_videos(paths)
        if not good:
            self._say(T("No playable video in what you dropped"))
            return
        e.acceptProposedAction()
        # 一律追加：现在是媒体库，拖个文件夹进来就把整库换掉，用户分好的类、
        # 起好的名字全没了。要清空请用右键「清空列表」
        if self.paths:
            self.set_paths(self.paths + good, len(self.paths))
        else:
            self.set_paths(good, 0)

    def keyPressEvent(self, e) -> None:
        k = e.key()
        self._wake_fs()        # 全屏里按任何键都先把控制条露出来
        if k == Qt.Key_Space:
            self.toggle()
        elif k == Qt.Key_Left:
            self._seek_by(-STEP_MS)
        elif k == Qt.Key_Right:
            self._seek_by(STEP_MS)
        elif k == Qt.Key_Up:
            self.vol.setValue(min(100, self.vol.value() + VOL_STEP))
        elif k == Qt.Key_Down:
            self.vol.setValue(max(0, self.vol.value() - VOL_STEP))
        elif k == Qt.Key_M:
            self.toggle_mute()
        elif k == Qt.Key_BracketLeft:
            self._cycle_rate(-1)
        elif k == Qt.Key_BracketRight:
            self._cycle_rate(1)
        elif k == Qt.Key_Home:
            self._restart()
        elif k == Qt.Key_E and (e.modifiers() & Qt.ControlModifier):
            self.take_frame()
        elif k == Qt.Key_O and (e.modifiers() & Qt.ControlModifier):
            self.open_files()
        elif k == Qt.Key_U and (e.modifiers() & Qt.ControlModifier):
            self.open_url()
        elif k == Qt.Key_PageUp:
            self._step(-1)
        elif k == Qt.Key_PageDown:
            self._step(1)
        elif k == Qt.Key_L:
            self._toggle_panel()
        elif k == Qt.Key_Delete:
            if self.panel is not None:
                self.panel.remove_selected()
        elif k in (Qt.Key_F, Qt.Key_F11):
            self.toggle_full()
        elif k == Qt.Key_Escape:
            if self.isFullScreen():
                self.toggle_full()
            else:
                self.close()
        else:
            super().keyPressEvent(e)
            return
        e.accept()

    def closeEvent(self, e) -> None:
        # 关窗前把手里的进度落盘（定时器最多差了 15 秒，最后这一段别丢）
        self._pos_timer.stop()
        self._save_pos()
        playpos.flush()
        self._save_geometry()
        # 列表、停在哪一集、播放模式一起记住：下次开还是这一摊
        self._save_list()
        if self.panel is not None:
            self.panel.shutdown()
        self._proxy_stop()
        # 还有几条在等着延迟关：窗口没了就一起收掉，别把端口挂到进程退出
        for px in list(self._retiring):
            self._hard_stop(px)
        self._retiring.clear()
        # 释放解码器：不 stop 的话后台还在跑，句柄也占着文件
        self.player.stop()
        self.player.setSource(QUrl())
        # 浮层是独立顶层窗，不随父窗销毁；关窗时一起收掉
        if self._fs_host is not None:
            self._fs_host.close()
            self._fs_host.deleteLater()
            self._fs_host = None
        super().closeEvent(e)
        if self.quit_on_close:
            # 播放器 app 只有一个窗口：关掉它就是退出，别留个空进程
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                app.quit()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        QTimer.singleShot(0, self._place_toast)   # 首帧布局落定后再摆浮层
        if not self._centered_once:
            self._centered_once = True
            if S.load().get("win_x") < 0:
                self._center_on_screen()
                QTimer.singleShot(0, self._center_on_screen)
        # 焦点必须落在窗口上：控制条按钮全是 NoFocus，键盘事件才走到
        # keyPressEvent；不设的话空格、方向键会被系统当成「没处理」
        self.setFocus()

    def _fit_bar(self) -> None:
        """控制条空间不够时收起次要按钮，保住进度条至少 140px。

        加外观按钮后按钮总宽逼近 700px，1000px 窗口列表一占就把进度条
        挤到 40px —— 已播那截整个被手柄盖住，等于进度条废了。逐帧有
        `,` / `.` 快捷键，窄窗时收起不丢功能。
        音量条不收：静音按钮只能开关声，不能调大小，收了就等于没法调音量。
        窄窗时把音量条缩短，占的那点宽度让给进度条。
        """
        if self.bar is None:
            return
        need = 140
        # 用固定尺寸算，不看实时 width —— 隐藏后 width 变 0，下次会误判成
        # 「宽够了」又显示出来，来回抖。按钮尺寸在 _build_bar 里都写死了。
        fixed = 46 + 34 * 5 + 40 + 46 + 34 + 46 + 34 + 116 + 8 * 13 + 20
        tight = self.bar.width() - fixed < need

        for b in (getattr(self, "btn_back", None), getattr(self, "btn_fwd", None)):
            if b is not None:
                b.setVisible(not tight)
        if getattr(self, "vol", None) is not None:
            # 不隐藏，只缩短；任何宽度下都留着可拖的音量条
            self.vol.setVisible(True)
            self.vol.setFixedWidth(34 if tight else 64)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        # 提示条 / 空窗提示是绝对定位的浮层，窗口一缩放就得跟着重新摆
        self._place_toast()
        self._fit_bar()
