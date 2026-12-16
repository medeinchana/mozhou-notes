"""系统全局配置路由：平台 Cookie、转写引擎、网络代理、健康探测与自定义笔记风格。"""
from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, BackgroundTasks
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.services.cookie_manager import CookieConfigManager
from app.services.note_style_manager import NoteStyleConfigManager
from app.services.proxy_config_manager import ProxyConfigManager
from app.services.transcriber_config_manager import (
    PAID_TRANSCRIBER_TYPES,
    TranscriberConfigManager,
)
from app.transcriber import model_download_state as dl_state
from app.transcriber.funasr_transcriber import (
    FUNASR_DOWNLOAD_KEY,
    FUNASR_MODEL_NAME,
    download_funasr_models,
    get_cuda_info,
    is_funasr_downloaded,
)
from app.transcriber.online import credential_error
from app.utils.logger import get_logger
from app.utils.response import ResponseWrapper as R
from ffmpeg_helper import ensure_ffmpeg_or_raise

logger = get_logger(__name__)
router = APIRouter()

cookie_manager = CookieConfigManager()
transcriber_config_manager = TranscriberConfigManager()

AVAILABLE_TRANSCRIBER_TYPES: list[dict[str, str]] = [
    {"value": "bcut", "label": "必剪（在线）"},
    {"value": "aliyun", "label": "阿里云百炼（在线）"},
    {"value": "groq", "label": "Groq（在线）"},
    {"value": "funasr", "label": "FunASR（本地）"},
]

_NETWORK_ERROR_MARKERS = (
    "couldn't connect",
    "connection error",
    "connecttimeout",
    "read timed out",
    "max retries exceeded",
    "failed to establish",
    "name or service not known",
    "temporary failure in name resolution",
)


class CookieUpdateRequest(BaseModel):
    platform: str
    cookie: str


class TranscriberConfigRequest(BaseModel):
    transcriber_type: str
    fallback_type: str | None = None
    hotwords: str | None = None
    whisper_model_size: str | None = None


class ProxyConfigRequest(BaseModel):
    enabled: bool
    url: str | None = None


class ModelDownloadRequest(BaseModel):
    transcriber_type: str = "funasr"
    model_size: str = FUNASR_MODEL_NAME


class NoteStyleDefaultRequest(BaseModel):
    style: str


class NoteStyleCustomCreateRequest(BaseModel):
    name: str
    description: str | None = ""
    prompt: str


class NoteStyleCustomUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    prompt: str | None = None


@router.get("/get_downloader_cookie/{platform}")
def get_cookie(platform: str):
    cookie = cookie_manager.get(platform)
    if not cookie:
        return R.success(msg="未找到Cookies")
    return R.success(data={"platform": platform, "cookie": cookie})


@router.post("/update_downloader_cookie")
def update_cookie(data: CookieUpdateRequest):
    cookie_manager.set(data.platform, data.cookie)
    return R.success()


@router.get("/transcriber_config")
def get_transcriber_config():
    cfg = transcriber_config_manager.get_config()
    is_local = cfg["transcriber_type"] == "funasr"
    cuda = get_cuda_info() if is_local else {"cuda_available": False, "gpu_name": None}
    check_funasr = is_local or cfg["fallback_type"] == "funasr"
    return R.success(
        data={
            "transcriber_type": cfg["transcriber_type"],
            "fallback_type": cfg["fallback_type"],
            "credential_errors": {eng: credential_error(eng) for eng in PAID_TRANSCRIBER_TYPES},
            "hotwords": cfg["hotwords"],
            "available_types": AVAILABLE_TRANSCRIBER_TYPES,
            "cuda_available": cuda["cuda_available"],
            "gpu_name": cuda["gpu_name"],
            "funasr_ready": is_funasr_downloaded() if check_funasr else False,
            "whisper_model_size": "",
            "whisper_model_sizes": [],
            "mlx_whisper_available": False,
        }
    )


