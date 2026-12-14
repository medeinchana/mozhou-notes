"""笔记风格配置与自定义风格持久化管理（config/note_styles.json）。"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
from typing import Any, Dict, List, Optional
import uuid

from app.gpt.style_prompts import BUILTIN_STYLE_CATALOG, STYLE_PROMPTS, builtin_style_prompt

DEFAULT_STYLE_ID = "detailed"
DEFAULT_CONFIG_PATH = "config/note_styles.json"
ENV_CONFIG_PATH = "NOTE_STYLES_CONFIG_PATH"

MAX_CUSTOM_STYLES = 30
MAX_NAME_LENGTH = 32
MAX_DESCRIPTION_LENGTH = 200
MAX_PROMPT_LENGTH = 6000

CUSTOM_STYLE_ID_RE = re.compile(r"^custom_[0-9a-f]{8}$")

_LOCK = threading.RLock()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _validate_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ValueError("风格名称不能为空")
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("风格名称不能为空")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise ValueError(f"风格名称不能超过 {MAX_NAME_LENGTH} 个字符")
    return cleaned


def _validate_prompt(prompt: Any) -> str:
    if not isinstance(prompt, str):
        raise ValueError("提示词指令不能为空")
    cleaned = prompt.strip()
    if not cleaned:
        raise ValueError("提示词指令不能为空")
    if len(cleaned) > MAX_PROMPT_LENGTH:
        raise ValueError(f"提示词指令不能超过 {MAX_PROMPT_LENGTH} 个字符")
    return cleaned


def _validate_description(description: Any) -> str:
    if description is None:
        return ""
    if not isinstance(description, str):
        raise ValueError("风格简介格式无效")
    cleaned = description.strip()
    if len(cleaned) > MAX_DESCRIPTION_LENGTH:
        raise ValueError(f"风格简介不能超过 {MAX_DESCRIPTION_LENGTH} 个字符")
    return cleaned


def _format_builtin_item(item: Dict[str, str]) -> Dict[str, Any]:
    return {
        "value": item["value"],
        "label": item["label"],
        "description": item["description"],
        "category": item["category"],
        "prompt": builtin_style_prompt(item["value"]),
        "builtin": True,
    }


def _format_custom_item(raw: Dict[str, Any]) -> Dict[str, Any]:
    style_id = str(raw["id"])
    name = str(raw["name"])
    return {
        "id": style_id,
        "value": style_id,
        "name": name,
        "label": name,
        "description": str(raw.get("description") or ""),
        "prompt": str(raw["prompt"]),
        "builtin": False,
        "updated_at": str(raw.get("updated_at") or ""),
    }


class NoteStyleConfigManager:
    """管理默认笔记风格与用户自定义风格，持久化到 JSON 文件。"""

    def __init__(self, filepath: Optional[str | Path] = None):
        resolved = filepath if filepath is not None else (os.getenv(ENV_CONFIG_PATH) or DEFAULT_CONFIG_PATH)
        self.path = Path(resolved)

    def _read_raw(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {"default_style": DEFAULT_STYLE_ID, "custom_styles": []}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"default_style": DEFAULT_STYLE_ID, "custom_styles": []}
        if not isinstance(loaded, dict):
            return {"default_style": DEFAULT_STYLE_ID, "custom_styles": []}

        raw_customs = loaded.get("custom_styles")
        sanitized_customs: List[Dict[str, str]] = []
        seen_ids: set[str] = set()
        if isinstance(raw_customs, list):
            for entry in raw_customs:
                if not isinstance(entry, dict):
                    continue
                sid = str(entry.get("id") or "").strip()
                name = str(entry.get("name") or "").strip()
                prompt = str(entry.get("prompt") or "").strip()
                if not sid or not name or not prompt or sid in STYLE_PROMPTS or sid in seen_ids:
                    continue
                seen_ids.add(sid)
                sanitized_customs.append(
                    {
                        "id": sid,
                        "name": name[:MAX_NAME_LENGTH],
                        "description": str(entry.get("description") or "").strip()[:MAX_DESCRIPTION_LENGTH],
                        "prompt": prompt[:MAX_PROMPT_LENGTH],
                        "updated_at": str(entry.get("updated_at") or ""),
                    }
                )

        default_style = str(loaded.get("default_style") or DEFAULT_STYLE_ID).strip()
        if default_style not in STYLE_PROMPTS and default_style not in seen_ids:
            default_style = DEFAULT_STYLE_ID

        return {
            "default_style": default_style,
            "custom_styles": sanitized_customs,
        }

    def _write_atomic(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        try:
            with tmp_path.open("w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    @staticmethod
    def _generate_custom_id(existing_ids: set[str]) -> str:
        for _ in range(100):
            candidate = f"custom_{uuid.uuid4().hex[:8]}"
            if candidate not in existing_ids and candidate not in STYLE_PROMPTS:
                return candidate
        raise RuntimeError("无法生成唯一的自定义风格 ID")

    def list_all(self) -> Dict[str, Any]:
        with _LOCK:
            data = self._read_raw()
            builtin_items = [_format_builtin_item(item) for item in BUILTIN_STYLE_CATALOG]
            custom_items = [_format_custom_item(item) for item in data["custom_styles"]]
            all_items = [dict(item) for item in builtin_items] + [dict(item) for item in custom_items]
            return {
                "default_style": data["default_style"],
                "builtin": builtin_items,
                "custom": custom_items,
                "all": all_items,
            }

    def get_default_style(self) -> str:
        with _LOCK:
            return self._read_raw()["default_style"]

    def set_default_style(self, style_id: str) -> str:
        if not isinstance(style_id, str) or not style_id.strip():
            raise ValueError("风格标识不能为空")
        cleaned = style_id.strip()
        with _LOCK:
            data = self._read_raw()
            custom_ids = {item["id"] for item in data["custom_styles"]}
            if cleaned not in STYLE_PROMPTS and cleaned not in custom_ids:
                raise ValueError(f"风格不存在：{cleaned}")
            data["default_style"] = cleaned
            self._write_atomic(data)
            return cleaned

    def create_custom_style(
        self,
        name: str,
        prompt: str,
        description: str = "",
    ) -> Dict[str, Any]:
        valid_name = _validate_name(name)
        valid_prompt = _validate_prompt(prompt)
        valid_desc = _validate_description(description)

        with _LOCK:
            data = self._read_raw()
            if len(data["custom_styles"]) >= MAX_CUSTOM_STYLES:
                raise ValueError(f"自定义风格数量已达上限（最多 {MAX_CUSTOM_STYLES} 个），请先删除不常用的风格")
            existing_ids = {item["id"] for item in data["custom_styles"]}
            record = {
                "id": self._generate_custom_id(existing_ids),
                "name": valid_name,
                "description": valid_desc,
                "prompt": valid_prompt,
                "updated_at": _utc_now_iso(),
            }
            data["custom_styles"].append(record)
            self._write_atomic(data)
            return _format_custom_item(record)

    def update_custom_style(
        self,
        style_id: str,
        name: Optional[str] = None,
        prompt: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        cleaned_id = (style_id or "").strip()
        if not cleaned_id:
            raise KeyError("自定义风格不存在")

        with _LOCK:
            data = self._read_raw()
            target = None
            for item in data["custom_styles"]:
                if item["id"] == cleaned_id:
                    target = item
                    break
            if target is None:
                raise KeyError(f"自定义风格不存在：{cleaned_id}")

            if name is not None:
                target["name"] = _validate_name(name)
            if prompt is not None:
                target["prompt"] = _validate_prompt(prompt)
            if description is not None:
                target["description"] = _validate_description(description)
            target["updated_at"] = _utc_now_iso()

            self._write_atomic(data)
            return _format_custom_item(target)

    def delete_custom_style(self, style_id: str) -> bool:
        cleaned_id = (style_id or "").strip()
        if not cleaned_id:
            raise KeyError("自定义风格不存在")

        with _LOCK:
            data = self._read_raw()
            remaining = [item for item in data["custom_styles"] if item["id"] != cleaned_id]
            if len(remaining) == len(data["custom_styles"]):
                raise KeyError(f"自定义风格不存在：{cleaned_id}")

            data["custom_styles"] = remaining
            if data["default_style"] == cleaned_id:
                data["default_style"] = DEFAULT_STYLE_ID
            self._write_atomic(data)
            return True

    def resolve_style_prompt(self, style_id: Optional[str]) -> str:
        if not isinstance(style_id, str):
            return ""
        cleaned = style_id.strip()
        if not cleaned:
            return ""
        if cleaned in STYLE_PROMPTS:
            return builtin_style_prompt(cleaned)
        with _LOCK:
            data = self._read_raw()
            for item in data["custom_styles"]:
                if item["id"] == cleaned:
                    return item["prompt"]
        return ""
