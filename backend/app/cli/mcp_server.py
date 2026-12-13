"""Pure Python stdlib JSON-RPC 2.0 Stdio MCP Server for ShizhiHouse (`shizhi mcp --stdio`).

Features:
- Supports BOTH newline-delimited JSON-RPC (Codex / Antigravity / Claude MCP clients)
  and LSP `Content-Length` framed JSON-RPC (auto-detected per message).
- Exposes the 17 safe learning-loop tools with ZERO delete/clean tools and strict
  secret redaction.
- Records every `tools/call` invocation under `"mcp"` in `agent_audit.jsonl`.
"""
from __future__ import annotations

import json
import sys
import time
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from app.cli.client import ShizhiClient, ShizhiClientError
from app.services.agent_audit import record_event, sanitize_payload, sanitize_text

SERVER_NAME = "shizhi"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "shizhi_status",
        "description": "查看拾知小屋在线/离线状态、本地 FunASR/CUDA 就绪状态、CLI 与全局 Skill 安装状态及安全策略。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_open",
        "description": "启动或连接拾知小屋前后端服务，可选自动打开浏览器实时预览。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "no_browser": {
                    "type": "boolean",
                    "description": "为 true 时仅保活前后端服务，不弹出浏览器。",
                    "default": False,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_prepare",
        "description": "收到新链接先请用户选择笔记风格。未选时仅列出选项，等用户回答后携带 style 调用，下载、转写并提取关键帧。当前助手读完转写和画面、写好笔记后继续调用 shizhi_commit，回读确认入库。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "视频链接、分享文案或本地音视频路径（复用已有 task_id 时可省略）"},
                "task_id": {"type": "string", "description": "可选：复用已有任务缓存或为已有笔记补充抽帧"},
                "platform": {"type": "string", "default": "auto", "description": "平台标识（默认 auto）"},
                "quality": {"type": "string", "enum": ["fast", "medium", "slow"], "default": "medium"},
                "style": {"type": "string", "description": "用户选定的风格标识或名称。继续已有任务可省略。"},
                "section": {"type": "string", "description": "可选时间切片，如 10:00-25:00"},
                "group": {"type": "string", "description": "目标分组名或 ID（不存在时自动创建）"},
                "illustrated": {
                    "type": "boolean",
                    "description": "是否抽取高清关键帧与 2×2 时间戳拼图（默认 true）",
                    "default": True,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_pending",
        "description": "列出已有素材但尚未写入正文的笔记，用于接续中断的任务。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 50, "description": "返回条数上限（默认 50）"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_commit",
        "description": "将你撰写的完整 Markdown 写入笔记库，同步关键帧图库和检索索引。用 shizhi_read 核对正文，再给用户打开链接。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "prepare 返回的笔记 task_id"},
                "markdown": {"type": "string", "description": "完整的 Markdown 图文笔记正文（与 markdown_file 二选一）"},
                "markdown_file": {"type": "string", "description": "可选：从本地文件读取 Markdown 正文"},
                "style": {"type": "string", "description": "笔记风格标识或名称"},
                "title": {"type": "string", "description": "可选覆盖笔记标题"},
                "group": {"type": "string", "description": "目标分组名或 ID（不存在时自动创建）"},
                "visual_markdown": {"type": "string", "description": "可选：自定义关键帧图库 Markdown（省略时自动从正文内联配图生成）"},
                "author_agent": {"type": "string", "default": "host-agent", "description": "写作 Agent 标识（如 agy / codex）"},
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_note",
        "description": "用户明确要求工作台直接生成时使用。先选风格，再用工作台已配置的模型生成。常规对话请用 shizhi_prepare 和 shizhi_commit 完成笔记。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "视频链接、分享文案或本地音视频绝对/相对路径"},
                "style": {"type": "string", "description": "用户选定的风格标识或名称，省略时仅返回候选项。"},
                "section": {"type": "string", "description": "可选时间切片，如 10:00-25:00"},
                "vision": {"type": "boolean", "description": "是否同时运行画面识别", "default": False},
                "vision_mode": {
                    "type": "string",
                    "enum": ["keyframes", "agent-clips"],
                    "default": "keyframes",
                },
                "consent": {
                    "type": "boolean",
                    "description": "仅当 vision_mode=agent-clips 时，表示用户已明确同意公网临时托管",
                    "default": False,
                },
                "group": {"type": "string", "description": "目标分组名或 ID（不存在时自动创建）"},
                "model": {"type": "string", "description": "可选指定模型名（默认优先 deepseek-v4.1-flash）"},
                "wait": {"type": "boolean", "description": "是否轮询等待生成完成", "default": False},
                "timeout": {"type": "integer", "description": "等待超时秒数", "default": 600},
            },
            "required": ["source"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_download",
        "description": "下载在线视频或音频到拾知小屋媒体区，支持时间切片。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "视频链接或分享文案"},
                "audio_only": {"type": "boolean", "default": False},
                "quality": {"type": "string", "enum": ["fast", "medium", "slow"], "default": "medium"},
                "section": {"type": "string", "description": "可选时间切片，如 01:00-03:00"},
                "wait": {"type": "boolean", "default": False},
                "timeout": {"type": "integer", "default": 600},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_transcribe",
        "description": "调用本地 RTX 4060 FunASR 引擎（带 SHA-1 缓存与全局热词）极速转写本地音视频，可选导出 SRT/TXT。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "本地音视频文件路径"},
                "hotwords": {"type": "string", "description": "额外追加的热词（自动与全局热词合并）"},
                "srt": {"type": "string", "description": "可选导出 SRT 字幕文件路径"},
                "out": {"type": "string", "description": "可选导出文本/JSON 路径"},
            },
            "required": ["file"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_vision",
        "description": "对已有笔记执行画面识别（keyframes 或需授权的 agent-clips），并可选融合进主笔记。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string", "description": "笔记 task_id"},
                "mode": {"type": "string", "enum": ["keyframes", "agent-clips"], "default": "keyframes"},
                "consent": {"type": "boolean", "default": False},
                "merge": {"type": "boolean", "description": "识别完成后融合更新主笔记", "default": False},
                "wait": {"type": "boolean", "default": False},
                "timeout": {"type": "integer", "default": 600},
            },
            "required": ["note_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_rewrite",
        "description": "按新的笔记风格重写已有笔记。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string", "description": "笔记 task_id"},
                "style": {"type": "string", "description": "目标笔记风格标识或名称"},
                "include_visual": {"type": "boolean", "default": True},
                "model": {"type": "string", "description": "可选指定模型名"},
            },
            "required": ["note_id", "style"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_list",
        "description": "列出或搜索拾知小屋知识库中的笔记（支持标题/正文检索、分组与状态过滤）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "关键词（若 search_content=true 同时检索正文与转写）"},
                "group": {"type": "string", "description": "按分组名、分组 ID 或 ungrouped 过滤"},
                "status": {"type": "string", "description": "按状态过滤，如 SUCCESS"},
                "limit": {"type": "integer", "default": 20},
                "search_content": {
                    "type": "boolean",
                    "description": "为 true 且提供 q 时，同时扫描正文与转写片段",
                    "default": False,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_read",
        "description": "读取指定笔记的正文（note）、转写原文（transcript）或画面识别结果（vision）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string", "description": "笔记 task_id"},
                "tab": {"type": "string", "enum": ["note", "transcript", "vision"], "default": "note"},
                "vision_mode": {"type": "string", "enum": ["keyframes", "agent-clips"]},
                "out": {"type": "string", "description": "可选将读取内容写入本地文件"},
            },
            "required": ["note_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_ask",
        "description": "基于指定笔记内容与转写执行 RAG 知识问答。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string", "description": "笔记 task_id"},
                "question": {"type": "string", "description": "问题内容"},
                "model": {"type": "string", "description": "可选指定模型名"},
            },
            "required": ["note_id", "question"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_groups",
        "description": "查看、创建笔记分组或将笔记移动到目标分组（不支持删除分组）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "create", "move"], "default": "list"},
                "name": {"type": "string", "description": "action=create 时的分组名称"},
                "note_id": {"type": "string", "description": "action=move 时的笔记 task_id"},
                "group": {"type": "string", "description": "action=move 时的目标分组名、ID 或 ungrouped"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_styles",
        "description": "查看笔记风格库、切换默认风格或新增自定义笔记风格（不支持删除风格）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "default", "add"], "default": "list"},
                "style": {"type": "string", "description": "action=default 时的风格标识或名称"},
                "name": {"type": "string", "description": "action=add 时的自定义风格名称"},
                "prompt": {"type": "string", "description": "action=add 时的提示词指令"},
                "description": {"type": "string", "description": "action=add 时的风格简介"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_hotwords",
        "description": "读取、覆盖设置或增量追加 FunASR 全局识别热词。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["get", "set", "add"], "default": "get"},
                "words": {"type": "string", "description": "action=set/add 时的热词字符串"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shizhi_export",
        "description": "导出单篇笔记为 Markdown 文件，或将指定分组打包导出为 ZIP。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string", "description": "单篇导出时的笔记 task_id"},
                "group": {"type": "string", "description": "分组导出时的分组名、ID 或 ungrouped"},
                "out": {"type": "string", "description": "输出文件路径（.md 或 .zip）"},
            },
            "required": ["out"],
            "additionalProperties": False,
        },
    },
]

