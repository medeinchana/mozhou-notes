"""墨舟笔记多端互联 API：电脑端扫码/配对码管理、手机端连通性检测与一键链接投递。"""
from __future__ import annotations

import os
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Request
from pydantic import BaseModel

from app.db import library_dao
from app.enmus.note_enums import DownloadQuality
from app.enmus.task_status_enums import TaskStatus
from app.services.companion_manager import CompanionManager, is_loopback_host
from app.services.note import _is_usable_provider
from app.services.task_status import update_status
from app.utils.response import ResponseWrapper as R
from app.utils.url_parser import extract_video_id

router = APIRouter()


class CompanionConfigUpdate(BaseModel):
    lan_enabled: Optional[bool] = None
    rotate_token: bool = False


class CompanionSubmitRequest(BaseModel):
    video_url: str
    style: Optional[str] = "detailed"
    group_id: Optional[str] = None
    illustrated: bool = True
    provider_id: Optional[str] = None
    model_name: Optional[str] = None
    section: Optional[str] = None


def _resolve_active_port(request: Request) -> int:
    for env_key in ("SHIZHI_DESKTOP_PORT", "BACKEND_PORT"):
        raw = os.environ.get(env_key, "").strip()
        if raw.isdigit():
            return int(raw)
    if request.url.port:
        return int(request.url.port)
    return 8484


def _resolve_default_pc_llm(
    explicit_pid: Optional[str] = None,
    explicit_model: Optional[str] = None,
) -> tuple[str, str]:
    clean_pid = str(explicit_pid or "").strip()
    clean_model = str(explicit_model or "").strip()
    if clean_pid and clean_model:
        return clean_pid, clean_model

    from app.services.model import ModelService
    from app.services.provider import ProviderService

    providers = [p for p in (ProviderService.get_all_providers() or []) if _is_usable_provider(p)]
    provider_by_id = {str(p["id"]): p for p in providers}
    all_models = ModelService.get_all_models() or []

    # 优先选用本机免 Key 的 AGY，其次 DeepSeek / 已启用供应商模型
    preferred_pids = ["agy", "deepseek", "codex"] + [str(p["id"]) for p in providers]
    for pid in dict.fromkeys(preferred_pids):
        if pid not in provider_by_id:
            continue
        models = [
            str(m.get("model_name") or "").strip()
            for m in all_models
            if str(m.get("provider_id") or "") == pid and str(m.get("model_name") or "").strip()
        ]
        if models:
            return pid, models[0]
        if pid in ("agy", "codex"):
            return pid, f"{pid}-default"

    raise ValueError("电脑工作台尚未启用可用模型，请先在电脑端「设置 → 模型服务」中开启模型。")


@router.get("/companion/config")
def get_companion_config(request: Request):
    client_host = request.client.host if request.client else None
    if not is_loopback_host(client_host):
        return R.error(msg="多端互联配对管理仅限电脑本机查看", code=403)
    mgr = CompanionManager()
    payload = mgr.build_endpoints_payload(_resolve_active_port(request))
    _, total = library_dao.list_notes(None, None, None, 1, 1)
    payload["note_count"] = total
    return R.success(data=payload)


@router.post("/companion/config")
def update_companion_config(data: CompanionConfigUpdate, request: Request):
    client_host = request.client.host if request.client else None
    if not is_loopback_host(client_host):
        return R.error(msg="多端互联配对管理仅限电脑本机修改", code=403)
    mgr = CompanionManager()
    mgr.update_config(lan_enabled=data.lan_enabled, rotate_token=data.rotate_token)
    payload = mgr.build_endpoints_payload(_resolve_active_port(request))
    _, total = library_dao.list_notes(None, None, None, 1, 1)
    payload["note_count"] = total
    return R.success(data=payload, msg="多端互联设置已更新")


