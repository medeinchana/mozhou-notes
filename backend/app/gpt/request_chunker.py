"""多模态请求字节预算分块器：按真实序列化字节预算切分字幕分段与关键帧图片。"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import json
from typing import Any


@dataclass
class ChunkPayload:
    """单个满足请求字节上限的子批次载荷。"""

    segments: list[Any] = field(default_factory=list)
    image_urls: list[str] = field(default_factory=list)


class RequestChunker:
    """利用指数探测 + 二分逼近，在严格字节上限内打包字幕分段并单调分配视觉帧。"""

    def __init__(
        self,
        message_builder: Callable[..., Any],
        max_bytes: int,
        size_estimator: Callable[[Any], int] | None = None,
    ) -> None:
        self.message_builder = message_builder
        self.max_bytes = max_bytes
        self.size_estimator = size_estimator

    def estimate(self, messages: Any) -> int:
        if self.size_estimator is not None:
            return int(self.size_estimator(messages))
        return len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))

    def _payload_bytes(self, segments: list[Any], image_urls: list[str], **kwargs: Any) -> int:
        return self.estimate(self.message_builder(segments, image_urls, **kwargs))

    @staticmethod
    def _segment_text(segment: Any) -> str:
        if isinstance(segment, dict):
            return str(segment.get("text", ""))
        return str(getattr(segment, "text", ""))

    @staticmethod
    def _clone_segment(segment: Any, text: str) -> Any:
        if isinstance(segment, dict):
            return {**segment, "text": text}
        if hasattr(segment, "__dict__"):
            return type(segment)(**{**segment.__dict__, "text": text})
        return type(segment)(segment.start, segment.end, text)

    def _split_oversized_segment(self, segment: Any, **kwargs: Any) -> tuple[Any, Any]:
        raw_text = self._segment_text(segment)
        if not raw_text:
            raise ValueError("empty segment cannot be split")

        low, high = 1, len(raw_text)
        best_cut: int | None = None
        while low <= high:
            mid = (low + high) // 2
            probe = self._clone_segment(segment, raw_text[:mid])
            if self._payload_bytes([probe], [], **kwargs) <= self.max_bytes:
                best_cut = mid
                low = mid + 1
            else:
                high = mid - 1

        if best_cut is None:
            raise ValueError("single segment too large to fit request")
        return (
            self._clone_segment(segment, raw_text[:best_cut]),
            self._clone_segment(segment, raw_text[best_cut:]),
        )

    def _find_fitting_end(self, segments: list[Any], start: int, **kwargs: Any) -> int:
        """从 `start` 起用指数倍增定位上界，再二分查找满足字节上限的最大右开端点。"""
        total = len(segments)
        low, high = start, start + 1
        while self._payload_bytes(segments[start:high], [], **kwargs) <= self.max_bytes:
            low = high
            if high == total:
                return total
            high = min(total, start + 2 * (high - start))

        while low + 1 < high:
            mid = (low + high) // 2
            if self._payload_bytes(segments[start:mid], [], **kwargs) <= self.max_bytes:
                low = mid
            else:
                high = mid
        return low

    def _distribute_images(
        self,
        chunks: list[ChunkPayload],
        image_urls: list[str],
        **kwargs: Any,
    ) -> list[ChunkPayload]:
        if not chunks:
            chunks = [ChunkPayload()]

        base_count = len(chunks)
        img_total = len(image_urls)
        cursor = 0

        for idx, image_url in enumerate(image_urls):
            target_start = max(cursor, (idx * base_count) // img_total)
            placed = False
            for slot in range(target_start, len(chunks)):
                bucket = chunks[slot]
                trial = [*bucket.image_urls, image_url]
                if self._payload_bytes(bucket.segments, trial, **kwargs) <= self.max_bytes:
                    bucket.image_urls = trial
                    cursor = slot
                    placed = True
                    break

            if not placed:
                if self._payload_bytes([], [image_url], **kwargs) > self.max_bytes:
                    raise ValueError("single image payload exceeds max_bytes")
                cursor = len(chunks)
                chunks.append(ChunkPayload(segments=[], image_urls=[image_url]))

        return chunks

    def chunk(
        self,
        segments: Sequence[Any] | None,
        image_urls: Sequence[str] | None,
        *,
        visual_only: bool = False,
        **kwargs: Any,
    ) -> list[ChunkPayload]:
        seg_list = list(segments or [])
        img_list = list(image_urls or [])

        if not seg_list and not img_list:
            if not visual_only:
                return []
            if self._payload_bytes([], [], **kwargs) > self.max_bytes:
                raise ValueError("画面记录超过请求字节上限，请缩短课程片段。")
            return [ChunkPayload()]

        if (
            sum(len(u) for u in img_list) <= self.max_bytes
            and self._payload_bytes(seg_list, img_list, **kwargs) <= self.max_bytes
        ):
            return [ChunkPayload(segments=seg_list, image_urls=img_list)]

        chunks: list[ChunkPayload] = []
        cursor = 0
        while cursor < len(seg_list):
            end = self._find_fitting_end(seg_list, cursor, **kwargs)
            if end == cursor:
                head, tail = self._split_oversized_segment(seg_list[cursor], **kwargs)
                chunks.append(ChunkPayload(segments=[head]))
                seg_list[cursor] = tail
                continue
            chunks.append(ChunkPayload(segments=seg_list[cursor:end]))
            cursor = end

        if not img_list:
            return chunks
        return self._distribute_images(chunks, img_list, **kwargs)

    def group_texts_by_budget(
        self,
        texts: Sequence[str],
        build_messages: Callable[..., Any],
        **kwargs: Any,
    ) -> list[list[str]]:
        """按请求字节上限贪心分组多段待合并的 Markdown 片段。"""
        groups: list[list[str]] = []
        idx = 0
        total = len(texts)

        while idx < total:
            current: list[str] = []
            while idx < total:
                trial = [*current, texts[idx]]
                try:
                    messages = build_messages(trial, [], **kwargs)
                except TypeError:
                    messages = build_messages(trial, **kwargs)

                if self.estimate(messages) <= self.max_bytes:
                    current = trial
                    idx += 1
                    continue
                if not current:
                    raise ValueError("single text block exceeds max_bytes")
                break
            groups.append(current)

        return groups
