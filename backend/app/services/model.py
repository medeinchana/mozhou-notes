"""模型列表拉取、内置回退与连通性验证服务。"""
from __future__ import annotations

from typing import Any

from app.db.model_dao import (
    delete_model,
    get_all_models,
    get_model_by_provider_and_name,
    get_models_by_provider,
    insert_model,
)
from app.enmus.exception import ProviderErrorEnum
from app.exceptions.provider import ProviderError
from app.gpt.cli_agent_provider import (
    CliAgentProvider,
    list_cli_agent_models,
    resolve_cli_kind,
)
from app.gpt.gpt_factory import GPTFactory
from app.gpt.provider.OpenAI_compatible_provider import OpenAICompatibleProvider
from app.models.model_config import ModelConfig
from app.services.model_fallback import (
    as_model_dicts,
    builtin_fallback_models,
    normalize_models,
)
from app.services.provider import ProviderService
from app.utils.logger import get_logger

logger = get_logger(__name__)


class ModelService:
    """负责管理已启用的模型记录、拉取远端/本地候选模型以及执行连通性测试。"""

    @staticmethod
    def _build_model_config(provider: dict[str, Any]) -> ModelConfig:
        return ModelConfig(
            api_key=provider["api_key"],
            base_url=provider["base_url"],
            provider=provider["name"],
            model_name="",
            name=provider["name"],
            provider_id=provider.get("id"),
        )

    @staticmethod
    def _format_models(raw_models: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "id": item.get("id"),
                "provider_id": item.get("provider_id"),
                "model_name": item.get("model_name"),
                "created_at": item.get("created_at"),
            }
            for item in raw_models
        ]

    @staticmethod
    def get_model_list(provider_id: str | int, verbose: bool = False) -> Any:
        provider = ProviderService.get_provider_by_id(str(provider_id))
        if not provider:
            return []
        try:
            gpt = GPTFactory.from_config(ModelService._build_model_config(provider))
            models = gpt.list_models()
            if verbose:
                logger.debug("[%s] 原始模型列表: %s", provider["name"], models)
            return models
        except Exception as exc:
            logger.warning("[%s] 拉取模型列表失败: %s", provider["name"], exc)
            return []

    @staticmethod
    def get_all_models(verbose: bool = False) -> list[dict[str, Any]]:
        try:
            rows = get_all_models()
            if verbose:
                logger.debug("已启用供应商模型总数: %d", len(rows))
            return ModelService._format_models(rows)
        except Exception as exc:
            logger.error("读取全部已启用模型失败: %s", exc)
            return []

    @staticmethod
    def get_all_models_safe(verbose: bool = False) -> list[dict[str, Any]]:
        return ModelService.get_all_models(verbose=verbose)

    @staticmethod
    def get_enabled_models_by_provider(provider_id: str | int) -> list[dict[str, Any]]:
        return get_models_by_provider(provider_id)

    @staticmethod
    def get_all_models_by_id(provider_id: str, verbose: bool = False) -> dict[str, Any]:
        """拉取指定供应商的可选模型：CLI Agent 本地解析，HTTP 网关动态查询并在失败时回退内置清单。"""
        provider = ProviderService.get_provider_by_id(provider_id)
        if not provider:
            logger.warning("[%s] 供应商不存在", provider_id)
            return {"models": []}

        cli_kind = resolve_cli_kind(provider)
        if cli_kind:
            cli_ids = list_cli_agent_models(cli_kind)
            models = as_model_dicts(cli_ids, owned_by=provider.get("name", cli_kind))
            logger.info("[%s] 已读取本地 CLI 模型 %d 个", provider["name"], len(models))
            return {"models": models}

        models: list[dict[str, Any]] = []
        fetch_error: str | None = None
        try:
            gpt = GPTFactory.from_config(ModelService._build_model_config(provider))
            models = normalize_models(gpt.list_models())
            if verbose:
                logger.debug("[%s] 动态拉取模型: %s", provider["name"], models)
        except Exception as exc:
            fetch_error = str(exc)
            logger.warning("[%s] 动态拉取 /models 失败，尝试内置回退清单: %s", provider["name"], exc)

        if not models:
            fallback_ids = builtin_fallback_models(provider)
            if fallback_ids:
                models = as_model_dicts(fallback_ids, owned_by=provider.get("name", ""))
                logger.info("[%s] 已回退内置候选模型 %d 个", provider["name"], len(models))

        if not models and fetch_error:
            return {"models": [], "error": fetch_error}

        logger.info("[%s] 返回候选模型 %d 个", provider["name"], len(models))
        return {"models": models}

    @staticmethod
    def connect_test(id: str, model: str | None = None) -> bool:
        """执行最小化真实对话探测，验证供应商密钥/CLI 环境与目标模型可用。"""
        provider = ProviderService.get_provider_by_id(id)
        if not provider:
            raise ProviderError(
                code=ProviderErrorEnum.NOT_FOUND.code,
                message=ProviderErrorEnum.NOT_FOUND.message,
            )

        cli_kind = resolve_cli_kind(provider)
        if cli_kind:
            target_model = model
            if not target_model:
                saved = ModelService.get_enabled_models_by_provider(provider["id"])
                target_model = saved[0]["model_name"] if saved else f"{cli_kind}-default"
            if CliAgentProvider.test_connection(cli_kind, model=target_model):
                return True
            raise ProviderError(
                code=ProviderErrorEnum.CONNECTION_TEST_FAILED.code,
                message=ProviderErrorEnum.CONNECTION_TEST_FAILED.message,
            )

        api_key = provider.get("api_key")
        if not api_key and str(provider.get("id") or "").lower() != "ollama" and str(provider.get("name") or "").lower() != "ollama":
            raise ProviderError(
                code=ProviderErrorEnum.NOT_FOUND.code,
                message=ProviderErrorEnum.NOT_FOUND.message,
            )

        target_model = model
        if not target_model:
            saved = ModelService.get_enabled_models_by_provider(provider["id"])
            if not saved:
                raise ProviderError(
                    code=ProviderErrorEnum.WRONG_PARAMETER.code,
                    message="请先为该供应商添加至少一个模型再测试连通性",
                )
            target_model = saved[0]["model_name"]

        if OpenAICompatibleProvider.test_connection(
            api_key=api_key or "ollama",
            base_url=provider.get("base_url") or "",
            model=target_model,
        ):
            return True
        raise ProviderError(
            code=ProviderErrorEnum.WRONG_PARAMETER.code,
            message=ProviderErrorEnum.WRONG_PARAMETER.message,
        )

    @staticmethod
    def delete_model_by_id(model_id: int) -> bool:
        try:
            delete_model(model_id)
            return True
        except Exception as exc:
            logger.error("删除模型失败 (id=%s): %s", model_id, exc)
            return False

    @staticmethod
    def add_new_model(provider_id: str | int, model_name: str) -> bool:
        cleaned_model = (model_name or "").strip()
        if not cleaned_model:
            return False
        try:
            provider = ProviderService.get_provider_by_id(str(provider_id))
            if not provider:
                logger.warning("供应商 %s 不存在，无法添加模型 %s", provider_id, cleaned_model)
                return False
            if get_model_by_provider_and_name(provider_id, cleaned_model):
                logger.info("模型 %s 已存在于供应商 %s 下", cleaned_model, provider_id)
                return False
            insert_model(provider_id=provider_id, model_name=cleaned_model)
            logger.info("已为供应商 %s 添加模型 %s", provider_id, cleaned_model)
            return True
        except Exception as exc:
            logger.error("添加模型失败 (%s/%s): %s", provider_id, cleaned_model, exc)
            return False
