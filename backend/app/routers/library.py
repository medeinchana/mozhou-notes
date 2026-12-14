import json
import re
import tempfile
import threading
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Literal
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.db import library_dao
from app.enmus.task_status_enums import TaskStatus
from app.utils.atomic_file import atomic_json
from app.utils.note_helper import latest_markdown
from app.services.task_serial_executor import task_serial_executor
from app.utils.response import ResponseWrapper as R
from app.utils.task_locks import has_active_analysis

router = APIRouter()
_visual_batch_lock = threading.Lock()
_visual_batch: list[dict] = []


class VisualAnalysisRequest(BaseModel):
    mode: Literal['keyframes', 'agent-clips'] = 'keyframes'
    public_upload_consent: bool = False


class VisualBatchRequest(VisualAnalysisRequest):
    note_ids: list[str] = Field(min_length=1, max_length=50)


class VisualConfigUpdateRequest(BaseModel):
    provider_id: Optional[str] = None
    model_name: Optional[str] = None
    longcat_api_key: Optional[str] = None
    clear_longcat_key: bool = False


class VisualMergeRequest(BaseModel):
    mode: Literal['keyframes', 'agent-clips'] = 'keyframes'
    provider_id: Optional[str] = None
    model_name: Optional[str] = None


def _course_detail(task_id: str, note: dict) -> bool:
    style = note.get('style')
    if not style:
        # Original generated notes keep the style in the request snapshot.
        try:
            snapshot = Path(library_dao.NOTE_OUTPUT_DIR) / f"{task_id}.request.json"
            style = json.loads(snapshot.read_text(encoding='utf-8')).get('style')
        except (OSError, ValueError, AttributeError):
            return False
    return style == 'skill'


def _reindex_task_safe(task_id: str) -> None:
    from app.services.vector_store import refresh_index
    refresh_index(task_id)


@router.get('/visual_batch')
def visual_batch_status():
    with _visual_batch_lock:
        return R.success(data=[item.copy() for item in _visual_batch])


@router.post('/visual_batch')
def start_visual_batch(data: VisualBatchRequest, background_tasks: BackgroundTasks):
    from app.services.visual_analysis import (
        analyze,
        analyze_gallery,
        configuration,
        find_gallery_images,
        find_video,
        is_vision_model_ready,
        selection_segments,
    )

    if data.mode == 'agent-clips' and not data.public_upload_consent:
        return R.error(msg='请先同意精选片段的转写发送和公网临时托管。', code=400)

    config = configuration()
    mode_ready = (config.get('mode_ready') or {}).get(data.mode, config.get('ready', False))
    mode_missing = (config.get('mode_missing') or {}).get(data.mode, config.get('missing', []))
    if not mode_ready and not (data.mode == 'keyframes' and is_vision_model_ready()):
        return R.error(msg='画面识别缺少配置：' + '、'.join(mode_missing), code=400)
    with _visual_batch_lock:
        if any(item['status'] in ('queued', 'running') for item in _visual_batch):
            return R.error(msg='已有一批视频正在处理。', code=409)
        items = []
        jobs = []
        for task_id in dict.fromkeys(data.note_ids):
            note = library_dao.get_note(task_id)
            item = {'id': task_id, 'title': (note or {}).get('title') or task_id, 'status': 'queued', 'mode': data.mode}
            items.append(item)
            if not note or note.get('status') != 'SUCCESS':
                item.update(status='skipped', message='请先完成笔记生成。')
                continue
            audio_meta = note.get('audio_meta') or {}
            video = find_video(audio_meta)
            gallery_imgs = [] if video is not None else find_gallery_images(audio_meta)
            if video is None and not gallery_imgs:
                item.update(status='skipped', message='找不到本地视频或图文缓存。')
                continue
            if video is not None and not mode_ready:
                item.update(status='skipped', message='画面识别缺少配置：' + '、'.join(mode_missing))
                continue
            transcript = note.get('transcript')
            if data.mode == 'agent-clips':
                if gallery_imgs:
                    item.update(status='skipped', message='图文帖请使用智能关键帧模式识别。')
                    continue
                try:
                    selection_segments(transcript)
                except ValueError as error:
                    item.update(status='skipped', message=str(error))
                    continue
            jobs.append((item, video, gallery_imgs, transcript, _course_detail(task_id, note)))
        _visual_batch[:] = items
        snapshot = [item.copy() for item in items]

    def process(item, video, gallery_imgs, transcript, course_detail):
        from app.services.note import merge_visual_into_note

        with _visual_batch_lock:
            item['status'] = 'running'
            item['message'] = '正在提取并识别关键画面…'
        try:
            if gallery_imgs:
                analyze_gallery(gallery_imgs, item['id'], transcript=transcript, caption=item['title'])
            else:
                analyze(video, item['id'], data.mode, transcript, item['title'], data.public_upload_consent,
                        course_detail=course_detail)
            fresh_note = library_dao.get_note(item['id']) or {}
            existing_md = str(fresh_note.get('markdown') or '')
            if f"/media/vision/{item['id']}/" not in existing_md:
                with _visual_batch_lock:
                    item['message'] = '关键画面已识别，正在融合生成图文笔记…'
                merge_visual_into_note(task_id=item['id'], mode=data.mode)
            else:
                _reindex_task_safe(item['id'])
            result = {'status': 'done', 'message': '已生成图文笔记'}
        except ValueError as error:
            result = {'status': 'failed', 'message': str(error)}
        except Exception as exc:
            result = {'status': 'failed', 'message': f'配图融合未完成：{exc}'}
        with _visual_batch_lock:
            item.update(result)

    if jobs:
        background_tasks.add_task(task_serial_executor.run_batch, process, jobs)
    return R.success(data=snapshot)


