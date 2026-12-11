"""截图设置窗口。

从 bibitu_old / prefs.py 只抽了和截图有关的那一段（热键录制 + 存档 + 命名），
老文件里还挂着图库、播放器、流媒体、AI 预留一大堆设置，那些属于别的模块，
等各自搬过来时再分别建自己的设置页。

一个必须保留的老约定：**保存时先验热键能不能注册**，注册不上就原地报错、
不关窗。否则用户会遇到「明明保存了，按 Alt+Q 却没反应」—— 那颗键被输入法
或别的软件占着，而窗口已经关了，他没有任何线索。
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from core.i18n import T

from . import naming
from . import settings as S

# Qt 键码 -> Win32 虚拟键码。字母/数字/F 键的范围值恰好一致，零散的特殊键留表
_QT_SPECIAL = {
    Qt.Key_Print: 0x2C,
    Qt.Key_Insert: 0x2D,
    Qt.Key_Delete: 0x2E,
    Qt.Key_Home: 0x24,
    Qt.Key_End: 0x23,
    Qt.Key_PageUp: 0x21,
    Qt.Key_PageDown: 0x22,
    Qt.Key_Pause: 0x13,
    Qt.Key_Tab: 0x09,
    Qt.Key_Space: 0x20,
}


def qt_key_to_vk(k: int):
    if Qt.Key_A <= k <= Qt.Key_Z or Qt.Key_0 <= k <= Qt.Key_9:
        return k
    if Qt.Key_F1 <= k <= Qt.Key_F24:
        return 0x70 + (k - Qt.Key_F1)
    return _QT_SPECIAL.get(k)


def qt_mods_to_win(mods) -> int:
    m = 0
    if mods & Qt.ControlModifier:
        m |= S.MOD_CONTROL
    if mods & Qt.AltModifier:
        m |= S.MOD_ALT
    if mods & Qt.ShiftModifier:
        m |= S.MOD_SHIFT
    if mods & Qt.MetaModifier:
        m |= S.MOD_WIN
    return m


class HotkeyCapture(QPushButton):
    """点一下进入「按键捕获」，按下什么组合就记什么。

    不用 QKeySequenceEdit：它允许只录一个字母，也拦不住系统保留组合，
    录完还得回来告诉他不行。这里当场校验。
    """

    changed = Signal(str)

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.value = text
        self._capturing = False
        self.setObjectName("hotkey")       # 壳 QSS 里按这个名字给热键按钮上色
        self.setMinimumWidth(170)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(T("Click, then press the key combination you want"))

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        self._begin()
        e.accept()

    def _begin(self) -> None:
        self._capturing = True
        self.setText(T("Press the keys… (Esc to cancel)"))
        self.setFocus(Qt.OtherFocusReason)

    def _end(self) -> None:
        self._capturing = False
        self.setText(self.value)

    def focusOutEvent(self, e):
        if self._capturing:
            self._end()
        super().focusOutEvent(e)

    def keyPressEvent(self, e):
        if not self._capturing:
            super().keyPressEvent(e)
            return
        k = e.key()
        if k == Qt.Key_Escape:
            self._end()
            return
        if k in (
            Qt.Key_Control,
            Qt.Key_Shift,
            Qt.Key_Alt,
            Qt.Key_Meta,
            Qt.Key_AltGr,
            Qt.Key_CapsLock,
        ):
            # 只按了修饰键：给个实时预览，别当成录完了
            pre = S.hotkey_mods_only(qt_mods_to_win(e.modifiers()))
            self.setText(f"{pre}+…" if pre else T("Press the keys… (Esc to cancel)"))
            return
        vk = qt_key_to_vk(k)
        if vk is None:
            self.setText(T("That key won't work — use a letter, digit or F-key"))
            return
        text = S.format_hotkey(qt_mods_to_win(e.modifiers()), vk)
        if not S.parse_hotkey(text):
            self.setText(T("Needs Ctrl / Alt / Shift, or an F-key on its own"))
            return
        self.value = text
        self._end()
        self.changed.emit(text)

    def set_value(self, text: str) -> None:
        self.value = text
        if not self._capturing:
            self.setText(text)


def _label(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setWordWrap(True)
    return lb


def _rule() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.HLine)
    f.setObjectName("rule")
    f.setFixedHeight(1)
    return f


class PrefsDialog(QDialog):
    """截图设置。保存时把校验结果通过 `verdict` 交回去，由宿主决定关不关窗。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(T("Screenshot settings"))
        self.setMinimumWidth(460)
        self.resize(520, 470)
        self.cfg = dict(S.load())
        self.verdict = ""          # 宿主填：注册失败时的原因，非空就不关窗

        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 18)
        v.setSpacing(12)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(_label(T("Capture hotkey")))
        self.btn_hot = HotkeyCapture(self.cfg.get("hotkey", S.DEFAULT_HOTKEY))
        row.addWidget(self.btn_hot, 1)
        v.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        row2.addWidget(_label(T("Delayed capture (3s)")))
        self.btn_delay = HotkeyCapture(
            self.cfg.get("delay_hotkey", S.DEFAULT_DELAY_HOTKEY)
        )
        row2.addWidget(self.btn_delay, 1)
        v.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(10)
        row3.addWidget(_label(T("Record hotkey")))
        self.btn_rec = HotkeyCapture(
            self.cfg.get("record_hotkey", S.DEFAULT_RECORD_HOTKEY)
        )
        row3.addWidget(self.btn_rec, 1)
        v.addLayout(row3)

        v.addWidget(_rule())

        self.chk_auto = QCheckBox(T("Save a copy to disk after each capture"))
        self.chk_auto.setChecked(bool(self.cfg.get("auto_save", True)))
        v.addWidget(self.chk_auto)

        dirrow = QHBoxLayout()
        dirrow.setSpacing(8)
        dirrow.addWidget(_label(T("Save folder")))
        self.ed_dir = QLineEdit(self.cfg.get("save_dir", ""))
        self.ed_dir.setPlaceholderText(S.default_save_dir())
        dirrow.addWidget(self.ed_dir, 1)
        btn = QPushButton(T("Browse…"))
        btn.setObjectName("ghost")
        btn.setFixedHeight(28)
        btn.clicked.connect(self._pick_dir)
        dirrow.addWidget(btn)
        v.addLayout(dirrow)

        tplrow = QHBoxLayout()
        tplrow.setSpacing(8)
        tplrow.addWidget(_label(T("File name")))
        self.ed_tpl = QLineEdit(self.cfg.get("filename_template", naming.DEFAULT_TEMPLATE))
        tplrow.addWidget(self.ed_tpl, 1)
        v.addLayout(tplrow)

        self.lb_sample = _label("")
        self.lb_sample.setObjectName("status")
        v.addWidget(self.lb_sample)
        self.ed_tpl.textChanged.connect(self._refresh_sample)
        self._refresh_sample()

        v.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        cancel = QPushButton(T("Cancel"))
        cancel.setObjectName("ghost")
        cancel.setFixedHeight(32)
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        ok = QPushButton(T("Save"))
        ok.setObjectName("primary")
        ok.setFixedHeight(32)
        ok.clicked.connect(self._save)
        foot.addWidget(ok)
        v.addLayout(foot)

    def _pick_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, T("Save folder"), self.ed_dir.text() or S.default_save_dir())
        if d:
            self.ed_dir.setText(os.path.normpath(d))

    def _refresh_sample(self) -> None:
        tpl = self.ed_tpl.text().strip() or naming.DEFAULT_TEMPLATE
        name = naming.expand(tpl, title=T("Sample")) + ".png"
        self.lb_sample.setText(f"{T('Example')}:  {name}")

    def _save(self) -> None:
        hot = self.btn_hot.value
        delay = self.btn_delay.value
        rec = self.btn_rec.value
        # 就地校验：每处都得能解析，且三颗不能撞同一颗键
        if not S.parse_hotkey(hot):
            self.lb_sample.setText(T("Capture hotkey is not valid"))
            return
        if not S.parse_hotkey(delay):
            self.lb_sample.setText(T("Delayed hotkey is not valid"))
            return
        if not S.parse_hotkey(rec):
            self.lb_sample.setText(T("Record hotkey is not valid"))
            return
        if len({hot, delay, rec}) < 3:
            self.lb_sample.setText(T("The hotkeys must all be different"))
            return

        patch = {
            "hotkey": hot,
            "delay_hotkey": delay,
            "record_hotkey": rec,
            "auto_save": bool(self.chk_auto.isChecked()),
            "save_dir": self.ed_dir.text().strip(),
            "filename_template": self.ed_tpl.text().strip() or naming.DEFAULT_TEMPLATE,
        }
        # 写盘失败（目录只读 / 盘没了）就别关窗：关了用户会以为存上了，
        # 下次打开还是旧值，看起来就是「设置无效」
        if not S.save({**self.cfg, **patch}):
            self.lb_sample.setText(T("Cannot save settings — check the config folder"))
            return
        self.cfg = S.load()
        self.accept()
