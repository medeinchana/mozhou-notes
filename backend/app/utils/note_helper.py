import re
from collections.abc import Callable, Iterator
from functools import lru_cache

from pydantic_core import from_json


@lru_cache(maxsize=2)
def _parse_snapshot(raw: bytes):
    return from_json(raw)


def parse_for_response(raw: bytes):
    """仅供详情和进度接口只读序列化。按实际字节复用，避免同名覆盖后读到旧正文。"""
    if 128 * 1024 <= len(raw) <= 2 * 1024 * 1024:
        return _parse_snapshot(raw)
    return from_json(raw)


def latest_markdown(value) -> str:
    """旧版笔记可能保存多个正文版本，读取最新一版。"""
    if isinstance(value, list):
        if value and isinstance(value[-1], dict):
            value = value[-1].get("content")
        else:
            value = "\n\n".join(part for part in value if isinstance(part, str))
    return value if isinstance(value, str) else ""


def extract_embedded_vision_images(task_id: str, markdown: str) -> list[dict[str, str]]:
    """提取 Markdown 中内联引用的本任务 `/media/vision/{task_id}/...` 图片（按出现顺序去重）。"""
    pattern = re.compile(r"!\[([^\]]*)\]\((/media/vision/" + re.escape(task_id) + r"/[^)\s]+)\)")
    seen: set[str] = set()
    results: list[dict[str, str]] = []
    for match in pattern.finditer(markdown or ""):
        alt = (match.group(1) or "").strip()
        url = (match.group(2) or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        results.append({"alt": alt, "url": url})
    return results


def prose_lines(lines: list[str]) -> Iterator[tuple[int, int]]:
    """跳过围栏代码块，避免把示例代码里的注释和字符串改成章节或链接。"""
    fence = ""
    offset = 0
    for index, line in enumerate(lines):
        match = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            if match and match[1].startswith(fence) and not line[match.end():].strip():
                fence = ""
        elif match:
            fence = match[1]
        else:
            yield index, offset
        offset += len(line)


def time_markers(markdown: str, kind: str) -> Iterator[tuple[re.Match, int]]:
    """同时支持累计分钟和时分秒。保留原文位置，避免误替换代码里的同名标记。"""
    pattern = re.compile(
        rf"(?P<star>\*)?{kind}-(?P<bracket>\[)?"
        r"(?P<time>(?:\d+:[0-5]\d|\d{2,}):[0-5]\d)(?(bracket)\])(?![:\d])(?(star)\*?)"
    )
    lines = markdown.splitlines(keepends=True)
    for i, start in prose_lines(lines):
        for match in pattern.finditer(markdown, start, start + len(lines[i])):
            seconds = 0
            for field in match["time"].split(":"):
                seconds = seconds * 60 + int(field)
            yield match, seconds


def replace_time_markers(markdown: str, kind: str, render: Callable[[re.Match, int], str]) -> str:
    parts = []
    pos = 0
    for match, seconds in time_markers(markdown, kind):
        parts.extend((markdown[pos:match.start()], render(match, seconds)))
        pos = match.end()
    parts.append(markdown[pos:])
    return "".join(parts)


def prepend_source_link(markdown: str | None, source_url: str) -> str | None:
    """
    在笔记开头添加来源链接；若首个非空行已包含来源链接，则更新该行并避免重复。
    """
    if markdown is None:
        return None

    source = (source_url or "").strip()
    if not source:
        return markdown

    header = f"> 来源链接：{source}"
    lines = markdown.splitlines()
    first_non_empty_idx = None
    for idx, line in enumerate(lines):
        if line.strip():
            first_non_empty_idx = idx
            break

    if first_non_empty_idx is not None:
        first_line = lines[first_non_empty_idx].strip()
        if first_line.startswith("> 来源链接：") or first_line.startswith("来源链接："):
            lines[first_non_empty_idx] = header
            return "\n".join(lines)

    if markdown.strip():
        return f"{header}\n\n{markdown}"
    return header


def replace_content_markers(markdown: str, video_id: str, platform: str = 'bilibili', *, offset_seconds: float = 0) -> str:
    """
    替换 *Content-04:16*、Content-04:16 或 Content-[04:16] 为超链接，跳转到对应平台视频的时间位置
    """
    def replacer(match, seconds):
        label = match["time"]
        total_seconds = int(seconds + offset_seconds)
        if offset_seconds:
            label = f"{total_seconds // 60:02d}:{total_seconds % 60:02d}"

        if platform == 'bilibili':
            parsed_video_id = video_id.replace("_p", "?p=")
            separator = "&" if "?" in parsed_video_id else "?"
            url = f"https://www.bilibili.com/video/{parsed_video_id}{separator}t={total_seconds}"
        elif platform == 'youtube':
            url = f"https://www.youtube.com/watch?v={video_id}&t={total_seconds}s"
        elif platform == 'douyin':
            url = f"https://www.douyin.com/video/{video_id}"
        else:
            return f"({label})"

        return f"[原片 @ {label}]({url})"

    return replace_time_markers(markdown, "Content", replacer)

