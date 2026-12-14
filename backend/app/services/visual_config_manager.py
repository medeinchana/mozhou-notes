"""画面识别模型与 LongCat Key 配置管理（持久化到 config/visual.json）。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.gpt.cli_agent_provider import (
    is_cli_agent_provider,
    resolve_cli_binary,
    resolve_cli_kind,
)
from app.utils.logger import get_logger

logger = get_logger(__name__)

LONGCAT_BASE_URL = "https://api.longcat.chat/openai/v1"
LONGCAT_DEFAULT_MODEL = "LongCat-2.5"
PREFERRED_VISION_MODEL = "deepseek-v4.1-flash"


def _read_windows_hkcu_env(name: str) -> str:
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as registry:
            value, _ = winreg.QueryValueEx(registry, name)
            return str(value or "").strip()
    except OSError:
        return ""


class VisualConfigManager:
    """管理画面识别默认视觉模型与可选 LongCat API Key。"""

    def __init__(self, filepath: str | Path = "config/visual.json"):
        self.path = Path(filepath)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(self.path)

    def get_longcat_api_key(self) -> Tuple[str, str]:
        """返回 (key, source)，优先级：config/visual.json > 环境变量/HKCU > none。"""
        data = self._read()
        configured = str(data.get("longcat_api_key") or "").strip()
        if configured:
            return configured, "config"
        env_key = os.environ.get("LONGCAT_API_KEY", "").strip()
        if env_key:
            return env_key, "env"
        reg_key = _read_windows_hkcu_env("LONGCAT_API_KEY")
        if reg_key:
            return reg_key, "env"
        return "", "none"

    @staticmethod
    def _cli_flags(prov: Dict[str, Any]) -> Tuple[bool, bool]:
        cli_kind = resolve_cli_kind(prov)
        if not cli_kind:
            return False, False
        if "cli_available" in prov:
            return True, bool(prov["cli_available"])
        return True, bool(resolve_cli_binary(cli_kind))

    @staticmethod
    def _is_entry_ready(entry: Dict[str, Any]) -> bool:
        if entry.get("api_key"):
            return True
        if entry.get("is_cli_agent") or is_cli_agent_provider(entry):
            return bool(entry.get("cli_available"))
        return False

    def _list_enabled_provider_models(self) -> List[Dict[str, Any]]:
        """从 SQLite 读取已启用供应商及其已配置模型。"""
        try:
            from app.services.model import ModelService
            from app.services.provider import ProviderService

            providers = ProviderService.get_all_providers() or []
            enabled_providers = {
                str(p["id"]): p
                for p in providers
                if p and p.get("enabled") in (1, True)
            }
            if not enabled_providers:
                return []

            models = ModelService.get_all_models() or []
            entries: List[Dict[str, Any]] = []
            for item in models:
                pid = str(item.get("provider_id") or "")
                mname = str(item.get("model_name") or "").strip()
                prov = enabled_providers.get(pid)
                if not prov or not mname:
                    continue
                is_cli, cli_avail = self._cli_flags(prov)
                entry: Dict[str, Any] = {
                    "provider_id": pid,
                    "model_name": mname,
                    "api_key": str(prov.get("api_key") or "").strip(),
                    "base_url": str(prov.get("base_url") or "").strip(),
                    "provider_name": str(prov.get("name") or pid),
                    "provider_type": str(prov.get("type") or "custom"),
                }
                if is_cli:
                    entry["is_cli_agent"] = True
                    entry["cli_available"] = cli_avail
                entries.append(entry)
            return entries
        except Exception as exc:
            logger.debug(f"读取 SQLite 启用模型列表失败（将回退配置）: {exc}")
            return []

    @staticmethod
    def _pick_preferred_entry(entries: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not entries:
            return None
        target = PREFERRED_VISION_MODEL.lower()
        # 1. 优先有 API Key 的启用模型（强烈优先 deepseek-v4.1-flash），其次已就绪的本机 CLI Agent
        with_key = [e for e in entries if e.get("api_key")]
        cli_ready = [e for e in entries if not e.get("api_key") and VisualConfigManager._is_entry_ready(e)]
        for pool in (with_key, cli_ready, entries):
            if not pool:
                continue
            for entry in pool:
                if entry["model_name"].lower() == target:
                    return entry
            for entry in pool:
                if target in entry["model_name"].lower():
                    return entry
            return pool[0]
        return None

    def resolve_vision_endpoint(self) -> Dict[str, Any]:
        """解析当前生效的视觉模型端点（含内部 api_key，切勿直接暴露给 HTTP 接口）。"""
        data = self._read()
        saved_pid = str(data.get("provider_id") or "").strip()
        saved_model = str(data.get("model_name") or "").strip()
        longcat_key, _ = self.get_longcat_api_key()

        # 1. 显式配置了 LongCat 作为视觉模型
        if saved_pid.lower() == "longcat":
            return {
                "provider_id": "longcat",
                "model_name": saved_model or LONGCAT_DEFAULT_MODEL,
                "api_key": longcat_key,
                "base_url": LONGCAT_BASE_URL,
                "provider_name": "LongCat",
                "provider_type": "custom",
                "source": "config",
            }

        # 2. 显式配置了 SQLite 模型供应商
        if saved_pid:
            try:
                from app.services.model import ModelService
                from app.services.provider import ProviderService

                prov = ProviderService.get_provider_by_id(saved_pid)
                if prov and prov.get("enabled") in (1, True):
                    is_cli, cli_avail = self._cli_flags(prov)
                    chosen_model = saved_model
                    if not chosen_model:
                        p_models = ModelService.get_enabled_models_by_provider(saved_pid) or []
                        if p_models:
                            chosen_model = str(p_models[0].get("model_name") or "").strip()
                        elif is_cli:
                            cli_kind = resolve_cli_kind(prov)
                            if cli_kind:
                                chosen_model = f"{cli_kind}-default"
                    if chosen_model:
                        resolved: Dict[str, Any] = {
                            "provider_id": str(prov["id"]),
                            "model_name": chosen_model,
                            "api_key": str(prov.get("api_key") or "").strip(),
                            "base_url": str(prov.get("base_url") or "").strip(),
                            "provider_name": str(prov.get("name") or saved_pid),
                            "provider_type": str(prov.get("type") or "custom"),
                            "source": "config",
                        }
                        if is_cli:
                            resolved["is_cli_agent"] = True
                            resolved["cli_available"] = cli_avail
                        return resolved
            except Exception as exc:
                logger.debug(f"解析已保存视觉供应商 {saved_pid} 失败: {exc}")

        # 3. 智能默认：优先 SQLite 已启用模型（deepseek-v4.1-flash > 首个可用模型 > 本机 CLI Agent）
        entries = self._list_enabled_provider_models()
        picked = self._pick_preferred_entry(entries)
        if picked and self._is_entry_ready(picked):
            return {**picked, "source": "auto"}

        # 4. 兜底：若配置了 LONGCAT_API_KEY 但模型服务未填 Key，自动可用 LongCat-2.5
        if longcat_key:
            return {
                "provider_id": "longcat",
                "model_name": LONGCAT_DEFAULT_MODEL,
                "api_key": longcat_key,
                "base_url": LONGCAT_BASE_URL,
                "provider_name": "LongCat",
                "provider_type": "custom",
                "source": "longcat-fallback",
            }

        if picked:
            return {**picked, "source": "auto-no-key"}

        return {
            "provider_id": saved_pid,
            "model_name": saved_model,
            "api_key": "",
            "base_url": "",
            "provider_name": "",
            "provider_type": "",
            "source": "none",
        }

    def keyframe_strategy(self) -> str:
        return "budget" if self._read().get("keyframe_strategy") == "budget" else "full"

    def get_config(self) -> Dict[str, Any]:
        """返回安全可对外暴露的配置视图（绝不包含明文 Key）。"""
        endpoint = self.resolve_vision_endpoint()
        longcat_key, longcat_source = self.get_longcat_api_key()
        return {
            "provider_id": endpoint["provider_id"],
            "model_name": endpoint["model_name"],
            "longcat_configured": bool(longcat_key),
            "longcat_source": longcat_source,
            "selection_source": endpoint["source"],
            "keyframe_strategy": self.keyframe_strategy(),
        }

    def update_config(
        self,
        provider_id: Optional[str] = None,
        model_name: Optional[str] = None,
        longcat_api_key: Optional[str] = None,
        clear_longcat_key: bool = False,
        keyframe_strategy: Optional[str] = None,
    ) -> Dict[str, Any]:
        """更新画面识别配置并持久化到 config/visual.json。"""
        data = self._read()
        if keyframe_strategy is not None:
            if keyframe_strategy not in ("budget", "full"):
                raise ValueError("不支持的画面识别策略")
            data["keyframe_strategy"] = keyframe_strategy
        if provider_id is not None:
            pid = str(provider_id).strip()
            if pid:
                data["provider_id"] = pid
            else:
                data.pop("provider_id", None)
        if model_name is not None:
            mname = str(model_name).strip()
            if mname:
                data["model_name"] = mname
            else:
                data.pop("model_name", None)

        if clear_longcat_key:
            data.pop("longcat_api_key", None)
        elif longcat_api_key is not None:
            cleaned = str(longcat_api_key).strip()
            # 防止前端误传空串或脱敏掩码覆盖真实密钥
            if cleaned and "****" not in cleaned:
                data["longcat_api_key"] = cleaned

        self._write(data)
        return self.get_config()
