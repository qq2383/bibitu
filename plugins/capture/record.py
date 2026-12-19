"""录屏流程：框选 → 确认条 → 录 → 停止 → 存成 mp4。

老项目里这段散在 App 类的六个方法里（`record_screen` / `_ask_record` /
`_begin_record` / `_start_record` / `_on_rec_done` / `_restore_after_record`），
抽成一个对象，因为壳里没有 App 那个大杂烩可挂。

流程里有两处「等一拍」是必须的，不是随手加的延时：

    框完后 200ms 才弹确认条   —— 遮罩刚收，Windows 还要一两帧才把桌面还原，
                                 立刻弹会叠在遮罩残影上
    点开始后 160ms 才开录     —— 同上，确认条自己也会进第一帧

录制本身（Recorder / Grabber / RecordBar / RecordPrompt）是 recorder.py 原样
搬过来的，一行没改；这里只负责把它们串起来。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QObject, QRect, QTimer
from PySide6.QtWidgets import QApplication

from core.i18n import T
from core.paths import log

from . import naming
from . import recorder
from . import settings as CFG
from .overlay import Overlay


class RecordingFlow(QObject):
    """一个 app 只会有一个（录制期间遮罩、确认条、控制条都靠它持有引用）。"""

    def __init__(self, api, on_finish) -> None:
        super().__init__()
        self.api = api
        self.on_finish = on_finish      # 回调：刷新图库 + 把主窗叫回来

        self._overlay = None
        self._prompt = None
        self._rec = None
        self._bar = None
        self._region_frame = None
        self._rect = QRect()
        self._title = ""
        self._pending = False

    # ------------------------------------------------------------------ 状态
    def is_recording(self) -> bool:
        return self._rec is not None and self._rec.is_recording()

    def is_stopping(self) -> bool:
        """已点停止、编码器还在封口。这期间再按录屏键不能当成「新开一次」。"""
        return self._rec is not None and self._rec.is_stopping()

    def is_busy(self) -> bool:
        """确认条开着、或者正等那 160ms。这期间再按按钮 = 取消，不叠遮罩。"""
        return self._prompt is not None or self._pending or self._overlay is not None

    # ------------------------------------------------------------------ 入口
    def toggle(self) -> None:
        """顶栏/托盘那个「录屏」按钮。录制中再点 = 停止。"""
        if self.is_recording() or self.is_stopping():
            self._request_stop()
            return
        if self.is_busy():
            self._cancel()
            return
        self._open_overlay()

    def _request_stop(self) -> None:
        """统一的停止入口：先把控制条置灰，再让录制器收尾。"""
        if self._bar is not None:
            self._bar.set_stopping()
        if self._rec is not None and self._rec.is_recording():
            self._rec.stop()

    def _open_overlay(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
        try:
            self._overlay = Overlay(record_mode=True)
        except Exception as e:
            log(f"[capture] 录制遮罩创建失败: {e}")
            self.api.status(f"{T('Recording failed')}: {e}")
            return
        self._overlay.area_selected.connect(self._on_area)
        self._overlay.finished.connect(self._on_overlay_closed)
        # 确认阶段遮罩不收，用户还能拖 handle / 挪框；实时同步到录制矩形
        self._overlay.selection_changed.connect(self._on_selection_changed)
        self._overlay.show()
        self._overlay.raise_()
        self._overlay.activateWindow()
        self._overlay.setFocus()
        self.api.status(T("Drag to choose the area to record"))

    # ------------------------------------------------------------------ 遮罩回调
    def _on_area(self, rect: QRect, title: str) -> None:
        self._rect = QRect(rect)
        self._title = title or ""
        # 确认阶段遮罩不收，框由遮罩自己画（含 handle）。独立蓝框推迟到
        # _start 真正开录时再建 —— 那时遮罩才收，需要它继续圈住录制区。
        self._close_region_frame()
        QTimer.singleShot(200, self._ask)

    def _on_selection_changed(self, rect: QRect) -> None:
        """确认阶段用户在遮罩上拖了框：更新录制矩形 + 让确认条跟过去。"""
        self._rect = QRect(rect)
        if self._prompt is not None:
            # 不抢焦点：用户正在遮罩上拖 handle，抢焦点会打断拖动
            self._prompt.place(rect, focus=False)

    def _on_overlay_closed(self) -> None:
        # 框完也会走 finished（Overlay.close_overlay 自己发的），
        # 只有「一块都没框就退出」这种情况 _rect 才是空的
        self._overlay = None
        if self._rect.isNull() and self._prompt is None and not self._pending:
            self.api.status(T("Recording cancelled"))
            self.on_finish(False)

    def _ask(self) -> None:
        rect = QRect(self._rect)
        if rect.width() < 32 or rect.height() < 32:
            self._rect = QRect()
            self._close_overlay()
            self._close_region_frame()
            self.api.status(T("Selection too small to record"))
            self.on_finish(False)
            return
        self._close_prompt()
        self._prompt = recorder.RecordPrompt(rect)
        self._prompt.start_requested.connect(self._begin)
        self._prompt.cancel_requested.connect(self._cancel)
        self._prompt.place(rect)
        # 遮罩不收 —— 用户还能拖 handle / 挪框调整录制区。遮罩留到 _begin
        # (真开始录制) 时才关。确认条由 _place_near 自己 raise，这里不要动
        # 遮罩的层级，否则会把刚弹出来的确认条盖住、按钮点不到。

    def _cancel(self) -> None:
        self._close_prompt()
        self._close_overlay()
        self._close_region_frame()
        self._rect = QRect()
        log("[capture] 录屏取消（未开始）")
        self.api.status(T("Recording cancelled"))
        self.on_finish(False)

    def _close_prompt(self) -> None:
        p = self._prompt
        self._prompt = None
        if p is not None:
            try:
                p.hide()
                p.deleteLater()
            except Exception:
                pass

    def _close_overlay(self) -> None:
        ov = self._overlay
        self._overlay = None
        if ov is not None:
            try:
                ov.close_overlay()
            except Exception:
                pass

    def _close_region_frame(self) -> None:
        f = self._region_frame
        self._region_frame = None
        if f is not None:
            try:
                f.hide()
                f.deleteLater()
            except Exception:
                pass

    def _begin(self) -> None:
        rect = QRect(self._rect)   # 已被 selection_changed 更新成调整后的框
        self._rect = QRect()
        self._close_prompt()
        if rect.width() < 32 or rect.height() < 32:
            self._close_overlay()
            self.on_finish(False)
            return
        # 真要开录了才收遮罩：否则遮罩全屏置顶会把录制画面全挡住。
        # _pending=True 让 _on_overlay_closed 不误报「取消」。
        self._pending = True
        self._close_overlay()
        QTimer.singleShot(160, lambda: self._start(rect))

    # ------------------------------------------------------------------ 录制
    def _start(self, rect: QRect) -> None:
        self._pending = False
        if self.is_recording():
            return
        folder = CFG.ensure_save_dir()
        path = naming.unique_path(
            folder,
            CFG.load().get("filename_template", naming.DEFAULT_TEMPLATE),
            ext=".mp4",
            title=self._title,
        )
        if self._rec is None:
            self._rec = recorder.Recorder(self)
            self._rec.finished.connect(self._on_done)
            self._rec.failed.connect(self._on_failed)
            # 任何来源的停止（点按钮/热键/到 10 分钟/抓帧出错）都要把控制条置灰
            self._rec.stopping.connect(self._on_rec_stopping)
        # 遮罩已收，建独立蓝框套在录制区外圈，一路显示到录制结束。它用
        # setMask 挖空成只有一圈边框，选区内部不占鼠标事件，用户仍能操作被录程序。
        self._close_region_frame()
        self._region_frame = recorder.RecordRegionFrame(rect)
        self._region_frame.show()

        err = self._rec.start(rect, path)
        if err:
            log(f"[capture] 录屏无法开始: {err}")
            self.api.status(T("Recording failed: {err}").format(err=err))
            self.on_finish(False)
            return

        self._bar = recorder.RecordBar()
        self._bar.stop_requested.connect(self._request_stop)
        self._rec.progress.connect(self._bar.set_elapsed)
        self._bar.place(rect)
        log(
            f"[capture] 录屏开始 {rect.width()}x{rect.height()} "
            f"@({rect.x()},{rect.y()}) -> {path}"
        )
        self.api.status(T("Recording… click Stop when you're done"))

    def _on_rec_stopping(self) -> None:
        if self._bar is not None:
            self._bar.set_stopping()

    def _on_done(self, path: str, hit_limit: bool) -> None:
        self._close_bar()
        self._close_region_frame()
        name = os.path.basename(path)
        try:
            mb = os.path.getsize(path) / 1048576.0
        except OSError:
            mb = 0.0
        log(f"[capture] 录屏结束 {path} ({mb:.1f} MB)")
        if hit_limit:
            self.api.status(T("Hit the 10-minute limit · saved {name}").format(name=name))
        else:
            self.api.status(
                T("Saved {name} · {size} MB").format(name=name, size="%.1f" % mb)
            )
        self.on_finish(True)

    def _on_failed(self, msg: str) -> None:
        self._close_bar()
        self._close_region_frame()
        log(f"[capture] 录屏失败: {msg}")
        self.api.status(T("Recording failed: {err}").format(err=msg))
        self.on_finish(False)

    def _close_bar(self) -> None:
        b = self._bar
        self._bar = None
        if b is not None:
            try:
                b.hide()
                b.deleteLater()
            except Exception:
                pass
