"""音频转写引擎配置管理器（带 mtime 缓存与原子持久化）。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any

PAID_TRANSCRIBER_TYPES = ("aliyun", "groq")
FALLBACK_TRANSCRIBER_TYPES = ("funasr", *PAID_TRANSCRIBER_TYPES)
VALID_TRANSCRIBER_TYPES = ("bcut", *FALLBACK_TRANSCRIBER_TYPES)
LEGACY_TRANSCRIBER_TYPES = ("fast-whisper", "mlx-whisper", "kuaishou")
FUNASR_DEFAULT_MODEL_NAME = "seaco-paraformer-zh"

_HOTWORD_SPLIT_RE = re.compile(r"[\s,，、;；]+")
_CACHE_LOCK = threading.Lock()
_ASR_CONFIG_CACHE: dict[Path, tuple[int, int, dict[str, Any]]] = {}


def _normalize_transcriber_type(raw_type: str | None) -> str:
    value = (raw_type or "").strip()
    if value == "kuaishou":
        return "bcut"
    if value in VALID_TRANSCRIBER_TYPES:
        return value
    return "funasr"


def _normalize_hotwords(raw_hotwords: str | None) -> str:
    if not raw_hotwords:
        return ""
    tokens = [tok for tok in _HOTWORD_SPLIT_RE.split(str(raw_hotwords).strip()) if tok]
    return " ".join(tokens)


class TranscriberConfigManager:
    """管理转写引擎类型、备用降级策略与热词表配置。"""

    def __init__(self, filepath: str | Path = "config/transcriber.json") -> None:
        self.path = Path(filepath)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_key = self.path.resolve()

    def _read(self) -> dict[str, Any]:
        try:
            info = self.path.stat()
        except FileNotFoundError:
            with _CACHE_LOCK:
                _ASR_CONFIG_CACHE.pop(self._cache_key, None)
            return {}
        except OSError:
            return {}

        stamp = (info.st_mtime_ns, info.st_size)
        with _CACHE_LOCK:
            cached = _ASR_CONFIG_CACHE.get(self._cache_key)
            if cached is not None and (cached[0], cached[1]) == stamp:
                return dict(cached[2])

        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            data = loaded if isinstance(loaded, dict) else {}
        except Exception:
            return {}

        with _CACHE_LOCK:
            _ASR_CONFIG_CACHE[self._cache_key] = (stamp[0], stamp[1], dict(data))
        return dict(data)

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), prefix=f".{self.path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.flush()
            os.replace(tmp_name, self.path)
            info = self.path.stat()
            with _CACHE_LOCK:
                _ASR_CONFIG_CACHE[self._cache_key] = (info.st_mtime_ns, info.st_size, dict(data))
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def get_config(self) -> dict[str, Any]:
        """读取当前转写配置，并对旧版本地/快手引擎执行安全无损迁移。"""
        data = self._read()
        raw_type = data.get("transcriber_type")
        if raw_type is None:
            raw_type = "funasr" if self.path.exists() else os.getenv("TRANSCRIBER_TYPE", "bcut")

        ttype = _normalize_transcriber_type(raw_type)
        hotwords = _normalize_hotwords(data.get("hotwords", os.getenv("FUNASR_HOTWORDS", "")))

        fallback = data.get("fallback_type", "funasr")
        if ttype != "bcut" or fallback not in FALLBACK_TRANSCRIBER_TYPES:
            fallback = ""
        if raw_type != "bcut" and fallback in PAID_TRANSCRIBER_TYPES:
            fallback = ""

        if self.path.exists() and (
            data.get("transcriber_type") in LEGACY_TRANSCRIBER_TYPES
            or "whisper_model_size" in data
        ):
            migrated: dict[str, Any] = {"transcriber_type": ttype, "hotwords": hotwords}
            if ttype == "bcut":
                migrated["fallback_type"] = fallback
            try:
                self._write(migrated)
            except Exception:
                pass

        return {
            "transcriber_type": ttype,
            "fallback_type": fallback,
            "hotwords": hotwords,
            "whisper_model_size": "",
        }

    def update_config(
        self,
        transcriber_type: str,
        hotwords: str | None = None,
        whisper_model_size: str | None = None,
        fallback_type: str | None = None,
    ) -> dict[str, Any]:
        """校验并更新转写器配置（保留 `whisper_model_size` 入参兼容旧调用方）。"""
        _ = whisper_model_size
        if transcriber_type not in VALID_TRANSCRIBER_TYPES:
            raise ValueError("不支持该转写引擎，请重新选择。")

        existing = self.get_config()
        ttype = _normalize_transcriber_type(transcriber_type)

        if fallback_type is None:
            fallback_type = (
                (existing["fallback_type"] if existing["transcriber_type"] == "bcut" else "funasr")
                if ttype == "bcut"
                else ""
            )
        if fallback_type and (ttype != "bcut" or fallback_type not in FALLBACK_TRANSCRIBER_TYPES):
            raise ValueError("只有必剪可以指定本地 FunASR、阿里云百炼或 Groq 作为备用。")

        final_hotwords = (
            _normalize_hotwords(existing.get("hotwords", ""))
            if hotwords is None
            else _normalize_hotwords(hotwords)
        )

        self._write(
            {
                "transcriber_type": ttype,
                "fallback_type": fallback_type,
                "hotwords": final_hotwords,
            }
        )
        return self.get_config()

    def get_transcriber_type(self) -> str:
        return self.get_config()["transcriber_type"]

    def get_hotwords(self) -> str:
        return self.get_config()["hotwords"]

    def get_whisper_model_size(self) -> str:
        return ""

    def is_model_ready(self) -> dict[str, Any]:
        """检查当前转写引擎及本地 FunASR 模型权重是否已准备就绪。"""
        cfg = self.get_config()
        ttype = cfg["transcriber_type"]
        status: dict[str, Any] = {
            "ready": True,
            "transcriber_type": ttype,
            "model_size": FUNASR_DEFAULT_MODEL_NAME if ttype == "funasr" else "",
            "downloading": False,
            "reason": "",
        }
        if ttype != "funasr":
            return status

        try:
            from app.transcriber import model_download_state as dl_state
            from app.transcriber.funasr_transcriber import (
                FUNASR_DOWNLOAD_KEY,
                is_funasr_downloaded,
            )
        except Exception as exc:
            status["reason"] = f"无法检查 FunASR 模型状态: {exc}"
            return status

        downloaded = is_funasr_downloaded()
        downloading = dl_state.is_downloading(FUNASR_DOWNLOAD_KEY)
        status["downloading"] = downloading
        if downloaded:
            return status

        status["ready"] = False
        suffix = "，正在下载中，请稍候" if downloading else "，请先在「设置 → 音频转写配置」页下载"
        status["reason"] = f"转写模型 FunASR (SeACo-Paraformer-zh) 尚未下载就绪{suffix}"
        return status
