"""主题与 QSS。

一套主题 = 一份 Palette（纯数据）+ 一个 id。QSS 由 Palette 生成，所以加主题
只需要在 THEMES 里加一个常量，不用碰任何界面代码。

四套的取色逻辑：
    dark    深灰底 + 品牌粉强调（旧版主界面的底子，默认）
    light   白底 + 深字，白天看小图不刺眼
    cream   奶油暖白，跟兔子图标的米色底呼应
    pink    粉白，图标本身就是粉的

界面里**不许写死色值**，一律用 Palette 里的字段。
"""

from __future__ import annotations

from dataclasses import dataclass

FONT = "'Microsoft YaHei UI', 'Microsoft YaHei', 'Segoe UI'"


def _rgb(s: str) -> tuple[int, int, int]:
    s = s.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def mix(a: str, b: str, t: float) -> str:
    """把颜色 a 往 b 混 t（0 = 全 a，1 = 全 b），返回 #RRGGBB。

    进度条那三段（底槽 / 已缓存 / 已播）不能各挑一个现成字段凑：p.line
    当底槽放到 p.panel 上只差 3% 亮度，肉眼等于没画。按比例从 panel 往
    text 混，四套主题都自动有层次，换主题不用再加字段。
    """
    t = 0.0 if t < 0 else (1.0 if t > 1 else t)
    ca, cb = _rgb(a), _rgb(b)
    out = [int(round(ca[i] + (cb[i] - ca[i]) * t)) for i in range(3)]
    return "#%02X%02X%02X" % (out[0], out[1], out[2])


@dataclass(frozen=True)
class Palette:
    name: str            # 中文显示名，走 i18n 时用 T(name)
    bg: str              # 内容区
    panel: str           # 顶栏 / 底栏 / 菜单外壳
    line: str            # 分隔线 / 边框
    text: str            # 主文字
    muted: str           # 次要文字
    dim: str             # 最次要（版本号）
    accent: str          # 品牌强调
    accent_hover: str
    accent_down: str
    rec: str             # 录屏红
    surf: str            # 按钮表面
    surf_hover: str
    surf_down: str
    hover: str           # 列表项悬停
    sel: str             # 列表项选中底
    sel_text: str        # 列表项选中字
    menu_bg: str
    menu_sel: str
    scroll: str
    scroll_hover: str
    icon: str            # 图标线条色（齿轮）


DARK = Palette(
    name="Dark",
    bg="#1B1B21", panel="#23232B", line="#2B2B33",
    text="#E6E6F0", muted="#9A9AA8", dim="#71717F",
    accent="#E86A8F", accent_hover="#F0839F", accent_down="#D25A7C",
    rec="#E05B5B",
    surf="#2A2A34", surf_hover="#353542", surf_down="#262631",
    hover="#26262E", sel="#2E3A66", sel_text="#FFFFFF",
    menu_bg="#26262F", menu_sel="#34344A",
    scroll="#3A3A46", scroll_hover="#4A4A58",
    icon="#C9C9D6",
)

LIGHT = Palette(
    name="Light",
    bg="#FFFFFF", panel="#F4F4F7", line="#E3E3EA",
    text="#25252E", muted="#5C5C6A", dim="#9A9AA6",
    accent="#E0567F", accent_hover="#EC6F94", accent_down="#C94872",
    rec="#D95050",
    surf="#E9E9EF", surf_hover="#DEDEE7", surf_down="#D4D4DE",
    hover="#F1F1F5", sel="#E3E8F7", sel_text="#1F2A44",
    menu_bg="#FFFFFF", menu_sel="#F0F0F5",
    scroll="#C9C9D2", scroll_hover="#B4B4C0",
    icon="#4A4A58",
)

CREAM = Palette(
    name="Cream",
    bg="#FBF4E9", panel="#F4EADB", line="#E7D9C4",
    text="#453B2F", muted="#877966", dim="#A99B87",
    accent="#D9704F", accent_hover="#E5835F", accent_down="#C15C3D",
    rec="#C9604E",
    surf="#EDDFC8", surf_hover="#E4D3B8", surf_down="#D9C6A8",
    hover="#F3E9DA", sel="#EADBC6", sel_text="#4A3A26",
    menu_bg="#FBF4E9", menu_sel="#F2E6D3",
    scroll="#DCCAB0", scroll_hover="#CDB997",
    icon="#6B5B47",
)

PINK = Palette(
    name="Pink",
    bg="#FDF4F7", panel="#FAE8EE", line="#F0D6DF",
    text="#4A3038", muted="#8A6F78", dim="#A98F97",
    accent="#E0567F", accent_hover="#EC6F94", accent_down="#C94872",
    rec="#D95050",
    surf="#F3DDE6", surf_hover="#EDD0DC", surf_down="#E5C5D3",
    hover="#F9E8EF", sel="#F3D8E3", sel_text="#5A3340",
    menu_bg="#FDF4F7", menu_sel="#F8E4EC",
    scroll="#ECC9D6", scroll_hover="#DFB2C3",
    icon="#6B4A55",
)

THEMES: dict[str, Palette] = {
    "dark": DARK,
    "light": LIGHT,
    "cream": CREAM,
    "pink": PINK,
}

DEFAULT = "dark"


def get(theme_id: str) -> Palette:
    return THEMES.get(theme_id, THEMES[DEFAULT])


