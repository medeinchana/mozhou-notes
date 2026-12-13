"""Agent audit log & status service for ShizhiHouse CLI / MCP / UI integration.

Stores up to 500 recent agent actions in `<get_data_dir()>/agent_audit.jsonl`
with strict secret redaction (API keys, Bearer tokens, cookies, SESSDATA,
LONGCAT_API_KEY, etc.).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional
import uuid

from app.utils.path_helper import get_data_dir

MAX_AUDIT_LINES = 500
MAX_TARGET_CHARS = 240
MAX_SUMMARY_CHARS = 400
REDACTED = "[REDACTED]"

CAPABILITIES: List[str] = [
    "open",
    "status",
    "prepare",
    "pending",
    "commit",
    "download",
    "note",
    "transcribe",
    "vision",
    "rewrite",
    "list",
    "search",
    "read",
    "ask",
    "groups",
    "styles",
    "hotwords",
    "export",
]

_AUDIT_LOCK = threading.RLock()

# Secret redaction patterns (order matters: more specific headers/KV pairs first).
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # HTTP Authorization / Bearer headers
    (re.compile(r"(?i)(\bAuthorization\s*:\s*Bearer\s+)[A-Za-z0-9._\-+/=]+"), r"\1" + REDACTED),
    (re.compile(r"(?i)(\bAuthorization\s*[:=]\s*)[^\r\n\"']+"), r"\1" + REDACTED),
    (re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._\-+/=]{4,}"), r"\1" + REDACTED),
    # Cookie headers (whole header value up to line break / quote)
    (re.compile(r"(?i)(\bCookie\s*:\s*)[^\r\n\"']+"), r"\1" + REDACTED),
    # Named sensitive cookie / session keys
    (
        re.compile(
            r"(?i)(\b(?:SESSDATA|bili_jct|DedeUserID|sessionid|sid_tt|cookie|cookies)\s*[:=]\s*['\"]?)[^\s;,\"'&}]+"
        ),
        r"\1" + REDACTED,
    ),
    # JSON / env / query api_key & LONGCAT_API_KEY values
    (
        re.compile(
            r"(?i)(['\"]?(?:LONGCAT_API_KEY|[A-Z0-9_]*API_KEY|api_key|apiKey|apikey|longcat_api_key)['\"]?\s*[:=]\s*['\"]?)[^\s,\"'&};]+"
        ),
        r"\1" + REDACTED,
    ),
    # Standalone sk-... keys (OpenAI / DeepSeek / Anthropic / OpenRouter / etc.)
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}\b"), REDACTED),
)

_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "longcat_api_key",
        "cookie",
        "cookies",
        "sessdata",
        "authorization",
        "bearer",
        "access_token",
        "refresh_token",
        "secret",
        "secret_key",
        "password",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def get_audit_file_path(audit_file: Optional[Path | str] = None) -> Path:
    if audit_file is not None:
        return Path(audit_file)
    override = os.getenv("SHIZHI_AUDIT_FILE")
    if override:
        return Path(override)
    return Path(get_data_dir()) / "agent_audit.jsonl"


def sanitize_text(text: Any) -> str:
    """Strictly redact API keys, Bearer tokens, cookies, SESSDATA, and LONGCAT_API_KEY."""
    if text is None:
        return ""
    cleaned = str(text)
    if not cleaned:
        return ""
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def sanitize_payload(value: Any) -> Any:
    """Recursively scrub sensitive dict keys and redact secret substrings in any payload."""
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        sanitized: Dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            key_norm = key_str.strip().lower().replace("-", "_")
            if key_norm in _SENSITIVE_KEYS or key_norm.endswith("_api_key") or key_norm.endswith("_cookie"):
                if item:
                    sanitized[key_str] = REDACTED
                else:
                    sanitized[key_str] = ""
            else:
                sanitized[key_str] = sanitize_payload(item)
        return sanitized
    if isinstance(value, list):
        return [sanitize_payload(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_payload(item) for item in value]
    return value


def _read_lines(path: Path) -> List[str]:
    if not path.is_file():
        return []
    try:
        return [line for line in path.read_text(encoding="utf-8", errors="ignore").splitlines() if line.strip()]
    except OSError:
        return []


def _atomic_write_lines(path: Path, lines: List[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = ("\n".join(lines) + "\n") if lines else ""
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
        last_exc: Optional[Exception] = None
        for attempt in range(6):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.02 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def record_event(
    source: str,
    action: str,
    target: str = "",
    status: str = "ok",
    summary: str = "",
    duration_ms: int = 0,
    *,
    audit_file: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Append a sanitized agent audit entry atomically and trim file to last 500 lines."""
    entry: Dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "time": _utc_now_iso(),
        "source": sanitize_text(source or "cli").strip()[:32] or "cli",
        "action": sanitize_text(action or "unknown").strip()[:64] or "unknown",
        "target": sanitize_text(target or "").strip()[:MAX_TARGET_CHARS],
        "status": sanitize_text(status or "ok").strip()[:32] or "ok",
        "summary": sanitize_text(summary or "").strip()[:MAX_SUMMARY_CHARS],
        "duration_ms": max(0, int(duration_ms or 0)),
    }
    serialized = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    path = get_audit_file_path(audit_file)

    with _AUDIT_LOCK:
        lines = _read_lines(path)
        lines.append(serialized)
        if len(lines) > MAX_AUDIT_LINES:
            lines = lines[-MAX_AUDIT_LINES:]
        _atomic_write_lines(path, lines)

    return entry


