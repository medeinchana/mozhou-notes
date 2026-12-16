"""Markdown 文本转义修复工具。"""
from __future__ import annotations

import codecs


def fix_markdown(markdown: str) -> str:
    """仅对纯 ASCII 转义串执行 unicode_escape 解码，避免破坏 UTF-8 多字节字符。"""
    if not markdown or not markdown.isascii():
        return markdown
    return codecs.decode(markdown, "unicode_escape")
