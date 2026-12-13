import json
import logging
import os
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Callable, TypeVar

from filelock import FileLock, Timeout

T = TypeVar('T')


class NoSpeechError(ValueError):
    pass


def worker_guard(root: Path, pid: int | None = None):
    """服务或离线 CLI 持有进程锁。退出后系统会释放锁，残留文件不代表进程存活。"""
    return FileLock(root / ".workers" / f"{pid or os.getpid()}.lock", timeout=0, thread_local=False)


def recover_transcriptions() -> None:
    """重启后恢复未发布结果或标记中断，不自动重新提交媒体或调用模型。"""
    from app.db import library_dao
    from app.enmus.task_status_enums import TaskStatus
    from app.services.task_status import update_status

    root = library_dao.NOTE_OUTPUT_DIR
    active = tuple(s.value for s in TaskStatus if s not in (TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.PREPARED))
    tasks, total = library_dao.list_notes(status=active, page_size=200)
    # 先收集所有页，避免修改状态导致分页偏移。
    for offset in range(200, total, 200):
        page, _ = library_dao.list_notes(status=active, page=offset // 200 + 1, page_size=200)
        tasks.extend(page)
    for row in tasks:
        task_id = row["id"]
        try:
            with ExitStack() as locks:
                path = root / f"{task_id}.status.json"
                try:
                    state = json.loads(path.read_bytes())
                except (FileNotFoundError, ValueError):
                    state = {}
                if not isinstance(state, dict):
                    state = {}
                status = state.get("status") or row.get("status")
                if status not in active:
                    continue
                pid = state.get("worker_pid")
                if isinstance(pid, int) and pid > 0:
                    locks.enter_context(worker_guard(root, pid))
                if status == TaskStatus.TRANSCRIBING:
                    locks.enter_context(FileLock(root / f"{task_id}.asr.lock", timeout=0))
                if status == TaskStatus.SAVING:
                    result = root / f"{task_id}.json"
                    if result.is_file() and path.is_file() and result.stat().st_mtime_ns >= path.stat().st_mtime_ns:
                        content = library_dao.read_result(task_id)
                        if content.get("markdown"):
                            meta = content.get("audio_meta") or {}
                            library_dao.upsert_note(task_id, {**meta, "status": TaskStatus.SUCCESS.value})
                            update_status(task_id, TaskStatus.SUCCESS, "已恢复保存完成的笔记。", root)
                            continue
                update_status(task_id, TaskStatus.FAILED, "上次处理已中断，重试原任务可复用已保存的进度。", root)
                library_dao.set_note_status(task_id, TaskStatus.FAILED.value)
        except Timeout:
            continue  # 仍有其他工作台进程在处理该任务
        except (OSError, ValueError, AttributeError):
            logging.getLogger(__name__).warning("跳过无法恢复的任务 %s", task_id)


def is_temporary_failure(error: Exception) -> bool:
    message = str(error).lower()
    return isinstance(error, (TimeoutError, ConnectionError)) or any(marker in message for marker in (
        'timed out', 'timeout', 'connection reset', 'connection aborted',
        'connection refused', 'temporary failure', 'temporarily unavailable',
        'remote end closed', 'failed to resolve', 'name resolution',
        'getaddrinfo failed', 'network is unreachable',
        'http error 429', 'http error 500', 'http error 502',
        'http error 503', 'http error 504', 'asr任务失败，状态码: 3',
    ))


def run_with_retry(action: Callable[[], T], on_retry: Callable[[int, int], None]) -> T:
    for attempt in range(1, 4):
        try:
            return action()
        except Exception as error:
            if attempt == 3 or not is_temporary_failure(error):
                raise
            delay = 2 if attempt == 1 else 5
            on_retry(attempt + 1, delay)
            time.sleep(delay)
