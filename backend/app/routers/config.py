import os
from typing import Optional

from fastapi import APIRouter, BackgroundTasks
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.services.cookie_manager import CookieConfigManager
from app.services.transcriber_config_manager import PAID_TRANSCRIBER_TYPES, TranscriberConfigManager
from app.transcriber.online import credential_error
from app.transcriber import model_download_state as dl_state
from app.transcriber.funasr_transcriber import (
    FUNASR_DOWNLOAD_KEY,
    FUNASR_MODEL_NAME,
    download_funasr_models,
    get_cuda_info,
    is_funasr_downloaded,
)
from app.utils.logger import get_logger
from app.utils.response import ResponseWrapper as R
from ffmpeg_helper import ensure_ffmpeg_or_raise

logger = get_logger(__name__)

router = APIRouter()
cookie_manager = CookieConfigManager()
transcriber_config_manager = TranscriberConfigManager()


class CookieUpdateRequest(BaseModel):
    platform: str
    cookie: str


@router.get("/get_downloader_cookie/{platform}")
def get_cookie(platform: str):
    cookie = cookie_manager.get(platform)
    if not cookie:
        return R.success(msg="未找到Cookies")
    return R.success(
        data={"platform": platform, "cookie": cookie}
    )


@router.post("/update_downloader_cookie")
def update_cookie(data: CookieUpdateRequest):
    cookie_manager.set(data.platform, data.cookie)
    return R.success()


class TranscriberConfigRequest(BaseModel):
    transcriber_type: str
    fallback_type: Optional[str] = None
    hotwords: Optional[str] = None
    whisper_model_size: Optional[str] = None


AVAILABLE_TRANSCRIBER_TYPES = [
    {"value": "bcut", "label": "必剪（在线）"},
    {"value": "aliyun", "label": "阿里云百炼（在线）"},
    {"value": "groq", "label": "Groq（在线）"},
    {"value": "funasr", "label": "FunASR（本地）"},
]


@router.get("/transcriber_config")
def get_transcriber_config():
    config = transcriber_config_manager.get_config()
    local = config["transcriber_type"] == "funasr"
    cuda_info = get_cuda_info() if local else {"cuda_available": False, "gpu_name": None}
    return R.success(
        data={
            "transcriber_type": config["transcriber_type"],
            "fallback_type": config["fallback_type"],
            "credential_errors": {engine: credential_error(engine) for engine in PAID_TRANSCRIBER_TYPES},
            "hotwords": config["hotwords"],
            "available_types": AVAILABLE_TRANSCRIBER_TYPES,
            "cuda_available": cuda_info["cuda_available"],
            "gpu_name": cuda_info["gpu_name"],
            "funasr_ready": is_funasr_downloaded() if local or config["fallback_type"] == "funasr" else False,
            "whisper_model_size": "",
            "whisper_model_sizes": [],
            "mlx_whisper_available": False,
        }
    )


@router.post("/transcriber_config")
def update_transcriber_config(data: TranscriberConfigRequest):
    for engine in (data.transcriber_type, data.fallback_type):
        if engine in PAID_TRANSCRIBER_TYPES:
            error = credential_error(engine)
            if error:
                return R.error(msg=error, code=400)
    try:
        config = transcriber_config_manager.update_config(
            transcriber_type=data.transcriber_type,
            fallback_type=data.fallback_type,
            hotwords=data.hotwords,
            whisper_model_size=data.whisper_model_size,
        )
    except ValueError as exc:
        return R.error(msg=exc, code=400)
    return R.success(data=config)


# ---- 全局代理配置（作用于 LLM API + 转写 API + yt-dlp 下载）----


class ProxyConfigRequest(BaseModel):
    enabled: bool
    url: Optional[str] = None


@router.get("/proxy_config")
def get_proxy_config():
    from app.services.proxy_config_manager import ProxyConfigManager

    mgr = ProxyConfigManager()
    cfg = mgr.get_config()
    return R.success(
        data={
            **cfg,
            "effective": mgr.get_proxy_url() or "",
        }
    )


@router.post("/proxy_config")
def update_proxy_config(data: ProxyConfigRequest):
    from app.services.proxy_config_manager import ProxyConfigManager

    mgr = ProxyConfigManager()
    cfg = mgr.update_config(enabled=data.enabled, url=data.url)
    return R.success(
        data={
            **cfg,
            "effective": mgr.get_proxy_url() or "",
        }
    )


