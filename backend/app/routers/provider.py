"""模型供应商管理与连通性探测 API 路由。"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.services.model import ModelService
from app.services.provider import ProviderService
from app.utils.logger import get_logger
from app.utils.response import ResponseWrapper as R

logger = get_logger(__name__)
router = APIRouter()


class ProviderRequest(BaseModel):
    name: str
    api_key: str
    base_url: str
    logo: str | None = None
    type: str = "custom"


class TestRequest(BaseModel):
    id: str
    model: str | None = None


class ProviderUpdateRequest(BaseModel):
    id: str
    name: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    logo: str | None = None
    type: str | None = None
    enabled: int | None = None


@router.post("/add_provider")
def add_provider(data: ProviderRequest):
    try:
        created_id = ProviderService.add_provider(
            name=data.name,
            api_key=data.api_key,
            base_url=data.base_url,
            logo=data.logo,
            type_=data.type,
        )
        return R.success(msg="添加模型供应商成功", data=created_id)
    except Exception as exc:
        return R.error(msg=exc)


@router.get("/get_all_providers")
def get_all_providers():
    try:
        return R.success(data=ProviderService.get_all_providers_safe())
    except Exception as exc:
        return R.error(msg=exc)


@router.get("/get_provider_by_id/{id}")
def get_provider_by_id(id: str):
    try:
        return R.success(data=ProviderService.get_provider_by_id_safe(id))
    except Exception as exc:
        return R.error(msg=exc)


@router.post("/update_provider")
def update_provider(data: ProviderUpdateRequest):
    try:
        payload = data.model_dump()
        editable = (data.name, data.api_key, data.base_url, data.logo, data.type, data.enabled)
        if all(val is None for val in editable):
            return R.error(msg="请至少填写一个参数")

        updated = ProviderService.update_provider(id=data.id, data=payload)
        if not updated:
            return R.error(msg="更新模型供应商失败")
        return R.success(msg="更新模型供应商成功", data=updated)
    except Exception as exc:
        logger.warning("更新模型供应商异常 (%s): %s", data.id, exc)
        return R.error(msg=str(exc))


@router.post("/connect_test")
def gpt_connect_test(data: TestRequest):
    ModelService.connect_test(data.id, model=data.model)
    return R.success(msg="连接成功")
