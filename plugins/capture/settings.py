# -*- coding: utf-8 -*-
"""
Bibitu 设置：settings.json 的读写 + 全局热键的解析/格式化。

单独成模块的原因：bibitu.py、pin.py、prefs.py 都要读配置，
互相 import 会成环。这里只做纯数据，不依赖 Qt（读窗口在 prefs.py）。

配置文件位置（按顺序，取第一个可用的）：
    1. exe / 脚本同目录的 settings.json   —— 绿色版：整个文件夹拷走，设置跟着走
    2. %APPDATA%\\Bibitu\\settings.json    —— 上一处不可写（比如塞进 Program Files）

写坏的字段一律回落到默认值，不让程序因为一个设置项起不来。
"""

import json
import os
import sys

APP_NAME = "Bibitu"

# ---------------------------------------------------------------- 默认值
# 1.3 起出厂热键从 Alt+X 换成 Alt+Q：Alt+X 在键盘最下排，单手按要够；
# Q 在 W 左边，手腕不用挪，和「左手小指按 Alt、无名指按 Q」的姿势对得上
DEFAULT_HOTKEY = "Alt+Q"
# 曾经的出厂值。配置里如果还是它，说明用户没改过，跟着换成新出厂值
_OLD_DEFAULT_HOTKEYS = {"ALT+X"}

DEFAULT_DELAY_HOTKEY = "Alt+Shift+Q"

# 录屏热键：截图那颗键是 Alt+Q，录屏跟一个 Alt+W —— 同一排相邻，手腕不用挪，
# 而且「Q 截图 / W 录像」不用另记一套逻辑。Alt+R 更贴 Record，但 R 在中排，
# 单手按要挪手腕；这颗键一天按不了几次，还是以「和截图连着按顺手」为准
DEFAULT_RECORD_HOTKEY = "Alt+W"

# 播放记录 / 最近的地址最多留几条。表里同时背着「上次看到哪」，
# 留太少会把没看完的挤掉，留太多下拉就看不清了
HISTORY_MAX = 30

# 图库排序方式（白名单，同时也是菜单顺序）。改这里要同步 gallery_page._key()
SORTS = ("date_desc", "date_asc", "name_asc", "name_desc", "size_desc", "size_asc")

DEFAULTS = {
    "hotkey": DEFAULT_HOTKEY,      # 全局截图热键，见 parse_hotkey()
    # 延时截图热键：等 3 秒再弹遮罩，专门截下拉菜单 / hover 提示 / 右键菜单
    # （按热键那一刻这些东西就收了，只有延时能截到）。
    # 选 Alt+Shift+Q 是因为它和截图热键同一个键位，手腕不用挪；
    # 但输入法常抢 Alt+Shift，被占了就在设置里换掉
    "delay_hotkey": DEFAULT_DELAY_HOTKEY,
    # 录屏热键：按一下弹选区遮罩，和点顶栏「录屏」是同一条路；录制中再按 = 停
    "record_hotkey": DEFAULT_RECORD_HOTKEY,
    "auto_save": True,             # 复制的同时往存档目录落一份
    "save_dir": "",                # 空 = 用 default_save_dir()
    "default_color": 0,            # 新标注的默认颜色下标（对应 editor.COLORS）
    "default_width": 3,            # 新标注的默认线宽
    "default_text_size": 15,       # 新文字标注的默认字号（像素）
    "filename_template": "Bibitu_{date}_{time}",   # 存档文件名模板，见 naming.py
    "pin_on_top": True,            # 钉屏是否置顶
    # 图库页的排布：排序方式 + 缩略图边长。放这里而不是 QSettings，
    # 是为了跟着 app 走（两个 app 的 data/<slug>/capture/capture.json 各自独立）
    "gallery_sort": "date_desc",   # date_desc / date_asc / name_asc / name_desc / size_desc / size_asc
    "gallery_thumb": 160,          # 缩略图边长（像素），见 gallery_page.SIZES
    # 左栏「文件夹」组里用户自己加的目录（绝对路径）。以前只活一次会话，
    # 关掉就没了 —— 加了几次之后没人想再加一遍，所以落盘
    "gallery_dirs": [],
    # 网络流（m3u8）走本地中转时，把分片缓存到 %LOCALAPPDATA%\Bibitu\stream 并预读：
    # 拖回看过的地方、重播、重开同一个片子都不用再走网络。关掉就退回「直连优先、失败才中转」
    "stream_cache": True,
    # 主窗体的窗口开关
    "main_w": 1180,                # 上次的主窗体尺寸与位置，下次打开还原
    "main_h": 760,
    "main_x": -1,                  # -1 = 没记过，居中打开
    "main_y": -1,
    # 界面语言："auto" = 跟随系统。取值是 i18n 扫到的语言代码（lang/<code>.json
    # 的文件名），不是固定清单 —— 用户加语言包不需要改这里，也不需要改程序
    # （i18n 反过来不 import settings，免得成环，所以这里只存字符串）
    "language": "auto",
    # AI 预留（F20a）：只占位，没有任何代码会读它们去联网。
    # 真要启用时，调用方必须自己负责密钥存放与隐私告知。
    "ai_endpoint": "",
    "ai_key": "",
    # 播放倍速。跨会话记住：看短剧 / 教程的人习惯常年 1.5x，
    # 每次开窗回到 1.0 等于每次都要重设一遍。档位清单在 video.RATES
    "player_rate": 1.0,
    # 播放记录：最近播过的流 + 看到第几秒。每条
    #   {"u": 地址, "r": Referer, "t": 秒, "d": 总长秒, "at": 写入时刻}
    # 进度和地址放一张表，不另开一条 —— 「最近播过」和「上次看到哪」
    # 说的本来就是同一件事，分开存只会对不上。只存用户自己打开的地址，
    # 不上传、不嗅探。见 video_player._save_position()
    "url_history": [],
}