@router.get('/visual_config')
def visual_config():
    from app.services.visual_analysis import configuration
    return R.success(data=configuration())


@router.post('/visual_config')
def update_visual_config(data: VisualConfigUpdateRequest):
    from app.services.visual_analysis import configuration
    from app.services.visual_config_manager import VisualConfigManager
    VisualConfigManager().update_config(
        provider_id=data.provider_id,
        model_name=data.model_name,
        longcat_api_key=data.longcat_api_key,
        clear_longcat_key=data.clear_longcat_key,
    )
    return R.success(data=configuration(), msg='画面识别配置已保存')


@router.get('/note_visual/{task_id}')
def note_visual_status(task_id: str, mode: Literal['keyframes', 'agent-clips'] = 'keyframes'):
    from app.services.visual_analysis import status
    if not library_dao.get_note(task_id):
        return R.error(msg='笔记不存在', code=404)
    return R.success(data=status(task_id, mode))


@router.post('/note_visual/{task_id}')
def analyze_note_video(task_id: str, background_tasks: BackgroundTasks, data: VisualAnalysisRequest = VisualAnalysisRequest()):
    from app.services.visual_analysis import (
        configuration,
        find_gallery_images,
        find_video,
        is_vision_model_ready,
        reserve,
        run_reserved,
        run_reserved_gallery,
        selection_segments,
    )
    note = library_dao.get_note(task_id)
    if not note or note.get('status') != 'SUCCESS':
        return R.error(msg='请等待笔记生成完成后再分析已有媒体。', code=400)
    audio_meta = note.get('audio_meta') or {}
    video = find_video(audio_meta)
    gallery_imgs = [] if video is not None else find_gallery_images(audio_meta)
    config = configuration()
    mode_ready = (config.get('mode_ready') or {}).get(data.mode, config.get('ready', False))
    mode_missing = (config.get('mode_missing') or {}).get(data.mode, config.get('missing', []))
    if gallery_imgs:
        if data.mode == 'agent-clips':
            return R.error(msg='图文帖请使用智能关键帧模式进行逐图深度识别。', code=400)
        if not is_vision_model_ready():
            return R.error(msg='画面识别缺少配置：请先在「设置 → 画面识别」中配置视觉模型。', code=400)
    elif not mode_ready:
        return R.error(msg='画面识别缺少配置：' + '、'.join(mode_missing), code=400)
    if data.mode == 'agent-clips':
        if not data.public_upload_consent:
            return R.error(msg='精选片段需要同意将转写发送到 LongCat，并将含音轨片段上传到 Uguu 公网临时空间（约 3 小时后自动删除）。', code=400)
        try:
            selection_segments(note.get('transcript'))
        except ValueError as error:
            return R.error(msg=str(error), code=400)
    if video is None and not gallery_imgs:
        return R.error(msg='本地没有这篇笔记的视频或图文缓存。请在工作台生成时启用画面识别以保留媒体。', code=400)
    if not reserve(task_id, data.mode, queued=True):
        return R.error(msg='该笔记正在识别，请等待完成。', code=409)

    def work():
        from app.services.note import merge_visual_into_note

        try:
            if gallery_imgs:
                raw_caps = (audio_meta.get('raw_info') or {}).get('gallery_captions') if isinstance(audio_meta.get('raw_info'), dict) else None
                run_reserved_gallery(
                    gallery_imgs,
                    task_id,
                    transcript=note.get('transcript'),
                    caption=note.get('title', ''),
                    captions=raw_caps if isinstance(raw_caps, list) else None,
                )
            else:
                run_reserved(video, task_id, data.mode, note.get('transcript'), note.get('title', ''), data.public_upload_consent,
                             course_detail=_course_detail(task_id, note))
            fresh_note = library_dao.get_note(task_id) or {}
            existing_md = str(fresh_note.get('markdown') or '')
            if f"/media/vision/{task_id}/" not in existing_md:
                try:
                    merge_visual_into_note(task_id=task_id, mode=data.mode)
                    return  # Successful merges already refresh the vector index.
                except Exception:
                    pass
        except ValueError:
            return
        _reindex_task_safe(task_id)
    background_tasks.add_task(task_serial_executor.run_async, work)
    return R.success(data={'status': 'queued'})


