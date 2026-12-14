"""按来源串行准备素材。索引只引用任务的本地文件，不保存正文、密钥或媒体链接。"""
import hashlib
import json
import logging
import os
import re
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock

from app.utils.atomic_file import atomic_json
from app.utils.link_router import parse_section

logger = logging.getLogger(__name__)


def digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def file_signature(path: Path) -> str:
    stat = path.stat()
    return digest(str(path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ino)


def _source_key(generator, downloader, url, platform, quality, section):
    # 网页、图集、直播和可变的媒体直链不跨任务复用。
    if platform == "local":
        source = downloader.resolve_local_path(url)
        if source.suffix.lower() in (".json", ".jpg", ".jpeg", ".png", ".webp"):
            return None
        url = file_signature(source)
    elif platform not in ("bilibili", "youtube", "douyin", "kuaishou", "tiktok", "x"):
        return None
    # 使用完整规范链接，保留分 P。笔记风格、文字模型和分组不影响素材。
    engine = getattr(generator, "transcriber_type", "")
    backup = getattr(generator, "fallback_type", "")
    return digest(
        "media-v1", platform, url, parse_section(section), getattr(quality, "value", quality),
        engine, backup, getattr(generator, "hotwords", "") if "funasr" in (engine, backup) else "",
        os.getenv("GROQ_TRANSCRIBER_MODEL") if "groq" in (engine, backup) else None,
        os.getenv("SHIZHI_DATA_ROOT"), os.getenv("VIDEO_MAX_HEIGHT"),
    )


def _snapshot(root, task_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise ValueError("无效缓存标识")
    paths = [root / f"{task_id}_{kind}.json" for kind in ("audio", "transcript")]
    audio, transcript = (json.loads(p.read_bytes()) for p in paths)
    if (audio.get("raw_info") or {}).get("is_image_post") or not transcript.get("segments"):
        raise ValueError("非音视频或无可用字幕")
    # 有平台字幕的任务可能只探测了元数据，并没有实际下载音频。
    stamps = [file_signature(Path(p)) if p and Path(p).is_file() else None
              for p in (audio.get("file_path"), audio.get("video_path"))]
    signature = digest(audio, transcript, stamps)
    return audio, transcript, signature


@contextmanager
def reuse_materials(root, task_id, generator, downloader, url, platform, quality, section):
    audio = root / f"{task_id}_audio.json"
    transcript = root / f"{task_id}_transcript.json"
    # 既有任务（包括客户端预取字幕）优先，不能将用户提供的字幕传播到其他任务。
    if not task_id or not url or transcript.exists() or (root / f"{task_id}.json").exists():
        yield False
        return
    key = _source_key(generator, downloader, str(url), platform, quality, section)
    if not key:
        yield False
        return

    index = root / ".materials" / f"{key}.json"
    index.parent.mkdir(exist_ok=True)
    with FileLock(index.with_suffix(".lock")):
        hit = False
        if not audio.exists() and index.is_file():
            try:
                ref = json.loads(index.read_bytes())
                meta, text, signature = _snapshot(root, ref["task"])
                if signature == ref["signature"]:
                    atomic_json(audio, meta)
                    atomic_json(transcript, text)
                    hit = True
            except (OSError, KeyError, TypeError, AttributeError, ValueError):
                logger.info("原任务素材已删除或失效，将重新获取")
        yield hit
        if audio.is_file() and transcript.is_file():
            try:
                _, _, signature = _snapshot(root, task_id)
                atomic_json(index, {"task": task_id, "signature": signature})
            except (OSError, TypeError, AttributeError, ValueError):
                logger.debug("跳过无法复用的素材", exc_info=True)
