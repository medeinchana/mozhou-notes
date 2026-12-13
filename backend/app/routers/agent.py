"""AI Assistant (shizhi CLI / MCP / Skill) status, audit, and sync router."""
from __future__ import annotations

import time
from fastapi import APIRouter, Query

from app.cli import installer
from app.services.agent_audit import get_agent_status, list_events, record_event
from app.utils.response import ResponseWrapper as R

router = APIRouter()


@router.get("/agent/status")
def agent_status():
    """Return global CLI/Skill install status, safety flags, and audit count."""
    try:
        return R.success(data=get_agent_status())
    except Exception as exc:
        return R.error(msg=f"获取 AI 助手状态失败：{exc}")


@router.get("/agent/audit")
def agent_audit(limit: int = Query(default=50, ge=1, le=500)):
    """Return recent sanitized CLI/MCP/UI agent audit events (newest first)."""
    try:
        return R.success(data=list_events(limit=limit))
    except Exception as exc:
        return R.error(msg=f"读取 AI 助手审计日志失败：{exc}")


@router.post("/agent/sync-skills")
def sync_agent_skills():
    """Re-install/sync global `shizhi` CLI shims and Antigravity/Codex skills."""
    started = time.perf_counter()
    try:
        installer.install_all()
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        record_event(
            source="ui",
            action="sync-skills",
            target="shizhi CLI + agy/codex Skill",
            status="ok",
            summary="已同步 shizhi CLI 与 agy / codex 全局 Skill",
            duration_ms=elapsed_ms,
        )
        return R.success(
            data=get_agent_status(),
            msg="已同步 shizhi CLI 与 agy / codex 全局 Skill",
        )
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        record_event(
            source="ui",
            action="sync-skills",
            target="shizhi CLI + agy/codex Skill",
            status="error",
            summary=str(exc),
            duration_ms=elapsed_ms,
        )
        return R.error(msg=f"同步安装失败：{exc}")
