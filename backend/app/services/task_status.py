"""任务运行状态与阶段进度日志原子落盘器（零重型模型依赖）。"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import threading
from typing import Any

import orjson

from app.enmus.task_status_enums import TaskStatus
from app.utils.atomic_file import atomic_json

_TERMINAL_STATES = frozenset(
    {TaskStatus.SUCCESS.value, TaskStatus.FAILED.value, TaskStatus.PREPARED.value}
)
_SHARDED_LOCKS = tuple(threading.Lock() for _ in range(32))
_MAX_STATUS_LOGS = 200


def _resolve_output_dir(output_dir: str | Path | None = None) -> Path:
    return Path(output_dir or os.getenv("NOTE_OUTPUT_DIR", "note_results"))


def update_status(
    task_id: str | None,
    status: str | TaskStatus,
    message: str | None = None,
    output_dir: str | Path | None = None,
    content_kind: str | None = None,
) -> None:
    """线程安全地追加阶段日志并原子刷新 `{task_id}.status.json`。"""
    if not task_id:
        return

    status_value = status.value if isinstance(status, TaskStatus) else str(status)
    status_file = _resolve_output_dir(output_dir) / f"{task_id}.status.json"
    shard_lock = _SHARDED_LOCKS[hash(task_id) % len(_SHARDED_LOCKS)]
    with shard_lock:
        _persist_status_locked(status_file, status_value, message, content_kind)


def _persist_status_locked(
    status_file: Path,
    status_value: str,
    message: str | None,
    content_kind: str | None,
) -> None:
    previous: dict[str, Any] = {}
    try:
        parsed = orjson.loads(status_file.read_bytes())
        if isinstance(parsed, dict):
            previous = parsed
    except (OSError, ValueError):
        pass

    now = datetime.now()
    resolved_kind = content_kind or previous.get("content_kind")
    logs = [row for row in (previous.get("logs") or ()) if isinstance(row, dict)]

    new_entry: dict[str, Any] = {
        "time": now.strftime("%H:%M:%S"),
        "status": status_value,
        "message": message or "",
    }
    if resolved_kind:
        new_entry["content_kind"] = resolved_kind

    if (
        not logs
        or logs[-1].get("status") != status_value
        or (message and logs[-1].get("message") != message)
    ):
        logs.append(new_entry)
    elif resolved_kind and not logs[-1].get("content_kind"):
        logs[-1]["content_kind"] = resolved_kind

    effective_msg = message
    if not effective_msg and previous.get("status") == status_value and previous.get("message"):
        effective_msg = previous.get("message")

    payload: dict[str, Any] = {
        "status": status_value,
        "logs": logs[-_MAX_STATUS_LOGS:],
        "updated_at": now.isoformat(timespec="seconds"),
    }
    if status_value not in _TERMINAL_STATES:
        payload["worker_pid"] = os.getpid()
    if resolved_kind:
        payload["content_kind"] = resolved_kind
    if effective_msg:
        payload["message"] = effective_msg

    atomic_json(status_file, payload)