_ALLOWED_TOOL_NAMES = frozenset(tool["name"] for tool in TOOL_DEFINITIONS)


def _execute_tool(client: ShizhiClient, name: str, args: Dict[str, Any]) -> Tuple[str, Any]:
    if name not in _ALLOWED_TOOL_NAMES:
        raise ShizhiClientError(f"未注册或被禁用的工具：{name}")

    if name == "shizhi_status":
        return "", client.get_status()

    if name == "shizhi_open":
        return "", client.open_app(no_browser=bool(args.get("no_browser", False)))

    if name in {"shizhi_prepare", "shizhi_note"} and args.get("source"):
        catalog = client.list_styles()
        items = catalog.get("all") or []
        choice = str(args.get("style") or "").strip().casefold()
        if not choice or not any(choice in (item["value"].casefold(), item["label"].casefold()) for item in items):
            return "styles", {
                "needs_style": True,
                "message": "先让用户选择笔记风格，等回复后带原链接和选定的 style 再调用。尚未下载。",
                "default_style": catalog.get("default_style"),
                "styles": [{"value": item["value"], "label": item["label"]} for item in items],
            }

    if name == "shizhi_prepare":
        src = args.get("source")
        tid = args.get("task_id")
        return (
            str(src or tid or ""),
            client.prepare(
                src,
                task_id=tid,
                platform=str(args.get("platform") or "auto"),
                quality=str(args.get("quality") or "medium"),
                style=args.get("style"),
                section=args.get("section"),
                group=args.get("group"),
                illustrated=bool(args.get("illustrated", True)),
            ),
        )

    if name == "shizhi_pending":
        return "", client.pending(limit=int(args.get("limit", 50)))

    if name == "shizhi_commit":
        tid = str(args.get("task_id") or "")
        return (
            tid,
            client.commit(
                tid,
                markdown=args.get("markdown"),
                markdown_file=args.get("markdown_file"),
                style=args.get("style"),
                title=args.get("title"),
                group=args.get("group"),
                visual_markdown=args.get("visual_markdown"),
                author_agent=str(args.get("author_agent") or "host-agent"),
            ),
        )

    if name == "shizhi_note":
        source = str(args.get("source") or "")
        return (
            source,
            client.create_note(
                source,
                style=args.get("style"),
                section=args.get("section"),
                vision=bool(args.get("vision", False)),
                vision_mode=str(args.get("vision_mode") or "keyframes"),
                consent=bool(args.get("consent", False)),
                group=args.get("group"),
                model=args.get("model"),
                wait=bool(args.get("wait", False)),
                timeout=int(args.get("timeout", 600)),
            ),
        )

    if name == "shizhi_download":
        url = str(args.get("url") or "")
        return (
            url,
            client.download_media(
                url,
                audio_only=bool(args.get("audio_only", False)),
                quality=str(args.get("quality") or "medium"),
                section=args.get("section"),
                wait=bool(args.get("wait", False)),
                timeout=int(args.get("timeout", 600)),
            ),
        )

    if name == "shizhi_transcribe":
        file_path = str(args.get("file") or "")
        return (
            file_path,
            client.transcribe_file(
                file_path,
                hotwords=args.get("hotwords"),
                srt=args.get("srt"),
                out=args.get("out"),
            ),
        )

    if name == "shizhi_vision":
        note_id = str(args.get("note_id") or "")
        return (
            note_id,
            client.analyze_vision(
                note_id,
                mode=str(args.get("mode") or "keyframes"),
                consent=bool(args.get("consent", False)),
                merge=bool(args.get("merge", False)),
                wait=bool(args.get("wait", False)),
                timeout=int(args.get("timeout", 600)),
            ),
        )

    if name == "shizhi_rewrite":
        note_id = str(args.get("note_id") or "")
        return (
            note_id,
            client.rewrite_note(
                note_id,
                style=str(args.get("style") or ""),
                include_visual=bool(args.get("include_visual", True)),
                model=args.get("model"),
            ),
        )

    if name == "shizhi_list":
        q = args.get("q")
        limit = int(args.get("limit", 20))
        if q and args.get("search_content"):
            return str(q), client.search_notes(str(q), limit=limit)
        return (
            str(q or args.get("group") or ""),
            client.list_notes(
                q=q,
                group=args.get("group"),
                status=args.get("status"),
                limit=limit,
            ),
        )

    if name == "shizhi_read":
        note_id = str(args.get("note_id") or "")
        tab = str(args.get("tab") or "note")
        return (
            f"{note_id}:{tab}",
            client.read_note(
                note_id,
                tab=tab,
                vision_mode=args.get("vision_mode"),
                out=args.get("out"),
            ),
        )

    if name == "shizhi_ask":
        note_id = str(args.get("note_id") or "")
        question = str(args.get("question") or "")
        return note_id, client.ask_note(note_id, question, model=args.get("model"))

    if name == "shizhi_groups":
        action = str(args.get("action") or "list")
        if action == "list":
            return "list", client.list_groups()
        if action == "create":
            name_val = str(args.get("name") or "")
            return name_val, client.create_group(name_val)
        if action == "move":
            nid = str(args.get("note_id") or "")
            grp = str(args.get("group") or "")
            return f"{nid} -> {grp}", client.move_note_group(nid, grp)
        raise ShizhiClientError(f"不支持的 groups action：{action}")

    if name == "shizhi_styles":
        action = str(args.get("action") or "list")
        if action == "list":
            return "list", client.list_styles()
        if action == "default":
            style = str(args.get("style") or "")
            return style, client.set_default_style(style)
        if action == "add":
            sname = str(args.get("name") or "")
            prompt = str(args.get("prompt") or "")
            desc = str(args.get("description") or "")
            return sname, client.add_custom_style(name=sname, prompt=prompt, description=desc)
        raise ShizhiClientError(f"不支持的 styles action：{action}")

    if name == "shizhi_hotwords":
        action = str(args.get("action") or "get")
        if action == "get":
            return "get", client.get_hotwords()
        if action == "set":
            words = str(args.get("words") or "")
            return words, client.set_hotwords(words)
        if action == "add":
            words = str(args.get("words") or "")
            return words, client.add_hotwords(words)
        raise ShizhiClientError(f"不支持的 hotwords action：{action}")

    if name == "shizhi_export":
        out = str(args.get("out") or "")
        if not out:
            raise ShizhiClientError("请提供输出文件路径 out")
        if args.get("group"):
            grp = str(args["group"])
            return f"group:{grp}", client.export_group(grp, out)
        if args.get("note_id"):
            nid = str(args["note_id"])
            return nid, client.export_note(nid, out)
        raise ShizhiClientError("请提供 note_id 或 group")

    raise ShizhiClientError(f"未知工具：{name}")


