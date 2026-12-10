"""演示插件：四个注册点全用一遍。

拿它当模板抄 —— 一个插件最少就是这么多：

    plugin.py
    lang/zh_CN.json     （可选，只写自己那几条词）

规矩只有两条：
    · 有个 `register(api)` 函数
    · 别在 register 里建控件，要建就注册工厂，等窗口去调

看这个文件不用管壳的内部，`api` 上有什么就用什么。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

API_VERSION = 2


def _icon(api) -> QIcon:
    """顶栏图标。颜色每次现取当前主题的 icon 色 —— 壳重建顶栏时会重新调这里，
    所以切主题不用自己去监听。

    按 icon size（18）1:1 画，不靠 devicePixelRatio 缩放：QIcon(pixmap) 会
    丢掉 pixmap 的 DPR，36 的图缩到 18 视觉上只有一半大。
    """
    pm = QPixmap(18, 18)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)

    color = QColor(api.palette.icon)
    pen = QPen(color)
    pen.setWidthF(1.6)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(2.2, 2.2, 13.6, 13.6)      # 外圈

    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawEllipse(7, 7, 4, 4)                # 靶心（整数坐标，浮点重载会被截断）
    p.end()
    return QIcon(pm)


class DemoPage(QWidget):
    """主界面内容页。壳把工厂返回的 widget 塞进页面栈。"""

    def __init__(self, api) -> None:
        super().__init__()
        self.api = api
        self._n = 0

        v = QVBoxLayout(self)
        v.setContentsMargins(40, 40, 40, 40)
        v.setSpacing(12)
        v.addStretch(1)

        self.lb = QLabel(self)
        self.lb.setAlignment(Qt.AlignCenter)
        self.lb.setWordWrap(True)
        v.addWidget(self.lb)

        self.btn = QPushButton(self)
        self.btn.setObjectName("ghost")
        self.btn.setFixedHeight(32)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self._hit)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.btn)
        row.addStretch(1)
        v.addLayout(row)
        v.addStretch(1)

        # 这两句是重点：页面上的文字和颜色壳管不到，得自己跟着变
        self._on_theme = lambda _p: self._restyle()
        self._on_lang = lambda _c: self._restyle()
        api.on_theme_changed(self._on_theme)
        api.on_language_changed(self._on_lang)

        self._restyle()

    def _hit(self) -> None:
        self._n += 1
        self.api.status(f"{self.api.t('Click me')} × {self._n}")

    def _restyle(self) -> None:
        p = self.api.palette
        self.lb.setText(self.api.t("This page is provided by the demo plugin"))
        self.lb.setStyleSheet(f"color: {p.text}; font-size: 15px;")
        self.btn.setText(self.api.t("Click me"))


def register(api) -> None:
    # 1) 托盘右键菜单（默认落在 top 区，也就是「打开主界面」上面）
    api.tray_menu.add(
        lambda: api.t("Say hello"),
        lambda: api.status(api.t("Hi from the demo plugin")),
        key="demo.hello",
        order=10,
    )
    more = api.tray_menu.add_menu(lambda: api.t("Demo panel"), key="demo.menu", order=20)
    more.add(lambda: api.t("Click me"), lambda: api.status("demo: one"), key="demo.menu.one")
    more.add(lambda: api.t("Click me"), lambda: api.status("demo: two"), key="demo.menu.two")

    # 2) 顶栏按钮
    api.bar.add(
        lambda: api.t("Plugin demo"),
        lambda: api.status(api.t("Plugin: hello")),
        key="demo.bar",
        section="left",
        order=10,
        icon=lambda: _icon(api),
    )

    # 3) 齿轮设置菜单
    api.settings_menu.add(
        lambda: api.t("Plugin demo"),
        lambda: api.status("demo settings"),
        key="demo.settings",
    )

    # 4) 主界面内容页（传工厂，不传实例）
    api.pages.add(lambda: api.t("Demo page"), lambda: DemoPage(api), key="demo.page", order=10)

    api.log("注册完成")
