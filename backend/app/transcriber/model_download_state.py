"""墨舟笔记本地语音模型（FunASR 等）后台拉取进度与错误状态注册表。

提供零重依赖、线程安全的进程内状态表，供配置接口触发后台下载并向设置面板透传状态与错误详情。
"""
from __future__ import annotations

import threading
from typing import Any

DOWNLOADING = "downloading"
DONE = "done"
FAILED = "failed"

_STATE_LOCK = threading.RLock()
_status: dict[str, str] = {}
_errors: dict[str, str] = {}


def mark_downloading(key: str) -> None:
    """标记模型进入下载态，并清除上一次失败留下的错误摘要。"""
    with _STATE_LOCK:
        _status[key] = DOWNLOADING
        _errors.pop(key, None)


def mark_done(key: str) -> None:
    """标记模型下载完成，并清除历史错误记录。"""
    with _STATE_LOCK:
        _status[key] = DONE
        _errors.pop(key, None)


def mark_failed(key: str, error: str = "") -> None:
    """标记模型下载失败，可选记录最近一次失败原因。"""
    with _STATE_LOCK:
        _status[key] = FAILED
        if error:
            _errors[key] = error
        else:
            _errors.pop(key, None)


def get_status(key: str) -> str | None:
    with _STATE_LOCK:
        return _status.get(key)


def is_downloading(key: str) -> bool:
    with _STATE_LOCK:
        return _status.get(key) == DOWNLOADING


def get_error(key: str) -> str | None:
    with _STATE_LOCK:
        return _errors.get(key)


def reset_all() -> None:
    """清空所有模型的进程内下载态与错误缓存（测试辅助）。"""
    with _STATE_LOCK:
        _status.clear()
        _errors.clear()


def status_row(name: str, downloaded: bool, key: str | None = None) -> dict[str, Any]:
    """序列化单个模型的前端展示行；一旦磁盘已就绪（`downloaded=True`），自动屏蔽历史失败态。"""
    lookup_key = name if key is None else key
    with _STATE_LOCK:
        current = _status.get(lookup_key)
        last_err = _errors.get(lookup_key)

    is_failed = (not downloaded) and (current == FAILED)
    payload: dict[str, Any] = {
        "model_size": name,
        "downloaded": bool(downloaded),
        "downloading": current == DOWNLOADING,
        "failed": is_failed,
    }
    if is_failed and last_err:
        payload["error"] = last_err
    return payload


__all__ = [
    "DONE",
    "DOWNLOADING",
    "FAILED",
    "get_error",
    "get_status",
    "is_downloading",
    "mark_done",
    "mark_downloading",
    "mark_failed",
    "reset_all",
    "status_row",
]