@router.post('/note_visual/{task_id}/merge')
def merge_note_visual(task_id: str, data: VisualMergeRequest = VisualMergeRequest()):
    from app.services.note import merge_visual_into_note
    note = library_dao.get_note(task_id)
    if not note:
        return R.error(msg='笔记不存在', code=404)
    if note.get('status') != 'SUCCESS':
        return R.error(msg='请等待笔记生成完成后再融合画面识别。', code=400)
    try:
        merged = task_serial_executor.run(
            merge_visual_into_note,
            task_id=task_id,
            mode=data.mode,
            provider_id=data.provider_id,
            model_name=data.model_name,
        )
        return R.success(data=merged, msg='已将画面识别融合更新至主笔记')
    except ValueError as error:
        return R.error(msg=str(error), code=400)
    except Exception as error:
        return R.error(msg=f'融合主笔记失败：{error}', code=500)


class GroupCreateRequest(BaseModel):
    name: str


class GroupUpdateRequest(BaseModel):
    name: Optional[str] = None
    order: Optional[int] = None


class NoteGroupRequest(BaseModel):
    group_id: Optional[str] = None


class NoteBatchDeleteRequest(BaseModel):
    task_ids: List[str]
    delete_groups: Dict[str, List[str]] = Field(default_factory=dict)


class NoteImportRequest(BaseModel):
    notes: List[Dict[str, Any]]


class NoteRewriteRequest(BaseModel):
    style: str
    provider_id: Optional[str] = None
    model_name: Optional[str] = None
    include_visual: bool = True


class NotePrepareRequest(BaseModel):
    video_url: Optional[str] = None
    source: Optional[str] = None
    task_id: Optional[str] = None
    platform: str = "auto"
    quality: str = "medium"
    style: Optional[str] = None
    section: Optional[str] = None
    group_id: Optional[str] = None
    illustrated: bool = True
    async_mode: bool = False
    include_transcript: bool = False


