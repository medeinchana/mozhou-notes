"""墨舟笔记 Markdown 结构解析、时间锚点替换与只读 JSON 快照序列化工具。"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from functools import lru_cache
from typing import Any

from pydantic_core import from_json

_SNAPSHOT_MIN_BYTES = 128 * 1024
_SNAPSHOT_MAX_BYTES = 2 * 1024 * 1024
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_SOURCE_PREFIXES = ("> 来源链接：", "来源链接：")


@lru_cache(maxsize=2)
def _decode_cached_snapshot(payload: bytes) -> Any:
    return from_json(payload)


def parse_for_response(raw: bytes) -> Any:
    """按原始字节缓存中等体积的笔记 JSON 解析结果（仅供 HTTP 只读序列化路径使用）。"""
    if _SNAPSHOT_MIN_BYTES <= len(raw) <= _SNAPSHOT_MAX_BYTES:
        return _decode_cached_snapshot(raw)
    return from_json(raw)


def latest_markdown(value: Any) -> str:
    """兼容历史多版本正文结构，始终提取最新一版 Markdown 字符串。"""
    if isinstance(value, list):
        if value and isinstance(value[-1], dict):
            candidate = value[-1].get("content")
            return candidate if isinstance(candidate, str) else ""
        return "\n\n".join(item for item in value if isinstance(item, str))
    return value if isinstance(value, str) else ""


def extract_embedded_vision_images(task_id: str, markdown: str) -> list[dict[str, str]]:
    """按首次出现顺序提取笔记内嵌的 `/media/vision/{task_id}/...` 视觉图像引用。"""
    if not markdown or not task_id:
        return []
    vision_re = re.compile(
        r"!\[([^\]]*)\]\((/media/vision/" + re.escape(task_id) + r"/[^)\s]+)\)"
    )
    seen_urls: set[str] = set()
    extracted: list[dict[str, str]] = []
    for match in vision_re.finditer(markdown):
        alt_text = (match.group(1) or "").strip()
        image_url = (match.group(2) or "").strip()
        if not image_url or image_url in seen_urls:
            continue
        seen_urls.add(image_url)
        extracted.append({"alt": alt_text, "url": image_url})
    return extracted


def prose_lines(lines: list[str]) -> Iterator[tuple[int, int]]:
    """遍历非围栏代码块的正文行，产出 `(行号, 原文字符起始偏移)`。"""
    active_fence = ""
    char_offset = 0
    for idx, line in enumerate(lines):
        fence_hit = _FENCE_OPEN_RE.match(line)
        if active_fence:
            if (
                fence_hit
                and fence_hit.group(1).startswith(active_fence)
                and not line[fence_hit.end() :].strip()
            ):
                active_fence = ""
        elif fence_hit:
            active_fence = fence_hit.group(1)
        else:
            yield idx, char_offset
        char_offset += len(line)


@lru_cache(maxsize=8)
def _compile_marker_pattern(kind: str) -> re.Pattern[str]:
    escaped_kind = re.escape(kind)
    return re.compile(
        rf"(?P<star>\*)?{escaped_kind}-(?P<bracket>\[)?"
        r"(?P<time>(?:\d+:[0-5]\d|\d{2,}):[0-5]\d)(?(bracket)\])(?![:\d])(?(star)\*?)"
    )


def _clock_to_seconds(clock_text: str) -> int:
    acc = 0
    for part in clock_text.split(":"):
        acc = acc * 60 + int(part)
    return acc


def time_markers(markdown: str, kind: str) -> Iterator[tuple[re.Match[str], int]]:
    """扫描正文行中的 `{kind}-MM:SS` / `{kind}-[HH:MM:SS]` 标记并换算为总秒数。"""
    if not markdown:
        return
    pattern = _compile_marker_pattern(kind)
    lines = markdown.splitlines(keepends=True)
    for line_idx, line_start in prose_lines(lines):
        line_end = line_start + len(lines[line_idx])
        for match in pattern.finditer(markdown, line_start, line_end):
            yield match, _clock_to_seconds(match["time"])


def replace_time_markers(
    markdown: str,
    kind: str,
    render: Callable[[re.Match[str], int], str],
) -> str:
    """将正文中的指定类型时间标记按 `render(match, seconds)` 批量替换（跳过代码块）。"""
    if not markdown:
        return markdown
    chunks: list[str] = []
    cursor = 0
    for match, seconds in time_markers(markdown, kind):
        chunks.append(markdown[cursor : match.start()])
        chunks.append(render(match, seconds))
        cursor = match.end()
    chunks.append(markdown[cursor:])
    return "".join(chunks)


def prepend_source_link(markdown: str | None, source_url: str) -> str | None:
    """在笔记首部幂等注入或刷新 `> 来源链接：...` 引用头。"""
    if markdown is None:
        return None
    cleaned_url = (source_url or "").strip()
    if not cleaned_url:
        return markdown

    banner = f"> 来源链接：{cleaned_url}"
    lines = markdown.splitlines()
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(_SOURCE_PREFIXES):
            lines[idx] = banner
            return "\n".join(lines)
        break

    return f"{banner}\n\n{markdown}" if markdown.strip() else banner


def _build_platform_time_url(platform: str, video_id: str, target_seconds: int) -> str | None:
    if platform == "bilibili":
        bili_target = video_id.replace("_p", "?p=")
        joiner = "&" if "?" in bili_target else "?"
        return f"https://www.bilibili.com/video/{bili_target}{joiner}t={target_seconds}"
    if platform == "youtube":
        return f"https://www.youtube.com/watch?v={video_id}&t={target_seconds}s"
    if platform == "douyin":
        return f"https://www.douyin.com/video/{video_id}"
    return None


def replace_content_markers(
    markdown: str,
    video_id: str,
    platform: str = "bilibili",
    *,
    offset_seconds: float = 0,
) -> str:
    """将正文中的 `Content-...` 时间锚点替换为带时间偏移的各平台原片跳转链接。"""

    def _render_jump_link(match: re.Match[str], marker_seconds: int) -> str:
        absolute_seconds = int(marker_seconds + offset_seconds)
        display_clock = (
            f"{absolute_seconds // 60:02d}:{absolute_seconds % 60:02d}"
            if offset_seconds
            else match["time"]
        )
        jump_url = _build_platform_time_url(platform, video_id, absolute_seconds)
        if jump_url is None:
            return f"({display_clock})"
        return f"[原片 @ {display_clock}]({jump_url})"

    return replace_time_markers(markdown, "Content", _render_jump_link)


__all__ = [
    "extract_embedded_vision_images",
    "from_json",
    "latest_markdown",
    "parse_for_response",
    "prepend_source_link",
    "prose_lines",
    "replace_content_markers",
    "replace_time_markers",
    "time_markers",
]
