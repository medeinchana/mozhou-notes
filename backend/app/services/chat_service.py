import json
from typing import Optional

from app.utils.chat_completion import create_chat_completion

from app.gpt.cli_agent_provider import is_cli_agent_provider
from app.gpt.gpt_factory import GPTFactory
from app.models.model_config import ModelConfig
from app.services.provider import ProviderService
from app.services.vector_store import VectorStoreManager
from app.services.chat_tools import NOTE_PAGE, TOOLS, note_preview, note_tool_runner, _load_note_data
from app.utils.logger import get_logger
from app.utils.note_helper import latest_markdown

logger = get_logger(__name__)

SYSTEM_PROMPT = """你是一个视频笔记问答助手。你拥有以下能力：

1. 系统已自动检索了一些相关内容作为初始参考（见下方）
2. 你可以调用工具主动查询更多信息：
   - lookup_transcript: 查询视频原始转录文本（支持按时间、关键词、位置筛选）
   - get_video_info: 获取视频元信息（标题、作者、简介、标签等）
   - get_note_content: 读取笔记，支持按章节关键词定位或按字符位置翻页

--- 初始检索内容 ---
{context}
---

回答要求：
- 先用 1~3 句话给出结论，再给依据和必要的推导；不要一上来铺陈背景。
- 回答关于视频具体原话、细节时，用 lookup_transcript 查询原文。
- 回答关于作者、标题等基本信息时，用 get_video_info 查询。
- 检索片段和长文节选仅限本次展示范围，不代表原文缺失。需要中间内容时，用 get_note_content 的 keyword 或 offset 继续读取。不要把片段边界说成原笔记被截断。
- 区分老师口述、屏幕内容和笔记总结。引用时标注 [来源: 转写 mm:ss]、[来源: 画面 mm:ss] 或 [来源: 笔记 · 章节名]。
- 如果检索内容和工具结果都不足以回答，明确说“笔记中没有相关内容”，不要猜。
- 请用中文回答，保持简洁准确；公式用 `$...$` 或 `$$...$$`。"""

CLI_AGENT_SYSTEM_PROMPT = """你是一个视频笔记问答助手。系统已为你检索并整理了该视频的相关笔记、转写与元信息参考（见下方）。

--- 参考内容 ---
{context}
---

回答要求：
- 先用 1~3 句话给出结论，再给依据和必要的推导；不要一上来铺陈背景。
- 严格基于上方参考内容作答，不要调用任何外部工具或读取本地文件系统。
- 节选和检索片段的边界不是原文的结尾。缺少依据时说明当前参考内容的范围，不推断原文缺失。
- 区分老师口述、屏幕内容和笔记总结。引用时标注 [来源: 转写 mm:ss]、[来源: 画面 mm:ss] 或 [来源: 笔记 · 章节名]。
- 如果参考内容不足以回答，明确说“笔记中没有相关内容”，不要猜。
- 请用中文回答，保持简洁准确；公式用 `$...$` 或 `$$...$$`。"""


def _supplement_sparse_context(task_id: str, context: str, chunks: list[dict]) -> str:
    """CLI 无法翻页，长文同时保留首尾和相关检索片段。"""
    try:
        data = _load_note_data(task_id)
    except Exception:
        data = None
    if not isinstance(data, dict):
        return context

    extras: list[str] = []
    audio_meta = data.get("audio_meta") or {}
    if isinstance(audio_meta, dict):
        title = str(audio_meta.get("title") or "").strip()
        if title:
            extras.append(f"[视频标题]\n{title}")

    md_text = latest_markdown(data.get("markdown")).strip()
    if md_text:
        label = "完整笔记正文" if len(md_text) <= NOTE_PAGE else "笔记首尾节选"
        extras.append(f"[{label}]\n{note_preview(md_text)}")
    else:
        transcript = data.get("transcript") or {}
        if isinstance(transcript, dict):
            full_text = str(transcript.get("full_text") or "").strip()
            if full_text:
                extras.append(f"[转写参考]\n{note_preview(full_text, 12000)}")

    if not extras:
        return context
    if not chunks:
        return "\n\n".join(extras)
    return "\n\n".join(extras) + "\n\n[相关检索片段]\n" + context