class NoteCommitRequest(BaseModel):
    markdown: str
    style: Optional[str] = None
    title: Optional[str] = None
    group_id: Optional[str] = None
    visual_markdown: Optional[str] = None
    visual_notes: Optional[List[Dict[str, Any]]] = None
    author_agent: str = "host-agent"


class NoteIllustrateRequest(BaseModel):
    provider_id: Optional[str] = None
    model_name: Optional[str] = None
    style: Optional[str] = None
    mode: Literal["keyframes", "agent-clips"] = "keyframes"
    public_upload_consent: bool = False


@router.get("/groups")
def list_groups():
    try:
        return R.success(data=library_dao.list_groups())
    except Exception as exc:
        return R.error(msg=exc)


@router.post("/groups")
def create_group(data: GroupCreateRequest):
    try:
        return R.success(data=library_dao.create_group(data.name), msg="分组已创建")
    except ValueError as exc:
        return R.error(msg=exc, code=400)
    except Exception as exc:
        return R.error(msg=exc)


@router.patch("/groups/{group_id}")
def update_group(group_id: str, data: GroupUpdateRequest):
    try:
        return R.success(data=library_dao.update_group(group_id, data.name, data.order), msg="分组已更新")
    except LookupError as exc:
        return R.error(msg=exc, code=404)
    except ValueError as exc:
        return R.error(msg=exc, code=400)
    except Exception as exc:
        return R.error(msg=exc)


@router.delete("/groups/{group_id}")
def delete_group(group_id: str):
    try:
        library_dao.delete_group(group_id)
        return R.success(msg="分组已删除")
    except LookupError as exc:
        return R.error(msg=exc, code=404)
    except Exception as exc:
        return R.error(msg=exc)


@router.get("/notes")
def list_notes(
    q: Optional[str] = None,
    group_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    mobile: bool = False,
):
    try:
        page = max(1, page)
        page_size = min(200, max(1, page_size))
        items, total = library_dao.list_notes(q, group_id, status, page, page_size)
        if mobile:
            from app.services.mobile_sync import add_stamps
            add_stamps(items)
        return R.success(data={"items": items, "total": total, "page": page, "page_size": page_size})
    except Exception as exc:
        return R.error(msg=exc)


def _clean_export_title(raw: str) -> str:
    text = re.sub(r"《([^》]+)》", r"\1", raw or "")
    text = re.sub(r"[【\[][^】\]]*[】\]]\s*", "", text)
    text = re.sub(r"全程教学视频|教学视频|完整版|高清|1080P|4K", "", text, flags=re.I)
    text = re.sub(r"p0*\d+\s*", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    return text or "未命名笔记"


@router.get("/notes/export")
def export_notes(group_id: Optional[str] = None):
    """把一个分组的所有笔记打包为 ZIP 下载。"""
    try:
        query_group = "ungrouped" if group_id in (None, "", "ungrouped") else group_id
        items: List[Dict[str, Any]] = []
        page = 1
        while True:
            page_items, total = library_dao.list_notes(None, query_group, None, page, 200)
            items.extend(page_items)
            if len(items) >= total or not page_items:
                break
            page += 1

        group_name = "未分组"
        for group in library_dao.list_groups():
            if group["id"] == group_id:
                group_name = group["name"]
                break

        buffer = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            used = set()
            written = 0
            for item in items:
                markdown = latest_markdown(library_dao.read_result(item["id"]).get("markdown"))
                if not markdown.strip():
                    continue
                safe_title = re.sub(r'[\\/:*?"<>|]', " ", _clean_export_title(item.get("title") or item["id"]))
                safe_title = re.sub(r"\s+", " ", safe_title).strip() or item["id"]
                filename = f"{safe_title}.md"
                number = 1
                while filename.casefold() in used:
                    number += 1
                    filename = f"{safe_title}-{number}.md"
                used.add(filename.casefold())
                archive.writestr(filename, markdown.strip() + "\n")
                written += 1
        if not written:
            buffer.close()
            return R.error(msg="该分组没有可导出的笔记正文", code=404)
        size = buffer.tell()
        buffer.seek(0)

        def chunks():
            with buffer:
                yield from iter(lambda: buffer.read(256 * 1024), b"")

        filename = quote(f"{group_name}-笔记.zip")
        return StreamingResponse(
            chunks(),
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}", "Content-Length": str(size)},
        )
    except Exception as exc:
        return R.error(msg=exc)


