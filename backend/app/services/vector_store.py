import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
import re

import orjson
from filelock import FileLock

from app.utils.logger import get_logger
from app.utils.note_helper import latest_markdown, prose_lines
from app.utils.path_helper import get_data_dir

logger = get_logger(__name__)

NOTE_OUTPUT_DIR = os.getenv("NOTE_OUTPUT_DIR", "note_results")
VECTOR_DB_DIR = os.getenv("VECTOR_DB_DIR", "vector_db")
_client_lock = threading.Lock()
_model_lock = threading.Lock()
_index_pool: ThreadPoolExecutor | None = None


@contextmanager
def background_indexing():
    """仅常驻服务使用独立的索引线程。离线命令返回前要写完索引。"""
    global _index_pool
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="note-index") as pool:
        _index_pool = pool
        try:
            yield
        finally:
            _index_pool = None


def refresh_index(task_id: str) -> None:
    def run():
        try:
            VectorStoreManager().index_task(task_id)
        except Exception as exc:
            logger.warning("笔记已保存，问答索引更新失败 (task_id=%s): %s", task_id, exc)

    pool = _index_pool
    if pool is None:
        run()
    else:
        pool.submit(run)


@lru_cache(maxsize=1)
def _embedding_model():
    # 与 Chroma 默认向量空间一致，复用本地 ONNX 会话，避免为每个来源重新加载权重。
    from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2
    return ONNXMiniLM_L6_V2()


def _embed(texts: list[str]):
    with _model_lock:
        return _embedding_model()(texts)


def _vision_paths(task_id: str):
    base = Path(get_data_dir()) / "vision" / task_id
    return (("keyframes", base / "result.json"), ("agent-clips", base / "agent-clips" / "result.json"))


def _source_version(task_id: str) -> str | None:
    if not re.fullmatch(r"[\w-]+", task_id):
        return None
    paths = [Path(NOTE_OUTPUT_DIR) / f"{task_id}.json", *(path for _, path in _vision_paths(task_id))]
    parts = ["v3"]
    for index, path in enumerate(paths):
        try:
            info = path.stat()
            parts.append(f"{info.st_ino}-{info.st_size}-{info.st_mtime_ns}")
        except FileNotFoundError:
            if index == 0:
                return None
            parts.append("-")
    return "/".join(parts)


@lru_cache(maxsize=2)
def _open_client(folder: str):
    # 仅在第一次问答或索引时加载 Chroma，避免每次打开笔记都初始化客户端。
    import chromadb
    from chromadb.config import Settings

    os.makedirs(folder, exist_ok=True)
    return chromadb.PersistentClient(path=folder, settings=Settings(anonymized_telemetry=False))


def _chunk_markdown(markdown: str) -> list[dict]:
    """按 H2/H3 标题拆分 markdown 为语义块。"""
    lines = markdown.splitlines(keepends=True)
    starts = [0] + [offset for i, offset in prose_lines(lines) if offset and re.match(r"^#{2,3}\s", lines[i])]
    starts.append(len(markdown))
    chunks = []
    for left, right in zip(starts, starts[1:]):
        section = markdown[left:right].strip()
        if not section:
            continue
        heading_match = re.match(r'^(#{2,3})\s+(.+)', section)
        title = heading_match.group(2).strip() if heading_match else "intro"
        chunks.append({
            "text": section,
            "metadata": {"source_type": "markdown", "section_title": title},
        })
    return chunks


def _chunk_transcript(segments: list[dict], window_size: int = 15, overlap: int = 3, *, full_text: str = "") -> list[dict]:
    """将转录 segments 按滑动窗口分组。"""
    if not segments:
        # 无时间轴的课堂转写仍可检索，不生成虚假的时间定位。
        text = (full_text or "").strip()
        return [
            {"text": text[i:i + 300], "metadata": {"source_type": "transcript"}}
            for i in range(0, len(text), 260) if i == 0 or len(text) - i > 40
        ]
    chunks = []
    step = max(window_size - overlap, 1)
    for i in range(0, len(segments), step):
        window = segments[i:i + window_size]
        if not window:
            break
        text = "\n".join(
            f"[{seg.get('start', 0):.0f}s] {seg.get('text', '')}" for seg in window
        )
        chunks.append({
            "text": text,
            "metadata": {
                "source_type": "transcript",
                "start_time": window[0].get("start", 0),
                "end_time": window[-1].get("end", 0),
            },
        })
    return chunks


