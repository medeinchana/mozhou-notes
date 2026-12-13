"""FunASR local GPU/CPU Chinese speech transcriber.

Uses Alibaba FunASR 3-piece pipeline:
  - SeACo-Paraformer-zh (ASR + hotword biasing)
  - FSMN-VAD (voice activity detection)
  - CT-Punc (punctuation restoration + sentence timestamps)

Key properties:
  - Offline-first local loading from `<model_dir>/funasr/{seaco_paraformer,fsmn_vad,ct_punc}`
  - Process-wide singleton `AutoModel` + dedicated `_INFERENCE_LOCK` to serialize GPU inference
    and prevent RTX 4060 8GB VRAM OOM under concurrent batch tasks
  - FFmpeg 16kHz mono WAV normalization in a cleaned temp file
  - File-fingerprint SHA-1 cache under `<NOTE_OUTPUT_DIR>/asr_cache/` for <50ms retries
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import wave
from weakref import WeakValueDictionary
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.decorators.timeit import timeit
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.transcriber.base import Transcriber
from app.utils.logger import get_logger
from app.utils.path_helper import PROJECT_ROOT, get_model_dir
from events import transcription_finished

logger = get_logger(__name__)

FUNASR_MODEL_NAME = "seaco-paraformer-zh"
FUNASR_DOWNLOAD_KEY = "funasr"

FUNASR_MODEL_SPECS: Tuple[Tuple[str, str], ...] = (
    (
        "seaco_paraformer",
        "iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch",
    ),
    (
        "fsmn_vad",
        "iic/speech_fsmn_vad_zh-cn-16k-common-pytorch",
    ),
    (
        "ct_punc",
        "iic/punc_ct-transformer_cn-en-common-vocab471067-large",
    ),
)

_WEIGHT_MARKER_FILES = ("model.pt", "model.pb", "model.bin")
_CONFIG_MARKER_FILES = ("config.yaml", "configuration.json", "config.json")
_WEIGHT_EXTENSIONS = {".pt", ".pb", ".bin", ".onnx"}

# Process-wide singleton model + dedicated GPU inference lock.
_MODEL_LOAD_LOCK = threading.Lock()
_INFERENCE_LOCK = threading.Lock()
_CACHE_LOCKS = WeakValueDictionary()
_CACHE_LOCKS_GUARD = threading.Lock()
_MODEL_SINGLETON: Any = None
_MODEL_SINGLETON_DEVICE: Optional[str] = None


def normalize_hotwords(hotwords: Optional[str]) -> str:
    """Normalize user hotwords into a single whitespace-separated string."""
    if not hotwords:
        return ""
    tokens = [tok for tok in re.split(r"[\s,，、;；]+", str(hotwords).strip()) if tok]
    return " ".join(tokens)


def get_funasr_base_dir() -> Path:
    return Path(get_model_dir("funasr"))


def get_funasr_model_dirs() -> Dict[str, Path]:
    base_dir = get_funasr_base_dir()
    return {subdir: base_dir / subdir for subdir, _ in FUNASR_MODEL_SPECS}


def _is_model_subdir_ready(subdir: Path) -> bool:
    """Return True if a local FunASR model subdir has weights/config ready for offline loading."""
    if not subdir.is_dir():
        return False
    if any((subdir / marker).is_file() for marker in _WEIGHT_MARKER_FILES):
        return True
    if any((subdir / marker).is_file() for marker in _CONFIG_MARKER_FILES):
        try:
            for item in subdir.iterdir():
                if item.is_file() and item.suffix.lower() in _WEIGHT_EXTENSIONS:
                    return True
        except OSError:
            return False
    return False


def is_funasr_downloaded() -> bool:
    """Check whether all 3 local FunASR model directories exist with model weights."""
    dirs = get_funasr_model_dirs()
    return all(_is_model_subdir_ready(dirs[subdir]) for subdir, _ in FUNASR_MODEL_SPECS)


def resolve_funasr_model_targets() -> Dict[str, str]:
    """Resolve each of the 3 FunASR components to local dir if ready, else ModelScope repo_id."""
    dirs = get_funasr_model_dirs()
    targets: Dict[str, str] = {}
    for subdir, repo_id in FUNASR_MODEL_SPECS:
        local_path = dirs[subdir]
        targets[subdir] = str(local_path) if _is_model_subdir_ready(local_path) else repo_id
    return targets


def _ensure_safe_modelscope_cache(base_dir: Path) -> str:
    """Ensure MODELSCOPE_CACHE points to a writable directory, avoiding broken ~/.cache/modelscope junctions."""
    existing = os.environ.get("MODELSCOPE_CACHE")
    if existing:
        try:
            existing_path = Path(existing)
            if existing_path.exists() and existing_path.is_dir():
                return str(existing_path)
        except OSError:
            pass
    safe_cache = base_dir / ".ms_cache"
    safe_cache.mkdir(parents=True, exist_ok=True)
    os.environ["MODELSCOPE_CACHE"] = str(safe_cache)
    return str(safe_cache)


def download_funasr_models(progress_cb: Optional[Callable[..., Any]] = None) -> Dict[str, str]:
    """Download the 3 FunASR Chinese models directly into `<model_dir>/funasr/<subdir>`."""
    from modelscope.hub.snapshot_download import snapshot_download

    base_dir = get_funasr_base_dir()
    base_dir.mkdir(parents=True, exist_ok=True)
    _ensure_safe_modelscope_cache(base_dir)

    result: Dict[str, str] = {}
    total = len(FUNASR_MODEL_SPECS)

    for idx, (subdir_name, repo_id) in enumerate(FUNASR_MODEL_SPECS, start=1):
        target_dir = base_dir / subdir_name
        if _is_model_subdir_ready(target_dir):
            logger.info(f"FunASR 模型已就绪，跳过下载: {subdir_name} ({target_dir})")
            result[subdir_name] = str(target_dir)
            if callable(progress_cb):
                progress_cb(idx, total, subdir_name, "skipped")
            continue

        target_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"开始下载 FunASR 模型 ({idx}/{total}): {subdir_name} <- {repo_id}")
        if callable(progress_cb):
            progress_cb(idx, total, subdir_name, "downloading")

        snapshot_download(repo_id, local_dir=str(target_dir))

        if not _is_model_subdir_ready(target_dir):
            raise RuntimeError(
                f"FunASR 模型 {subdir_name} 下载后仍缺少权重文件（期望 model.pt / model.pb）：{target_dir}"
            )
        result[subdir_name] = str(target_dir)
        logger.info(f"FunASR 模型下载完成 ({idx}/{total}): {subdir_name}")
        if callable(progress_cb):
            progress_cb(idx, total, subdir_name, "done")

    return result


def get_cuda_info() -> Dict[str, Any]:
    """Inspect PyTorch / CUDA availability without crashing if torch is absent."""
    try:
        import torch

        cuda_available = bool(torch.cuda.is_available())
        gpu_name = torch.cuda.get_device_name(0) if cuda_available else None
        cuda_version = getattr(torch.version, "cuda", None) if cuda_available else None
        return {
            "cuda_available": cuda_available,
            "torch_installed": True,
            "cuda_version": cuda_version,
            "gpu_name": gpu_name,
            "device": "cuda" if cuda_available else "cpu",
        }
    except Exception:
        return {
            "cuda_available": False,
            "torch_installed": False,
            "cuda_version": None,
            "gpu_name": None,
            "device": "cpu",
        }


def find_ffmpeg() -> str:
    """Locate ffmpeg binary using FFMPEG_BIN_PATH, PATH, bundled tools, or WinGet."""
    env_path = os.getenv("FFMPEG_BIN_PATH")
    if env_path:
        p = Path(env_path)
        if p.is_file():
            return str(p)
        if p.is_dir():
            for candidate in ("ffmpeg.exe", "ffmpeg"):
                bin_file = p / candidate
                if bin_file.is_file():
                    return str(bin_file)

    exe = shutil.which("ffmpeg")
    if exe:
        return exe

    root_path = Path(PROJECT_ROOT)
    for bundled in (
        root_path / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
        root_path.parent / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
        root_path / "tools" / "ffmpeg" / "bin" / "ffmpeg",
        root_path.parent / "tools" / "ffmpeg" / "bin" / "ffmpeg",
    ):
        if bundled.is_file():
            return str(bundled)

    winget_hits = glob.glob(
        os.path.expandvars(
            r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\ffmpeg.exe"
        )
    )
    if winget_hits:
        return winget_hits[0]

    return "ffmpeg"


def _is_pcm_16k_mono(path: str) -> bool:
    if Path(path).suffix.lower() != ".wav":
        return False
    try:
        with wave.open(str(path), "rb") as audio:
            return (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 16000)
    except (wave.Error, EOFError):
        return False


def convert_to_wav_16k_mono(input_path: str, wav_path: str) -> str:
    """Convert any audio/video file to 16kHz mono WAV via FFmpeg."""
    ffmpeg_bin = find_ffmpeg()
    cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        str(input_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        str(wav_path),
    ]
    try:
        subprocess.run(
            cmd,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"未找到 ffmpeg（尝试路径：{ffmpeg_bin}），无法转换音频。") from exc
    except subprocess.CalledProcessError as exc:
        err_tail = (exc.stderr or b"").decode("utf-8", errors="ignore")[-400:].strip()
        raise RuntimeError(f"ffmpeg 音频转码为 16kHz WAV 失败：{err_tail or exc}") from exc
    return wav_path


def get_asr_cache_dir() -> Path:
    note_output_dir = Path(os.getenv("NOTE_OUTPUT_DIR", "note_results"))
    return note_output_dir / "asr_cache"


def compute_asr_cache_path(file_path: str, hotwords: str = "") -> Path:
    """区分不同目录的同名课程及一秒内替换的录音。"""
    st = os.stat(file_path)
    norm_hotwords = normalize_hotwords(hotwords)
    source = os.path.normcase(os.path.abspath(file_path))
    fingerprint = f"{source}|{st.st_size}|{st.st_mtime_ns}|{norm_hotwords}"
    digest = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:16]
    stem = re.sub(
        r"[^\w\u4e00-\u9fff-]+",
        "_",
        os.path.splitext(os.path.basename(file_path))[0],
    )[:48]
    return get_asr_cache_dir() / f"{stem}_{digest}.json"


def _load_asr_cache(cache_path: Path) -> Optional[TranscriptResult]:
    if not cache_path.is_file():
        return None
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        segments = [
            TranscriptSegment(
                start=float(seg["start"]),
                end=float(seg["end"]),
                text=str(seg["text"]),
            )
            for seg in payload.get("segments", [])
        ]
        return TranscriptResult(
            language=payload.get("language", "zh"),
            full_text=str(payload.get("full_text", "")),
            segments=segments,
            raw={
                "engine": "funasr",
                "model": payload.get("model", FUNASR_MODEL_NAME),
                "cached": True,
                "cache_path": str(cache_path),
                "words": payload.get("words", []),
            },
        )
    except Exception as exc:
        logger.warning(f"读取 FunASR 缓存失败，将重新转写 ({cache_path}): {exc}")
        return None


def _save_asr_cache(
    cache_path: Path,
    result: TranscriptResult,
    words: List[List[Any]],
    hotwords: str,
) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "engine": "funasr",
            "model": FUNASR_MODEL_NAME,
            "hotwords": hotwords,
            "language": result.language or "zh",
            "full_text": result.full_text,
            "segments": [
                {
                    "start": round(float(seg.start), 3),
                    "end": round(float(seg.end), 3),
                    "text": seg.text,
                }
                for seg in result.segments
            ],
            "words": words,
        }
        tmp_path = cache_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, cache_path)
    except Exception as exc:
        logger.warning(f"写入 FunASR 缓存失败 ({cache_path}): {exc}")


def _extract_word_timestamps(text: str, ts_list: Any) -> List[List[Any]]:
    words: List[List[Any]] = []
    if not ts_list:
        return words
    tokens = re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", text)
    for tok, pair in zip(tokens, ts_list):
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            words.append([round(float(pair[0]) / 1000.0, 3), round(float(pair[1]) / 1000.0, 3), tok])
    return words


def parse_funasr_output(raw_res: Any) -> Tuple[List[TranscriptSegment], str, List[List[Any]]]:
    """Parse FunASR `model.generate(...)` output into segments, full_text, and word timestamps."""
    segments: List[TranscriptSegment] = []
    all_words: List[List[Any]] = []

    if not raw_res:
        return segments, "", all_words

    item = raw_res[0] if isinstance(raw_res, (list, tuple)) else raw_res
    if not isinstance(item, dict):
        return segments, "", all_words

    sent_info = item.get("sentence_info") or []
    if sent_info:
        for s in sent_info:
            txt = (s.get("text") or "").strip()
            if not txt:
                continue
            st = round(float(s.get("start", 0)) / 1000.0, 3)
            ed = round(float(s.get("end", 0)) / 1000.0, 3)
            segments.append(TranscriptSegment(start=st, end=ed, text=txt))
            all_words.extend(_extract_word_timestamps(txt, s.get("timestamp")))
    else:
        txt = (item.get("text") or "").strip()
        ts_list = item.get("timestamp") or []
        if txt:
            st = round(float(ts_list[0][0]) / 1000.0, 3) if ts_list else 0.0
            ed = round(float(ts_list[-1][1]) / 1000.0, 3) if ts_list else 0.0
            segments.append(TranscriptSegment(start=st, end=ed, text=txt))
            all_words.extend(_extract_word_timestamps(txt, ts_list))

    full_text = " ".join(seg.text for seg in segments).strip()
    return segments, full_text, all_words


def _load_automodel(device: str) -> Tuple[Any, str]:
    """Instantiate FunASR AutoModel using local offline directories when available."""
    from funasr import AutoModel

    base_dir = get_funasr_base_dir()
    _ensure_safe_modelscope_cache(base_dir)
    targets = resolve_funasr_model_targets()
    offline = all(os.path.isdir(p) for p in targets.values())
    mode_label = "local-offline" if offline else "modelscope-hub"
    logger.info(
        f"加载 FunASR SeACo-Paraformer-zh + FSMN-VAD + CT-Punc (device={device}, source={mode_label})"
    )

    kwargs = {
        "model": targets["seaco_paraformer"],
        "vad_model": targets["fsmn_vad"],
        "vad_kwargs": {"max_single_segment_time": 30000},
        "punc_model": targets["ct_punc"],
        "disable_update": True,
    }
    try:
        return AutoModel(device=device, **kwargs), device
    except Exception as exc:
        if device.startswith("cuda"):
            logger.warning(f"FunASR 在 {device} 初始化失败（{exc}），自动降级到 CPU")
            return AutoModel(device="cpu", **kwargs), "cpu"
        raise


def get_funasr_singleton_model(device: str) -> Tuple[Any, str]:
    """Return process-wide singleton FunASR AutoModel, loading once thread-safely."""
    global _MODEL_SINGLETON, _MODEL_SINGLETON_DEVICE

    with _MODEL_LOAD_LOCK:
        if _MODEL_SINGLETON is not None and _MODEL_SINGLETON_DEVICE == device:
            return _MODEL_SINGLETON, _MODEL_SINGLETON_DEVICE
        model, actual_device = _load_automodel(device)
        _MODEL_SINGLETON = model
        _MODEL_SINGLETON_DEVICE = actual_device
        return _MODEL_SINGLETON, actual_device


def reset_funasr_singleton() -> None:
    """Clear the cached process-wide FunASR model singleton (primarily for tests)."""
    global _MODEL_SINGLETON, _MODEL_SINGLETON_DEVICE
    with _MODEL_LOAD_LOCK:
        _MODEL_SINGLETON = None
        _MODEL_SINGLETON_DEVICE = None


class FunASRTranscriber(Transcriber):
    """Local GPU/CPU Chinese ASR powered by Alibaba FunASR (SeACo-Paraformer-zh)."""

    def __init__(
        self,
        device: str = "cuda",
        hotwords: str = "",
        model_size: Optional[str] = None,  # backward-compat no-op
    ):
        self.model_size = FUNASR_MODEL_NAME
        self.hotwords = normalize_hotwords(hotwords)
        self.device = self._resolve_device(device)

    @staticmethod
    def _resolve_device(requested_device: Optional[str]) -> str:
        req = (requested_device or "cuda").strip().lower()
        if req == "cpu":
            return "cpu"
        cuda_info = get_cuda_info()
        if cuda_info["cuda_available"]:
            if req.startswith("cuda:"):
                return req
            return "cuda:0"
        logger.warning("未检测到可用 CUDA GPU，FunASR 自动回退至 CPU 推理")
        return "cpu"

    def _get_model(self) -> Any:
        model, actual_device = get_funasr_singleton_model(self.device)
        self.device = actual_device
        return model

    @timeit
    def transcript(self, file_path: str, hotwords: Optional[str] = None) -> TranscriptResult:
        if not file_path or not os.path.isfile(file_path):
            raise FileNotFoundError(f"待转写音频文件不存在: {file_path}")

        effective_hotwords = (
            normalize_hotwords(hotwords) if hotwords is not None else self.hotwords
        )
        cache_path = compute_asr_cache_path(file_path, effective_hotwords)

        # 同一音频和热词的并发请求只转一次。不同音频仍可并行预处理。
        with _CACHE_LOCKS_GUARD:
            lock = _CACHE_LOCKS.setdefault(cache_path, threading.Lock())
        with lock:
            return self._transcribe_cached(file_path, effective_hotwords, cache_path)

    def _transcribe_cached(self, file_path: str, effective_hotwords: str, cache_path: Path) -> TranscriptResult:
        cached = _load_asr_cache(cache_path)
        if cached is not None:
            logger.info(f"FunASR 命中文件指纹缓存 (<50ms): {os.path.basename(file_path)}")
            return cached

        temp_wav = None
        try:
            if not _is_pcm_16k_mono(file_path):
                fd, temp_wav = tempfile.mkstemp(suffix=".wav")
                os.close(fd)
                convert_to_wav_16k_mono(file_path, temp_wav)

            with _INFERENCE_LOCK:
                model = self._get_model()
                raw_res = model.generate(
                    input=temp_wav or str(file_path),
                    batch_size_s=300,
                    hotword=effective_hotwords,
                    sentence_timestamp=True,
                )
        finally:
            try:
                if temp_wav:
                    Path(temp_wav).unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(f"清理临时 WAV 失败 ({temp_wav}): {exc}")

        segments, full_text, words = parse_funasr_output(raw_res)
        result = TranscriptResult(
            language="zh",
            full_text=full_text,
            segments=segments,
            raw={
                "engine": "funasr",
                "model": FUNASR_MODEL_NAME,
                "device": self.device,
                "cached": False,
                "words": words,
            },
        )
        if segments or full_text:
            _save_asr_cache(cache_path, result, words, effective_hotwords)
        return result

    def on_finish(self, video_path: str, result: TranscriptResult) -> None:
        logger.info(f"FunASR 转写完成: {video_path}")
        transcription_finished.send({"file_path": video_path})
