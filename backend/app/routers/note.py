# app/routers/note.py
import json
import os
import re
import shutil
import uuid
from pydantic_core import from_json
from pathlib import Path
from typing import List, Optional, Literal
from urllib.parse import unquote, urlparse

from fastapi import APIRouter, HTTPException, BackgroundTasks, UploadFile, File, Form, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from dataclasses import asdict

from app.enmus.exception import NoteErrorEnum
from app.enmus.note_enums import DownloadQuality
from app.exceptions.note import NoteError
from app.db.library_dao import delete_by_source, get_note, get_note_metadata, set_note_status, upsert_note, upsert_notes
from app.services.note import NoteGenerator, infer_initial_content_kind, is_known_gallery_or_article_url, logger
from app.services.task_serial_executor import DEFAULT_BATCH_CONCURRENCY, MAX_TASK_WORKERS, task_serial_executor
from app.services.task_status import update_status
from app.utils.atomic_file import atomic_json
from app.utils.note_helper import parse_for_response
from app.utils.response import ResponseWrapper as R
from app.utils.task_locks import task_submission_lock, visual_lock
from app.utils.url_parser import normalize_video_url, resolve_video_source
from app.utils.douyin_url import normalize_douyin_url
from app.validators.video_url_validator import is_supported_video_url
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
import httpx
from app.enmus.task_status_enums import TaskStatus

# from app.services.downloader import download_raw_audio
# from app.services.whisperer import transcribe_audio

router = APIRouter()


class RecordRequest(BaseModel):
    video_id: str
    platform: str


class VideoRequest(BaseModel):
    video_url: str
    platform: str = ""
    quality: DownloadQuality
    screenshot: Optional[bool] = False
    link: Optional[bool] = False
    model_name: str
    provider_id: str
    task_id: Optional[str] = None
    format: Optional[list] = []
    style: Optional[str] = None
    extras: Optional[str]=None
    group_id: Optional[str] = None
    video_understanding: Optional[bool] = False
    image_recognition: bool = False
    visual_mode: Literal['keyframes', 'agent-clips'] = 'keyframes'
    visual_public_upload_consent: bool = False
    video_interval: Optional[int] = 0
    grid_size: Optional[list] = []
    section: Optional[str] = None
    # 客户端（如浏览器插件）已经在用户浏览器里抓到字幕，直接传给后端复用，
    # 跳过 download_subtitles 和音频转写。形如：
    #   {"language": "zh", "full_text": "...", "segments": [{"start","end","text"}, ...]}
    prefetched_transcript: Optional[dict] = None

    @model_validator(mode="before")
    @classmethod
    def normalize_url(cls, data):
        # 支持直接粘贴 App 分享文案、短链、跳转包装链接，自动规范化并推断平台
        if isinstance(data, dict) and data.get("video_url"):
            data = dict(data)
            raw_url = str(data["video_url"]).strip()
            platform = str(data.get("platform") or "").strip().lower()
            is_local_prefix = raw_url.startswith(("/uploads/", "/media/"))
            if is_local_prefix and not platform:
                platform = "local"
                data["platform"] = "local"
            if platform == "local":
                data["platform"] = "local"
                data["video_url"] = raw_url
                from app.downloaders.local_downloader import AUDIO_SUFFIXES
                if Path(raw_url).suffix.lower() in AUDIO_SUFFIXES:
                    data.update(image_recognition=False, screenshot=False, video_understanding=False)
            elif not is_local_prefix:
                resolved_url = raw_url
                try:
                    from app.utils.link_router import resolve_link
                    info = resolve_link(raw_url)
                    resolved_url = info.get("canonical_url") or info.get("url") or raw_url
                    inferred_platform = info.get("platform") or ""
                    if (not platform or platform in ("auto", "generic")) and inferred_platform:
                        platform = inferred_platform
                        data["platform"] = platform
                except ValueError:
                    pass
                if platform == "bilibili":
                    resolved_url = normalize_video_url(resolved_url)
                elif platform == "douyin":
                    resolved_url = normalize_douyin_url(resolved_url)
                data["video_url"] = resolved_url
        return data

    @field_validator("section")
    @classmethod
    def validate_section(cls, v):
        if v is None:
            return None
        cleaned = str(v).strip()
        if not cleaned:
            return None
        from app.utils.link_router import parse_section
        parse_section(cleaned)
        return cleaned

    @field_validator("video_url")
    def validate_supported_url(cls, v):
        url = str(v)
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https"):
            # 是网络链接，继续用原有平台校验
            if not is_supported_video_url(url):
                raise NoteError(code=NoteErrorEnum.PLATFORM_NOT_SUPPORTED.code,
                                message=NoteErrorEnum.PLATFORM_NOT_SUPPORTED.message)

        return v

    @model_validator(mode="after")
    def validate_local_path(self):
        platform = (self.platform or "").strip().lower()
        url = (self.video_url or "").strip()
        if not url:
            raise ValueError("请提供有效的链接或本地媒体文件")
        if platform == "local" or url.startswith(("/uploads/", "/media/")):
            if not url or "\x00" in url:
                raise ValueError("本地媒体路径不能为空或包含非法字符")
            if url.startswith(("/uploads/", "/media/")):
                if "\\" in url:
                    raise ValueError("非法的本地路径：禁止路径穿越")
                parsed_path = unquote(urlparse(url).path)
                if "\\" in parsed_path or "\x00" in parsed_path:
                    raise ValueError("非法的本地路径：禁止路径穿越")
                prefix = "/uploads/" if parsed_path.startswith("/uploads/") else "/media/"
                rel = parsed_path[len(prefix):] if parsed_path.startswith(prefix) else ""
                segments = [seg for seg in rel.split("/") if seg]
                if not segments or any(seg == ".." for seg in segments):
                    raise ValueError("非法的本地路径：禁止路径穿越或空路径")
            else:
                parsed = urlparse(url)
                if parsed.scheme.lower() in ("http", "https"):
                    raise ValueError("本地模式仅支持 /uploads/、/media/ 或本地文件路径")
                unquoted = unquote(url)
                if "\x00" in unquoted or any(part == ".." for part in re.split(r"[/\\]", unquoted)):
                    raise ValueError("非法的本地路径：禁止路径穿越")
        elif urlparse(url).scheme.lower() not in ("http", "https"):
            raise ValueError("请输入有效的 HTTP 或 HTTPS 链接")
        return self