def qss(p: Palette) -> str:
    return f"""
QWidget#main {{ background: {p.bg}; }}
QWidget#topbar {{
    background: {p.panel};
    border-bottom: 1px solid {p.line};
}}
QWidget#footbar {{
    background: {p.panel};
    border-top: 1px solid {p.line};
}}

QLabel {{
    color: {p.muted};
    font-family: {FONT};
    font-size: 12px;
}}
QLabel#status {{ color: {p.muted}; }}
QLabel#version {{ color: {p.dim}; }}

QPushButton {{
    font-family: {FONT};
    font-size: 13px;
}}
QPushButton#primary {{
    background: {p.accent};
    border: none;
    border-radius: 8px;
    color: #FFFFFF;
    padding: 0 16px;
    font-weight: 600;
}}
QPushButton#primary:hover {{ background: {p.accent_hover}; }}
QPushButton#primary:pressed {{ background: {p.accent_down}; }}

QPushButton#rec {{
    background: {p.rec};
    border: none;
    border-radius: 8px;
    color: #FFFFFF;
    padding: 0 14px;
}}

QPushButton#ghost {{
    background: {p.surf};
    border: none;
    border-radius: 8px;
    color: {p.text};
    padding: 0 14px;
}}
QPushButton#ghost:hover {{ background: {p.surf_hover}; }}
QPushButton#ghost:pressed {{ background: {p.surf_down}; }}

QPushButton#iconbtn {{
    background: {p.surf};
    border: none;
    border-radius: 8px;
}}
QPushButton#iconbtn:hover {{ background: {p.surf_hover}; }}
QPushButton#iconbtn:pressed {{ background: {p.surf_down}; }}

QToolButton {{
    font-family: {FONT};
    font-size: 12px;
}}
QToolButton#barbtn {{
    background: transparent;
    border: none;
    border-radius: 8px;
    color: {p.muted};
    padding: 0 8px;
}}
QToolButton#barbtn:hover {{ background: {p.surf}; color: {p.text}; }}
QToolButton#barbtn:pressed {{ background: {p.surf_down}; }}
QToolButton#barbtn:disabled {{ color: {p.dim}; }}

QWidget#content {{ background: {p.bg}; }}
QStackedWidget#stack {{ background: {p.bg}; }}
QWidget#tabbar {{
    background: {p.panel};
    border-bottom: 1px solid {p.line};
}}
QPushButton#tab {{
    background: transparent;
    border: none;
    border-radius: 7px;
    color: {p.muted};
    padding: 0 12px;
    font-size: 12px;
}}
QPushButton#tab:hover {{ background: {p.surf}; color: {p.text}; }}
QPushButton#tab:checked {{ background: {p.accent}; color: #FFFFFF; }}

QListWidget {{
    background: {p.bg};
    border: none;
    outline: none;
    padding: 6px;
}}
QListWidget::item {{
    color: {p.muted};
    border-radius: 8px;
    padding: 6px;
    font-size: 11px;
}}
QListWidget::item:hover {{ background: {p.hover}; }}
QListWidget::item:selected {{ background: {p.sel}; color: {p.sel_text}; }}

QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {p.scroll};
    border-radius: 4px;
    min-height: 32px;
}}
QScrollBar::handle:vertical:hover {{ background: {p.scroll_hover}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

QMenu {{
    min-width: 132px;
    background: {p.menu_bg};
    border: 1px solid {p.line};
    padding: 6px;
    color: {p.text};
    font-family: {FONT};
    font-size: 13px;
}}
QMenu::item {{
    padding: 7px 24px 7px 24px;
    border-radius: 6px;
}}
QMenu::item:selected {{ background: {p.menu_sel}; }}
QMenu::item:disabled {{ color: {p.dim}; }}
QMenu::separator {{
    height: 1px;
    background: {p.line};
    margin: 5px 10px;
}}
QMenu::indicator {{
    width: 12px;
    height: 12px;
    left: 7px;
}}
QMenu::indicator:checked {{
    background: {p.accent};
    border-radius: 6px;
}}

/* ---- 对话框（插件设置窗用） ----------------------------------------
   壳自己的窗口靠 #main / #topbar 的 objectName 上色，对话框是插件临时建
   的、拿不到这些名字，不补这一段的话会变成系统默认的浅灰窗口，深色主题
   下像另一个程序的弹窗。 */
QDialog {{ background: {p.bg}; }}
QDialog QLabel {{ color: {p.text}; font-size: 13px; }}
QDialog QCheckBox {{ color: {p.text}; font-size: 13px; spacing: 8px; }}
QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid {p.line};
    background: {p.surf};
}}
QCheckBox::indicator:checked {{
    background: {p.accent};
    border-color: {p.accent};
}}
QLineEdit {{
    background: {p.surf};
    color: {p.text};
    border: 1px solid {p.line};
    border-radius: 7px;
    padding: 0 10px;
    min-height: 28px;
    font-size: 13px;
    selection-background-color: {p.accent};
    selection-color: #FFFFFF;
}}
QLineEdit:focus {{ border: 1px solid {p.accent}; }}
QPushButton#hotkey {{
    background: {p.surf};
    color: {p.text};
    border: 1px solid {p.line};
    border-radius: 7px;
    min-height: 30px;
    font-size: 13px;
}}
QPushButton#hotkey:hover {{ background: {p.surf_hover}; }}
QPushButton#hotkey:focus {{ border: 1px solid {p.accent}; }}
QFrame#rule {{ background: {p.line}; border: none; }}
"""