def _build_meta_chunk(audio_meta: dict) -> list[dict]:
    """将视频元信息（标题、作者、描述、标签等）构建为可检索的 chunk。"""
    if not audio_meta:
        return []

    raw = audio_meta.get("raw_info", {}) or {}
    parts = []

    title = audio_meta.get("title") or raw.get("title", "")
    if title:
        parts.append(f"视频标题：{title}")

    uploader = raw.get("uploader", "")
    if uploader:
        parts.append(f"视频作者/UP主：{uploader}")

    desc = raw.get("description", "")
    if desc:
        parts.append(f"视频简介：{desc[:500]}")

    tags = raw.get("tags", [])
    if tags and isinstance(tags, list):
        parts.append(f"标签：{', '.join(str(t) for t in tags[:20])}")

    duration = audio_meta.get("duration", 0)
    if duration:
        m, s = divmod(int(duration), 60)
        parts.append(f"视频时长：{m}分{s}秒")

    platform = audio_meta.get("platform", "")
    if platform:
        parts.append(f"平台：{platform}")

    url = raw.get("webpage_url", "")
    if url:
        parts.append(f"链接：{url}")

    if not parts:
        return []

    return [{
        "text": "\n".join(parts),
        "metadata": {"source_type": "meta"},
    }]


_VISION_TIME_TOKEN_RE = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")


def _parse_vision_time_range(heading: str) -> tuple[float, float]:
    matches = _VISION_TIME_TOKEN_RE.findall(heading or "")
    if not matches:
        return 0.0, 0.0

    def _to_sec(parts: tuple[str, str, str]) -> float:
        a, b, c = parts
        if c:
            return float(int(a) * 3600 + int(b) * 60 + int(c))
        return float(int(a) * 60 + int(b))

    start = _to_sec(matches[0])
    end = _to_sec(matches[1]) if len(matches) >= 2 else start
    return start, max(start, end)


def _chunk_vision(task_id: str) -> list[dict]:
    """读取已完成画面识别结果（keyframes / agent-clips），切分为 source_type='vision' 向量块。"""
    if not task_id or any(
        c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
        for c in task_id
    ):
        return []

    chunks: list[dict] = []
    for mode, result_path in _vision_paths(task_id):
        if not result_path.is_file():
            continue
        try:
            payload = orjson.loads(result_path.read_bytes())
        except Exception as exc:
            logger.warning(f"读取画面识别结果失败，跳过索引 ({result_path}): {exc}")
            continue
        if not isinstance(payload, dict) or payload.get("status") != "done":
            continue
        markdown = str(payload.get("markdown") or "").strip()
        if not markdown:
            continue

        sections = re.split(r"(?=^###\s)", markdown, flags=re.MULTILINE)
        mode_chunks: list[dict] = []
        for section in sections:
            raw = section.strip()
            if not raw or not raw.startswith("### "):
                continue
            heading_match = re.match(r"^###\s+(.+)", raw)
            heading = heading_match.group(1).strip() if heading_match else ""
            cleaned = _MD_IMAGE_RE.sub("", raw)
            cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
            if len(cleaned) < 15:
                continue
            start_time, end_time = _parse_vision_time_range(heading)
            mode_chunks.append({
                "text": f"[画面识别 {heading}]\n{cleaned}" if heading else f"[画面识别]\n{cleaned}",
                "metadata": {
                    "source_type": "vision",
                    "section_title": f"画面识别 {heading}".strip(),
                    "vision_mode": mode,
                    "start_time": start_time,
                    "end_time": end_time,
                },
            })

        # 若无 ### 分段标题，则回退索引清洗后的整段视觉正文
        if not mode_chunks:
            cleaned = _MD_IMAGE_RE.sub("", markdown)
            cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
            if len(cleaned) >= 15:
                mode_chunks.append({
                    "text": f"[画面识别]\n{cleaned}",
                    "metadata": {
                        "source_type": "vision",
                        "section_title": "画面识别",
                        "vision_mode": mode,
                        "start_time": 0.0,
                        "end_time": 0.0,
                    },
                })
        chunks.extend(mode_chunks)
    return chunks


