"""
选区录屏（F8）—— 框一块地方，录成 MP4，自动进图库。

抓帧为什么用 GDI 的 DIBSection，而不是 QScreen.grabWindow
    本机实测（1600x900，无独显加速）：
        QScreen.grabWindow + toImage   720p 34.0 ms/帧 → 29 fps
        GDI BitBlt + GetDIBits         720p 20.1 ms/帧
        GDI BitBlt + CreateDIBSection  720p 17.4 ms/帧   ← Windows 后端采用
    grabWindow 每次都要新建 QPixmap 再整块拷贝一次；DIBSection 是让系统
    直接往我们持有的内存里画，省掉那一次拷贝。省下来的正是 30fps 的余量。

编码为什么用 QMediaRecorder，而不是 PyAV / 外挂 ffmpeg
    PySide6 自带的 ffmpeg 没有 libx264（GPL 规避），只有 h264_mf
    （Windows Media Foundation）。QMediaRecorder 正好走 h264_mf：
    零新依赖、零 GPL 风险、打包体积不变。
    实测输出 H.264 Constrained Baseline / 720p / 6 秒 720KB，能被自家播放器读回。

为什么按**真实时间戳**推帧，而不是「每 33ms 一帧」
    抓一帧要 17~33ms（取决于选区大小和机器），不可能稳定 30fps。
    如果按固定间隔硬凑帧数，机器慢的时候视频会被拉长（画面变慢）。
    这里每帧打 setStartTime(真实毫秒)，实测 11fps 推帧录 6 秒，文件仍是 5.9 秒 ——
    掉帧只影响流畅度，不影响时长和内容。F8 验收的「30 秒误差 < 0.5 秒」靠这个。

单次上限 10 分钟
    到时自动停并保存。录屏最怕忘了按停止，第二天发现一个 4 小时的文件
    （而且很可能已经写坏）。

只录主屏
    和截图遮罩一致（Overlay 也用 primaryScreen）。跨屏要处理虚拟桌面坐标
    与混合 DPI，这一版不做。
"""

import os
import sys

from PySide6.QtCore import (QElapsedTimer, QObject, QPoint, QRect, QRectF,
                            QSize, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QPainter, QPen,
                            QRegion)
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QWidget)
from PySide6.QtMultimedia import (QMediaCaptureSession, QMediaFormat,
                                  QMediaRecorder, QVideoFrame, QVideoFrameFormat,
                                  QVideoFrameInput)

from core.i18n import T
from .platform_backend import make_grabber

# GDI 抓帧实现在 win_grabber.py（原样搬来）；平台路由在 platform_backend.py。
# Mac 上 make_grabber() 返回 None，录屏入口不注册。


def _keep_visible_when_app_inactive(widget):
    """macOS: Qt.Tool 窗实际是 NSPanel，默认 hidesOnDeactivate=1 —— app 一失活
    就被系统隐藏。录制时用户要点框内其它程序操作，Bibitu 立刻失活，边框窗和
    控制条就跟着消失（连「停止」都点不到）。这里把该属性关掉，并允许它跟着
    进入全屏 Space（否则被录程序一切全屏，控制条就看不见了）。

    先走 PyObjC；没装或调用失败时用 ctypes 直接发 Objective-C 消息兜底。
    Windows 上直接 return（下面两个条件都不满足）。
    """
    if sys.platform != "darwin":
        return
    wid = int(widget.winId())
    # 1) PyObjC
    try:
        import objc
        view = objc.objc_object(c_void_p=wid)
        ns = view.window()
        if ns is not None:
            if hasattr(ns, "setHidesOnDeactivate_"):
                ns.setHidesOnDeactivate_(False)
            if hasattr(ns, "setCollectionBehavior_") and hasattr(ns, "collectionBehavior"):
                # CanJoinAllSpaces(1) | FullScreenAuxiliary(1<<8)
                ns.setCollectionBehavior_(int(ns.collectionBehavior()) | 0x1 | 0x100)
            return
    except Exception:
        pass
    # 2) ctypes 兜底（不依赖 PyObjC）
    try:
        import ctypes
        import ctypes.util
        lib = ctypes.CDLL(ctypes.util.find_library("objc") or "/usr/lib/libobjc.A.dylib")
        sel = lib.sel_registerName
        sel.restype = ctypes.c_void_p
        sel.argtypes = [ctypes.c_char_p]
        addr = ctypes.cast(lib.objc_msgSend, ctypes.c_void_p).value

        def send(restype, *argtypes):
            return ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p,
                                    *argtypes)(addr)

        ns = send(ctypes.c_void_p)(wid, sel(b"window"))
        if not ns:
            return
        send(None, ctypes.c_bool)(ns, sel(b"setHidesOnDeactivate:"), False)
        get_cb = send(ctypes.c_ulong)
        set_cb = send(None, ctypes.c_ulong)
        cb = get_cb(ns, sel(b"collectionBehavior"))
        set_cb(ns, sel(b"setCollectionBehavior:"), cb | 0x1 | 0x100)
    except Exception:
        pass


