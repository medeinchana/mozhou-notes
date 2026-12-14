"""
Chat function calling 工具定义与执行。
提供给 LLM 调用，用于主动查询视频原文、笔记、元信息。
"""

import json
import os
from pathlib import Path
from typing import Optional

from pydantic_core import from_json

from app.utils.logger import get_logger
from app.utils.note_helper import latest_markdown

logger = get_logger(__name__)

NOTE_OUTPUT_DIR = os.getenv("NOTE_OUTPUT_DIR", "note_results")
NOTE_PAGE = 24000


def _load_note_data(task_id: str) -> Optional[dict]:
    try:
        return from_json((Path(NOTE_OUTPUT_DIR) / f"{task_id}.json").read_bytes())
    except FileNotFoundError:
        return None


# ── 工具定义（OpenAI function calling 格式）──────────────────────

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_transcript",
            "description": "查询视频原始转录文本。可按时间范围筛选、按关键词搜索、或获取指定位置的内容。",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_time": {
                        "type": "number",
                        "description": "起始时间（秒），例如 0 表示视频开头，60 表示第1分钟",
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
            "description": "获取视频的完整元信息，包括标题、作者、简介、标签、时长、播放量等。",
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
            "description": "读取笔记。长文默认展示开头与结尾，可按 keyword 查找章节，或传入 next_offset 继续读取。",
            "parameters": {
                "type": "object",
                "properties": {
                    "offset": {"type": "integer", "minimum": 0, "description": "从第几个字符开始连续读取，从 0 计数"},
                    "keyword": {"type": "string", "description": "定位标题、章节号或关键词"},
                },
                "required": [],
            },
        },
    },
]


# ── 工具执行 ──────────────────────────────────────────────────

def note_tool_runner(task_id: str):
    """按问题共享一次笔记读取，新问题仍会读到最新改写。"""
    data = None

    def run(tool_name: str, arguments: dict) -> str:
        nonlocal data
        if data is None:
            data = _load_note_data(task_id) or {}
        return execute_tool(task_id, tool_name, arguments, data=data)

    return run


def execute_tool(task_id: str, tool_name: str, arguments: dict, *, data: Optional[dict] = None) -> str:
    """执行工具调用，返回结果字符串。"""
    if data is None:
        data = _load_note_data(task_id)
    if not data:
        return json.dumps({"error": "笔记数据不存在"}, ensure_ascii=False)

    if tool_name == "lookup_transcript":
        return _lookup_transcript(data, arguments)
    elif tool_name == "get_video_info":
        return _get_video_info(data)
    elif tool_name == "get_note_content":
        return _get_note_content(data, arguments)
    else:
        return json.dumps({"error": f"未知工具: {tool_name}"}, ensure_ascii=False)


def _lookup_transcript(data: dict, args: dict) -> str:
    transcript = data.get("transcript") or {}
    segments = transcript.get("segments") or []
    if not segments:
        text = (transcript.get("full_text") or "").strip()
        if text:
            keyword = (args.get("keyword") or "").strip()
            offset = max(0, len(text) - 5000) if args.get("position") == "end" else 0
            if keyword:
                match = text.lower().find(keyword.lower())
                if match < 0:
                    return json.dumps({"text": "", "timestamped": False})
                offset = max(0, match - 1000)
            return json.dumps({"text": text[offset:offset + 5000], "timestamped": False,
                               "truncated": len(text) > 5000}, ensure_ascii=False)
        return json.dumps({"error": "没有转录数据"}, ensure_ascii=False)

    position = args.get("position")
    start_time = args.get("start_time")
    end_time = args.get("end_time")
    keyword = args.get("keyword", "").strip()

    # 快捷位置
    if position == "start":
        filtered = segments[:30]
    elif position == "end":
        filtered = segments[-30:]
    else:
        filtered = segments

    # 时间筛选
    if start_time is not None:
        filtered = [s for s in filtered if s.get("end", 0) >= start_time]
    if end_time is not None:
        filtered = [s for s in filtered if s.get("start", 0) <= end_time]

    # 关键词筛选
    if keyword:
        filtered = [s for s in filtered if keyword.lower() in s.get("text", "").lower()]

    # 限制返回量，避免 token 爆炸
    if len(filtered) > 50:
        filtered = filtered[:50]
        truncated = True
    else:
        truncated = False

    result = {
        "total_segments": len(data.get("transcript", {}).get("segments", [])),
        "returned": len(filtered),
        "truncated": truncated,
        "segments": [
            {
                "start": round(s.get("start", 0), 1),
                "end": round(s.get("end", 0), 1),
                "text": s.get("text", ""),
            }
            for s in filtered
        ],
    }
    return json.dumps(result, ensure_ascii=False)


def _get_video_info(data: dict) -> str:
    am = data.get("audio_meta", {})
    raw = am.get("raw_info", {}) or {}

    info = {
        "title": am.get("title") or raw.get("title", ""),
        "uploader": raw.get("uploader", ""),
        "description": raw.get("description", "")[:1000],
        "tags": raw.get("tags", [])[:20] if isinstance(raw.get("tags"), list) else [],
        "duration_seconds": am.get("duration", 0),
        "platform": am.get("platform", ""),
        "video_id": am.get("video_id", ""),
        "url": raw.get("webpage_url", ""),
        "view_count": raw.get("view_count"),
        "like_count": raw.get("like_count"),
        "comment_count": raw.get("comment_count"),
    }
    # 去除 None 值
    info = {k: v for k, v in info.items() if v is not None and v != ""}
    return json.dumps(info, ensure_ascii=False)


def note_preview(text: str, limit: int = NOTE_PAGE) -> str:
    if len(text) <= limit:
        return text
    tail = limit // 4
    return text[:limit - tail] + "\n\n[中间内容未在本次节选中展示，以下为结尾]\n\n" + text[-tail:]


def _get_note_content(data: dict, args: Optional[dict] = None) -> str:
    md = latest_markdown(data.get("markdown"))
    args = args or {}
    start = args.get("offset")
    keyword = str(args.get("keyword") or "").strip()
    if keyword:
        index = md.find(keyword)
        if index < 0:
            return json.dumps({"error": "笔记中未找到该关键词"}, ensure_ascii=False)
        start = max(0, index - 1200)
    if start is None:
        text = note_preview(md)
        end = NOTE_PAGE * 3 // 4 if len(md) > NOTE_PAGE else len(md)
    elif type(start) is int and 0 <= start <= len(md):
        end = min(len(md), start + NOTE_PAGE)
        text = md[start:end]
    else:
        return json.dumps({"error": "offset 超出笔记范围"}, ensure_ascii=False)
    return json.dumps({"markdown": text, "total_chars": len(md),
                       "next_offset": end if end < len(md) else None}, ensure_ascii=False)