class BatchItem(BaseModel):
    video_url: str
    title: Optional[str] = None


class BatchRequest(BaseModel):
    items: List[BatchItem]
    platform: str = "bilibili"
    quality: DownloadQuality = DownloadQuality.medium
    model_name: str
    provider_id: str
    style: Optional[str] = "detailed"
    format: Optional[list] = []
    group_id: Optional[str] = None
    batch_concurrency: int = Field(default=DEFAULT_BATCH_CONCURRENCY, ge=1, le=MAX_TASK_WORKERS)
    image_recognition: bool = False
    visual_mode: Literal['keyframes', 'agent-clips'] = 'keyframes'
    visual_public_upload_consent: bool = False


PROJECT_ROOT = Path(__file__).resolve().parents[2]
NOTE_OUTPUT_DIR = os.getenv("NOTE_OUTPUT_DIR", "note_results")
UPLOAD_DIR = str(PROJECT_ROOT / "uploads")
UPLOAD_CHUNK_SIZE = 1024 * 1024
ALLOWED_UPLOAD_SUFFIXES = frozenset({
    ".mp4", ".mkv", ".webm", ".mov", ".flv",
    ".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg",
    ".jpg", ".jpeg", ".png", ".webp",
})
ALLOWED_IMAGE_UPLOAD_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|#%\x00-\x1f]+')


def _sanitize_upload_filename(raw_filename: Optional[str]) -> tuple[str, str]:
    """清理上传文件名、校验扩展名，并添加 8 位 UUID 前缀避免冲突。"""
    raw = (raw_filename or "").replace("\x00", "").strip()
    original_name = raw.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not original_name:
        raise ValueError("文件名不能为空")
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_SUFFIXES:
        allowed_text = "、".join(sorted(ALLOWED_UPLOAD_SUFFIXES))
        raise ValueError(f"不支持的文件格式（{ext or '无后缀'}），仅支持：{allowed_text}")

    stem = Path(original_name).stem
    stem = _UNSAFE_FILENAME_RE.sub("_", stem).replace("..", "_")
    stem = re.sub(r"\s+", "_", stem).strip("._ ")
    if not stem:
        stem = "media"
    stem = stem[:80]
    safe_name = f"{uuid.uuid4().hex[:8]}_{stem}{ext}"
    return original_name, safe_name


