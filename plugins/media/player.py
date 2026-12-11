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
    F / 双击画面          全屏、退出全屏
    Esc                  退出全屏；不在全屏就关窗
    ‹ › / PgUp PgDn      上一个 / 下一个视频
    L                     收起 / 展开左侧列表（只有播放器 app 有列表）
    Delete               从列表里去掉选中项（不删文件）
    ◀| |▶ 底栏按钮        逐帧挪一格

进度会记：关窗、切集、播放中每 15 秒各落一次盘（playpos.py），下次打开
同一个文件接着放；已经看到末尾的（剩不到 25 秒）当成看完，下次从头。

播放列表（list_panel=True 时才有）：左侧一列，拖文件夹进来整批替换，
拖文件进来追加；双击即播，播完按播放模式接下一集。列表本身存在
plist.json，关掉重开还在，停在同一集。

只播本地文件**和 http(s)/rtsp 链接**：m3u8（HLS）交给 Qt 自带的 FFmpeg
后端直接拉，本地的切片目录和 http VOD 都验过。需要 Referer/UA 的防盗链源
得靠 hls.py 的本地中转，那还没做 —— Qt 给不了请求头，直连必然 403。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMenu, QMessageBox,
    QPushButton, QSlider, QVBoxLayout, QWidget,
)

from core.config import CFG
from core.i18n import T
from core.mediafile import display_name, fmt_time, is_url, is_video
from core.paths import log

from . import icons
from . import playpos
from . import plist
from . import settings as S
from .playlist import PANEL_W, PlaylistPanel, sort_paths

