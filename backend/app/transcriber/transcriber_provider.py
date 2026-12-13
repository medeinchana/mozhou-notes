import threading
from enum import Enum
from typing import Optional

from app.transcriber.bcut import BcutTranscriber
from app.transcriber.funasr_transcriber import FunASRTranscriber, normalize_hotwords
from app.transcriber.groq import GroqTranscriber
from app.transcriber.kuaishou import KuaishouTranscriber
from app.utils.logger import get_logger

logger = get_logger(__name__)


class TranscriberType(str, Enum):
    FUNASR = "funasr"
    BCUT = "bcut"
    KUAISHOU = "kuaishou"
    GROQ = "groq"


logger.info("初始化转录服务提供器")

# 转录器单例缓存
_transcribers = {
    TranscriberType.FUNASR: None,
    TranscriberType.BCUT: None,
    TranscriberType.KUAISHOU: None,
    TranscriberType.GROQ: None,
}

# Cache instances together with their constructor configuration so hotword/device
# updates take effect immediately (while FunASR's heavy AutoModel stays a singleton).
_transcriber_configs = {key: None for key in _transcribers}
_transcriber_init_lock = threading.Lock()


def _init_transcriber(key: TranscriberType, cls, *args, **kwargs):
    init_config = (args, tuple(sorted(kwargs.items())))
    with _transcriber_init_lock:
        instance = _transcribers[key]
        if instance is None or _transcriber_configs[key] != init_config:
            action = "创建" if instance is None else "按新配置重新创建"
            logger.info(f"{action} {cls.__name__} 实例: {key}")
            try:
                new_instance = cls(*args, **kwargs)
            except Exception as e:
                logger.error(f"{cls.__name__} 创建失败: {e}")
                raise
            _transcribers[key] = new_instance
            _transcriber_configs[key] = init_config
            logger.info(f"{cls.__name__} 创建成功")
        return _transcribers[key]


def _load_configured_hotwords() -> str:
    try:
        from app.services.transcriber_config_manager import TranscriberConfigManager

        return normalize_hotwords(TranscriberConfigManager().get_hotwords())
    except Exception:
        return ""


def get_funasr_transcriber(device: str = "cuda", hotwords: Optional[str] = None):
    resolved_hotwords = (
        _load_configured_hotwords() if hotwords is None else normalize_hotwords(hotwords)
    )
    return _init_transcriber(
        TranscriberType.FUNASR,
        FunASRTranscriber,
        device=device,
        hotwords=resolved_hotwords,
    )


def get_groq_transcriber():
    return _init_transcriber(TranscriberType.GROQ, GroqTranscriber)


def get_bcut_transcriber():
    return _init_transcriber(TranscriberType.BCUT, BcutTranscriber)


def get_kuaishou_transcriber():
    return _init_transcriber(TranscriberType.KUAISHOU, KuaishouTranscriber)


def get_transcriber(
    transcriber_type: str = "funasr",
    model_size: Optional[str] = None,
    device: str = "cuda",
    hotwords: Optional[str] = None,
):
    """
    获取指定类型的转录器实例。

    参数:
        transcriber_type: 支持 "funasr", "bcut", "kuaishou", "groq"
        model_size: 向后兼容保留参数（FunASR 忽略此参数）
        device: 设备类型（如 cuda / cpu），仅 FunASR 使用
        hotwords: 全局热词（为空格分隔字符串；传 None 时自动从 TranscriberConfigManager 读取）
    """
    _ = model_size  # kept for backward compatibility with callers passing model_size
    logger.info(f"请求转录器类型: {transcriber_type}")

    try:
        transcriber_enum = TranscriberType(transcriber_type)
    except ValueError:
        logger.warning(f'未知或已淘汰的转录器类型 "{transcriber_type}"，默认使用 funasr')
        transcriber_enum = TranscriberType.FUNASR

    if transcriber_enum == TranscriberType.FUNASR:
        return get_funasr_transcriber(device=device, hotwords=hotwords)

    if transcriber_enum == TranscriberType.BCUT:
        return get_bcut_transcriber()

    if transcriber_enum == TranscriberType.KUAISHOU:
        return get_kuaishou_transcriber()

    if transcriber_enum == TranscriberType.GROQ:
        return get_groq_transcriber()

    logger.warning(f'未识别转录器类型 "{transcriber_type}"，使用 funasr 作为默认')
    return get_funasr_transcriber(device=device, hotwords=hotwords)