def _persist_prefetched_transcript(task_id: str, transcript: dict, section: Optional[str] = None) -> None:
    """把客户端预取的字幕写到 NoteGenerator 期望的转写缓存文件里。

    NoteGenerator.generate 会优先读 <task_id>_transcript.json，命中即跳过 download_subtitles
    与音频转写流程。要求字段：language(可空)/full_text/segments[{start,end,text}]
    """
    segments = transcript.get("segments") or []
    cleaned_segments = []
    for s in segments:
        text = (s.get("text") or "").strip()
        if not text:
            continue
        cleaned_segments.append({
            "start": float(s.get("start", 0)),
            "end": float(s.get("end", 0)),
            "text": text,
        })
    if not cleaned_segments:
        raise ValueError("prefetched_transcript 没有可用的 segments")

    full_text = transcript.get("full_text") or " ".join(s["text"] for s in cleaned_segments)
    payload = {
        "language": transcript.get("language") or "zh",
        "full_text": full_text,
        "segments": cleaned_segments,
    }
    if section:
        from app.models.transcriber_model import TranscriptResult, TranscriptSegment
        from app.services.note import _slice_transcript_by_section
        source = TranscriptResult(payload["language"], full_text, [TranscriptSegment(**s) for s in cleaned_segments])
        clip = _slice_transcript_by_section(source, section)
        if not clip:
            raise ValueError("预取字幕没有覆盖所选时间段")
        payload = asdict(clip)

    os.makedirs(NOTE_OUTPUT_DIR, exist_ok=True)
    target = os.path.join(NOTE_OUTPUT_DIR, f"{task_id}_transcript.json")
    atomic_json(Path(target), payload)
    logger.info(f"已写入客户端预取字幕缓存: {target} ({len(payload['segments'])} 段)")


def run_note_task(task_id: str, video_url: str, platform: str, quality: DownloadQuality,
                  link: bool = False, screenshot: bool = False, model_name: str = None, provider_id: str = None,
                  _format: list = None, style: str = None, extras: str = None, video_understanding: bool = False,
                  video_interval=0, grid_size=[], executor=None, image_recognition=False,
                  visual_mode='keyframes', visual_public_upload_consent=False,
                  section: Optional[str] = None,
                  ):

    if not model_name or not provider_id:
        raise HTTPException(status_code=400, detail="请选择模型和提供者")

    request_data = VideoRequest(
        task_id=task_id, video_url=video_url, platform=platform, quality=quality,
        link=link, screenshot=screenshot, model_name=model_name, provider_id=provider_id,
        format=_format, style=style, extras=extras, video_understanding=video_understanding,
        video_interval=video_interval, grid_size=grid_size,
        image_recognition=image_recognition,
        visual_mode=visual_mode, visual_public_upload_consent=visual_public_upload_consent,
        section=section,
    )
    _save_request(request_data)
    (executor or task_serial_executor).run(_execute_note_task, request_data)


def _save_request(job: VideoRequest) -> None:
    path = Path(NOTE_OUTPUT_DIR) / f"{job.task_id}.request.json"
    atomic_json(path, job.model_dump(mode="json", exclude={"prefetched_transcript"}))


def _execute_note_task(job: VideoRequest):
    task_id = job.task_id
    try:
        options = job.model_dump(exclude={"prefetched_transcript", "group_id"})
        options["_format"] = options.pop("format")
        note = NoteGenerator().generate(**options)
    except Exception as exc:
        logger.exception("任务启动失败 (task_id=%s)", task_id)
        try:
            update_status(task_id, TaskStatus.FAILED, message=str(exc), output_dir=NOTE_OUTPUT_DIR)
        finally:
            set_note_status(task_id, TaskStatus.FAILED.value)
        return
    if not note or not note.markdown:
        return  # generate 已记录具体原因
    from app.services.vector_store import refresh_index
    refresh_index(task_id)


@router.post('/delete_task')
def delete_task(data: RecordRequest):
    try:
        delete_by_source(data.video_id, data.platform)
        return R.success(msg='删除成功')
    except LookupError as exc:
        return R.error(msg=exc, code=404)
    except ValueError as exc:
        return R.error(msg=exc, code=409)
    except Exception as e:
        return R.error(msg=e)


