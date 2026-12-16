"""通用多模态笔记总结引擎：支持长课分段、分层归并、指数退避重试与原子断点续跑。"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any

from app.gpt.base import GPT
from app.gpt.prompt import MERGE_PROMPT
from app.gpt.prompt_builder import generate_base_prompt, get_style_format
from app.gpt.request_chunker import RequestChunker
from app.models.gpt_model import GPTSource
from app.models.transcriber_model import TranscriptSegment

_DEFAULT_MAX_REQUEST_BYTES = 45 * 1024 * 1024
_RETRYABLE_STATUS_CODES = frozenset({408, 409, 429, 500, 502, 503, 504, 524})
_RETRYABLE_ERROR_MARKERS = (
    "error code: 524",
    "bad_response_status_code",
    "timed out",
    "timeout",
    "rate limit",
    "error code: 429",
    "error code: 500",
    "error code: 502",
    "error code: 503",
    "error code: 504",
    "apiconnectionerror",
    "connection error",
    "service unavailable",
)


def build_multimodal_user_content(
    prompt_text: str,
    image_urls: Sequence[str] | None = None,
) -> str | list[dict[str, Any]]:
    """无图片时返回纯字符串兼容纯文本模型；有图片时构造标准 Vision 内容部件列表。"""
    urls = [url for url in (image_urls or ()) if url]
    if not urls:
        return prompt_text
    parts: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    parts.extend(
        {"type": "image_url", "image_url": {"url": url, "detail": "auto"}}
        for url in urls
    )
    return parts


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    """使用同目录唯一临时文件 + fsync + `os.replace` 原子落盘 JSON 断点文件。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class UniversalGPT(GPT):
    """兼容 OpenAI SDK 与本地 CLI Agent 客户端的统一笔记总结器。"""

    def __init__(self, client: Any, model: str, temperature: float = 0.7) -> None:
        self.client = client
        self.model = model
        self.temperature = temperature
        self.screenshot: bool | None = False
        self.link: bool | None = False
        self.max_request_bytes = int(
            os.getenv("OPENAI_MAX_REQUEST_BYTES", str(_DEFAULT_MAX_REQUEST_BYTES))
        )
        self.checkpoint_dir = Path(os.getenv("NOTE_OUTPUT_DIR", "note_results"))
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        self._max_retry_attempts = max(1, int(os.getenv("OPENAI_RETRY_ATTEMPTS", "3")))
        self._retry_base_backoff = float(os.getenv("OPENAI_RETRY_BACKOFF_SECONDS", "1.5"))

    @staticmethod
    def _format_time(seconds: float) -> str:
        total = max(0, int(seconds))
        hours, rem = divmod(total, 3600)
        minutes, secs = divmod(rem, 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"

    def _build_segment_text(self, segments: Sequence[Any]) -> str:
        return "\n".join(
            f"{self._format_time(seg.start)} - {str(seg.text).strip()}"
            for seg in segments
        )

    @staticmethod
    def ensure_segments_type(segments: Sequence[Any]) -> list[TranscriptSegment]:
        return [
            TranscriptSegment(**seg) if isinstance(seg, dict) else seg
            for seg in segments
        ]

    def create_messages(self, segments: list[TranscriptSegment], **kwargs: Any) -> list[dict[str, Any]]:
        prompt_text = generate_base_prompt(
            title=kwargs.get("title"),
            segment_text=self._build_segment_text(segments),
            tags=kwargs.get("tags"),
            _format=kwargs.get("_format"),
            style=kwargs.get("style"),
            extras=kwargs.get("extras"),
        )
        content = build_multimodal_user_content(prompt_text, kwargs.get("video_img_urls"))
        return [{"role": "user", "content": content}]

    def list_models(self) -> Any:
        return self.client.models.list()

    @staticmethod
    def _estimate_messages_bytes(messages: list[dict[str, Any]]) -> int:
        return len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))

    @staticmethod
    def _build_merge_messages(partials: Sequence[str], style_prompt: str = "") -> list[dict[str, str]]:
        sections = [MERGE_PROMPT]
        if style_prompt:
            sections.append(
                "按以下风格整理全篇，篇幅和数量限制按整篇计算。只选编已有内容，不补写新例子。"
                "如有目录、候选标题、自测或总结，各自合成一组，保留题目和答案的对应关系。\n"
                + style_prompt
            )
        sections.append("待合并的笔记片段\n\n" + "\n\n---\n\n".join(partials))
        return [{"role": "user", "content": "\n".join(sections)}]

    def _checkpoint_path(self, checkpoint_key: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in checkpoint_key)
        return self.checkpoint_dir / f"{safe}.gpt.checkpoint.json"

    def _build_source_signature(self, source: GPTSource) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": self.temperature,
            "max_request_bytes": self.max_request_bytes,
            "title": source.title,
            "tags": source.tags,
            "format": source._format,
            "style": source.style,
            "extras": source.extras,
            "video_img_urls": source.video_img_urls or [],
            "segments": [
                {
                    "start": getattr(seg, "start", None),
                    "end": getattr(seg, "end", None),
                    "text": getattr(seg, "text", ""),
                }
                for seg in source.segment
            ],
        }
        style_prompt = get_style_format(source.style)
        if style_prompt:
            payload["style_prompt"] = style_prompt
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _load_checkpoint(self, checkpoint_key: str, source_signature: str) -> dict[str, Any] | None:
        path = self._checkpoint_path(checkpoint_key)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("source_signature") != source_signature:
                path.unlink(missing_ok=True)
                return None
            return data
        except Exception:
            path.unlink(missing_ok=True)
            return None

    def _save_checkpoint(
        self,
        checkpoint_key: str,
        source_signature: str,
        partials: list[str],
        phase: str,
    ) -> None:
        _atomic_write_json(
            self._checkpoint_path(checkpoint_key),
            {
                "version": 1,
                "source_signature": source_signature,
                "phase": phase,
                "partials": partials,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    def _clear_checkpoint(self, checkpoint_key: str) -> None:
        self._checkpoint_path(checkpoint_key).unlink(missing_ok=True)

    @staticmethod
    def _is_insufficient_quota_error(exc: Exception) -> bool:
        raw = str(exc)
        return (
            "insufficient_user_quota" in raw
            or "预扣费额度失败" in raw
            or "insufficient quota" in raw.lower()
        )

    @staticmethod
    def _is_retryable_error(exc: Exception) -> bool:
        lowered = str(exc).lower()
        if any(marker in lowered for marker in _RETRYABLE_ERROR_MARKERS):
            return True
        status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
        return status in _RETRYABLE_STATUS_CODES

    @staticmethod
    def _is_temperature_unsupported_error(exc: Exception) -> bool:
        lowered = str(exc).lower()
        return "temperature" in lowered and (
            "does not support" in lowered
            or "unsupported_value" in lowered
            or "only the default" in lowered
        )

    def _do_create(self, messages: list[dict[str, Any]]) -> Any:
        from app.utils.chat_completion import create_chat_completion

        try:
            return create_chat_completion(
                self.client,
                model=self.model,
                messages=messages,
                temperature=self.temperature,
            )
        except Exception as exc:
            if self._is_temperature_unsupported_error(exc):
                return create_chat_completion(
                    self.client,
                    model=self.model,
                    messages=messages,
                )
            raise

    def _chat_completion_create(self, messages: list[dict[str, Any]]) -> Any:
        for attempt in range(self._max_retry_attempts):
            try:
                return self._do_create(messages)
            except Exception as exc:
                is_last = attempt >= self._max_retry_attempts - 1
                if is_last or not self._is_retryable_error(exc):
                    raise
                time.sleep(self._retry_base_backoff * (2 ** attempt))
        raise RuntimeError("chat completion failed without exception")

    def _completion_text(self, messages: list[dict[str, Any]]) -> str:
        response = self._chat_completion_create(messages)
        choices = getattr(response, "choices", None) or []
        first_choice = choices[0] if choices else None
        message = getattr(first_choice, "message", None)
        content = getattr(message, "content", None)
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("模型未返回有效正文，请检查模型配置、额度或响应内容后重试。")
        if getattr(first_choice, "finish_reason", None) == "length":
            raise RuntimeError("模型输出已达长度上限，正文不完整。请缩短课程片段或提高输出上限后重试。")
        return content.strip()

    def _merge_partials(
        self,
        partials: list[str],
        checkpoint_key: str | None,
        source_signature: str | None,
        style: str | None = None,
    ) -> str:
        style_prompt = get_style_format(style)

        def _build_group_messages(texts: Sequence[str], *_args: Any, **_kwargs: Any) -> list[dict[str, str]]:
            return self._build_merge_messages(texts, style_prompt)

        merge_chunker = RequestChunker(
            lambda *_args, **_kwargs: [],
            self.max_request_bytes,
            self._estimate_messages_bytes,
        )

        current = list(partials)
        while len(current) > 1:
            groups = merge_chunker.group_texts_by_budget(current, _build_group_messages)
            if len(groups) == len(current):
                raise ValueError("请求字节上限不足以合并任意相邻两段笔记，请提高 OPENAI_MAX_REQUEST_BYTES 或缩短课程片段。")

            next_round: list[str] = []
            consumed = 0
            for group in groups:
                try:
                    merged_piece = group[0] if len(group) == 1 else self._completion_text(_build_group_messages(group))
                except Exception:
                    if checkpoint_key and source_signature:
                        self._save_checkpoint(checkpoint_key, source_signature, next_round + current[consumed:], "merge")
                    raise

                next_round.append(merged_piece)
                consumed += len(group)
                if checkpoint_key and source_signature:
                    self._save_checkpoint(checkpoint_key, source_signature, next_round + current[consumed:], "merge")

            current = next_round

        return current[0]

    def summarize(self, source: GPTSource) -> str:
        self.screenshot = source.screenshot
        self.link = source.link
        source.segment = self.ensure_segments_type(source.segment)
        checkpoint_key = source.checkpoint_key
        source_signature = self._build_source_signature(source) if checkpoint_key else None

        partials: list[str] = []
        if checkpoint_key and source_signature:
            saved = self._load_checkpoint(checkpoint_key, source_signature)
            if saved and isinstance(saved.get("partials"), list):
                partials = list(saved["partials"])
                if partials and saved.get("phase") == "merge":
                    merged = self._merge_partials(partials, checkpoint_key, source_signature, source.style)
                    self._clear_checkpoint(checkpoint_key)
                    return merged

        chunker = RequestChunker(
            lambda segs, imgs, **kw: self.create_messages(segs, video_img_urls=imgs, **kw),
            self.max_request_bytes,
            self._estimate_messages_bytes,
        )

        chunk_kwargs = {
            "title": source.title,
            "tags": source.tags,
            "_format": source._format,
            "style": source.style,
            "extras": source.extras,
        }
        try:
            chunks = chunker.chunk(
                source.segment,
                source.video_img_urls or [],
                visual_only=bool(source.extras and getattr(source, "visual_only", False)),
                **chunk_kwargs,
            )
        except ValueError as exc:
            if not source.video_img_urls:
                raise
            if source.style == "skill":
                raise ValueError("课程画面无法装入请求，请缩小拼图或提高 OPENAI_MAX_REQUEST_BYTES。") from exc
            chunks = chunker.chunk(source.segment, [], **chunk_kwargs)

        if not chunks:
            raise ValueError("没有可用于生成笔记的转写内容，请检查音频或切换转写引擎。")

        if len(partials) > len(chunks):
            partials = []

        for chunk in chunks[len(partials) :]:
            messages = self.create_messages(
                chunk.segments,
                video_img_urls=chunk.image_urls,
                **chunk_kwargs,
            )
            try:
                piece = self._completion_text(messages)
            except Exception:
                if checkpoint_key and source_signature:
                    self._save_checkpoint(checkpoint_key, source_signature, partials, "summarize")
                raise

            partials.append(piece)
            if checkpoint_key and source_signature:
                self._save_checkpoint(checkpoint_key, source_signature, partials, "summarize")

        if len(partials) == 1:
            if checkpoint_key:
                self._clear_checkpoint(checkpoint_key)
            return partials[0]

        merged = self._merge_partials(partials, checkpoint_key, source_signature, source.style)
        if checkpoint_key:
            self._clear_checkpoint(checkpoint_key)
        return merged