# 字号上下限，和 editor.SIZE_MIN / SIZE_MAX 对齐。settings 不 import editor
# （editor 依赖 Qt），所以这里单独写死一份，测试会核对两边一致。
TEXT_SIZE_MIN, TEXT_SIZE_MAX = 8, 220


# ---------------------------------------------------------------- 路径
def _app_base() -> str:
    """插件的可写目录：<程序目录>/data/<slug>/capture/。

    老版本是「配置跟着 exe 走」，搬进插件后必须落到壳给每个 app 划的
    data/<slug>/ 里，否则两个 app 会抢同一份 settings.json。
    """
    from core.paths import data_dir
    d = os.path.join(data_dir(), "capture")
    os.makedirs(d, exist_ok=True)
    return d


def default_save_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Pictures", APP_NAME)


def config_path() -> str:
    """配置文件的完整路径。第一处不可写就退到 %APPDATA%。"""
    local = os.path.join(_app_base(), "capture.json")
    if os.path.exists(local):
        return local
    base = _app_base()
    try:
        probe = os.path.join(base, ".write_test")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("")
        os.remove(probe)
        return local
    except Exception:
        pass
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(appdata, APP_NAME)
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return os.path.join(d, "capture.json")


# ---------------------------------------------------------------- 校验
def _coerce(key, val):
    """把用户手改过的值收拾成能用的类型。收拾不了就返回默认值。"""
    dflt = DEFAULTS[key]
    if key in ("hotkey", "delay_hotkey", "record_hotkey"):
        if isinstance(val, str) and parse_hotkey(val):
            return format_hotkey(*parse_hotkey(val))
        return dflt
    if key in ("main_w", "main_h"):
        try:
            v = int(val)
        except Exception:
            return dflt
        return max(720, min(6000, v))
    if key in ("main_x", "main_y"):
        try:
            return int(val)
        except Exception:
            return dflt
    if key in ("auto_save", "pin_on_top", "stream_cache"):
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.strip().lower() in ("1", "true", "yes", "on")
        return dflt
    if key == "gallery_sort":
        # 白名单：手改成乱七八糟的值就回默认，别让图库按一个不存在的键排
        return val if val in SORTS else dflt
    if key == "gallery_thumb":
        try:
            return max(90, min(260, int(val)))
        except Exception:
            return dflt
    if key == "save_dir":
        return val.strip() if isinstance(val, str) else dflt
    if key == "gallery_dirs":
        # 只留字符串路径，去重、限长、限个数。坏条目跳过就行 ——
        # 一个手改坏的目录不该让整个左栏空掉
        if not isinstance(val, list):
            return []
        out = []
        for it in val:
            if isinstance(it, str):
                p = it.strip()
            elif isinstance(it, dict):
                p = str(it.get("p") or it.get("path") or "").strip()
            else:
                p = ""
            if p and p not in out:
                out.append(p[:1024])
        return out[:20]
    if key == "language":
        # 这里只做「像不像个语言代码」的粗筛，真正的解析在 i18n.resolve()：
        # settings 不 import i18n（i18n 要读 lang/ 目录，属于界面层的事）
        if isinstance(val, str) and val.strip():
            v = val.strip().replace("-", "_")
            return v[:16]
        return dflt
    if key == "default_color":
        try:
            return max(0, min(20, int(val)))
        except Exception:
            return dflt
    if key == "default_width":
        try:
            return max(1, min(12, int(val)))
        except Exception:
            return dflt
    if key == "default_text_size":
        try:
            return max(TEXT_SIZE_MIN, min(TEXT_SIZE_MAX, int(val)))
        except Exception:
            return dflt
    if key == "filename_template":
        # 只做长度和空值兜底：花括号、非法字符留给 naming.expand 处理，
        # 这里要是「校验不通过就回默认」，用户改一半存盘就会被悄悄丢掉
        if isinstance(val, str) and val.strip():
            return val.strip()[:120]
        return dflt
    if key in ("ai_endpoint", "ai_key"):
        # 预留字段：坏值一律回落空串，绝不能因为一个预留配置项让程序起不来
        return val.strip() if isinstance(val, str) else dflt
    if key == "player_rate":
        # 只做范围兜底：具体档位（0.5/0.75/1/1.25/1.5/2…）由 video.RATES 决定，
        # 这里不认识档位清单，免得两边各写一份、改一处漏一处
        try:
            v = float(val)
        except Exception:
            return dflt
        if not (0.25 <= v <= 4.0):
            return dflt
        return round(v, 2)
    if key == "url_history":
        # 手改坏了就当空的：历史只是方便，不是数据
        if not isinstance(val, list):
            return []
        out = []
        for it in val:
            if isinstance(it, str) and it.strip():
                out.append({"u": it.strip()[:2048], "r": ""})
            elif isinstance(it, dict) and isinstance(it.get("u"), str) and it["u"].strip():
                rec = {"u": it["u"].strip()[:2048],
                       "r": str(it.get("r") or "")[:2048]}
                # 进度三件套：位置 / 总长 / 写入时刻。缺一个或值不对就当没记过 ——
                # 宁可从头播，也不能拿一个脏数字把画面停在半路
                try:
                    t = float(it.get("t") or 0)
                    d = float(it.get("d") or 0)
                    at = int(it.get("at") or 0)
                except Exception:
                    t = d = at = 0
                # t 可以是 0：那表示「看完了 / 从头」，不是「没记录」——
                # 有没有记录看 at，别把 0 也当成脏值丢掉
                if 0 <= t < 86400 and 0 < d < 86400 and at > 0:
                    rec.update(t=round(t, 1), d=round(d, 1), at=at)
                out.append(rec)
        return out[:HISTORY_MAX]
    return dflt