def list_events(
    limit: int = 50,
    *,
    audit_file: Optional[Path | str] = None,
) -> List[Dict[str, Any]]:
    """Return recent agent audit entries newest-first."""
    clamped = max(1, min(int(limit or 50), MAX_AUDIT_LINES))
    path = get_audit_file_path(audit_file)

    with _AUDIT_LOCK:
        lines = _read_lines(path)

    events: List[Dict[str, Any]] = []
    for raw in reversed(lines):
        if len(events) >= clamped:
            break
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        events.append(
            {
                "id": str(item.get("id") or ""),
                "time": str(item.get("time") or ""),
                "source": sanitize_text(item.get("source") or "cli"),
                "action": sanitize_text(item.get("action") or ""),
                "target": sanitize_text(item.get("target") or ""),
                "status": sanitize_text(item.get("status") or "ok"),
                "summary": sanitize_text(item.get("summary") or ""),
                "duration_ms": max(0, int(item.get("duration_ms") or 0)),
            }
        )
    return events


def count_events(*, audit_file: Optional[Path | str] = None) -> int:
    path = get_audit_file_path(audit_file)
    with _AUDIT_LOCK:
        return len(_read_lines(path))


def get_agent_status(
    *,
    home_dir: Optional[Path] = None,
    audit_file: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Return ShizhiHouse AI Assistant installation, safety, and audit status."""
    from app.cli.installer import check_install_status

    install = check_install_status(home_dir=home_dir)
    backend_url = os.getenv("SHIZHI_API_URL")
    if not backend_url:
        port = os.getenv("BACKEND_PORT", "8484").strip() or "8484"
        backend_url = f"http://127.0.0.1:{port}"
    else:
        backend_url = backend_url.rstrip("/")

    frontend_port = os.getenv("VITE_FRONTEND_PORT", "3017").strip() or "3017"
    frontend_url = f"http://localhost:{frontend_port}"

    return {
        "cli_command": install["cli_command"],
        "cli_installed": bool(install["cli_installed"]),
        "cli_path": install["cli_path"],
        "agy_skill_installed": bool(install["agy_skill_installed"]),
        "agy_skill_path": install["agy_skill_path"],
        "codex_skill_installed": bool(install["codex_skill_installed"]),
        "codex_skill_path": install["codex_skill_path"],
        "mcp_command": "shizhi mcp --stdio",
        "backend_url": backend_url,
        "frontend_url": frontend_url,
        "delete_disabled": True,
        "secrets_protected": True,
        "capabilities": list(CAPABILITIES),
        "audit_count": count_events(audit_file=audit_file),
    }
