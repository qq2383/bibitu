# -*- coding: utf-8 -*-
"""本地视频播放。不联网、不转码，Qt 的 QMediaPlayer 直接吃解码器。

为什么单独一扇窗而不是塞进看图窗：视频要的是「播放器骨架」—— 进度条、
播放态、音量、全屏，看图窗那套标注工具一个都用不上；硬塞进去两边都别扭。

交互按最常见的播放器来（双击图库里的视频就是播，不用先选播放器）：

    Space / 点画面        播放、暂停
    ← →                  后退、前进 5 秒
    Ctrl+E               取这一帧：存成 PNG 进存档目录，顺手打开标注
    ↑ ↓                  音量 ±5
    M                    静音
    F / 双击画面          全屏、退出全屏
    Esc                  退出全屏；不在全屏就关窗
    ‹ ›                  同目录上一个 / 下一个视频
    ◀| |▶ 底栏按钮        逐帧挪一格（取帧前用它对准画面）

只播本地文件：m3u8 那种网络流要另配中转和缓存，跟「简单视频播放」是两件事，
不做半成品。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget,
)

from core.config import CFG
from core.i18n import T

from . import icons
from . import naming
from . import settings as S
from .media import is_video

STEP_MS = 5000          # ← → 一次跳几秒
VOL_STEP = 5
DEFAULT_VOL = 60
FALLBACK_FRAME_MS = 33  # 帧率读不到时按 30fps 估，只影响逐帧步长
SAY_MS = 2600           # 画面提示条挂多久


class VideoWindow(QWidget):
    """一扇窗播一段（同目录的视频一起进来，用 ‹ › 翻）。"""

    def __init__(self, paths, api=None, index: int = 0, parent=None) -> None:
        super().__init__(parent, Qt.Window)
        self.api = api
        self.paths = [p for p in paths if os.path.isfile(p)]
        self.idx = max(0, min(index, len(self.paths) - 1)) if self.paths else 0
        self._seeking = False       # 拖进度条时别让 positionChanged 抢方向盘
        self._ended = False         # 播完了：按钮换成「重播」
        # 取帧：QVideoWidget 的 sink 自己留着最近一帧（videoFrame()），
        # 抬手就能读，不用每帧再 toImage 拷一份 —— 播放时零额外开销
        self._fresh = False         # 当前这帧是不是本片的（切集后先置 False）
        self._hinted = False        # 本片是否已经提示过「Ctrl+E 取帧」
        self._frame_rate = 0.0      # 元数据里的帧率，读不到就 0（按 30fps 估）
        self._frame_ms = FALLBACK_FRAME_MS

        self.setObjectName("main")
        # 600 是控制条的下限：再窄下去进度条会被挤到十几像素，拖不动
        self.setMinimumSize(600, 360)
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

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(DEFAULT_VOL / 100.0)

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

        # 单击画面 = 播放/暂停，双击 = 全屏。两者会连着来（双击也发单击），
        # 所以单击压在 220ms 的定时器里：这段时间内来了第二击就只当双击
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(220)
        self._click_timer.timeout.connect(self.toggle)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self.video, 1)
        v.addWidget(self._build_bar())

        self.player.positionChanged.connect(self._on_pos)
        self.player.durationChanged.connect(self._on_dur)
        self.player.playbackStateChanged.connect(lambda *_: self._sync_play())
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.metaDataChanged.connect(self._read_rate)
        self.player.errorOccurred.connect(self._on_error)

        scr = QGuiApplication.primaryScreen().availableGeometry()
        w = min(1000, int(scr.width() * 0.7))
        h = min(640, int(scr.height() * 0.7))
        self.resize(w, h)

        self._load(self.idx, autoplay=True)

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

        # 取帧放在时间右一边：看完画面、停准了再点，顺手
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
        self.vol.setValue(DEFAULT_VOL)
        self.vol.setFocusPolicy(Qt.NoFocus)
        self.vol.valueChanged.connect(self._set_volume)
        h.addWidget(self.vol)

        self.btn_fs = self._btn(icons.fullscreen_icon(), T("Full screen (F)"))
        self.btn_fs.clicked.connect(self.toggle_full)
        h.addWidget(self.btn_fs)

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
        self.paths = [p for p in paths if os.path.isfile(p)]
        self.idx = max(0, min(index, len(self.paths) - 1)) if self.paths else 0
        self._load(self.idx, autoplay=True)

    def _load(self, i: int, autoplay: bool = True) -> None:
        if not self.paths:
            return
        self.idx = max(0, min(i, len(self.paths) - 1))
        p = self.paths[self.idx]
        self._ended = False
        # 换片就把上一段的最后一帧作废：新片还没出画面时按 Ctrl+E，
        # 必须说「还没有画面」，而不是把上一个视频的尾巴存下来
        self._fresh = False
        self._hinted = False
        self._frame_rate = 0.0
        self._frame_ms = FALLBACK_FRAME_MS
        self.slider.setValue(0)
        self.lb_time.setText("0:00 / 0:00")
        self.setWindowTitle(f"{os.path.basename(p)} — {T(CFG.title)}")
        self.player.setSource(QUrl.fromLocalFile(os.path.abspath(p)))
        self.btn_prev.setEnabled(self.idx > 0)
        self.btn_next.setEnabled(self.idx < len(self.paths) - 1)
        if autoplay:
            self.player.play()
        self._sync_play()

    def _step(self, delta: int) -> None:
        if len(self.paths) < 2:
            return
        self._load(self.idx + delta, autoplay=True)

    def toggle(self) -> None:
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
        """当前帧 → PNG 存进存档目录 → 打开标注窗口。

        「自动进图库」不用额外做什么：图库扫的就是存档目录，文件一落地，
        下次刷新就在里面。
        """
        img = self._current_image()
        if img is None or img.isNull():
            self._say(T("No frame yet — wait until the video plays"))
            return
        try:
            folder = S.ensure_save_dir()
            title = ""
            if self.paths:
                title = os.path.splitext(os.path.basename(self.paths[self.idx]))[0]
            tpl = S.load().get("filename_template") or naming.DEFAULT_TEMPLATE
            path = naming.unique_path(folder, tpl, ".png", title=title)
            if not img.save(path, "PNG"):
                self._say(T("Save failed: cannot write to the archive folder"))
                return
        except Exception as e:
            self._say(T("Frame grab failed: {err}").format(err=e))
            return

        self._say(T("Frame grabbed → {name} (opened for annotation)").format(
            name=os.path.basename(path)))
        # 图库页开着的话把新帧带进去 —— 和截图存档走同一套刷新，
        # 否则用户回到图库看不到刚取的那张，会以为没存住
        try:
            from . import plugin

            if plugin._gallery is not None:
                plugin._gallery.refresh()
        except Exception:
            pass
        try:
            from .viewer import open_paths

            open_paths([path], self.api, edit=True)
        except Exception as e:
            # 图已经存住了，只是标注窗没起来 —— 分开说，别让人以为取帧失败
            self._say(T("Frame saved, but the annotation window would not "
                        "open: {err}").format(err=e))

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
            f"{self._fmt(ms)} / {self._fmt(self.player.duration())}"
        )

    def _on_dur(self, ms: int) -> None:
        self.slider.setRange(0, max(0, ms))

    def _on_status(self, status) -> None:
        if status == QMediaPlayer.EndOfMedia:
            self._ended = True
            self._sync_play()
        elif status == QMediaPlayer.InvalidMedia:
            self.setWindowTitle(T("Cannot play this video"))

    def _on_error(self, err, msg: str) -> None:
        if err == QMediaPlayer.NoError:
            return
        # 只改标题：错误串是解码器原文（长英文），塞进时间标签会把控制条撑变形
        self.setWindowTitle(T("Cannot play this video"))

    def _on_frame(self, frame) -> None:
        """sink 每次出帧都经过这里。帧本体不用存 —— 取帧时向 sink 现要。"""
        if not frame.isValid():
            return
        self._fresh = True
        if not self._frame_rate:
            self._read_rate()
        if not self._hinted:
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

    def _place_toast(self) -> None:
        g = self.video.geometry()
        if g.width() < 8 or g.height() < 8:
            return
        self._toast.move(
            g.x() + (g.width() - self._toast.width()) // 2,
            g.y() + max(0, g.height() - self._toast.height() - 28),
        )

    def _sync_play(self) -> None:
        if self._ended:
            icon = icons.replay_icon()
        elif self.player.playbackState() == QMediaPlayer.PlayingState:
            icon = icons.pause_icon()
        else:
            icon = icons.play_icon()
        self.btn_play.setIcon(icon)

    def _seek_start(self) -> None:
        self._seeking = True

    def _seek_drag(self, v: int) -> None:
        self.lb_time.setText(f"{self._fmt(v)} / {self._fmt(self.player.duration())}")

    def _seek_done(self) -> None:
        self._seeking = False
        self.player.setPosition(self.slider.value())

    @staticmethod
    def _fmt(ms: int) -> str:
        from .media import fmt_time

        return fmt_time(ms)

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
        elif k == Qt.Key_E and (e.modifiers() & Qt.ControlModifier):
            self.take_frame()
        elif k == Qt.Key_PageUp:
            self._step(-1)
        elif k == Qt.Key_PageDown:
            self._step(1)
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
        # 释放解码器：不 stop 的话后台还在跑，句柄也占着文件
        self.player.stop()
        self.player.setSource(QUrl())
        super().closeEvent(e)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        # 焦点必须落在窗口上：控制条按钮全是 NoFocus，键盘事件才走到
        # keyPressEvent；不设的话空格、方向键会被系统当成「没处理」
        self.setFocus()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        # 提示条是绝对定位的浮层，窗口一缩放就得跟着重新摆
        self._place_toast()


# ---------------------------------------------------------------- 入口
_WIN = None


def _forget(_=None) -> None:
    global _WIN
    _WIN = None


def open_video(paths, api=None, index: int = 0) -> int:
    """打开一组本地视频，返回收进来的个数。只认本地文件（网络流不支持）。"""
    global _WIN
    good = [os.path.abspath(p) for p in paths if is_video(p) and os.path.isfile(p)]
    if not good:
        return 0

    if _WIN is not None:
        try:
            _WIN.set_paths(good, index)
            _WIN.show()
            _WIN.raise_()
            _WIN.activateWindow()
            return len(good)
        except RuntimeError:
            _WIN = None

    win = VideoWindow(good, api, index)
    win.show()
    win.raise_()
    win.activateWindow()
    _WIN = win
    win.destroyed.connect(_forget)
    return len(good)
