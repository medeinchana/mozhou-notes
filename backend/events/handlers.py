"""墨舟笔记转写临时文件精准回收处理器。

消除旧版按文件名前缀盲删（如清理 `BV1xx_p1` 时误删并发分集 `BV1xx_p10.mp3`）的并发隐患：
仅匹配同主干文件（`stem == target_stem`）或显式临时切片后缀（`f"{target_stem}__part..."`）。
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.utils.logger import get_logger

logger = get_logger(__name__)

_TEMP_SLICE_MARKER = "__part"


def is_matching_media_artifact(candidate_name: str, target_stem: str) -> bool:
    """判断目录项文件名是否属于指定媒体主干或其显式临时分片。"""
    if not candidate_name or not target_stem:
        return False
    candidate_stem = Path(candidate_name).stem
    if candidate_stem == target_stem:
        return True
    return candidate_stem.startswith(f"{target_stem}{_TEMP_SLICE_MARKER}")


def _extract_target_path(payload: Any, extra: Mapping[str, Any]) -> Path | None:
    raw: Any = None
    if isinstance(payload, Mapping):
        raw = payload.get("file_path")
    elif isinstance(payload, (str, Path)):
        raw = payload
    if raw is None and "file_path" in extra:
        raw = extra["file_path"]
    if not raw:
        return None
    text = str(raw).strip()
    return Path(text) if text else None


def cleanup_temp_files(payload: Any = None, **kwargs: Any) -> list[str]:
    """精准清理转写任务关联的临时媒体文件，绝不越界删除相邻分集。"""
    target = _extract_target_path(payload, kwargs)
    if target is None:
        logger.warning("忽略缺少有效 file_path 的清理事件: %r", payload)
        return []

    target_stem = target.stem
    parent_dir = target.parent
    if not target_stem or not parent_dir.is_dir():
        logger.debug("跳过临时媒体清理（目录不存在或文件名为空）: %s", target)
        return []

    removed: list[str] = []
    for entry in parent_dir.iterdir():
        if not entry.is_file():
            continue
        if not is_matching_media_artifact(entry.name, target_stem):
            continue
        try:
            entry.unlink(missing_ok=True)
            removed.append(str(entry))
            logger.info("已清理转写临时媒体: %s", entry)
        except OSError as exc:
            logger.warning("清理转写临时媒体失败 (%s): %s", entry, exc)

    return removed


__all__ = ["cleanup_temp_files", "is_matching_media_artifact"]