@router.get("/companion/ping")
def companion_ping():
    from app.services.note_style_manager import NoteStyleConfigManager
    from app.services.visual_analysis import configuration as visual_configuration

    _, total = library_dao.list_notes(None, None, None, 1, 1)
    groups = library_dao.list_groups()
    vcfg = visual_configuration()
    try:
        default_pid, default_model = _resolve_default_pc_llm()
    except ValueError:
        default_pid, default_model = "", ""

    default_style = NoteStyleConfigManager().get_default_style()
    return R.success(
        data={
            "app": "墨舟笔记",
            "version": "1.1.0",
            "note_count": total,
            "group_count": len(groups),
            "groups": groups,
            "default_provider_id": default_pid,
            "default_model_name": default_model,
            "visual_ready": bool((vcfg.get("mode_ready") or {}).get("keyframes", vcfg.get("ready"))),
            "default_style": default_style or "detailed",
        }
    )


@router.post("/companion/submit")
def companion_submit(data: CompanionSubmitRequest, background_tasks: BackgroundTasks):
    """供已配对的手机端直接投递抖音 / B 站 / 小红书 / YouTube 分享文案或链接到电脑后台生成图文笔记。"""
    from app.routers.note import VideoRequest, run_note_task
    from app.services.note import is_known_gallery_or_article_url
    from app.services.transcriber_config_manager import TranscriberConfigManager
    from app.services.visual_analysis import configuration as visual_configuration

    raw_url = str(data.video_url or "").strip()
    if not raw_url:
        return R.error(msg="请粘贴视频/图文链接或分享文案", code=400)

    try:
        pid, model_name = _resolve_default_pc_llm(data.provider_id, data.model_name)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)

    want_illustrated = bool(data.illustrated)
    if want_illustrated:
        vcfg = visual_configuration()
        if not bool((vcfg.get("mode_ready") or {}).get("keyframes", vcfg.get("ready"))):
            want_illustrated = False

    try:
        validated = VideoRequest(
            video_url=raw_url,
            platform="",
            quality=DownloadQuality.medium,
            model_name=model_name,
            provider_id=pid,
            style=data.style or "detailed",
            format=["toc", "summary"],
            group_id=data.group_id or None,
            image_recognition=want_illustrated,
            visual_mode="keyframes",
            section=data.section,
        )
    except Exception as exc:
        detail = getattr(exc, "message", None) or str(exc)
        return R.error(msg=f"链接校验未通过：{detail}", code=400)

    if not is_known_gallery_or_article_url(validated.video_url, validated.platform):
        readiness = TranscriberConfigManager().is_model_ready()
        if not readiness["ready"]:
            return R.error(msg=f"电脑端转写模型未就绪：{readiness['reason']}", code=300102)

    task_id = str(uuid.uuid4())
    video_id = extract_video_id(validated.video_url, validated.platform) or task_id
    update_status(task_id, TaskStatus.PENDING, message="已从手机端投递，进入电脑生成队列…")

    platform_labels = {
        "bilibili": "B 站",
        "douyin": "抖音",
        "xiaohongshu": "小红书",
        "wechat": "微信公众号",
        "youtube": "YouTube",
        "kuaishou": "快手",
        "x": "X",
    }
    plabel = platform_labels.get(validated.platform, validated.platform or "视频")
    try:
        library_dao.upsert_note(
            task_id,
            {
                "video_id": video_id,
                "title": f"手机投递 · 正在解析 {plabel} 视频…",
                "platform": validated.platform,
                "status": TaskStatus.PENDING.value,
                "group_id": validated.group_id,
            },
        )
    except Exception:
        pass

    background_tasks.add_task(
        run_note_task,
        task_id,
        validated.video_url,
        validated.platform,
        validated.quality,
        False,
        False,
        validated.model_name,
        validated.provider_id,
        validated.format,
        validated.style,
        None,
        False,
        0,
        [],
        image_recognition=validated.image_recognition,
        visual_mode="keyframes",
        visual_public_upload_consent=False,
        section=validated.section,
    )

    return R.success(
        data={
            "task_id": task_id,
            "platform": validated.platform,
            "video_url": validated.video_url,
            "illustrated": validated.image_recognition,
            "provider_id": validated.provider_id,
            "model_name": validated.model_name,
        },
        msg="已投递到电脑工作台开始生成笔记",
    )
