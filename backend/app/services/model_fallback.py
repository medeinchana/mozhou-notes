"""内置供应商回退模型清单与 OpenAI SDK 模型结构归一化工具（纯标准库实现）。"""
from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
import json
from pathlib import Path
from typing import Any

_BUILTIN_PROVIDERS_FILE = Path(__file__).resolve().parent.parent / "db" / "builtin_providers.json"


@lru_cache(maxsize=2)
def _read_builtin_cached(mtime_ns: int) -> tuple[dict[str, Any], ...]:
    _ = mtime_ns
    raw = json.loads(_BUILTIN_PROVIDERS_FILE.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        return ()
    return tuple(entry for entry in raw if isinstance(entry, dict))


def _load_builtin() -> tuple[dict[str, Any], ...]:
    try:
        return _read_builtin_cached(_BUILTIN_PROVIDERS_FILE.stat().st_mtime_ns)
    except Exception:
        return ()


def builtin_fallback_models(provider: dict[str, Any] | None) -> list[str]:
    """当 `/v1/models` 网关不可达或返回空时，按供应商 `id` 或 `name` 匹配内置已知模型列表。"""
    if not provider:
        return []
    lookup = {
        str(provider.get("id") or "").strip().lower(),
        str(provider.get("name") or "").strip().lower(),
    }
    lookup.discard("")
    if not lookup:
        return []

    for entry in _load_builtin():
        entry_keys = {
            str(entry.get("id") or "").strip().lower(),
            str(entry.get("name") or "").strip().lower(),
        }
        if lookup & entry_keys:
            models = entry.get("models") or []
            return [str(m) for m in models if m]
    return []


def normalize_models(raw: Any) -> list[dict[str, Any]]:
    """将 OpenAI SDK `SyncPage`、模型对象列表或原始字典列表统一转换为含 `id` 的标准字典列表。"""
    if raw is None:
        return []
    items = getattr(raw, "data", raw)
    if not isinstance(items, (list, tuple)):
        return []

    normalized: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict):
            payload = item
        elif hasattr(item, "model_dump"):
            payload = item.model_dump()
        elif hasattr(item, "dict"):
            payload = item.dict()
        else:
            payload = {"id": getattr(item, "id", None)}

        if payload.get("id"):
            normalized.append(payload)
    return normalized


def as_model_dicts(model_ids: Sequence[str], owned_by: str = "") -> list[dict[str, Any]]:
    """将纯模型 ID 序列包装为与 OpenAI `/v1/models` 一致的结构。"""
    return [
        {"id": model_id, "object": "model", "created": None, "owned_by": owned_by}
        for model_id in model_ids
    ]
