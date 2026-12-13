# app/routers/note.py
import json
import os
import re
import uuid
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional, Literal
from urllib.parse import unquote, urlparse

from fastapi import APIRouter, HTTPException, BackgroundTasks, UploadFile, File, Form
from pydantic import BaseModel, Field, validator, field_validator, model_validator
from dataclasses import asdict

from app.db.video_task_dao import get_task_by_video
from app.enmus.exception import NoteErrorEnum
from app.enmus.note_enums import DownloadQuality
from app.exceptions.note import NoteError
from app.db.library_dao import get_note, set_note_status, upsert_note
from app.services.note import NoteGenerator, infer_initial_content_kind, is_known_gallery_or_article_url, logger
from app.services.task_serial_executor import MAX_TASK_WORKERS, task_serial_executor
from app.services.task_status import update_status
from app.utils.response import ResponseWrapper as R
from app.utils.url_parser import extract_video_id, normalize_video_url
from app.utils.douyin_url import normalize_douyin_url
from app.validators.video_url_validator import is_supported_video_url
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import StreamingResponse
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
    batch_concurrency: int = Field(default=MAX_TASK_WORKERS, ge=1, le=MAX_TASK_WORKERS)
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
_retry_submission_lock = threading.Lock()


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


def save_note_to_file(task_id: str, note):
    os.makedirs(NOTE_OUTPUT_DIR, exist_ok=True)
    with open(os.path.join(NOTE_OUTPUT_DIR, f"{task_id}.json"), "w", encoding="utf-8") as f:
        json.dump(asdict(note), f, ensure_ascii=False, indent=2)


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
    with open(target, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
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

    request_path = Path(NOTE_OUTPUT_DIR) / f"{task_id}.request.json"
    request_path.parent.mkdir(parents=True, exist_ok=True)
    request_data = VideoRequest(
        task_id=task_id, video_url=video_url, platform=platform, quality=quality,
        link=link, screenshot=screenshot, model_name=model_name, provider_id=provider_id,
        format=_format, style=style, extras=extras, video_understanding=video_understanding,
        video_interval=video_interval, grid_size=grid_size,
        image_recognition=image_recognition,
        visual_mode=visual_mode, visual_public_upload_consent=visual_public_upload_consent,
        section=section,
    )
    temporary_path = request_path.with_suffix('.tmp')
    temporary_path.write_text(request_data.model_dump_json(exclude={'prefetched_transcript'}), encoding='utf-8')
    temporary_path.replace(request_path)

    def _execute_note_task():
        note = NoteGenerator().generate(
            video_url=video_url,
            platform=platform,
            quality=quality,
            task_id=task_id,
            model_name=model_name,
            provider_id=provider_id,
            link=link,
            _format=_format,
            style=style,
            extras=extras,
            screenshot=screenshot,
            video_understanding=video_understanding,
            video_interval=video_interval,
            grid_size=grid_size,
            image_recognition=image_recognition,
            visual_mode=visual_mode, visual_public_upload_consent=visual_public_upload_consent,
            section=section,
        )

        logger.info(f"Note generated: {task_id}")
        if not note or not note.markdown:
            logger.warning(f"任务 {task_id} 执行失败，跳过保存")
            return
        save_note_to_file(task_id, note)

        # 自动建立向量索引（用于 AI 问答），失败不影响笔记生成
        try:
            from app.services.vector_store import VectorStoreManager
            VectorStoreManager().index_task(task_id)
        except Exception as e:
            logger.warning(f"向量索引失败（不影响笔记）: {e}")

    logger.info(f"任务进入执行队列 (task_id={task_id})")
    (executor or task_serial_executor).run(_execute_note_task)


@router.post('/delete_task')
def delete_task(data: RecordRequest):
    try:
        # TODO: 待持久化完成
        # NoteGenerator().delete_note(video_id=data.video_id, platform=data.platform)
        return R.success(msg='删除成功')
    except Exception as e:
        return R.error(msg=e)


@router.post("/upload")
async def upload(file: UploadFile = File(...)):
    try:
        original_name, safe_name = _sanitize_upload_filename(file.filename)
    except ValueError as exc:
        await file.close()
        return R.error(msg=str(exc), code=400)

    upload_root = Path(UPLOAD_DIR).resolve()
    upload_root.mkdir(parents=True, exist_ok=True)
    file_location = (upload_root / safe_name).resolve()
    if not file_location.is_relative_to(upload_root):
        await file.close()
        return R.error(msg="非法的文件保存路径", code=400)

    total_bytes = 0
    try:
        with open(file_location, "wb") as f:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                f.write(chunk)
                total_bytes += len(chunk)
    except Exception:
        file_location.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    return R.success({
        "url": f"/uploads/{safe_name}",
        "filename": safe_name,
        "original_name": original_name,
        "size": total_bytes,
    })


@router.post("/upload_gallery")
async def upload_gallery(
    files: List[UploadFile] = File(...),
    title: Optional[str] = Form(default=None),
):
    """上传单张或多张本地图片（如小红书/抖音截图、PPT 课件页），生成本地图集清单供多模态分析。"""
    if not files:
        return R.error(msg="请至少选择一张图片", code=400)
    if len(files) > 40:
        for f in files:
            await f.close()
        return R.error(msg="单次最多支持上传 40 张图片", code=400)

    upload_root = Path(UPLOAD_DIR).resolve()
    batch_id = uuid.uuid4().hex[:10]
    batch_dir = (upload_root / "galleries" / batch_id).resolve()
    if not batch_dir.is_relative_to(upload_root):
        return R.error(msg="非法的文件保存路径", code=400)
    batch_dir.mkdir(parents=True, exist_ok=True)

    saved_urls: List[str] = []
    first_stem = ""
    total_bytes = 0
    try:
        for idx, file in enumerate(files, start=1):
            try:
                original_name, safe_name = _sanitize_upload_filename(file.filename)
                ext = Path(safe_name).suffix.lower()
                if ext not in ALLOWED_IMAGE_UPLOAD_SUFFIXES:
                    raise ValueError(f"多图上传仅支持 JPG / PNG / WebP 图片（检测到 {original_name}）")
                if not first_stem:
                    first_stem = Path(original_name).stem.strip()
                ordered_name = f"{idx:02d}_{safe_name}"
                dest = (batch_dir / ordered_name).resolve()
                if not dest.is_relative_to(batch_dir):
                    raise ValueError("非法的文件名")
                with open(dest, "wb") as fp:
                    while True:
                        chunk = await file.read(UPLOAD_CHUNK_SIZE)
                        if not chunk:
                            break
                        fp.write(chunk)
                        total_bytes += len(chunk)
                saved_urls.append(f"/uploads/galleries/{batch_id}/{ordered_name}")
            finally:
                await file.close()
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)

    clean_title = (title or "").strip() or (
        f"{first_stem}（共{len(saved_urls)}张）" if len(saved_urls) > 1 and first_stem else (first_stem or "本地图文素材")
    )
    manifest_name = f"{batch_id}.gallery.json"
    manifest_path = (upload_root / "galleries" / manifest_name).resolve()
    manifest_path.write_text(
        json.dumps(
            {
                "batch_id": batch_id,
                "title": clean_title,
                "images": saved_urls,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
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
            if data.visual_mode == 'agent-clips' and not data.visual_public_upload_consent:
                return R.error(msg='请先同意精选片段的转写发送及 Uguu 公网临时托管。', code=400)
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
        if not data.prefetched_transcript and not is_known_gallery_or_article_url(data.video_url, data.platform):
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

        video_id = extract_video_id(data.video_url, data.platform)
        # if not video_id:
        #     raise HTTPException(status_code=400, detail="无法提取视频 ID")
        # existing = get_task_by_video(video_id, data.platform)
        # if existing:
        #     return R.error(
        #         msg='笔记已生成，请勿重复发起',
        #
        #     )
        if data.task_id:
            # 如果传了task_id，说明是重试！
            task_id = str(uuid.UUID(data.task_id))
            with _retry_submission_lock:
                existing = get_note(task_id)
                status_path = Path(NOTE_OUTPUT_DIR) / f"{task_id}.status.json"
                status = json.loads(status_path.read_text(encoding='utf-8')).get('status') if status_path.exists() else existing and existing.get('status')
                if not existing or status not in (TaskStatus.FAILED.value, TaskStatus.PREPARED.value):
                    return R.error(msg="只有失败或待精写的任务可以重试；任务可能已经在队列中。", code=409)
                request_path = Path(NOTE_OUTPUT_DIR) / f"{task_id}.request.json"
                if request_path.exists():
                    previous = json.loads(request_path.read_text(encoding='utf-8'))
                    if previous['video_url'] != data.video_url:
                        return R.error(msg="重试请使用原视频链接；其他视频请新建任务。", code=400)
                elif existing.get('video_id') != video_id:
                    return R.error(msg="视频链接与原任务不一致，请粘贴原视频分 P 链接。", code=400)
                update_status(
                    task_id,
                    TaskStatus.PENDING,
                    message="已重新加入队列，将复用有效的原图、正文或音视频转写缓存。",
                    content_kind=initial_kind,
                )
                try:
                    set_note_status(task_id, TaskStatus.PENDING.value)
                except Exception as exc:
                    logger.warning(f"同步重试排队状态失败 (task_id={task_id}): {exc}")
            logger.info(f"重试模式，复用已有 task_id={task_id}")
        else:
            # 正常新建任务
            task_id = str(uuid.uuid4())

        # 统一先写入 PENDING，表示已进入队列等待执行
        if not data.task_id:
            update_status(task_id, TaskStatus.PENDING, content_kind=initial_kind)

        # 任务提交即入库：离开页面/刷新后，首页仍能看到「正在生成」的笔记
        if not data.task_id:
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
            try:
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
            except Exception as e:
                logger.warning(f"写入待处理任务失败 (task_id={task_id}): {e}")

        # 客户端已经抓好字幕的话，写到转写缓存文件，NoteGenerator 的 cache-hit 逻辑会直接用上
        if data.prefetched_transcript:
            try:
                _persist_prefetched_transcript(task_id, data.prefetched_transcript, section=data.section)
            except Exception as e:
                logger.warning(f"写入预取字幕失败 (task_id={task_id}): {e}")

        background_tasks.add_task(run_note_task, task_id, data.video_url, data.platform, data.quality, data.link,
                                  data.screenshot, data.model_name, data.provider_id, data.format, data.style,
                                  data.extras, data.video_understanding, data.video_interval, data.grid_size,
                                  image_recognition=data.image_recognition, visual_mode=data.visual_mode,
                                  visual_public_upload_consent=data.visual_public_upload_consent,
                                  section=data.section)
        return R.success({"task_id": task_id})
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/generate_batch")
def generate_batch(data: BatchRequest, background_tasks: BackgroundTasks):
    """按 batch_concurrency 并发执行一批 B 站任务。"""
    if not data.items:
        return R.error(msg="批量列表为空")
    if not data.model_name or not data.provider_id:
        return R.error(msg="请选择模型和供应商")

    if data.image_recognition:
        if data.visual_mode == 'agent-clips' and not data.visual_public_upload_consent:
            return R.error(msg='请先同意精选片段的转写发送及 Uguu 公网临时托管。', code=400)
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

    task_ids = []
    jobs = []
    for item in data.items:
        task_id = str(uuid.uuid4())
        video_id = extract_video_id(item.video_url, data.platform) or task_id
        title = (item.title or "").strip() or "正在解析 B 站视频…"
        update_status(task_id, TaskStatus.PENDING)
        try:
            upsert_note(
                task_id,
                {
                    "video_id": video_id,
                    "platform": data.platform,
                    "title": title,
                    "status": TaskStatus.PENDING.value,
                    "group_id": data.group_id,
                },
            )
        except Exception as exc:
            logger.warning(f"批量任务入库失败 (task_id={task_id}): {exc}")
        task_ids.append(task_id)
        jobs.append((task_id, item.video_url))

    def _run_batch():
        # 这里只限制本批提交速度。每集仍由 run_note_task 进入全局任务池。
        with ThreadPoolExecutor(max_workers=data.batch_concurrency) as pool:
            futures = [
                pool.submit(
                    run_note_task,
                    task_id,
                    video_url,
                    data.platform,
                    data.quality,
                    False,
                    False,
                    data.model_name,
                    data.provider_id,
                    data.format,
                    data.style,
                    None,
                    False,
                    0,
                    [],
                    image_recognition=data.image_recognition,
                    visual_mode=data.visual_mode,
                    visual_public_upload_consent=data.visual_public_upload_consent,
                )
                for task_id, video_url in jobs
            ]
            for future in futures:
                try:
                    future.result()
                except Exception as exc:
                    logger.error(f"批量任务执行失败: {exc}", exc_info=True)

    background_tasks.add_task(_run_batch)
    return R.success({
        "task_ids": task_ids,
        "count": len(task_ids),
        "concurrency": data.batch_concurrency,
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
    status_path = os.path.join(NOTE_OUTPUT_DIR, f"{task_id}.status.json")
    result_path = os.path.join(NOTE_OUTPUT_DIR, f"{task_id}.json")

    # 优先读状态文件
    if os.path.exists(status_path):
        with open(status_path, "r", encoding="utf-8") as f:
            status_content = json.load(f)

        status = status_content.get("status")
        message = status_content.get("message", "")

        if status == TaskStatus.SUCCESS.value:
            # 成功状态的话，继续读取最终笔记内容
            if os.path.exists(result_path):
                with open(result_path, "r", encoding="utf-8") as rf:
                    result_content = json.load(rf)
                meta = _resolve_task_content_meta(task_id, status_content, result_content)
                return R.success({
                    "status": status,
                    "result": result_content,
                    "message": message,
                    "logs": status_content.get("logs", []),
                    "task_id": task_id,
                    **meta,
                })
            else:
                meta = _resolve_task_content_meta(task_id, status_content)
                return R.success({
                    "status": TaskStatus.PENDING.value,
                    "message": "任务完成，但结果文件未找到",
                    "logs": status_content.get("logs", []),
                    "task_id": task_id,
                    **meta,
                })

        if status == TaskStatus.FAILED.value:
            meta = _resolve_task_content_meta(task_id, status_content)
            return R.success({
                "status": TaskStatus.FAILED.value,
                "message": message or "任务失败",
                "logs": status_content.get("logs", []),
                "task_id": task_id,
                **meta,
            })

        # 处理中状态
        meta = _resolve_task_content_meta(task_id, status_content)
        return R.success({
            "status": status,
            "message": message,
            "logs": status_content.get("logs", []),
            "task_id": task_id,
            **meta,
        })

    # 没有状态文件，但有结果
    if os.path.exists(result_path):
        with open(result_path, "r", encoding="utf-8") as f:
            result_content = json.load(f)
        meta = _resolve_task_content_meta(task_id, None, result_content)
        return R.success({
            "status": TaskStatus.SUCCESS.value,
            "result": result_content,
            "task_id": task_id,
            **meta,
        })

    # 什么都没有，默认PENDING
    meta = _resolve_task_content_meta(task_id)
    return R.success({
        "status": TaskStatus.PENDING.value,
        "message": "任务排队中",
        "task_id": task_id,
        **meta,
    })


@router.get("/image_proxy")
async def image_proxy(request: Request, url: str):
    headers = {
        "Referer": "https://www.bilibili.com/",
        "User-Agent": request.headers.get("User-Agent", ""),
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=headers)

            if resp.status_code != 200:
                raise HTTPException(status_code=resp.status_code, detail="图片获取失败")

            content_type = resp.headers.get("Content-Type", "image/jpeg")
            return StreamingResponse(
                resp.aiter_bytes(),
                media_type=content_type,
                headers={
                    "Cache-Control": "public, max-age=86400",  #  缓存一天
                    "Content-Type": content_type,
                }
            )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