class VectorStoreManager:
    """基于 ChromaDB 的笔记向量存储管理器。"""

    def __init__(self):
        with _client_lock:
            self._client = _open_client(os.path.abspath(VECTOR_DB_DIR))

    def _collection_name(self, task_id: str) -> str:
        if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{1,60}[a-zA-Z0-9]", task_id):
            return task_id
        return "note-" + hashlib.sha256(task_id.encode()).hexdigest()[:32]

    def index_task(self, task_id: str) -> None:
        """只计算新增或变动的内容，全部写入后才发布版本并移除旧片段。"""
        name = self._collection_name(task_id)
        with FileLock(Path(VECTOR_DB_DIR) / ".locks" / f"{name}.lock"):
            version = _source_version(task_id)
            if version is None:
                return
            collection = self._client.get_or_create_collection(name=name, metadata={"hnsw:space": "cosine"})
            if (collection.metadata or {}).get("version") == version:
                return
            note = orjson.loads((Path(NOTE_OUTPUT_DIR) / f"{task_id}.json").read_bytes())
            transcript = note.get("transcript") or {}
            chunks = (
                _build_meta_chunk(note.get("audio_meta") or {})
                + _chunk_markdown(latest_markdown(note.get("markdown")))
                + _chunk_transcript(transcript.get("segments") or [], full_text=transcript.get("full_text") or "")
                + _chunk_vision(task_id)
            )
            if not chunks:
                logger.warning("笔记内容为空，跳过索引: %s", task_id)
                return

            # 内容和来源元数据一起构成 ID。重写笔记时，原有的转录和画面仍然可以复用。
            by_id = {hashlib.sha256(orjson.dumps(chunk)).hexdigest(): chunk for chunk in chunks}
            existing = set(collection.get(include=[])["ids"])
            missing = [key for key in by_id if key not in existing]
            for start in range(0, len(missing), 32):
                ids = missing[start:start + 32]
                documents = [by_id[key]["text"] for key in ids]
                collection.upsert(
                    ids=ids, documents=documents, embeddings=_embed(documents),
                    metadatas=[by_id[key]["metadata"] for key in ids],
                )
            if _source_version(task_id) != version:
                return  # 正文或画面在计算期间有更新，不能发布过期版本
            obsolete = list(existing.difference(by_id))
            for start in range(0, len(obsolete), 500):
                collection.delete(ids=obsolete[start:start + 500])
            metadata = {"version": version}
            for chunk in by_id.values():
                source = chunk["metadata"]["source_type"]
                metadata[source] = metadata.get(source, 0) + 1
            collection.modify(metadata=metadata)
            logger.info("向量索引完成: task_id=%s, chunks=%s, changed=%s", task_id, len(by_id), len(missing))

    def _parse_results(self, results: dict) -> list[dict]:
        """将 ChromaDB query 结果转换为 chunk 列表。"""
        chunks = []
        if not results or not results.get("documents") or not results["documents"][0]:
            return chunks
        for i in range(len(results["documents"][0])):
            chunks.append({
                "text": results["documents"][0][i],
                "metadata": results["metadatas"][0][i] if results["metadatas"] else {},
                "distance": results["distances"][0][i] if results["distances"] else None,
            })
        return chunks

    def query(self, task_id: str, query_text: str, n_results: int = 8) -> list[dict]:
        """问题只编码一次。优先覆盖各来源，再补充命中的笔记、口述与画面。"""
        version = _source_version(task_id)
        if not version or n_results <= 0 or not query_text.strip():
            return []
        try:
            collection = self._client.get_collection(self._collection_name(task_id))
            counts = collection.metadata or {}
            if counts.get("version") != version:
                return []
            vector = _embed([query_text])
            if n_results < 4:
                return self._parse_results(collection.query(query_embeddings=vector, n_results=n_results))
            quotas = {}
            for source in ("markdown", "transcript", "vision", "meta", "transcript", "markdown", "vision", "transcript"):
                if quotas.get(source, 0) < counts.get(source, 0):
                    quotas[source] = quotas.get(source, 0) + 1
                if sum(quotas.values()) >= n_results:
                    break
            results = []
            for source, limit in quotas.items():
                matches = collection.query(query_embeddings=vector, n_results=limit, where={"source_type": source})
                results.extend(self._parse_results(matches))
            return results
        except Exception as exc:
            logger.warning("向量检索不可用 (task_id=%s): %s", task_id, exc)
            return []

    def delete_index(self, task_id: str) -> None:
        name = self._collection_name(task_id)
        with FileLock(Path(VECTOR_DB_DIR) / ".locks" / f"{name}.lock"):
            try:
                self._client.delete_collection(name)
            except Exception as exc:
                logger.debug("未删除向量索引 (task_id=%s): %s", task_id, exc)

    def is_indexed(self, task_id: str) -> bool:
        """笔记和画面两个来源都必须仍是已发布版本。"""
        version = _source_version(task_id)
        if not version:
            return False
        try:
            collection = self._client.get_collection(self._collection_name(task_id))
            return (collection.metadata or {}).get("version") == version
        except Exception:
            return False