def _copy_upload(file: UploadFile, destination: Path) -> int:
    """在线程池中分块写入，避免文件还在上传时被媒体扫描或音视频处理读到。"""
    tmp = destination.with_name(f".{uuid.uuid4().hex}.part")
    try:
        with tmp.open("xb") as stream:
            shutil.copyfileobj(file.file, stream, length=UPLOAD_CHUNK_SIZE)
            size = stream.tell()
        if size == 0:
            raise ValueError("上传文件为空，请重新选择。")
        tmp.replace(destination)
        return size
    finally:
        tmp.unlink(missing_ok=True)


@router.post("/upload")
def upload(file: UploadFile = File(...)):
    try:
        original_name, safe_name = _sanitize_upload_filename(file.filename)
        upload_root = Path(UPLOAD_DIR).resolve()
        upload_root.mkdir(parents=True, exist_ok=True)
        file_location = (upload_root / safe_name).resolve()
        if not file_location.is_relative_to(upload_root):
            raise ValueError("非法的文件保存路径")
        total_bytes = _copy_upload(file, file_location)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    finally:
        file.file.close()

    return R.success({
        "url": f"/uploads/{safe_name}",
        "filename": safe_name,
        "original_name": original_name,
        "size": total_bytes,
    })


@router.post("/upload_gallery")
def upload_gallery(
    files: List[UploadFile] = File(...),
    title: Optional[str] = Form(default=None),
):
    """按上传顺序保存课件图片，整批写入后再发布图集清单。"""
    try:
        if not files or len(files) > 40:
            raise ValueError("请选择 1 到 40 张图片")
        names = [_sanitize_upload_filename(file.filename) for file in files]
        for original_name, safe_name in names:
            if Path(safe_name).suffix.lower() not in ALLOWED_IMAGE_UPLOAD_SUFFIXES:
                raise ValueError(f"多图上传仅支持 JPG / PNG / WebP 图片（检测到 {original_name}）")

        upload_root = Path(UPLOAD_DIR).resolve()
        batch_id = uuid.uuid4().hex[:10]
        batch_dir = (upload_root / "galleries" / batch_id).resolve()
        if not batch_dir.is_relative_to(upload_root):
            raise ValueError("非法的文件保存路径")
        batch_dir.mkdir(parents=True, exist_ok=False)
        saved = []
        total_bytes = 0
        try:
            for idx, (file, (_, safe_name)) in enumerate(zip(files, names), start=1):
                dest = batch_dir / f"{idx:02d}_{safe_name}"
                total_bytes += _copy_upload(file, dest)
                saved.append(dest)
            saved_urls = [f"/uploads/galleries/{batch_id}/{dest.name}" for dest in saved]
            first_stem = Path(names[0][0]).stem.strip() or "本地图文素材"
            clean_title = (title or "").strip() or (
                f"{first_stem}（共{len(saved)}张）" if len(saved) > 1 else first_stem
            )
            manifest_name = f"{batch_id}.gallery.json"
            atomic_json(batch_dir.parent / manifest_name, {
                "batch_id": batch_id, "title": clean_title, "images": saved_urls,
            })
        except Exception:
            for dest in saved:
                dest.unlink(missing_ok=True)
            batch_dir.rmdir()
            raise
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    finally:
        for file in files:
            file.file.close()

    return R.success({
        "url": f"/uploads/galleries/{manifest_name}",
        "title": clean_title,
        "count": len(saved_urls),
        "images": saved_urls,
        "size": total_bytes,
    })


