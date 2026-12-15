"""Keyless local CLI Agent provider (`agy` / `codex`) with OpenAI-SDK-compatible client shim.

Allows ShizhiHouse to invoke locally installed Antigravity (`agy`) and Codex (`codex`)
CLIs directly with ZERO API keys across note generation, style rewrite, RAG Q&A
(including SSE streaming), and contact-sheet visual analysis.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, Generator, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlparse
import uuid

from app.enmus.exception import ProviderErrorEnum
from app.exceptions.provider import ProviderError
from app.utils.logger import get_logger

logger = get_logger(__name__)

CLI_AGENT_PROVIDER_IDS: Tuple[str, ...] = ("agy", "codex")
CLI_AGENT_PROVIDER_TYPE = "cli-agent"

DEFAULT_AGY_MODELS: List[str] = [
    "agy-default",
    "gemini-4-neon-low",
    "gemini-4-neon-medium",
    "gemini-4-neon-high",
    "gemini-4-carbon-low",
    "gemini-4-carbon-medium",
    "gemini-4-hydrogen-medium",
    "claude-sonnet-5-5-medium",
    "claude-opus-5-5-medium",
]

STARTER_AGY_MODELS: List[str] = [
    "agy-default",
    "gemini-4-carbon-medium",
    "gemini-4-neon-high",
    "claude-sonnet-5-5-medium",
]

DEFAULT_CODEX_MODELS: List[str] = [
    "codex-default",
    "gpt-5.4",
    "gpt-5.3-codex",
    "o3",
]

DEFAULT_CLI_TIMEOUT_SECONDS = 300.0
TEST_CONNECTION_TIMEOUT_SECONDS = 60.0
MODEL_LIST_CACHE_TTL_SECONDS = 60.0

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_MODEL_CACHE_LOCK = threading.Lock()
_MODEL_CACHE: Dict[Tuple[str, str], Tuple[float, List[str]]] = {}

_DATA_IMAGE_RE = re.compile(
    r"^data:image/([a-zA-Z0-9.+-]+);base64,(.+)$",
    re.DOTALL | re.IGNORECASE,
)
_CODEX_MODEL_LINE_RE = re.compile(r'^\s*model\s*=\s*["\']([^"\']+)["\']')
_IMAGE_EXT_BY_SUBTYPE = {
    "jpeg": ".jpg",
    "jpg": ".jpg",
    "png": ".png",
    "webp": ".webp",
    "gif": ".gif",
    "bmp": ".bmp",
}


def _subprocess_creationflags() -> int:
    return CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _build_subprocess_env() -> Dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _dedupe_preserve_order(items: Iterable[str]) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    for item in items:
        cleaned = str(item or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _get_attr_or_key(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _match_kind_token(raw: Any) -> Optional[str]:
    text = str(raw or "").strip().lower()
    if not text:
        return None
    if text in ("agy", "antigravity", "antigravity (agy)", "cli://agy"):
        return "agy"
    if text in ("codex", "codex cli", "openai codex", "cli://codex"):
        return "codex"
    if text.startswith("cli://"):
        scheme_target = text[len("cli://") :].split("/", 1)[0].strip()
        if scheme_target in CLI_AGENT_PROVIDER_IDS:
            return scheme_target
    return None


def resolve_cli_kind(provider_or_id: Any) -> Optional[str]:
    """Return `'agy'` or `'codex'` if the input represents a local CLI agent provider."""
    if provider_or_id is None:
        return None
    if isinstance(provider_or_id, str):
        return _match_kind_token(provider_or_id)

    for field in ("provider_id", "id", "base_url", "name", "provider_name", "provider"):
        matched = _match_kind_token(_get_attr_or_key(provider_or_id, field))
        if matched:
            return matched

    ptype = str(
        _get_attr_or_key(provider_or_id, "type")
        or _get_attr_or_key(provider_or_id, "provider_type")
        or _get_attr_or_key(provider_or_id, "provider")
        or ""
    ).strip().lower()
    if ptype == CLI_AGENT_PROVIDER_TYPE:
        for field in ("provider_id", "id", "base_url", "name", "provider_name"):
            text = str(_get_attr_or_key(provider_or_id, field) or "").strip().lower()
            if "agy" in text or "antigravity" in text:
                return "agy"
            if "codex" in text:
                return "codex"
    return None


def is_cli_agent_provider(provider_or_id: Any) -> bool:
    """Return True if the provider/config/id refers to Antigravity (`agy`) or Codex (`codex`)."""
    return resolve_cli_kind(provider_or_id) is not None


def is_keyless_provider(provider_or_id: Any) -> bool:
    """Return True if the provider does not require an API Key (CLI agents or Ollama)."""
    if is_cli_agent_provider(provider_or_id):
        return True
    if provider_or_id is None:
        return False
    if isinstance(provider_or_id, str):
        return provider_or_id.strip().lower() == "ollama"
    for field in ("provider_id", "id", "name", "provider_name", "provider"):
        if str(_get_attr_or_key(provider_or_id, field) or "").strip().lower() == "ollama":
            return True
    return False


def resolve_cli_binary(kind: str) -> Optional[str]:
    """Locate the local executable for `agy` or `codex` with Windows fallbacks."""
    normalized = resolve_cli_kind(kind)
    if not normalized:
        return None

    home = Path.home()
    candidates: List[Path] = []

    if normalized == "agy":
        found = shutil.which("agy")
        if found:
            return str(found)
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            candidates.append(Path(local_app_data) / "agy" / "bin" / "agy.exe")
            candidates.append(Path(local_app_data) / "Programs" / "agy" / "bin" / "agy.exe")
        if os.name == "nt":
            candidates.append(home / ".local" / "bin" / "agy.exe")
        candidates.append(home / ".local" / "bin" / "agy")
    elif normalized == "codex":
        found = shutil.which("codex")
        if found and not str(found).lower().endswith(".ps1"):
            return str(found)
        if os.name == "nt":
            found_cmd = shutil.which("codex.cmd")
            if found_cmd:
                return str(found_cmd)
        app_data = os.environ.get("APPDATA", "").strip()
        if app_data:
            candidates.append(Path(app_data) / "npm" / "codex.cmd")
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            candidates.append(Path(local_app_data) / "npm" / "codex.cmd")
        if os.name == "nt":
            candidates.append(home / ".local" / "bin" / "codex.cmd")
            candidates.append(home / ".local" / "bin" / "codex.exe")
        candidates.append(home / ".local" / "bin" / "codex")

    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def get_cli_agent_status(kind: str) -> Dict[str, Any]:
    """Return non-secret CLI availability metadata for UI & service readiness checks."""
    normalized = resolve_cli_kind(kind) or str(kind or "").strip().lower()
    cli_path = resolve_cli_binary(normalized) or ""
    available = bool(cli_path)

    if normalized == "agy":
        hint = (
            "已检测到本机 Antigravity CLI · 免 API Key 直连"
            if available
            else "未检测到本机 agy 命令，请先安装并登录 Antigravity CLI"
        )
    elif normalized == "codex":
        hint = (
            "已检测到本机 Codex CLI · 免 API Key 直连"
            if available
            else "未检测到本机 codex 命令，请先安装并登录 Codex CLI（npm i -g @openai/codex）"
        )
    else:
        hint = "未检测到本机 CLI 命令"

    return {
        "cli_available": available,
        "cli_path": cli_path,
        "cli_command": normalized,
        "cli_hint": hint,
    }


def read_codex_configured_model(config_path: Optional[Path] = None) -> Optional[str]:
    """Safely read ONLY the top-level `model = "..."` setting from `~/.codex/config.toml`.

    Never reads, returns, or logs secrets/keys/tokens.
    """
    path = config_path if config_path is not None else (Path.home() / ".codex" / "config.toml")
    try:
        if not path.is_file():
            return None
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            for raw_line in handle:
                stripped = raw_line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                # Stop at the first TOML table header so we only inspect top-level `model`.
                if stripped.startswith("["):
                    break
                match = _CODEX_MODEL_LINE_RE.match(raw_line)
                if match:
                    val = match.group(1).strip()
                    if val and len(val) <= 128:
                        return val
                    return None
    except OSError:
        return None
    return None


def get_starter_cli_models(kind: str) -> List[str]:
    """Return initial models auto-seeded for a detected CLI agent provider."""
    normalized = resolve_cli_kind(kind)
    if normalized == "agy":
        return list(STARTER_AGY_MODELS)
    if normalized == "codex":
        items = ["codex-default"]
        configured = read_codex_configured_model()
        if configured:
            items.append(configured)
        return _dedupe_preserve_order(items)
    return []


def clear_cli_model_cache() -> None:
    """Clear in-memory model discovery cache (primarily for tests & manual refreshes)."""
    with _MODEL_CACHE_LOCK:
        _MODEL_CACHE.clear()


def _parse_agy_models_output(stdout: str) -> List[str]:
    parsed: List[str] = []
    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.lower().startswith("fetching available models"):
            continue
        if "\t" in raw_line:
            model_id = raw_line.split("\t", 1)[0].strip()
        else:
            parts = line.split()
            if len(parts) == 1 and re.fullmatch(r"[A-Za-z0-9._:-]+", parts[0]):
                model_id = parts[0]
            else:
                continue
        if model_id and " " not in model_id and not model_id.endswith("..."):
            parsed.append(model_id)
    return _dedupe_preserve_order(parsed)


def list_cli_agent_models(kind: str, *, force_refresh: bool = False) -> List[str]:
    """Discover available models for `agy` or `codex` (with TTL cache & safe fallbacks)."""
    normalized = resolve_cli_kind(kind)
    if normalized == "agy":
        agy_bin = resolve_cli_binary("agy")
        if not agy_bin:
            return list(DEFAULT_AGY_MODELS)

        cache_key = ("agy", agy_bin)
        now = time.monotonic()
        if not force_refresh:
            with _MODEL_CACHE_LOCK:
                cached = _MODEL_CACHE.get(cache_key)
                if cached and (now - cached[0]) < MODEL_LIST_CACHE_TTL_SECONDS:
                    return list(cached[1])

        models: List[str] = []
        try:
            proc = subprocess.run(
                [agy_bin, "models"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=20,
                creationflags=_subprocess_creationflags(),
                env=_build_subprocess_env(),
            )
            if proc.returncode == 0:
                stdout = proc.stdout.decode("utf-8", errors="replace")
                discovered = _parse_agy_models_output(stdout)
                if discovered:
                    models = _dedupe_preserve_order(["agy-default", *discovered])
        except Exception as exc:
            logger.warning(f"获取 agy models 失败，使用内置兜底列表: {exc}")

        if not models:
            models = list(DEFAULT_AGY_MODELS)

        with _MODEL_CACHE_LOCK:
            _MODEL_CACHE[cache_key] = (now, list(models))
        return list(models)

    if normalized == "codex":
        configured = read_codex_configured_model()
        items = ["codex-default"]
        if configured:
            items.append(configured)
        items.extend(["gpt-5.4", "gpt-5.3-codex", "o3"])
        return _dedupe_preserve_order(items)

    return []


# ---------------------------------------------------------------------------
# Prompt flattening & multimodal image extraction
# ---------------------------------------------------------------------------

def _save_image_url_to_tmpdir(url: str, tmpdir: Path, index: int) -> Optional[Path]:
    raw = str(url or "").strip()
    if not raw:
        return None

    data_match = _DATA_IMAGE_RE.match(raw)
    if data_match:
        subtype = data_match.group(1).lower()
        b64_payload = data_match.group(2).strip()
        ext = _IMAGE_EXT_BY_SUBTYPE.get(subtype, ".png")
        try:
            img_bytes = base64.b64decode(b64_payload, validate=False)
        except Exception as exc:
            logger.warning(f"解码内联图片 base64 失败，已跳过: {exc}")
            return None
        target = tmpdir / f"image_{index:02d}{ext}"
        target.write_bytes(img_bytes)
        return target

    local_path: Optional[Path] = None
    if raw.lower().startswith("file://"):
        parsed = urlparse(raw)
        decoded_path = unquote(parsed.path or "")
        if sys.platform == "win32" and decoded_path.startswith("/") and len(decoded_path) >= 3 and decoded_path[2] == ":":
            decoded_path = decoded_path[1:]
        local_path = Path(decoded_path)
    elif not raw.lower().startswith(("http://", "https://")):
        local_path = Path(raw)

    if local_path is not None:
        try:
            if local_path.is_file():
                ext = local_path.suffix.lower() or ".jpg"
                target = tmpdir / f"image_{index:02d}{ext}"
                shutil.copy2(local_path, target)
                return target
        except OSError as exc:
            logger.warning(f"复制本地图片到临时目录失败，已跳过: {exc}")
    return None


def _flatten_messages_and_images(
    messages: Iterable[Any],
    tmpdir: Path,
) -> Tuple[str, List[Path]]:
    """Flatten OpenAI `messages` into a clean text prompt and extract images into `tmpdir`."""
    parsed_turns: List[Tuple[str, str]] = []
    image_paths: List[Path] = []
    image_counter = 0

    for msg in messages or []:
        role = str(_get_attr_or_key(msg, "role") or "user").strip().lower()
        content = _get_attr_or_key(msg, "content")

        text_parts: List[str] = []
        if isinstance(content, str):
            if content.strip():
                text_parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, str):
                    if block.strip():
                        text_parts.append(block)
                    continue
                if not isinstance(block, dict):
                    continue
                btype = str(block.get("type") or "").strip().lower()
                if btype in ("text", "input_text", "output_text"):
                    txt = str(block.get("text") or "")
                    if txt.strip():
                        text_parts.append(txt)
                elif btype == "image_url":
                    img_field = block.get("image_url")
                    img_url = img_field.get("url") if isinstance(img_field, dict) else img_field
                    if img_url:
                        image_counter += 1
                        saved = _save_image_url_to_tmpdir(str(img_url), tmpdir, image_counter)
                        if saved is not None:
                            image_paths.append(saved)

        joined_text = "\n".join(text_parts).strip()
        if joined_text:
            parsed_turns.append((role, joined_text))

    if not parsed_turns and image_paths:
        return "请分析提供的图片内容并作答。", image_paths
    if len(parsed_turns) == 1 and parsed_turns[0][0] == "user":
        return parsed_turns[0][1], image_paths

    role_headers = {
        "system": "[System]",
        "user": "[User]",
        "assistant": "[Assistant]",
        "tool": "[Tool]",
    }
    sections = [
        f"{role_headers.get(role, f'[{role.title()}]')}\n{text}"
        for role, text in parsed_turns
    ]
    return "\n\n".join(sections), image_paths


# ---------------------------------------------------------------------------
# Subprocess runners (AGY & Codex)
# ---------------------------------------------------------------------------

def _kill_process_quietly(proc: subprocess.Popen[bytes]) -> None:
    try:
        if proc.poll() is None:
            proc.kill()
    except OSError:
        pass


def _start_stdin_writer(proc: subprocess.Popen[bytes], data: bytes) -> threading.Thread:
    def _writer() -> None:
        try:
            if proc.stdin is not None:
                proc.stdin.write(data)
                proc.stdin.flush()
        except OSError:
            pass
        finally:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass

    thread = threading.Thread(target=_writer, daemon=True)
    thread.start()
    return thread


def _start_stderr_reader(proc: subprocess.Popen[bytes], bucket: List[bytes]) -> threading.Thread:
    def _reader() -> None:
        try:
            if proc.stderr is not None:
                bucket.append(proc.stderr.read())
        except OSError:
            pass

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    return thread


def _iter_agy_events(
    *,
    messages: Iterable[Any],
    model: Optional[str],
    timeout: float,
) -> Generator[str, None, None]:
    agy_bin = resolve_cli_binary("agy")
    if not agy_bin:
        raise RuntimeError(get_cli_agent_status("agy")["cli_hint"])

    effective_timeout = max(10, int(round(float(timeout or DEFAULT_CLI_TIMEOUT_SECONDS))))
    tmpdir_obj = tempfile.TemporaryDirectory(prefix="shizhi_agy_")
    tmpdir_path = Path(tmpdir_obj.name)
    proc: Optional[subprocess.Popen[bytes]] = None
    timer: Optional[threading.Timer] = None
    timed_out = threading.Event()
    stderr_bucket: List[bytes] = []
    writer_thread: Optional[threading.Thread] = None
    stderr_thread: Optional[threading.Thread] = None

    try:
        prompt, image_paths = _flatten_messages_and_images(messages, tmpdir_path)
        cmd = [
            agy_bin,
            "--disable-slash-commands",
            "--sandbox",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--print-timeout",
            f"{effective_timeout}s",
        ]
        cleaned_model = str(model or "").strip()
        if cleaned_model and cleaned_model.lower() not in ("default", "agy-default"):
            cmd.extend(["--model", cleaned_model])
        if image_paths:
            cmd.extend(["--add-dir", str(tmpdir_path)])
            paths_block = "\n".join(f"- {p}" for p in image_paths)
            prompt = (
                "请在同一轮直接并行调用 read_file（或 view_file）一次性读取以下全部本地图片文件（切勿调用任何其他无关工具，也不要输出中间思考说明），观察完整画面内容后立即严格按要求输出最终结果：\n"
                f"{paths_block}\n\n"
                f"{prompt}"
            )

        # Pure UTF-8 without BOM
        payload = (
            json.dumps(
                {"event": "user", "message": {"role": "user", "content": prompt}},
                ensure_ascii=False,
            )
            + "\n"
        ).encode("utf-8")

        proc = subprocess.Popen(
            cmd,
            cwd=str(tmpdir_path),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_subprocess_creationflags(),
            env=_build_subprocess_env(),
        )

        def _on_timeout() -> None:
            timed_out.set()
            if proc is not None:
                _kill_process_quietly(proc)

        timer = threading.Timer(effective_timeout + 10.0, _on_timeout)
        timer.daemon = True
        timer.start()

        writer_thread = _start_stdin_writer(proc, payload)
        stderr_thread = _start_stderr_reader(proc, stderr_bucket)

        yielded_any = False
        final_response = ""
        result_error: Optional[str] = None

        assert proc.stdout is not None
        for raw_line in iter(proc.stdout.readline, b""):
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(evt, dict):
                continue

            evt_type = evt.get("event")
            if evt_type == "step_update":
                su = evt.get("step_update") or {}
                if isinstance(su, dict) and su.get("step_type") == "agent_response":
                    delta = su.get("text_delta")
                    if delta:
                        text_piece = str(delta)
                        yielded_any = True
                        yield text_piece
            elif evt_type == "result":
                res = evt.get("result") or {}
                if isinstance(res, dict):
                    if str(res.get("status") or "").upper() == "ERROR":
                        result_error = str(res.get("error") or "AGY 执行失败")
                    resp_text = res.get("response")
                    if resp_text:
                        final_response = str(resp_text)

        proc.wait(timeout=15)
        if writer_thread is not None:
            writer_thread.join(timeout=2)
        if stderr_thread is not None:
            stderr_thread.join(timeout=2)

        if timed_out.is_set():
            raise RuntimeError(f"Antigravity CLI 执行超时（>{effective_timeout}s）")
        if result_error:
            raise RuntimeError(result_error)
        if proc.returncode != 0:
            stderr_text = b"".join(stderr_bucket).decode("utf-8", errors="replace").strip()
            detail = stderr_text[:600] if stderr_text else f"exit code {proc.returncode}"
            raise RuntimeError(f"Antigravity CLI 执行失败：{detail}")

        if not yielded_any and final_response:
            yield final_response
        elif not yielded_any and not final_response:
            stderr_text = b"".join(stderr_bucket).decode("utf-8", errors="replace").strip()
            detail = f"（{stderr_text[:300]}）" if stderr_text else ""
            raise RuntimeError(f"Antigravity CLI 未返回有效文本内容{detail}")
    finally:
        if timer is not None:
            timer.cancel()
        if proc is not None:
            _kill_process_quietly(proc)
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except OSError:
                pass
            try:
                if proc.stderr is not None:
                    proc.stderr.close()
            except OSError:
                pass
        tmpdir_obj.cleanup()


def _run_agy_sync(
    *,
    messages: Iterable[Any],
    model: Optional[str],
    timeout: float,
) -> str:
    agy_bin = resolve_cli_binary("agy")
    if not agy_bin:
        raise RuntimeError(get_cli_agent_status("agy")["cli_hint"])

    effective_timeout = max(10, int(round(float(timeout or DEFAULT_CLI_TIMEOUT_SECONDS))))
    with tempfile.TemporaryDirectory(prefix="shizhi_agy_") as tmpdir:
        tmpdir_path = Path(tmpdir)
        prompt, image_paths = _flatten_messages_and_images(messages, tmpdir_path)

        cmd = [
            agy_bin,
            "--disable-slash-commands",
            "--sandbox",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--print-timeout",
            f"{effective_timeout}s",
        ]
        cleaned_model = str(model or "").strip()
        if cleaned_model and cleaned_model.lower() not in ("default", "agy-default"):
            cmd.extend(["--model", cleaned_model])
        if image_paths:
            cmd.extend(["--add-dir", str(tmpdir_path)])
            paths_block = "\n".join(f"- {p}" for p in image_paths)
            prompt = (
                "请在同一轮直接并行调用 read_file（或 view_file）一次性读取以下全部本地图片文件（切勿调用任何其他无关工具，也不要输出中间思考说明），观察完整画面内容后立即严格按要求输出最终结果：\n"
                f"{paths_block}\n\n"
                f"{prompt}"
            )

        payload = (
            json.dumps(
                {"event": "user", "message": {"role": "user", "content": prompt}},
                ensure_ascii=False,
            )
            + "\n"
        ).encode("utf-8")

        try:
            proc = subprocess.run(
                cmd,
                input=payload,
                cwd=str(tmpdir_path),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=effective_timeout + 10.0,
                creationflags=_subprocess_creationflags(),
                env=_build_subprocess_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Antigravity CLI 执行超时（>{effective_timeout}s）") from exc

        stdout_text = proc.stdout.decode("utf-8", errors="replace")
        stderr_text = proc.stderr.decode("utf-8", errors="replace").strip()

        deltas: List[str] = []
        final_response = ""
        for raw_line in stdout_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(evt, dict):
                continue
            evt_type = evt.get("event")
            if evt_type == "step_update":
                su = evt.get("step_update") or {}
                if isinstance(su, dict) and su.get("step_type") == "agent_response":
                    delta = su.get("text_delta")
                    if delta:
                        deltas.append(str(delta))
            elif evt_type == "result":
                res = evt.get("result") or {}
                if isinstance(res, dict):
                    if str(res.get("status") or "").upper() == "ERROR":
                        raise RuntimeError(str(res.get("error") or "AGY 执行失败"))
                    if res.get("response"):
                        final_response = str(res["response"])

        if proc.returncode != 0:
            detail = stderr_text[:600] if stderr_text else f"exit code {proc.returncode}"
            raise RuntimeError(f"Antigravity CLI 执行失败：{detail}")

        text = final_response.strip() if final_response else "".join(deltas).strip()
        if not text:
            detail = f"（{stderr_text[:300]}）" if stderr_text else ""
            raise RuntimeError(f"Antigravity CLI 未返回有效文本内容{detail}")
        return text


def _extract_codex_item_text(item: Dict[str, Any]) -> str:
    text = item.get("text")
    if isinstance(text, str) and text:
        return text
    content = item.get("content")
    if isinstance(content, str) and content:
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, dict):
                btext = block.get("text")
                if isinstance(btext, str) and btext:
                    parts.append(btext)
        return "".join(parts)
    return ""


def _build_codex_cmd(
    codex_bin: str,
    tmpdir_path: Path,
    out_file: Path,
    model: Optional[str],
    image_paths: List[Path],
    *,
    json_events: bool,
) -> List[str]:
    cmd = [
        codex_bin,
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "-C",
        str(tmpdir_path),
        "-o",
        str(out_file),
    ]
    if json_events:
        cmd.append("--json")
    cleaned_model = str(model or "").strip()
    if cleaned_model and cleaned_model.lower() not in ("default", "codex-default"):
        cmd.extend(["-m", cleaned_model])
    for img in image_paths:
        cmd.extend(["-i", str(img)])
    cmd.append("-")
    return cmd


def _run_codex_sync(
    *,
    messages: Iterable[Any],
    model: Optional[str],
    timeout: float,
) -> str:
    codex_bin = resolve_cli_binary("codex")
    if not codex_bin:
        raise RuntimeError(get_cli_agent_status("codex")["cli_hint"])

    effective_timeout = max(10.0, float(timeout or DEFAULT_CLI_TIMEOUT_SECONDS))
    with tempfile.TemporaryDirectory(prefix="shizhi_codex_") as tmpdir:
        tmpdir_path = Path(tmpdir)
        out_file = tmpdir_path / "codex_output.txt"
        prompt, image_paths = _flatten_messages_and_images(messages, tmpdir_path)
        cmd = _build_codex_cmd(
            codex_bin,
            tmpdir_path,
            out_file,
            model,
            image_paths,
            json_events=False,
        )

        try:
            proc = subprocess.run(
                cmd,
                input=prompt.encode("utf-8"),
                cwd=str(tmpdir_path),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=effective_timeout,
                creationflags=_subprocess_creationflags(),
                env=_build_subprocess_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Codex CLI 执行超时（>{int(effective_timeout)}s）") from exc

        stdout_text = proc.stdout.decode("utf-8", errors="replace").strip()
        stderr_text = proc.stderr.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            detail = (stderr_text or stdout_text)[:600] or f"exit code {proc.returncode}"
            raise RuntimeError(f"Codex CLI 执行失败：{detail}")

        result_text = ""
        if out_file.is_file():
            try:
                result_text = out_file.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                result_text = ""
        if not result_text:
            result_text = stdout_text
        if not result_text:
            detail = f"（{stderr_text[:300]}）" if stderr_text else ""
            raise RuntimeError(f"Codex CLI 未返回有效文本内容{detail}")
        return result_text


def _iter_codex_events(
    *,
    messages: Iterable[Any],
    model: Optional[str],
    timeout: float,
) -> Generator[str, None, None]:
    codex_bin = resolve_cli_binary("codex")
    if not codex_bin:
        raise RuntimeError(get_cli_agent_status("codex")["cli_hint"])

    effective_timeout = max(10.0, float(timeout or DEFAULT_CLI_TIMEOUT_SECONDS))
    tmpdir_obj = tempfile.TemporaryDirectory(prefix="shizhi_codex_")
    tmpdir_path = Path(tmpdir_obj.name)
    out_file = tmpdir_path / "codex_output.txt"
    proc: Optional[subprocess.Popen[bytes]] = None
    timer: Optional[threading.Timer] = None
    timed_out = threading.Event()
    stderr_bucket: List[bytes] = []
    writer_thread: Optional[threading.Thread] = None
    stderr_thread: Optional[threading.Thread] = None

    try:
        prompt, image_paths = _flatten_messages_and_images(messages, tmpdir_path)
        cmd = _build_codex_cmd(
            codex_bin,
            tmpdir_path,
            out_file,
            model,
            image_paths,
            json_events=True,
        )

        proc = subprocess.Popen(
            cmd,
            cwd=str(tmpdir_path),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_subprocess_creationflags(),
            env=_build_subprocess_env(),
        )

        def _on_timeout() -> None:
            timed_out.set()
            if proc is not None:
                _kill_process_quietly(proc)

        timer = threading.Timer(effective_timeout, _on_timeout)
        timer.daemon = True
        timer.start()

        writer_thread = _start_stdin_writer(proc, prompt.encode("utf-8"))
        stderr_thread = _start_stderr_reader(proc, stderr_bucket)

        yielded_any = False
        emitted_by_item: Dict[str, str] = {}
        stream_error: Optional[str] = None

        assert proc.stdout is not None
        for raw_line in iter(proc.stdout.readline, b""):
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(evt, dict):
                continue

            evt_type = str(evt.get("type") or "")
            if evt_type in ("error", "turn.failed"):
                err_obj = evt.get("error")
                if isinstance(err_obj, dict):
                    stream_error = str(err_obj.get("message") or evt.get("message") or "Codex CLI 执行失败")
                else:
                    stream_error = str(evt.get("message") or err_obj or "Codex CLI 执行失败")
                continue

            if evt_type in ("item.updated", "item.completed"):
                item = evt.get("item")
                if isinstance(item, dict) and item.get("type") == "agent_message":
                    item_id = str(item.get("id") or "__default__")
                    full_text = _extract_codex_item_text(item)
                    prev = emitted_by_item.get(item_id, "")
                    if full_text:
                        if full_text.startswith(prev):
                            delta = full_text[len(prev) :]
                        elif full_text != prev:
                            delta = full_text
                        else:
                            delta = ""
                        emitted_by_item[item_id] = full_text
                        if delta:
                            yielded_any = True
                            yield delta
            elif "delta" in evt and isinstance(evt.get("delta"), str):
                delta = evt["delta"]
                if delta:
                    item_id = str(evt.get("item_id") or "__default__")
                    emitted_by_item[item_id] = emitted_by_item.get(item_id, "") + delta
                    yielded_any = True
                    yield delta

        proc.wait(timeout=15)
        if writer_thread is not None:
            writer_thread.join(timeout=2)
        if stderr_thread is not None:
            stderr_thread.join(timeout=2)

        if timed_out.is_set():
            raise RuntimeError(f"Codex CLI 执行超时（>{int(effective_timeout)}s）")
        if stream_error:
            raise RuntimeError(stream_error)
        if proc.returncode != 0:
            stderr_text = b"".join(stderr_bucket).decode("utf-8", errors="replace").strip()
            detail = stderr_text[:600] if stderr_text else f"exit code {proc.returncode}"
            raise RuntimeError(f"Codex CLI 执行失败：{detail}")

        if not yielded_any:
            fallback_text = ""
            if out_file.is_file():
                try:
                    fallback_text = out_file.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    fallback_text = ""
            if fallback_text:
                yield fallback_text
            else:
                stderr_text = b"".join(stderr_bucket).decode("utf-8", errors="replace").strip()
                detail = f"（{stderr_text[:300]}）" if stderr_text else ""
                raise RuntimeError(f"Codex CLI 未返回有效文本内容{detail}")
    finally:
        if timer is not None:
            timer.cancel()
        if proc is not None:
            _kill_process_quietly(proc)
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except OSError:
                pass
            try:
                if proc.stderr is not None:
                    proc.stderr.close()
            except OSError:
                pass
        tmpdir_obj.cleanup()


# ---------------------------------------------------------------------------
# OpenAI-SDK-compatible shim classes
# ---------------------------------------------------------------------------

def _build_completion_response(kind: str, model: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"cli-{kind}-{uuid.uuid4().hex[:12]}",
        object="chat.completion",
        created=int(time.time()),
        model=model or f"{kind}-default",
        choices=[
            SimpleNamespace(
                index=0,
                message=SimpleNamespace(role="assistant", content=text, tool_calls=None),
                finish_reason="stop",
            )
        ],
    )


def _build_stream_chunk(
    stream_id: str,
    created: int,
    model: str,
    delta_text: str,
    finish_reason: Optional[str] = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=stream_id,
        object="chat.completion.chunk",
        created=created,
        model=model,
        choices=[
            SimpleNamespace(
                index=0,
                delta=SimpleNamespace(role="assistant", content=delta_text, tool_calls=None),
                finish_reason=finish_reason,
            )
        ],
    )


class _CliModelItem:
    def __init__(self, model_id: str, owned_by: str) -> None:
        self.id = model_id
        self.object = "model"
        self.created = None
        self.owned_by = owned_by

    def model_dump(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "object": self.object,
            "created": self.created,
            "owned_by": self.owned_by,
        }

    def dict(self) -> Dict[str, Any]:
        return self.model_dump()


class _CliModels:
    def __init__(self, kind: str) -> None:
        self._kind = kind

    def list(self) -> SimpleNamespace:
        owned_by = "Antigravity (AGY)" if self._kind == "agy" else "Codex CLI"
        models = list_cli_agent_models(self._kind)
        return SimpleNamespace(data=[_CliModelItem(mid, owned_by) for mid in models])


class _CliStreamIterator:
    """Iterable & context-managed stream of OpenAI-compatible chat completion chunks."""

    def __init__(self, kind: str, model: str, delta_gen: Generator[str, None, None]) -> None:
        self._kind = kind
        self._model = model or f"{kind}-default"
        self._delta_gen = delta_gen
        self._stream_id = f"cli-{kind}-{uuid.uuid4().hex[:12]}"
        self._created = int(time.time())
        self._closed = False

    def __enter__(self) -> "_CliStreamIterator":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._delta_gen.close()
            except Exception:
                pass

    def __iter__(self) -> Generator[SimpleNamespace, None, None]:
        try:
            for piece in self._delta_gen:
                if piece:
                    yield _build_stream_chunk(
                        self._stream_id,
                        self._created,
                        self._model,
                        piece,
                        finish_reason=None,
                    )
        finally:
            self.close()


class _CliStreamContext:
    """Context manager compatible with `with client.beta.chat.completions.stream(...) as s:`."""

    def __init__(self, completions: "_CliChatCompletions", kwargs: Dict[str, Any]) -> None:
        self._completions = completions
        self._kwargs = dict(kwargs)
        self._stream: Optional[_CliStreamIterator] = None
        self._collected: List[str] = []
        self._final_response: Optional[SimpleNamespace] = None

    def __enter__(self) -> "_CliStreamContext":
        params = dict(self._kwargs)
        params["stream"] = True
        self._stream = self._completions.create(**params)
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._stream is not None:
            self._stream.close()
        return False

    def __iter__(self) -> Generator[SimpleNamespace, None, None]:
        if self._stream is None:
            return
        for chunk in self._stream:
            if chunk.choices and chunk.choices[0].delta.content:
                self._collected.append(chunk.choices[0].delta.content)
            yield chunk

    def get_final_completion(self) -> SimpleNamespace:
        if self._final_response is not None:
            return self._final_response
        if self._stream is not None:
            for chunk in self._stream:
                if chunk.choices and chunk.choices[0].delta.content:
                    self._collected.append(chunk.choices[0].delta.content)
        model = str(self._kwargs.get("model") or self._completions._default_model or f"{self._completions._kind}-default")
        self._final_response = _build_completion_response(
            self._completions._kind,
            model,
            "".join(self._collected).strip(),
        )
        return self._final_response


class _CliChatCompletions:
    def __init__(self, kind: str, default_model: Optional[str], timeout: float) -> None:
        self._kind = kind
        self._default_model = default_model
        self._timeout = timeout

    def create(
        self,
        *,
        model: Optional[str] = None,
        messages: Iterable[Any],
        stream: bool = False,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> Any:
        # Gracefully accept and ignore OpenAI-specific params like temperature/max_tokens/tools
        _ = kwargs
        effective_model = str(model or self._default_model or f"{self._kind}-default").strip()
        effective_timeout = float(timeout) if timeout is not None else self._timeout

        if stream:
            if self._kind == "agy":
                gen = _iter_agy_events(messages=messages, model=effective_model, timeout=effective_timeout)
            else:
                gen = _iter_codex_events(messages=messages, model=effective_model, timeout=effective_timeout)
            return _CliStreamIterator(self._kind, effective_model, gen)

        if self._kind == "agy":
            text = _run_agy_sync(messages=messages, model=effective_model, timeout=effective_timeout)
        else:
            text = _run_codex_sync(messages=messages, model=effective_model, timeout=effective_timeout)
        return _build_completion_response(self._kind, effective_model, text)


class _CliBetaChatCompletions:
    def __init__(self, completions: _CliChatCompletions) -> None:
        self._completions = completions

    def stream(self, **kwargs: Any) -> _CliStreamContext:
        return _CliStreamContext(self._completions, kwargs)


class CliAgentClient:
    """OpenAI-SDK-compatible client backed by local `agy` or `codex` CLI."""

    _is_cli_agent: bool = True

    def __init__(
        self,
        kind: str,
        default_model: Optional[str] = None,
        timeout: float = DEFAULT_CLI_TIMEOUT_SECONDS,
    ) -> None:
        normalized = resolve_cli_kind(kind)
        if not normalized:
            raise ValueError(f"不支持的本地 CLI 模型供应商：{kind}")
        self.cli_kind = normalized
        self.default_model = default_model or f"{normalized}-default"
        self.timeout = float(timeout)

        completions = _CliChatCompletions(normalized, self.default_model, self.timeout)
        self.chat = SimpleNamespace(completions=completions)
        self.beta = SimpleNamespace(chat=SimpleNamespace(completions=_CliBetaChatCompletions(completions)))
        self.models = _CliModels(normalized)

    def __enter__(self) -> "CliAgentClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    def close(self) -> None:
        return None


class CliAgentProvider:
    """Provider wrapper matching `OpenAICompatibleProvider` interface."""

    def __init__(
        self,
        kind: str,
        model: Optional[str] = None,
        timeout: float = DEFAULT_CLI_TIMEOUT_SECONDS,
    ) -> None:
        normalized = resolve_cli_kind(kind)
        if not normalized:
            raise ValueError(f"不支持的本地 CLI 模型供应商：{kind}")
        self.kind = normalized
        self.model = model
        self.client = CliAgentClient(kind=normalized, default_model=model, timeout=timeout)

    @property
    def get_client(self) -> CliAgentClient:
        return self.client

    @staticmethod
    def test_connection(
        kind: str,
        model: Optional[str] = None,
        timeout: float = TEST_CONNECTION_TIMEOUT_SECONDS,
    ) -> bool:
        """Run a minimal live round-trip against the local CLI (`Reply only OK.`)."""
        normalized = resolve_cli_kind(kind)
        if not normalized:
            raise ProviderError(
                code=ProviderErrorEnum.CONNECTION_TEST_FAILED.code,
                message=f"未知的本地 CLI 供应商：{kind}",
            )

        status = get_cli_agent_status(normalized)
        if not status["cli_available"]:
            raise ProviderError(
                code=ProviderErrorEnum.CONNECTION_TEST_FAILED.code,
                message=status["cli_hint"],
            )

        label = "Antigravity (AGY)" if normalized == "agy" else "Codex CLI"
        effective_model = (model or "").strip() or f"{normalized}-default"
        try:
            with CliAgentClient(kind=normalized, default_model=effective_model, timeout=timeout) as client:
                response = client.chat.completions.create(
                    model=effective_model,
                    messages=[{"role": "user", "content": "Reply only OK."}],
                    stream=False,
                    timeout=timeout,
                )
            content = ""
            if getattr(response, "choices", None):
                msg = getattr(response.choices[0], "message", None)
                content = str(getattr(msg, "content", "") or "").strip()
            if not content:
                raise RuntimeError("未返回有效文本回复")
            logger.info(f"{label} 连通性测试成功（model={effective_model}）")
            return True
        except ProviderError:
            raise
        except Exception as exc:
            detail = str(exc)[:1000]
            logger.warning(f"{label} 连通性测试失败（model={effective_model}）：{detail}")
            raise ProviderError(
                code=ProviderErrorEnum.CONNECTION_TEST_FAILED.code,
                message=f"{label} 连接测试失败：{detail}",
            ) from exc
