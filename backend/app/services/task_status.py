"""任务状态文件读写。

独立于 NoteGenerator，避免为了写一个 PENDING 状态就加载转写器/模型。
"""
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional, Union

import orjson

from app.enmus.task_status_enums import TaskStatus
from app.utils.atomic_file import atomic_json

_status_locks = [threading.Lock() for _ in range(32)]


def _status_dir(output_dir: Optional[Union[str, Path]] = None) -> Path:
    return Path(output_dir or os.getenv("NOTE_OUTPUT_DIR", "note_results"))


def update_status(
    task_id: Optional[str],
    status: Union[str, TaskStatus],
    message: Optional[str] = None,
    output_dir: Optional[Union[str, Path]] = None,
    content_kind: Optional[str] = None,
) -> None:
    """原子写入 `{task_id}.status.json`，并保留真实阶段日志与内容形态（video/audio/gallery/article）。"""
    if not task_id:
        return

    base = _status_dir(output_dir)
    status_value = status.value if isinstance(status, TaskStatus) else status
    status_file = base / f"{task_id}.status.json"
    # 同一任务的进度回调会并发到达，读取、追加日志、替换文件必须串行。
    with _status_locks[hash(task_id) % len(_status_locks)]:
        _write_status(status_file, status_value, message, content_kind)


def _write_status(status_file: Path, status_value: str, message: Optional[str], content_kind: Optional[str]) -> None:
    existing: dict = {}
    try:
        data = orjson.loads(status_file.read_bytes())
        if isinstance(data, dict):
            existing = data
    except (ValueError, OSError):
        pass

    resolved_kind = content_kind or existing.get("content_kind")
    logs = [entry for entry in existing.get("logs") or [] if isinstance(entry, dict)]
    entry = {
        "time": datetime.now().strftime("%H:%M:%S"),
        "status": status_value,
        "message": message or "",
    }
    if resolved_kind:
        entry["content_kind"] = resolved_kind

    if not logs or logs[-1].get("status") != status_value or (
        message and logs[-1].get("message") != message
    ):
        logs.append(entry)
    elif resolved_kind and not logs[-1].get("content_kind"):
        logs[-1]["content_kind"] = resolved_kind

    effective_message = message
    if not effective_message and existing.get("status") == status_value and existing.get("message"):
        effective_message = existing.get("message")

    payload = {
        "status": status_value,
        "logs": logs[-200:],
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    if status_value not in (TaskStatus.SUCCESS, TaskStatus.FAILED, TaskStatus.PREPARED):
        payload["worker_pid"] = os.getpid()
    if resolved_kind:
        payload["content_kind"] = resolved_kind
    if effective_message:
        payload["message"] = effective_message

    atomic_json(status_file, payload)
