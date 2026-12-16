"""墨舟笔记跨平台运行时目录定位工具（支持开发态、PyInstaller 打包态与自定义数据根）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT: str = str(_BACKEND_DIR)


def _configured_data_root() -> Path | None:
    raw = (os.getenv("MOZHOU_DATA_ROOT") or os.getenv("SHIZHI_DATA_ROOT") or "").strip()
    return Path(raw) if raw else None


def _resolve_storage_base() -> Path:
    custom = _configured_data_root()
    if custom is not None:
        return custom / "data"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return _BACKEND_DIR / "data"


def _resolve_frozen_models_base() -> Path:
    user_roaming = Path(os.getenv("APPDATA") or Path.home())
    mozhou_models = user_roaming / "Mozhou" / "models"
    legacy_models = user_roaming / "BiliNote" / "models"
    if not mozhou_models.exists() and legacy_models.exists():
        return legacy_models
    return mozhou_models


def get_data_dir() -> str:
    """返回媒体与业务数据存储目录（自动创建）。"""
    target = _resolve_storage_base() / "data"
    target.mkdir(parents=True, exist_ok=True)
    return str(target)


def get_model_dir(subdir: str = "whisper") -> str:
    """返回本地模型缓存目录（打包态优先使用 AppData/Mozhou，兼容已有旧目录）。"""
    custom = _configured_data_root()
    if custom is not None:
        models_base = custom / "models"
    elif getattr(sys, "frozen", False):
        models_base = _resolve_frozen_models_base()
    else:
        models_base = _BACKEND_DIR / "models"

    target = models_base / subdir if subdir else models_base
    target.mkdir(parents=True, exist_ok=True)
    return str(target)


def get_app_dir(subdir: str = "") -> str:
    """返回应用级可写工作子目录（自动创建）。"""
    base = _resolve_storage_base()
    target = base / subdir if subdir else base
    target.mkdir(parents=True, exist_ok=True)
    return str(target)


__all__ = ["PROJECT_ROOT", "get_app_dir", "get_data_dir", "get_model_dir"]