@router.post("/notes/import")
def import_notes(data: NoteImportRequest):
    try:
        records = []
        for item in data.notes:
            task_id = str(item.get("task_id") or item.get("id") or "").strip()
            if not task_id:
                continue
            if not re.fullmatch(r"[\w-]+", task_id):
                return R.error(msg="无效任务 ID", code=400)
            records.append((task_id, {
                **item, "duration": int(item.get("duration") or 0),
                "status": item.get("status", "SUCCESS"), "group_id": item.get("group_id"),
            }))
        library_dao.NOTE_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        for task_id, item in records:
            if item.get("markdown") or item.get("transcript"):
                result_path = library_dao.NOTE_OUTPUT_DIR / f"{task_id}.json"
                atomic_json(result_path, {
                    "markdown": item.get("markdown", ""),
                    "transcript": item.get("transcript", {}),
                    "audio_meta": item.get("audio_meta", {}),
                    "style": item.get("style"),
                })
        library_dao.upsert_notes(records)
        return R.success(data={"imported": len(records)}, msg="导入完成")
    except Exception as exc:
        return R.error(msg=exc)


@router.post("/notes/prepare")
def prepare_note(data: NotePrepareRequest, background_tasks: BackgroundTasks):
    """为对话中的笔记任务下载音视频、转写并提取画面。"""
    from app.services import agent_workflow
    from app.services.task_status import update_status
    from app.utils.link_router import parse_section
    from app.utils.url_parser import extract_video_id

    raw_source = (data.video_url or data.source or "").strip() or None
    if not raw_source and not (data.task_id and data.task_id.strip()):
        return R.error(msg="请提供视频链接（video_url）或已有笔记 task_id。", code=400)

    try:
        agent_workflow._parse_quality(data.quality)
        if data.section and data.section.strip():
            parse_section(data.section.strip())

        if not data.async_mode:
            manifest = task_serial_executor.run(
                agent_workflow.prepare_note_materials,
                raw_source,
                task_id=data.task_id,
                platform=data.platform,
                quality=data.quality,
                style=data.style,
                section=data.section,
                group_id=data.group_id,
                illustrated=data.illustrated,
            )
            if data.include_transcript:
                # PREPARED tasks have no finished note yet. Use the transcript just produced.
                with Path(manifest["transcript_file"]).open(encoding="utf-8") as source:
                    preview = source.read(48001)
                manifest["transcript_with_timestamps"] = preview[:48000]
                manifest["transcript_truncated"] = len(preview) > 48000
            return R.success(data=manifest, msg="素材已就绪")

        # async_mode=True：立即分配/复用 task_id 并入队后台执行
        resolved_source = raw_source
        resolved_platform = data.platform or "auto"
        if raw_source:
            resolved_source, resolved_platform = agent_workflow.resolve_prepare_source(
                raw_source,
                platform=resolved_platform,
            )

        task_id = agent_workflow._validate_task_id(data.task_id) if (data.task_id or "").strip() else str(uuid.uuid4())
        root = agent_workflow._get_note_output_dir()
        existing = library_dao.get_note_metadata(task_id) if data.task_id else None
        if not existing and not resolved_source:
            return R.error(msg="笔记不存在", code=404)
        if existing and existing["status"] not in (TaskStatus.SUCCESS, TaskStatus.PREPARED, TaskStatus.FAILED):
            return R.error(msg="该任务正在处理，请勿重复提交。", code=409)
        already_saved = bool(existing and existing["status"] == TaskStatus.SUCCESS)
        initial_status = TaskStatus.SUCCESS.value if already_saved else TaskStatus.PENDING.value
        if not already_saved:
            request_path = root / f"{task_id}.request.json"
            if not request_path.exists() and resolved_source:
                atomic_json(request_path, {
                    "task_id": task_id, "video_url": resolved_source, "platform": resolved_platform,
                    "quality": data.quality, "style": data.style, "section": data.section,
                    "group_id": data.group_id, "image_recognition": data.illustrated,
                })
            update_status(task_id, TaskStatus.PENDING, message="已加入素材处理队列…", output_dir=root)
            if existing:
                library_dao.set_note_status(task_id, initial_status)
            else:
                library_dao.upsert_note(task_id, {
                    "video_id": extract_video_id(resolved_source, resolved_platform) or task_id,
                    "platform": resolved_platform,
                    "title": f"正在解析 {agent_workflow._platform_label(resolved_platform)} 内容…",
                    "status": initial_status,
                    "group_id": data.group_id,
                })

        async def _run_prepare():
            try:
                await task_serial_executor.run_async(
                    agent_workflow.prepare_note_materials,
                    resolved_source,
                    task_id=task_id,
                    platform=resolved_platform,
                    quality=data.quality,
                    style=data.style,
                    section=data.section,
                    group_id=data.group_id,
                    illustrated=data.illustrated,
                )
            except Exception as exc:
                # 来源/风格校验可能在生成器接管状态之前失败。
                row = library_dao.get_note_metadata(task_id)
                if not already_saved and row and row["status"] == TaskStatus.PENDING:
                    update_status(task_id, TaskStatus.FAILED, message=str(exc), output_dir=root)
                    library_dao.set_note_status(task_id, TaskStatus.FAILED.value)

        background_tasks.add_task(_run_prepare)
        return R.success(
            data={
                "task_id": task_id,
                "status": initial_status,
                "illustrated": bool(data.illustrated),
            },
            msg="已开始处理素材",
        )
    except LookupError as exc:
        return R.error(msg=str(exc), code=404)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    except Exception as exc:
        return R.error(msg=f"素材处理失败：{exc}", code=500)


