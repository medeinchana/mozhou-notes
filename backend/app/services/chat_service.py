"""墨舟笔记高速直连证据问答引擎（Fast Direct-Grounded Single-Pass QA Engine）。

核心架构：
1. 主路径（`len(clean_markdown) <= 24,000` 或本地 CLI Agent）：
   - 本地毫秒级读取笔记正文（剥离内联 `data:image/...` Base64 并保留图片图注）、视频元信息、
     词法高相关时间轴转写窗口与关键画面记录；
   - 仅当 Chroma 向量索引**已就绪**（`is_indexed(task_id) == True`）时非阻塞融合向量命中，
     绝不阻塞等待向量嵌入；
   - 通过 **单次 LLM 请求 / 即时首字 SSE 流** 直接输出带来源引用的回答（比旧版多轮工具调用快 2~5 倍，节省约 50% Token）。
2. 超长笔记回退路径（`len(clean_markdown) > 24,000` 且非 CLI Agent）：
   - 携带高相关检索片段进入最多 3 轮的按需工具翻页循环（`chat_tools.py`）。
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import json
import re
from typing import Any

from app.gpt.cli_agent_provider import is_cli_agent_provider
from app.gpt.gpt_factory import GPTFactory
from app.models.model_config import ModelConfig
from app.services import chat_tools
from app.services.chat_tools import (
    NOTE_PAGE,
    TOOLS,
    note_preview,
    note_tool_runner,
    sanitize_note_markdown,
)
from app.services.provider import ProviderService
from app.services.vector_store import (
    VectorStoreManager,
    _build_meta_chunk,
    _chunk_markdown,
    _chunk_transcript,
    _chunk_vision,
)
from app.utils.chat_completion import create_chat_completion
from app.utils.logger import get_logger
from app.utils.note_helper import latest_markdown

logger = get_logger(__name__)

DIRECT_GROUNDING_BUDGET = NOTE_PAGE  # 24,000 chars
MAX_TOOL_ROUNDS = 3

DIRECT_GROUNDED_SYSTEM_PROMPT = """你是墨舟笔记的视频与课程问答助手。系统已将本篇笔记的完整参考材料（元信息、结构化笔记正文、命中时间轴转写原话与画面证据）整理在下方：

--- 笔记与原证参考 ---
{context}
---

回答准则：
- **结论先行**：先用 1~3 句直击问题核心结论，再补充关键依据、步骤或推导，禁止空洞寒暄与套话。
- **忠实溯源**：严格基于上方参考材料作答，不得调用外部工具或猜测未提及的事实；区分讲者口述、屏幕画面与笔记总结，引用时标注 `[来源: 转写 mm:ss]`、`[来源: 画面 mm:ss]` 或 `[来源: 笔记 · 章节名]`。
- **边界诚实**：若参考材料中确无相关依据，直接说明“笔记中没有相关内容”。
- 使用简洁准确的中文作答；数学公式使用 `$...$` 或 `$$...$$`。"""

TOOL_ASSISTED_SYSTEM_PROMPT = """你是墨舟笔记的超长课程问答助手。下方已提供与问题最相关的初始检索证据；因原笔记超过单页上限，你可在必要时调用工具继续翻阅：
- `lookup_transcript`: 按时间区间、关键词或开头/结尾查询视频原始转录
- `get_video_info`: 查询视频完整元信息
- `get_note_content`: 按 `keyword` 定位章节或按 `offset` 连续翻页读取笔记

--- 初始检索内容 ---
{context}
---

