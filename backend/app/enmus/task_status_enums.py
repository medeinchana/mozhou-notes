"""笔记生成与素材准备任务状态枚举。"""
from __future__ import annotations

from enum import StrEnum


class TaskStatus(StrEnum):
    PENDING = "PENDING"
    PARSING = "PARSING"
    DOWNLOADING = "DOWNLOADING"
    TRANSCRIBING = "TRANSCRIBING"
    VISUAL_ANALYZING = "VISUAL_ANALYZING"
    SUMMARIZING = "SUMMARIZING"
    FORMATTING = "FORMATTING"
    SAVING = "SAVING"
    PREPARED = "PREPARED"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"

    @classmethod
    def description(cls, status: str | TaskStatus) -> str:
        return _STATUS_LABELS.get(str(status), "未知状态")


_STATUS_LABELS: dict[str, str] = {
    TaskStatus.PENDING: "排队中",
    TaskStatus.PARSING: "解析链接",
    TaskStatus.DOWNLOADING: "下载中",
    TaskStatus.TRANSCRIBING: "转录中",
    TaskStatus.VISUAL_ANALYZING: "画面识别中",
    TaskStatus.SUMMARIZING: "总结中",
    TaskStatus.FORMATTING: "格式化中",
    TaskStatus.SAVING: "保存中",
    TaskStatus.PREPARED: "素材已就绪",
    TaskStatus.SUCCESS: "完成",
    TaskStatus.FAILED: "失败",
}
