"""笔记提示词组装与格式/风格解析器。"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from app.gpt.prompt import BASE_PROMPT
from app.gpt.style_prompts import BUILTIN_STYLE_CATALOG, load_note_skill  # noqa: F401
from app.services.note_style_manager import NoteStyleConfigManager

note_formats: list[dict[str, str]] = [
    {"label": "目录", "value": "toc"},
    {"label": "原片跳转", "value": "link"},
    {"label": "原片截图", "value": "screenshot"},
    {"label": "AI总结", "value": "summary"},
]

note_styles: list[dict[str, str]] = [
    {"label": item["label"], "value": item["value"]}
    for item in BUILTIN_STYLE_CATALOG
]

_FORMAT_ALIASES: dict[str, str] = {
    "toc": "toc",
    "目录": "toc",
    "link": "link",
    "原片跳转": "link",
    "screenshot": "screenshot",
    "原片截图": "screenshot",
    "summary": "summary",
    "ai总结": "summary",
    "ai 总结": "summary",
}


def get_toc_format() -> str:
    return (
        "\n9. **目录**: 在笔记开头自动生成一个基于 `##` 级标题的简洁 Markdown 目录；"
        "目录项中不需要插入原片跳转标记。\n"
    )


def get_link_format() -> str:
    return (
        "\n10. **原片跳转**: 为每个主要章节添加时间戳，使用格式 `*Content-[mm:ss]`。\n"
        "重要：**始终**在章节标题后附加 `*Content-[mm:ss]` 标记，例如："
        "`## AI 的发展史 *Content-[01:23]`。一定是标题在前、插入标记在后。\n"
    )


def get_screenshot_format() -> str:
    return (
        "\n11. **原片截图**: 你收到的截图一般是一个网格，网格的每张图片就是一个时间点，"
        "左上角会包含时间 mm:ss 的格式。请你认真分析每个图片和对应的转写文案，"
        "在最有助于理解的位置插入截图标记；请一定严格按照以下格式返回，否则系统无法解析：\n"
        "- 格式：`*Screenshot-[mm:ss]`\n"
    )


def get_summary_format() -> str:
    return (
        "\n12. **AI总结**: 在笔记末尾加入简短高密度的 AI 生成总结，并且二级标题严格写作 "
        "`## AI 总结`（3~5 句直击主旨与核心收获，禁止套话）。\n"
    )


_FORMAT_BUILDERS: dict[str, Callable[[], str]] = {
    "toc": get_toc_format,
    "link": get_link_format,
    "screenshot": get_screenshot_format,
    "summary": get_summary_format,
}


def _normalize_format_key(raw_format: Any) -> str:
    if not isinstance(raw_format, str):
        return ""
    return _FORMAT_ALIASES.get(raw_format.strip().lower(), "")


def get_format_function(format_type: Any) -> str:
    canonical = _normalize_format_key(format_type)
    builder = _FORMAT_BUILDERS.get(canonical)
    return builder() if builder else ""


def get_style_format(style: Any) -> str:
    if not isinstance(style, str):
        return ""
    cleaned = style.strip()
    return NoteStyleConfigManager().resolve_style_prompt(cleaned) if cleaned else ""


def generate_base_prompt(
    title: Any,
    segment_text: str,
    tags: Any,
    _format: Iterable[Any] | None = None,
    style: str | None = None,
    extras: str | None = None,
) -> str:
    """按基础提示词 + 去重格式项 + 选定风格 + 视觉/补充指令的顺序拼装完整请求文本。"""
    sections: list[str] = [
        BASE_PROMPT.format(
            video_title=title,
            segment_text=segment_text,
            tags=tags,
        )
    ]

    if _format:
        seen: set[str] = set()
        for item in _format:
            canonical = _normalize_format_key(item)
            if not canonical or canonical in seen:
                continue
            seen.add(canonical)
            snippet = get_format_function(canonical)
            if snippet:
                sections.append(snippet)

    if style:
        style_rules = get_style_format(style)
        if style_rules:
            sections.append(style_rules)

    if extras:
        sections.append(str(extras))

    return "\n".join(sections)