@router.get("/notes/prepared")
def list_prepared_notes(limit: int = 50):
    """列出已有素材但尚未写入正文的笔记。"""
    from app.services import agent_workflow

    try:
        return R.success(data=agent_workflow.list_prepared_notes(limit=limit))
    except Exception as exc:
        return R.error(msg=str(exc), code=500)


@router.get("/notes/{task_id}")
def get_note(task_id: str):
    try:
        note = library_dao.get_note(task_id, for_response=True)
        if not note:
            return R.error(msg="笔记不存在", code=404)
        return R.success(data=note)
    except Exception as exc:
        return R.error(msg=exc)


@router.patch("/notes/{task_id}")
def update_note_group(task_id: str, data: NoteGroupRequest):
    try:
        return R.success(data=library_dao.update_note_group(task_id, data.group_id), msg="已移动")
    except LookupError as exc:
        return R.error(msg=exc, code=404)
    except ValueError as exc:
        return R.error(msg=exc, code=400)
    except Exception as exc:
        return R.error(msg=exc)


def _delete_tasks(data: NoteBatchDeleteRequest, *, single: bool = False):
    try:
        selected = set(data.task_ids)
        for members in data.delete_groups.values():
            selected.update(members)
        with _visual_batch_lock:
            in_batch = any(item["id"] in selected and item["status"] in ("queued", "running") for item in _visual_batch)
        if in_batch or has_active_analysis(selected):
            return R.error(msg="所选任务正在配图，请在配图完成后删除。", code=409)
        count = library_dao.delete_notes(data.task_ids, delete_groups=data.delete_groups)
        return R.success(data=None if single else {"deleted": count}, msg="笔记已删除")
    except LookupError as exc:
        return R.error(msg=exc, code=404)
    except ValueError as exc:
        return R.error(msg=exc, code=409)
    except Exception as exc:
        return R.error(msg=exc)


