"""在目标目录写入唯一临时文件，完整写入后才替换正式文件。"""
import json
import uuid
from dataclasses import asdict, is_dataclass
from pathlib import Path

import orjson


def _replace(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def atomic_text(path: Path, text: str) -> None:
    _replace(path, text.encode("utf-8"))


def atomic_json(path: Path, data) -> None:
    try:
        content = orjson.dumps(data, option=orjson.OPT_NON_STR_KEYS)
    except TypeError:
        # 个别平台返回超长整数，保留原来的 JSON 序列化兼容性。
        def encode(value):
            if is_dataclass(value):
                return asdict(value)
            raise TypeError(f"无法序列化 {type(value).__name__}")

        content = json.dumps(data, ensure_ascii=False, default=encode).encode("utf-8")
    _replace(path, content)
