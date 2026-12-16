"""大模型总结输入载荷模型。"""

from dataclasses import dataclass
from typing import Any

from app.models.transcriber_model import TranscriptSegment


@dataclass
class GPTSource:
    """封装送往 LLM 总结器的字幕分段、风格、视觉图片与断点续跑标识。"""

    segment: list[TranscriptSegment] | list[Any]
    title: str
    tags: str | list[str]
    screenshot: bool | None = False
    link: bool | None = False
    style: str | None = None
    extras: str | None = None
    _format: list[str] | None = None
    video_img_urls: list[str] | None = None
    checkpoint_key: str | None = None
    visual_only: bool = False
