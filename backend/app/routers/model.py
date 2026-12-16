"""模型列表与已启用模型管理 API 路由。"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.services.model import ModelService
from app.utils.response import ResponseWrapper as R

router = APIRouter()


class CreateModelRequest(BaseModel):
    provider_id: str
    model_name: str


class ModelItem(BaseModel):
    id: int
    model_name: str


@router.get("/model_list")
def list_configured_models():
    try:
        return R.success(ModelService.get_all_models(), msg="获取模型列表成功")
    except Exception as exc:
        return R.error(exc)


@router.get("/models/delete/{model_id}")
def delete_model(model_id: int):
    try:
        if ModelService.delete_model_by_id(model_id):
            return R.success(msg="模型删除成功")
        return R.error("模型不存在或删除失败")
    except Exception as exc:
        return R.error(f"删除模型失败: {exc}")


@router.get("/model_list/{provider_id}")
def list_provider_models(provider_id: str):
    return R.success(ModelService.get_all_models_by_id(provider_id))


@router.post("/models")
def create_model(data: CreateModelRequest):
    if not ModelService.add_new_model(data.provider_id, data.model_name):
        return R.error("模型添加失败")
    return R.success(msg="模型添加成功")


@router.get("/model_enable/{provider_id}")
def get_enabled_models_by_provider(provider_id: str):
    try:
        models = ModelService.get_enabled_models_by_provider(provider_id)
        return R.success(models, msg="获取启用模型成功")
    except Exception as exc:
        return R.error(f"获取启用模型失败: {exc}")
