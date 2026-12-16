"""模型供应商管理与脱敏序列化服务。"""
from __future__ import annotations

from typing import Any
import uuid

from fastapi.encoders import jsonable_encoder

from app.db.models.providers import Provider
from app.db.provider_dao import (
    delete_provider,
    get_all_providers,
    get_enabled_providers,  # noqa: F401
    get_provider_by_id,
    get_provider_by_name,
    insert_provider,
    update_provider,
)
from app.gpt.cli_agent_provider import get_cli_agent_status, resolve_cli_kind
from app.utils.logger import get_logger

logger = get_logger(__name__)


class ProviderService:
    """提供 LLM 供应商增删改查、密钥掩码保护与本地 CLI Agent 状态附加能力。"""

    @staticmethod
    def _attach_cli_metadata(payload: dict[str, Any]) -> dict[str, Any]:
        cli_kind = resolve_cli_kind(payload)
        if cli_kind:
            payload.update(get_cli_agent_status(cli_kind))
        return payload

    @staticmethod
    def provider_to_dict(row: Provider) -> dict[str, Any]:
        return {
            "id": row.id,
            "name": row.name,
            "logo": row.logo,
            "type": row.type,
            "api_key": row.api_key,
            "base_url": row.base_url,
            "enabled": row.enabled,
            "created_at": row.created_at,
        }

    @staticmethod
    def mask_key(key: str | None) -> str:
        raw = key or ""
        if len(raw) < 8:
            return "*" * len(raw)
        return f"{raw[:4]}{'*' * (len(raw) - 8)}{raw[-4:]}"

    @staticmethod
    def serialize_provider(row: Provider | None) -> dict[str, Any] | None:
        if not row:
            return None
        data = ProviderService.provider_to_dict(row)
        data["created_at"] = jsonable_encoder(data.get("created_at"))
        return ProviderService._attach_cli_metadata(data)

    @staticmethod
    def serialize_provider_safe(row: Provider | None) -> dict[str, Any] | None:
        if not row:
            return None
        data = ProviderService.provider_to_dict(row)
        data["api_key"] = ProviderService.mask_key(data.get("api_key"))
        data["created_at"] = jsonable_encoder(data.get("created_at"))
        return ProviderService._attach_cli_metadata(data)

    @staticmethod
    def add_provider(
        name: str,
        api_key: str,
        base_url: str,
        logo: str | None,
        type_: str = "custom",
        enabled: int = 1,
    ) -> str | None:
        _ = (logo, type_)
        cleaned_name = (name or "").strip()
        if not cleaned_name:
            raise ValueError("供应商名称不能为空")
        if get_provider_by_name(cleaned_name) is not None:
            raise ValueError(f"供应商名称已存在: {cleaned_name}")

        provider_id = uuid.uuid4().hex
        return insert_provider(
            id=provider_id,
            name=cleaned_name,
            api_key=api_key,
            base_url=base_url,
            logo="custom",
            type_="custom",
            enabled=enabled,
        )

    @staticmethod
    def get_all_providers() -> list[dict[str, Any]]:
        rows = get_all_providers() or []
        return [item for row in rows if (item := ProviderService.serialize_provider(row)) is not None]

    @staticmethod
    def get_all_providers_safe() -> list[dict[str, Any]]:
        return ProviderService.get_all_providers()

    @staticmethod
    def get_provider_by_name(name: str) -> dict[str, Any] | None:
        return ProviderService.serialize_provider(get_provider_by_name(name))

    @staticmethod
    def get_provider_by_id(id: str) -> dict[str, Any] | None:
        return ProviderService.serialize_provider(get_provider_by_id(id))

    @staticmethod
    def get_provider_by_id_safe(id: str) -> dict[str, Any] | None:
        return ProviderService.serialize_provider_safe(get_provider_by_id(id))

    @staticmethod
    def update_provider(id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        try:
            updates = {k: v for k, v in data.items() if v is not None and k != "id"}
            if "api_key" in updates and "*" in str(updates.get("api_key") or ""):
                updates.pop("api_key", None)

            update_provider(id, **updates)
            refreshed = get_provider_by_id(id)
            if refreshed is None:
                return None
            return {"id": id, "enabled": refreshed.enabled}
        except Exception as exc:
            logger.error("更新模型供应商失败 (%s): %s", id, exc)
            return None

    @staticmethod
    def delete_provider(id: str) -> None:
        delete_provider(id)
