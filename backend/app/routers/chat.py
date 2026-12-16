"""笔记智能问答与异步向量索引路由。"""
from __future__ import annotations

import threading

from fastapi import APIRouter, BackgroundTasks
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.services.chat_service import chat as chat_service, stream_chat
from app.services.vector_store import VectorStoreManager
from app.utils.logger import get_logger
from app.utils.response import ResponseWrapper as R

logger = get_logger(__name__)
router = APIRouter()

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}

_index_status: dict[str, str] = {}
_index_lock = threading.Lock()


class IndexRequest(BaseModel):
    task_id: str


class ChatMessage(BaseModel):
    role: str
    content: str


class AskRequest(BaseModel):
    task_id: str
    question: str
    history: list[ChatMessage] = Field(default_factory=list)
    provider_id: str
    model_name: str


def _do_index(task_id: str) -> None:
    """后台构建单篇笔记向量索引，完成态以磁盘与 Chroma 集合版本为准。"""
    try:
        store = VectorStoreManager()
        store.index_task(task_id)
        ready = store.is_indexed(task_id)
    except Exception as exc:
        ready = False
        logger.error("后台构建向量索引失败 (task_id=%s): %s", task_id, exc)

    with _index_lock:
        if ready:
            _index_status.pop(task_id, None)
        else:
            _index_status[task_id] = "failed"


@router.post("/chat/index")
def index_task(data: IndexRequest, background_tasks: BackgroundTasks):
    """非阻塞触发笔记向量索引（常规问答无需等待此任务完成即可直连作答）。"""
    with _index_lock:
        if _index_status.get(data.task_id) == "indexing":
            return R.success(msg="正在索引中")
        _index_status[data.task_id] = "indexing"

    try:
        if VectorStoreManager().is_indexed(data.task_id):
            with _index_lock:
                _index_status.pop(data.task_id, None)
            return R.success(msg="已完成索引")
    except Exception:
        with _index_lock:
            _index_status[data.task_id] = "failed"
        return R.error(msg="问答索引暂时不可用，请稍后重试。")

    background_tasks.add_task(_do_index, data.task_id)
    return R.success(msg="开始索引")


@router.get("/chat/status")
def chat_status(task_id: str):
    """查询笔记向量索引状态：`idle` / `indexing` / `indexed` / `failed`。"""
    try:
        with _index_lock:
            current = _index_status.get(task_id, "idle")
        if current == "indexing":
            return R.success(data={"status": "indexing", "indexed": False})

        indexed = VectorStoreManager().is_indexed(task_id)
        if indexed:
            with _index_lock:
                if _index_status.get(task_id) == "failed":
                    _index_status.pop(task_id, None)
        return R.success(
            data={
                "status": "indexed" if indexed else current,
                "indexed": indexed,
            }
        )
    except Exception as exc:
        logger.error("查询索引状态失败 (task_id=%s): %s", task_id, exc)
        return R.success(data={"status": "idle", "indexed": False})


@router.post("/chat/ask/stream")
@router.post("/chat/stream", include_in_schema=False)
def ask_question_stream(data: AskRequest):
    """基于笔记正文的 SSE 流式问答。"""
    history = [{"role": msg.role, "content": msg.content} for msg in data.history]
    return StreamingResponse(
        stream_chat(
            task_id=data.task_id,
            question=data.question,
            history=history,
            provider_id=data.provider_id,
            model_name=data.model_name,
        ),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/chat/ask")
def ask_question(data: AskRequest):
    """基于笔记正文的同步问答。"""
    try:
        history = [{"role": msg.role, "content": msg.content} for msg in data.history]
        result = chat_service(
            task_id=data.task_id,
            question=data.question,
            history=history,
            provider_id=data.provider_id,
            model_name=data.model_name,
        )
        return R.success(data=result)
    except ValueError as exc:
        return R.error(msg=str(exc))
    except Exception as exc:
        logger.error("笔记问答失败: %s", exc, exc_info=True)
        return R.error(msg=f"问答失败: {exc}")
