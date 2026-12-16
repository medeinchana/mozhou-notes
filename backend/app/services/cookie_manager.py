"""线程安全、基于文件 mtime/size 内存缓存的多平台 Cookie 管理器。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Any

_CACHE_LOCK = threading.Lock()
_COOKIE_CACHE: dict[Path, tuple[int, int, dict[str, dict[str, str]]]] = {}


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


def _copy_store(raw: dict[str, Any]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for platform, entry in raw.items():
        if isinstance(entry, dict):
            cookie = entry.get("cookie")
            out[str(platform)] = {"cookie": str(cookie)} if cookie is not None else {}
    return out


class CookieConfigManager:
    """按平台（bilibili / douyin / youtube / xiaohongshu 等）读写并缓存下载器 Cookie。"""

    def __init__(self, filepath: str | Path = "config/downloader.json") -> None:
        self.path = Path(filepath)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_key = self.path.resolve()

    def _read(self) -> dict[str, dict[str, str]]:
        try:
            info = self.path.stat()
        except FileNotFoundError:
            with _CACHE_LOCK:
                _COOKIE_CACHE.pop(self._cache_key, None)
            return {}
        except OSError:
            return {}

        stamp = (info.st_mtime_ns, info.st_size)
        with _CACHE_LOCK:
            cached = _COOKIE_CACHE.get(self._cache_key)
            if cached is not None and (cached[0], cached[1]) == stamp:
                return _copy_store(cached[2])

        try:
            parsed = json.loads(self.path.read_text(encoding="utf-8"))
            normalized = _copy_store(parsed) if isinstance(parsed, dict) else {}
        except Exception:
            return {}

        with _CACHE_LOCK:
            _COOKIE_CACHE[self._cache_key] = (stamp[0], stamp[1], _copy_store(normalized))
        return normalized

    def _write(self, data: dict[str, dict[str, str]]) -> None:
        snapshot = _copy_store(data)
        mtime_ns, size = _atomic_write_json(self.path, snapshot)
        with _CACHE_LOCK:
            _COOKIE_CACHE[self._cache_key] = (mtime_ns, size, snapshot)

    def get(self, platform: str) -> str | None:
        return self._read().get(platform, {}).get("cookie")

    def set(self, platform: str, cookie: str) -> None:
        store = self._read()
        store[platform] = {"cookie": cookie}
        self._write(store)

    def delete(self, platform: str) -> None:
        store = self._read()
        if platform in store:
            del store[platform]
            self._write(store)

    def list_all(self) -> dict[str, str]:
        return {platform: entry.get("cookie", "") for platform, entry in self._read().items()}

    def exists(self, platform: str) -> bool:
        return self.get(platform) is not None