@router.post("/transcriber_config")
def update_transcriber_config(data: TranscriberConfigRequest):
    for engine_name in (data.transcriber_type, data.fallback_type):
        if engine_name in PAID_TRANSCRIBER_TYPES:
            err = credential_error(engine_name)
            if err:
                return R.error(msg=err, code=400)
    try:
        updated = transcriber_config_manager.update_config(
            transcriber_type=data.transcriber_type,
            fallback_type=data.fallback_type,
            hotwords=data.hotwords,
            whisper_model_size=data.whisper_model_size,
        )
    except ValueError as exc:
        return R.error(msg=exc, code=400)
    return R.success(data=updated)


@router.get("/proxy_config")
def get_proxy_config():
    mgr = ProxyConfigManager()
    cfg = mgr.get_config()
    return R.success(data={**cfg, "effective": mgr.get_proxy_url() or ""})


@router.post("/proxy_config")
def update_proxy_config(data: ProxyConfigRequest):
    mgr = ProxyConfigManager()
    cfg = mgr.update_config(enabled=data.enabled, url=data.url)
    return R.success(data={**cfg, "effective": mgr.get_proxy_url() or ""})


@router.get("/transcriber_models_status")
def get_transcriber_models_status():
    downloaded = is_funasr_downloaded()
    cuda = get_cuda_info()
    row = dl_state.status_row(FUNASR_MODEL_NAME, downloaded, key=FUNASR_DOWNLOAD_KEY)
    funasr_status = {
        "model_size": row["model_size"],
        "downloaded": row["downloaded"],
        "downloading": row["downloading"],
        "failed": row["failed"],
        "error": row.get("error"),
        "device": "cuda" if cuda["cuda_available"] else "cpu",
        "gpu_name": cuda["gpu_name"],
    }
    return R.success(
        data={
            "funasr": funasr_status,
            "whisper": [],
            "mlx_whisper": [],
            "mlx_available": False,
        }
    )


def _friendly_download_error(exc: Exception) -> str:
    raw = str(exc)
    if any(marker in raw.lower() for marker in _NETWORK_ERROR_MARKERS):
        return f"{raw}\n——无法连接 ModelScope 模型仓库。请检查网络连接或全局代理配置后重试。"
    return raw


def _do_download_funasr() -> None:
    try:
        dl_state.mark_downloading(FUNASR_DOWNLOAD_KEY)
        try:
            proxy = ProxyConfigManager().apply_to_env()
            if proxy:
                logger.info("FunASR 模型下载已应用全局代理: %s", proxy)
        except Exception:
            pass

        if is_funasr_downloaded():
            dl_state.mark_done(FUNASR_DOWNLOAD_KEY)
            return

        logger.info("开始后台拉取 FunASR 本地中文转写模型组件")
        download_funasr_models()
        dl_state.mark_done(FUNASR_DOWNLOAD_KEY)
        logger.info("FunASR 本地中文转写模型下载完成")
    except Exception as exc:
        logger.error("FunASR 模型下载失败: %s", exc)
        dl_state.mark_failed(FUNASR_DOWNLOAD_KEY, _friendly_download_error(exc))


@router.post("/transcriber_download")
def download_transcriber_model(data: ModelDownloadRequest, background_tasks: BackgroundTasks):
    if data.transcriber_type != "funasr":
        return R.error(msg=f"仅支持下载 FunASR 本地模型，不支持: {data.transcriber_type}")
    if dl_state.is_downloading(FUNASR_DOWNLOAD_KEY):
        return R.success(msg="FunASR 模型正在下载中")
    if is_funasr_downloaded():
        dl_state.mark_done(FUNASR_DOWNLOAD_KEY)
        return R.success(msg="FunASR 模型已下载就绪")

    background_tasks.add_task(_do_download_funasr)
    return R.success(msg="FunASR 模型下载已开始")


@router.get("/sys_health")
async def sys_health():
    return await run_in_threadpool(_health_report)


