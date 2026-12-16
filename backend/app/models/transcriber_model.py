"""语音转写分段与全文结构模型。"""

from dataclasses import dataclass
from typing import Any


@dataclass
class TranscriptSegment:
    """单条带起止秒数的转写字幕片段。"""

    start: float
    end: float
    text: str


@dataclass
class TranscriptResult:
    """完整语音转写输出，含合并全文与时间轴分段。"""

    language: str | None
    full_text: str
    segments: list[TranscriptSegment]
    raw: dict[str, Any] | None = None
