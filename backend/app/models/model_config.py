"""LLM 模型运行时连接配置模型。"""

from dataclasses import dataclass
from datetime import datetime


@dataclass
class ModelConfig:
    """描述单个模型供应商与模型名称的运行时调用参数。"""

    name: str
    provider: str
    api_key: str
    base_url: str
    model_name: str
    created_at: datetime | None = None
    provider_id: str | None = None