# ---------------------------------------------------------------- 录制区域边框
class RecordRegionFrame(QWidget):
    """录制期间一直套在录制区域外圈的那道蓝框。

    框选时框画在遮罩上，但遮罩一收框就没了。这个独立窗口全屏透明、鼠标穿透，
    只画一圈边框，从框选完成一直显示到录制结束 —— 遮罩收起后框仍在。
    WA_TransparentForMouseEvents 保证它不吃确认条/控制条的点击。
    """

    def __init__(self, rect: QRect):
        super().__init__()
        self._rect = QRect(rect)
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        # 跟 RecordBar 一样：别在 show() 时抢焦点。之前漏了这个，全屏置顶窗
        # 一 show 就成了 key window，整屏像被锁住，控制条也点不到。
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        # 只占选区那一块，不再铺满整屏 —— 全屏置顶窗在 macOS 上更容易抢事件。
        self.setGeometry(self._rect.adjusted(-2, -2, 2, 2))
        # 关键：把窗口挖空成只剩外圈边框。WA_TransparentForMouseEvents 在
        # macOS 的置顶 Tool 窗上不可靠（整块盖住选区时会吃掉里面的点击和键盘），
        # setMask 让中间区域在 Qt 层根本不命中，鼠标/键盘落到下面的程序。
        outer = QRegion(self.rect())
        inner = QRegion(self.rect().adjusted(4, 4, -4, -4))
        self.setMask(outer.subtracted(inner))

    def showEvent(self, e):
        super().showEvent(e)
        # NSPanel 默认 app 失活即隐藏 —— 用户点框内其它程序时框会消失。
        _keep_visible_when_app_inactive(self)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 细蓝框 + 半透明淡蓝底，既不挡画面又能看清边界（Mac 上纯 1px 线太淡）
        p.setPen(QPen(QColor("#4C6FFF"), 2))
        p.setBrush(QColor(76, 111, 255, 18))
        # 窗口现在只覆盖选区，画的是相对坐标（留 3px 给 2px 描边）。
        p.drawRect(QRectF(self.rect()).adjusted(3, 3, -3, -3))
        p.end()


# ---------------------------------------------------------------- 录制器