# ---- FunASR 本地模型下载状态 & 下载触发 ----


@router.get("/transcriber_models_status")
def get_transcriber_models_status():
    """返回本地 FunASR 模型下载状态与 GPU 硬件信息。"""
    downloaded = is_funasr_downloaded()
    cuda_info = get_cuda_info()
    row = dl_state.status_row(FUNASR_MODEL_NAME, downloaded, key=FUNASR_DOWNLOAD_KEY)

    funasr_status = {
        "model_size": row["model_size"],
        "downloaded": row["downloaded"],
        "downloading": row["downloading"],
        "failed": row["failed"],
        "error": row.get("error"),
        "device": "cuda" if cuda_info["cuda_available"] else "cpu",
        "gpu_name": cuda_info["gpu_name"],
    }

    return R.success(
        data={
            "funasr": funasr_status,
            "whisper": [],
            "mlx_whisper": [],
            "mlx_available": False,
        }
    )


class ModelDownloadRequest(BaseModel):
    transcriber_type: str = "funasr"
    model_size: str = FUNASR_MODEL_NAME


def _friendly_download_error(e: Exception) -> str:
    """将模型下载网络报错翻译为可读提示。"""
    raw = str(e)
    lowered = raw.lower()
    network_markers = (
        "couldn't connect",
        "connection error",
        "connecttimeout",
        "read timed out",
        "max retries exceeded",
        "failed to establish",
        "name or service not known",
        "temporary failure in name resolution",
    )
    if any(m in lowered for m in network_markers):
        return (
            f"{raw}\n"
            "——无法连接 ModelScope 模型仓库。请检查网络连接或全局代理配置后重试。"
        )
    return raw


def _do_download_funasr() -> None:
    """后台下载 FunASR 3 件套中文模型（SeACo-Paraformer + FSMN-VAD + CT-Punc）。"""
    try:
        dl_state.mark_downloading(FUNASR_DOWNLOAD_KEY)
        try:
            from app.services.proxy_config_manager import ProxyConfigManager

            proxy = ProxyConfigManager().apply_to_env()
            if proxy:
                logger.info(f"FunASR 模型下载检测到全局代理: {proxy}")
        except Exception:
            pass

        if is_funasr_downloaded():
            dl_state.mark_done(FUNASR_DOWNLOAD_KEY)
            return

        logger.info("开始后台下载 FunASR 3 件套中文模型")
        download_funasr_models()
        logger.info("FunASR 3 件套中文模型下载完成")
        dl_state.mark_done(FUNASR_DOWNLOAD_KEY)
    except Exception as e:
        msg = _friendly_download_error(e)
        logger.error(f"FunASR 模型下载失败: {e}")
        dl_state.mark_failed(FUNASR_DOWNLOAD_KEY, msg)


@router.post("/transcriber_download")
def download_transcriber_model(
    data: ModelDownloadRequest, background_tasks: BackgroundTasks
):
    """触发后台下载本地 FunASR 模型。"""
    if data.transcriber_type != "funasr":
        return R.error(
            msg=f"仅支持下载 FunASR 本地模型，不支持: {data.transcriber_type}"
        )

    if dl_state.is_downloading(FUNASR_DOWNLOAD_KEY):
        return R.success(msg="FunASR 模型正在下载中")

    if is_funasr_downloaded():
        dl_state.mark_done(FUNASR_DOWNLOAD_KEY)
        return R.success(msg="FunASR 模型已下载就绪")

    background_tasks.add_task(_do_download_funasr)
    return R.success(msg="FunASR 模型下载已开始")


@router.get("/sys_health")
async def sys_health():
    """结构化健康状态——任何子项异常都不应让整个 endpoint 5xx。"""
    return await run_in_threadpool(_health_report)


