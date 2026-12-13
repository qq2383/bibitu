"""插件 API 门面。

壳对外只暴露这一层：插件拿到一个 `ShellAPI`，往四个注册点里塞东西，
**看不到 MainWindow / Tray 的任何内部**。这样壳改布局时插件不会跟着崩，
插件也没法一句话把别人的页面拆掉。

四个注册点 + 一个设置面板注册点：

    api.tray_menu        托盘右键菜单      → app.menus.TRAY_MENU
    api.settings_menu    齿轮设置菜单      → app.menus.SETTINGS_MENU
    api.settings_panel   「设置…」的面板   → app.menus.SETTINGS_PANELS
    api.bar              顶栏按钮          → BAR
    api.pages            主界面内容页      → PAGES

还有一个**不是界面注册点**的东西：`api.publish / api.request` 服务表。
插件之间禁止互相 import —— 插件是按 `bibitu_plugin_<名>` 动态加载的，
`import media` 会拿到第二份模块实例（图标、缓存、单例全分叉），
出问题时看堆栈都看不出是两个对象。要走服务表。

另外给了状态栏、日志、主题/语言变化的回调，以及当前配色 —— 插件图标
必须能跟着主题换色，否则切到浅色主题白图标直接看不见。

注册的东西都带 owner（插件目录名），出错能定位到人、禁用时能整批撤。
API 版本号变了就说明有不兼容改动，壳会跳过装不上的插件而不是硬跑。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QWidget

from . import theme as th
from .i18n import T
from .menus import SETTINGS_MENU, SETTINGS_PANELS, TRAY_MENU, Registry
from .paths import log

API_VERSION = 2          # 插件在 plugin.py 里声明自己要的版本，对不上就不装


def _now(v: Any) -> Any:
    return v() if callable(v) else v


# ------------------------------------------------------------------ 顶栏按钮
@dataclass
class BarItem:
    key: str
    section: str                 # left / right
    order: int
    owner: str
    text: Any                    # str | callable（当 tooltip 用）
    callback: Callable[[], None]
    icon: Callable[[], QIcon] | None = None
    visible: Callable[[], bool] | None = None
    enabled: Callable[[], bool] | None = None


class BarRegistry:
    """顶栏按钮表。每次重建顶栏时整表读一遍，所以注册时机随意。

    分区：left 靠左、right 靠右（齿轮永远在最右）。
    """

    sections = ("left", "right")

    def __init__(self) -> None:
        self._items: dict[str, BarItem] = {}
        self._seq = 0

    def add(
        self,
        text: Any,
        callback: Callable[[], None],
        *,
        key: str | None = None,
        section: str = "left",
        order: int = 100,
        owner: str = "",
        icon: Callable[[], QIcon] | None = None,
        visible: Callable[[], bool] | None = None,
        enabled: Callable[[], bool] | None = None,
    ) -> str:
        if section not in self.sections:
            raise ValueError(f"bar: 未知分区 {section!r}，可用 {self.sections}")
        self._seq += 1
        k = key or f"bar#{self._seq}"
        self._items[k] = BarItem(
            key=k, section=section, order=int(order), owner=owner,
            text=text, callback=callback, icon=icon, visible=visible, enabled=enabled,
        )
        return k

    def remove(self, key: str) -> bool:
        return self._items.pop(key, None) is not None

    def remove_owner(self, owner: str) -> int:
        if not owner:
            return 0
        hit = [k for k, e in self._items.items() if e.owner == owner]
        for k in hit:
            del self._items[k]
        return len(hit)

    def items(self) -> list[BarItem]:
        out = [e for e in self._items.values() if e.visible is None or _now(e.visible)]
        return sorted(out, key=lambda e: (self.sections.index(e.section), e.order))


# ------------------------------------------------------------------ 内容页
@dataclass
class PageItem:
    key: str
    order: int
    owner: str
    title: Any
    factory: Callable[[], QWidget]
    visible: Callable[[], bool] | None = None


class PageRegistry:
    """主界面内容页。一张页 = 一个 key + 一个标题 + 一个 widget 工厂。

    传工厂不传实例：插件加载时窗口可能还没建，且页要能延迟到真正显示时再创建。
    页数 > 1 时壳会在顶栏下面长出一条切换条，只有一页时它不出现。
    """

    def __init__(self) -> None:
        self._items: dict[str, PageItem] = {}
        self._seq = 0

    def add(
        self,
        title: Any,
        factory: Callable[[], QWidget],
        *,
        key: str | None = None,
        order: int = 100,
        owner: str = "",
        visible: Callable[[], bool] | None = None,
    ) -> str:
        self._seq += 1
        k = key or f"page#{self._seq}"
        self._items[k] = PageItem(
            key=k, order=int(order), owner=owner,
            title=title, factory=factory, visible=visible,
        )
        return k

    def remove(self, key: str) -> bool:
        return self._items.pop(key, None) is not None

    def remove_owner(self, owner: str) -> int:
        if not owner:
            return 0
        hit = [k for k, e in self._items.items() if e.owner == owner]
        for k in hit:
            del self._items[k]
        return len(hit)

    def items(self) -> list[PageItem]:
        out = [e for e in self._items.values() if e.visible is None or _now(e.visible)]
        return sorted(out, key=lambda e: e.order)


BAR = BarRegistry()
PAGES = PageRegistry()


# ------------------------------------------------------------------ 插件间服务
class ServiceRegistry:
    """插件之间唯一的调用通道。

    键是点分名字（`media.open_video`），值是任意对象（一般是函数或小对象）。
    带 owner，卸插件时整批撤 —— 否则 A 插件卸了，B 插件手里还攥着 A 的函数，
    一调就是 ImportError / RuntimeError。
    """

    def __init__(self) -> None:
        self._items: dict[str, tuple[str, Any]] = {}

    def put(self, name: str, obj: Any, owner: str = "") -> str:
        self._items[str(name)] = (owner, obj)
        return str(name)

    def get(self, name: str, default: Any = None) -> Any:
        hit = self._items.get(str(name))
        return default if hit is None else hit[1]

    def has(self, name: str) -> bool:
        return str(name) in self._items

    def remove(self, name: str) -> bool:
        return self._items.pop(str(name), None) is not None

    def remove_owner(self, owner: str) -> int:
        if not owner:
            return 0
        hit = [k for k, (o, _v) in self._items.items() if o == owner]
        for k in hit:
            del self._items[k]
        return len(hit)

    def names(self) -> list[str]:
        return sorted(self._items)


SERVICES = ServiceRegistry()


# ------------------------------------------------------------------ 带 owner 的包装
class _BoundMenu:
    """把 Registry 包一层，注册时自动带上 owner。"""

    def __init__(self, reg: Registry, owner: str) -> None:
        self._reg = reg
        self._owner = owner

    def add(self, *a: Any, **kw: Any) -> str:
        kw["owner"] = self._owner
        return self._reg.add(*a, **kw)

    def add_menu(self, *a: Any, **kw: Any) -> "_BoundMenu":
        kw["owner"] = self._owner
        return _BoundMenu(self._reg.add_menu(*a, **kw), self._owner)

    def remove(self, key: str) -> bool:
        return self._reg.remove(key)


class _BoundBar:
    def __init__(self, owner: str) -> None:
        self._owner = owner

    def add(self, *a: Any, **kw: Any) -> str:
        kw["owner"] = self._owner
        return BAR.add(*a, **kw)

    def remove(self, key: str) -> bool:
        return BAR.remove(key)


class _BoundPages:
    def __init__(self, owner: str) -> None:
        self._owner = owner

    def add(self, *a: Any, **kw: Any) -> str:
        kw["owner"] = self._owner
        return PAGES.add(*a, **kw)

    def remove(self, key: str) -> bool:
        return PAGES.remove(key)


class _BoundPanels:
    def __init__(self, owner: str) -> None:
        self._owner = owner

    def add(self, *a: Any, **kw: Any) -> str:
        kw["owner"] = self._owner
        return SETTINGS_PANELS.add(*a, **kw)

    def remove(self, key: str) -> bool:
        return SETTINGS_PANELS.remove(key)


# ------------------------------------------------------------------ 门面
class ShellAPI:
    """插件看到的全部东西。"""

    def __init__(self, owner: str, shell: Any) -> None:
        self.owner = owner
        self._shell = shell

        self.tray_menu = _BoundMenu(TRAY_MENU, owner)
        self.settings_menu = _BoundMenu(SETTINGS_MENU, owner)
        self.settings_panel = _BoundPanels(owner)
        self.bar = _BoundBar(owner)
        self.pages = _BoundPages(owner)

    # ---- 翻译 / 日志 / 状态
    def t(self, text: str) -> str:
        return T(text)

    def log(self, msg: str) -> None:
        log(f"[{self.owner}] {msg}")

    def status(self, text: str) -> None:
        """底栏提示。插件别自己弹窗，先在这里说一句。"""
        try:
            self._shell.window.set_status(text)
        except Exception:
            pass

    def icon(self, path: str) -> QIcon:
        return QIcon(path)

    # ---- 外观
    @property
    def theme_id(self) -> str:
        return self._shell.theme_id

    @property
    def palette(self) -> th.Palette:
        return self._shell.palette

    def themes(self) -> dict[str, str]:
        """可选主题 {id: 显示名}。显示名走 T()，跟随当前语言。"""
        return {tid: T(pal.name) for tid, pal in th.THEMES.items()}

    def languages(self) -> dict[str, str]:
        """已装语言 {code: 显示名}，含「跟随系统」那一项。"""
        from . import i18n, settings

        out = {"auto": T("Follow system")}
        out.update(i18n.languages())
        return out

    def language_id(self) -> str:
        """当前语言设置值（可能是 'auto'）。"""
        from . import settings

        return settings.load().get("language", "auto")

    def set_theme(self, theme_id: str) -> None:
        """切主题。和壳齿轮菜单同一条路：写盘、换 QSS、逐个喊插件回调。"""
        self._shell.set_theme(theme_id)

    def set_language(self, code: str) -> None:
        """切语言。和壳齿轮菜单同一条路：写盘、换 Qt 翻译、逐个喊插件回调。"""
        self._shell.set_language(code)

    def on_theme_changed(self, cb: Callable[[th.Palette], None]) -> None:
        """切主题后回调。插件图标要在里面按新配色重画，否则浅色主题下糊掉。"""
        self._shell.theme_hooks.append((self.owner, cb))

    def on_language_changed(self, cb: Callable[[str], None]) -> None:
        self._shell.language_hooks.append((self.owner, cb))

    def on_second_launch(self, cb: Callable[[], None]) -> None:
        """用户又点了一次程序图标（单实例唤起）时调 cb。

        `main_window=false` 的 app（播放器）必须接这个：壳没有主窗口可以抬，
        唤起事件本身有意义 —— 把插件自己那扇窗提到前面。
        """
        try:
            self._shell.instance.activated.connect(cb)
        except Exception as e:
            log(f"接二次唤起失败: {e}")

    def off_theme_changed(self, cb: Callable) -> None:
        """动态创建的页面销毁前记得撤掉回调，别留悬挂引用。

        注意：整个插件被卸掉时壳会自动清（按 owner），这里只管页面级的手动撤销。
        """
        self._shell.theme_hooks[:] = [
            (o, c) for (o, c) in self._shell.theme_hooks if c is not cb
        ]

    def off_language_changed(self, cb: Callable) -> None:
        self._shell.language_hooks[:] = [
            (o, c) for (o, c) in self._shell.language_hooks if c is not cb
        ]

    # ---- 插件间服务
    def publish(self, name: str, obj: Any) -> str:
        """把一个能力挂到服务表上，别的插件用 api.request 取。

        只该发布「别处真的要用」的东西（比如播放器的开窗函数），
        不要把插件内部对象整个抛出去 —— 服务表的键就是两边约定的接口面。
        """
        return SERVICES.put(name, obj, self.owner)

    def request(self, name: str, default: Any = None) -> Any:
        """取别的插件发布的服务。没发布就返回 default（调用方自己决定报不报错）。"""
        return SERVICES.get(name, default)

    # ---- 手动触发一次刷新（注册完想让 UI 立刻出现时用）
    def refresh(self) -> None:
        self._shell.refresh_ui()

    def open_settings(self) -> None:
        """打开「设置」—— 和齿轮菜单 / 托盘里那一项同一个入口。

        插件想在别处（托盘项、按钮）再给一个设置入口时调这个，
        别自己再造一个对话框，否则两边的收尾逻辑会各跑各的。
        """
        try:
            self._shell.settings()
        except Exception as e:
            log(f"打开设置失败: {e}")
