"""OpenFilm-style Native Host-Agent Workflow & Illustrated Note Service for ShizhiHouse.

Provides a true zero-LLM, zero-nested-subprocess local preparation pipeline:
  1. `prepare_note_materials(...)`:
     Download media -> subtitles or configured transcription -> timestamped `_transcript.txt` ->
     local FFmpeg + Laplacian + static-dedupe + YuNet 2×2 Contact Sheets (`visual_scout.scout_video`) ->
     save manifest & mark task `PREPARED` (without downgrading already-`SUCCESS` notes).
  2. Host AGY / Codex directly reads `_transcript.txt` and inspects `2×2` Contact Sheets via native
     `read_file`, then writes an inline illustrated Markdown note (`![画面说明（mm:ss）](/media/vision/...)`).
  3. `commit_note_content(...)`:
     Atomically persists Markdown + metadata, syncs `vision/{task_id}/result.json` & `state.json`
     gallery from embedded figures, updates SQLite to `SUCCESS`, and refreshes ChromaDB index.
  4. `illustrate_existing_note(...)`:
     1-click backend upgrade for an existing completed text-only note (runs keyframes visual analysis
     if needed + rewrites main note with inline high-value screenshots).
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse
import uuid

from pydantic_core import from_json

from app.db import library_dao
from app.enmus.note_enums import DownloadQuality
from app.downloaders.local_downloader import AUDIO_SUFFIXES
from app.enmus.task_status_enums import TaskStatus
from app.gpt.prompt_builder import get_style_format, load_note_skill
from app.models.audio_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services import visual_analysis, visual_scout
from app.services.material_cache import reuse_materials
from app.utils.atomic_file import atomic_json as _atomic_write_json, atomic_text as _atomic_write_text
from app.services.note import (
    NoteGenerator as _RealNoteGenerator,
    _call_with_section,
    _extract_existing_source_url,
    _slice_transcript_by_section,
    _strip_markdown_fence,
    build_post_transcript,
    infer_initial_content_kind,
    is_known_gallery_or_article_url,
    rewrite_note_with_style,
)
from app.services.note_style_manager import NoteStyleConfigManager
from app.services.task_status import update_status
from app.utils.douyin_url import normalize_douyin_url
from app.utils.link_router import parse_section, resolve_link
from app.utils.logger import get_logger
from app.utils.note_helper import prepend_source_link
from app.utils.path_helper import get_data_dir
from app.utils.url_parser import extract_video_id, normalize_video_url
from app.validators.video_url_validator import is_supported_video_url

logger = get_logger(__name__)

# Re-exported symbol so unit tests can monkeypatch `agent_workflow.NoteGenerator` directly.
NoteGenerator = _RealNoteGenerator

# Optional override for tests; when None, dynamically resolves `NOTE_OUTPUT_DIR` env var.
NOTE_OUTPUT_DIR: Optional[Path] = None

_TASK_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
_VIDEO_SUFFIXES = frozenset({".mp4", ".webm", ".mkv", ".mov", ".flv"})
_PLATFORM_LABELS = {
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


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _get_note_output_dir() -> Path:
    base = Path(NOTE_OUTPUT_DIR) if NOTE_OUTPUT_DIR is not None else Path(os.getenv("NOTE_OUTPUT_DIR", "note_results"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def _validate_task_id(task_id: str) -> str:
    cleaned = str(task_id or "").strip()
    if not cleaned or any(ch not in _TASK_ID_CHARS for ch in cleaned):
        raise ValueError("无效任务 ID")
    return cleaned


def _frontend_note_url(task_id: str) -> str:
    desktop_port = os.getenv("SHIZHI_DESKTOP_PORT", "").strip()
    if desktop_port.isdigit() and 0 < int(desktop_port) <= 65535:
        return f"http://127.0.0.1:{desktop_port}/#/notes/{task_id}"
    port = os.getenv("VITE_FRONTEND_PORT", "3017").strip() or "3017"
    return f"http://localhost:{port}/#/notes/{task_id}"


def _read_json_if_exists(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = from_json(path.read_bytes())
        return data if isinstance(data, dict) else None
    except Exception as exc:
        logger.warning(f"读取 JSON 文件失败 ({path}): {exc}")
        return None


def _format_segment_time(seconds: float) -> str:
    total = max(0, int(float(seconds or 0)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _render_transcript_txt(transcript: TranscriptResult) -> str:
    lines: List[str] = []
    for seg in transcript.segments or []:
        text = str(seg.text or "").strip()
        if not text:
            continue
        lines.append(f"[{_format_segment_time(seg.start)}] {text}")
    if lines:
        return "\n".join(lines) + "\n"
    full_text = str(transcript.full_text or "").strip()
    return (full_text + "\n") if full_text else ""


def _parse_quality(quality: Optional[str]) -> DownloadQuality:
    cleaned = str(quality or "medium").strip().lower() or "medium"
    try:
        return DownloadQuality(cleaned)
    except ValueError as exc:
        raise ValueError(f"不支持的画质/音质档位：{cleaned}（仅支持 fast / medium / slow）") from exc


def _resolve_style_and_prompt(
    requested_style: Optional[str],
    fallback_style: Optional[str] = None,
) -> Tuple[str, str]:
    mgr = NoteStyleConfigManager()
    styles_data = mgr.list_all()
    candidate = str(requested_style or "").strip() or str(fallback_style or "").strip()
    if not candidate:
        resolved = str(styles_data.get("default_style") or "detailed")
    else:
        resolved = candidate
        cand_lower = candidate.lower()
        for item in styles_data.get("all") or []:
            value = str(item.get("value") or item.get("id") or "")
            label = str(item.get("label") or item.get("name") or "")
            if value.lower() == cand_lower or label.lower() == cand_lower:
                resolved = value
                break

    style_prompt = get_style_format(resolved) or ""
    if resolved == "skill":
        skill = load_note_skill()
        if skill:
            style_prompt = (style_prompt + "\n\n" + skill).strip()
    return resolved, style_prompt


def resolve_prepare_source(source: str, platform: str = "auto") -> Tuple[str, str]:
    """规范化视频链接、App 分享文案或本地路径，并推断平台标识。"""
    raw = str(source or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("视频链接或本地路径不能为空")

    plat = str(platform or "").strip().lower()
    is_local_prefix = raw.startswith(("/uploads/", "/media/"))
    if is_local_prefix and (not plat or plat == "auto"):
        plat = "local"

    if plat == "local" or is_local_prefix:
        if is_local_prefix:
            if "\\" in raw:
                raise ValueError("非法的本地路径：禁止路径穿越")
            parsed_path = unquote(urlparse(raw).path)
            if "\\" in parsed_path or "\x00" in parsed_path:
                raise ValueError("非法的本地路径：禁止路径穿越")
            prefix = "/uploads/" if parsed_path.startswith("/uploads/") else "/media/"
            rel = parsed_path[len(prefix):] if parsed_path.startswith(prefix) else ""
            segments = [seg for seg in rel.split("/") if seg]
            if not segments or any(seg == ".." for seg in segments):
                raise ValueError("非法的本地路径：禁止路径穿越或空路径")
        else:
            parsed = urlparse(raw)
            if parsed.scheme.lower() in ("http", "https"):
                raise ValueError("本地模式仅支持 /uploads/、/media/ 或本地文件路径")
            unquoted = unquote(raw)
            if "\x00" in unquoted or any(part == ".." for part in re.split(r"[/\\]", unquoted)):
                raise ValueError("非法的本地路径：禁止路径穿越")
        return raw, "local"

    # 若未声明 local 且不是 URL，检查是否为已存在的本地路径
    lowered = raw.lower()
    if not lowered.startswith(("http://", "https://")) and "http://" not in lowered and "https://" not in lowered:
        unquoted = unquote(raw)
        if "\x00" in unquoted or any(part == ".." for part in re.split(r"[/\\]", unquoted)):
            raise ValueError("非法的本地路径：禁止路径穿越")
        if Path(raw).is_file():
            return raw, "local"

    resolved_url = raw
    try:
        info = resolve_link(raw)
        resolved_url = info.get("canonical_url") or info.get("url") or raw
        inferred_platform = info.get("platform") or ""
        if (not plat or plat in ("auto", "generic")) and inferred_platform:
            plat = inferred_platform
    except ValueError as exc:
        parsed = urlparse(raw)
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValueError(f"无法识别的视频链接或本地文件：{raw}") from exc

    if plat == "bilibili":
        resolved_url = normalize_video_url(resolved_url)
    elif plat == "douyin":
        resolved_url = normalize_douyin_url(resolved_url)

    parsed_final = urlparse(resolved_url)
    if parsed_final.scheme.lower() in ("http", "https") and not is_supported_video_url(resolved_url):
        raise ValueError(f"暂不支持该链接格式：{resolved_url}")

    return resolved_url, (plat if plat and plat != "auto" else "generic")


def _platform_label(platform: str) -> str:
    return _PLATFORM_LABELS.get(str(platform or "").lower(), platform or "视频")


def _audio_meta_from_dict(data: Dict[str, Any], fallback_platform: str, fallback_task_id: str) -> AudioDownloadResult:
    return AudioDownloadResult(
        file_path=str(data.get("file_path") or ""),
        title=str(data.get("title") or "未命名笔记"),
        duration=float(data.get("duration") or 0),
        cover_url=data.get("cover_url"),
        platform=str(data.get("platform") or fallback_platform or "generic"),
        video_id=str(data.get("video_id") or fallback_task_id),
        raw_info=data.get("raw_info") if isinstance(data.get("raw_info"), dict) else {},
        video_path=data.get("video_path"),
    )


def _transcript_from_dict(data: Dict[str, Any]) -> Optional[TranscriptResult]:
    raw_segments = data.get("segments")
    if not isinstance(raw_segments, list):
        return None
    segments: List[TranscriptSegment] = []
    for seg in raw_segments:
        if isinstance(seg, dict):
            text = str(seg.get("text") or "").strip()
            if text:
                segments.append(
                    TranscriptSegment(
                        start=float(seg.get("start", 0) or 0),
                        end=float(seg.get("end", 0) or 0),
                        text=text,
                    )
                )
    full_text = str(data.get("full_text") or "").strip()
    if not segments and full_text:
        segments = [TranscriptSegment(start=0.0, end=0.0, text=full_text)]
    if not segments:
        return None
    if not full_text:
        full_text = " ".join(s.text for s in segments)
    return TranscriptResult(
        language=data.get("language") or "zh",
        full_text=full_text,
        segments=segments,
    )


def _create_note_generator(*, suppress_status: bool = False) -> Any:
    gen = NoteGenerator()
    if suppress_status:
        gen._update_status = lambda *args, **kwargs: None  # type: ignore[method-assign]
    return gen


def _media_url_for_path(path: Path, data_root: Path) -> str:
    resolved = path.resolve()
    resolved_root = data_root.resolve()
    if resolved.is_relative_to(resolved_root):
        return "/media/" + resolved.relative_to(resolved_root).as_posix()
    return "/media/" + resolved.name


def _build_illustration_guide(
    task_id: str,
    style: str,
    illustrated: bool,
    sheet_count: int,
    frame_count: int,
    *,
    is_image_post: bool = False,
) -> str:
    if is_image_post and sheet_count > 0:
        return (
            f"图文帖子/长文素材已就绪（task_id={task_id}，目标风格：{style}，"
            f"共 {frame_count} 张高清原图 / {sheet_count} 张 2×2 拼图）：\n"
            "1. 使用 `read_file` 阅读 `transcript_file` 中的原文标题、正文文案或长文 Markdown。\n"
            "2. 使用 `read_file` 逐张审看 `contact_sheets`（每格标有 `#序号 图XX`）以及文字密集的 `frames[].path` 高清原图，提取所有印在图片里的干货清单、思维导图、表格、公式与代码。\n"
            "3. 按 `style_prompt` 融合原文与图中信息撰写深度图文笔记，并在对应章节用 `![图XX：内容说明](frames[].url)` 嵌入真实原图。\n"
            f"4. 调用 `shizhi commit {task_id} --file <note.md>`（或宿主提交工具）写入笔记库，回读确认 SUCCESS 后返回链接。"
        )
    if illustrated and sheet_count > 0:
        return (
            f"图文笔记素材已就绪（task_id={task_id}，目标风格：{style}，"
            f"共 {frame_count} 张高清关键帧 / {sheet_count} 张 2×2 时间戳拼图）：\n"
            "1. 使用 `read_file` 直接阅读 `transcript_file` 完整带时间戳转写文本。\n"
            "2. 使用 `read_file` 逐张亲眼审看 `contact_sheets` 中的 2×2 高清时间戳拼图（每格左上角标有 `#序号 MM:SS`）。\n"
            "3. 结合 `frames[].detail_reason` 和前后画面自行定位重点时段，直接核对 `frames[].path` 的高清单帧。小字、公式、代码和参数要逐帧对照，按 `style_prompt` 保留未口述的内容、缩进和单位，模糊处标时间待核对。\n"
            "4. 按需在对应步骤插入原帧 `![画面说明（mm:ss）](帧地址)`，只使用 `frames[].url` 中核对过的图片，跳过重复页和无信息镜头。\n"
            f"5. 调用 `shizhi commit {task_id} --file <note.md>`（或已接入的提交工具）写入笔记库，回读确认 SUCCESS 和正文后返回链接。"
        )
    return (
        f"笔记素材已就绪（task_id={task_id}，目标风格：{style}，纯转写模式）：\n"
        "1. 使用 `read_file` 阅读 `transcript_file` 完整带时间戳转写文本。\n"
        "2. 按 `style_prompt` 指定的文体和结构写中文 Markdown 正文。仅有转写时，不推测画面内容。\n"
        f"3. 调用 `shizhi commit {task_id} --file <note.md>`（或已接入的提交工具）写入笔记库，回读确认 SUCCESS 和正文后返回链接。"
    )


def extract_embedded_vision_images(task_id: str, markdown: str) -> List[Dict[str, str]]:
    """提取 Markdown 中内联引用的本任务 `/media/vision/{task_id}/...` 图片（按出现顺序去重）。"""
    pattern = re.compile(r"!\[([^\]]*)\]\((/media/vision/" + re.escape(task_id) + r"/[^)\s]+)\)")
    seen: set[str] = set()
    results: List[Dict[str, str]] = []
    for match in pattern.finditer(markdown or ""):
        alt = (match.group(1) or "").strip()
        url = (match.group(2) or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        results.append({"alt": alt, "url": url})
    return results


def _resolve_existing_video_path(
    audio_meta: AudioDownloadResult,
    generator: Any = None,
) -> Optional[Path]:
    found = visual_analysis.find_video(asdict(audio_meta))
    if found is not None and found.is_file():
        return found

    for candidate in (getattr(generator, "video_path", None), audio_meta.video_path, audio_meta.file_path):
        if not candidate:
            continue
        try:
            p = Path(candidate)
            if p.suffix.lower() in _VIDEO_SUFFIXES and p.is_file() and p.stat().st_size > 0:
                return p.resolve()
        except OSError:
            continue
    return None


def prepare_note_materials(
    source: Optional[str] = None,
    *,
    task_id: Optional[str] = None,
    platform: str = "auto",
    quality: str = "medium",
    style: Optional[str] = None,
    section: Optional[str] = None,
    group_id: Optional[str] = None,
    illustrated: bool = True,
) -> Dict[str, Any]:
    """整理字幕与画面，缺少字幕时使用工作台选择的在线或本地引擎。

    支持新链接/本地文件备料，也支持对已有 `task_id` 复用缓存并补充抽取 2×2 拼图与高清关键帧。
    """
    note_dir = _get_note_output_dir()
    quality_enum = _parse_quality(quality)

    cleaned_section = str(section or "").strip() or None
    if cleaned_section:
        parse_section(cleaned_section)

    is_existing_id = bool(task_id and str(task_id).strip())
    resolved_task_id = _validate_task_id(task_id) if is_existing_id else str(uuid.uuid4())

    existing_note = library_dao.get_note_metadata(resolved_task_id)
    existing_req = _read_json_if_exists(note_dir / f"{resolved_task_id}.request.json") or {}
    existing_note_json = _read_json_if_exists(note_dir / f"{resolved_task_id}.json") or {}
    existing_prepared = _read_json_if_exists(note_dir / f"{resolved_task_id}.prepared.json") or {}

    was_already_success = bool(existing_note and existing_note.get("status") == TaskStatus.SUCCESS.value)

    def _set_status(status: TaskStatus, message: Optional[str] = None, content_kind: Optional[str] = None) -> None:
        if was_already_success:
            return
        try:
            update_status(resolved_task_id, status, message=message, output_dir=note_dir, content_kind=content_kind)
        except Exception as exc:
            logger.warning(f"更新备料状态文件失败 (task_id={resolved_task_id}): {exc}")
        try:
            library_dao.set_note_status(resolved_task_id, status.value)
        except Exception as exc:
            logger.warning(f"同步备料状态到数据库失败 (task_id={resolved_task_id}): {exc}")

    # 解析 source 与 platform：优先显式 source，其次从已有任务恢复
    raw_source = str(source or "").strip()
    if raw_source:
        video_url, resolved_platform = resolve_prepare_source(raw_source, platform=platform)
    else:
        recovered_url = (
            str(existing_req.get("video_url") or "").strip()
            or str(existing_prepared.get("source_url") or "").strip()
            or _extract_existing_source_url(resolved_task_id, existing_note_json)
        )
        recovered_platform = (
            str(existing_req.get("platform") or "").strip()
            or str(existing_prepared.get("platform") or "").strip()
            or str((existing_note_json.get("audio_meta") or {}).get("platform") or "").strip()
            or str((existing_note or {}).get("platform") or "").strip()
        )
        if recovered_url:
            video_url, resolved_platform = resolve_prepare_source(
                recovered_url,
                platform=recovered_platform or platform,
            )
        elif existing_note or existing_note_json:
            video_url = ""
            resolved_platform = recovered_platform or "generic"
        else:
            raise ValueError("请提供视频链接、本地文件路径或已存在的 task_id")

    if existing_req:
        if raw_source and existing_req.get("video_url") and video_url != existing_req["video_url"]:
            raise ValueError("继续已有任务请保留原链接，更换来源请新建任务。")
        if cleaned_section and parse_section(cleaned_section) != parse_section(existing_req.get("section")):
            raise ValueError("继续已有任务请保留原时间范围，更换范围请新建任务。")
    if not cleaned_section:
        cleaned_section = str(existing_req.get("section") or existing_prepared.get("section") or "").strip() or None

    fallback_style = (
        str(existing_note_json.get("style") or "").strip()
        or str(existing_req.get("style") or "").strip()
        or str(existing_prepared.get("style") or "").strip()
        or None
    )
    resolved_style, style_prompt = _resolve_style_and_prompt(style, fallback_style=fallback_style)
    audio_only = resolved_platform == "local" and Path(video_url).suffix.lower() in AUDIO_SUFFIXES
    if audio_only:
        illustrated = False

    effective_group_id = (
        group_id
        if group_id is not None
        else (
            existing_note.get("group_id")
            if existing_note
            else existing_req.get("group_id") or existing_prepared.get("group_id")
        )
    )

    audio_cache_file = note_dir / f"{resolved_task_id}_audio.json"
    transcript_cache_file = note_dir / f"{resolved_task_id}_transcript.json"
    transcript_txt_file = note_dir / f"{resolved_task_id}_transcript.txt"

    initial_kind = infer_initial_content_kind(video_url, resolved_platform) if video_url else None
    placeholder_noun = "图文" if initial_kind in ("article", "gallery") else ("内容" if initial_kind is None else "视频")

    # 若是新任务且库里尚无记录，提前占位以便首页实时展示进度
    if not existing_note:
        inferred_vid = extract_video_id(video_url, resolved_platform) if video_url else resolved_task_id
        try:
            library_dao.upsert_note(
                resolved_task_id,
                {
                    "video_id": inferred_vid or resolved_task_id,
                    "platform": resolved_platform,
                    "title": f"正在解析 {_platform_label(resolved_platform)} {placeholder_noun}…",
                    "status": TaskStatus.PARSING.value,
                    **({"group_id": effective_group_id} if effective_group_id is not None else {}),
                },
            )
        except Exception as exc:
            logger.warning(f"备料占位入库失败 (task_id={resolved_task_id}): {exc}")

    try:
        # 新任务在耗时步骤前保存来源，断网或重启后仅凭 task_id 即可继续。
        request_snapshot = {
            **existing_req,
            "task_id": resolved_task_id,
            "video_url": video_url or existing_req.get("video_url") or "",
            "platform": resolved_platform,
            "quality": quality_enum.value,
            "style": resolved_style,
            "section": cleaned_section,
            "group_id": effective_group_id,
            "image_recognition": bool(illustrated),
            "visual_mode": existing_req.get("visual_mode") or "keyframes",
            "model_name": existing_req.get("model_name") or "",
            "provider_id": existing_req.get("provider_id") or "",
        }
        if not existing_req and not was_already_success and video_url:
            _atomic_write_json(note_dir / f"{resolved_task_id}.request.json", request_snapshot)
        _set_status(
            TaskStatus.PARSING,
            message="正在解析图文链接与已有缓存…" if initial_kind in ("article", "gallery") else "正在解析链接与检测已有缓存…",
            content_kind=initial_kind,
        )

        generator = _create_note_generator(suppress_status=was_already_success)
        downloader = generator._get_downloader(resolved_platform) if video_url else None
        with reuse_materials(
            note_dir, resolved_task_id, generator, downloader, video_url, resolved_platform, quality_enum, cleaned_section,
        ) as reused:
            if reused:
                _set_status(TaskStatus.PARSING, message="已复用同一来源的字幕和媒体信息。")
            # 1. 优先复用已有转写缓存（_transcript.json 或已有 {task_id}.json）
            transcript: Optional[TranscriptResult] = None
            cached_tr_dict = _read_json_if_exists(transcript_cache_file)
            if cached_tr_dict:
                transcript = _transcript_from_dict(cached_tr_dict)
            if transcript is None and isinstance(existing_note_json.get("transcript"), dict):
                transcript = _transcript_from_dict(existing_note_json["transcript"])
                if transcript is not None:
                    _atomic_write_json(transcript_cache_file, asdict(transcript))

            # 同样检查已有 audio_meta 缓存
            audio_meta: Optional[AudioDownloadResult] = None
            cached_audio_dict = _read_json_if_exists(audio_cache_file)
            if cached_audio_dict:
                audio_meta = _audio_meta_from_dict(cached_audio_dict, resolved_platform, resolved_task_id)
            elif isinstance(existing_note_json.get("audio_meta"), dict) and existing_note_json["audio_meta"]:
                audio_meta = _audio_meta_from_dict(existing_note_json["audio_meta"], resolved_platform, resolved_task_id)
                _atomic_write_json(audio_cache_file, asdict(audio_meta))

            # 2. 复用任务开始时的转写配置，只有实际需要处理音轨时才初始化引擎。
            known_gallery = is_known_gallery_or_article_url(video_url, resolved_platform) if video_url else False
            cached_is_gallery = bool(audio_meta and (audio_meta.raw_info or {}).get("is_image_post"))

            # 2a. 若尚未拿到转写，先尝试平台原生字幕（图文帖除外）
            if transcript is None and not known_gallery and not cached_is_gallery and downloader is not None and video_url:
                try:
                    sub = downloader.download_subtitles(video_url)
                    if sub and sub.segments:
                        if cleaned_section:
                            sub = _slice_transcript_by_section(sub, cleaned_section)
                        if sub and sub.segments:
                            transcript = _RealNoteGenerator._validate_transcript(sub)
                            _atomic_write_json(transcript_cache_file, asdict(transcript))
                except Exception as exc:
                    logger.warning(f"获取平台字幕失败，将使用所选转写引擎: {exc}")

            # 2b. 下载音视频或图文图集
            is_cached_gallery = bool(audio_meta and (audio_meta.raw_info or {}).get("is_image_post"))
            if audio_meta and transcript is None and not is_cached_gallery and not Path(audio_meta.file_path or "").is_file():
                audio_meta = None
            if audio_meta is None or (reused and illustrated and not audio_meta.video_path):
                if downloader is None or not video_url:
                    raise ValueError("缺少视频链接且本地无媒体缓存，无法执行备料。")
                audio_meta = generator._download_media(
                    downloader=downloader,
                    video_url=video_url,
                    quality=quality_enum,
                    audio_cache_file=audio_cache_file,
                    status_phase=TaskStatus.DOWNLOADING,
                    platform=resolved_platform,
                    output_path=None,
                    screenshot=False,
                    video_understanding=bool(illustrated) and not known_gallery,
                    video_interval=0,
                    grid_size=[],
                    skip_download=transcript is not None,
                    section=cleaned_section,
                )
                if audio_meta is None:
                    raise RuntimeError("媒体下载未返回元信息。")
                # 若 _download_media 下载了视频，同步写回 audio_meta.video_path
                if getattr(generator, "video_path", None) and not audio_meta.video_path:
                    audio_meta.video_path = str(generator.video_path)
                    _atomic_write_json(audio_cache_file, asdict(audio_meta))

            is_image_post = bool((audio_meta.raw_info or {}).get("is_image_post"))
            detected_kind = (
                str((audio_meta.raw_info or {}).get("media_kind") or "gallery")
                if is_image_post
                else ("audio" if audio_only or (audio_meta.raw_info or {}).get("is_audio_only") else "video")
            )
            _set_status(
                TaskStatus.DOWNLOADING,
                message=None,
                content_kind=detected_kind,
            )
            if is_image_post:
                illustrated = True

            # 2c. 无可用字幕时，图文提取正文，音视频使用所选转写引擎
            if transcript is None:
                if is_image_post:
                    transcript = build_post_transcript(audio_meta)
                    _atomic_write_json(transcript_cache_file, asdict(transcript))
                else:
                    transcript = generator._get_transcript(
                        audio_meta=audio_meta,
                        transcript_cache_file=transcript_cache_file,
                        allow_visual_only=illustrated,
                    )
                if transcript is None:
                    raise RuntimeError("语音转写未返回有效内容。")

        visual_only = not transcript.segments and not transcript.full_text.strip()
        # 3. 输出带时间戳的完整转写（或图文原文）
        if is_image_post:
            raw_post_txt = str((audio_meta.raw_info or {}).get("post_text") or transcript.full_text or "").strip()
            _atomic_write_text(transcript_txt_file, (raw_post_txt + "\n") if raw_post_txt else "")
        else:
            _atomic_write_text(transcript_txt_file, _render_transcript_txt(transcript))

        # 4. 图文备料：图文帖直接将原图打包为 2×2 高清拼图；视频执行智能抽帧
        vision_dir: Optional[Path] = None
        frames_out: List[Dict[str, Any]] = []
        sheets_out: List[Dict[str, Any]] = []
        visual_warning = "当前素材为纯音频，已跳过关键帧与拼图抽取。" if audio_only else None
        scout_summary: Optional[Dict[str, Any]] = None

        if is_image_post:
            vision_dir = visual_analysis._directory(resolved_task_id, "keyframes")
            gallery_imgs = visual_analysis.find_gallery_images(asdict(audio_meta))
            if gallery_imgs:
                _set_status(TaskStatus.VISUAL_ANALYZING, message=f"正在整理 {len(gallery_imgs)} 张图文原图与 2×2 拼图…")
                raw_caps = (audio_meta.raw_info or {}).get("gallery_captions")
                scout = visual_scout.scout_gallery_images(
                    gallery_imgs,
                    vision_dir,
                    captions=raw_caps if isinstance(raw_caps, list) else None,
                )
                data_root = Path(get_data_dir()).resolve()
                for f in scout.get("frames") or []:
                    fpath = Path(f["path"]).resolve()
                    frames_out.append(
                        {
                            "id": f["id"],
                            "index": int(f["index"]),
                            "timestamp_ms": int(f["timestamp_ms"]),
                            "timestamp_label": str(f["timestamp_label"]),
                            "caption": str(f.get("caption") or f["timestamp_label"]),
                            "path": str(fpath),
                            "url": _media_url_for_path(fpath, data_root),
                            "rel_path": str(f.get("rel_path") or ""),
                            "is_talking_head": bool(f.get("is_talking_head", False)),
                            "detail_reason": f.get("detail_reason") or "",
                            "sharpness": f.get("sharpness"),
                            "priority_score": f.get("priority_score"),
                        }
                    )
                for s in scout.get("sheets") or []:
                    spath = Path(s["path"]).resolve()
                    sheet_frames = s.get("frames") or []
                    sheets_out.append(
                        {
                            "index": int(s["index"]),
                            "path": str(spath),
                            "url": _media_url_for_path(spath, data_root),
                            "frame_indices": [int(sf["index"]) for sf in sheet_frames],
                            "frames": [str(sf["id"]) for sf in sheet_frames],
                            "timestamps": [str(sf["timestamp_label"]) for sf in sheet_frames],
                        }
                    )
                scout_summary = {
                    "duration_seconds": 0.0,
                    "candidate_count": scout.get("candidate_count"),
                    "selected_count": scout.get("selected_count"),
                    "sheet_count": scout.get("sheet_count"),
                    "yunet_used": bool(scout.get("yunet_used", False)),
                    "cv2_used": bool(scout.get("cv2_used", False)),
                    "stats": scout.get("stats") or {},
                }
                _atomic_write_json(
                    vision_dir / "scout_manifest.json",
                    {
                        "task_id": resolved_task_id,
                        "is_image_post": True,
                        **scout_summary,
                        "frames": frames_out,
                        "contact_sheets": sheets_out,
                        "updated_at": _utc_now_iso(),
                    },
                )
            else:
                visual_warning = "当前图文长文不含可下载配图，仅基于原文正文整理。"

        elif illustrated:
            vision_dir = visual_analysis._directory(resolved_task_id, "keyframes")
            video_path = _resolve_existing_video_path(audio_meta, generator=generator)

            if video_path is None and downloader is not None and video_url:
                is_local_audio = bool((audio_meta.raw_info or {}).get("is_audio"))
                if is_local_audio:
                    visual_warning = "当前素材为纯音频，已跳过关键帧与拼图抽取。"
                else:
                    _set_status(TaskStatus.DOWNLOADING, message="正在下载视频文件以抽取高清关键帧…")
                    try:
                        dl_video = _call_with_section(
                            downloader.download_video,
                            video_url,
                            section=cleaned_section,
                            high_detail=True,
                        )
                        if dl_video and Path(dl_video).is_file():
                            video_path = Path(dl_video).resolve()
                            audio_meta.video_path = str(video_path)
                            _atomic_write_json(audio_cache_file, asdict(audio_meta))
                            if existing_note_json:
                                existing_am = existing_note_json.get("audio_meta")
                                if isinstance(existing_am, dict):
                                    existing_am["video_path"] = str(video_path)
                                    _atomic_write_json(note_dir / f"{resolved_task_id}.json", existing_note_json)
                    except ValueError as exc:
                        if "纯音频" in str(exc):
                            visual_warning = str(exc)
                        else:
                            raise

            if video_path is not None:
                _set_status(TaskStatus.VISUAL_ANALYZING, message="正在本机定位画面变化，保留重点时段的高清原帧…")
                course = resolved_style == "skill" or visual_only
                scout = visual_scout.scout_video(
                    video_path, vision_dir, course_detail=course,
                    segments=[{"start": s.start, "end": s.end} for s in transcript.segments] if course else None,
                )
                data_root = Path(get_data_dir()).resolve()

                for f in scout.get("frames") or []:
                    fpath = Path(f["path"]).resolve()
                    frames_out.append(
                        {
                            "id": f["id"],
                            "index": int(f["index"]),
                            "timestamp_ms": int(f["timestamp_ms"]),
                            "timestamp_label": str(f["timestamp_label"]),
                            "path": str(fpath),
                            "url": _media_url_for_path(fpath, data_root),
                            "rel_path": str(f.get("rel_path") or ""),
                            "is_talking_head": bool(f.get("is_talking_head", False)),
                            "detail_reason": f.get("detail_reason") or "",
                            "sharpness": f.get("sharpness"),
                            "priority_score": f.get("priority_score"),
                        }
                    )

                for s in scout.get("sheets") or []:
                    spath = Path(s["path"]).resolve()
                    sheet_frames = s.get("frames") or []
                    sheets_out.append(
                        {
                            "index": int(s["index"]),
                            "path": str(spath),
                            "url": _media_url_for_path(spath, data_root),
                            "frame_indices": [int(sf["index"]) for sf in sheet_frames],
                            "frames": [str(sf["id"]) for sf in sheet_frames],
                            "timestamps": [str(sf["timestamp_label"]) for sf in sheet_frames],
                        }
                    )

                scout_summary = {
                    "duration_seconds": scout.get("duration_seconds"),
                    "candidate_count": scout.get("candidate_count"),
                    "selected_count": scout.get("selected_count"),
                    "sheet_count": scout.get("sheet_count"),
                    "yunet_used": bool(scout.get("yunet_used", False)),
                    "cv2_used": bool(scout.get("cv2_used", False)),
                    "stats": scout.get("stats") or {},
                }
                _atomic_write_json(
                    vision_dir / "scout_manifest.json",
                    {
                        "task_id": resolved_task_id,
                        "video_path": str(video_path),
                        **scout_summary,
                        "frames": frames_out,
                        "contact_sheets": sheets_out,
                        "updated_at": _utc_now_iso(),
                    },
                )
            elif not visual_warning:
                visual_warning = "未找到可用本地视频文件，已跳过关键帧抽取。"

        if visual_only and not frames_out:
            raise ValueError("没有有效语音或可用画面，请检查视频或调整课程片段。")

        # 5. 保存/合并 .request.json 快照（兼容 RetryTaskForm 与风格重写复用）
        request_snapshot["image_recognition"] = bool(illustrated)
        _atomic_write_json(note_dir / f"{resolved_task_id}.request.json", request_snapshot)

        final_status = TaskStatus.SUCCESS.value if was_already_success else TaskStatus.PREPARED.value

        illustration_guide = _build_illustration_guide(
            resolved_task_id,
            resolved_style,
            bool(illustrated),
            len(sheets_out),
            len(frames_out),
            is_image_post=is_image_post,
        )

        manifest: Dict[str, Any] = {
            "task_id": resolved_task_id,
            "status": final_status,
            "title": audio_meta.title or "未命名笔记",
            "source_url": video_url,
            "platform": resolved_platform,
            "duration": int(round(audio_meta.duration or 0)),
            "is_image_post": is_image_post,
            "media_kind": (audio_meta.raw_info or {}).get("media_kind") or ("gallery" if is_image_post else "video"),
            "style": resolved_style,
            "style_prompt": style_prompt,
            "group_id": effective_group_id,
            "section": cleaned_section,
            "illustrated": bool(illustrated),
            "manifest_file": str((note_dir / f"{resolved_task_id}.prepared.json").resolve()),
            "transcript_file": str(transcript_txt_file.resolve()),
            "transcript_segments_count": len(transcript.segments or []),
            "vision_dir": str(vision_dir.resolve()) if vision_dir is not None else None,
            "contact_sheets": sheets_out,
            "frames": frames_out,
            "illustration_guide": illustration_guide,
            "web_url": _frontend_note_url(resolved_task_id),
            "prepared_at": _utc_now_iso(),
        }
        if scout_summary:
            manifest["scout_summary"] = scout_summary
        if visual_only:
            manifest["visual_only"] = True
            manifest["illustration_guide"] = "本段没有可用口述，转写文件为空。仅按已核对的画面整理，明确证据限制。\n" + illustration_guide
        if visual_warning:
            manifest["visual_warning"] = visual_warning

        # 先落盘再发布就绪状态，避免打开笔记时还读不到素材清单。
        _atomic_write_json(note_dir / f"{resolved_task_id}.prepared.json", manifest)
        if not was_already_success:
            upsert_payload: Dict[str, Any] = {
                "video_id": audio_meta.video_id or resolved_task_id,
                "platform": resolved_platform,
                "title": audio_meta.title or "未命名笔记",
                "duration": int(round(audio_meta.duration or 0)),
                "cover_url": audio_meta.cover_url,
                "status": TaskStatus.PREPARED.value,
            }
            if group_id is not None or not existing_note:
                upsert_payload["group_id"] = effective_group_id
            library_dao.upsert_note(resolved_task_id, upsert_payload)
            if is_image_post:
                ready_msg = (
                    f"图文正文与 {len(frames_out)} 张高清原图已就绪，等待写入笔记正文"
                    if frames_out
                    else "长文正文已提取就绪，等待写入笔记正文"
                )
            else:
                ready_msg = "转写与关键画面已就绪，等待写入正文" if sheets_out else "转写已就绪，等待写入正文"
                if visual_only:
                    ready_msg = "本段没有语音，已提取关键画面，等待写入正文"
            update_status(
                resolved_task_id,
                TaskStatus.PREPARED,
                message=ready_msg,
                output_dir=note_dir,
                content_kind=detected_kind,
            )
        return manifest

    except Exception as exc:
        logger.error(f"备料流程失败 (task_id={resolved_task_id}): {exc}", exc_info=True)
        if not was_already_success:
            _set_status(TaskStatus.FAILED, message=str(exc))
        raise


def get_prepared_manifest(task_id: str) -> Dict[str, Any]:
    """读取指定任务的备料清单并同步数据库中的最新状态/标题/分组。"""
    valid_id = _validate_task_id(task_id)
    note_dir = _get_note_output_dir()
    manifest = _read_json_if_exists(note_dir / f"{valid_id}.prepared.json")
    if manifest is None:
        raise LookupError(f"未找到任务 {valid_id} 的备料清单")

    note = library_dao.get_note_metadata(valid_id)
    if note:
        manifest["status"] = note.get("status") or manifest.get("status")
        if note.get("title"):
            manifest["title"] = note["title"]
        manifest["group_id"] = note.get("group_id")
    manifest["web_url"] = _frontend_note_url(valid_id)
    return manifest


def list_prepared_notes(limit: int = 50) -> List[Dict[str, Any]]:
    """列出所有状态为 PREPARED（待精写）的笔记，并附带备料拼图与关键帧数量。"""
    clamped = max(1, min(int(limit or 50), 200))
    note_dir = _get_note_output_dir()
    items, _total = library_dao.list_notes(status=TaskStatus.PREPARED.value, page=1, page_size=clamped)

    results: List[Dict[str, Any]] = []
    for item in items:
        tid = str(item.get("id") or "")
        manifest = _read_json_if_exists(note_dir / f"{tid}.prepared.json") or {}
        frames = manifest.get("frames") if isinstance(manifest.get("frames"), list) else []
        sheets = manifest.get("contact_sheets") if isinstance(manifest.get("contact_sheets"), list) else []
        results.append(
            {
                **item,
                "task_id": tid,
                "style": manifest.get("style") or "detailed",
                "source_url": manifest.get("source_url") or "",
                "illustrated": bool(manifest.get("illustrated", bool(frames))),
                "manifest_file": str((note_dir / f"{tid}.prepared.json").resolve()) if manifest else None,
                "transcript_file": manifest.get("transcript_file"),
                "transcript_segments_count": int(manifest.get("transcript_segments_count") or 0),
                "frame_count": len(frames),
                "contact_sheet_count": len(sheets),
                "contact_sheets": sheets,
                "frames": frames,
                "vision_dir": manifest.get("vision_dir"),
                "web_url": _frontend_note_url(tid),
                "prepared_at": manifest.get("prepared_at"),
            }
        )
    return results


def _extract_heading_title(markdown: str) -> str:
    for line in (markdown or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            candidate = stripped[2:].strip()
            if candidate:
                return candidate[:120]
    return ""


def _build_gallery_markdown_from_embedded(
    embedded_images: List[Dict[str, str]],
    frame_by_url: Dict[str, Dict[str, Any]],
    author_agent: str,
) -> str:
    lines = [
        "## 画面识别",
        "",
        f"> {author_agent} · 原生视觉直读图文配图索引。以下为笔记正文精选嵌入的高清关键帧画面。",
        "",
    ]
    for idx, img in enumerate(embedded_images, start=1):
        url = img["url"]
        alt = img["alt"] or f"关键帧 #{idx}"
        meta = frame_by_url.get(url) or {}
        ts_label = str(meta.get("timestamp_label") or "").strip()
        heading = f"### {ts_label} · {alt}" if ts_label and ts_label not in alt else f"### {alt}"
        lines.extend([heading, "", f"![{alt}]({url})", ""])
    return "\n".join(lines).strip() + "\n"


def _build_gallery_markdown_from_notes(
    visual_notes: List[Dict[str, Any]],
    author_agent: str,
) -> str:
    lines = [
        "## 画面识别",
        "",
        f"> {author_agent} · 原生视觉直读关键帧观察。",
        "",
    ]
    for idx, entry in enumerate(visual_notes, start=1):
        if not isinstance(entry, dict):
            continue
        ts_label = str(entry.get("timestamp_label") or "").strip()
        if not ts_label and entry.get("timestamp_ms") is not None:
            ts_label = _format_segment_time(float(entry["timestamp_ms"]) / 1000.0)
        lines.extend([f"### {ts_label or f'画面 #{idx}'}", ""])
        url = str(entry.get("url") or "").strip()
        if url:
            lines.extend([f"![{entry.get('caption') or '关键帧'}]({url})", ""])
        for key, label in (
            ("visible_facts", "画面事实"),
            ("screen_text", "屏幕文字"),
            ("actions", "动作"),
            ("shot_notes", "镜头观察"),
            ("inferences", "模型推断（需复核）"),
        ):
            vals = entry.get(key) or []
            if isinstance(vals, str) and vals.strip():
                vals = [vals.strip()]
            if isinstance(vals, list) and vals:
                lines.extend([f"**{label}**", "", *[f"- {v}" for v in vals if str(v).strip()], ""])
    return "\n".join(lines).strip() + "\n"


def commit_note_content(
    task_id: str,
    markdown: str,
    *,
    style: Optional[str] = None,
    title: Optional[str] = None,
    group_id: Optional[str] = None,
    visual_markdown: Optional[str] = None,
    visual_notes: Optional[List[Dict[str, Any]]] = None,
    author_agent: str = "host-agent",
) -> Dict[str, Any]:
    """将宿主 Agent（AGY / Codex）撰写的图文笔记原子写回拾知小屋，并同步图库与 ChromaDB 向量索引。"""
    valid_id = _validate_task_id(task_id)
    cleaned_md = _strip_markdown_fence(markdown)
    if not cleaned_md:
        raise ValueError("提交的笔记正文 markdown 不能为空")

    note_dir = _get_note_output_dir()
    note_json_path = note_dir / f"{valid_id}.json"
    md_path = note_dir / f"{valid_id}_markdown.md"
    prepared_path = note_dir / f"{valid_id}.prepared.json"

    existing_json = _read_json_if_exists(note_json_path) or {}
    existing_prepared = _read_json_if_exists(prepared_path) or {}
    existing_req = _read_json_if_exists(note_dir / f"{valid_id}.request.json") or {}
    existing_audio = _read_json_if_exists(note_dir / f"{valid_id}_audio.json")
    existing_transcript = _read_json_if_exists(note_dir / f"{valid_id}_transcript.json")
    existing_db = library_dao.get_note_metadata(valid_id)

    # 1. 保留完整的 audio_meta 与 transcript
    audio_meta: Dict[str, Any] = {}
    if isinstance(existing_audio, dict) and existing_audio:
        audio_meta = dict(existing_audio)
    elif isinstance(existing_json.get("audio_meta"), dict) and existing_json["audio_meta"]:
        audio_meta = dict(existing_json["audio_meta"])
    else:
        audio_meta = {
            "file_path": "",
            "title": (existing_prepared.get("title") or (existing_db or {}).get("title") or ""),
            "duration": existing_prepared.get("duration") or (existing_db or {}).get("duration") or 0,
            "cover_url": (existing_db or {}).get("cover_url"),
            "platform": existing_prepared.get("platform") or existing_req.get("platform") or (existing_db or {}).get("platform") or "generic",
            "video_id": (existing_db or {}).get("video_id") or valid_id,
            "raw_info": {},
            "video_path": None,
        }

    transcript_data: Dict[str, Any] = {}
    if isinstance(existing_transcript, dict) and existing_transcript:
        transcript_data = dict(existing_transcript)
    elif isinstance(existing_json.get("transcript"), dict) and existing_json["transcript"]:
        transcript_data = dict(existing_json["transcript"])

    # 2. 解析标题、风格、来源链接与分组
    final_title = (
        str(title or "").strip()
        or str(audio_meta.get("title") or "").strip()
        or str(existing_prepared.get("title") or "").strip()
        or str((existing_db or {}).get("title") or "").strip()
        or _extract_heading_title(cleaned_md)
        or "未命名笔记"
    )
    if final_title.startswith("正在备料") or final_title.startswith("正在解析"):
        heading = _extract_heading_title(cleaned_md)
        if heading:
            final_title = heading
    audio_meta["title"] = final_title

    final_style = (
        str(style or "").strip()
        or str(existing_prepared.get("style") or "").strip()
        or str(existing_req.get("style") or "").strip()
        or str(existing_json.get("style") or "").strip()
        or "detailed"
    )

    source_url = (
        str(existing_prepared.get("source_url") or "").strip()
        or str(existing_req.get("video_url") or "").strip()
        or _extract_existing_source_url(valid_id, {"audio_meta": audio_meta, "markdown": existing_json.get("markdown", "")})
    )
    final_markdown = prepend_source_link(cleaned_md, source_url) if source_url else cleaned_md
    final_markdown = final_markdown or cleaned_md

    agent_label = str(author_agent or "host-agent").strip() or "host-agent"

    # 3. 提取正文中内联引用的 /media/vision/{task_id}/... 截图并同步关键帧图库
    embedded_images = extract_embedded_vision_images(valid_id, final_markdown)
    cleaned_visual_md = _strip_markdown_fence(visual_markdown) if visual_markdown else ""
    has_visual_notes = bool(isinstance(visual_notes, list) and visual_notes)

    if embedded_images or cleaned_visual_md or has_visual_notes:
        vision_dir = visual_analysis._directory(valid_id, "keyframes")
        scout_manifest = _read_json_if_exists(vision_dir / "scout_manifest.json") or {}
        catalog_frames = (
            scout_manifest.get("frames")
            if isinstance(scout_manifest.get("frames"), list) and scout_manifest.get("frames")
            else (existing_prepared.get("frames") if isinstance(existing_prepared.get("frames"), list) else [])
        )
        frame_by_url: Dict[str, Dict[str, Any]] = {}
        for item in catalog_frames:
            if isinstance(item, dict) and item.get("url"):
                frame_by_url[str(item["url"])] = item

        gallery_frames: List[Dict[str, Any]] = []
        if embedded_images:
            for idx, img in enumerate(embedded_images, start=1):
                matched = frame_by_url.get(img["url"])
                if matched:
                    gallery_frames.append(
                        {
                            "id": matched.get("id") or f"kf-{idx:04d}",
                            "index": int(matched.get("index") or idx),
                            "timestamp_ms": int(matched.get("timestamp_ms") or 0),
                            "timestamp_label": str(matched.get("timestamp_label") or ""),
                            "url": img["url"],
                            "caption": img["alt"],
                        }
                    )
                else:
                    gallery_frames.append(
                        {
                            "id": f"kf-{idx:04d}",
                            "index": idx,
                            "timestamp_ms": 0,
                            "timestamp_label": "",
                            "url": img["url"],
                            "caption": img["alt"],
                        }
                    )
        else:
            for item in catalog_frames:
                if isinstance(item, dict) and item.get("url"):
                    gallery_frames.append(
                        {
                            "id": item.get("id") or "",
                            "index": int(item.get("index") or 0),
                            "timestamp_ms": int(item.get("timestamp_ms") or 0),
                            "timestamp_label": str(item.get("timestamp_label") or ""),
                            "url": str(item["url"]),
                        }
                    )

        if cleaned_visual_md:
            final_visual_md = cleaned_visual_md
        elif has_visual_notes and visual_notes is not None:
            final_visual_md = _build_gallery_markdown_from_notes(visual_notes, agent_label)
        else:
            final_visual_md = _build_gallery_markdown_from_embedded(embedded_images, frame_by_url, agent_label)

        if has_visual_notes and visual_notes is not None:
            jsonl_lines = [json.dumps(item, ensure_ascii=False) for item in visual_notes if isinstance(item, dict)]
            _atomic_write_text(vision_dir / "visual_notes.jsonl", "\n".join(jsonl_lines) + ("\n" if jsonl_lines else ""))

        vision_payload: Dict[str, Any] = {
            "status": "done",
            "mode": "keyframes",
            "model": agent_label,
            "provider_id": "host-agent",
            "engine": "native-host-agent",
            "frame_count": len(gallery_frames),
            "frames": gallery_frames,
            "markdown": final_visual_md,
            "embedded_images": embedded_images,
            "updated_at": _utc_now_iso(),
        }
        _atomic_write_json(vision_dir / "result.json", vision_payload)
        _atomic_write_json(vision_dir / "state.json", vision_payload)

    # 4. 原子写入主笔记 JSON 和 Markdown
    note_payload: Dict[str, Any] = {
        **existing_json,
        "markdown": final_markdown,
        "transcript": transcript_data,
        "audio_meta": audio_meta,
        "style": final_style,
        "author_agent": agent_label,
        "embedded_images": embedded_images,
    }
    _atomic_write_json(note_json_path, note_payload)
    _atomic_write_text(md_path, final_markdown)

    # 5. 更新 SQLite 笔记库
    upsert_data: Dict[str, Any] = {
        "video_id": audio_meta.get("video_id") or (existing_db or {}).get("video_id") or valid_id,
        "platform": audio_meta.get("platform") or existing_prepared.get("platform") or (existing_db or {}).get("platform") or "generic",
        "title": final_title,
        "duration": int(round(float(audio_meta.get("duration") or existing_prepared.get("duration") or (existing_db or {}).get("duration") or 0))),
        "cover_url": audio_meta.get("cover_url") or (existing_db or {}).get("cover_url"),
        "status": TaskStatus.SUCCESS.value,
    }
    if group_id is not None:
        upsert_data["group_id"] = group_id or None
    elif not existing_db and existing_prepared.get("group_id") is not None:
        upsert_data["group_id"] = existing_prepared.get("group_id")

    upserted = library_dao.upsert_note(valid_id, upsert_data)

    # 同步刷新 .prepared.json 状态为 SUCCESS（保留原拼图清单供后续查阅）
    if existing_prepared:
        existing_prepared["status"] = TaskStatus.SUCCESS.value
        existing_prepared["title"] = final_title
        existing_prepared["style"] = final_style
        existing_prepared["group_id"] = upserted.get("group_id")
        existing_prepared["committed_at"] = _utc_now_iso()
        existing_prepared["author_agent"] = agent_label
        _atomic_write_json(prepared_path, existing_prepared)

    raw_meta_info = audio_meta.get("raw_info") if isinstance(audio_meta.get("raw_info"), dict) else {}
    committed_kind = (
        str(raw_meta_info.get("media_kind") or "gallery")
        if raw_meta_info.get("is_image_post") or existing_prepared.get("is_image_post")
        else ("audio" if raw_meta_info.get("is_audio_only") else "video")
    )
    update_status(
        valid_id,
        TaskStatus.SUMMARIZING,
        message="已结合正文与原图素材完成结构化图文笔记撰写" if embedded_images else "已完成结构化知识笔记撰写",
        output_dir=note_dir,
        content_kind=committed_kind,
    )
    update_status(
        valid_id,
        TaskStatus.SAVING,
        message="正在写入本地笔记库与检索索引…",
        output_dir=note_dir,
        content_kind=committed_kind,
    )
    update_status(
        valid_id,
        TaskStatus.SUCCESS,
        message="图文笔记已保存到笔记库" if embedded_images else "笔记已保存到笔记库",
        output_dir=note_dir,
        content_kind=committed_kind,
    )

    # 6. 刷新 ChromaDB 向量索引（失败不阻断写入）
    from app.services.vector_store import refresh_index
    refresh_index(valid_id)

    return {
        "task_id": valid_id,
        "status": TaskStatus.SUCCESS.value,
        "title": final_title,
        "style": final_style,
        "group_id": upserted.get("group_id"),
        "markdown_length": len(final_markdown),
        "embedded_images_count": len(embedded_images),
        "embedded_images": embedded_images,
        "web_url": _frontend_note_url(valid_id),
    }


def illustrate_existing_note(
    task_id: str,
    *,
    provider_id: Optional[str] = None,
    model_name: Optional[str] = None,
    style: Optional[str] = None,
    mode: str = "keyframes",
    public_upload_consent: bool = False,
) -> Dict[str, Any]:
    """一键将已有纯文字笔记升级为内联配图的图文笔记（必要时自动执行关键帧画面识别 + 融合重写）。"""
    valid_id = _validate_task_id(task_id)
    if mode not in ("keyframes", "agent-clips"):
        raise ValueError("不支持的画面识别模式")

    note_dir = _get_note_output_dir()
    note_json_path = note_dir / f"{valid_id}.json"
    if not note_json_path.is_file():
        raise ValueError("笔记文件不存在，无法升级为图文笔记。")

    note_data = _read_json_if_exists(note_json_path) or {}
    audio_meta = note_data.get("audio_meta") if isinstance(note_data.get("audio_meta"), dict) else {}
    transcript = note_data.get("transcript") if isinstance(note_data.get("transcript"), dict) else {}
    existing_req = _read_json_if_exists(note_dir / f"{valid_id}.request.json") or {}

    fallback_style = (
        str(note_data.get("style") or "").strip()
        or str(existing_req.get("style") or "").strip()
        or None
    )
    resolved_style, _ = _resolve_style_and_prompt(style, fallback_style=fallback_style)

    # 1. 检查当前模式画面识别是否已经完成；未完成则执行 visual_analysis.analyze
    vision_dir = visual_analysis._directory(valid_id, mode)
    existing_visual = _read_json_if_exists(vision_dir / "result.json")
    if not existing_visual or existing_visual.get("status") != "done" or not str(existing_visual.get("markdown") or "").strip():
        existing_visual = visual_analysis.status(valid_id, mode)

    if not existing_visual or existing_visual.get("status") != "done" or not str(existing_visual.get("markdown") or "").strip():
        gallery_imgs = visual_analysis.find_gallery_images(audio_meta)
        if gallery_imgs:
            raw_caps = (audio_meta.get("raw_info") or {}).get("gallery_captions") if isinstance(audio_meta.get("raw_info"), dict) else None
            visual_analysis.analyze_gallery(
                gallery_imgs,
                valid_id,
                transcript=transcript,
                caption=str(audio_meta.get("title") or "图文笔记"),
                captions=raw_caps if isinstance(raw_caps, list) else None,
            )
        else:
            if mode == "agent-clips" and not public_upload_consent:
                raise ValueError("请先同意将转写发送至 LongCat 并将自动选出的片段上传至 Uguu 公网临时空间。")
            video_path = visual_analysis.find_video(audio_meta)
            if video_path is None:
                raw_vpath = audio_meta.get("video_path")
                if raw_vpath and Path(raw_vpath).is_file() and Path(raw_vpath).suffix.lower() in _VIDEO_SUFFIXES:
                    video_path = Path(raw_vpath).resolve()

            if video_path is None:
                source_url = (
                    str(existing_req.get("video_url") or "").strip()
                    or _extract_existing_source_url(valid_id, note_data)
                )
                platform = (
                    str(existing_req.get("platform") or "").strip()
                    or str(audio_meta.get("platform") or "").strip()
                )
                section = str(existing_req.get("section") or "").strip() or None
                if source_url:
                    resolved_url, resolved_platform = resolve_prepare_source(source_url, platform=platform or "auto")
                    helper = _create_note_generator(suppress_status=True)
                    downloader = helper._get_downloader(resolved_platform)
                    dl_video = _call_with_section(downloader.download_video, resolved_url, section=section, high_detail=True)
                    if dl_video and Path(dl_video).is_file() and Path(dl_video).suffix.lower() in _VIDEO_SUFFIXES:
                        video_path = Path(dl_video).resolve()
                        audio_meta["video_path"] = str(video_path)
                        note_data["audio_meta"] = audio_meta
                        _atomic_write_json(note_json_path, note_data)
                        audio_cache_path = note_dir / f"{valid_id}_audio.json"
                        if audio_cache_path.is_file():
                            cached_a = _read_json_if_exists(audio_cache_path) or {}
                            cached_a["video_path"] = str(video_path)
                            _atomic_write_json(audio_cache_path, cached_a)

            if video_path is None:
                raise ValueError("本地没有这篇笔记的视频或图文缓存，且无法自动重新下载媒体以提取关键画面。")

            title = str(audio_meta.get("title") or "视频笔记")
            visual_analysis.analyze(
                video_path,
                valid_id,
                mode=mode,
                transcript=transcript,
                caption=title,
                public_upload_consent=mode == "agent-clips" and public_upload_consent,
                course_detail=resolved_style == "skill",
            )

    # 2. 按目标风格结合画面证据重写
    rewritten = rewrite_note_with_style(
        task_id=valid_id,
        style=resolved_style,
        provider_id=provider_id,
        model_name=model_name,
        include_visual=True,
        visual_mode=mode,
    )
    embedded = extract_embedded_vision_images(valid_id, rewritten.get("markdown") or "")
    return {
        **rewritten,
        "task_id": valid_id,
        "mode": mode,
        "embedded_images_count": len(embedded),
        "embedded_images": embedded,
    }