def _normalize(raw: dict) -> dict:
    out = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return out
    for k in DEFAULTS:
        if k in raw:
            out[k] = _coerce(k, raw[k])
    return out


# ---------------------------------------------------------------- 读写
_cache = None


def _migrate_hotkey(raw):
    """老配置里的旧出厂热键换成新的。返回 (raw, 改过没有)。

    只在值仍是旧出厂值时动手 —— 用户自己录过的组合键一律不碰，
    否则就是「升级把人家设置吃了」。
    """
    if not isinstance(raw, dict):
        return raw, False
    hk = raw.get("hotkey")
    if isinstance(hk, str) and hk.strip().upper() in _OLD_DEFAULT_HOTKEYS:
        raw = dict(raw)
        raw["hotkey"] = DEFAULT_HOTKEY
        return raw, True
    return raw, False


def load(force: bool = False) -> dict:
    """读配置。同一进程内缓存，改完调 save() 会刷新缓存。"""
    global _cache
    if _cache is not None and not force:
        return _cache
    raw = {}
    path = config_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raw = {}
    except Exception:
        raw = {}
    raw, migrated = _migrate_hotkey(raw)
    _cache = _normalize(raw)
    if migrated:
        # 迁移当场落盘，别每次启动都算一遍；写不进去也不影响这次运行
        save(_cache)
    return _cache


def save(cfg: dict) -> bool:
    """原子写：先写 .tmp 再 replace，避免断电留半个文件。"""
    global _cache
    cfg = _normalize(cfg)
    path = config_path()
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        _cache = cfg
        return True
    except Exception:
        return False


def reset() -> dict:
    global _cache
    _cache = dict(DEFAULTS)
    return _cache


def save_dir(cfg: dict = None) -> str:
    """实际使用的存档目录（绝对路径）。

    空值 = 默认 Pictures\\Bibitu；`~` 展开；相对路径按「文档」目录补，
    不按进程当前目录算 —— 打包后 cwd 是 exe 所在文件夹，跟着它跑会
    把图存进程序目录里。
    """
    cfg = cfg or load()
    raw = cfg.get("save_dir") or ""
    raw = raw.strip().strip('"').strip("'")
    if not raw:
        return default_save_dir()
    d = os.path.expanduser(raw)
    if not os.path.isabs(d):
        d = os.path.join(os.path.expanduser("~"), "Documents", d)
    return os.path.abspath(d)


