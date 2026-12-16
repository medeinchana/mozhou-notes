"""超长笔记问答回退用 Function Calling 工具定义与本地执行器。"""
from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import re
from typing import Any

from pydantic_core import from_json

from app.utils.logger import get_logger
from app.utils.note_helper import latest_markdown

logger = get_logger(__name__)

NOTE_OUTPUT_DIR = os.getenv("NOTE_OUTPUT_DIR", "note_results")
NOTE_PAGE = 24_000

_MD_DATA_IMAGE_RE = re.compile(
    r"!\[([^\]]*)\]\(\s*data:image/[a-zA-Z0-9.+-]+;base64,[^)]+\)",
    re.IGNORECASE,
)
_HTML_DATA_IMAGE_RE = re.compile(
    r"<img\b[^>]*\bsrc=[\"']data:image/[a-zA-Z0-9.+-]+;base64,[^\"']+[\"'][^>]*>",
    re.IGNORECASE,
)
_HTML_ALT_RE = re.compile(r"\balt=[\"']([^\"']*)[\"']", re.IGNORECASE)
_RAW_DATA_IMAGE_RE = re.compile(
    r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]{64,}",
    re.IGNORECASE,
)


def sanitize_note_markdown(markdown: str) -> str:
    """剥离内联 `data:image/...` Base64 大块字节并完整保留图片 Alt 图注说明。"""
    if not markdown or "data:image/" not in markdown:
        return markdown

    def _replace_md_img(match: re.Match[str]) -> str:
        caption = match.group(1).strip()
        return f"![{caption}](inline-image)" if caption else "![内嵌配图](inline-image)"

    def _replace_html_img(match: re.Match[str]) -> str:
        alt_match = _HTML_ALT_RE.search(match.group(0))
        caption = alt_match.group(1).strip() if alt_match else ""
        return f"![{caption}](inline-image)" if caption else "![内嵌配图](inline-image)"

    cleaned = _MD_DATA_IMAGE_RE.sub(_replace_md_img, markdown)
    cleaned = _HTML_DATA_IMAGE_RE.sub(_replace_html_img, cleaned)
    return _RAW_DATA_IMAGE_RE.sub("data:image/[omitted]", cleaned)


def _load_note_data(task_id: str) -> dict[str, Any] | None:
    try:
        payload = from_json((Path(NOTE_OUTPUT_DIR) / f"{task_id}.json").read_bytes())
        return payload if isinstance(payload, dict) else None
    except FileNotFoundError:
        return None


TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_transcript",
            "description": "查询视频原始转录文本。可按时间范围筛选、按关键词搜索、或获取开头/结尾原话。",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_time": {
                        "type": "number",
                        "description": "起始时间（秒），例如 0 表示视频开头，60 表示第 1 分钟",
                    },
                    "end_time": {
                        "type": "number",
                        "description": "结束时间（秒），不传则到末尾",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "搜索关键词，返回包含该关键词的转录片段",
                    },
                    "position": {
                        "type": "string",
                        "enum": ["start", "end"],
                        "description": "快捷位置：start=视频开头前30句，end=视频结尾后30句",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_video_info",
            "description": "获取视频元信息，包括标题、作者、简介、标签、时长与互动数据。",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_note_content",
            "description": "分页或按关键词定位读取超长笔记正文。",
            "parameters": {
                "type": "object",
                "properties": {
                    "offset": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "从第几个字符开始连续读取（从 0 计数）",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "定位标题、章节号或关键词",
                    },
                },
                "required": [],
            },
        },
    },
]


def note_preview(text: str, limit: int = NOTE_PAGE) -> str:
    """长文超出单页预算时同时保留前 3/4 主体与末尾 1/4 结论。"""
    if len(text) <= limit:
        return text
    tail_chars = limit // 4
    head_chars = limit - tail_chars
    return (
        text[:head_chars]
        + "\n\n[中间内容未在本次节选中展示，以下为结尾]\n\n"
        + text[-tail_chars:]
    )


def note_tool_runner(task_id: str) -> Callable[[str, dict[str, Any]], str]:
    """同一轮问答内共享单次磁盘读取快照，跨次提问自动读取最新笔记。"""
    cached_data: dict[str, Any] | None = None

    def _invoke(tool_name: str, arguments: dict[str, Any]) -> str:
        nonlocal cached_data
        if cached_data is None:
            cached_data = _load_note_data(task_id) or {}
        return execute_tool(task_id, tool_name, arguments, data=cached_data)

    return _invoke