def _health_report():
    ffmpeg_state = "ok"
    try:
        ensure_ffmpeg_or_raise()
    except Exception:
        ffmpeg_state = "missing"

    db_state = "ok"
    try:
        from sqlalchemy import text

        from app.db.engine import engine

        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        db_state = "error"

    asr_info: dict[str, Any] = {
        "size": None,
        "type": None,
        "downloaded": False,
        "checked": False,
    }
    try:
        cfg = transcriber_config_manager.get_config()
        ttype = cfg["transcriber_type"]
        asr_info["type"] = ttype
        asr_info["size"] = FUNASR_MODEL_NAME if ttype == "funasr" else ""
        if ttype == "funasr":
            asr_info["downloaded"] = is_funasr_downloaded()
            asr_info["checked"] = True
    except Exception:
        pass

    return R.success(
        data={
            "backend": "ok",
            "ffmpeg": ffmpeg_state,
            "db": db_state,
            "funasr_model": asr_info,
            "transcriber": asr_info,
        }
    )


@router.get("/sys_check")
async def sys_check():
    return R.success()


@router.get("/deploy_status")
async def deploy_status():
    return await run_in_threadpool(_deployment_report)


def _deployment_report():
    cuda_raw = get_cuda_info()
    cuda_info = {
        "available": cuda_raw["cuda_available"],
        "torch_installed": cuda_raw["torch_installed"],
        "version": cuda_raw["cuda_version"],
        "gpu_name": cuda_raw["gpu_name"],
    }

    try:
        cfg = transcriber_config_manager.get_config()
        ttype = cfg["transcriber_type"]
        asr_info: dict[str, Any] = {
            "model_size": FUNASR_MODEL_NAME if ttype == "funasr" else "",
            "transcriber_type": ttype,
            "downloaded": is_funasr_downloaded() if ttype == "funasr" else False,
        }
    except Exception:
        asr_info = {
            "model_size": None,
            "transcriber_type": None,
            "downloaded": False,
        }

    try:
        ensure_ffmpeg_or_raise()
        ffmpeg_ok = True
    except Exception:
        ffmpeg_ok = False

    return R.success(
        data={
            "backend": {
                "status": "running",
                "port": int(os.getenv("BACKEND_PORT", "8483")),
            },
            "cuda": cuda_info,
            "funasr": asr_info,
            "transcriber": asr_info,
            "ffmpeg": {"available": ffmpeg_ok},
        }
    )


@router.get("/note_styles")
def get_note_styles():
    return R.success(data=NoteStyleConfigManager().list_all())


@router.post("/note_styles/default")
def set_default_note_style(data: NoteStyleDefaultRequest):
    try:
        default_style = NoteStyleConfigManager().set_default_style(data.style)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    return R.success(data={"default_style": default_style})


@router.post("/note_styles/custom")
def create_custom_note_style(data: NoteStyleCustomCreateRequest):
    mgr = NoteStyleConfigManager()
    try:
        created = mgr.create_custom_style(
            name=data.name,
            prompt=data.prompt,
            description=data.description or "",
        )
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    return R.success(data={"item": created, **mgr.list_all()})


@router.put("/note_styles/custom/{style_id}")
def update_custom_note_style(style_id: str, data: NoteStyleCustomUpdateRequest):
    mgr = NoteStyleConfigManager()
    try:
        updated = mgr.update_custom_style(
            style_id=style_id,
            name=data.name,
            prompt=data.prompt,
            description=data.description,
        )
    except KeyError as exc:
        detail = exc.args[0] if exc.args else str(exc)
        return R.error(msg=str(detail), code=404)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    return R.success(data={"item": updated, **mgr.list_all()})


@router.delete("/note_styles/custom/{style_id}")
def delete_custom_note_style(style_id: str):
    mgr = NoteStyleConfigManager()
    try:
        mgr.delete_custom_style(style_id)
    except KeyError as exc:
        detail = exc.args[0] if exc.args else str(exc)
        return R.error(msg=str(detail), code=404)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    return R.success(data={"deleted_id": style_id, **mgr.list_all()})
