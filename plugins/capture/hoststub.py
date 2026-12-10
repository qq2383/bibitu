"""plugin_host 的空实现。

老 editor.py 里留着四五个 `plugins.set_current_text(...)` 之类的调用，是给
「取字之后让外部插件处理选中词」用的（翻译、搜词之类）。新壳的插件体系是
菜单/页面，不是编辑器内部钩子，这两套不搭界，所以这里只保留接口形状：

    set_current_text / current_text    记住当前选中的词（没人用，但别报错）
    text_actions                       取字后菜单里追加的项，空的
    set_notifier                       外壳想被告知文字变化时的回调，空实现
    clear_text_actions                 清空，保证幂等

哪天真要做「选中词 → 发给某个动作」，把 text_actions 填上就行，editor.py
一行都不用改。
"""

from __future__ import annotations

from typing import Any, Callable

_text: str = ""
_actions: list[Any] = []
_notifier: Callable[[str], None] | None = None


def set_notifier(fn: Callable[[str], None] | None) -> None:
    global _notifier
    _notifier = fn


def set_current_text(text: str) -> None:
    global _text
    _text = text or ""
    if _notifier is not None:
        try:
            _notifier(_text)
        except Exception:
            pass


def current_text() -> str:
    return _text


def text_actions() -> list[Any]:
    return list(_actions)


def clear_text_actions() -> None:
    _actions.clear()
