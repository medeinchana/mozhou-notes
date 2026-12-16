"""基于 ChromaDB 与本地 ONNX MiniLM 的增量笔记向量索引管理器。"""
from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re
import threading
from typing import Any

from filelock import FileLock
import orjson

from app.utils.logger import get_logger
from app.utils.note_helper import latest_markdown, prose_lines
from app.utils.path_helper import get_data_dir

logger = get_logger(__name__)

NOTE_OUTPUT_DIR = os.getenv("NOTE_OUTPUT_DIR", "note_results")
VECTOR_DB_DIR = os.getenv("VECTOR_DB_DIR", "vector_db")

_client_lock = threading.Lock()
_model_lock = threading.Lock()
_index_pool: ThreadPoolExecutor | None = None

_SAFE_TASK_ID_RE = re.compile(r"[\w-]+")
_COLLECTION_NAME_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{1,60}[a-zA-Z0-9]")
_HEADING_RE = re.compile(r"^(#{2,3})\s+(.+)")
_VISION_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_SOURCE_QUOTA_ROTATION = (
    "markdown",
    "transcript",
    "vision",
    "meta",
    "transcript",
    "markdown",
    "vision",
    "transcript",
)


@contextmanager
def background_indexing() -> Iterator[None]:
    """常驻后端服务期启用单线程后台索引队列，离线 CLI 调用则同步落盘。"""
    global _index_pool
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="mozhou-vec-idx") as pool:
        _index_pool = pool
        try:
            yield
        finally:
            _index_pool = None


def refresh_index(task_id: str) -> None:
    """触发异步或同步向量索引刷新，索引异常不影响笔记保存主流程。"""

    def _job() -> None:
        try:
            VectorStoreManager().index_task(task_id)
        except Exception as exc:
            logger.warning("向量索引后台刷新失败 (task_id=%s): %s", task_id, exc)

    active_pool = _index_pool
    if active_pool is None:
        _job()
    else:
        active_pool.submit(_job)


@lru_cache(maxsize=1)
def _embedding_model() -> Any:
    from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

    return ONNXMiniLM_L6_V2()


def _embed(texts: list[str]) -> Any:
    with _model_lock:
        return _embedding_model()(texts)


def _vision_paths(task_id: str) -> tuple[tuple[str, Path], ...]:
    vision_root = Path(get_data_dir()) / "vision" / task_id
    return (
        ("keyframes", vision_root / "result.json"),
        ("agent-clips", vision_root / "agent-clips" / "result.json"),
    )


def _source_version(task_id: str) -> str | None:
    if not _SAFE_TASK_ID_RE.fullmatch(task_id):
        return None
    tracked = [Path(NOTE_OUTPUT_DIR) / f"{task_id}.json", *(p for _, p in _vision_paths(task_id))]
    stamps = ["v3"]
    for idx, file_path in enumerate(tracked):
        try:
            stat_info = file_path.stat()
            stamps.append(f"{stat_info.st_ino}-{stat_info.st_size}-{stat_info.st_mtime_ns}")
        except FileNotFoundError:
            if idx == 0:
                return None
            stamps.append("-")
    return "/".join(stamps)


@lru_cache(maxsize=2)
def _open_client(folder: str) -> Any:
    import chromadb
    from chromadb.config import Settings

    os.makedirs(folder, exist_ok=True)
    return chromadb.PersistentClient(
        path=folder,
        settings=Settings(anonymized_telemetry=False),
    )


def _chunk_markdown(markdown: str) -> list[dict[str, Any]]:
    """按代码块外的 `##` / `###` 标题切分笔记正文语义块。"""
    if not markdown or not markdown.strip():
        return []
    lines = markdown.splitlines(keepends=True)
    boundaries = [
        0,
        *(
            offset
            for line_idx, offset in prose_lines(lines)
            if offset and re.match(r"^#{2,3}\s", lines[line_idx])
        ),
        len(markdown),
    ]
    chunks: list[dict[str, Any]] = []
    for start, end in zip(boundaries, boundaries[1:]):
        section = markdown[start:end].strip()
        if not section:
            continue
        match = _HEADING_RE.match(section)
        title = match.group(2).strip() if match else "intro"
        chunks.append(
            {
                "text": section,
                "metadata": {"source_type": "markdown", "section_title": title},
            }
        )
    return chunks


def _chunk_transcript(
    segments: list[dict[str, Any]],
    window_size: int = 15,
    overlap: int = 3,
    *,
    full_text: str = "",
) -> list[dict[str, Any]]:
    """按带重叠滑动窗口组织时间轴转写块；无时间轴文本不伪造起止秒数。"""
    if not segments:
        plain = (full_text or "").strip()
        return [
            {"text": plain[pos : pos + 300], "metadata": {"source_type": "transcript"}}
            for pos in range(0, len(plain), 260)
            if pos == 0 or len(plain) - pos > 40
        ]

    chunks: list[dict[str, Any]] = []
    step = max(1, window_size - overlap)
    for start_idx in range(0, len(segments), step):
        window = segments[start_idx : start_idx + window_size]
        if not window:
            break
        formatted = "\n".join(
            f"[{seg.get('start', 0):.0f}s] {seg.get('text', '')}"
            for seg in window
        )
        chunks.append(
            {
                "text": formatted,
                "metadata": {
                    "source_type": "transcript",
                    "start_time": window[0].get("start", 0),
                    "end_time": window[-1].get("end", 0),
                },
            }
        )
    return chunks


