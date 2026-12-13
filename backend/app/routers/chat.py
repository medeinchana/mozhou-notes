import threading

from fastapi import APIRouter, BackgroundTasks
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.services.chat_service import chat as chat_service, stream_chat
from app.services.vector_store import VectorStoreManager
from app.utils.logger import get_logger
from app.utils.response import ResponseWrapper as R

logger = get_logger(__name__)

router = APIRouter()

# 完成状态以文件版本和持久化索引为准，不能在内存中永久标记成功。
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
    history: list[ChatMessage] = []
    provider_id: str
    model_name: str


def _do_index(task_id: str):
    """后台执行索引任务。"""
    try:
        store = VectorStoreManager()
        store.index_task(task_id)
        ready = store.is_indexed(task_id)
    except Exception as e:
        ready = False
        logger.error(f"索引失败: {task_id}, {e}")
    with _index_lock:
        if ready:
            _index_status.pop(task_id, None)
        else:
            _index_status[task_id] = "failed"


@router.post("/chat/index")
def index_task(data: IndexRequest, background_tasks: BackgroundTasks):
    """触发后台索引，立即返回。"""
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
    """返回索引状态：idle / indexing / indexed / failed。"""
    try:
        with _index_lock:
            status = _index_status.get(task_id, "idle")
        if status == "indexing":
            return R.success(data={"status": status, "indexed": False})
        indexed = VectorStoreManager().is_indexed(task_id)
        if indexed:
            with _index_lock:
                if _index_status.get(task_id) == "failed":
                    _index_status.pop(task_id, None)
        return R.success(data={"status": "indexed" if indexed else status, "indexed": indexed})
    except Exception as e:
        logger.error(f"查询索引状态失败: {e}")
        return R.success(data={"status": "idle", "indexed": False})


@router.post("/chat/ask/stream")
def ask_question_stream(data: AskRequest):
    """基于笔记内容的 RAG 问答，SSE 流式返回。"""
    history = [{"role": m.role, "content": m.content} for m in data.history]
    return StreamingResponse(
        stream_chat(
            task_id=data.task_id,
            question=data.question,
            history=history,
            provider_id=data.provider_id,
            model_name=data.model_name,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat/ask")
def ask_question(data: AskRequest):
    """基于笔记内容的 RAG 问答。"""
    try:
        history = [{"role": m.role, "content": m.content} for m in data.history]
        result = chat_service(
            task_id=data.task_id,
            question=data.question,
            history=history,
            provider_id=data.provider_id,
            model_name=data.model_name,
        )
        return R.success(data=result)
    except ValueError as e:
        return R.error(msg=str(e))
    except Exception as e:
        logger.error(f"Chat 问答失败: {e}", exc_info=True)
        return R.error(msg=f"问答失败: {str(e)}")
