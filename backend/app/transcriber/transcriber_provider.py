"""墨舟笔记语音转写引擎注册表与配置感知单例池。"""
from __future__ import annotations

import threading
from enum import Enum
from typing import Any

from app.transcriber.aliyun import AliyunTranscriber
from app.transcriber.bcut import BcutTranscriber
from app.transcriber.funasr_transcriber import FunASRTranscriber, normalize_hotwords
from app.transcriber.groq import GroqTranscriber
from app.utils.logger import get_logger

logger = get_logger(__name__)


class TranscriberType(str, Enum):
    """当前受支持的语音转写引擎枚举（历史 Whisper 变体自动平滑迁移至 FunASR）。"""

    FUNASR = "funasr"
    BCUT = "bcut"
    ALIYUN = "aliyun"
    GROQ = "groq"


_transcribers: dict[TranscriberType, Any] = {kind: None for kind in TranscriberType}
_transcriber_configs: dict[TranscriberType, tuple[Any, ...] | None] = {
    kind: None for kind in TranscriberType
}
_REGISTRY_LOCK = threading.Lock()


def _acquire_or_build(
    kind: TranscriberType,
    factory_cls: type[Any],
    *args: Any,
    **kwargs: Any,
) -> Any:
    signature = (args, tuple(sorted(kwargs.items())))
    with _REGISTRY_LOCK:
        cached = _transcribers.get(kind)
        if cached is None or _transcriber_configs.get(kind) != signature:
            verb = "初始化" if cached is None else "按新参数重建"
            logger.info("%s转写器实例: %s (%s)", verb, factory_cls.__name__, kind.value)
            instance = factory_cls(*args, **kwargs)
            _transcribers[kind] = instance
            _transcriber_configs[kind] = signature
        return _transcribers[kind]


def _load_configured_hotwords() -> str:
    try:
        from app.services.transcriber_config_manager import TranscriberConfigManager

        return normalize_hotwords(TranscriberConfigManager().get_hotwords())
    except Exception:
        return ""


def get_funasr_transcriber(device: str = "cuda", hotwords: str | None = None) -> Any:
    effective_hotwords = (
        _load_configured_hotwords() if hotwords is None else normalize_hotwords(hotwords)
    )
    return _acquire_or_build(
        TranscriberType.FUNASR,
        FunASRTranscriber,
        device=device,
        hotwords=effective_hotwords,
    )


def get_bcut_transcriber() -> Any:
    return _acquire_or_build(TranscriberType.BCUT, BcutTranscriber)


def get_aliyun_transcriber() -> Any:
    return _acquire_or_build(TranscriberType.ALIYUN, AliyunTranscriber)


def get_groq_transcriber() -> Any:
    return _acquire_or_build(TranscriberType.GROQ, GroqTranscriber)


def get_transcriber(
    transcriber_type: str = "funasr",
    model_size: str | None = None,
    device: str = "cuda",
    hotwords: str | None = None,
) -> Any:
    """按引擎类型与热词/设备配置获取转写器单例（对已淘汰的 Whisper 类型平滑回退至 FunASR）。"""
    _ = model_size
    try:
        resolved_kind = TranscriberType(transcriber_type)
    except ValueError:
        logger.warning("检测到未注册或历史遗留的转写器类型 %r，自动切换为 funasr", transcriber_type)
        resolved_kind = TranscriberType.FUNASR

    if resolved_kind is TranscriberType.BCUT:
        return get_bcut_transcriber()
    if resolved_kind is TranscriberType.ALIYUN:
        return get_aliyun_transcriber()
    if resolved_kind is TranscriberType.GROQ:
        return get_groq_transcriber()
    return get_funasr_transcriber(device=device, hotwords=hotwords)


__all__ = [
    "AliyunTranscriber",
    "BcutTranscriber",
    "FunASRTranscriber",
    "GroqTranscriber",
    "TranscriberType",
    "get_aliyun_transcriber",
    "get_bcut_transcriber",
    "get_funasr_transcriber",
    "get_groq_transcriber",
    "get_transcriber",
]