class Recorder(QObject):
    """一次录制。start() 之后自己按节奏抓帧，stop() 或 10 分钟到点收尾。

    信号
        finished(路径, 是否到了 10 分钟上限) —— 文件已封口，可以读
        failed(原因)                          —— 没录成，界面上要说清楚
        progress(已录毫秒)                    —— 给控制条刷新计时
    """

    finished = Signal(str, bool)
    failed = Signal(str)
    progress = Signal(int)
    stopping = Signal()             # 已点停止/开始收尾，等编码器封口

    MAX_MS = 10 * 60 * 1000      # 单次上限 10 分钟
    FRAME_MS = 33                # 目标 30fps；抓不动就自然掉帧，不影响时长
    SEAL_GRACE_MS = 250          # 收到 StoppedState 后再等编码器写完尾巴
    SEAL_TIMEOUT_MS = 3000       # 收尾兜底：编码器一直不回 StoppedState 就强收

    def __init__(self, parent=None):
        super().__init__(parent)
        self._grab = None
        self._session = None
        self._rec = None
        self._vin = None
        self._fmt = None
        self._path = ""
        self._sent = 0
        self._clock = QElapsedTimer()
        self._stopping = False
        self._hit_limit = False
        self._err = ""

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._on_frame)
        self._tick = QTimer(self)
        self._tick.setInterval(200)
        self._tick.timeout.connect(self._on_tick)
        # 收尾定时器：正常 250ms 等尾帧 / 兜底 3s 强收。用成员 QTimer 而不是
        # singleShot，_cleanup() 里能停掉，避免旧录制的回调打到下一次录制上。
        self._seal_timer = QTimer(self)
        self._seal_timer.setSingleShot(True)
        self._seal_timer.timeout.connect(self._seal)
        self._start_timer = QTimer(self)
        self._start_timer.setSingleShot(True)
        self._start_timer.timeout.connect(self._check_started)

    # ---- 状态
    def is_recording(self) -> bool:
        return self._rec is not None and not self._stopping

    def is_stopping(self) -> bool:
        return self._rec is not None and self._stopping

    def elapsed_ms(self) -> int:
        return self._clock.elapsed() if self._clock.isValid() else 0

    # ---- 开始
    def start(self, rect: QRect, path: str) -> str:
        """返回错误文本；空串 = 已经开始录了。"""
        if self._rec is not None:
            return T("Already recording")
        # H.264 的宏块是 16x16，宽高必须是偶数（奇数列编码器直接拒绝）
        x, y = int(rect.x()), int(rect.y())
        w, h = int(rect.width()) // 2 * 2, int(rect.height()) // 2 * 2
        if w < 32 or h < 32:
            return T("Selection too small to record")
        # 选区可能被拖到屏幕外，裁回可见部分
        scr = QGuiApplication.primaryScreen().geometry()
        x = max(scr.left(), min(x, scr.right() - 16))
        y = max(scr.top(), min(y, scr.bottom() - 16))
        w = min(w, scr.right() - x + 1) // 2 * 2
        h = min(h, scr.bottom() - y + 1) // 2 * 2
        if w < 32 or h < 32:
            return T("Selection too small to record")

        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        except Exception:
            pass

        grab = make_grabber(x, y, w, h)
        if grab is None:
            return T("Screen recording isn't available on this platform yet")
        try:
            self._grab = grab
        except Exception as e:
            return T("Can't capture this area: {err}").format(err=e)

        self._fmt = QVideoFrameFormat(
            QSize(w, h), QVideoFrameFormat.PixelFormat.Format_BGRA8888)
        self._session = QMediaCaptureSession()
        self._vin = QVideoFrameInput()
        self._session.setVideoFrameInput(self._vin)
        self._rec = QMediaRecorder()
        self._session.setRecorder(self._rec)

        fmt = QMediaFormat(QMediaFormat.FileFormat.MPEG4)
        fmt.setVideoCodec(QMediaFormat.VideoCodec.H264)

        self._rec.setMediaFormat(fmt)
        # 纯画面录制：不挂音轨，编码器按恒定质量走 —— 同内容比固定码率更省体积
        self._rec.setQuality(QMediaRecorder.Quality.HighQuality)
        self._rec.setOutputLocation(QUrl.fromLocalFile(path))
        self._rec.errorOccurred.connect(self._on_error)
        self._rec.recorderStateChanged.connect(self._on_state)

        self._path = path
        self._sent = 0
        self._err = ""
        self._stopping = False
        self._hit_limit = False
        self._clock.start()
        self._rec.record()
        # record() 是异步的：状态要等事件循环转起来才变 Recording。
        # 所以这里不能同步判断成败，350ms 后回头看一眼。
        self._start_timer.start(350)

        self._timer.start(self.FRAME_MS)
        self._tick.start()
        return ""

    def _check_started(self):
        if self._rec is None or self._stopping:
            return
        if self._rec.recorderState() != QMediaRecorder.RecorderState.RecordingState:
            # 编码器起不来（缺 Media Foundation 组件 / 目录不可写）
            self._err = (self._err or
                         T("The H.264 encoder didn't start — screen recording is unavailable here"))
            self.stop()

    # ---- 每帧
    def _on_frame(self):
        if self._rec is None or self._stopping:
            return
        ms = self._clock.elapsed()
        if ms >= self.MAX_MS:
            self._hit_limit = True
            self.stop()
            return
        try:
            data = self._grab.grab()
        except Exception as e:
            self._err = T("Capture failed: {err}").format(err=e)
            self.stop()
            return
        fr = QVideoFrame(self._fmt)
        fr.map(QVideoFrame.MapMode.WriteOnly)
        try:
            mv = memoryview(fr.bits(0)).cast("B")
            w, h = self._grab.w, self._grab.h
            src_bpl = w * 4                     # 抓屏给的是紧凑的 BGRA
            dst_bpl = fr.bytesPerLine(0)        # 帧缓冲按 32 字节对齐
            if dst_bpl == src_bpl:
                mv[:len(data)] = data
            else:
                # 382 宽的帧，dst_bpl 是 1536 而不是 1528 —— 整块直拷会让
                # 每一行往后错开 8 字节，攒到最后画面被斜着切成一条条碎块。
                # 1920 宽正好能被 32 整除，所以全屏录的时候看不出来。
                for r in range(h):
                    o = r * dst_bpl
                    s = r * src_bpl
                    mv[o:o + src_bpl] = data[s:s + src_bpl]
        finally:
            fr.unmap()
        # 真实时间戳（微秒）。掉帧时播放器会按时间轴拉伸，不会让视频变快。
        fr.setStartTime(ms * 1000)
        self._vin.sendVideoFrame(fr)
        self._sent += 1

    def _on_tick(self):
        self.progress.emit(self.elapsed_ms())

    # ---- 停止
    def stop(self):
        if self._rec is None or self._stopping:
            return
        self._stopping = True
        self.stopping.emit()
        self._timer.stop()
        self._tick.stop()
        self._start_timer.stop()
        # 已经是 StoppedState（编码器启动失败 / 启动期报错）时调 stop() 是空操作，
        # 不会发 recorderStateChanged → _seal() 永远等不到。这里记下停止前的状态，
        # 停止前就是 Stopped 的直接收尾，否则照旧等 StoppedState 信号。
        try:
            was_stopped = (
                self._rec.recorderState()
                == QMediaRecorder.RecorderState.StoppedState
            )
        except Exception:
            was_stopped = False
        try:
            self._rec.stop()      # 异步：等 StoppedState 再确认文件
        except Exception:
            self._seal()
            return
        if was_stopped:
            self._seal()
        elif not self._seal_timer.isActive():
            # 兜底：编码器一直不回 StoppedState 也要收尾，不能把控制条/停止键
            # 永远晾在那。到了时间强行 _seal()（文件大小不够会走失败提示）。
            # 若 stop() 同步发了 StoppedState，_on_state 已经排好 250ms 的收尾，
            # 别再拿 3s 把它覆盖掉。
            self._seal_timer.start(self.SEAL_TIMEOUT_MS)

    def _on_state(self, st):
        if st == QMediaRecorder.RecorderState.StoppedState and self._stopping:
            # 停完还要等编码器把尾巴写完，读太早会读到 0 字节
            self._seal_timer.start(self.SEAL_GRACE_MS)

    def _on_error(self, _err, msg):
        self._err = str(msg or "")
        self.stop()

    # ---- 收尾
    def _seal(self):
        if self._rec is None:          # 已收尾过（兜底定时器/重复回调）
            return
        self._seal_timer.stop()
        self._start_timer.stop()
        path = self._path
        hit = self._hit_limit
        err = self._err
        self._cleanup()
        if err:
            self.failed.emit(err)
            return
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        if size <= 1024:
            self.failed.emit(T("Nothing was written to the file"))
            try:
                os.remove(path)
            except OSError:
                pass
            return
        self.finished.emit(path, hit)

    def _cleanup(self):
        try:
            self._timer.stop()
            self._tick.stop()
            self._seal_timer.stop()
            self._start_timer.stop()
        except Exception:
            pass
        if self._grab is not None:
            self._grab.close()
            self._grab = None
        self._rec = None
        self._session = None
        self._vin = None
        self._stopping = False
        self._clock.invalidate()


