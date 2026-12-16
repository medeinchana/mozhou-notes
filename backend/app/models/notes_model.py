"""笔记生成完整产物模型。"""

from dataclasses import dataclass

from app.models.audio_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult


@dataclass
class NoteResult:
    """单次笔记生成任务的最终输出（Markdown 正文 + 转写 + 媒体元信息）。"""

    markdown: str
    transcript: TranscriptResult
    audio_meta: AudioDownloadResult