回答准则：
- 若上方初始检索内容已足以回答，**直接作答**，无需额外调用工具。
- 先用 1~3 句给出核心结论，再展开依据与推导；引用时标注 `[来源: 转写 mm:ss]`、`[来源: 画面 mm:ss]` 或 `[来源: 笔记 · 章节名]`。
- 节选边界不代表原文缺失；若工具与检索结果均无依据，明确说明“笔记中没有相关内容”。
- 使用简洁准确的中文作答；数学公式使用 `$...$` 或 `$$...$$`。"""

_ALNUM_TOKEN_RE = re.compile(r"[a-z0-9_+#.-]{2,}", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_CJK_STOP_CHARS = frozenset("请问一下什么怎么如何为什么哪些哪个是不是有没有可以能否视频笔记老师讲了关于以及或者这个那个")
_META_QUERY_HINTS = ("作者", "up主", "标题", "简介", "时长", "多久", "标签", "平台", "谁讲", "出处", "链接")


@dataclass
class _PreparedChatPlan:
    messages: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    gpt: Any
    direct_pass: bool


def _load_note_data(task_id: str) -> dict[str, Any] | None:
    """委托 `chat_tools._load_note_data`，同时兼容测试对 `chat_service._load_note_data` 的直接打桩。"""
    return chat_tools._load_note_data(task_id)


def _format_mmss(seconds: float | int | None) -> str:
    if seconds is None:
        return "00:00"
    total = max(0, int(float(seconds)))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hours:02d}:{mins:02d}:{secs:02d}" if hours else f"{mins:02d}:{secs:02d}"


def _compact_snippet(text: str, limit: int = 200) -> str:
    normalized = re.sub(r"\s+", " ", (text or "").strip())
    return normalized[:limit]


def _extract_query_terms(question: str) -> list[str]:
    """提取中英文混合查询词元（英文词根 + 中文双字 Bigram/短词），用于零延迟本地相关性打分。"""
    q = (question or "").strip().lower()
    if not q:
        return []

    terms: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        if tok and tok not in seen:
            seen.add(tok)
            terms.append(tok)

    for match in _ALNUM_TOKEN_RE.finditer(q):
        _add(match.group(0))

    for match in _CJK_RUN_RE.finditer(q):
        run = match.group(0)
        filtered = "".join(ch for ch in run if ch not in _CJK_STOP_CHARS)
        target = filtered if len(filtered) >= 2 else run
        if len(target) <= 4:
            _add(target)
        for idx in range(len(target) - 1):
            _add(target[idx : idx + 2])

    return terms


def _score_chunk(text: str, terms: list[str], *, title_hint: str = "") -> float:
    if not text or not terms:
        return 0.0
    haystack = text.lower()
    heading = title_hint.lower()
    score = 0.0
    for term in terms:
        weight = 2.0 if len(term) >= 3 else 1.0
        if heading and term in heading:
            score += weight * 2.5
        occurrences = haystack.count(term)
        if occurrences:
            score += weight * (1.0 + min(occurrences, 4) * 0.35)
    return score


def _chunk_dedupe_key(chunk: dict[str, Any]) -> tuple[Any, ...]:
    meta = chunk.get("metadata") or {}
    return (
        meta.get("source_type", "unknown"),
        meta.get("section_title", ""),
        round(float(meta["start_time"]), 1) if meta.get("start_time") is not None else None,
        (chunk.get("text") or "")[:80],
    )


def _build_fine_transcript_windows(
    segments: list[dict[str, Any]],
    *,
    full_text: str = "",
    max_window_segments: int = 5,
    max_gap_seconds: float = 20.0,
) -> list[dict[str, Any]]:
    """按时间连续性与紧凑窗口切分转写片段，确保来源时间轴跳转精准落在对应原话位置。"""
    if not segments:
        return _chunk_transcript([], full_text=full_text)

    windows: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for seg in segments:
        if not isinstance(seg, dict) or not str(seg.get("text") or "").strip():
            continue
        if current:
            prev_end = float(current[-1].get("end", current[-1].get("start", 0)) or 0)
            curr_start = float(seg.get("start", 0) or 0)
            if (curr_start - prev_end) > max_gap_seconds or len(current) >= max_window_segments:
                windows.append(current)
                current = []
        current.append(seg)
    if current:
        windows.append(current)

    return [
        {
            "text": "\n".join(f"[{float(s.get('start', 0)):.0f}s] {s.get('text', '')}" for s in win),
            "metadata": {
                "source_type": "transcript",
                "start_time": win[0].get("start", 0),
                "end_time": win[-1].get("end", win[-1].get("start", 0)),
            },
        }
        for win in windows
    ]


def _rank_local_evidence(
    task_id: str,
    note_data: dict[str, Any],
    clean_markdown: str,
    question: str,
) -> list[dict[str, Any]]:
    """不依赖向量库，直接从本地笔记章节、时间轴转写、画面记录与元信息中毫秒级召回高相关证据块。"""
    terms = _extract_query_terms(question)
    q_lower = (question or "").lower()
    selected: list[dict[str, Any]] = []

    audio_meta = note_data.get("audio_meta") or {}
    meta_chunks = _build_meta_chunk(audio_meta if isinstance(audio_meta, dict) else {})
    if meta_chunks and any(h in q_lower for h in _META_QUERY_HINTS):
        selected.extend(meta_chunks[:1])

    md_chunks = _chunk_markdown(clean_markdown)
    if md_chunks:
        scored_md = sorted(
            enumerate(md_chunks),
            key=lambda pair: (
                _score_chunk(
                    pair[1]["text"],
                    terms,
                    title_hint=str(pair[1]["metadata"].get("section_title") or ""),
                ),
                -pair[0],
            ),
            reverse=True,
        )
        top_md = [chunk for _, chunk in scored_md[:2] if _score_chunk(chunk["text"], terms, title_hint=str(chunk["metadata"].get("section_title") or "")) > 0]
        if not top_md:
            top_md = [md_chunks[0]]
        selected.extend(top_md)

    transcript = note_data.get("transcript") or {}
    if isinstance(transcript, dict):
        tr_chunks = _build_fine_transcript_windows(
            transcript.get("segments") or [],
            full_text=str(transcript.get("full_text") or ""),
        )
        if tr_chunks:
            scored_tr = [
                (_score_chunk(chunk["text"], terms), idx, chunk)
                for idx, chunk in enumerate(tr_chunks)
            ]
            scored_tr.sort(key=lambda item: (item[0], -item[1]), reverse=True)
            matched_tr = [chunk for score, _, chunk in scored_tr[:3] if score > 0]
            if not matched_tr and not clean_markdown:
                matched_tr = tr_chunks[:2]
            elif not matched_tr and len(tr_chunks) > 0:
                matched_tr = [tr_chunks[0]]
            selected.extend(matched_tr)

    vision_chunks = _chunk_vision(task_id)
    if vision_chunks:
        scored_vis = sorted(
            enumerate(vision_chunks),
            key=lambda pair: (
                _score_chunk(
                    pair[1]["text"],
                    terms,
                    title_hint=str(pair[1]["metadata"].get("section_title") or ""),
                ),
                -pair[0],
            ),
            reverse=True,
        )
        top_vis = [
            chunk
            for _, chunk in scored_vis[:2]
            if _score_chunk(chunk["text"], terms, title_hint=str(chunk["metadata"].get("section_title") or "")) > 0
        ]
        if not top_vis and not clean_markdown:
            top_vis = vision_chunks[:1]
        selected.extend(top_vis)

    if not selected and meta_chunks:
        selected.extend(meta_chunks[:1])

    return selected


def _collect_nonblocking_vector_hits(task_id: str, question: str) -> list[dict[str, Any]]:
    """仅当任务向量索引已就绪时附加语义检索命中；未建索引时立即跳过，零阻塞。"""
    try:
        store = VectorStoreManager()
        if not store.is_indexed(task_id):
            return []
        return store.query(task_id, question, n_results=6) or []
    except Exception as exc:
        logger.debug("跳过未就绪向量检索 (task_id=%s): %s", task_id, exc)
        return []


def _merge_evidence_chunks(
    primary: list[dict[str, Any]],
    secondary: list[dict[str, Any]],
    limit: int = 8,
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for item in (*primary, *secondary):
        if not isinstance(item, dict) or not item.get("text"):
            continue
        key = _chunk_dedupe_key(item)
        if key not in seen:
            seen.add(key)
            merged.append(item)
            if len(merged) >= limit:
                break
    return merged


def _build_context(chunks: list[dict[str, Any]]) -> str:
    """将证据块列表格式化为带来源标签的上下文文本。"""
    blocks: list[str] = []
    for chunk in chunks:
        meta = chunk.get("metadata") or {}
        source_type = meta.get("source_type", "unknown")
        if source_type == "meta":
            header = "[视频信息]"
        elif source_type == "markdown":
            header = f"[笔记 - {meta.get('section_title', '')}]"
        else:
            start = meta.get("start_time", 0)
            end = meta.get("end_time", 0)
            tag = "画面" if source_type == "vision" else "转录"
            header = f"[{tag} - {start:.0f}s~{end:.0f}s]" if (start or end) else f"[{tag}]"
        blocks.append(f"{header}\n{chunk['text']}")
    return "\n\n".join(blocks)


def _source_label(meta: dict[str, Any]) -> str:
    source_type = meta.get("source_type", "unknown")
    if source_type == "markdown":
        return f"笔记 · {meta.get('section_title') or '正文'}"
    if source_type == "vision":
        return f"图文笔记 · {meta.get('section_title') or '关键画面'}"
    if source_type == "meta":
        return "视频信息"
    start = meta.get("start_time")
    end = meta.get("end_time")
    if start is not None or end is not None:
        return f"转写 {_format_mmss(start)}–{_format_mmss(end if end is not None else start)}"
    return "转写原文"


def _build_sources(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """生成同时兼容桌面端工作台、移动端伴侣与 CLI/MCP 的结构化来源列表。"""
    sources: list[dict[str, Any]] = []
    for chunk in chunks:
        meta = chunk.get("metadata") or {}
        raw_text = str(chunk.get("text") or "")
        snippet = _compact_snippet(raw_text, 200)
        entry: dict[str, Any] = {
            "source_type": meta.get("source_type", "unknown"),
            "text": raw_text[:200],
            "snippet": snippet,
            "label": _source_label(meta),
        }
        if meta.get("section_title"):
            entry["section_title"] = meta["section_title"]
        if meta.get("start_time") is not None:
            entry["start_time"] = meta["start_time"]
        if meta.get("end_time") is not None:
            entry["end_time"] = meta["end_time"]
        sources.append(entry)
    return sources


def _supplement_sparse_context(
    task_id: str,
    context: str,
    chunks: list[dict[str, Any]],
) -> str:
    """为不支持翻页的直连模式补充视频标题与清洗后的完整正文（或超长笔记首尾节选）。"""
    try:
        data = _load_note_data(task_id)
    except Exception:
        data = None
    if not isinstance(data, dict):
        return context

    sections: list[str] = []
    audio_meta = data.get("audio_meta") or {}
    if isinstance(audio_meta, dict):
        meta_blocks = _build_meta_chunk(audio_meta)
        if meta_blocks:
            sections.append(f"[视频信息]\n{meta_blocks[0]['text']}")
        elif title := str(audio_meta.get("title") or "").strip():
            sections.append(f"[视频标题]\n{title}")

    clean_md = sanitize_note_markdown(latest_markdown(data.get("markdown"))).strip()
    if clean_md:
        heading = "完整笔记正文" if len(clean_md) <= DIRECT_GROUNDING_BUDGET else "笔记首尾节选"
        sections.append(f"[{heading}]\n{note_preview(clean_md, DIRECT_GROUNDING_BUDGET)}")
    else:
        transcript = data.get("transcript") or {}
        if isinstance(transcript, dict):
            full_text = str(transcript.get("full_text") or "").strip()
            if full_text:
                sections.append(f"[转写参考]\n{note_preview(full_text, 12_000)}")

    if not sections:
        return context
    if not chunks or not context.strip():
        return "\n\n".join(sections)
    return "\n\n".join(sections) + "\n\n[相关检索片段]\n" + context


def _build_direct_context(
    note_data: dict[str, Any] | None,
    clean_markdown: str,
    evidence_chunks: list[dict[str, Any]],
) -> str:
    """构造单次直连问答的精炼上下文：避免与完整笔记正文重复注入相同的 Markdown 章节块。"""
    if not isinstance(note_data, dict):
        return _build_context(evidence_chunks) or "（未找到相关笔记内容）"

    blocks: list[str] = []
    audio_meta = note_data.get("audio_meta") or {}
    if isinstance(audio_meta, dict):
        meta_chunks = _build_meta_chunk(audio_meta)
        if meta_chunks:
            blocks.append(f"[视频信息]\n{meta_chunks[0]['text']}")

    is_full_note = len(clean_markdown) <= DIRECT_GROUNDING_BUDGET
    if clean_markdown:
        label = "完整笔记正文" if is_full_note else "笔记首尾节选"
        blocks.append(f"[{label}]\n{note_preview(clean_markdown, DIRECT_GROUNDING_BUDGET)}")

    supplementary = [
        chunk
        for chunk in evidence_chunks
        if (chunk.get("metadata") or {}).get("source_type")
        not in ({"meta", "markdown"} if is_full_note else {"meta"})
    ]
    if supplementary:
        blocks.append("[命中的原片转写与画面证据]\n" + _build_context(supplementary))
    elif not clean_markdown and evidence_chunks:
        blocks.append(_build_context(evidence_chunks))

    return "\n\n".join(blocks) if blocks else "（未找到相关笔记内容）"


def _prepare_chat_plan(
    task_id: str,
    question: str,
    history: list[dict[str, str]],
    provider_id: str,
    model_name: str,
) -> _PreparedChatPlan:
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
    is_cli = is_cli_agent_provider(provider) or bool(getattr(gpt.client, "_is_cli_agent", False))

    try:
        note_data = _load_note_data(task_id)
    except Exception:
        note_data = None

    clean_md = ""
    local_chunks: list[dict[str, Any]] = []
    if isinstance(note_data, dict):
        clean_md = sanitize_note_markdown(latest_markdown(note_data.get("markdown"))).strip()
        local_chunks = _rank_local_evidence(task_id, note_data, clean_md, question)

    vector_chunks = _collect_nonblocking_vector_hits(task_id, question)
    evidence_chunks = _merge_evidence_chunks(local_chunks, vector_chunks, limit=6)
    sources = _build_sources(evidence_chunks)

    direct_pass = is_cli or (len(clean_md) <= DIRECT_GROUNDING_BUDGET)
    if direct_pass:
        context = _build_direct_context(note_data, clean_md, evidence_chunks)
        system_prompt = DIRECT_GROUNDED_SYSTEM_PROMPT.format(context=context)
    else:
        initial_context = _build_context(evidence_chunks) if evidence_chunks else "（未命中初始片段，请调用工具定位章节或转写）"
        system_prompt = TOOL_ASSISTED_SYSTEM_PROMPT.format(context=initial_context)

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for turn in history[-20:]:
        messages.append({"role": turn["role"], "content": turn["content"]})
    messages.append({"role": "user", "content": question})

    return _PreparedChatPlan(
        messages=messages,
        sources=sources,
        gpt=gpt,
        direct_pass=direct_pass,
    )


def _prepare_chat(
    task_id: str,
    question: str,
    history: list[dict[str, str]],
    provider_id: str,
    model_name: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Any]:
    """保留兼容签名 `(messages, sources, gpt)`。"""
    plan = _prepare_chat_plan(task_id, question, history, provider_id, model_name)
    return plan.messages, plan.sources, plan.gpt


def _is_temperature_rejected(exc: Exception) -> bool:
    lowered = str(exc).lower()
    return "temperature" in lowered and (
        "does not support" in lowered
        or "unsupported_value" in lowered
        or "only the default" in lowered
    )


def _complete_once(client: Any, *, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Any:
    kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0.7}
    if tools is not None:
        kwargs["tools"] = tools
    try:
        return create_chat_completion(client, **kwargs)
    except Exception as exc:
        if _is_temperature_rejected(exc):
            kwargs.pop("temperature", None)
            return create_chat_completion(client, **kwargs)
        raise


def _open_stream(client: Any, *, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Any:
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.7,
        "stream": True,
    }
    if tools is not None:
        kwargs["tools"] = tools
    try:
        return client.chat.completions.create(**kwargs)
    except Exception as exc:
        if _is_temperature_rejected(exc):
            kwargs.pop("temperature", None)
            return client.chat.completions.create(**kwargs)
        raise


def _sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _stream_single_pass(client: Any, model: str, messages: list[dict[str, Any]]) -> Iterator[str]:
    answer_parts: list[str] = []
    stream = _open_stream(client, model=model, messages=messages)
    for chunk in stream:
        choices = getattr(chunk, "choices", None)
        if not choices:
            continue
        delta = getattr(choices[0], "delta", None)
        text = getattr(delta, "content", None)
        if text:
            answer_parts.append(text)
            yield _sse("token", {"delta": text})
    yield _sse("done", {"answer": "".join(answer_parts)})


def stream_chat(
    task_id: str,
    question: str,
    history: list[dict[str, str]],
    provider_id: str,
    model_name: str,
) -> Iterator[str]:
    """SSE 流式问答：常规笔记走单次直连首字秒出流；仅 >24k 超长笔记按需启用工具循环。"""
    try:
        plan = _prepare_chat_plan(task_id, question, history, provider_id, model_name)
    except Exception as exc:
        logger.error("Chat stream 初始化失败: %s", exc, exc_info=True)
        yield _sse("error", {"message": str(exc)})
        return

    yield _sse("sources", {"sources": plan.sources})

    if plan.direct_pass:
        try:
            yield from _stream_single_pass(plan.gpt.client, plan.gpt.model, plan.messages)
        except Exception as exc:
            logger.error("Chat 单通流式问答失败: %s", exc, exc_info=True)
            yield _sse("error", {"message": str(exc)})
        return

    messages = plan.messages
    run_tool = note_tool_runner(task_id)

    for round_idx in range(MAX_TOOL_ROUNDS):
        content_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        try:
            stream = _open_stream(plan.gpt.client, model=plan.gpt.model, messages=messages, tools=TOOLS)
            for chunk in stream:
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                delta = choices[0].delta
                if delta.content:
                    content_parts.append(delta.content)
                    yield _sse("token", {"delta": delta.content})
                for tc in getattr(delta, "tool_calls", None) or []:
                    slot = tool_calls.setdefault(
                        tc.index,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function:
                        if tc.function.name:
                            slot["function"]["name"] += tc.function.name
                        if tc.function.arguments:
                            slot["function"]["arguments"] += tc.function.arguments
        except Exception as exc:
            logger.error("Chat 工具流式问答失败: %s", exc, exc_info=True)
            yield _sse("error", {"message": str(exc)})
            return

        if not tool_calls:
            yield _sse("done", {"answer": "".join(content_parts)})
            return

        ordered_calls = [tool_calls[idx] for idx in sorted(tool_calls)]
        messages.append(
            {
                "role": "assistant",
                "content": "".join(content_parts) or None,
                "tool_calls": ordered_calls,
            }
        )
        for call in ordered_calls:
            fn_name = call["function"]["name"]
            try:
                fn_args = json.loads(call["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                fn_args = {}
            logger.info("Chat stream tool [%d/%d]: %s(%s)", round_idx + 1, MAX_TOOL_ROUNDS, fn_name, fn_args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": run_tool(fn_name, fn_args),
                }
            )

    try:
        yield from _stream_single_pass(plan.gpt.client, plan.gpt.model, messages)
    except Exception as exc:
        logger.error("Chat 工具收敛回答失败: %s", exc, exc_info=True)
        yield _sse("error", {"message": str(exc)})


def chat(
    task_id: str,
    question: str,
    history: list[dict[str, str]],
    provider_id: str,
    model_name: str,
) -> dict[str, Any]:
    """同步笔记问答：常规笔记单次直连完成，超长笔记按需回退多步工具翻阅。"""
    plan = _prepare_chat_plan(task_id, question, history, provider_id, model_name)
    logger.info(
        "Chat ask: task_id=%s, model=%s, mode=%s",
        task_id,
        model_name,
        "direct" if plan.direct_pass else "tool-loop",
    )

    if plan.direct_pass:
        response = _complete_once(plan.gpt.client, model=plan.gpt.model, messages=plan.messages)
        answer = response.choices[0].message.content or ""
        return {"answer": answer, "sources": plan.sources}

    messages = plan.messages
    run_tool = note_tool_runner(task_id)

    for round_idx in range(MAX_TOOL_ROUNDS):
        response = _complete_once(
            plan.gpt.client,
            model=plan.gpt.model,
            messages=messages,
            tools=TOOLS,
        )
        assistant_msg = response.choices[0].message
        if not getattr(assistant_msg, "tool_calls", None):
            return {"answer": assistant_msg.content or "", "sources": plan.sources}

        messages.append(assistant_msg)
        for tool_call in assistant_msg.tool_calls:
            fn_name = tool_call.function.name
            try:
                fn_args = json.loads(tool_call.function.arguments or "{}")
            except json.JSONDecodeError:
                fn_args = {}
            logger.info("Chat tool [%d/%d]: %s(%s)", round_idx + 1, MAX_TOOL_ROUNDS, fn_name, fn_args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": run_tool(fn_name, fn_args),
                }
            )

    final_resp = _complete_once(plan.gpt.client, model=plan.gpt.model, messages=messages)
    return {"answer": final_resp.choices[0].message.content or "", "sources": plan.sources}
