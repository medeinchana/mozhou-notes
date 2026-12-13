from dataclasses import dataclass
from typing import Callable, List, Optional


@dataclass
class ChunkPayload:
    segments: list
    image_urls: list


class RequestChunker:
    def __init__(self, message_builder: Callable, max_bytes: int, size_estimator: Optional[Callable] = None):
        self.message_builder = message_builder
        self.max_bytes = max_bytes
        self.size_estimator = size_estimator

    def estimate(self, messages) -> int:
        if self.size_estimator:
            return self.size_estimator(messages)
        import json
        return len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))

    def _messages_size(self, segments, image_urls, **kwargs) -> int:
        messages = self.message_builder(segments, image_urls, **kwargs)
        return self.estimate(messages)

    def _get_text(self, segment) -> str:
        if isinstance(segment, dict):
            return segment.get("text", "")
        return getattr(segment, "text", "")

    def _make_segment(self, segment, text: str):
        if isinstance(segment, dict):
            new_seg = dict(segment)
            new_seg["text"] = text
            return new_seg
        if hasattr(segment, "__dict__"):
            data = dict(segment.__dict__)
            data["text"] = text
            return type(segment)(**data)
        return type(segment)(segment.start, segment.end, text)

    def _split_segment_to_fit(self, segment, **kwargs):
        text = self._get_text(segment)
        if not text:
            raise ValueError("empty segment cannot be split")
        lo, hi = 1, len(text)
        best = None
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = self._make_segment(segment, text[:mid])
            size = self._messages_size([candidate], [], **kwargs)
            if size <= self.max_bytes:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        if best is None:
            raise ValueError("single segment too large to fit request")
        head = self._make_segment(segment, text[:best])
        tail = self._make_segment(segment, text[best:])
        return head, tail

    def chunk(self, segments: list, image_urls: list, *, visual_only: bool = False, **kwargs) -> List[ChunkPayload]:
        segments = list(segments or [])
        image_urls = list(image_urls or [])
        if not segments and not image_urls:
            if visual_only:
                if self._messages_size([], [], **kwargs) > self.max_bytes:
                    raise ValueError("画面记录超过请求字节上限，请缩短课程片段。")
                return [ChunkPayload(segments=[], image_urls=[])]
            return []

        chunks: List[ChunkPayload] = []
        seg_idx = 0

        # 整篇可发送时仅序列化一次。明显超限的 Base64 图片集合也不必先拼成大请求。
        if sum(map(len, image_urls)) <= self.max_bytes and self._messages_size(segments, image_urls, **kwargs) <= self.max_bytes:
            return [ChunkPayload(segments=segments, image_urls=image_urls)]

        while seg_idx < len(segments):
            # 超限时先倍增探测，再二分找到当前能容纳的最长前缀。按真实请求字节数判断。
            lo, hi = seg_idx, seg_idx + 1
            while self._messages_size(segments[seg_idx:hi], [], **kwargs) <= self.max_bytes:
                lo = hi
                if hi == len(segments):
                    break
                hi = min(len(segments), seg_idx + 2 * (hi - seg_idx))
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                if self._messages_size(segments[seg_idx:mid], [], **kwargs) <= self.max_bytes:
                    lo = mid
                else:
                    hi = mid
            if lo == seg_idx:
                head, tail = self._split_segment_to_fit(segments[seg_idx], **kwargs)
                chunks.append(ChunkPayload(segments=[head], image_urls=[]))
                segments[seg_idx] = tail
                continue
            chunks.append(ChunkPayload(segments=segments[seg_idx:lo], image_urls=[]))
            seg_idx = lo

        if not image_urls:
            return chunks

        if not chunks:
            chunks = [ChunkPayload(segments=[], image_urls=[])]

        chunk_count = len(chunks)
        total_images = len(image_urls)
        last_chunk = 0
        for idx, image in enumerate(image_urls):
            # 大图只能放入后续分块时，后面的帧不能回填早先的空隙，防止操作顺序颠倒。
            preferred_idx = max(last_chunk, (idx * chunk_count) // total_images)
            for chunk_idx in range(preferred_idx, len(chunks)):
                chunk = chunks[chunk_idx]
                candidate_images = chunk.image_urls + [image]
                if self._messages_size(chunk.segments, candidate_images, **kwargs) <= self.max_bytes:
                    chunk.image_urls = candidate_images
                    last_chunk = chunk_idx
                    break
            else:
                if self._messages_size([], [image], **kwargs) > self.max_bytes:
                    raise ValueError("single image payload exceeds max_bytes")
                last_chunk = len(chunks)
                chunks.append(ChunkPayload(segments=[], image_urls=[image]))

        return chunks

    def group_texts_by_budget(self, texts: List[str], build_messages: Callable, **kwargs) -> List[List[str]]:
        groups: List[List[str]] = []
        idx = 0
        while idx < len(texts):
            group: List[str] = []
            while idx < len(texts):
                candidate = group + [texts[idx]]
                try:
                    messages = build_messages(candidate, [], **kwargs)
                except TypeError:
                    messages = build_messages(candidate, **kwargs)
                size = self.estimate(messages)
                if size <= self.max_bytes:
                    group = candidate
                    idx += 1
                    continue
                if not group:
                    raise ValueError("single text block exceeds max_bytes")
                break
            groups.append(group)
        return groups