def _record_mcp_audit(
    client: ShizhiClient,
    action: str,
    target: str,
    status: str,
    summary: str,
    duration_ms: int,
) -> None:
    try:
        with client._backend_workdir():
            record_event(
                source="mcp",
                action=action,
                target=target,
                status=status,
                summary=summary,
                duration_ms=duration_ms,
            )
    except Exception:
        pass


class ShizhiMCPServer:
    """Stdio JSON-RPC 2.0 MCP Server with dual framing auto-detection."""

    def __init__(self, *, client: Optional[ShizhiClient] = None) -> None:
        self.client = client if client is not None else ShizhiClient()

    def handle_request(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(message, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }

        req_id = message.get("id")
        is_notification = "id" not in message
        method = str(message.get("method") or "")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        if method == "initialize":
            proto = str(params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            }

        if method in ("notifications/initialized", "initialized"):
            return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "ping":
            return None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": TOOL_DEFINITIONS},
            }

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            started = time.perf_counter()
            target = ""
            try:
                target, result = _execute_tool(self.client, tool_name, tool_args)
                safe_result = sanitize_payload(result)
                duration_ms = int((time.perf_counter() - started) * 1000)
                summary = (
                    f"keys={','.join(list(safe_result.keys())[:5])}"
                    if isinstance(safe_result, dict)
                    else f"items={len(safe_result)}"
                    if isinstance(safe_result, list)
                    else "ok"
                )
                _record_mcp_audit(self.client, tool_name, target, "ok", summary, duration_ms)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(safe_result, ensure_ascii=False, indent=2),
                            }
                        ],
                        "isError": False,
                    },
                }
            except Exception as exc:
                duration_ms = int((time.perf_counter() - started) * 1000)
                err_text = sanitize_text(exc)
                _record_mcp_audit(self.client, tool_name or "unknown", target, "error", err_text, duration_ms)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps({"ok": False, "error": err_text}, ensure_ascii=False),
                            }
                        ],
                        "isError": True,
                    },
                }

        if is_notification:
            return None

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    @staticmethod
    def read_message(in_stream: BinaryIO) -> Optional[Tuple[Dict[str, Any], str]]:
        """Read one JSON-RPC message; auto-detects `newline` vs `lsp` Content-Length framing."""
        while True:
            first_line = in_stream.readline()
            if not first_line:
                return None
            stripped = first_line.strip()
            if not stripped:
                continue

            if stripped.startswith((b"{", b"[")):
                payload = json.loads(stripped.decode("utf-8"))
                return payload, "newline"

            # LSP / Content-Length header framing
            headers: Dict[str, str] = {}
            line = first_line
            while line and line.strip():
                decoded = line.decode("ascii", errors="ignore")
                if ":" in decoded:
                    k, v = decoded.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
                line = in_stream.readline()
            content_length = int(headers.get("content-length", "0"))
            if content_length <= 0:
                continue
            body = in_stream.read(content_length)
            if not body:
                return None
            payload = json.loads(body.decode("utf-8"))
            return payload, "lsp"

    @staticmethod
    def write_message(out_stream: BinaryIO, payload: Dict[str, Any], framing: str) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if framing == "lsp":
            header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
            out_stream.write(header + raw)
        else:
            out_stream.write(raw + b"\n")
        out_stream.flush()

    def serve(self, in_stream: BinaryIO, out_stream: BinaryIO) -> None:
        while True:
            try:
                received = self.read_message(in_stream)
            except json.JSONDecodeError as exc:
                self.write_message(
                    out_stream,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    },
                    "newline",
                )
                continue
            except Exception:
                break

            if received is None:
                break

            message, framing = received
            response = self.handle_request(message)
            if response is not None:
                self.write_message(out_stream, response, framing)


def run_stdio_server(
    *,
    client: Optional[ShizhiClient] = None,
    in_stream: Optional[BinaryIO] = None,
    out_stream: Optional[BinaryIO] = None,
) -> None:
    """Run the stdio MCP server while protecting real stdout from stray library prints."""
    using_process_stdio = in_stream is None and out_stream is None
    raw_in = in_stream if in_stream is not None else sys.stdin.buffer
    raw_out = out_stream if out_stream is not None else sys.stdout.buffer

    original_stdout = sys.stdout
    if using_process_stdio:
        sys.stdout = sys.stderr
        try:
            import logging
            import app.utils.logger as app_logger

            app_logger.console_handler.stream = sys.stderr
            app_logger.console_handler.setLevel(logging.WARNING)
        except Exception:
            pass

    try:
        server = ShizhiMCPServer(client=client)
        server.serve(raw_in, raw_out)
    finally:
        if using_process_stdio:
            sys.stdout = original_stdout