@router.post("/generate_note")
def generate_note(data: VideoRequest, background_tasks: BackgroundTasks):
    try:
        initial_kind = infer_initial_content_kind(data.video_url, data.platform)
        if data.image_recognition:
            if data.visual_mode != 'keyframes':
                return R.error(msg='自动选段已停用，请使用智能识别。', code=400)
            if initial_kind != 'article':
                from app.services.visual_analysis import configuration
                visual_config = configuration()
                mode_ready = (visual_config.get('mode_ready') or {}).get(data.visual_mode, visual_config.get('ready', False))
                mode_missing = (visual_config.get('mode_missing') or {}).get(data.visual_mode, visual_config.get('missing', []))
                if not mode_ready:
                    return R.error(msg='画面识别缺少配置：' + '、'.join(mode_missing), code=400)
        # 就绪门禁：本地转写引擎（FunASR）必须等模型下载完才能跑视频，
        # 否则任务会卡在首次下载，用户只看到一个静默失败的任务。
        # 客户端已抓好字幕（prefetched_transcript）或明确为纯图文/公众号长文则不需要语音转写，跳过检查。
        if data.prefetched_transcript is None and not is_known_gallery_or_article_url(data.video_url, data.platform):
            from app.services.transcriber_config_manager import TranscriberConfigManager
            readiness = TranscriberConfigManager().is_model_ready()
            if not readiness["ready"]:
                logger.warning(f"拒绝 generate_note：{readiness['reason']}")
                return R.error(
                    msg=readiness["reason"],
                    code=300102,
                    data={
                        "reason": "transcriber_model_not_ready",
                        "transcriber_type": readiness["transcriber_type"],
                        "model_size": readiness["model_size"],
                        "downloading": readiness["downloading"],
                    },
                )

        if not data.model_name.strip() or not data.provider_id.strip():
            return R.error(msg="请选择模型和供应商", code=400)
        task_id = str(uuid.UUID(data.task_id)) if data.task_id else str(uuid.uuid4())
        job = data.model_copy(update={"task_id": task_id, "prefetched_transcript": None})
        job.video_url, video_id = resolve_video_source(data.video_url, data.platform)

        def stage_job():
            if data.prefetched_transcript is not None:
                _persist_prefetched_transcript(task_id, data.prefetched_transcript, section=data.section)
            _save_request(job)

        if data.task_id:
            with task_submission_lock:
                existing = get_note(task_id)
                status_path = Path(NOTE_OUTPUT_DIR) / f"{task_id}.status.json"
                status = existing and existing.get("status")
                if status_path.exists():
                    try:
                        status = from_json(status_path.read_bytes()).get("status") or status
                    except (ValueError, AttributeError):
                        pass
                if status == TaskStatus.SUCCESS.value and existing and not (existing.get("markdown") or existing.get("transcript")):
                    status = TaskStatus.FAILED.value
                if not existing or status not in (TaskStatus.FAILED.value, TaskStatus.PREPARED.value):
                    return R.error(msg="只有失败或待精写的任务可以重试；任务可能已经在队列中。", code=409)
                request_path = Path(NOTE_OUTPUT_DIR) / f"{task_id}.request.json"
                if request_path.exists():
                    previous = json.loads(request_path.read_text(encoding='utf-8'))
                    if previous['video_url'] not in (data.video_url, job.video_url):
                        return R.error(msg="重试请使用原视频链接；其他视频请新建任务。", code=400)
                    from app.utils.link_router import parse_section
                    if parse_section(previous.get("section")) != parse_section(data.section):
                        return R.error(msg="重试请保留原时间范围，更换范围请新建任务。", code=400)
                elif existing.get('video_id') != video_id:
                    return R.error(msg="视频链接与原任务不一致，请粘贴原视频分 P 链接。", code=400)
                stage_job()
                set_note_status(task_id, TaskStatus.PENDING.value)
                update_status(
                    task_id,
                    TaskStatus.PENDING,
                    message="已重新加入队列，将复用有效的原图、正文或音视频转写缓存。",
                    content_kind=initial_kind,
                )
        else:
            stage_job()
            update_status(task_id, TaskStatus.PENDING, content_kind=initial_kind)
            platform_labels = {
                "bilibili": "B 站",
                "douyin": "抖音",
                "xiaohongshu": "小红书",
                "wechat": "微信公众号",
                "youtube": "YouTube",
                "kuaishou": "快手",
                "x": "X",
                "tiktok": "TikTok",
                "hls": "HLS 流媒体",
                "direct": "媒体直链",
                "generic": "网页",
                "local": "本地",
            }
            platform_label = platform_labels.get(data.platform, data.platform or "媒体")
            placeholder_noun = "图文" if initial_kind in ("article", "gallery") else ("内容" if initial_kind is None else "视频")
            upsert_note(
                task_id,
                {
                    "video_id": video_id or task_id,
                    "title": f"正在解析 {platform_label} {placeholder_noun}…",
                    "platform": data.platform,
                    "status": TaskStatus.PENDING.value,
                    "group_id": data.group_id,
                },
            )

        background_tasks.add_task(task_serial_executor.run_async, _execute_note_task, job)
        return R.success({"task_id": task_id})
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        return R.error(msg=f"请检查任务参数或预取字幕。{exc}", code=400)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/generate_batch")
def generate_batch(data: BatchRequest, background_tasks: BackgroundTasks):
    """按 batch_concurrency 并发执行一批 B 站任务。"""
    if not data.items:
        return R.error(msg="批量列表为空")
    if not data.model_name.strip() or not data.provider_id.strip():
        return R.error(msg="请选择模型和供应商")

    if data.image_recognition:
        if data.visual_mode != 'keyframes':
            return R.error(msg='自动选段已停用，请使用智能识别。', code=400)
        from app.services.visual_analysis import configuration
        visual_config = configuration()
        mode_ready = (visual_config.get('mode_ready') or {}).get(data.visual_mode, visual_config.get('ready', False))
        mode_missing = (visual_config.get('mode_missing') or {}).get(data.visual_mode, visual_config.get('missing', []))
        if not mode_ready:
            return R.error(msg='画面识别缺少配置：' + '、'.join(mode_missing), code=400)

    # 与单任务一致：本地转写模型未就绪时拒绝批量，避免排队后全部失败
    from app.services.transcriber_config_manager import TranscriberConfigManager
    readiness = TranscriberConfigManager().is_model_ready()
    if not readiness["ready"]:
        return R.error(msg=readiness["reason"], code=300102)

    # 整批通过校验后再创建任务，避免无效链接留下永久排队的占位行。
    options = data.model_dump(exclude={"items", "batch_concurrency"})
    jobs = []
    rows = []
    for index, item in enumerate(data.items, 1):
        task_id = str(uuid.uuid4())
        try:
            job = VideoRequest(task_id=task_id, video_url=item.video_url, **options)
            job.video_url, video_id = resolve_video_source(job.video_url, job.platform)
        except (ValueError, NoteError) as exc:
            return R.error(msg=f"第 {index} 项链接无效，请检查后重试。{exc}", code=400)
        jobs.append(job)
        rows.append((task_id, {
            "video_id": video_id or task_id,
            "platform": job.platform,
            "title": (item.title or "").strip() or "正在解析 B 站视频…",
            "status": TaskStatus.PENDING.value,
            "group_id": data.group_id,
        }))

    for job in jobs:
        _save_request(job)
        update_status(job.task_id, TaskStatus.PENDING)
    upsert_notes(rows)
    task_ids = [job.task_id for job in jobs]

    concurrency = min(data.batch_concurrency, task_serial_executor.max_workers, len(jobs))
    background_tasks.add_task(
        task_serial_executor.run_batch, _execute_note_task, ((job,) for job in jobs), concurrency,
    )
    return R.success({
        "task_ids": task_ids,
        "count": len(task_ids),
        "concurrency": concurrency,
    })