# ---------------------------------------------------------------- 控制条

class RecordBar(QWidget):
    """录制中的小控制条：红点 + 计时 + 停止。

    位置由调用方给（尽量放在选区**外面**）—— 因为 GDI 抓的是屏幕像素，
    这东西只要进了选区就会被录进去，和播放器截图时收窗口是同一个道理。
    """

    stop_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.Tool)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedHeight(46)
        self.setMinimumWidth(188)

        self._ms = 0
        self._blink = True
        self._danger = False     # 快用满 10 分钟 / 已经贴进选区里
        self._stopping = False   # 已点停止，等编码器封口：按钮置灰不可再点

        self.btn = QPushButton(T("Stop"), self)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self.stop_requested)
        self.btn.setStyleSheet("""
            QPushButton {
                color: #fff; background: #dc2626; border: none;
                border-radius: 7px; padding: 0 12px; font-size: 13px;
                font-weight: 600;
            }
            QPushButton:hover { background: #ef4444; }
            QPushButton:pressed { background: #b91c1c; }
            QPushButton:disabled { background: #5b1a1a; color: #b4b4bb; }
        """)
        self.btn.setGeometry(0, 0, 76, 30)

        # 补上不抢焦点的标志：跟边框窗一样，别在 show 时成为 key window。
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)

        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(600)
        self._blink_timer.timeout.connect(self._on_blink)
        self._blink_timer.start()

    # ---- 数据
    def set_elapsed(self, ms: int):
        self._ms = int(ms)
        self._danger = self._ms >= Recorder.MAX_MS - 60_000
        self.update()

    def set_stopping(self):
        """停止已触发：置灰按钮，收尾期间不再响应点击。"""
        if self._stopping:
            return
        self._stopping = True
        self.btn.setEnabled(False)
        self.update()

    def _on_blink(self):
        self._blink = not self._blink
        # 别的置顶窗可能压到控制条上：跟着红点节奏把自己提回最上层
        if self.isVisible():
            self.raise_()
        self.update()

    def showEvent(self, e):
        super().showEvent(e)
        _keep_visible_when_app_inactive(self)
        self.raise_()

    # ---- 画
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(24, 24, 27, 236))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 11, 11)

        p.setBrush(QColor(239, 68, 68) if self._blink else QColor(120, 40, 40))
        p.drawEllipse(QPoint(18, 23), 5, 5)

        secs = self._ms // 1000
        txt = "%02d:%02d" % (secs // 60, secs % 60)
        f = QFont(self.font())
        f.setPointSizeF(11.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(248, 113, 113) if self._danger else QColor(244, 244, 245))
        p.drawText(QRect(30, 8, 100, 30), Qt.AlignVCenter | Qt.AlignLeft, txt)

        f2 = QFont(self.font())
        f2.setPointSizeF(8)
        p.setFont(f2)
        p.setPen(QColor(161, 161, 170))
        p.drawText(QRect(30, 26, 100, 14), Qt.AlignVCenter | Qt.AlignLeft, "REC")

        # 停止按钮放在右侧，宽高在 resize 里跟着算
        self.btn.setGeometry(self.width() - 88, 8, 76, 30)
        p.end()

    def place(self, sel: QRect):
        """尽量放在选区外面：下方 → 上方 → 都不行就贴选区右下角（会被录进去）。"""
        self.adjustSize()
        _place_near(self, sel, min_w=200)


def _place_near(w: QWidget, sel: QRect, gap: int = 10, min_w: int = 0):
    """把一条小窗贴着选区放：下方 → 上方 → 选区里(兜底)。

    只要它落进选区，就会被 GDI 一起抓进去 —— 所以优先放外面，
    实在没地方才贴选区右下角。
    """
    # 用 availableGeometry 而非 geometry：后者含任务栏那一条，选区贴底时
    # 「下方」候选会算进任务栏区域 —— 判定在屏内，实际被任务栏盖住点不到。
    scr = QGuiApplication.primaryScreen().availableGeometry()
    w.adjustSize()
    size = QSize(max(w.sizeHint().width(), min_w), w.height())
    w.resize(size)
    cands = [
        QPoint(sel.center().x() - size.width() // 2, sel.bottom() + gap),
        QPoint(sel.center().x() - size.width() // 2, sel.top() - size.height() - gap),
        QPoint(sel.right() - size.width() - gap, sel.bottom() - size.height() - gap),
    ]
    for pt in cands:
        if scr.contains(QRect(pt, size)):
            w.move(pt)
            w.show()
            w.raise_()
            return
    # 兜底也要钳进工作区，不能宽到任务栏底下 / 顶部菜单栏上
    px = min(max(scr.left(), sel.right() - size.width() - gap), scr.right() - size.width())
    py = min(max(scr.top(), sel.bottom() - size.height() - gap), scr.bottom() - size.height())
    w.move(px, py)
    w.show()
    w.raise_()


_BTN_START = """
    QPushButton {
        color: #fff; background: #dc2626; border: none;
        border-radius: 7px; padding: 0 14px; font-size: 13px;
        font-weight: 600;
    }
    QPushButton:hover { background: #ef4444; }
    QPushButton:pressed { background: #b91c1c; }
"""
_BTN_GHOST = """
    QPushButton {
        color: #D4D4D8; background: transparent; border: none;
        border-radius: 7px; padding: 0 10px; font-size: 13px;
    }
    QPushButton:hover { background: #2C2C36; color: #FAFAFA; }
"""


class RecordPrompt(QWidget):
    """框完选区后的确认条：尺寸 + 开始/取消。

    框完不再自动开录 —— 点「开始录制」才真的录，Enter 也算，Esc = 取消。
    只录画面，不带声音。
    """

    start_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, rect, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedHeight(56)
        self.setFocusPolicy(Qt.StrongFocus)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 14, 10)
        lay.setSpacing(9)

        dot = QLabel(self)
        dot.setFixedSize(8, 8)
        dot.setStyleSheet("background:#EF4444;border-radius:4px;")

        self.lb_size = QLabel("%d × %d" % (rect.width(), rect.height()), self)
        self.lb_size.setStyleSheet(
            "color:#A1A1AA;background:transparent;font-size:12px;")

        self.btn_start = QPushButton(T("Start recording"), self)
        self.btn_start.setCursor(Qt.PointingHandCursor)
        self.btn_start.setFixedHeight(32)
        self.btn_start.setStyleSheet(_BTN_START)
        self.btn_start.clicked.connect(self._start)

        self.btn_cancel = QPushButton(T("Cancel"), self)
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setFixedHeight(32)
        self.btn_cancel.setStyleSheet(_BTN_GHOST)
        self.btn_cancel.clicked.connect(self._cancel)

        lay.addWidget(dot, 0, Qt.AlignVCenter)
        lay.addWidget(self.lb_size, 0, Qt.AlignVCenter)
        lay.addSpacing(14)
        lay.addWidget(self.btn_start, 0, Qt.AlignVCenter)
        lay.addWidget(self.btn_cancel, 0, Qt.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    # ---- 交互
    def _start(self):
        self.start_requested.emit()

    def _cancel(self):
        self.cancel_requested.emit()

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key_Return, Qt.Key_Enter):
            self._start()
        elif k == Qt.Key_Escape:
            self._cancel()
        else:
            super().keyPressEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        _keep_visible_when_app_inactive(self)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(QColor(63, 63, 70, 200), 1))
        p.setBrush(QColor(24, 24, 27, 238))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 11, 11)
        p.end()

    def place(self, sel: QRect, focus: bool = True):
        _place_near(self, sel)
        if focus:
            self.activateWindow()
            self.setFocus()