@router.post("/notes/batch-delete")
def batch_delete_notes(data: NoteBatchDeleteRequest):
    return _delete_tasks(data)


@router.delete("/notes/{task_id}")
def delete_note(task_id: str):
    return _delete_tasks(NoteBatchDeleteRequest(task_ids=[task_id]), single=True)


@router.post("/notes/{task_id}/rewrite")
def rewrite_note(task_id: str, data: NoteRewriteRequest):
    from app.services.note import rewrite_note_with_style
    note = library_dao.get_note(task_id)
    if not note:
        return R.error(msg="笔记不存在", code=404)
    if note.get("status") != "SUCCESS":
        return R.error(msg="请等待笔记生成完成后再按新风格重写。", code=400)
    style = (data.style or "").strip()
    if not style:
        return R.error(msg="请选择目标笔记风格", code=400)
    try:
        rewritten = task_serial_executor.run(
            rewrite_note_with_style,
            task_id=task_id,
            style=style,
            provider_id=data.provider_id,
            model_name=data.model_name,
            include_visual=data.include_visual,
        )
        return R.success(data=rewritten, msg="已按新风格重写笔记")
    except ValueError as error:
        return R.error(msg=str(error), code=400)
    except Exception as error:
        return R.error(msg=f"重写笔记失败：{error}", code=500)


@router.get("/notes/{task_id}/prepared")
def get_prepared_note(task_id: str):
    """获取指定任务的备料清单（转写路径、2×2 拼图与高清关键帧列表）。"""
    from app.services import agent_workflow

    try:
        return R.success(data=agent_workflow.get_prepared_manifest(task_id))
    except LookupError as exc:
        return R.error(msg=str(exc), code=404)
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    except Exception as exc:
        return R.error(msg=str(exc), code=500)


@router.post("/notes/{task_id}/commit")
def commit_note(task_id: str, data: NoteCommitRequest):
    """将对话中撰写的图文笔记写入知识库并同步图库与向量索引。"""
    from app.services import agent_workflow

    try:
        result = agent_workflow.commit_note_content(
            task_id,
            data.markdown,
            style=data.style,
            title=data.title,
            group_id=data.group_id,
            visual_markdown=data.visual_markdown,
            visual_notes=data.visual_notes,
            author_agent=data.author_agent,
        )
        return R.success(data=result, msg="图文笔记已写入知识库")
    except ValueError as exc:
        return R.error(msg=str(exc), code=400)
    except Exception as exc:
        return R.error(msg=f"写入笔记失败：{exc}", code=500)


@router.post("/notes/{task_id}/illustrate")
def illustrate_note(task_id: str, data: NoteIllustrateRequest = NoteIllustrateRequest()):
    """一键将已有纯文字笔记升级为内联配图的图文笔记。"""
    from app.services import agent_workflow

    note = library_dao.get_note(task_id)
    if not note:
        return R.error(msg="笔记不存在", code=404)
    if note.get("status") != TaskStatus.SUCCESS.value:
        return R.error(msg="请等待笔记生成完成后再升级为图文笔记。", code=400)
    try:
        result = task_serial_executor.run(
            agent_workflow.illustrate_existing_note,
            task_id=task_id,
            provider_id=data.provider_id,
            model_name=data.model_name,
            style=data.style,
            mode=data.mode,
            public_upload_consent=data.public_upload_consent,
        )
        return R.success(data=result, msg="已升级为图文笔记")
    except ValueError as error:
        return R.error(msg=str(error), code=400)
    except Exception as error:
        return R.error(msg=f"升级图文笔记失败：{error}", code=500)