@router.get("/task_retry_request/{task_id}")
def get_task_retry_request(task_id: uuid.UUID):
    request_path = Path(NOTE_OUTPUT_DIR) / f"{task_id}.request.json"
    if request_path.exists():
        return R.success(json.loads(request_path.read_text(encoding='utf-8')))
    return R.success(None)


def _resolve_task_content_meta(task_id: str, status_content: Optional[dict] = None, result_content: Optional[dict] = None) -> dict:
    """汇总任务的内容形态（content_kind / is_image_post / platform / source_url），供前端在执行中或失败时渲染专属图文步骤。"""
    content_kind = (status_content or {}).get("content_kind")
    platform = ""
    source_url = ""

    request_path = os.path.join(NOTE_OUTPUT_DIR, f"{task_id}.request.json")
    if os.path.exists(request_path):
        try:
            with open(request_path, "r", encoding="utf-8") as req_fp:
                req_data = json.load(req_fp)
            platform = str(req_data.get("platform") or "").strip()
            source_url = str(req_data.get("video_url") or "").strip()
        except Exception:
            pass

    if not content_kind and isinstance(result_content, dict):
        am = result_content.get("audio_meta")
        if isinstance(am, dict):
            platform = platform or str(am.get("platform") or "").strip()
            ri = am.get("raw_info") if isinstance(am.get("raw_info"), dict) else {}
            source_url = source_url or str(ri.get("source_url") or "").strip()
            if ri.get("is_image_post"):
                content_kind = str(ri.get("media_kind") or "gallery")
            elif ri.get("is_audio_only"):
                content_kind = "audio"
            elif am.get("video_id") or am.get("file_path"):
                content_kind = "video"

    if not content_kind:
        audio_cache_path = os.path.join(NOTE_OUTPUT_DIR, f"{task_id}_audio.json")
        if os.path.exists(audio_cache_path):
            try:
                with open(audio_cache_path, "r", encoding="utf-8") as afp:
                    am = json.load(afp)
                if isinstance(am, dict):
                    platform = platform or str(am.get("platform") or "").strip()
                    ri = am.get("raw_info") if isinstance(am.get("raw_info"), dict) else {}
                    source_url = source_url or str(ri.get("source_url") or "").strip()
                    if ri.get("is_image_post"):
                        content_kind = str(ri.get("media_kind") or "gallery")
                    elif ri.get("is_audio_only"):
                        content_kind = "audio"
                    elif am.get("video_id") or am.get("file_path"):
                        content_kind = "video"
            except Exception:
                pass

    if not content_kind and (source_url or platform):
        content_kind = infer_initial_content_kind(source_url, platform)

    return {
        "content_kind": content_kind,
        "is_image_post": content_kind in ("article", "gallery"),
        "platform": platform or None,
        "source_url": source_url or None,
    }


