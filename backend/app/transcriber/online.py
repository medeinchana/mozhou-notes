"""Online ASR only receives the audio track, without filenames or media metadata."""
import csv
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import httpx

from app.services.material_cache import atomic_json, file_signature
from app.services.provider import ProviderService
from app.services.proxy_config_manager import ProxyConfigManager
from app.services.task_recovery import NoSpeechError
from app.transcriber.funasr_transcriber import find_ffmpeg


class TranscriptionProgress:
    """每个笔记任务独立持有，不能把恢复信息放到共享转写器上。"""

    def __init__(self, path: Path, media: str):
        self.path = path
        self.source = file_signature(Path(media))
        self.data = {}
        if path.is_file():
            try:
                saved = json.loads(path.read_bytes())
                if saved["source"] == self.source:
                    provider = saved["provider"]
                    if provider == "groq":
                        if not isinstance(saved["completed"], list) or not 0 < len(saved["completed"]) <= saved["count"]:
                            raise ValueError
                    elif provider not in ("bcut", "aliyun") or not saved["job"]:
                        raise ValueError
                    self.data = saved
            except (ValueError, TypeError, KeyError):
                raise RuntimeError("转写进度文件损坏，请先核对服务用量，再新建任务。") from None

    def save(self, provider: str, **fields):
        self.data = {"source": self.source, "provider": provider, **fields}
        atomic_json(self.path, self.data)

    def clear(self):
        self.data = {}
        self.path.unlink(missing_ok=True)


def credentials(engine: str) -> tuple[str, str]:
    aliyun = engine == "aliyun"
    provider_id = "qwen" if aliyun else "groq"
    name = "Qwen（阿里云百炼北京地域）" if aliyun else "Groq"
    provider = ProviderService.get_provider_by_id(provider_id) or {}
    if not provider.get("enabled", True):
        raise ValueError(f"请在「模型服务」启用 {name}。")
    token = (provider.get("api_key") or "").strip()
    if not token:
        token = os.getenv("DASHSCOPE_API_KEY" if aliyun else "GROQ_API_KEY", "").strip()
    if not token or "*" in token:
        raise ValueError(f"请在「模型服务」填写 {name} 的 API Key。")

    base = (provider.get("base_url") or "").strip().rstrip("/")
    if aliyun:
        # Do not send a third-party Qwen provider's key to DashScope.
        match = re.fullmatch(
            r"https://(dashscope\.aliyuncs\.com|[a-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com)(?:/(?:compatible-mode|api)/v1)?",
            base or "https://dashscope.aliyuncs.com",
        )
        if not match:
            raise ValueError("请将 Qwen 的服务地址设为阿里云百炼北京地域的官方地址。")
        return token, f"https://{match[1]}/api/v1"
    if base and base != "https://api.groq.com/openai/v1":
        raise ValueError("请检查 Groq 的服务地址，在线转写使用 Groq 官方接口。")
    return token, "https://api.groq.com/openai/v1"


def credential_error(engine: str) -> str:
    try:
        credentials(engine)
    except ValueError as exc:
        return str(exc)
    return ""


def client() -> httpx.Client:
    return httpx.Client(
        proxy=ProxyConfigManager().get_proxy_url(), trust_env=False,
        timeout=httpx.Timeout(300, connect=30), follow_redirects=False,
    )


def check_response(response: httpx.Response, service: str) -> None:
    # Never include a signed object URL, provider response, or key in errors.
    if not response.is_success:
        code = response.status_code
        hint = {401: "请检查 API Key。", 403: "请检查服务权限。", 429: "请检查额度或稍后再试。"}
        raise RuntimeError(f"{service}请求失败（HTTP {code}）。{hint.get(code, '')}")


@contextmanager
def audio_files(file_path: str, *, split: bool = False):
    """Encode the whole first audio track once. Only Groq needs multiple requests."""
    source = Path(file_path).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="mozhou-asr-") as folder:
        root = Path(folder)
        cmd = [
            find_ffmpeg(), "-nostdin", "-loglevel", "error", "-i", str(source),
            "-map", "0:a:0", "-vn", "-map_metadata", "-1", "-map_chapters", "-1",
            "-ar", "16000", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "64k",
        ]
        if split:
            # 45 min at 64 kbit/s is 21.6 MB, below Groq's 25 MB upload limit.
            cmd += ["-f", "segment", "-segment_time", "2700", "-segment_list", "parts.csv",
                    "-reset_timestamps", "1", "part-%05d.mp3"]
        else:
            cmd.append("audio.mp3")
        proc = subprocess.run(cmd, cwd=root, capture_output=True)
        if proc.returncode:
            if b"matches no streams" in proc.stderr:
                raise NoSpeechError("视频没有音轨。")
            raise RuntimeError("无法提取音轨，请检查媒体文件和 FFmpeg。")
        if split:
            with (root / "parts.csv").open(encoding="utf-8", newline="") as f:
                parts = [(root / name, float(start)) for name, start, _ in csv.reader(f)]
        else:
            parts = [(root / "audio.mp3", 0.0)]
        if not parts or any(not file.stat().st_size for file, _ in parts):
            raise NoSpeechError("音轨为空。")
        yield parts
