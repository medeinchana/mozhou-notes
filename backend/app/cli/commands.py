"""`shizhi` global CLI argument parser and command dispatcher.

Exposes the complete safe learning loop (open, status, skill, prepare, pending,
commit, note, download, transcribe, vision, rewrite, list, search, read, ask,
groups, styles, hotwords, export, install-skills, mcp --stdio). Intentionally
omits all delete/clean commands and never prints raw API keys or cookies.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from app.cli.client import ShizhiClient, ShizhiClientError
from app.services.agent_audit import record_event, sanitize_payload, sanitize_text


def _ensure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    try:
        import logging
        import app.utils.logger as app_logger

        app_logger.console_handler.stream = sys.stderr
        app_logger.console_handler.setLevel(logging.WARNING)
    except Exception:
        pass


def _json_parent() -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        default=argparse.SUPPRESS,
        help="以结构化 JSON 输出结果（Agent 调用推荐）",
    )
    return parent


def build_parser() -> argparse.ArgumentParser:
    common = _json_parent()
    parser = argparse.ArgumentParser(
        prog="shizhi",
        description="拾知小屋（ShizhiHouse）全局学习工作流 CLI 与 Stdio MCP 服务",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        default=False,
        help="以结构化 JSON 输出结果（Agent 调用推荐）",
    )

    sub = parser.add_subparsers(dest="command")

    # open
    p_open = sub.add_parser("open", parents=[common], help="启动或连接拾知小屋前后端并在浏览器打开")
    p_open.add_argument("--no-browser", action="store_true", help="仅拉起服务，不自动打开浏览器")

    # status
    sub.add_parser("status", parents=[common], help="查看后端连通性、转写引擎与全局安装状态")

    # skill
    sub.add_parser("skill", parents=[common], help="打印拾知小屋全局 SKILL.md 规范全文")

    # prepare
    p_prep = sub.add_parser(
        "prepare",
        parents=[common],
        help="下载、转写并提取关键画面，供对话助手撰写笔记并用 commit 入库",
    )
    p_prep.add_argument("source", nargs="?", default=None, help="视频链接、分享文案或本地音视频文件路径（复用已有任务时可省略）")
    p_prep.add_argument("--task-id", default=None, help="复用或为已有笔记补充抽帧的 task_id")
    p_prep.add_argument("--platform", default="auto", help="平台标识（默认 auto 自动识别）")
    p_prep.add_argument("--quality", choices=("fast", "medium", "slow"), default="medium", help="画质/音质档位")
    p_prep.add_argument("--style", default=None, help="目标笔记风格（默认使用当前全局默认风格）")
    p_prep.add_argument("--section", default=None, help="时间切片，例如 10:00-25:00")
    p_prep.add_argument("--group", default=None, help="目标分组名或分组 ID（不存在时自动创建）")
    p_prep.add_argument("--no-illustrated", action="store_true", help="仅备转写，不抽取关键帧与 2×2 拼图")
    p_prep.add_argument("--async", dest="async_mode", action="store_true", help="在线模式下异步入队立即返回 task_id")

    # pending
    p_pend = sub.add_parser("pending", parents=[common], help="列出素材已就绪、尚未写入正文的笔记")
    p_pend.add_argument("--limit", type=int, default=50, help="返回条数上限（默认 50）")

    # commit
    p_com = sub.add_parser(
        "commit",
        parents=[common],
        help="将对话中写好的笔记保存到笔记库，并同步关键帧图库与向量索引",
    )
    p_com.add_argument("task_id", help="笔记 task_id")
    p_com.add_argument("-f", "--file", dest="markdown_file", default=None, help="Markdown 正文文件路径（传 - 从 stdin 读取）")
    p_com.add_argument("-m", "--markdown", default=None, help="直接传入 Markdown 正文内容")
    p_com.add_argument("--style", default=None, help="笔记风格标识或名称")
    p_com.add_argument("--title", default=None, help="可选覆盖笔记标题")
    p_com.add_argument("--group", default=None, help="目标分组名或分组 ID（不存在时自动创建）")
    p_com.add_argument("--visual-file", default=None, help="可选独立视觉观察 Markdown 文件路径")
    p_com.add_argument("--author", default="host-agent", help="写作 Agent 标识（如 agy / codex）")

    # note
    p_note = sub.add_parser("note", parents=[common], help="提交链接、分享文案或本地音视频生成 AI 笔记")
    p_note.add_argument("source", help="视频链接、分享文案或本地音视频文件路径")
    p_note.add_argument("--style", default=None, help="笔记风格（默认使用当前全局默认风格）")
    p_note.add_argument("--section", default=None, help="时间切片，例如 10:00-25:00")
    p_note.add_argument("--vision", action="store_true", help="同步启用画面识别")
    p_note.add_argument(
        "--vision-mode",
        choices=("keyframes", "agent-clips"),
        default="keyframes",
        help="画面识别模式（默认 keyframes）",
    )
    p_note.add_argument("--consent", action="store_true", help="确认同意 agent-clips 公网临时托管")
    p_note.add_argument("--group", default=None, help="目标分组名或分组 ID（不存在时自动创建）")
    p_note.add_argument("--model", default=None, help="指定模型名（默认优先 deepseek-v4.1-flash）")
    p_note.add_argument("--wait", action="store_true", help="轮询等待笔记生成完成")
    p_note.add_argument("--timeout", type=int, default=600, help="等待超时秒数（默认 600）")

    # download
    p_dl = sub.add_parser("download", parents=[common], help="独立下载视频或音频到媒体区")
    p_dl.add_argument("url", help="视频链接或分享文案")
    p_dl.add_argument("--audio-only", action="store_true", help="仅下载音频")
    p_dl.add_argument("--quality", choices=("fast", "medium", "slow"), default="medium", help="画质/音质档位")
    p_dl.add_argument("--section", default=None, help="时间切片，例如 01:00-03:00")
    p_dl.add_argument("--wait", action="store_true", help="轮询等待下载完成")
    p_dl.add_argument("--timeout", type=int, default=600, help="等待超时秒数（默认 600）")

    # transcribe
    p_tr = sub.add_parser("transcribe", parents=[common], help="调用本地 RTX 4060 FunASR 极速转写本地音视频")
    p_tr.add_argument("file", help="本地音频或视频文件路径")
    p_tr.add_argument("--hotwords", default=None, help="临时追加的识别热词（自动与全局热词合并）")
    p_tr.add_argument("--srt", default=None, help="导出 SRT 字幕文件路径")
    p_tr.add_argument("--out", default=None, help="导出纯文本/JSON 结果路径")

    # vision
    p_vis = sub.add_parser("vision", parents=[common], help="对已有笔记触发画面识别并可选融合回主笔记")
    p_vis.add_argument("note_id", help="笔记 task_id")
    p_vis.add_argument("--mode", choices=("keyframes", "agent-clips"), default="keyframes", help="画面识别模式")
    p_vis.add_argument("--consent", action="store_true", help="确认同意 agent-clips 公网临时托管")
    p_vis.add_argument("--merge", action="store_true", help="识别完成后融合更新至主笔记")
    p_vis.add_argument("--wait", action="store_true", help="等待画面识别完成")
    p_vis.add_argument("--timeout", type=int, default=600, help="等待超时秒数（默认 600）")

    # rewrite
    p_rw = sub.add_parser("rewrite", parents=[common], help="按指定风格重写已有笔记")
    p_rw.add_argument("note_id", help="笔记 task_id")
    p_rw.add_argument("--style", required=True, help="目标笔记风格标识或名称")
    p_rw.add_argument("--no-visual", action="store_true", help="重写时不包含画面识别内容")
    p_rw.add_argument("--model", default=None, help="指定重写使用的模型名")

    # list
    p_list = sub.add_parser("list", parents=[common], help="列出知识库笔记")
    p_list.add_argument("--q", default=None, help="标题关键词过滤")
    p_list.add_argument("--group", default=None, help="按分组名、分组 ID 或 ungrouped 过滤")
    p_list.add_argument("--status", default=None, help="按任务状态过滤（如 SUCCESS / FAILED）")
    p_list.add_argument("--limit", type=int, default=20, help="返回条数上限（默认 20）")

    # search
    p_search = sub.add_parser("search", parents=[common], help="跨笔记检索标题、正文与转写片段")
    p_search.add_argument("query", help="搜索关键词")
    p_search.add_argument("--limit", type=int, default=20, help="返回条数上限（默认 20）")

    # read
    p_read = sub.add_parser("read", parents=[common], help="读取指定笔记的正文、转写原文或画面识别")
    p_read.add_argument("note_id", help="笔记 task_id")
    p_read.add_argument("--tab", choices=("note", "transcript", "vision"), default="note", help="读取视图")
    p_read.add_argument(
        "--vision-mode",
        choices=("keyframes", "agent-clips"),
        default=None,
        help="当 --tab vision 时指定画面识别模式",
    )
    p_read.add_argument("--out", default=None, help="将读取的文本内容写入指定文件")

    # ask
    p_ask = sub.add_parser("ask", parents=[common], help="基于指定笔记的 RAG 知识问答")
    p_ask.add_argument("note_id", help="笔记 task_id")
    p_ask.add_argument("question", help="要提问的问题")
    p_ask.add_argument("--model", default=None, help="指定问答使用的模型名")

    # groups (NO delete!)
    p_grp = sub.add_parser("groups", parents=[common], help="管理笔记分组（仅查看/新建/移动，禁止删除）")
    grp_sub = p_grp.add_subparsers(dest="groups_action")
    grp_sub.add_parser("list", parents=[common], help="列出所有分组")
    p_grp_create = grp_sub.add_parser("create", parents=[common], help="新建分组")
    p_grp_create.add_argument("name", help="分组名称（最多 20 字）")
    p_grp_move = grp_sub.add_parser("move", parents=[common], help="移动笔记到目标分组")
    p_grp_move.add_argument("note_id", help="笔记 task_id")
    p_grp_move.add_argument("group", help="目标分组名、分组 ID 或 ungrouped")

    # styles (NO delete!)
    p_sty = sub.add_parser("styles", parents=[common], help="管理笔记风格（仅查看/设默认/新增，禁止删除）")
    sty_sub = p_sty.add_subparsers(dest="styles_action")
    sty_sub.add_parser("list", parents=[common], help="列出全部内置与自定义笔记风格")
    p_sty_def = sty_sub.add_parser("default", parents=[common], help="设置全局默认笔记风格")
    p_sty_def.add_argument("style", help="风格标识或名称")
    p_sty_add = sty_sub.add_parser("add", parents=[common], help="新增自定义笔记风格")
    p_sty_add.add_argument("--name", required=True, help="自定义风格名称")
    p_sty_add.add_argument("--prompt", required=True, help="自定义风格提示词指令")
    p_sty_add.add_argument("--desc", default="", help="风格简介")

    # hotwords
    p_hw = sub.add_parser("hotwords", parents=[common], help="查看或更新 FunASR 全局热词")
    hw_sub = p_hw.add_subparsers(dest="hotwords_action")
    hw_sub.add_parser("get", parents=[common], help="查看当前全局热词")
    p_hw_set = hw_sub.add_parser("set", parents=[common], help="覆盖设置全局热词")
    p_hw_set.add_argument("words", help="热词列表（空格或逗号分隔）")
    p_hw_add = hw_sub.add_parser("add", parents=[common], help="增量追加全局热词")
    p_hw_add.add_argument("words", help="要追加的热词（空格或逗号分隔）")

    # export
    p_exp = sub.add_parser("export", parents=[common], help="导出单篇笔记为 Markdown 或导出整个分组为 ZIP")
    p_exp.add_argument("note_id", nargs="?", default=None, help="单篇导出的笔记 task_id")
    p_exp.add_argument("--group", default=None, help="按分组导出 ZIP（分组名、分组 ID 或 ungrouped）")
    p_exp.add_argument("--out", required=True, help="输出文件路径（.md 或 .zip）")

    # install-skills
    sub.add_parser("install-skills", parents=[common], help="重新安装 shizhi 全局命令与 agy / codex Skill")

    # mcp
    p_mcp = sub.add_parser("mcp", parents=[common], help="启动 Stdio MCP Server")
    p_mcp.add_argument("--stdio", action="store_true", help="使用 stdin/stdout JSON-RPC 2.0 传输")

    return parser


def _format_human(command: str, data: Any) -> str:
    if command == "status" and isinstance(data, dict):
        lines = [
            f"ShizhiHouse ({data.get('mode', 'offline')}) | Backend: {data.get('backend_url')}",
            f"CLI: {'ready' if data.get('cli_installed') else 'missing'} ({data.get('cli_path')})",
            f"Antigravity Skill: {'ready' if data.get('agy_skill_installed') else 'missing'} ({data.get('agy_skill_path')})",
            f"Codex Skill: {'ready' if data.get('codex_skill_installed') else 'missing'} ({data.get('codex_skill_path')})",
            f"Safety: delete_disabled={data.get('delete_disabled')} | secrets_protected={data.get('secrets_protected')} | audit={data.get('audit_count')}",
        ]
        tsum = (data.get("health") or {}).get("transcriber_summary") or {}
        if tsum.get("type") == "funasr":
            lines.append(
                f"ASR: {tsum.get('type')} | CUDA={tsum.get('cuda_available')} ({tsum.get('gpu_name') or 'CPU'}) | funasr_ready={tsum.get('funasr_ready')}"
            )
        elif tsum.get("type"):
            names = {"bcut": "必剪", "aliyun": "阿里云百炼", "groq": "Groq", "funasr": "本地 FunASR"}
            label = names.get(tsum["type"], tsum["type"])
            backup = names.get(tsum.get("fallback_type"), "未启用")
            if tsum.get("fallback_type") == "funasr" and tsum.get("funasr_ready") is False:
                backup += "（模型未就绪）"
            lines.append(f"笔记转写优先使用字幕 | 在线转写 {label} | 备用服务 {backup}")
        return "\n".join(lines)

    if command == "open" and isinstance(data, dict):
        return (
            f"ShizhiHouse [{data.get('mode')}] backend={data.get('backend_url')} "
            f"frontend={data.get('frontend_url') or 'desktop'} "
            f"browser_opened={data.get('browser_opened')}"
        )

    if command == "prepare" and isinstance(data, dict):
        sheets = data.get("contact_sheets") or []
        frames = data.get("frames") or []
        lines = [
            f"素材已就绪 [{data.get('status')}] task_id={data.get('task_id')} | {data.get('title')}",
            f"风格: {data.get('style')} | 转写段数: {data.get('transcript_segments_count', 0)} | 关键帧: {len(frames)} | 2×2 拼图: {len(sheets)}",
        ]
        if data.get("transcript_file"):
            lines.append(f"转写文件: {data['transcript_file']}")
        if data.get("vision_dir"):
            lines.append(f"拼图目录: {data['vision_dir']}")
        if data.get("web_url"):
            lines.append(f"页面地址: {data['web_url']}")
        return "\n".join(lines)

    if command == "pending" and isinstance(data, dict):
        items = data.get("items") or []
        if not items:
            return "当前没有待写入正文的笔记。"
        lines = [f"共 {data.get('total', len(items))} 篇待精写笔记："]
        for item in items:
            lines.append(
                f"- {item.get('task_id') or item.get('id')} | {item.get('title')} "
                f"[风格={item.get('style')}, 帧={item.get('frame_count', 0)}, 拼图={item.get('contact_sheet_count', 0)}]"
            )
        return "\n".join(lines)

    if command == "commit" and isinstance(data, dict):
        return (
            f"写入成功 [{data.get('status')}] task_id={data.get('task_id')} | {data.get('title')} "
            f"(正文 {data.get('markdown_length', 0)} 字，内联配图 {data.get('embedded_images_count', 0)} 张)\n"
            f"页面地址: {data.get('web_url', '')}"
        )

    if command in ("list", "search") and isinstance(data, dict):
        items = data.get("items") or []
        if not items:
            return "未找到匹配的笔记。"
        lines = [f"共 {data.get('total', len(items))} 条（展示 {len(items)} 条）："]
        for item in items:
            line = f"- [{item.get('status', '')}] {item.get('id')} | {item.get('title')}"
            if item.get("snippet"):
                line += f"\n    {item['snippet']}"
            lines.append(line)
        return "\n".join(lines)

    if command == "read" and isinstance(data, dict):
        header = f"# {data.get('title')} ({data.get('id')}) [{data.get('tab')}]\n"
        body = str(data.get("content") or "").strip()
        if data.get("out_path"):
            return f"{header}已写入：{data['out_path']}\n\n{body}"
        return f"{header}\n{body}" if body else f"{header}（暂无内容）"

    if command == "transcribe" and isinstance(data, dict):
        lines = [
            f"转写完成 ({data.get('device')}, cached={data.get('cached')}, {data.get('duration_ms')}ms, {data.get('segment_count')} 段)",
        ]
        if data.get("srt_path"):
            lines.append(f"SRT: {data['srt_path']}")
        if data.get("out_path"):
            lines.append(f"OUT: {data['out_path']}")
        lines.append("")
        lines.append(str(data.get("full_text") or ""))
        return "\n".join(lines)

    if command == "ask" and isinstance(data, dict):
        return str(data.get("answer") or "")

    if command == "groups" and isinstance(data, list):
        if not data:
            return "暂无分组。"
        return "\n".join(f"- {g.get('id')} | {g.get('name')} ({g.get('count', 0)} 篇)" for g in data)

    if command == "styles" and isinstance(data, dict) and "all" in data:
        default_style = data.get("default_style", "detailed")
        lines = [f"默认风格：{default_style}"]
        for s in data.get("all") or []:
            mark = "*" if s.get("value") == default_style else " "
            tag = "内置" if s.get("builtin") else "自定义"
            lines.append(f"{mark} {s.get('value')} ({s.get('label')}) [{tag}] - {s.get('description', '')}")
        return "\n".join(lines)

    if command == "hotwords" and isinstance(data, dict):
        return f"当前热词（{data.get('transcriber_type', 'funasr')}）：{data.get('hotwords') or '（空）'}"

    return json.dumps(data, ensure_ascii=False, indent=2)


def _record_audit_safe(
    action: str,
    *,
    target: str = "",
    status: str = "ok",
    summary: str = "",
    duration_ms: int = 0,
    client: Optional[ShizhiClient] = None,
) -> None:
    try:
        if client is not None:
            with client._backend_workdir():
                record_event(
                    source="cli",
                    action=action,
                    target=target,
                    status=status,
                    summary=summary,
                    duration_ms=duration_ms,
                )
        else:
            record_event(
                source="cli",
                action=action,
                target=target,
                status=status,
                summary=summary,
                duration_ms=duration_ms,
            )
    except Exception:
        pass


def _summarize_result(command: str, data: Any) -> str:
    if isinstance(data, dict):
        if command == "status":
            return f"mode={data.get('mode')} online={data.get('backend_online')}"
        if command == "open":
            return f"mode={data.get('mode')} backend={data.get('backend_url')}"
        if command == "prepare":
            return (
                f"task_id={data.get('task_id')} status={data.get('status')} "
                f"frames={len(data.get('frames') or [])} sheets={len(data.get('contact_sheets') or [])}"
            )
        if command == "pending":
            return f"total={data.get('total', 0)}"
        if command == "commit":
            return (
                f"task_id={data.get('task_id')} status={data.get('status')} "
                f"chars={data.get('markdown_length', 0)} imgs={data.get('embedded_images_count', 0)}"
            )
        if command == "note":
            return f"task_id={data.get('task_id')} status={data.get('status')} style={data.get('style')}"
        if command == "download":
            return f"job_id={data.get('job_id')} status={data.get('status')}"
        if command == "transcribe":
            return f"segments={data.get('segment_count')} cached={data.get('cached')} device={data.get('device')}"
        if command == "vision":
            return f"mode={data.get('mode')} status={(data.get('vision') or {}).get('status') or data.get('status')}"
        if command == "rewrite":
            return f"style={data.get('style')}"
        if command in ("list", "search"):
            return f"total={data.get('total', 0)}"
        if command == "read":
            return f"tab={data.get('tab')} chars={len(str(data.get('content') or ''))}"
        if command == "ask":
            return f"model={data.get('model_name')} answer_chars={len(str(data.get('answer') or ''))}"
        if command == "export":
            return f"{data.get('kind')} -> {data.get('out_path')} ({data.get('bytes', 0)} bytes)"
        if command == "hotwords":
            return f"hotwords={data.get('hotwords', '')[:120]}"
    if isinstance(data, list):
        return f"count={len(data)}"
    return "ok"


def _dispatch(args: argparse.Namespace, client: ShizhiClient) -> Tuple[str, str, Any]:
    cmd = args.command

    if cmd == "open":
        return "open", "", client.open_app(no_browser=bool(args.no_browser))

    if cmd == "status":
        return "status", "", client.get_status()

    if cmd == "prepare":
        target = str(args.source or args.task_id or "")
        return (
            "prepare",
            target,
            client.prepare(
                args.source,
                task_id=args.task_id,
                platform=args.platform,
                quality=args.quality,
                style=args.style,
                section=args.section,
                group=args.group,
                illustrated=not bool(args.no_illustrated),
                async_mode=bool(args.async_mode),
            ),
        )

    if cmd == "pending":
        return "pending", "", client.pending(limit=args.limit)

    if cmd == "commit":
        return (
            "commit",
            str(args.task_id),
            client.commit(
                args.task_id,
                markdown=args.markdown,
                markdown_file=args.markdown_file,
                style=args.style,
                title=args.title,
                group=args.group,
                visual_file=args.visual_file,
                author_agent=args.author,
            ),
        )

    if cmd == "note":
        return (
            "note",
            str(args.source),
            client.create_note(
                args.source,
                style=args.style,
                section=args.section,
                vision=bool(args.vision),
                vision_mode=args.vision_mode,
                consent=bool(args.consent),
                group=args.group,
                model=args.model,
                wait=bool(args.wait),
                timeout=args.timeout,
            ),
        )

    if cmd == "download":
        return (
            "download",
            str(args.url),
            client.download_media(
                args.url,
                audio_only=bool(args.audio_only),
                quality=args.quality,
                section=args.section,
                wait=bool(args.wait),
                timeout=args.timeout,
            ),
        )

    if cmd == "transcribe":
        return (
            "transcribe",
            str(args.file),
            client.transcribe_file(
                args.file,
                hotwords=args.hotwords,
                srt=args.srt,
                out=args.out,
            ),
        )

    if cmd == "vision":
        return (
            "vision",
            str(args.note_id),
            client.analyze_vision(
                args.note_id,
                mode=args.mode,
                consent=bool(args.consent),
                merge=bool(args.merge),
                wait=bool(args.wait),
                timeout=args.timeout,
            ),
        )

    if cmd == "rewrite":
        return (
            "rewrite",
            str(args.note_id),
            client.rewrite_note(
                args.note_id,
                style=args.style,
                include_visual=not bool(args.no_visual),
                model=args.model,
            ),
        )

    if cmd == "list":
        target = args.group or args.q or ""
        return (
            "list",
            str(target),
            client.list_notes(q=args.q, group=args.group, status=args.status, limit=args.limit),
        )

    if cmd == "search":
        return "search", str(args.query), client.search_notes(args.query, limit=args.limit)

    if cmd == "read":
        return (
            "read",
            f"{args.note_id}:{args.tab}",
            client.read_note(args.note_id, tab=args.tab, vision_mode=args.vision_mode, out=args.out),
        )

    if cmd == "ask":
        return "ask", str(args.note_id), client.ask_note(args.note_id, args.question, model=args.model)

    if cmd == "groups":
        sub = args.groups_action
        if sub == "list" or not sub:
            return "groups:list", "", client.list_groups()
        if sub == "create":
            return "groups:create", str(args.name), client.create_group(args.name)
        if sub == "move":
            return "groups:move", f"{args.note_id} -> {args.group}", client.move_note_group(args.note_id, args.group)
        raise ShizhiClientError(f"不支持的 groups 子命令：{sub}")

    if cmd == "styles":
        sub = args.styles_action
        if sub == "list" or not sub:
            return "styles:list", "", client.list_styles()
        if sub == "default":
            return "styles:default", str(args.style), client.set_default_style(args.style)
        if sub == "add":
            return (
                "styles:add",
                str(args.name),
                client.add_custom_style(name=args.name, prompt=args.prompt, description=args.desc),
            )
        raise ShizhiClientError(f"不支持的 styles 子命令：{sub}")

    if cmd == "hotwords":
        sub = args.hotwords_action
        if sub == "get" or not sub:
            return "hotwords:get", "", client.get_hotwords()
        if sub == "set":
            return "hotwords:set", str(args.words), client.set_hotwords(args.words)
        if sub == "add":
            return "hotwords:add", str(args.words), client.add_hotwords(args.words)
        raise ShizhiClientError(f"不支持的 hotwords 子命令：{sub}")

    if cmd == "export":
        if args.group:
            return "export", f"group:{args.group}", client.export_group(args.group, args.out)
        if args.note_id:
            return "export", str(args.note_id), client.export_note(args.note_id, args.out)
        raise ShizhiClientError("请提供 <note_id> 或 --group <分组名或ID>")

    if cmd == "install-skills":
        return "install-skills", "shizhi CLI + agy/codex Skill", client.install_skills()

    raise ShizhiClientError(f"未知命令：{cmd}")


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    client: Optional[ShizhiClient] = None,
) -> int:
    _ensure_utf8_streams()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if not args.command:
        parser.print_help()
        return 0

    cli_client = client if client is not None else ShizhiClient()

    if args.command == "mcp":
        if not args.stdio:
            sys.stderr.write("请使用 `shizhi mcp --stdio` 启动 Stdio MCP Server。\n")
            return 2
        from app.cli.mcp_server import run_stdio_server

        run_stdio_server(client=cli_client)
        return 0

    if args.command == "skill":
        try:
            text = cli_client.get_skill_text()
            if getattr(args, "json_output", False):
                print(json.dumps({"skill": text}, ensure_ascii=False, indent=2))
            else:
                sys.stdout.write(text)
                if not text.endswith("\n"):
                    sys.stdout.write("\n")
            return 0
        except Exception as exc:
            err_text = sanitize_text(exc)
            if getattr(args, "json_output", False):
                print(json.dumps({"ok": False, "error": err_text}, ensure_ascii=False, indent=2))
            else:
                sys.stderr.write(f"错误：{err_text}\n")
            return 1

    started = time.perf_counter()
    action = str(args.command)
    target = ""
    try:
        action, target, data = _dispatch(args, cli_client)
        safe_data = sanitize_payload(data)
        duration_ms = int((time.perf_counter() - started) * 1000)
        _record_audit_safe(
            action,
            target=target,
            status="ok",
            summary=_summarize_result(args.command, safe_data),
            duration_ms=duration_ms,
            client=cli_client,
        )
        if getattr(args, "json_output", False):
            print(json.dumps(safe_data, ensure_ascii=False, indent=2))
        else:
            print(_format_human(args.command, safe_data))
        return 0
    except ShizhiClientError as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        err_text = sanitize_text(exc)
        _record_audit_safe(
            action,
            target=target,
            status="error",
            summary=err_text,
            duration_ms=duration_ms,
            client=cli_client,
        )
        if getattr(args, "json_output", False):
            print(json.dumps({"ok": False, "error": err_text}, ensure_ascii=False, indent=2))
        else:
            sys.stderr.write(f"错误：{err_text}\n")
        return 1
    except Exception as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        err_text = sanitize_text(exc)
        _record_audit_safe(
            action,
            target=target,
            status="error",
            summary=err_text,
            duration_ms=duration_ms,
            client=cli_client,
        )
        if getattr(args, "json_output", False):
            print(json.dumps({"ok": False, "error": err_text}, ensure_ascii=False, indent=2))
        else:
            sys.stderr.write(f"未预期错误：{err_text}\n")
        return 1
