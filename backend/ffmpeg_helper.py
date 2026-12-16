"""墨舟笔记 FFmpeg / FFprobe 二进制定位与进程内指纹缓存。

在内存中缓存已解析并探活成功的 `ffmpeg` 与 `ffprobe` 路径，仅当 `FFMPEG_BIN_PATH`
配置变更或磁盘二进制文件发生替换/移除时才重新探测，避免频繁派生 `ffmpeg -version` 子进程。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import NamedTuple

from dotenv import load_dotenv

from app.utils.logger import get_logger

logger = get_logger(__name__)


def _bootstrap_dotenv() -> None:
    """按常见运行工作目录与打包目录依次探测并加载 `.env`。"""
    module_dir = Path(__file__).resolve().parent
    search_paths: list[Path] = [
        Path.cwd() / ".env",
        module_dir / ".env",
        module_dir.parent / ".env",
    ]
    if getattr(sys, "frozen", False):
        search_paths.append(Path(sys.executable).resolve().parent / "_internal" / ".env")

    for candidate in search_paths:
        if candidate.is_file():
            load_dotenv(candidate)
            return
    load_dotenv()


_bootstrap_dotenv()


class _MediaToolchainSnapshot(NamedTuple):
    env_hint: str
    path_snapshot: str
    ffmpeg_bin: str
    ffprobe_bin: str | None
    custom_bin_dir: str | None
    size: int
    mtime_ns: int


_CACHE_LOCK = threading.Lock()
_ACTIVE_SNAPSHOT: _MediaToolchainSnapshot | None = None
_VERIFIED_SIGNATURES: dict[tuple[str, int, int], bool] = {}


def _prepend_env_path_once(target_dir: str) -> None:
    """将自定义二进制目录幂等注入当前进程 PATH 头部，供下游子进程直接调用。"""
    raw_path = os.environ.get("PATH", "")
    norm_target = os.path.normcase(os.path.normpath(target_dir))
    existing = {
        os.path.normcase(os.path.normpath(entry))
        for entry in raw_path.split(os.pathsep)
        if entry
    }
    if norm_target not in existing:
        os.environ["PATH"] = os.pathsep.join(part for part in (target_dir, raw_path) if part)


def _locate_binary(tool_name: str, env_hint: str) -> tuple[str | None, str | None]:
    """根据 `FFMPEG_BIN_PATH` 或系统 PATH 解析指定媒体工具路径与自定义目录。"""
    resolved_tool: str | None = None
    custom_dir: str | None = None

    if env_hint:
        hint_path = Path(env_hint)
        if hint_path.is_file():
            if hint_path.stem.lower() == tool_name.lower():
                resolved_tool = str(hint_path)
                custom_dir = str(hint_path.resolve().parent)
            else:
                sibling_dir = str(hint_path.resolve().parent)
                resolved_tool = shutil.which(tool_name, path=sibling_dir)
                custom_dir = sibling_dir if resolved_tool else None
        elif hint_path.is_dir():
            resolved_tool = shutil.which(tool_name, path=env_hint)
            if resolved_tool:
                custom_dir = str(Path(resolved_tool).resolve().parent)

    if not resolved_tool:
        resolved_tool = shutil.which(tool_name)
    return resolved_tool, custom_dir


def _verify_ffmpeg_binary(executable: str, size: int, mtime_ns: int) -> bool:
    """对尚未验证过的 `(路径, 文件大小, 修改纳秒)` 指纹执行一次轻量版本探活。"""
    key = (os.path.normcase(os.path.abspath(executable)), size, mtime_ns)
    if _VERIFIED_SIGNATURES.get(key):
        return True

    subprocess.run(
        [executable, "-version"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=5,
    )
    if len(_VERIFIED_SIGNATURES) >= 16:
        _VERIFIED_SIGNATURES.clear()
    _VERIFIED_SIGNATURES[key] = True
    return True


def _resolve_toolchain() -> _MediaToolchainSnapshot | None:
    """获取或刷新当前进程已校验的 FFmpeg / FFprobe 工具链快照。"""
    global _ACTIVE_SNAPSHOT
    env_hint = os.getenv("FFMPEG_BIN_PATH", "").strip()
    current_path = os.environ.get("PATH", "")

    with _CACHE_LOCK:
        snap = _ACTIVE_SNAPSHOT
        if snap is not None and snap.env_hint == env_hint:
            # 当未显式配置 FFMPEG_BIN_PATH 时，若外部测试修改了 PATH，也允许同步感知
            if env_hint or snap.path_snapshot == current_path:
                try:
                    st = os.stat(snap.ffmpeg_bin)
                    if st.st_size == snap.size and st.st_mtime_ns == snap.mtime_ns:
                        if snap.custom_bin_dir:
                            _prepend_env_path_once(snap.custom_bin_dir)
                        return snap
                except OSError:
                    _ACTIVE_SNAPSHOT = None

        ffmpeg_bin, custom_dir = _locate_binary("ffmpeg", env_hint)
        if not ffmpeg_bin:
            _ACTIVE_SNAPSHOT = None
            return None

        try:
            st = os.stat(ffmpeg_bin)
            _verify_ffmpeg_binary(ffmpeg_bin, st.st_size, st.st_mtime_ns)
        except (OSError, subprocess.SubprocessError):
            _ACTIVE_SNAPSHOT = None
            return None

        if custom_dir:
            _prepend_env_path_once(custom_dir)

        ffprobe_bin, _ = _locate_binary("ffprobe", custom_dir or env_hint)
        refreshed = _MediaToolchainSnapshot(
            env_hint=env_hint,
            path_snapshot=os.environ.get("PATH", ""),
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
            custom_bin_dir=custom_dir,
            size=st.st_size,
            mtime_ns=st.st_mtime_ns,
        )
        _ACTIVE_SNAPSHOT = refreshed
        return refreshed


def get_ffmpeg_bin() -> str:
    """返回已缓存校验的 `ffmpeg` 可执行路径，不可用时回退命令名 `'ffmpeg'`。"""
    snap = _resolve_toolchain()
    return snap.ffmpeg_bin if snap else "ffmpeg"


def get_ffprobe_bin() -> str:
    """返回已缓存的 `ffprobe` 可执行路径，不可用时回退命令名 `'ffprobe'`。"""
    snap = _resolve_toolchain()
    if snap and snap.ffprobe_bin:
        return snap.ffprobe_bin
    env_hint = os.getenv("FFMPEG_BIN_PATH", "").strip()
    located, _ = _locate_binary("ffprobe", env_hint)
    return located or "ffprobe"


def invalidate_ffmpeg_cache() -> None:
    """清空内存中的 FFmpeg 探活缓存（供测试或环境切换显式重置）。"""
    global _ACTIVE_SNAPSHOT
    with _CACHE_LOCK:
        _ACTIVE_SNAPSHOT = None
        _VERIFIED_SIGNATURES.clear()


def check_ffmpeg_exists() -> bool:
    """检查当前环境是否存在可用 `ffmpeg`（命中内存指纹缓存时不派生子进程）。"""
    return _resolve_toolchain() is not None


def ensure_ffmpeg_or_raise() -> None:
    """确保 `ffmpeg` 可用，缺失时抛出包含配置指引的 `EnvironmentError`。"""
    if check_ffmpeg_exists():
        return
    logger.error("系统中未找到可用的 ffmpeg 可执行文件。")
    raise EnvironmentError(
        "未检测到可用的 ffmpeg，请先安装或配置路径后再试。\n"
        "- 官方下载：https://ffmpeg.org/download.html\n"
        "- Windows 预编译包：https://www.gyan.dev/ffmpeg/builds/\n"
        "- 若已安装于自定义目录，请在 `.env` 中配置：FFMPEG_BIN_PATH=/path/to/ffmpeg/bin"
    )


__all__ = [
    "check_ffmpeg_exists",
    "ensure_ffmpeg_or_raise",
    "get_ffmpeg_bin",
    "get_ffprobe_bin",
    "invalidate_ffmpeg_cache",
]
