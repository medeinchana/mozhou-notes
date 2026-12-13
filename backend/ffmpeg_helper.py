import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from threading import Lock
from dotenv import load_dotenv

from app.utils.logger import get_logger
logger = get_logger(__name__)


def _load_dotenv_from_multiple_paths():
    """尝试多个位置加载 .env，适配源码运行和 PyInstaller 打包场景。

    PyInstaller 打包后当前工作目录是 EXE 所在目录，而源码运行时 .env
    通常在项目根目录或 backend/ 同级。遍历常见候选路径确保能命中。
    """
    candidates = []
    # 1. 当前工作目录（EXE 所在目录）
    candidates.append(os.path.join(os.getcwd(), '.env'))
    # 2. 本脚本所在目录（backend/）
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(script_dir, '.env'))
    # 3. 项目根目录（backend/../.env）
    candidates.append(os.path.join(script_dir, '..', '.env'))
    # 4. PyInstaller 打包后的 _internal/ 子目录
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, '_internal', '.env'))

    for path in candidates:
        normalized = os.path.normpath(path)
        if os.path.isfile(normalized):
            load_dotenv(normalized)
            return
    # 都没找到，fallback 到默认行为（从 CWD 找）
    load_dotenv()


_load_dotenv_from_multiple_paths()

_probe_lock = Lock()


@lru_cache(maxsize=4)
def _probe(executable: str, size: int, modified_ns: int) -> bool:
    subprocess.run([executable, "-version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=5)
    return True


def check_ffmpeg_exists() -> bool:
    """按实际二进制文件缓存成功的检查，安装、更新或删除后下次检查立即生效。"""
    configured = os.getenv("FFMPEG_BIN_PATH", "").strip()
    try:
        tool = None
        if configured:
            path = Path(configured)
            if path.is_file() and path.stem.lower() == "ffmpeg":
                tool = str(path)
            elif path.is_dir():
                tool = shutil.which("ffmpeg", path=configured)
        custom_dir = os.path.dirname(os.path.abspath(tool)) if tool else None
        tool = tool or shutil.which("ffmpeg")
        if not tool:
            return False
        stat = os.stat(tool)
        with _probe_lock:
            ready = _probe(tool, stat.st_size, stat.st_mtime_ns)
            if custom_dir:
                # 兼容按名称启动 ffmpeg/ffprobe 的子进程，不重复追加同一目录。
                current = os.environ.get("PATH", "")
                if os.path.normcase(custom_dir) not in {os.path.normcase(os.path.normpath(p)) for p in current.split(os.pathsep)}:
                    os.environ["PATH"] = os.pathsep.join(filter(None, (custom_dir, current)))
            return ready
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_ffmpeg_or_raise():
    """
    校验 ffmpeg 是否可用，否则抛出异常并提示安装方式。
    """
    if not check_ffmpeg_exists():
        logger.error("未检测到 ffmpeg，请先安装后再使用本功能。")
        raise EnvironmentError(
            " 未检测到 ffmpeg，请先安装后再使用本功能。\n"
            "👉 下载地址：https://ffmpeg.org/download.html\n"
            "🪟 Windows 推荐：https://www.gyan.dev/ffmpeg/builds/\n"
            "💡 如果你已安装，请将其路径写入 `.env` 文件，例如：\n"
            "FFMPEG_BIN_PATH=/your/custom/ffmpeg/bin"
        )