def _health_report():
    ffmpeg_status = "ok"
    try:
        ensure_ffmpeg_or_raise()
    except Exception:
        ffmpeg_status = "missing"

    db_status = "ok"
    try:
        from sqlalchemy import text
        from app.db.engine import engine

        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        db_status = "error"

    funasr_info: dict = {
        "size": None,
        "type": None,
        "downloaded": False,
        "checked": False,
    }
    try:
        cfg = transcriber_config_manager.get_config()
        ttype = cfg["transcriber_type"]
        funasr_info["type"] = ttype
        funasr_info["size"] = FUNASR_MODEL_NAME if ttype == "funasr" else ""
        if ttype == "funasr":
            funasr_info["downloaded"] = is_funasr_downloaded()
            funasr_info["checked"] = True
    except Exception:
        pass

    return R.success(
        data={
            "backend": "ok",
            "ffmpeg": ffmpeg_status,
            "db": db_status,
            "funasr_model": funasr_info,
            "transcriber": funasr_info,
        }
    )


@router.get("/sys_check")
async def sys_check():
    """轻量存活判定：后端进程能响应这个 endpoint 就算「起来了」，不查外部依赖。"""
    return R.success()


@router.get("/deploy_status")
async def deploy_status():
    """返回部署监控所需的所有状态信息。"""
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
        transcriber_cfg = transcriber_config_manager.get_config()
        ttype = transcriber_cfg["transcriber_type"]
        downloaded = is_funasr_downloaded() if ttype == "funasr" else False
        funasr_info = {
            "model_size": FUNASR_MODEL_NAME if ttype == "funasr" else "",
            "transcriber_type": ttype,
            "downloaded": downloaded,
        }
    except Exception:
        funasr_info = {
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
                "port": int(os.getenv("BACKEND_PORT", 8483)),
            },
            "cuda": cuda_info,
            "funasr": funasr_info,
            "transcriber": funasr_info,
            "ffmpeg": {"available": ffmpeg_ok},
        }
    )


# ---- 笔记风格库与自定义风格管理（持久化到 config/note_styles.json）----


class NoteStyleDefaultRequest(BaseModel):
    style: str


class NoteStyleCustomCreateRequest(BaseModel):
    name: str
    description: Optional[str] = ""
    prompt: str


class NoteStyleCustomUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    prompt: Optional[str] = None


@router.get("/note_styles")
def get_note_styles():
    """获取默认风格、全部内置风格与用户自定义风格。"""
    from app.services.note_style_manager import NoteStyleConfigManager

    mgr = NoteStyleConfigManager()
    return R.success(data=mgr.list_all())


@router.post("/note_styles/default")
def set_default_note_style(data: NoteStyleDefaultRequest):
    """设置默认笔记风格（内置或自定义风格均可）。"""
    from app.services.note_style_manager import NoteStyleConfigManager

    mgr = NoteStyleConfigManager()
    try:
        default_style = mgr.set_default_style(data.style)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    return R.success(data={"default_style": default_style})


@router.post("/note_styles/custom")
def create_custom_note_style(data: NoteStyleCustomCreateRequest):
    """新增自定义笔记风格并返回新条目与刷新后的完整列表。"""
    from app.services.note_style_manager import NoteStyleConfigManager

    mgr = NoteStyleConfigManager()
    try:
        item = mgr.create_custom_style(
            name=data.name,
            prompt=data.prompt,
            description=data.description or "",
        )
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    return R.success(data={"item": item, **mgr.list_all()})


@router.put("/note_styles/custom/{style_id}")
def update_custom_note_style(style_id: str, data: NoteStyleCustomUpdateRequest):
    """更新指定自定义笔记风格并返回更新后的条目与完整列表。"""
    from app.services.note_style_manager import NoteStyleConfigManager

    mgr = NoteStyleConfigManager()
    try:
        item = mgr.update_custom_style(
            style_id=style_id,
            name=data.name,
            prompt=data.prompt,
            description=data.description,
        )
    except KeyError as exc:
        msg = exc.args[0] if exc.args else str(exc)
        return R.error(msg=str(msg), code=404)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    return R.success(data={"item": item, **mgr.list_all()})


@router.delete("/note_styles/custom/{style_id}")
def delete_custom_note_style(style_id: str):
    """删除指定自定义风格（若为默认风格则回退为 detailed）并返回刷新后的完整列表。"""
    from app.services.note_style_manager import NoteStyleConfigManager

    mgr = NoteStyleConfigManager()
    try:
        mgr.delete_custom_style(style_id)
    except KeyError as exc:
        msg = exc.args[0] if exc.args else str(exc)
        return R.error(msg=str(msg), code=404)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    return R.success(data={"deleted_id": style_id, **mgr.list_all()})
