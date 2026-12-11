"""控制台兼容层。

Windows 上踩过两个坑，都在这里统一处理：

1. `python` 可能指向 C:\\Python27\\python.exe（Python 2.7），跑 Python 3 代码报
   `SyntaxError: Non-ASCII character ... no encoding declared`——这个错误是 Python 2
   独有的（PEP 263），不是代码写错了。
2. 控制台编码是 cp936（GBK）时，print emoji 会抛 UnicodeEncodeError 直接把程序打断。
"""
from __future__ import annotations

import sys


def soften_stdout() -> None:
    """让 print 永远不会因为编码问题抛异常：编不出来的字符退化成 '?'。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def _supported(text: str) -> bool:
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def icon(preferred: str, fallback: str) -> str:
    """当前终端打不出这个符号时，用纯文本替代。"""
    return preferred if _supported(preferred) else fallback


TOOL_ICONS = {
    "search_logs": icon("🔍", "[search]"),
    "read_log": icon("📄", "[read]"),
    "search_knowledge": icon("📚", "[kb]"),
    "submit_diagnosis": icon("✅", "[done]"),
}