def ensure_save_dir(cfg: dict = None) -> str:
    """给文件对话框用的起始目录：**保证存在**。

    目录不存在时 QFileDialog 不会报错，只会悄悄退回进程当前目录 ——
    打包后那就是程序文件夹，用户看到的就是「定位不到设置里的文件夹」。
    所以这里先建出来；建不出来（盘符没了 / 无权限）就退到图片库、主目录。
    """
    d = save_dir(cfg)
    try:
        os.makedirs(d, exist_ok=True)
        if os.path.isdir(d):
            return d
    except Exception:
        pass
    for p in (os.path.join(os.path.expanduser("~"), "Pictures"),
              os.path.expanduser("~")):
        if p and os.path.isdir(p):
            return p
    return ""


# ---------------------------------------------------------------- 热键
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x1, 0x2, 0x4, 0x8
MOD_NOREPEAT = 0x4000

MOD_BY_NAME = {"Ctrl": MOD_CONTROL, "Alt": MOD_ALT, "Shift": MOD_SHIFT, "Win": MOD_WIN}
NAME_BY_MOD = {v: k for k, v in MOD_BY_NAME.items()}
# 显示顺序固定，避免 "Shift+Alt" 和 "Alt+Shift" 两种写法
MOD_ORDER = ("Ctrl", "Alt", "Shift", "Win")

# 单键热键只对这些放开：可打印键不配修饰会直接注册失败
_NAMED_VK = {
    "PrintScreen": 0x2C, "PrtSc": 0x2C, "PrtScn": 0x2C,
    "Insert": 0x2D, "Ins": 0x2D,
    "Delete": 0x2E, "Del": 0x2E,
    "Home": 0x24, "End": 0x23,
    "PageUp": 0x21, "PgUp": 0x21,
    "PageDown": 0x22, "PgDn": 0x22,
    "Pause": 0x13, "Tab": 0x09, "Space": 0x20,
}


def key_to_vk(name: str):
    """按键名 -> Win32 虚拟键码。认不出来返回 None。"""
    if not name:
        return None
    n = name.strip()
    if len(n) == 1:
        ch = n.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
        return None
    up = n.upper()
    if up.startswith("F") and up[1:].isdigit():
        i = int(up[1:])
        if 1 <= i <= 24:
            return 0x70 + i - 1
        return None
    for k, v in _NAMED_VK.items():
        if k.lower() == n.lower():
            return v
    return None


def vk_to_key(vk: int) -> str:
    """Win32 虚拟键码 -> 按键名。反查不到就返回空串。"""
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x70 + 1}"
    for k, v in _NAMED_VK.items():
        if v == vk and len(k) > 2:
            return k
    return ""


def parse_hotkey(text: str):
    """'Alt+X' -> (MOD_ALT, 0x58)。不合法返回 None。

    合法性：至少一个非 Win 的修饰键（Win 单按会被系统吃掉），或者
    主键是 F1~F24 / PrintScreen 这类天生适合单按的键。
    """
    if not isinstance(text, str):
        return None
    parts = [p.strip() for p in text.split("+") if p.strip()]
    if not parts:
        return None
    mods = 0
    key = parts[-1]
    for p in parts[:-1]:
        m = MOD_BY_NAME.get(p) or MOD_BY_NAME.get(p.title())
        if not m:
            return None
        mods |= m
    vk = key_to_vk(key)
    if vk is None:
        return None
    if mods == 0:
        # 无修饰键：只有功能键和 PrintScreen 能单按
        if not (0x70 <= vk <= 0x87 or vk == 0x2C):
            return None
    elif mods == MOD_WIN:
        # 纯 Win+字母 会被系统/其他软件大量占用，不给选
        return None
    return mods, vk


def format_hotkey(mods: int, vk: int) -> str:
    """(mods, vk) -> 'Alt+X'。修饰键按 Ctrl/Alt/Shift/Win 的固定顺序输出。"""
    names = [n for n in MOD_ORDER if mods & MOD_BY_NAME[n]]
    key = vk_to_key(vk) or "?"
    return "+".join(names + [key]) if names else key


def hotkey_mods_only(mods: int) -> str:
    """只显示修饰键部分，捕获组合键时用来做实时预览。"""
    return "+".join(n for n in MOD_ORDER if mods & MOD_BY_NAME[n])