STEP_MS = 5000          # ← → 一次跳几秒
VOL_STEP = 5
DEFAULT_VOL = 60
FALLBACK_FRAME_MS = 33  # 帧率读不到时按 30fps 估，只影响逐帧步长
SAY_MS = 2600           # 画面提示条挂多久
SAVE_POS_MS = playpos.SAVE_EVERY_MS   # 播放中多久落一次进度
RESUME_TRIES = 8        # 续播最多重发几次 seek（每次间隔 150ms ≈ 追 1.2 秒）
RESUME_RETRY_MS = 150
MIN_W = 660             # 控制条能塞下的最小宽度（再加列表宽度）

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
        self.paths = [p for p in (paths or []) if _playable(p)]
        if self.list_panel:
            self.paths = sort_paths(self.paths)
            self.idx = self.paths.index(_want) if _want in self.paths else 0
        else:
            self.idx = max(0, min(index, len(self.paths) - 1)) if self.paths else 0
        self._seeking = False       # 拖进度条时别让 positionChanged 抢方向盘
        self._ended = False         # 播完了：按钮换成「重播」
        # 取帧：QVideoWidget 的 sink 自己留着最近一帧（videoFrame()），
        # 抬手就能读，不用每帧再 toImage 拷一份 —— 播放时零额外开销
        self._fresh = False         # 当前这帧是不是本片的（切集后先置 False）
        self._hinted = False        # 本片是否已经提示过「Ctrl+E 取帧」
        self._frame_rate = 0.0      # 元数据里的帧率，读不到就 0（按 30fps 估）
        self._frame_ms = FALLBACK_FRAME_MS
        # 续播：duration 还没出来时 setPosition 会被后端丢掉（那时它还不知道
        # 片长），先记着目标，等 durationChanged 再落地
        self._resume_plan = 0
        self._resume_try = 0        # 正在追的目标；落地后清 0
        self._resume_left = 0       # 还能追几次，别无限重发
        # 防盗链中转：直连被拒时起一个 127.0.0.1 的小代理再试一次
        self._proxy = None
        self._proxy_tried = False   # 这个源已经试过中转了，别再试第二回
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
        self._panel_open = bool(cfg.get("panel_open", True))
        # 上次的列表：只有播放器 app 自己开的那扇窗才恢复。从图库点进来的
        # 窗口列表由调用方给，恢复一份「上次的」会把这次要看的片子顶掉
        if self.list_panel and not self.paths:
            last = plist.load()
            if last["items"]:
                self.paths = last["items"]
                self.idx = last["idx"]
                self._mode = last["mode"]
                self._restored = True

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

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(self._volume / 100.0)
        # 倍速在 setSource 前后设都行，但必须每片都设：换 source 后
        # playbackRate 会被后端重置回 1.0（Qt 6 的行为）
        self.player.setPlaybackRate(self._rate)

        self.video = QVideoWidget(self)
        self.video.setFocusPolicy(Qt.NoFocus)   # 键盘全给窗口，空格才按得动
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
        self._toast.setStyleSheet(
            "QLabel#vtoast{background:rgba(12,12,16,205);color:#EDEDF4;"
            "border-radius:8px;padding:7px 14px;font-size:12px;"
            "font-family:'Microsoft YaHei';}"
        )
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
            self.panel.activated.connect(self._play_index)
            self.panel.add_requested.connect(self.open_files)
            self.panel.url_requested.connect(self.open_url)
            self.panel.remove_requested.connect(self._remove_indexes)
            self.panel.clear_requested.connect(self._clear_list)
            root.addWidget(self.panel)
        stage = QVBoxLayout()
        stage.setContentsMargins(0, 0, 0, 0)
        stage.setSpacing(0)
        stage.addWidget(self.video, 1)
        stage.addWidget(self._build_bar())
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
            self.panel.set_items(self.paths, self.idx)
        self._apply_min_width()

        if self.paths:
            # 恢复出来的那块不自动出声（可能只是打开看一眼），画面停在
            # 续播点，给一句提示；调用方指定要播的片子才自动播
            self._load(self.idx, autoplay=not self._restored)
            if self._restored:
                self._say(T("Resume where you left off · Space to play"))
        else:
            self._show_empty()

    # ------------------------------------------------------------ 控制条
    def _build_bar(self) -> QWidget:
        bar = QWidget(self)
        bar.setObjectName("vbar")
        bar.setFixedHeight(56)
        h = QHBoxLayout(bar)
        h.setContentsMargins(10, 0, 10, 0)
        h.setSpacing(8)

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

        self.slider = QSlider(Qt.Horizontal, bar)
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

        self.btn_vol = self._btn(icons.volume_icon(), T("Mute (M)"))
        self.btn_vol.clicked.connect(self.toggle_mute)
        h.addWidget(self.btn_vol)

        self.vol = QSlider(Qt.Horizontal, bar)
        self.vol.setObjectName("vvol")
        self.vol.setFixedWidth(64)
        self.vol.setRange(0, 100)
        self.vol.setValue(self._volume)
        self.vol.setFocusPolicy(Qt.NoFocus)
        self.vol.valueChanged.connect(self._set_volume)
        h.addWidget(self.vol)

        self.btn_fs = self._btn(icons.fullscreen_icon(), T("Full screen (F)"))
        self.btn_fs.clicked.connect(self.toggle_full)
        h.addWidget(self.btn_fs)

        # 播放模式 / 列表开关只有带列表的窗口才有（播放器 app）。
        # 模式用文字按钮，理由同倍速：「顺序 / 循环 / 单集」三个词比任何
        # 循环图标都好认，不用点开也知道当前是什么
        self.btn_mode = None
        self.btn_list = None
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

            self.btn_list = self._btn(icons.list_icon(), T("Playlist (L)"))
            self.btn_list.clicked.connect(lambda *_: self._toggle_panel())
            h.addWidget(self.btn_list)

        self._paint_bar(bar)
        return bar

    def _paint_bar(self, bar: QWidget) -> None:
        """控制条现取主题色。只给这一块设样式 —— 窗口级 setStyleSheet 会把
        壳的全局样式顶掉，顶栏/按钮全变系统灰（看图窗踩过这个坑）。"""
        p = self._pal()
        bar.setStyleSheet(
            f"#vbar{{background:{p.panel};border-top:1px solid {p.line};}}"
            f"#vbar QLabel#vtime{{color:{p.muted};font-size:12px;"
            "font-family:'Microsoft YaHei';min-width:72px;}"
            f"QSlider#vseek::groove:horizontal{{height:4px;background:{p.line};"
            "border-radius:2px;}"
            f"QSlider#vseek::sub-page:horizontal{{background:{p.accent};"
            "border-radius:2px;}"
            f"QSlider#vseek::handle:horizontal{{width:12px;height:12px;"
            f"margin:-4px 0;border-radius:6px;background:{p.text};}}"
            f"QSlider#vvol::groove:horizontal{{height:3px;background:{p.line};"
            "border-radius:2px;}"
            f"QSlider#vvol::sub-page:horizontal{{background:{p.muted};"
            "border-radius:2px;}"
            f"QSlider#vvol::handle:horizontal{{width:10px;height:10px;"
            f"margin:-4px 0;border-radius:5px;background:{p.text};}}"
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
        `第10集` 不该跑到 `第2集` 前面."""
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
            good = sort_paths(good)
            i = good.index(want) if want in good else 0
        else:
            i = max(0, min(index, len(good) - 1)) if good else 0
        # 换 paths 之前先把上一段的进度记下来：换完再记，file/时长/位置
        # 三者对不上，会把旧片的位置写到新片头上
        self._save_pos()
        self.paths = good
        self.idx = i
        self._restored = False
        if self.panel is not None:
            self.panel.set_items(good, i)
        self._save_list()
        self._load(i, autoplay=True, save_prev=False)

    def _load(self, i: int, autoplay: bool = True, save_prev: bool = True) -> None:
        if not self.paths:
            self._show_empty()
            return
        # 先把上一段的进度记下来：这会儿 self.idx 还指着旧片，
        # 等下面改完 idx，存的就是新片的位置了（0）—— 等于白丢
        if save_prev:
            self._save_pos()
        # 换片就收掉上一条流的中转：它绑着一个端口、还挂着预读线程
        self._proxy_stop()
        self._proxy_tried = False
        self.idx = max(0, min(i, len(self.paths) - 1))
        p = self.paths[self.idx]
        self._ended = False
        # 换片就把上一段的最后一帧作废：新片还没出画面时按 Ctrl+E，
        # 必须说「还没有画面」，而不是把上一个视频的尾巴存下来
        self._fresh = False
        self._hinted = False
        self._frame_rate = 0.0
        self._frame_ms = FALLBACK_FRAME_MS
        self._resume_plan = playpos.get(p)
        self._resume_try = 0
        self._resume_left = 0
        self.slider.setValue(0)
        self.lb_time.setText("0:00 / 0:00")
        self.setWindowTitle(f"{display_name(p)} — {T(CFG.title)}")
        # 本地文件转 file:// URL；http(s) / rtsp 原样交给 FFmpeg 后端去拉
        src = QUrl(p) if is_url(p) else QUrl.fromLocalFile(os.path.abspath(p))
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
        self._save_list()

    def _step(self, delta: int) -> None:
        if len(self.paths) < 2:
            return
        self._load(self.idx + delta, autoplay=True)

    # ------------------------------------------------------------ 播放列表
    def _play_index(self, i: int) -> None:
        """列表里点了一行 / 按了回车。"""
        if not (0 <= i < len(self.paths)):
            return
        if i == self.idx and self.player.playbackState() != QMediaPlayer.StoppedState:
            # 点正在播的那一行 = 播放 / 暂停，跟点画面一致
            self.toggle()
            return
        self._load(i, autoplay=True)

    def _apply_min_width(self) -> None:
        # 用 _panel_open 而不是 panel.isVisible()：窗口还没 show() 的时候
        # 子控件的 isVisible() 恒为 False，会把列表宽度漏掉
        w = MIN_W + (PANEL_W if self.panel is not None and self._panel_open else 0)
        self.setMinimumSize(w, 380)

    def _toggle_panel(self) -> None:
        if self.panel is None:
            return
        show = not self._panel_open
        self._panel_open = show
        self.panel.setVisible(show)
        self._apply_min_width()
        S.update(panel_open=show)
        self._say(T("Playlist shown") if show else T("Playlist hidden"))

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
            plist.clear()
            return
        plist.save(self.paths, self.idx, self._mode)

    def _remove_indexes(self, rows) -> None:
        """从列表里去掉几行。只动列表，不碰磁盘上的文件。"""
        if not self.paths:
            return
        drop = set()
        for r in rows or []:
            try:
                drop.add(int(r))
            except (TypeError, ValueError):
                continue
        if not drop:
            return
        cur = self.paths[self.idx] if self.idx < len(self.paths) else ""
        keep = [p for i, p in enumerate(self.paths) if i not in drop]
        self._save_pos()            # 按旧列表记下当前进度，再动列表
        if not keep:
            self._stop_and_clear()
            return
        if cur in keep:
            # 删的是别的行：正在播的那一段原样放着，一秒都不该断
            self.paths = keep
            self.idx = keep.index(cur)
            if self.panel is not None:
                self.panel.set_items(self.paths, self.idx)
            self._save_list()
            return
        # 删掉的正是正在播的那集：顶上来的那一集接着播
        self.player.stop()
        nxt = min(min(drop), len(keep) - 1)
        self.paths = keep
        self.idx = nxt
        if self.panel is not None:
            self.panel.set_items(self.paths, self.idx)
        self._load(nxt, autoplay=True, save_prev=False)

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
        if self.panel is not None:
            self.panel.set_items([], -1)
        self._show_empty()
        self._save_list()

    def toggle(self) -> None:
        if not self.paths:
            self.open_files()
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

        Qt 只能把 URL 原样交给 FFmpeg 后端，给不了 Referer/UA —— 需要防盗链
        的站会直接 403，那种要走 hls.py 的本地中转（还没做）。
        """
        clip = (QGuiApplication.clipboard().text() or "").strip()
        text, ok = QInputDialog.getText(
            self, T("Open URL"), T("Video or m3u8 address:"),
            text=clip if is_url(clip) else "",
        )
        if not ok:
            return
        url = (text or "").strip()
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

    def toggle_mute(self) -> None:
        muted = not self.audio.isMuted()
        self.audio.setMuted(muted)
        self.btn_vol.setIcon(icons.volume_icon("#E6E6F0", muted))
        self.btn_vol.setToolTip(T("Unmute (M)") if muted else T("Mute (M)"))

    def _set_volume(self, v: int) -> None:
        self.audio.setVolume(v / 100.0)
        # 拖到 0 顺手静音图标，拉回来还原（和系统音量条的直觉一致）
        if v == 0 and not self.audio.isMuted():
            self.audio.setMuted(True)
            self.btn_vol.setIcon(icons.volume_icon("#E6E6F0", True))
        elif v > 0 and self.audio.isMuted():
            self.audio.setMuted(False)
            self.btn_vol.setIcon(icons.volume_icon("#E6E6F0", False))
        if v != self._volume:
            self._volume = v
            S.update(player_volume=v)

    def toggle_full(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.btn_fs.setIcon(icons.fullscreen_icon())
        else:
            self.showFullScreen()
            self.btn_fs.setIcon(icons.fullscreen_icon(exit_=True))
        self.btn_fs.setToolTip(
            T("Exit full screen (Esc)") if self.isFullScreen() else T("Full screen (F)")
        )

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
        # 续播在这里落地：setSource 那一刻后端还不知道片长，那时 seek 会被忽略
        if self._resume_plan:
            plan, self._resume_plan = self._resume_plan, 0
            if 0 < plan < ms:
                self._say(T("Resumed at {pos} · Home to start over").format(
                    pos=fmt_time(plan)))
                # 续播的片子说明之前看过，别再让「Ctrl+E 取帧」的首次提示
                # 把这句话顶掉（第一帧一到就会说一次）
                self._hinted = True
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

    def _proxy_stop(self) -> None:
        px, self._proxy = self._proxy, None
        if px is not None:
            try:
                px.stop()
            except Exception:
                pass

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
        self.player.setSource(QUrl(self._proxy.wrap(p)))
        self.player.setPlaybackRate(self._rate)
        self.player.play()
        return True

    def _on_frame(self, frame) -> None:
        """sink 每次出帧都经过这里。帧本体不用存 —— 取帧时向 sink 现要。"""
        if not frame.isValid():
            return
        self._fresh = True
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

        QVideoFrame 的缓冲是复用的，toImage() 出来的是独立 QImage，可以安心存盘。
        """
        if not self._fresh or self._sink is None:
            return None
        try:
            f = self._sink.videoFrame()
        except Exception:
            return None
        if f is None or not f.isValid():
            return None
        return f.toImage()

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

    def _show_empty(self) -> None:
        self._empty.setText(
            T("Drop a video here · Ctrl+O opens a file · Ctrl+U opens a link")
        )
        self._empty.adjustSize()
        self._place_toast()
        self._empty.show()
        self._empty.raise_()
        self.setWindowTitle(T(CFG.title))
        self.btn_play.setIcon(icons.play_icon())
        self.btn_prev.setEnabled(False)
        self.btn_next.setEnabled(False)
        self.lb_time.setText("0:00 / 0:00")
        self.slider.setRange(0, 0)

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
            if e.type() == QEvent.MouseButtonDblClick:
                self._click_timer.stop()
                self.toggle_full()
                return True
            if e.type() == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
                self._click_timer.start()
                return True
        return super().eventFilter(obj, e)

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
        # 拖文件夹进来 = 「播这个文件夹」，整批换掉（顺手自然排序）；
        # 拖几个文件 = 追加到现有列表后面
        if self.list_panel and any(os.path.isdir(p) for p in paths):
            self.set_paths(sort_paths(good), 0)
        elif self.paths:
            self.set_paths(self.paths + good, len(self.paths))
        else:
            self.set_paths(good, 0)

    def keyPressEvent(self, e) -> None:
        k = e.key()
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
        # 释放解码器：不 stop 的话后台还在跑，句柄也占着文件
        self.player.stop()
        self.player.setSource(QUrl())
        super().closeEvent(e)
        if self.quit_on_close:
            # 播放器 app 只有一个窗口：关掉它就是退出，别留个空进程
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                app.quit()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if not self._centered_once:
            self._centered_once = True
            if S.load().get("win_x") < 0:
                self._center_on_screen()
                QTimer.singleShot(0, self._center_on_screen)
        # 焦点必须落在窗口上：控制条按钮全是 NoFocus，键盘事件才走到
        # keyPressEvent；不设的话空格、方向键会被系统当成「没处理」
        self.setFocus()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        # 提示条 / 空窗提示是绝对定位的浮层，窗口一缩放就得跟着重新摆
        self._place_toast()
