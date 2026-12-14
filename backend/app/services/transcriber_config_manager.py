import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

PAID_TRANSCRIBER_TYPES = ("aliyun", "groq")
FALLBACK_TRANSCRIBER_TYPES = ("funasr", *PAID_TRANSCRIBER_TYPES)
VALID_TRANSCRIBER_TYPES = ("bcut", *FALLBACK_TRANSCRIBER_TYPES)
LEGACY_TRANSCRIBER_TYPES = ("fast-whisper", "mlx-whisper", "kuaishou")
FUNASR_DEFAULT_MODEL_NAME = "seaco-paraformer-zh"


def _normalize_transcriber_type(raw_type: Optional[str]) -> str:
    value = (raw_type or "").strip()
    if value == "kuaishou":
        return "bcut"
    if value in VALID_TRANSCRIBER_TYPES:
        return value
    return "funasr"


def _normalize_hotwords(raw_hotwords: Optional[str]) -> str:
    if not raw_hotwords:
        return ""
    tokens = [tok for tok in re.split(r"[\s,，、;；]+", str(raw_hotwords).strip()) if tok]
    return " ".join(tokens)


class TranscriberConfigManager:
    """管理转写器配置，存储在 JSON 文件中，支持前端动态修改。"""

    def __init__(self, filepath: str = "config/transcriber.json"):
        self.path = Path(filepath)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            with self.path.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
                return loaded if isinstance(loaded, dict) else {}
        except Exception:
            return {}

    def _write(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False, suffix=".tmp") as f:
            pending = Path(f.name)
        try:
            pending.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(self.path)
        finally:
            pending.unlink(missing_ok=True)

    def get_config(self) -> Dict[str, Any]:
        """旧本地引擎保留本地处理，旧快手转写迁移到必剪。"""
        data = self._read()
        raw_type = data.get("transcriber_type")
        if raw_type is None:
            # An unreadable existing file must not change local processing into an upload.
            raw_type = "funasr" if self.path.exists() else os.getenv("TRANSCRIBER_TYPE", "bcut")

        ttype = _normalize_transcriber_type(raw_type)
        raw_hotwords = data.get("hotwords", os.getenv("FUNASR_HOTWORDS", ""))
        hotwords = _normalize_hotwords(raw_hotwords)

        # 缺省使用本机；显式保存的空字符串表示关闭备用。
        fallback = data.get("fallback_type", "funasr")
        if ttype != "bcut" or fallback not in FALLBACK_TRANSCRIBER_TYPES:
            fallback = ""
        if raw_type != "bcut" and fallback in PAID_TRANSCRIBER_TYPES:
            fallback = ""
        if self.path.exists() and (
            data.get("transcriber_type") in LEGACY_TRANSCRIBER_TYPES
            or "whisper_model_size" in data
        ):
            migrated = {"transcriber_type": ttype, "hotwords": hotwords}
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
        hotwords: Optional[str] = None,
        whisper_model_size: Optional[str] = None,
        fallback_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """更新转写器配置并持久化（兼容忽略 whisper_model_size）。"""
        _ = whisper_model_size
        if transcriber_type not in VALID_TRANSCRIBER_TYPES:
            raise ValueError("不支持该转写引擎，请重新选择。")
        existing = self.get_config()
        ttype = _normalize_transcriber_type(transcriber_type)
        if fallback_type is None:
            fallback_type = ""
            if ttype == "bcut":
                fallback_type = existing["fallback_type"] if existing["transcriber_type"] == "bcut" else "funasr"
        if fallback_type and (ttype != "bcut" or fallback_type not in FALLBACK_TRANSCRIBER_TYPES):
            raise ValueError("只有必剪可以指定本地 FunASR、阿里云百炼或 Groq 作为备用。")
        if hotwords is None:
            final_hotwords = _normalize_hotwords(existing.get("hotwords", ""))
        else:
            final_hotwords = _normalize_hotwords(hotwords)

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
        """向后兼容保留方法（已全面迁移至 FunASR，固定返回空字符串）。"""
        return ""

    def is_model_ready(self) -> Dict[str, Any]:
        """当前转写器是否就绪可用。

        返回 {ready, transcriber_type, model_size, downloading, reason}：
          - 在线引擎不依赖本地模型，密钥在真正需要音轨时校验，避免拦截已有字幕
          - funasr：检查 seaco_paraformer / fsmn_vad / ct_punc 三个子目录权重落盘
        """
        cfg = self.get_config()
        ttype = cfg["transcriber_type"]
        result: Dict[str, Any] = {
            "ready": True,
            "transcriber_type": ttype,
            "model_size": FUNASR_DEFAULT_MODEL_NAME if ttype == "funasr" else "",
            "downloading": False,
            "reason": "",
        }
        if ttype != "funasr":
            return result

        try:
            from app.transcriber.funasr_transcriber import (
                FUNASR_DOWNLOAD_KEY,
                is_funasr_downloaded,
            )
            from app.transcriber import model_download_state as dl_state
        except Exception as e:
            result["reason"] = f"无法检查 FunASR 模型状态: {e}"
            return result

        downloaded = is_funasr_downloaded()
        downloading = dl_state.is_downloading(FUNASR_DOWNLOAD_KEY)
        result["downloading"] = downloading

        if downloaded:
            return result

        result["ready"] = False
        result["reason"] = (
            "转写模型 FunASR (SeACo-Paraformer-zh) 尚未下载就绪"
            + ("，正在下载中，请稍候" if downloading else "，请先在「设置 → 音频转写配置」页下载")
        )
        return result