def _build_context(chunks: list[dict]) -> str:
    """将检索到的片段拼接为上下文文本。"""
    parts = []
    for chunk in chunks:
        meta = chunk.get("metadata", {})
        source_type = meta.get("source_type", "unknown")
        if source_type == "meta":
            label = "[视频信息]"
        elif source_type == "markdown":
            label = f"[笔记 - {meta.get('section_title', '')}]"
        else:
            start = meta.get("start_time", 0)
            end = meta.get("end_time", 0)
            source = "画面" if source_type == "vision" else "转录"
            label = f"[{source} - {start:.0f}s~{end:.0f}s]" if start or end else f"[{source}]"
        parts.append(f"{label}\n{chunk['text']}")
    return "\n\n".join(parts)


def _build_sources(chunks: list[dict]) -> list[dict]:
    """从检索片段中提取来源信息。"""
    sources = []
    for chunk in chunks:
        meta = chunk.get("metadata", {})
        source = {
            "text": chunk["text"][:200],
            "source_type": meta.get("source_type", "unknown"),
        }
        if meta.get("section_title"):
            source["section_title"] = meta["section_title"]
        if meta.get("start_time") is not None:
            source["start_time"] = meta["start_time"]
        if meta.get("end_time") is not None:
            source["end_time"] = meta["end_time"]
        sources.append(source)
    return sources