def _build_meta_chunk(audio_meta: dict[str, Any]) -> list[dict[str, Any]]:
    """提取视频标题、作者、简介、标签与时长组成元信息检索块。"""
    if not audio_meta:
        return []

    raw = audio_meta.get("raw_info") or {}
    lines: list[str] = []

    title = audio_meta.get("title") or raw.get("title", "")
    if title:
        lines.append(f"视频标题：{title}")
    if uploader := raw.get("uploader", ""):
        lines.append(f"视频作者/UP主：{uploader}")
    if desc := raw.get("description", ""):
        lines.append(f"视频简介：{str(desc)[:500]}")

    tags = raw.get("tags")
    if isinstance(tags, list) and tags:
        lines.append(f"标签：{', '.join(str(t) for t in tags[:20])}")

    if duration := audio_meta.get("duration", 0):
        mins, secs = divmod(int(duration), 60)
        lines.append(f"视频时长：{mins}分{secs}秒")
    if platform := audio_meta.get("platform", ""):
        lines.append(f"平台：{platform}")
    if webpage_url := raw.get("webpage_url", ""):
        lines.append(f"链接：{webpage_url}")

    if not lines:
        return []
    return [{"text": "\n".join(lines), "metadata": {"source_type": "meta"}}]


def _parse_vision_time_range(heading: str) -> tuple[float, float]:
    tokens = _VISION_TIME_RE.findall(heading or "")
    if not tokens:
        return 0.0, 0.0

    def _seconds(parts: tuple[str, str, str]) -> float:
        first, second, third = parts
        if third:
            return float(int(first) * 3600 + int(second) * 60 + int(third))
        return float(int(first) * 60 + int(second))

    start_sec = _seconds(tokens[0])
    end_sec = _seconds(tokens[1]) if len(tokens) >= 2 else start_sec
    return start_sec, max(start_sec, end_sec)


def _chunk_vision(task_id: str) -> list[dict[str, Any]]:
    """提取已完成的画面识别结果并切分为 `source_type='vision'` 语义块。"""
    if not task_id or not _SAFE_TASK_ID_RE.fullmatch(task_id):
        return []

    all_chunks: list[dict[str, Any]] = []
    for mode, result_path in _vision_paths(task_id):
        if not result_path.is_file():
            continue
        try:
            payload = orjson.loads(result_path.read_bytes())
        except Exception as exc:
            logger.warning("读取画面识别缓存失败，跳过 (%s): %s", result_path, exc)
            continue

        if not isinstance(payload, dict) or payload.get("status") != "done":
            continue
        markdown = str(payload.get("markdown") or "").strip()
        if not markdown:
            continue

        mode_chunks: list[dict[str, Any]] = []
        for raw_section in re.split(r"(?=^###\s)", markdown, flags=re.MULTILINE):
            block = raw_section.strip()
            if not block.startswith("### "):
                continue
            heading_match = re.match(r"^###\s+(.+)", block)
            heading = heading_match.group(1).strip() if heading_match else ""
            cleaned = re.sub(r"\n{3,}", "\n\n", _MD_IMAGE_RE.sub("", block)).strip()
            if len(cleaned) < 15:
                continue
            start_sec, end_sec = _parse_vision_time_range(heading)
            label = f"画面识别 {heading}".strip()
            mode_chunks.append(
                {
                    "text": f"[{label}]\n{cleaned}",
                    "metadata": {
                        "source_type": "vision",
                        "section_title": label,
                        "vision_mode": mode,
                        "start_time": start_sec,
                        "end_time": end_sec,
                    },
                }
            )

        if not mode_chunks:
            cleaned = re.sub(r"\n{3,}", "\n\n", _MD_IMAGE_RE.sub("", markdown)).strip()
            if len(cleaned) >= 15:
                mode_chunks.append(
                    {
                        "text": f"[画面识别]\n{cleaned}",
                        "metadata": {
                            "source_type": "vision",
                            "section_title": "画面识别",
                            "vision_mode": mode,
                            "start_time": 0.0,
                            "end_time": 0.0,
                        },
                    }
                )
        all_chunks.extend(mode_chunks)
    return all_chunks