@router.get("/task_status/{task_id}")
def get_task_status(task_id: str):
    base = Path(NOTE_OUTPUT_DIR)
    status_path = base / f"{task_id}.status.json"
    result_path = base / f"{task_id}.json"
    try:
        current = from_json(status_path.read_bytes())
        if not isinstance(current, dict) or not current.get("status"):
            raise ValueError("invalid status")
    except FileNotFoundError:
        current = {}
    except (OSError, ValueError):
        current = {"status": TaskStatus.FAILED.value, "message": "任务进度文件无法读取，请重试。"}

    status = current.get("status")
    message = current.get("message", "")
    if status == TaskStatus.VISUAL_ANALYZING.value and visual_lock(task_id).locked():
        from app.services.visual_analysis import status as visual_status
        try:
            progress = visual_status(task_id)
            if progress.get("status") == "running":
                message = progress.get("message") or message
        except (OSError, ValueError):
            pass  # 画面进度暂不可读时仍返回主任务状态。
    result = None
    if status == TaskStatus.SUCCESS.value or not status:
        try:
            data = parse_for_response(result_path.read_bytes())
            if not isinstance(data, dict) or not (data.get("markdown") or data.get("transcript")):
                raise ValueError("invalid result")
            status = TaskStatus.SUCCESS.value
            result = {key: value for key, value in data.items() if key != "versions"}
        except FileNotFoundError:
            if not status:
                status = (get_note_metadata(task_id) or {}).get("status")
            if status == TaskStatus.SUCCESS.value:
                status, message = TaskStatus.FAILED.value, "笔记结果文件缺失，请重试原任务。"
            elif not status:
                status, message = TaskStatus.PENDING.value, "任务排队中"
        except (OSError, ValueError):
            status, message = TaskStatus.FAILED.value, "笔记结果文件无法读取，请重试原任务。"

    return R.success({
        "status": status,
        "message": message or ("任务失败" if status == TaskStatus.FAILED.value else ""),
        "logs": current.get("logs", []),
        "task_id": task_id,
        **({"result": result} if result is not None else {}),
        **_resolve_task_content_meta(task_id, current, result),
    })


@router.get("/image_proxy")
async def image_proxy(request: Request, url: str):
    headers = {
        "Referer": "https://www.bilibili.com/",
        "User-Agent": request.headers.get("User-Agent", ""),
    }

    if urlparse(url).scheme.lower() not in ("http", "https"):
        raise HTTPException(status_code=400, detail="图片链接无效")
    client = getattr(request.app.state, "image_client", None)
    local_client = client is None
    if local_client:
        client = httpx.AsyncClient(timeout=10.0)
    resp = None

    async def close():
        if resp is not None:
            await resp.aclose()
        if local_client:
            await client.aclose()

    try:
        # 复用连接，使用独立请求，避免沿用上个站点返回的 Cookie。
        resp = await client.send(httpx.Request("GET", url, headers=headers), stream=True)
        if resp.status_code != 200:
            raise HTTPException(status_code=resp.status_code, detail="图片获取失败")
        return StreamingResponse(
            resp.aiter_bytes(),
            media_type=resp.headers.get("Content-Type", "image/jpeg"),
            headers={"Cache-Control": "public, max-age=86400"},
            background=BackgroundTask(close),
        )
    except httpx.TimeoutException as exc:
        await close()
        raise HTTPException(status_code=504, detail="图片获取超时") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        await close()
        raise HTTPException(status_code=502, detail="图片获取失败") from exc
    except BaseException:
        await close()
        raise
