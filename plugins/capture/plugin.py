"""截图插件 —— 这个 app 的主打功能。

搬自 bibitu_old，装配关系原样保留：

    全局热键  →  Overlay（全屏遮罩）
                  └─ 底图 = 整屏截图（grabWindow）
                  └─ 标注/取字/撤销/导出 = editor.AnnoEditor（1400 行，一行没改）
                  └─ 收尾 = after_copy / after_save / after_pin

插件这边只负责三件壳相关的事：

1. 把 Overlay 挂到托盘菜单和两颗热键上
2. 截图前把主窗口藏掉（否则每张截图都带着自己的窗口），收尾再叫回来
3. 热键注册失败要说人话（被输入法/别的软件占了是最常见的原因）

热键走平台后端（Win = RegisterHotKey，Mac = Carbon RegisterEventHotKey）——
截图工具必须在别的程序在前台时也能响应，Qt 的 QShortcut 做不到这一点。
"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from core.paths import log

from . import settings as CFG
from .hotkeys import HotkeyFilter
from .hotkeys import register as hk_register
from .hotkeys import unregister as hk_unregister
from .overlay import Overlay
from .platform_backend import (
    IS_MAC,
    RECORDING_AVAILABLE,
    check_screen_permission,
    open_permission_settings,
    request_screen_permission,
)

API_VERSION = 2

# 注册 id 用两个不常见的值，避免和别的程序撞（热键 id 只在本进程内唯一，
# 但排查问题时一眼能认出来是谁）
HK_MAIN = 0xB1B1
HK_DELAY = 0xB1B2
HK_REC = 0xB1B3

DELAY_SECONDS = 3

_api = None
_overlay = None
_gallery = None
_filter: HotkeyFilter | None = None
_main_hidden = False
_flow = None


# ------------------------------------------------------------------ 主窗口
def _win():
    """壳的主窗口。插件不该碰壳内部，但「截图时先躲起来」只有壳知道窗口在哪。"""
    return getattr(getattr(_api, "_shell", None), "window", None)


def _hide_main() -> None:
    global _main_hidden
    w = _win()
    if w is not None and w.isVisible():
        w.hide()
        _main_hidden = True


def _show_main() -> None:
    global _main_hidden
    if not _main_hidden:
        return
    _main_hidden = False
    w = _win()
    if w is None:
        return
    try:
        w.show()
        w.raise_()
        w.activateWindow()
    except Exception as e:
        log(f"[capture] 主窗口恢复失败: {e}")


# ------------------------------------------------------------------ 录屏 / 打开
def _mac_recording_notice() -> None:
    """Mac 录屏还没接 —— 说清楚，别让用户以为按钮坏了。"""
    from PySide6.QtWidgets import QMessageBox

    QMessageBox.information(
        _win(),
        _api.t("Record screen"),
        _api.t("Screen recording isn't available on macOS yet — "
               "screenshot tools work as usual."),
    )


def _open_permissions() -> None:
    """跳到系统设置，让用户自己打开屏幕录制权限（macOS 不让代码代劳）。"""
    open_permission_settings()
    _api.status(_api.t(
        "Enable Bibitu under Screen & System Audio Recording, then restart the app"
    ))


_startup_permission_checked = False


def _startup_permission() -> None:
    """启动自检：触发系统授权框；被拒过导致框不弹时兜底打开系统设置页。"""
    global _startup_permission_checked
    if _startup_permission_checked:
        return
    _startup_permission_checked = True
    if check_screen_permission() is not False:
        return
    log("[capture] 启动自检：无屏幕录制权限，请求系统授权框")
    request_screen_permission()
    # CGRequestScreenCaptureAccess 在「曾被拒绝」时静默不弹。留 6 秒给用户
    # 读框/点允许；到点仍无权限，说明没弹或被拒，兜底开设置页（每个进程只一次）
    QTimer.singleShot(6000, _startup_permission_fallback)


def _startup_permission_fallback() -> None:
    if check_screen_permission() is not False:
        return
    log("[capture] 系统授权框未生效（可能被拒绝过），打开系统设置页兜底")
    open_permission_settings()
    _api.status(_api.t(
        "Screen Recording was denied before — turn Bibitu on in System Settings, "
        "then restart"
    ))


def _deny_capture_no_permission() -> None:
    """无屏幕录制权限：只触发 macOS 系统 TCC 授权框，不再弹自己的对话框。

    系统框才是权威入口，用户点「允许 / 打开系统偏好设置」就能授权。之前这里
    再叠一个 QMessageBox，两个框一起弹，看着重复。底栏补一句重启提示即可。
    """
    log("[capture] 无屏幕录制权限，触发系统授权框")
    request_screen_permission()
    _api.status(_api.t(
        "Allow screen recording in the system popup, then quit and reopen Bibitu"
    ))


def _record() -> None:
    """顶栏/托盘那个「录屏」，以及录屏热键。录制中再按 = 停止。"""
    global _flow
    if not RECORDING_AVAILABLE:
        _mac_recording_notice()
        return
    if IS_MAC and check_screen_permission() is False:
        _deny_capture_no_permission()
        return
    # 截图遮罩开着时按录屏键：先把那张收掉。两个全屏遮罩叠在一起，
    # 上面那个抢键盘、下面那个不响应，看起来就是「按了没反应」
    _close_overlay()
    if _flow is None:
        from .record import RecordingFlow

        _flow = RecordingFlow(_api, _on_record_finish)

    starting = (not _flow.is_busy() and not _flow.is_recording()
                and not _flow.is_stopping())
    if starting:
        # 遮罩抓整屏，主窗留着等于把录像带进自己的窗口
        _hide_main()
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
    _flow.toggle()


def _on_record_finish(ok: bool) -> None:
    """录制结束（或取消）。录成功了把主窗叫回来 —— 用户等了半天要看成品。"""
    if ok and _gallery is not None:
        try:
            _gallery.refresh()
        except Exception as e:
            log(f"[capture] 图库刷新失败: {e}")
    _show_main()


def _open_image() -> None:
    from .viewer import ask_and_open

    n = ask_and_open(_win(), _api)
    if n:
        _api.status(_api.t("Opened {n} images").format(n=n))


def _bar_icon(fn):
    """顶栏图标。壳重建顶栏时会重新调一次，所以颜色永远跟当前主题走。"""
    return lambda: fn(_api.palette.icon)


# ------------------------------------------------------------------ 图库排布菜单
# 键要和 settings.SORTS 对齐（那边是白名单，写错了会被打回默认）
_SORT_LABELS = (
    ("date_desc", "Newest first"),
    ("date_asc", "Oldest first"),
    ("name_asc", "Name A → Z"),
    ("name_desc", "Name Z → A"),
    ("size_desc", "Largest first"),
    ("size_asc", "Smallest first"),
)
_THUMB_LABELS = ((110, "Small"), (160, "Medium"), (220, "Large"))


def _popup_menu(build) -> None:
    """在鼠标处弹一个现建的菜单。

    用鼠标位置而不是按钮位置：顶栏按钮是壳建的，回调里拿不到它。
    点按钮那一刻鼠标就在按钮上，位置是准的。
    """
    from PySide6.QtGui import QCursor
    from PySide6.QtWidgets import QMenu

    m = QMenu(_win())
    build(m)
    m.exec(QCursor.pos())
    # 每点一次现建一个。deleteLater 交给事件循环收，菜单不是每帧重建的东西，
    # 攒不出壳里那种「重建 55 次要稳定」的问题
    m.deleteLater()


def _sort_menu() -> None:
    cur = CFG.load().get("gallery_sort", "date_desc")

    def build(m):
        for key, label in _SORT_LABELS:
            a = m.addAction(_api.t(label))
            a.setCheckable(True)
            a.setChecked(key == cur)
            a.triggered.connect(lambda _=False, k=key: _set_sort(k))

    _popup_menu(build)


def _thumb_menu() -> None:
    cur = int(CFG.load().get("gallery_thumb", 160) or 160)

    def build(m):
        for px, label in _THUMB_LABELS:
            a = m.addAction(f"{_api.t(label)}    {px}px")
            a.setCheckable(True)
            a.setChecked(px == cur)
            a.triggered.connect(lambda _=False, p=px: _set_thumb(p))

    _popup_menu(build)


def _set_sort(key: str) -> None:
    """改排序。图库页还在就当场重排；没建过就只写配置，建的时候自然读到。"""
    if _gallery is not None:
        _gallery.set_sort(key)
    else:
        cfg = CFG.load()
        cfg["gallery_sort"] = key
        CFG.save(cfg)


def _set_thumb(px: int) -> None:
    if _gallery is not None:
        _gallery.set_thumb(px)
    else:
        cfg = CFG.load()
        cfg["gallery_thumb"] = px
        CFG.save(cfg)


# ------------------------------------------------------------------ 遮罩
def _close_overlay() -> None:
    global _overlay
    ov = _overlay
    _overlay = None
    if ov is None:
        return
    try:
        ov.close_overlay()
    except Exception:
        try:
            ov.hide()
        except Exception:
            pass


def _on_done() -> None:
    """遮罩收尾：last_saved 有值就是自动存档落盘了，复制的内容 AnnoEditor 已经放进剪贴板。"""
    global _overlay
    ov = _overlay
    _overlay = None
    saved = getattr(ov, "last_saved", None) if ov is not None else None
    if _gallery is not None:
        try:
            _gallery.refresh()
        except Exception as e:
            log(f"[capture] 图库刷新失败: {e}")
    _show_main()
    if saved:
        _api.status(f"{_api.t('Copied to clipboard')} · {saved}")
    elif ov is not None:
        _api.status(_api.t("Capture cancelled"))


def _open_overlay() -> None:
    global _overlay
    # Mac 上没屏幕录制权限时抓屏只有桌面、其它窗口全丢。弹出来也是坏遮罩，
    # 不如在这儿拦住并说人话。初始化时已注册托盘授权入口，这里复用同一句提示。
    if IS_MAC and check_screen_permission() is False:
        _deny_capture_no_permission()
        return

    # 托盘菜单/右键菜单还在屏幕上时立刻抓屏，菜单会被拍进去。先把事件跑完
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
    _hide_main()
    if app is not None:
        app.processEvents()

    try:
        _overlay = Overlay()
    except Exception as e:
        _show_main()
        log(f"[capture] 遮罩创建失败: {e}")
        _api.status(f"{_api.t('Capture failed')}: {e}")
        return
    _overlay.finished.connect(_on_done)
    _overlay.show()
    _overlay.raise_()
    _overlay.activateWindow()
    _overlay.setFocus()


def _capture(delay: int = 0) -> None:
    """入口。delay > 0 = 延时截图（截下拉菜单、hover 提示这类一按键就消失的东西）。"""
    # 正在选录制区域 / 确认条开着：截图遮罩压上去会把录制流程的焦点抢走，
    # 用户看到的是两层面板叠在一起，谁都点不动
    if _flow is not None and _flow.is_busy():
        return
    # 连按两次热键 = 先收掉上一张
    _close_overlay()
    if delay <= 0:
        _open_overlay()
        return
    _api.status(
        _api.t("Delayed capture: {n}s — get the screen ready").format(n=delay)
    )
    QTimer.singleShot(delay * 1000, _open_overlay)


# ------------------------------------------------------------------ 热键
def _hotkey_pair(key: str, fallback: tuple[int, int]) -> tuple[int, int]:
    v = CFG.load().get(key) or ""
    return CFG.parse_hotkey(v) or fallback


def _hotkey_text(key: str, fallback: tuple[int, int]) -> str:
    mods, vk = _hotkey_pair(key, fallback)
    return CFG.format_hotkey(mods, vk)


def install_hotkeys() -> bool:
    """按当前设置注册三颗热键。改设置后要重新调一次（先撤再注）。"""
    global _filter
    if _filter is None:
        app = QApplication.instance()
        if app is None:
            return False
        _filter = HotkeyFilter()
        app.installNativeEventFilter(_filter)
        _filter.bind(HK_MAIN, lambda: _capture(0))
        _filter.bind(HK_DELAY, lambda: _capture(DELAY_SECONDS))
        _filter.bind(HK_REC, _record)

    for hk in (HK_MAIN, HK_DELAY, HK_REC):
        hk_unregister(hk)

    ok_main = ok_delay = ok_rec = False
    mods, vk = _hotkey_pair("hotkey", (CFG.MOD_ALT, 0x51))
    if hk_register(HK_MAIN, mods, vk):
        ok_main = True
    else:
        log(f"[capture] 热键 {CFG.format_hotkey(mods, vk)} 注册失败（大概被别的程序占了）")

    mods2, vk2 = _hotkey_pair("delay_hotkey", (CFG.MOD_ALT | CFG.MOD_SHIFT, 0x51))
    if hk_register(HK_DELAY, mods2, vk2):
        ok_delay = True
    else:
        log(f"[capture] 延时热键 {CFG.format_hotkey(mods2, vk2)} 注册失败")

    mods3, vk3 = _hotkey_pair("record_hotkey", (CFG.MOD_ALT, 0x57))
    if not RECORDING_AVAILABLE:
        # Mac 录屏后端还没接，别注册一颗按下去没反应的键
        hk_unregister(HK_REC)
        ok_rec = True
    elif hk_register(HK_REC, mods3, vk3):
        ok_rec = True
    else:
        log(f"[capture] 录屏热键 {CFG.format_hotkey(mods3, vk3)} 注册失败")

    if ok_main:
        _api.status(
            _api.t("Ready — press {key} to capture").format(
                key=CFG.format_hotkey(mods, vk)
            )
        )
        if not ok_delay:
            log("[capture] 延时热键不可用，托盘里那一项仍可点")
    else:
        _api.status(
            _api.t(
                "{key} is taken by another program — use the tray menu instead"
            ).format(key=CFG.format_hotkey(mods, vk))
        )
    if not ok_rec:
        # 录屏键单独说一句：它和截图键互不影响，被占了一般是输入法 /
        # 录屏软件抢走了，用户得知道去设置里换一颗
        _api.status(
            _api.t("{key} is taken by another program — record from the tray menu").format(
                key=CFG.format_hotkey(mods3, vk3)
            )
        )
    return ok_main


def uninstall_hotkeys() -> None:
    hk_unregister(HK_MAIN)
    hk_unregister(HK_DELAY)
    hk_unregister(HK_REC)


# ------------------------------------------------------------------ 注册
def _make_page():
    """页面工厂。壳只在新 key 出现时调一次，所以顺手存下引用给刷新用。"""
    global _gallery
    from .gallery_page import GalleryPage

    _gallery = GalleryPage(_api)
    return _gallery


def register(api) -> None:
    global _api
    _api = api

    hot_main = lambda: f"{api.t('Capture')}\t{_hotkey_text('hotkey', (CFG.MOD_ALT, 0x51))}"
    hot_delay = lambda: (
        f"{api.t('Delayed capture (3s)')}\t"
        f"{_hotkey_text('delay_hotkey', (CFG.MOD_ALT | CFG.MOD_SHIFT, 0x51))}"
    )
    hot_rec = lambda: (
        f"{api.t('Record screen')}\t"
        f"{_hotkey_text('record_hotkey', (CFG.MOD_ALT, 0x57))}"
    )

    # 托盘：三颗热键对应的入口放最上面，截图工具最高频的就是这几下。
    # 只留「按一下就有反应」的东西 —— 打开存档目录 / 打开图片这类低频入口
    # 顶栏和图库里都有，塞进托盘只是让右键菜单变长
    api.tray_menu.add(hot_main, lambda: _capture(0), key="capture.now", order=10)
    api.tray_menu.add(
        hot_delay, lambda: _capture(DELAY_SECONDS), key="capture.delay", order=11
    )
    if RECORDING_AVAILABLE:
        api.tray_menu.add(hot_rec, _record, key="capture.tray.rec", order=12)
    else:
        api.tray_menu.add(
            lambda: f"{api.t('Record screen')}\t{api.t('not available on macOS yet')}",
            _mac_recording_notice,
            key="capture.tray.rec.na",
            order=12,
        )

    # 顶栏：截图 / 录屏 / 打开。三个都是真功能，点了就干活
    from . import icons

    api.bar.add(
        lambda: f"{api.t('Capture')}  ({_hotkey_text('hotkey', (CFG.MOD_ALT, 0x51))})",
        lambda: _capture(0),
        key="capture.bar.shot",
        section="left",
        order=10,
        icon=_bar_icon(icons.shot_icon),
    )
    if RECORDING_AVAILABLE:
        api.bar.add(
            lambda: f"{api.t('Record screen')}  ({_hotkey_text('record_hotkey', (CFG.MOD_ALT, 0x57))})",
            _record,
            key="capture.bar.rec",
            section="left",
            order=11,
            icon=_bar_icon(icons.record_icon),
        )
    api.bar.add(
        lambda: api.t("Open an image"),
        _open_image,
        key="capture.bar.open",
        section="left",
        order=12,
        icon=_bar_icon(icons.open_icon),
    )

    # 顶栏右侧：图库的排布开关。右侧是壳给「视图类」控件留的位置，
    # 紧贴齿轮，不和左边三个「干活」按钮抢地方
    api.bar.add(
        lambda: api.t("Sort by"),
        _sort_menu,
        key="capture.bar.sort",
        section="right",
        order=10,
        icon=_bar_icon(icons.sort_icon),
    )
    api.bar.add(
        lambda: api.t("Thumbnail size"),
        _thumb_menu,
        key="capture.bar.thumb",
        section="right",
        order=11,
        icon=_bar_icon(icons.grid_icon),
    )

    # 设置入口：注册成「设置面板」，不再单独占齿轮菜单一项 ——
    # 齿轮里的「设置…」和托盘的「设置…」打开的就是这个面板。
    # 以前这里是往 settings_menu 塞一个回调，而宿主那两个入口指向另一段
    # 空实现（只弹「设置窗口还没做」），所以用户点哪边都没反应。
    api.settings_panel.add(
        lambda: api.t("Screenshot settings…"),
        _make_prefs,
        key="capture.prefs",
        order=10,
        on_saved=_prefs_saved,
    )

    # 主界面：默认就是「最近截图」，order 压过 demo 插件那页
    api.pages.add(
        lambda: api.t("Screenshots"),
        _make_page,
        key="capture.gallery",
        order=1,
    )

    install_hotkeys()
    if IS_MAC and check_screen_permission() is False:
        # 启动就触发系统 TCC 授权框，别等用户点截图才发现没权限。
        # register() 在事件循环 qapp.exec() 之前跑，直接调会被系统忽略，
        # 延迟到事件循环转起来再请求。
        QTimer.singleShot(1500, _startup_permission)
        api.tray_menu.add(
            lambda: api.t("Grant Screen Recording permission…"),
            _open_permissions,
            key="capture.mac.permission",
            order=13,
        )
        _api.status(
            _api.t("Screen Recording permission needed — approve the system popup "
                   "or see tray menu, then restart")
        )
    api.log(
        f"截图已就绪：{CFG.format_hotkey(*_hotkey_pair('hotkey', (CFG.MOD_ALT, 0x51)))}"
    )


# ------------------------------------------------------------------ 杂项入口
def _make_prefs(parent=None):
    """造一个设置对话框。宿主决定什么时候 exec，插件只管造。"""
    from .prefs import PrefsDialog

    return PrefsDialog(parent)


def _prefs_saved() -> None:
    """用户点了「确定」——必须立刻重装热键。

    改的是「按下去能不能出遮罩」，只写配置文件不重注册的话，
    得重启才生效，等于没改。
    """
    from PySide6.QtWidgets import QMessageBox

    if install_hotkeys():
        return
    QMessageBox.warning(
        _win(),
        _api.t("Screenshot settings"),
        _api.t(
            "Saved, but the new hotkey is taken by another program.\n"
            "It will not work until you pick a different one."
        ),
    )
