"""Smart dual-mode client for ShizhiHouse (`shizhi` CLI & stdio MCP server).

- Auto-detects a live ShizhiHouse backend (`SHIZHI_API_URL` -> `:8484` -> desktop `:38484` -> Harness `:38485`).
- Uses live HTTP APIs when online so open Web / Desktop UI stays in sync in real time.
- Runs read/query/local-ASR/export operations cleanly offline when backend is stopped.
- Can silently auto-start the local backend (no console window, no browser popup) for
  pipeline commands (`note`, `download`, `vision`, `rewrite`, `ask`).
- Never exposes delete/clean endpoints and strictly strips/redacts API keys & cookies.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse
import webbrowser
import zipfile

import httpx

from app.cli import installer
from app.gpt.cli_agent_provider import resolve_cli_binary, resolve_cli_kind
from app.services.agent_audit import get_agent_status, sanitize_payload, sanitize_text

DEFAULT_BACKEND_HOST = "127.0.0.1"
DEFAULT_BACKEND_PORT = 8484
DESKTOP_BACKEND_PORT = 38484
HARNESS_BACKEND_PORT = 38485
DEFAULT_FRONTEND_PORT = 3017
DEFAULT_HEALTH_TIMEOUT = 1.5
PREFERRED_DEFAULT_MODELS = ("deepseek-v4.1-flash", "deepseek-chat")

_CWD_LOCK = threading.RLock()


class ShizhiClientError(RuntimeError):
    """Actionable user/agent error raised by ShizhiClient."""


def _is_local_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _merge_hotwords(*parts: Optional[str]) -> str:
    seen: set[str] = set()
    merged: List[str] = []
    for raw in parts:
        if not raw:
            continue
        for tok in re.split(r"[\s,，、;；]+", str(raw).strip()):
            if tok and tok not in seen:
                seen.add(tok)
                merged.append(tok)
    return " ".join(merged)


def _format_srt_timestamp(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _format_mmss(seconds: float) -> str:
    total = max(0, int(float(seconds)))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _build_srt(segments: Iterable[Dict[str, Any]]) -> str:
    blocks: List[str] = []
    for idx, seg in enumerate(segments, start=1):
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        start = _format_srt_timestamp(float(seg.get("start", 0.0)))
        end = _format_srt_timestamp(float(seg.get("end", 0.0)))
        blocks.append(f"{idx}\n{start} --> {end}\n{text}\n")
    return "\n".join(blocks).strip() + ("\n" if blocks else "")


def _clean_export_title(raw: str) -> str:
    text = re.sub(r"《([^》]+)》", r"\1", raw or "")
    text = re.sub(r"[【\[][^】\]]*[】\]]\s*", "", text)
    text = re.sub(r"全程教学视频|教学视频|完整版|高清|1080P|4K", "", text, flags=re.I)
    text = re.sub(r"p0*\d+\s*", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    return text or "未命名笔记"


def _strip_provider_secrets(provider: Dict[str, Any]) -> Dict[str, Any]:
    """Keep only non-secret provider metadata (never retain api_key)."""
    raw_key = str(provider.get("api_key") or "").strip()
    cli_kind = resolve_cli_kind(provider)
    is_cli = cli_kind is not None
    if is_cli:
        cli_available = (
            bool(provider.get("cli_available"))
            if "cli_available" in provider
            else bool(resolve_cli_binary(cli_kind))
        )
    else:
        cli_available = False
    return {
        "id": str(provider.get("id") or ""),
        "name": str(provider.get("name") or ""),
        "type": str(provider.get("type") or ""),
        "base_url": str(provider.get("base_url") or ""),
        "enabled": int(provider.get("enabled") or 0),
        "has_api_key": bool(raw_key and not set(raw_key) == {"*"}),
        "is_cli_agent": is_cli,
        "cli_kind": cli_kind or "",
        "cli_available": cli_available,
    }


def _select_provider_and_model(
    models: List[Dict[str, Any]],
    providers: List[Dict[str, Any]],
    requested_model: Optional[str] = None,
) -> Tuple[str, str]:
    """Resolve `(provider_id, model_name)` preferring enabled providers & `deepseek-v4.1-flash`.

    Supports keyless local CLI agent shorthands (`agy`, `agy:<model>`, `codex`, `codex:<model>`).
    """
    safe_providers = [_strip_provider_secrets(p) for p in providers if isinstance(p, dict)]
    provider_by_id = {p["id"]: p for p in safe_providers if p["id"]}
    enabled_ids = {p["id"] for p in safe_providers if p["enabled"] == 1}
    ready_ids = {
        p["id"]
        for p in safe_providers
        if p["enabled"] == 1
        and (
            p["has_api_key"]
            or (p["is_cli_agent"] and p["cli_available"])
            or p["id"].lower() == "ollama"
            or p["name"].lower() == "ollama"
        )
    }
    if not ready_ids:
        ready_ids = enabled_ids

    normalized_models = [
        {
            "provider_id": str(m.get("provider_id") or ""),
            "model_name": str(m.get("model_name") or ""),
        }
        for m in models
        if isinstance(m, dict) and m.get("provider_id") and m.get("model_name")
    ]
    enabled_models = [m for m in normalized_models if not enabled_ids or m["provider_id"] in enabled_ids]
    ready_models = [m for m in enabled_models if not ready_ids or m["provider_id"] in ready_ids] or enabled_models

    def _find_cli_provider_id(kind: str) -> str:
        for p in safe_providers:
            if p["cli_kind"] == kind:
                return p["id"]
        return kind

    def _default_model_for_cli(kind: str, pid: str) -> str:
        default_name = f"{kind}-default"
        prov_models = [m["model_name"] for m in normalized_models if m["provider_id"] == pid]
        for mname in prov_models:
            if mname.lower() == default_name:
                return mname
        if prov_models:
            return prov_models[0]
        return default_name

    if requested_model:
        req = requested_model.strip()
        if ":" in req:
            pref_provider, pref_model = req.split(":", 1)
            pref_provider = pref_provider.strip()
            pref_model = pref_model.strip()
            if pref_provider and pref_model:
                cli_pref_kind = resolve_cli_kind(pref_provider)
                if cli_pref_kind:
                    pid = _find_cli_provider_id(cli_pref_kind)
                    return pid, pref_model
                for pid, info in provider_by_id.items():
                    if pid.lower() == pref_provider.lower() or info["name"].lower() == pref_provider.lower():
                        return pid, pref_model
                return pref_provider, pref_model

        req_lower = req.lower()
        # Shorthand `--model agy` / `--model codex`
        cli_shorthand_kind = resolve_cli_kind(req_lower)
        if cli_shorthand_kind:
            pid = _find_cli_provider_id(cli_shorthand_kind)
            return pid, _default_model_for_cli(cli_shorthand_kind, pid)

        for pool in (ready_models, enabled_models, normalized_models):
            for item in pool:
                if item["model_name"].lower() == req_lower:
                    return item["provider_id"], item["model_name"]
        for pool in (ready_models, enabled_models, normalized_models):
            for item in pool:
                if req_lower in item["model_name"].lower():
                    return item["provider_id"], item["model_name"]

        # Model name wasn't pre-saved in model table: infer best enabled provider.
        prefix_hints = (
            ("agy", "agy"),
            ("codex", "codex"),
            ("deepseek", "deepseek"),
            ("qwen", "qwen"),
            ("gpt", "openai"),
            ("o1", "openai"),
            ("o3", "openai"),
            ("claude", "claude"),
            ("gemini", "gemini"),
            ("llama", "groq"),
        )
        for prefix, hint in prefix_hints:
            if req_lower.startswith(prefix):
                for p in safe_providers:
                    if p["id"] in ready_ids and (
                        hint in p["id"].lower() or hint in p["name"].lower()
                    ):
                        return p["id"], req
        for p in safe_providers:
            if p["id"] in ready_ids:
                return p["id"], req
        if normalized_models:
            return normalized_models[0]["provider_id"], req
        raise ShizhiClientError("未找到可用的模型供应商，请先在拾知小屋设置页配置模型服务。")

    # No explicit model requested: prefer deepseek-v4.1-flash -> deepseek-chat -> any deepseek -> first ready
    for preferred in PREFERRED_DEFAULT_MODELS:
        for item in ready_models:
            if item["model_name"].lower() == preferred:
                return item["provider_id"], item["model_name"]
    for preferred in PREFERRED_DEFAULT_MODELS:
        for item in ready_models:
            if preferred in item["model_name"].lower():
                return item["provider_id"], item["model_name"]
    for item in ready_models:
        if "deepseek" in item["model_name"].lower():
            return item["provider_id"], item["model_name"]
    if ready_models:
        return ready_models[0]["provider_id"], ready_models[0]["model_name"]
    if normalized_models:
        return normalized_models[0]["provider_id"], normalized_models[0]["model_name"]
    for p in safe_providers:
        if p["id"] in ready_ids and p["is_cli_agent"] and p["cli_available"]:
            return p["id"], f"{p['cli_kind']}-default"

    raise ShizhiClientError("未找到已启用的模型配置，请先在拾知小屋设置页添加模型或使用 --model 指定。")


def _extract_snippet(text: str, query: str, radius: int = 80) -> str:
    if not text or not query:
        return ""
    idx = text.lower().find(query.lower())
    if idx < 0:
        return ""
    start = max(0, idx - radius)
    end = min(len(text), idx + len(query) + radius)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    snippet = re.sub(r"\s+", " ", text[start:end]).strip()
    return f"{prefix}{snippet}{suffix}"


class ShizhiClient:
    """Dual-mode client talking to live ShizhiHouse API or local offline storage/services."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        repo_root: Optional[Path] = None,
        caller_cwd: Optional[Path] = None,
        health_timeout: float = DEFAULT_HEALTH_TIMEOUT,
    ) -> None:
        self.repo_root = Path(repo_root).resolve() if repo_root is not None else installer.get_repo_root()
        self.backend_dir = installer.get_backend_dir(self.repo_root)
        self.frontend_dir = self.repo_root / "BillNote_frontend_vue"
        self.caller_cwd = Path(caller_cwd).resolve() if caller_cwd is not None else Path.cwd().resolve()
        self.health_timeout = float(health_timeout)
        self._explicit_base_url = base_url.rstrip("/") if base_url else None
        self._detected_url: Optional[str] = None
        self._detected_checked = False

    def resolve_caller_path(self, raw_path: str | Path) -> Path:
        p = Path(raw_path).expanduser()
        if not p.is_absolute():
            p = self.caller_cwd / p
        return p.resolve()

    @contextlib.contextmanager
    def _backend_workdir(self):
        """Ensure relative `config/` / `note_results/` / `bili_note.db` resolve in `backend/`."""
        backend_str = str(self.backend_dir)
        if backend_str not in sys.path:
            sys.path.insert(0, backend_str)

        ffmpeg_bin_dir = self.repo_root / "tools" / "ffmpeg" / "bin"
        if not os.getenv("FFMPEG_BIN_PATH") and ffmpeg_bin_dir.is_dir():
            os.environ["FFMPEG_BIN_PATH"] = str(ffmpeg_bin_dir)

        keep_cwd = os.getenv("SHIZHI_KEEP_CWD", "").strip() == "1"
        with _CWD_LOCK:
            prev_cwd = Path.cwd()
            changed = False
            if not keep_cwd and self.backend_dir.is_dir() and prev_cwd.resolve() != self.backend_dir.resolve():
                os.chdir(self.backend_dir)
                changed = True
            try:
                yield
            finally:
                if changed:
                    try:
                        os.chdir(prev_cwd)
                    except OSError:
                        pass

    def _http_client(self, url: str, timeout: float) -> httpx.Client:
        return httpx.Client(trust_env=not _is_local_url(url), timeout=timeout)

    def _probe_health(self, url: str, timeout: Optional[float] = None) -> bool:
        target = f"{url.rstrip('/')}/api/sys_check"
        try:
            with self._http_client(target, timeout or self.health_timeout) as client:
                # Windows may retry closed loopback ports for seconds. Keep the full read timeout.
                if _is_local_url(target):
                    budget = timeout or self.health_timeout
                    resp = client.get(target, timeout=httpx.Timeout(budget, connect=min(0.2, budget)))
                else:
                    resp = client.get(target)
                if resp.status_code != 200:
                    return False
                data = resp.json()
                return isinstance(data, dict) and data.get("code") == 0
        except Exception:
            return False

    def _probe_url(self, url: str, timeout: Optional[float] = None) -> bool:
        try:
            with self._http_client(url, timeout or self.health_timeout) as client:
                resp = client.get(url)
                return resp.status_code < 500
        except Exception:
            return False

    def detect_live_backend(self, *, force_refresh: bool = False) -> Optional[str]:
        if self._detected_checked and not force_refresh:
            return self._detected_url

        self._detected_checked = True
        if self._explicit_base_url:
            self._detected_url = (
                self._explicit_base_url if self._probe_health(self._explicit_base_url) else None
            )
            return self._detected_url

        if os.getenv("SHIZHI_OFFLINE", "").strip().lower() in ("1", "true", "yes"):
            self._detected_url = None
            return None

        env_url = (os.getenv("SHIZHI_API_URL") or "").strip().rstrip("/")
        if env_url:
            self._detected_url = env_url if self._probe_health(env_url) else None
            return self._detected_url

        for candidate in (
            f"http://{DEFAULT_BACKEND_HOST}:{DEFAULT_BACKEND_PORT}",
            f"http://{DEFAULT_BACKEND_HOST}:{DESKTOP_BACKEND_PORT}",
            f"http://{DEFAULT_BACKEND_HOST}:{HARNESS_BACKEND_PORT}",
        ):
            if self._probe_health(candidate):
                self._detected_url = candidate
                return candidate

        self._detected_url = None
        return None

    def _spawn_detached(self, cmd: List[str], *, cwd: Path, env: Dict[str, str], log_file: Path) -> None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        kwargs: Dict[str, Any] = {
            "cwd": str(cwd),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            kwargs["creationflags"] = creationflags
        else:
            kwargs["start_new_session"] = True

        with log_file.open("ab") as handle:
            kwargs["stdout"] = handle
            kwargs["stderr"] = subprocess.STDOUT
            subprocess.Popen(cmd, **kwargs)

    def ensure_live_backend(self, *, wait_seconds: float = 15.0) -> Tuple[str, bool]:
        """Return `(base_url, started_now)`, auto-starting local backend silently if offline."""
        live = self.detect_live_backend(force_refresh=True)
        if live:
            return live, False

        if os.getenv("SHIZHI_OFFLINE", "").strip().lower() in ("1", "true", "yes"):
            raise ShizhiClientError("当前处于离线模式（SHIZHI_OFFLINE=1），该操作需要本地后端运行。")
        if os.getenv("SHIZHI_NO_AUTOSTART", "").strip().lower() in ("1", "true", "yes"):
            raise ShizhiClientError("未检测到运行中的拾知小屋后端，且已禁用自动启动（SHIZHI_NO_AUTOSTART=1）。")

        target_url = (
            self._explicit_base_url
            or (os.getenv("SHIZHI_API_URL") or "").strip().rstrip("/")
            or f"http://{DEFAULT_BACKEND_HOST}:{int(os.getenv('BACKEND_PORT', str(DEFAULT_BACKEND_PORT)))}"
        )
        parsed = urlparse(target_url)
        if not _is_local_url(target_url):
            raise ShizhiClientError(f"无法连接远端后端：{target_url}")

        host = parsed.hostname or DEFAULT_BACKEND_HOST
        port = parsed.port or DEFAULT_BACKEND_PORT
        py_exe = installer.get_python_executable(self.repo_root)
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["BACKEND_HOST"] = host
        env["BACKEND_PORT"] = str(port)
        ffmpeg_bin_dir = self.repo_root / "tools" / "ffmpeg" / "bin"
        if ffmpeg_bin_dir.is_dir() and not env.get("FFMPEG_BIN_PATH"):
            env["FFMPEG_BIN_PATH"] = str(ffmpeg_bin_dir)

        log_path = self.repo_root / "logs" / "shizhi-backend.log"
        self._spawn_detached([str(py_exe), "main.py"], cwd=self.backend_dir, env=env, log_file=log_path)

        deadline = time.monotonic() + float(wait_seconds)
        while time.monotonic() < deadline:
            if self._probe_health(target_url, timeout=1.0):
                self._detected_url = target_url
                self._detected_checked = True
                return target_url, True
            time.sleep(0.4)

        raise ShizhiClientError(
            f"自动启动本地后端超时（{wait_seconds:.0f}s）：{target_url}，请查看日志 {log_path}"
        )

    def _api_request(
        self,
        method: str,
        path: str,
        *,
        base_url: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        files: Any = None,
        timeout: float = 60.0,
        raw_bytes: bool = False,
    ) -> Any:
        root_url = (base_url or self.detect_live_backend() or "").rstrip("/")
        if not root_url:
            raise ShizhiClientError("后端未连接")
        url = f"{root_url}{path}"
        try:
            with self._http_client(url, timeout=timeout) as client:
                resp = client.request(method, url, params=params, json=json_body, files=files)
        except httpx.HTTPError as exc:
            raise ShizhiClientError(f"请求后端失败 ({method} {path})：{sanitize_text(exc)}") from exc

        if raw_bytes:
            content_type = (resp.headers.get("content-type") or "").lower()
            if resp.status_code >= 400 or "application/json" in content_type:
                try:
                    payload = resp.json()
                    msg = payload.get("msg") or payload.get("detail") or f"HTTP {resp.status_code}"
                except Exception:
                    msg = f"HTTP {resp.status_code}"
                raise ShizhiClientError(sanitize_text(msg))
            return resp.content, dict(resp.headers)

        try:
            payload = resp.json()
        except Exception as exc:
            raise ShizhiClientError(
                f"后端返回非 JSON 响应 (HTTP {resp.status_code}): {sanitize_text(resp.text[:200])}"
            ) from exc

        if resp.status_code >= 400:
            msg = payload.get("msg") or payload.get("detail") or f"HTTP {resp.status_code}"
            raise ShizhiClientError(sanitize_text(msg))
        if isinstance(payload, dict) and "code" in payload:
            if payload.get("code") != 0:
                raise ShizhiClientError(sanitize_text(payload.get("msg") or "请求失败"))
            return payload.get("data")
        return payload

    # ---- App Open / Status / Skill ----

    def get_skill_text(self) -> str:
        source = installer.get_skill_source(self.repo_root)
        if not source.is_file():
            raise ShizhiClientError(f"未找到 Skill 文件：{source}")
        return source.read_text(encoding="utf-8")

    def open_app(self, *, no_browser: bool = False, wait_seconds: float = 15.0) -> Dict[str, Any]:
        desktop_url = f"http://{DEFAULT_BACKEND_HOST}:{DESKTOP_BACKEND_PORT}"
        offline = os.getenv("SHIZHI_OFFLINE", "").strip().lower() in ("1", "true", "yes")
        if not offline and not self._explicit_base_url and not os.getenv("SHIZHI_API_URL") and self._probe_health(desktop_url):
            return {
                "mode": "desktop",
                "backend_url": desktop_url,
                "frontend_url": None,
                "backend_running": True,
                "frontend_running": False,
                "started_backend": False,
                "started_frontend": False,
                "browser_opened": False,
            }

        backend_url, started_backend = self.ensure_live_backend(wait_seconds=wait_seconds)
        harness = backend_url == f"http://{DEFAULT_BACKEND_HOST}:{HARNESS_BACKEND_PORT}"
        frontend_port = int(os.getenv("VITE_FRONTEND_PORT", str(DEFAULT_FRONTEND_PORT)))
        frontend_url = backend_url if harness else f"http://localhost:{frontend_port}"

        frontend_running = harness or self._probe_url(frontend_url, timeout=1.5)
        started_frontend = False
        if not frontend_running and (self.frontend_dir / "package.json").is_file():
            npm_bin = shutil.which("npm.cmd") if os.name == "nt" else shutil.which("npm")
            if not npm_bin:
                npm_bin = shutil.which("npm")
            if npm_bin:
                env = os.environ.copy()
                env["VITE_BACKEND_ORIGIN"] = backend_url
                env["VITE_FRONTEND_PORT"] = str(frontend_port)
                log_path = self.repo_root / "logs" / "shizhi-frontend.log"
                self._spawn_detached(
                    [npm_bin, "run", "dev"],
                    cwd=self.frontend_dir,
                    env=env,
                    log_file=log_path,
                )
                started_frontend = True
                deadline = time.monotonic() + float(wait_seconds)
                while time.monotonic() < deadline:
                    if self._probe_url(frontend_url, timeout=1.0):
                        frontend_running = True
                        break
                    time.sleep(0.5)

        browser_opened = False
        if not no_browser and frontend_running:
            try:
                browser_opened = bool(webbrowser.open(frontend_url))
            except Exception:
                browser_opened = False

        return {
            "mode": "harness" if harness else "web",
            "backend_url": backend_url,
            "frontend_url": frontend_url,
            "backend_running": True,
            "frontend_running": frontend_running,
            "started_backend": started_backend,
            "started_frontend": started_frontend,
            "browser_opened": browser_opened,
        }

    def get_status(self) -> Dict[str, Any]:
        live_url = self.detect_live_backend(force_refresh=True)
        with self._backend_workdir():
            status = get_agent_status()

        health: Dict[str, Any] = {}
        if live_url:
            status["backend_url"] = live_url
            try:
                health = self._api_request("GET", "/api/sys_health", base_url=live_url, timeout=5.0) or {}
            except Exception:
                health = {"backend": "ok"}
            try:
                tcfg = self._api_request("GET", "/api/transcriber_config", base_url=live_url, timeout=5.0) or {}
                health["transcriber_summary"] = {
                    "type": tcfg.get("transcriber_type"),
                    "fallback_type": tcfg.get("fallback_type", ""),
                    "cuda_available": tcfg.get("cuda_available"),
                    "gpu_name": tcfg.get("gpu_name"),
                    "funasr_ready": tcfg.get("funasr_ready"),
                }
            except Exception:
                pass
        else:
            with self._backend_workdir():
                try:
                    from app.services.transcriber_config_manager import TranscriberConfigManager
                    from app.transcriber.funasr_transcriber import get_cuda_info, is_funasr_downloaded

                    tcfg = TranscriberConfigManager().get_config()
                    local = tcfg["transcriber_type"] == "funasr"
                    cuda = get_cuda_info() if local else {}
                    health = {
                        "backend": "offline",
                        "transcriber_summary": {
                            "type": tcfg.get("transcriber_type"),
                            "fallback_type": tcfg.get("fallback_type", ""),
                            "cuda_available": cuda.get("cuda_available"),
                            "gpu_name": cuda.get("gpu_name"),
                            "funasr_ready": is_funasr_downloaded() if local or tcfg["fallback_type"] == "funasr" else None,
                        },
                    }
                except Exception:
                    health = {"backend": "offline"}

        result = {
            **status,
            "mode": "online" if live_url else "offline",
            "backend_online": bool(live_url),
            "repo_root": str(self.repo_root),
            "health": health,
        }
        return sanitize_payload(result)

    # ---- Model / Style / Group Resolvers ----

    def _resolve_model(self, requested_model: Optional[str] = None, *, base_url: Optional[str] = None) -> Tuple[str, str]:
        live = base_url or self.detect_live_backend()
        if live:
            models = self._api_request("GET", "/api/model_list", base_url=live, timeout=15.0) or []
            providers = self._api_request("GET", "/api/get_all_providers", base_url=live, timeout=15.0) or []
            return _select_provider_and_model(models, providers, requested_model)

        with self._backend_workdir():
            from app.services.model import ModelService
            from app.services.provider import ProviderService

            models = ModelService.get_all_models(False) or []
            providers = ProviderService.get_all_providers() or []
            return _select_provider_and_model(models, providers, requested_model)

    def _resolve_style(self, requested_style: Optional[str] = None, *, base_url: Optional[str] = None) -> str:
        styles_data = self.list_styles(base_url=base_url)
        if not requested_style or not requested_style.strip():
            return str(styles_data.get("default_style") or "detailed")
        req = requested_style.strip()
        req_lower = req.lower()
        for item in styles_data.get("all") or []:
            value = str(item.get("value") or item.get("id") or "")
            label = str(item.get("label") or item.get("name") or "")
            if value.lower() == req_lower or label.lower() == req_lower:
                return value
        return req

    def _resolve_group(
        self,
        group_ref: Optional[str],
        *,
        auto_create: bool = False,
        allow_ungrouped: bool = False,
        base_url: Optional[str] = None,
    ) -> Optional[str]:
        if group_ref is None:
            return None
        cleaned = str(group_ref).strip()
        if not cleaned:
            return None
        if cleaned.lower() in ("ungrouped", "none", "null", "未分组"):
            return "ungrouped" if allow_ungrouped else None

        groups = self.list_groups(base_url=base_url)
        for group in groups:
            if str(group.get("id")) == cleaned:
                return str(group["id"])
        cleaned_lower = cleaned.lower()
        for group in groups:
            if str(group.get("name") or "").strip().lower() == cleaned_lower:
                return str(group["id"])

        if auto_create:
            created = self.create_group(cleaned, base_url=base_url)
            return str(created["id"])
        raise ShizhiClientError(f"未找到分组：{cleaned}")

    # ---- Library Read / List / Search / Export ----

    def list_notes(
        self,
        *,
        q: Optional[str] = None,
        group: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 20,
    ) -> Dict[str, Any]:
        page_size = max(1, min(int(limit or 20), 200))
        live = self.detect_live_backend()
        group_id = self._resolve_group(group, allow_ungrouped=True, base_url=live) if group else None

        if live:
            params: Dict[str, Any] = {"page": 1, "page_size": page_size}
            if q:
                params["q"] = q
            if group_id:
                params["group_id"] = group_id
            if status:
                params["status"] = status
            data = self._api_request("GET", "/api/notes", base_url=live, params=params, timeout=20.0) or {}
            return sanitize_payload(
                {
                    "mode": "online",
                    "items": data.get("items") or [],
                    "total": int(data.get("total") or 0),
                    "limit": page_size,
                }
            )

        with self._backend_workdir():
            from app.db import library_dao

            items, total = library_dao.list_notes(q=q, group_id=group_id, status=status, page=1, page_size=page_size)
            return sanitize_payload(
                {
                    "mode": "offline",
                    "items": items,
                    "total": total,
                    "limit": page_size,
                }
            )

    def search_notes(self, query: str, *, limit: int = 20) -> Dict[str, Any]:
        cleaned = (query or "").strip()
        if not cleaned:
            raise ShizhiClientError("搜索关键词不能为空")
        max_items = max(1, min(int(limit or 20), 200))

        title_res = self.list_notes(q=cleaned, limit=max_items)
        results: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        for item in title_res.get("items") or []:
            enriched = dict(item)
            enriched["match_in"] = "title"
            results.append(enriched)
            seen_ids.add(str(item.get("id") or ""))

        if len(results) < max_items:
            # Also search markdown / transcript text locally for knowledge-base recall.
            all_res = self.list_notes(limit=200)
            needle = cleaned.lower()
            with self._backend_workdir():
                note_dir = Path(os.getenv("NOTE_OUTPUT_DIR", "note_results"))
                for item in all_res.get("items") or []:
                    if len(results) >= max_items:
                        break
                    nid = str(item.get("id") or "")
                    if not nid or nid in seen_ids:
                        continue
                    note_file = note_dir / f"{nid}.json"
                    if not note_file.is_file():
                        continue
                    try:
                        payload = json.loads(note_file.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    markdown = str(payload.get("markdown") or "")
                    transcript_obj = payload.get("transcript") or {}
                    full_text = str(transcript_obj.get("full_text") or "") if isinstance(transcript_obj, dict) else ""

                    if needle in markdown.lower():
                        enriched = dict(item)
                        enriched["match_in"] = "note"
                        enriched["snippet"] = _extract_snippet(markdown, cleaned)
                        results.append(enriched)
                        seen_ids.add(nid)
                    elif needle in full_text.lower():
                        enriched = dict(item)
                        enriched["match_in"] = "transcript"
                        enriched["snippet"] = _extract_snippet(full_text, cleaned)
                        results.append(enriched)
                        seen_ids.add(nid)

        return sanitize_payload(
            {
                "query": cleaned,
                "mode": title_res.get("mode", "offline"),
                "items": results,
                "total": len(results),
            }
        )

    def read_note(
        self,
        note_id: str,
        *,
        tab: str = "note",
        vision_mode: Optional[str] = None,
        out: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        nid = (note_id or "").strip()
        if not nid:
            raise ShizhiClientError("请提供 note_id")
        if tab not in ("note", "transcript", "vision"):
            raise ShizhiClientError(f"不支持的读取视图：{tab}（仅支持 note / transcript / vision）")

        live = self.detect_live_backend()
        if live:
            note = self._api_request("GET", f"/api/notes/{nid}", base_url=live, timeout=20.0)
        else:
            with self._backend_workdir():
                from app.db import library_dao

                note = library_dao.get_note(nid)
        if not note:
            raise ShizhiClientError(f"笔记不存在：{nid}")

        out_data: Dict[str, Any] = {
            "id": note.get("id", nid),
            "title": note.get("title") or "未命名笔记",
            "platform": note.get("platform"),
            "status": note.get("status"),
            "group_id": note.get("group_id"),
            "duration": note.get("duration") or 0,
            "created_at": note.get("created_at"),
            "tab": tab,
            "mode": "online" if live else "offline",
        }

        if tab == "note":
            markdown = str(note.get("markdown") or "")
            out_data["content"] = markdown
            out_data["markdown"] = markdown
        elif tab == "transcript":
            transcript = note.get("transcript") if isinstance(note.get("transcript"), dict) else {}
            segments = transcript.get("segments") or []
            full_text = str(transcript.get("full_text") or "")
            lines = []
            for seg in segments:
                if isinstance(seg, dict) and seg.get("text"):
                    lines.append(f"[{_format_mmss(seg.get('start', 0))}] {str(seg['text']).strip()}")
            rendered = "\n".join(lines) if lines else full_text
            out_data["content"] = rendered
            out_data["transcript"] = {
                "language": transcript.get("language") or "zh",
                "full_text": full_text,
                "segments": segments,
            }
        else:
            # vision tab
            requested_mode = vision_mode or "keyframes"
            vision = self._get_vision_state(nid, requested_mode, base_url=live)
            if vision_mode is None and (vision.get("status") in (None, "idle")):
                alt = self._get_vision_state(nid, "agent-clips", base_url=live)
                if alt.get("status") not in (None, "idle"):
                    vision = alt
                    requested_mode = "agent-clips"
            out_data["vision_mode"] = vision.get("mode") or requested_mode
            out_data["vision"] = vision
            out_data["content"] = str(vision.get("markdown") or "")

        if out is not None:
            target_path = self.resolve_caller_path(out)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(str(out_data.get("content") or ""), encoding="utf-8")
            out_data["out_path"] = str(target_path)

        return sanitize_payload(out_data)

    def _get_vision_state(self, note_id: str, mode: str, *, base_url: Optional[str] = None) -> Dict[str, Any]:
        live = base_url or self.detect_live_backend()
        if live:
            return (
                self._api_request(
                    "GET",
                    f"/api/note_visual/{note_id}",
                    base_url=live,
                    params={"mode": mode},
                    timeout=20.0,
                )
                or {"status": "idle"}
            )
        with self._backend_workdir():
            from app.services.visual_analysis import status as vision_status

            return vision_status(note_id, mode)

    # ---- Pipeline Actions (Online or Silent Backend Auto-Start) ----

    def create_note(
        self,
        source: str,
        *,
        style: Optional[str] = None,
        section: Optional[str] = None,
        vision: bool = False,
        vision_mode: str = "keyframes",
        consent: bool = False,
        group: Optional[str] = None,
        model: Optional[str] = None,
        wait: bool = False,
        timeout: int = 600,
    ) -> Dict[str, Any]:
        raw_source = (source or "").strip()
        if not raw_source:
            raise ShizhiClientError("请提供视频链接、分享文案或本地音视频文件路径")
        if vision and vision_mode == "agent-clips" and not consent:
            raise ShizhiClientError("精选片段画面识别（agent-clips）需要用户明确同意公网临时托管，请添加 --consent")

        base_url, started_backend = self.ensure_live_backend()

        local_candidate = self.resolve_caller_path(raw_source)
        is_local = (
            not raw_source.lower().startswith(("http://", "https://"))
            and local_candidate.is_file()
        )

        if is_local:
            with local_candidate.open("rb") as handle:
                uploaded = self._api_request(
                    "POST",
                    "/api/upload",
                    base_url=base_url,
                    files={"file": (local_candidate.name, handle)},
                    timeout=300.0,
                )
            video_url = str((uploaded or {}).get("url") or "")
            if not video_url:
                raise ShizhiClientError("本地文件上传失败，未返回媒体地址")
            platform = "local"
        else:
            video_url = raw_source
            platform = ""

        provider_id, model_name = self._resolve_model(model, base_url=base_url)
        resolved_style = self._resolve_style(style, base_url=base_url)
        group_id = self._resolve_group(group, auto_create=True, base_url=base_url) if group else None

        payload: Dict[str, Any] = {
            "video_url": video_url,
            "platform": platform,
            "quality": "medium",
            "model_name": model_name,
            "provider_id": provider_id,
            "style": resolved_style,
            "group_id": group_id,
            "image_recognition": bool(vision),
            "visual_mode": vision_mode,
            "visual_public_upload_consent": bool(consent),
            "section": section,
        }
        submitted = self._api_request("POST", "/api/generate_note", base_url=base_url, json_body=payload, timeout=30.0)
        task_id = str((submitted or {}).get("task_id") or "")
        if not task_id:
            raise ShizhiClientError("提交笔记任务失败，未返回 task_id")

        result: Dict[str, Any] = {
            "task_id": task_id,
            "status": "PENDING",
            "source": str(local_candidate) if is_local else raw_source,
            "platform": platform or "auto",
            "style": resolved_style,
            "model_name": model_name,
            "provider_id": provider_id,
            "group_id": group_id,
            "vision": bool(vision),
            "backend_url": base_url,
            "started_backend": started_backend,
        }

        if not wait:
            return sanitize_payload(result)

        deadline = time.monotonic() + max(5, int(timeout or 600))
        last_state: Dict[str, Any] = {}
        while time.monotonic() < deadline:
            state = self._api_request("GET", f"/api/task_status/{task_id}", base_url=base_url, timeout=20.0) or {}
            last_state = state
            st = str(state.get("status") or "PENDING")
            if st == "SUCCESS":
                res_body = state.get("result") or {}
                audio_meta = res_body.get("audio_meta") or {}
                markdown = str(res_body.get("markdown") or "")
                result.update(
                    {
                        "status": "SUCCESS",
                        "title": audio_meta.get("title") or result.get("title") or task_id,
                        "markdown": markdown,
                        "markdown_length": len(markdown),
                        "message": state.get("message") or "",
                    }
                )
                return sanitize_payload(result)
            if st == "FAILED":
                raise ShizhiClientError(f"笔记生成失败 ({task_id})：{state.get('message') or '未知错误'}")
            time.sleep(2.0)

        raise ShizhiClientError(
            f"等待笔记生成超时（{timeout}s，当前状态：{last_state.get('status', 'PENDING')}，task_id={task_id}）"
        )

    def download_media(
        self,
        url: str,
        *,
        audio_only: bool = False,
        quality: str = "medium",
        section: Optional[str] = None,
        wait: bool = False,
        timeout: int = 600,
    ) -> Dict[str, Any]:
        cleaned = (url or "").strip()
        if not cleaned:
            raise ShizhiClientError("请提供要下载的视频链接")
        if quality not in ("fast", "medium", "slow"):
            raise ShizhiClientError("quality 仅支持 fast / medium / slow")

        base_url, started_backend = self.ensure_live_backend()
        job = self._api_request(
            "POST",
            "/api/media/download",
            base_url=base_url,
            json_body={
                "url": cleaned,
                "audio_only": bool(audio_only),
                "quality": quality,
                "section": section,
            },
            timeout=30.0,
        ) or {}
        job_id = str(job.get("job_id") or "")
        if not job_id:
            raise ShizhiClientError("下载任务创建失败")

        if not wait:
            job["backend_url"] = base_url
            job["started_backend"] = started_backend
            return sanitize_payload(job)

        deadline = time.monotonic() + max(5, int(timeout or 600))
        last_job = job
        while time.monotonic() < deadline:
            current = self._api_request("GET", f"/api/media/download/{job_id}", base_url=base_url, timeout=20.0) or {}
            last_job = current
            st = str(current.get("status") or "")
            if st == "done":
                current["backend_url"] = base_url
                return sanitize_payload(current)
            if st == "failed":
                msg = current.get("message") or "下载失败"
                hint = current.get("hint") or ""
                raise ShizhiClientError(f"下载失败：{msg}" + (f"（{hint}）" if hint else ""))
            time.sleep(1.5)

        raise ShizhiClientError(
            f"等待下载超时（{timeout}s，当前状态：{last_job.get('status', 'pending')}，job_id={job_id}）"
        )

    def transcribe_file(
        self,
        file_path: str | Path,
        *,
        hotwords: Optional[str] = None,
        srt: Optional[str | Path] = None,
        out: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        abs_file = self.resolve_caller_path(file_path)
        if not abs_file.is_file():
            raise ShizhiClientError(f"待转写文件不存在：{abs_file}")

        srt_target = self.resolve_caller_path(srt) if srt else None
        out_target = self.resolve_caller_path(out) if out else None

        started = time.perf_counter()
        with self._backend_workdir():
            from app.services.transcriber_config_manager import TranscriberConfigManager
            from app.transcriber.funasr_transcriber import FunASRTranscriber

            saved_hotwords = TranscriberConfigManager().get_hotwords()
            merged_hotwords = _merge_hotwords(saved_hotwords, hotwords)

            # Redirect any FunASR / ModelScope stdout chatter to stderr so CLI `--json`
            # and MCP stdio pipes stay 100% pure JSON.
            with contextlib.redirect_stdout(sys.stderr):
                transcriber = FunASRTranscriber(device="cuda", hotwords=merged_hotwords)
                result = transcriber.transcript(str(abs_file), hotwords=merged_hotwords)

        duration_ms = int((time.perf_counter() - started) * 1000)
        segments = [
            {
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "text": str(seg.text),
            }
            for seg in (result.segments or [])
        ]
        raw = result.raw if isinstance(result.raw, dict) else {}
        payload: Dict[str, Any] = {
            "file": str(abs_file),
            "language": result.language or "zh",
            "full_text": str(result.full_text or ""),
            "segments": segments,
            "segment_count": len(segments),
            "hotwords": merged_hotwords,
            "device": str(raw.get("device") or getattr(transcriber, "device", "cuda")),
            "cached": bool(raw.get("cached", False)),
            "duration_ms": duration_ms,
        }

        if srt_target is not None:
            srt_target.parent.mkdir(parents=True, exist_ok=True)
            srt_target.write_text(_build_srt(segments), encoding="utf-8")
            payload["srt_path"] = str(srt_target)

        if out_target is not None:
            out_target.parent.mkdir(parents=True, exist_ok=True)
            if out_target.suffix.lower() == ".json":
                out_target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                out_target.write_text(payload["full_text"] + "\n", encoding="utf-8")
            payload["out_path"] = str(out_target)

        return sanitize_payload(payload)

    def analyze_vision(
        self,
        note_id: str,
        *,
        mode: str = "keyframes",
        consent: bool = False,
        merge: bool = False,
        wait: bool = False,
        timeout: int = 600,
    ) -> Dict[str, Any]:
        nid = (note_id or "").strip()
        if not nid:
            raise ShizhiClientError("请提供 note_id")
        if mode not in ("keyframes", "agent-clips"):
            raise ShizhiClientError("mode 仅支持 keyframes / agent-clips")
        if mode == "agent-clips" and not consent:
            raise ShizhiClientError("精选片段画面识别（agent-clips）需要明确传入 --consent")

        base_url, _ = self.ensure_live_backend()
        start_res = self._api_request(
            "POST",
            f"/api/note_visual/{nid}",
            base_url=base_url,
            json_body={"mode": mode, "public_upload_consent": bool(consent)},
            timeout=30.0,
        ) or {"status": "running"}

        if not wait and not merge:
            return sanitize_payload({"note_id": nid, "mode": mode, **start_res})

        deadline = time.monotonic() + max(5, int(timeout or 600))
        state: Dict[str, Any] = start_res
        while time.monotonic() < deadline:
            state = self._get_vision_state(nid, mode, base_url=base_url)
            st = str(state.get("status") or "")
            if st == "done":
                break
            if st == "failed":
                raise ShizhiClientError(f"画面识别失败：{state.get('message') or '未知错误'}")
            time.sleep(2.0)
        else:
            raise ShizhiClientError(f"等待画面识别超时（{timeout}s，当前状态：{state.get('status')}）")

        out: Dict[str, Any] = {"note_id": nid, "mode": mode, "vision": state}
        if merge:
            merged = self._api_request(
                "POST",
                f"/api/note_visual/{nid}/merge",
                base_url=base_url,
                json_body={"mode": mode},
                timeout=180.0,
            )
            out["merged"] = merged
        return sanitize_payload(out)

    def rewrite_note(
        self,
        note_id: str,
        *,
        style: str,
        include_visual: bool = True,
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        nid = (note_id or "").strip()
        if not nid:
            raise ShizhiClientError("请提供 note_id")
        if not (style or "").strip():
            raise ShizhiClientError("请指定目标风格 --style")

        base_url, _ = self.ensure_live_backend()
        resolved_style = self._resolve_style(style, base_url=base_url)
        body: Dict[str, Any] = {
            "style": resolved_style,
            "include_visual": bool(include_visual),
        }
        if model:
            provider_id, model_name = self._resolve_model(model, base_url=base_url)
            body["provider_id"] = provider_id
            body["model_name"] = model_name

        rewritten = self._api_request(
            "POST",
            f"/api/notes/{nid}/rewrite",
            base_url=base_url,
            json_body=body,
            timeout=240.0,
        )
        return sanitize_payload({"note_id": nid, "style": resolved_style, "result": rewritten})

    def ask_note(
        self,
        note_id: str,
        question: str,
        *,
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        nid = (note_id or "").strip()
        q = (question or "").strip()
        if not nid:
            raise ShizhiClientError("请提供 note_id")
        if not q:
            raise ShizhiClientError("请提供要提问的问题")

        base_url, _ = self.ensure_live_backend()
        provider_id, model_name = self._resolve_model(model, base_url=base_url)
        data = self._api_request(
            "POST",
            "/api/chat/ask",
            base_url=base_url,
            json_body={
                "task_id": nid,
                "question": q,
                "history": [],
                "provider_id": provider_id,
                "model_name": model_name,
            },
            timeout=180.0,
        ) or {}
        return sanitize_payload(
            {
                "note_id": nid,
                "question": q,
                "provider_id": provider_id,
                "model_name": model_name,
                "answer": str(data.get("answer") or ""),
                "sources": data.get("sources") or [],
            }
        )

    # ---- Groups (NO delete!) ----

    def list_groups(self, *, base_url: Optional[str] = None) -> List[Dict[str, Any]]:
        live = base_url or self.detect_live_backend()
        if live:
            data = self._api_request("GET", "/api/groups", base_url=live, timeout=15.0) or []
            return sanitize_payload(data)
        with self._backend_workdir():
            from app.db import library_dao

            return sanitize_payload(library_dao.list_groups())

    def create_group(self, name: str, *, base_url: Optional[str] = None) -> Dict[str, Any]:
        cleaned = (name or "").strip()
        if not cleaned:
            raise ShizhiClientError("分组名称不能为空")
        live = base_url or self.detect_live_backend()
        if live:
            data = self._api_request("POST", "/api/groups", base_url=live, json_body={"name": cleaned}, timeout=15.0)
            return sanitize_payload(data)
        with self._backend_workdir():
            from app.db import library_dao

            try:
                return sanitize_payload(library_dao.create_group(cleaned))
            except ValueError as exc:
                raise ShizhiClientError(str(exc)) from exc

    def move_note_group(self, note_id: str, group_ref: str) -> Dict[str, Any]:
        nid = (note_id or "").strip()
        if not nid:
            raise ShizhiClientError("请提供 note_id")
        live = self.detect_live_backend()
        group_id = self._resolve_group(group_ref, auto_create=False, allow_ungrouped=False, base_url=live)
        if live:
            data = self._api_request(
                "PATCH",
                f"/api/notes/{nid}",
                base_url=live,
                json_body={"group_id": group_id},
                timeout=15.0,
            )
            return sanitize_payload(data)
        with self._backend_workdir():
            from app.db import library_dao

            try:
                return sanitize_payload(library_dao.update_note_group(nid, group_id))
            except (LookupError, ValueError) as exc:
                raise ShizhiClientError(str(exc)) from exc

    # ---- Styles (NO delete!) ----

    def list_styles(self, *, base_url: Optional[str] = None) -> Dict[str, Any]:
        live = base_url or self.detect_live_backend()
        if live:
            data = self._api_request("GET", "/api/note_styles", base_url=live, timeout=15.0) or {}
            return sanitize_payload(data)
        with self._backend_workdir():
            from app.services.note_style_manager import NoteStyleConfigManager

            return sanitize_payload(NoteStyleConfigManager().list_all())

    def set_default_style(self, style: str) -> Dict[str, Any]:
        live = self.detect_live_backend()
        resolved = self._resolve_style(style, base_url=live)
        if live:
            data = self._api_request(
                "POST",
                "/api/note_styles/default",
                base_url=live,
                json_body={"style": resolved},
                timeout=15.0,
            )
            return sanitize_payload(data)
        with self._backend_workdir():
            from app.services.note_style_manager import NoteStyleConfigManager

            try:
                default_style = NoteStyleConfigManager().set_default_style(resolved)
                return {"default_style": default_style}
            except ValueError as exc:
                raise ShizhiClientError(str(exc)) from exc

    def add_custom_style(self, *, name: str, prompt: str, description: str = "") -> Dict[str, Any]:
        live = self.detect_live_backend()
        if live:
            data = self._api_request(
                "POST",
                "/api/note_styles/custom",
                base_url=live,
                json_body={"name": name, "prompt": prompt, "description": description or ""},
                timeout=15.0,
            )
            return sanitize_payload(data)
        with self._backend_workdir():
            from app.services.note_style_manager import NoteStyleConfigManager

            try:
                mgr = NoteStyleConfigManager()
                item = mgr.create_custom_style(name=name, prompt=prompt, description=description or "")
                return sanitize_payload({"item": item, **mgr.list_all()})
            except ValueError as exc:
                raise ShizhiClientError(str(exc)) from exc

    # ---- Hotwords ----

    def get_hotwords(self) -> Dict[str, Any]:
        live = self.detect_live_backend()
        if live:
            cfg = self._api_request("GET", "/api/transcriber_config", base_url=live, timeout=15.0) or {}
            return sanitize_payload(
                {
                    "mode": "online",
                    "transcriber_type": cfg.get("transcriber_type") or "funasr",
                    "hotwords": cfg.get("hotwords") or "",
                }
            )
        with self._backend_workdir():
            from app.services.transcriber_config_manager import TranscriberConfigManager

            cfg = TranscriberConfigManager().get_config()
            return sanitize_payload(
                {
                    "mode": "offline",
                    "transcriber_type": cfg.get("transcriber_type") or "funasr",
                    "hotwords": cfg.get("hotwords") or "",
                }
            )

    def set_hotwords(self, words: str) -> Dict[str, Any]:
        cleaned = _merge_hotwords(words)
        live = self.detect_live_backend()
        if live:
            current = self._api_request("GET", "/api/transcriber_config", base_url=live, timeout=15.0) or {}
            ttype = current.get("transcriber_type") or "funasr"
            updated = self._api_request(
                "POST",
                "/api/transcriber_config",
                base_url=live,
                json_body={"transcriber_type": ttype, "hotwords": cleaned},
                timeout=15.0,
            ) or {}
            return sanitize_payload(
                {
                    "mode": "online",
                    "transcriber_type": updated.get("transcriber_type") or ttype,
                    "hotwords": updated.get("hotwords") or "",
                }
            )
        with self._backend_workdir():
            from app.services.transcriber_config_manager import TranscriberConfigManager

            mgr = TranscriberConfigManager()
            ttype = mgr.get_transcriber_type()
            updated = mgr.update_config(transcriber_type=ttype, hotwords=cleaned)
            return sanitize_payload(
                {
                    "mode": "offline",
                    "transcriber_type": updated.get("transcriber_type") or ttype,
                    "hotwords": updated.get("hotwords") or "",
                }
            )

    def add_hotwords(self, words: str) -> Dict[str, Any]:
        current = self.get_hotwords()
        merged = _merge_hotwords(current.get("hotwords"), words)
        return self.set_hotwords(merged)

    # ---- Export ----

    def export_note(self, note_id: str, out_path: str | Path) -> Dict[str, Any]:
        target = self.resolve_caller_path(out_path)
        data = self.read_note(note_id, tab="note")
        markdown = str(data.get("markdown") or "")
        if not markdown.strip():
            raise ShizhiClientError(f"笔记 {note_id} 暂无可导出的 Markdown 正文")
        target.parent.mkdir(parents=True, exist_ok=True)
        content = markdown.strip() + "\n"
        target.write_text(content, encoding="utf-8")
        return sanitize_payload(
            {
                "kind": "note",
                "note_id": data["id"],
                "title": data["title"],
                "out_path": str(target),
                "bytes": len(content.encode("utf-8")),
            }
        )

    def export_group(self, group_ref: str, out_path: str | Path) -> Dict[str, Any]:
        target = self.resolve_caller_path(out_path)
        live = self.detect_live_backend()
        group_id = self._resolve_group(group_ref, allow_ungrouped=True, base_url=live)
        group_name = "未分组" if group_id in (None, "", "ungrouped") else str(group_ref)
        for g in self.list_groups(base_url=live):
            if str(g.get("id")) == str(group_id):
                group_name = str(g.get("name") or group_name)
                break

        if live:
            params = {} if not group_id else {"group_id": group_id}
            raw_bytes, _headers = self._api_request(
                "GET",
                "/api/notes/export",
                base_url=live,
                params=params,
                timeout=120.0,
                raw_bytes=True,
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw_bytes)
            return sanitize_payload(
                {
                    "kind": "group",
                    "group_id": group_id or "ungrouped",
                    "group_name": group_name,
                    "out_path": str(target),
                    "bytes": len(raw_bytes),
                }
            )

        with self._backend_workdir():
            from app.db import library_dao

            query_group = "ungrouped" if group_id in (None, "", "ungrouped") else group_id
            items: List[Dict[str, Any]] = []
            page = 1
            while True:
                page_items, total = library_dao.list_notes(None, query_group, None, page, 200)
                items.extend(page_items)
                if len(items) >= total or not page_items:
                    break
                page += 1

            buf = io.BytesIO()
            written = 0
            used: set[str] = set()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
                for item in items:
                    note = library_dao.get_note(item["id"])
                    markdown = str((note or {}).get("markdown") or "")
                    if not markdown.strip():
                        continue
                    safe_title = re.sub(r'[\\/:*?"<>|]', " ", _clean_export_title(item.get("title") or item["id"]))
                    safe_title = re.sub(r"\s+", " ", safe_title).strip() or item["id"]
                    filename = f"{safe_title}.md"
                    if filename in used:
                        filename = f"{safe_title}-{item['id'][:6]}.md"
                    used.add(filename)
                    archive.writestr(filename, markdown.strip() + "\n")
                    written += 1

            if not written:
                raise ShizhiClientError("该分组没有可导出的笔记正文")
            raw_bytes = buf.getvalue()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw_bytes)
            return sanitize_payload(
                {
                    "kind": "group",
                    "group_id": query_group,
                    "group_name": group_name,
                    "count": written,
                    "out_path": str(target),
                    "bytes": len(raw_bytes),
                }
            )

    # ---- OpenFilm Native Host-Agent Workflow (Online HTTP + Offline Direct) ----

    def _stage_local_file_offline(self, local_path: Path) -> str:
        """Ensure an arbitrary local media file is inside `uploads/` or `data/` for LocalDownloader."""
        from app.routers.note import _sanitize_upload_filename
        from app.utils.path_helper import get_data_dir

        resolved = local_path.resolve()
        uploads_root = (self.backend_dir / "uploads").resolve()
        media_root = Path(get_data_dir()).resolve()
        if resolved.is_relative_to(uploads_root):
            return "/uploads/" + resolved.relative_to(uploads_root).as_posix()
        if resolved.is_relative_to(media_root):
            return "/media/" + resolved.relative_to(media_root).as_posix()

        _orig, safe_name = _sanitize_upload_filename(resolved.name)
        uploads_root.mkdir(parents=True, exist_ok=True)
        dest = uploads_root / safe_name
        shutil.copy2(resolved, dest)
        return f"/uploads/{safe_name}"

    def prepare(
        self,
        source: Optional[str] = None,
        *,
        task_id: Optional[str] = None,
        platform: str = "auto",
        quality: str = "medium",
        style: Optional[str] = None,
        section: Optional[str] = None,
        group: Optional[str] = None,
        illustrated: bool = True,
        async_mode: bool = False,
    ) -> Dict[str, Any]:
        raw_source = (source or "").strip()
        tid = (task_id or "").strip() or None
        if not raw_source and not tid:
            raise ShizhiClientError("请提供视频链接、本地文件路径或已有任务 --task-id")

        live = self.detect_live_backend()
        resolved_style = self._resolve_style(style, base_url=live) if style else None
        group_id = self._resolve_group(group, auto_create=True, base_url=live) if group else None

        is_local = False
        local_candidate: Optional[Path] = None
        if raw_source and not raw_source.lower().startswith(("http://", "https://")) and not raw_source.startswith(("/uploads/", "/media/")):
            candidate = self.resolve_caller_path(raw_source)
            if candidate.is_file():
                is_local = True
                local_candidate = candidate

        if live:
            video_url: Optional[str] = raw_source or None
            eff_platform = platform or "auto"
            if is_local and local_candidate is not None:
                with local_candidate.open("rb") as handle:
                    uploaded = self._api_request(
                        "POST",
                        "/api/upload",
                        base_url=live,
                        files={"file": (local_candidate.name, handle)},
                        timeout=300.0,
                    )
                video_url = str((uploaded or {}).get("url") or "")
                if not video_url:
                    raise ShizhiClientError("本地文件上传失败，未返回媒体地址")
                eff_platform = "local"

            body: Dict[str, Any] = {
                "video_url": video_url,
                "task_id": tid,
                "platform": eff_platform,
                "quality": quality or "medium",
                "style": resolved_style,
                "section": section,
                "group_id": group_id,
                "illustrated": bool(illustrated),
                "async_mode": bool(async_mode),
            }
            data = self._api_request(
                "POST",
                "/api/notes/prepare",
                base_url=live,
                json_body=body,
                timeout=30.0 if async_mode else 600.0,
            ) or {}
            return sanitize_payload({**data, "mode": "online", "backend_url": live})

        with self._backend_workdir():
            from app.services import agent_workflow

            eff_source: Optional[str] = raw_source or None
            eff_platform = platform or "auto"
            if is_local and local_candidate is not None:
                try:
                    eff_source = self._stage_local_file_offline(local_candidate)
                    eff_platform = "local"
                except ValueError as exc:
                    raise ShizhiClientError(str(exc)) from exc

            try:
                from app.services.task_recovery import worker_guard
                with contextlib.redirect_stdout(sys.stderr), worker_guard(agent_workflow._get_note_output_dir()):
                    manifest = agent_workflow.prepare_note_materials(
                        eff_source,
                        task_id=tid,
                        platform=eff_platform,
                        quality=quality or "medium",
                        style=resolved_style,
                        section=section,
                        group_id=group_id,
                        illustrated=bool(illustrated),
                    )
            except (ValueError, LookupError, FileNotFoundError) as exc:
                raise ShizhiClientError(str(exc)) from exc

            return sanitize_payload({**manifest, "mode": "offline"})

    def pending(self, *, limit: int = 50) -> Dict[str, Any]:
        clamped = max(1, min(int(limit or 50), 200))
        live = self.detect_live_backend()
        if live:
            items = self._api_request(
                "GET",
                "/api/notes/prepared",
                base_url=live,
                params={"limit": clamped},
                timeout=20.0,
            ) or []
            return sanitize_payload({"mode": "online", "items": items, "total": len(items)})

        with self._backend_workdir():
            from app.services import agent_workflow

            items = agent_workflow.list_prepared_notes(limit=clamped)
            return sanitize_payload({"mode": "offline", "items": items, "total": len(items)})

    def commit(
        self,
        task_id: str,
        *,
        markdown: Optional[str] = None,
        markdown_file: Optional[str | Path] = None,
        style: Optional[str] = None,
        title: Optional[str] = None,
        group: Optional[str] = None,
        visual_markdown: Optional[str] = None,
        visual_file: Optional[str | Path] = None,
        author_agent: str = "host-agent",
    ) -> Dict[str, Any]:
        tid = (task_id or "").strip()
        if not tid:
            raise ShizhiClientError("请提供 task_id")

        md_text = markdown
        if markdown_file is not None:
            if str(markdown_file).strip() == "-":
                md_text = sys.stdin.read()
            else:
                fpath = self.resolve_caller_path(markdown_file)
                if not fpath.is_file():
                    raise ShizhiClientError(f"Markdown 文件不存在：{fpath}")
                md_text = fpath.read_text(encoding="utf-8")
        if not md_text or not str(md_text).strip():
            raise ShizhiClientError("请提供笔记正文（--file 或 --markdown）")

        vis_text = visual_markdown
        if visual_file is not None:
            vpath = self.resolve_caller_path(visual_file)
            if not vpath.is_file():
                raise ShizhiClientError(f"视觉观察 Markdown 文件不存在：{vpath}")
            vis_text = vpath.read_text(encoding="utf-8")

        live = self.detect_live_backend()
        resolved_style = self._resolve_style(style, base_url=live) if style else None
        group_id = self._resolve_group(group, auto_create=True, base_url=live) if group else None

        if live:
            body: Dict[str, Any] = {
                "markdown": md_text,
                "style": resolved_style,
                "title": title,
                "group_id": group_id,
                "visual_markdown": vis_text,
                "author_agent": author_agent or "host-agent",
            }
            data = self._api_request(
                "POST",
                f"/api/notes/{tid}/commit",
                base_url=live,
                json_body=body,
                timeout=60.0,
            ) or {}
            return sanitize_payload({**data, "mode": "online", "backend_url": live})

        with self._backend_workdir():
            from app.services import agent_workflow

            try:
                with contextlib.redirect_stdout(sys.stderr):
                    res = agent_workflow.commit_note_content(
                        tid,
                        md_text,
                        style=resolved_style,
                        title=title,
                        group_id=group_id,
                        visual_markdown=vis_text,
                        author_agent=author_agent or "host-agent",
                    )
            except (ValueError, LookupError) as exc:
                raise ShizhiClientError(str(exc)) from exc
            return sanitize_payload({**res, "mode": "offline"})

    def illustrate(
        self,
        note_id: str,
        *,
        style: Optional[str] = None,
        model: Optional[str] = None,
        mode: str = "keyframes",
    ) -> Dict[str, Any]:
        nid = (note_id or "").strip()
        if not nid:
            raise ShizhiClientError("请提供 note_id")

        live = self.detect_live_backend()
        resolved_style = self._resolve_style(style, base_url=live) if style else None
        provider_id: Optional[str] = None
        model_name: Optional[str] = None
        if model:
            provider_id, model_name = self._resolve_model(model, base_url=live)

        if live:
            body: Dict[str, Any] = {
                "provider_id": provider_id,
                "model_name": model_name,
                "style": resolved_style,
                "mode": mode or "keyframes",
            }
            data = self._api_request(
                "POST",
                f"/api/notes/{nid}/illustrate",
                base_url=live,
                json_body=body,
                timeout=600.0,
            ) or {}
            return sanitize_payload({**data, "mode": "online", "backend_url": live})

        with self._backend_workdir():
            from app.services import agent_workflow

            try:
                with contextlib.redirect_stdout(sys.stderr):
                    res = agent_workflow.illustrate_existing_note(
                        nid,
                        provider_id=provider_id,
                        model_name=model_name,
                        style=resolved_style,
                        mode=mode or "keyframes",
                    )
            except (ValueError, LookupError) as exc:
                raise ShizhiClientError(str(exc)) from exc
            return sanitize_payload({**res, "mode": "offline"})

    def install_skills(self) -> Dict[str, Any]:
        return sanitize_payload(installer.install_all(repo_root=self.repo_root))