def execute_tool(
    task_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    data: dict[str, Any] | None = None,
) -> str:
    payload = _load_note_data(task_id) if data is None else data
    if not payload:
        return json.dumps({"error": "笔记数据不存在"}, ensure_ascii=False)

    if tool_name == "lookup_transcript":
        return _lookup_transcript(payload, arguments)
    if tool_name == "get_video_info":
        return _get_video_info(payload)
    if tool_name == "get_note_content":
        return _get_note_content(payload, arguments)
    return json.dumps({"error": f"未知工具: {tool_name}"}, ensure_ascii=False)


def _lookup_transcript(data: dict[str, Any], args: dict[str, Any]) -> str:
    transcript = data.get("transcript") or {}
    segments = transcript.get("segments") or []

    if not segments:
        plain = str(transcript.get("full_text") or "").strip()
        if not plain:
            return json.dumps({"error": "没有转录数据"}, ensure_ascii=False)
        keyword = str(args.get("keyword") or "").strip()
        offset = max(0, len(plain) - 5000) if args.get("position") == "end" else 0
        if keyword:
            pos = plain.lower().find(keyword.lower())
            if pos < 0:
                return json.dumps({"text": "", "timestamped": False}, ensure_ascii=False)
            offset = max(0, pos - 1000)
        return json.dumps(
            {
                "text": plain[offset : offset + 5000],
                "timestamped": False,
                "truncated": len(plain) > 5000,
            },
            ensure_ascii=False,
        )

    position = args.get("position")
    if position == "start":
        selected = list(segments[:30])
    elif position == "end":
        selected = list(segments[-30:])
    else:
        selected = list(segments)

    start_time = args.get("start_time")
    end_time = args.get("end_time")
    keyword = str(args.get("keyword") or "").strip()

    if start_time is not None:
        selected = [seg for seg in selected if float(seg.get("end", 0)) >= float(start_time)]
    if end_time is not None:
        selected = [seg for seg in selected if float(seg.get("start", 0)) <= float(end_time)]
    if keyword:
        needle = keyword.lower()
        selected = [seg for seg in selected if needle in str(seg.get("text", "")).lower()]

    truncated = len(selected) > 50
    if truncated:
        selected = selected[:50]

    return json.dumps(
        {
            "total_segments": len(segments),
            "returned": len(selected),
            "truncated": truncated,
            "segments": [
                {
                    "start": round(float(seg.get("start", 0)), 1),
                    "end": round(float(seg.get("end", 0)), 1),
                    "text": str(seg.get("text", "")),
                }
                for seg in selected
            ],
        },
        ensure_ascii=False,
    )


def _get_video_info(data: dict[str, Any]) -> str:
    audio_meta = data.get("audio_meta") or {}
    raw = audio_meta.get("raw_info") or {}
    raw_tags = raw.get("tags")

    candidate = {
        "title": audio_meta.get("title") or raw.get("title", ""),
        "uploader": raw.get("uploader", ""),
        "description": str(raw.get("description") or "")[:1000],
        "tags": raw_tags[:20] if isinstance(raw_tags, list) else [],
        "duration_seconds": audio_meta.get("duration", 0),
        "platform": audio_meta.get("platform", ""),
        "video_id": audio_meta.get("video_id", ""),
        "url": raw.get("webpage_url", ""),
        "view_count": raw.get("view_count"),
        "like_count": raw.get("like_count"),
        "comment_count": raw.get("comment_count"),
    }
    compact = {k: v for k, v in candidate.items() if v not in (None, "", [])}
    return json.dumps(compact, ensure_ascii=False)


def _get_note_content(data: dict[str, Any], args: dict[str, Any] | None = None) -> str:
    markdown = sanitize_note_markdown(latest_markdown(data.get("markdown")))
    params = args or {}
    offset = params.get("offset")
    keyword = str(params.get("keyword") or "").strip()

    if keyword:
        hit = markdown.find(keyword)
        if hit < 0:
            hit = markdown.lower().find(keyword.lower())
        if hit < 0:
            return json.dumps({"error": "笔记中未找到该关键词"}, ensure_ascii=False)
        offset = max(0, hit - 1200)

    total_len = len(markdown)
    if offset is None:
        slice_text = note_preview(markdown)
        next_pos = (NOTE_PAGE * 3 // 4) if total_len > NOTE_PAGE else total_len
    elif type(offset) is int and 0 <= offset <= total_len:
        next_pos = min(total_len, offset + NOTE_PAGE)
        slice_text = markdown[offset:next_pos]
    else:
        return json.dumps({"error": "offset 超出笔记范围"}, ensure_ascii=False)

    return json.dumps(
        {
            "markdown": slice_text,
            "total_chars": total_len,
            "next_offset": next_pos if next_pos < total_len else None,
        },
        ensure_ascii=False,
    )