class VectorStoreManager:
    """管理单篇笔记在 ChromaDB 中的增量向量构建、状态核验与多源均衡检索。"""

    def __init__(self) -> None:
        with _client_lock:
            self._client = _open_client(os.path.abspath(VECTOR_DB_DIR))

    @staticmethod
    def _collection_name(task_id: str) -> str:
        if _COLLECTION_NAME_RE.fullmatch(task_id):
            return task_id
        digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:32]
        return f"note-{digest}"

    def index_task(self, task_id: str) -> None:
        """按内容哈希仅编码新增/变更块，全部写入成功后再原子更新集合版本元数据。"""
        collection_name = self._collection_name(task_id)
        lock_file = Path(VECTOR_DB_DIR) / ".locks" / f"{collection_name}.lock"
        with FileLock(lock_file):
            version = _source_version(task_id)
            if version is None:
                return

            collection = self._client.get_or_create_collection(
                name=collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            if (collection.metadata or {}).get("version") == version:
                return

            note = orjson.loads((Path(NOTE_OUTPUT_DIR) / f"{task_id}.json").read_bytes())
            transcript = note.get("transcript") or {}
            chunks = (
                _build_meta_chunk(note.get("audio_meta") or {})
                + _chunk_markdown(latest_markdown(note.get("markdown")))
                + _chunk_transcript(
                    transcript.get("segments") or [],
                    full_text=transcript.get("full_text") or "",
                )
                + _chunk_vision(task_id)
            )
            if not chunks:
                logger.warning("笔记无可索引文本，跳过索引: %s", task_id)
                return

            chunk_map = {
                hashlib.sha256(orjson.dumps(chunk)).hexdigest(): chunk
                for chunk in chunks
            }
            existing_ids = set(collection.get(include=[])["ids"])
            missing_ids = [cid for cid in chunk_map if cid not in existing_ids]

            for offset in range(0, len(missing_ids), 32):
                batch_ids = missing_ids[offset : offset + 32]
                docs = [chunk_map[cid]["text"] for cid in batch_ids]
                collection.upsert(
                    ids=batch_ids,
                    documents=docs,
                    embeddings=_embed(docs),
                    metadatas=[chunk_map[cid]["metadata"] for cid in batch_ids],
                )

            if _source_version(task_id) != version:
                return

            stale_ids = list(existing_ids.difference(chunk_map))
            for offset in range(0, len(stale_ids), 500):
                collection.delete(ids=stale_ids[offset : offset + 500])

            meta_summary: dict[str, Any] = {"version": version}
            for item in chunk_map.values():
                stype = item["metadata"]["source_type"]
                meta_summary[stype] = int(meta_summary.get(stype, 0)) + 1
            collection.modify(metadata=meta_summary)
            logger.info(
                "向量索引就绪: task_id=%s, total=%d, embedded=%d",
                task_id,
                len(chunk_map),
                len(missing_ids),
            )

    @staticmethod
    def _parse_results(results: dict[str, Any]) -> list[dict[str, Any]]:
        docs = (results or {}).get("documents") or []
        if not docs or not docs[0]:
            return []
        metas = results.get("metadatas") or [[]]
        dists = results.get("distances") or [[]]
        return [
            {
                "text": docs[0][idx],
                "metadata": metas[0][idx] if metas and metas[0] else {},
                "distance": dists[0][idx] if dists and dists[0] else None,
            }
            for idx in range(len(docs[0]))
        ]

    def query(self, task_id: str, query_text: str, n_results: int = 8) -> list[dict[str, Any]]:
        """单次编码查询向量，按笔记、转写、画面与元信息配额均衡召回。"""
        version = _source_version(task_id)
        if not version or n_results <= 0 or not query_text.strip():
            return []
        try:
            collection = self._client.get_collection(self._collection_name(task_id))
            counts = collection.metadata or {}
            if counts.get("version") != version:
                return []

            query_vec = _embed([query_text])
            if n_results < 4:
                raw = collection.query(query_embeddings=query_vec, n_results=n_results)
                return self._parse_results(raw)

            quotas: dict[str, int] = {}
            for source_type in _SOURCE_QUOTA_ROTATION:
                if quotas.get(source_type, 0) < int(counts.get(source_type, 0)):
                    quotas[source_type] = quotas.get(source_type, 0) + 1
                if sum(quotas.values()) >= n_results:
                    break

            merged: list[dict[str, Any]] = []
            for source_type, limit in quotas.items():
                raw = collection.query(
                    query_embeddings=query_vec,
                    n_results=limit,
                    where={"source_type": source_type},
                )
                merged.extend(self._parse_results(raw))
            return merged
        except Exception as exc:
            logger.warning("向量检索降级跳过 (task_id=%s): %s", task_id, exc)
            return []

    def delete_index(self, task_id: str) -> None:
        collection_name = self._collection_name(task_id)
        lock_file = Path(VECTOR_DB_DIR) / ".locks" / f"{collection_name}.lock"
        with FileLock(lock_file):
            try:
                self._client.delete_collection(collection_name)
            except Exception as exc:
                logger.debug("无需删除向量索引 (task_id=%s): %s", task_id, exc)

    def is_indexed(self, task_id: str) -> bool:
        """非阻塞检查当前笔记与视觉识别版本是否已完成向量索引（不触发模型加载）。"""
        version = _source_version(task_id)
        if not version:
            return False
        try:
            collection = self._client.get_collection(self._collection_name(task_id))
            return (collection.metadata or {}).get("version") == version
        except Exception:
            return False
