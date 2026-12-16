"""LLM 总结与模型枚举抽象基类。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.models.gpt_model import GPTSource


class GPT(ABC):
    """统一的笔记总结与多模态消息构造接口。"""

    @abstractmethod
    def summarize(self, source: GPTSource) -> str:
        """将转写分段与可选视觉素材总结为结构化 Markdown 笔记。"""

    @abstractmethod
    def create_messages(self, segments: list[Any], **kwargs: Any) -> list[dict[str, Any]]:
        """构造兼容 OpenAI Chat Completions 规范的消息列表。"""

    @abstractmethod
    def list_models(self) -> Any:
        """列出当前供应商可用的模型集合。"""
