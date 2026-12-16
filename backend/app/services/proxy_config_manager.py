"""线程安全、基于文件 mtime/size 内存缓存的全局网络代理配置管理器。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Any

_PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
_FALLBACK_ENV_PRIORITY = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)

_CACHE_LOCK = threading.Lock()
_JSON_CACHE: dict[Path, tuple[int, int, dict[str, Any]]] = {}


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> tuple[int, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
        os.replace(tmp_path, path)
        info = path.stat()
        return info.st_mtime_ns, info.st_size
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


class ProxyConfigManager:
    """统一管理 LLM、在线转写与媒体下载器的 HTTP(S)/SOCKS 代理配置。"""

    def __init__(self, filepath: str | Path = "config/proxy.json") -> None:
        self.path = Path(filepath)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_key = self.path.resolve()

    def _read(self) -> dict[str, Any]:
        try:
            info = self.path.stat()
        except FileNotFoundError:
            with _CACHE_LOCK:
                _JSON_CACHE.pop(self._cache_key, None)
            return {}
        except OSError:
            return {}

        stamp = (info.st_mtime_ns, info.st_size)
        with _CACHE_LOCK:
            cached = _JSON_CACHE.get(self._cache_key)
            if cached is not None and (cached[0], cached[1]) == stamp:
                return dict(cached[2])

        try:
            parsed = json.loads(self.path.read_text(encoding="utf-8"))
            data = parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

        with _CACHE_LOCK:
            _JSON_CACHE[self._cache_key] = (stamp[0], stamp[1], dict(data))
        return dict(data)

    def _write(self, data: dict[str, Any]) -> None:
        snapshot = dict(data)
        mtime_ns, size = _atomic_write_json(self.path, snapshot)
        with _CACHE_LOCK:
            _JSON_CACHE[self._cache_key] = (mtime_ns, size, snapshot)

    def get_config(self) -> dict[str, Any]:
        raw = self._read()
        return {
            "enabled": bool(raw.get("enabled", False)),
            "url": str(raw.get("url") or "").strip(),
        }

    def update_config(self, enabled: bool, url: str | None = None) -> dict[str, Any]:
        payload = self._read()
        payload["enabled"] = bool(enabled)
        if url is not None:
            payload["url"] = url.strip()
        self._write(payload)
        return self.get_config()

    def save_config(
        self,
        enabled: bool | dict[str, Any] = False,
        url: str | None = None,
    ) -> dict[str, Any]:
        """兼容字典载荷或位置参数的代理配置保存接口。"""
        if isinstance(enabled, dict):
            return self.update_config(
                enabled=bool(enabled.get("enabled", False)),
                url=enabled.get("url") if "url" in enabled else url,
            )
        return self.update_config(enabled=bool(enabled), url=url)

    def get_proxy_url(self) -> str | None:
        """优先读取显式启用的界面代理地址，未启用时回退标准环境变量。"""
        cfg = self.get_config()
        if cfg["enabled"] and cfg["url"]:
            return cfg["url"]
        for env_name in _FALLBACK_ENV_PRIORITY:
            val = os.environ.get(env_name)
            if val:
                return val
        return None

    def get_proxies_dict(self) -> dict[str, str] | None:
        """构造 `requests` 兼容的 `{"http": url, "https": url}` 字典。"""
        url = self.get_proxy_url()
        return {"http": url, "https": url} if url else None

    def apply_to_env(self) -> str | None:
        """将当前生效代理同步导出至大小写环境变量，供 ModelScope/HuggingFace 下载复用。"""
        url = self.get_proxy_url()
        if not url:
            return None
        for env_name in _PROXY_ENV_VARS:
            os.environ[env_name] = url
        return url
