"""任务入队、删除和画面识别共用的进程内锁，查询状态无需加载识别引擎。"""
from __future__ import annotations

import threading


task_submission_lock = threading.Lock()
_guard = threading.Lock()
_visual_locks: dict[tuple[str, str], threading.Lock] = {}


def visual_lock(task_id: str, mode: str = "keyframes") -> threading.Lock:
    with _guard:
        return _visual_locks.setdefault((task_id, mode), threading.Lock())


def has_active_analysis(task_ids: set[str]) -> bool:
    with _guard:
        return any(task_id in task_ids and lock.locked() for (task_id, _), lock in _visual_locks.items())