def _prepare_chat(
    task_id: str,
    question: str,
    history: list[dict],
    provider_id: str,
    model_name: str,
):
    """检索 + 构造消息 + 客户端，供普通问答和流式问答复用。"""
    provider = ProviderService.get_provider_by_id(provider_id)
    if not provider:
        raise ValueError(f"未找到模型供应商: {provider_id}")

    config = ModelConfig(
        api_key=provider["api_key"],
        base_url=provider["base_url"],
        model_name=model_name,
        provider=provider["type"],
        name=provider["name"],
        provider_id=provider["id"],
    )
    gpt = GPTFactory.from_config(config)
    cli_agent = is_cli_agent_provider(provider) or bool(getattr(gpt.client, "_is_cli_agent", False))

    vector_store = VectorStoreManager()
    chunks = vector_store.query(task_id, question, n_results=6)
    sources = _build_sources(chunks) if chunks else []

    if cli_agent:
        raw_context = _build_context(chunks) if chunks else "（未检索到相关内容）"
        context = _supplement_sparse_context(task_id, raw_context, chunks)
        system_msg = CLI_AGENT_SYSTEM_PROMPT.format(context=context)
    else:
        context = _build_context(chunks) if chunks else "（未检索到相关内容，请使用工具查询）"
        system_msg = SYSTEM_PROMPT.format(context=context)

    messages = [{"role": "system", "content": system_msg}]
    for msg in history[-20:]:
        messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": question})

    return messages, sources, gpt


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def stream_chat(
    task_id: str,
    question: str,
    history: list[dict],
    provider_id: str,
    model_name: str,
):
    """SSE 流式问答，支持工具调用；本地 CLI Agent 自动直连流式输出（跳过 OpenAI tools）。"""
    try:
        messages, sources, gpt = _prepare_chat(task_id, question, history, provider_id, model_name)
    except Exception as exc:
        logger.error(f"Chat stream 准备失败: {exc}", exc_info=True)
        yield _sse("error", {"message": str(exc)})
        return

    yield _sse("sources", {"sources": sources})

    if bool(getattr(gpt.client, "_is_cli_agent", False)) or is_cli_agent_provider(provider_id):
        content_parts: list[str] = []
        try:
            stream = gpt.client.chat.completions.create(
                model=gpt.model,
                messages=messages,
                temperature=0.7,
                stream=True,
            )
            for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    content_parts.append(delta.content)
                    yield _sse("token", {"delta": delta.content})
            yield _sse("done", {"answer": "".join(content_parts)})
        except Exception as exc:
            logger.error(f"Chat CLI stream 失败: {exc}", exc_info=True)
            yield _sse("error", {"message": str(exc)})
        return

    run_tool = note_tool_runner(task_id)
    for round_i in range(3):
        content_parts: list[str] = []
        tool_calls: dict[int, dict] = {}
        try:
            stream = gpt.client.chat.completions.create(
                model=gpt.model,
                messages=messages,
                tools=TOOLS,
                temperature=0.7,
                stream=True,
            )
            for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    content_parts.append(delta.content)
                    yield _sse("token", {"delta": delta.content})
                for tool_call in delta.tool_calls or []:
                    entry = tool_calls.setdefault(
                        tool_call.index,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tool_call.id:
                        entry["id"] = tool_call.id
                    if tool_call.function:
                        if tool_call.function.name:
                            entry["function"]["name"] += tool_call.function.name
                        if tool_call.function.arguments:
                            entry["function"]["arguments"] += tool_call.function.arguments
        except Exception as exc:
            logger.error(f"Chat stream 失败: {exc}", exc_info=True)
            yield _sse("error", {"message": str(exc)})
            return

        if not tool_calls:
            yield _sse("done", {"answer": "".join(content_parts)})
            return

        messages.append({
            "role": "assistant",
            "content": "".join(content_parts) or None,
            "tool_calls": [tool_calls[index] for index in sorted(tool_calls)],
        })
        for index in sorted(tool_calls):
            call = tool_calls[index]
            try:
                args = json.loads(call["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            logger.info(f"Chat stream tool call [{round_i + 1}/3]: {call['function']['name']}({args})")
            result = run_tool(call["function"]["name"], args)
            messages.append({
                "role": "tool",
                "tool_call_id": call["id"],
                "content": result,
            })

    try:
        stream = gpt.client.chat.completions.create(
            model=gpt.model,
            messages=messages,
            temperature=0.7,
            stream=True,
        )
        final_parts: list[str] = []
        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                final_parts.append(delta.content)
                yield _sse("token", {"delta": delta.content})
        yield _sse("done", {"answer": "".join(final_parts)})
    except Exception as exc:
        logger.error(f"Chat stream 最终回答失败: {exc}", exc_info=True)
        yield _sse("error", {"message": str(exc)})


def chat(
    task_id: str,
    question: str,
    history: list[dict],
    provider_id: str,
    model_name: str,
) -> dict:
    """
    RAG + Tool Calling 问答（本地 CLI Agent 自动跳过 tools 直接基于检索上下文作答）。
    """
    messages, sources, gpt = _prepare_chat(task_id, question, history, provider_id, model_name)

    logger.info(f"Chat: task_id={task_id}, model={model_name}")

    if bool(getattr(gpt.client, "_is_cli_agent", False)) or is_cli_agent_provider(provider_id):
        response = create_chat_completion(
            gpt.client,
            model=gpt.model,
            messages=messages,
            temperature=0.7,
        )
        msg = response.choices[0].message
        return {"answer": msg.content or "", "sources": sources}

    # 4. Tool calling 循环（最多 3 轮）
    run_tool = note_tool_runner(task_id)
    max_rounds = 3
    for round_i in range(max_rounds):
        response = create_chat_completion(
            gpt.client,
            model=gpt.model,
            messages=messages,
            tools=TOOLS,
            temperature=0.7,
        )

        msg = response.choices[0].message

        # 没有工具调用，直接返回
        if not msg.tool_calls:
            return {"answer": msg.content or "", "sources": sources}

        # 处理工具调用
        messages.append(msg)

        for tool_call in msg.tool_calls:
            fn_name = tool_call.function.name
            try:
                fn_args = json.loads(tool_call.function.arguments)
            except json.JSONDecodeError:
                fn_args = {}

            logger.info(f"Tool call [{round_i+1}/{max_rounds}]: {fn_name}({fn_args})")

            result = run_tool(fn_name, fn_args)

            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": result,
            })

    # 超过最大轮次，做最后一次不带 tools 的调用
    response = create_chat_completion(
        gpt.client,
        model=gpt.model,
        messages=messages,
        temperature=0.7,
    )

    return {"answer": response.choices[0].message.content or "", "sources": sources}
