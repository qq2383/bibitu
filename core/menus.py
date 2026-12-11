"""菜单注入接口 —— 托盘右键菜单 / 齿轮设置菜单的扩展点。

两个菜单都是「宿主固定项 + 业务注入项」：

    托盘    top（业务，默认） → main（打开主界面 / 设置…） → bottom（业务） → quit（退出）
    齿轮    top（业务） → appearance（主题 / 语言） → main（业务，默认） → bottom（设置…）

固定项由宿主自己注册，业务模块（截图、录屏、图库、插件…）注册到业务分区，
新增入口不用改 tray.py / window.py。

注册的是「描述」不是 QAction：两个菜单每次显示前都按描述重建，所以文案能跟
语言走、勾选态能随时变、条目能临时隐藏，业务方不用管 QAction 的生命周期。

    from core.menus import SETTINGS_MENU, TRAY_MENU
    from core.i18n import T

    TRAY_MENU.add(lambda: T("Capture"), do_capture, key="shot.capture", order=10)

    # 带勾选态：checked 给个 callable，每次弹菜单现问
    TRAY_MENU.add(lambda: T("Freeze"), toggle, key="shot.freeze", order=20,
                  checkable=True, checked=lambda: state.frozen)

    # 子菜单
    lib = TRAY_MENU.add_menu(lambda: T("Library"), key="lib.menu", order=30)
    lib.add(lambda: T("Recent"), open_recent, key="lib.recent")

    # 撤掉
    TRAY_MENU.remove("shot.freeze")

分区内按 order 升序（小的在上），order 相同按注册先后。分区之间有内容时
自动补分隔线，所以业务项默认就与宿主项隔开，不用自己加空项。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtGui import QAction, QActionGroup, QIcon
from PySide6.QtWidgets import QMenu

try:                                # PySide6 自带，用它立即析构；没有就退回 deleteLater
    from shiboken6 import delete as destroy
except ImportError:                 # pragma: no cover
    def destroy(obj: Any) -> None:
        obj.deleteLater()


def _now(v: Any) -> Any:
    """值或取值函数，统一拿到当前值。"""
    return v() if callable(v) else v


@dataclass
class Entry:
    key: str
    section: str
    order: int
    text: Any                                   # str | Callable[[], str]
    owner: str = ""                             # 谁注册的（插件目录名 / "core"）
    callback: Callable[[], None] | None = None
    checkable: bool = False
    checked: Callable[[], bool] | None = None
    group: str | None = None                    # 同 group 的勾选项互斥（本层）
    visible: Callable[[], bool] | None = None
    enabled: Callable[[], bool] | None = None
    icon: Callable[[], QIcon] | None = None
    children: "Registry | None" = None


class Registry:
    """一个菜单的条目表。宿主 fill() 到 QMenu，业务 add() 进条目。"""

    def __init__(self, name: str, sections: tuple[str, ...], main_section: str) -> None:
        self.name = name
        self.sections = sections
        self.main_section = main_section
        self._items: dict[str, Entry] = {}
        self._seq = 0

    # ------------------------------------------------------------ 注册
    def add(
        self,
        text: Any,
        callback: Callable[[], None] | None = None,
        *,
        key: str | None = None,
        section: str | None = None,
        order: int = 100,
        owner: str = "",
        checkable: bool = False,
        checked: Callable[[], bool] | None = None,
        group: str | None = None,
        visible: Callable[[], bool] | None = None,
        enabled: Callable[[], bool] | None = None,
        icon: Callable[[], QIcon] | None = None,
    ) -> str:
        """加一项，返回它的 key（同名 key 重复注册 = 覆盖，位置不变）。"""
        k = self._put(
            text,
            key=key,
            section=section,
            order=order,
            owner=owner,
            callback=callback,
            checkable=checkable,
            checked=checked,
            group=group,
            visible=visible,
            enabled=enabled,
            icon=icon,
        )
        return k

    def add_menu(
        self,
        text: Any,
        *,
        key: str | None = None,
        section: str | None = None,
        order: int = 100,
        owner: str = "",
        visible: Callable[[], bool] | None = None,
        enabled: Callable[[], bool] | None = None,
        icon: Callable[[], QIcon] | None = None,
    ) -> "Registry":
        """加一个子菜单，返回子注册表；往子注册表里 add 就是子菜单项。"""
        sub = Registry(f"{self.name}.{key or 'menu'}", ("main",), "main")
        self._put(
            text,
            key=key,
            section=section,
            order=order,
            owner=owner,
            visible=visible,
            enabled=enabled,
            icon=icon,
            children=sub,
        )
        return sub

    def _put(
        self,
        text: Any,
        *,
        key: str | None,
        section: str | None,
        order: int,
        owner: str = "",
        callback: Callable[[], None] | None = None,
        checkable: bool = False,
        checked: Callable[[], bool] | None = None,
        group: str | None = None,
        visible: Callable[[], bool] | None = None,
        enabled: Callable[[], bool] | None = None,
        icon: Callable[[], QIcon] | None = None,
        children: "Registry | None" = None,
    ) -> str:
        sec = section or self.main_section
        # 分区名拼错就当场炸，别等界面上莫名其妙少一项
        if sec not in self.sections:
            raise ValueError(f"{self.name}: 未知分区 {sec!r}，可用 {self.sections}")

        self._seq += 1
        k = key or f"{self.name}#{self._seq}"
        self._items[k] = Entry(
            key=k,
            section=sec,
            order=int(order),
            text=text,
            owner=owner,
            callback=callback,
            checkable=checkable or checked is not None,
            checked=checked,
            group=group,
            visible=visible,
            enabled=enabled,
            icon=icon,
            children=children,
        )
        return k

    # ------------------------------------------------------------ 撤销
    def remove(self, key: str) -> bool:
        """撤一项，子菜单里的也认 —— 子项的 key 是全局唯一的，从根上删省事。"""
        if self._items.pop(key, None) is not None:
            return True
        for e in self._items.values():
            if e.children is not None and e.children.remove(key):
                return True
        return False

    def clear(self, section: str | None = None) -> None:
        """清掉某分区（None = 整张表）。宿主重建自己的固定项时用。"""
        if section is None:
            self._items.clear()
            return
        for k in [k for k, e in self._items.items() if e.section == section]:
            del self._items[k]

    def remove_owner(self, owner: str) -> int:
        """把一个注册者加的东西整批撤掉（开发期重载 / 禁用插件时用）。"""
        if not owner:
            return 0
        hit: list[str] = []

        def walk(reg: "Registry") -> None:
            for k, e in list(reg._items.items()):
                if e.owner == owner:
                    hit.append(k)
                    del reg._items[k]
                elif e.children is not None:
                    walk(e.children)

        walk(self)
        return len(hit)

    def keys(self) -> list[str]:
        return list(self._items)

    # ------------------------------------------------------------ 构建
    def has_visible(self) -> bool:
        return any(self._shown(e) for e in self._items.values())

    def fill(self, menu: QMenu) -> None:
        """把条目填进 menu。每次都从头建：先清空，再按分区顺序摆放。

        QMenu.clear() 只删 QAction，子菜单和 QActionGroup 是 QObject，会留在
        menu 底下越堆越多 —— 这里顺手销毁（deleteLater 要等事件循环空闲，
        连弹几次菜单就攒一堆，所以直接析构）。
        """
        menu.clear()
        for orphan in menu.findChildren(QMenu) + menu.findChildren(QActionGroup):
            destroy(orphan)

        groups: dict[str, QActionGroup] = {}
        first = True
        for sec in self.sections:
            items = [e for e in self._sorted(sec) if self._shown(e)]
            if not items:
                continue
            if not first:
                menu.addSeparator()
            first = False
            for e in items:
                menu.addAction(self._action(e, menu, groups))

    def _sorted(self, section: str) -> list[Entry]:
        # sorted 稳定：order 相同时保持注册顺序
        return sorted(
            (e for e in self._items.values() if e.section == section),
            key=lambda e: e.order,
        )

    @staticmethod
    def _shown(e: Entry) -> bool:
        if e.visible is not None and not _now(e.visible):
            return False
        if e.children is not None and not e.children.has_visible():
            return False        # 子菜单空了就整项不显示，别摆个点不开的箭头
        return True

    def _action(self, e: Entry, menu: QMenu, groups: dict[str, QActionGroup]) -> QAction:
        a = QAction(menu)
        a.setText(str(_now(e.text)))

        if e.icon is not None:
            ic = _now(e.icon)
            if ic is not None:
                a.setIcon(ic)

        if e.children is not None:
            sub = QMenu(a.text(), menu)
            e.children.fill(sub)
            a.setMenu(sub)

        if e.callback is not None:
            a.triggered.connect(lambda _checked=False, cb=e.callback: cb())

        if e.checkable:
            a.setCheckable(True)
            if e.checked is not None:
                a.setChecked(bool(_now(e.checked)))

        if e.enabled is not None:
            a.setEnabled(bool(_now(e.enabled)))

        if e.group:
            g = groups.get(e.group)
            if g is None:
                g = groups[e.group] = QActionGroup(menu)
                g.setExclusive(True)
            g.addAction(a)

        return a


# 两个全局注册表：业务模块直接 import 往里 add，不必拿到 Tray / MainWindow 对象
TRAY_MENU = Registry("tray", ("top", "main", "bottom", "quit"), "top")
SETTINGS_MENU = Registry("setting", ("top", "appearance", "main", "bottom"), "main")


# ---------------------------------------------------------------- 设置面板
@dataclass
class Panel:
    key: str
    text: Any                                   # str | Callable[[], str]
    factory: Callable[[Any], Any]               # parent -> QDialog 实例
    order: int = 100
    owner: str = ""
    on_saved: Callable[[], None] | None = None  # 用户点了「确定」之后跑


class PanelRegistry:
    """设置面板表。齿轮菜单和托盘里的「设置…」都开这里注册的面板。

    为什么不挂在菜单项的回调上：设置面板要走「打开 → 改 → 确定 → 收尾」，
    收尾（重装热键、刷界面）必须在对话框关掉之后才跑，挂在 QAction 上做不到。
    插件只交出「怎么造这个对话框」，什么时候 exec、关掉之后做什么，宿主决定。
    """

    def __init__(self) -> None:
        self._items: dict[str, Panel] = {}
        self._seq = 0

    def add(
        self,
        text: Any,
        factory: Callable[[Any], Any],
        *,
        key: str | None = None,
        order: int = 100,
        owner: str = "",
        on_saved: Callable[[], None] | None = None,
    ) -> str:
        self._seq += 1
        k = key or f"panel#{self._seq}"
        self._items[k] = Panel(k, text, factory, int(order), owner, on_saved)
        return k

    def remove(self, key: str) -> bool:
        return self._items.pop(key, None) is not None

    def remove_owner(self, owner: str) -> int:
        if not owner:
            return 0
        drop = [k for k, p in self._items.items() if p.owner == owner]
        for k in drop:
            del self._items[k]
        return len(drop)

    def all(self) -> list[Panel]:
        return sorted(self._items.values(), key=lambda p: (p.order, p.key))

    def has_visible(self) -> bool:
        return bool(self._items)

    def __len__(self) -> int:
        return len(self._items)


SETTINGS_PANELS = PanelRegistry()
