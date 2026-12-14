"""Comprehensive unit & integration tests for ShizhiHouse CLI, MCP server, installer, and agent API."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import zipfile
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.cli import installer
from app.cli.client import ShizhiClient, ShizhiClientError, _select_provider_and_model
from app.cli.commands import build_parser, main as cli_main
from app.cli.mcp_server import ShizhiMCPServer, TOOL_DEFINITIONS
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.routers import agent as agent_router
from app.services import agent_audit

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent


@pytest.mark.parametrize("mode,port", [("desktop", 38484), ("harness", 38485)])
def test_open_reuses_embedded_web_app_in_browser(monkeypatch, mode, port):
    monkeypatch.delenv("SHIZHI_API_URL", raising=False)
    monkeypatch.delenv("SHIZHI_OFFLINE", raising=False)
    origin = f"http://127.0.0.1:{port}"
    client = ShizhiClient()
    monkeypatch.setattr(client, "_probe_health", lambda url, timeout=None: url == origin)
    monkeypatch.setattr(client, "_spawn_detached", lambda *a, **kw: pytest.fail("duplicate service"))
    opened = []
    monkeypatch.setattr("app.cli.client.webbrowser.open", lambda url: opened.append(url) or True)

    status = client.open_app()
    assert status["mode"] == mode
    assert status["frontend_url"] == origin
    assert status["browser_opened"] and status["frontend_running"]
    assert not client.open_app(no_browser=True)["browser_opened"]
    assert opened == [origin]


def test_cli_reuses_harness_backend_and_its_web_app(monkeypatch):
    monkeypatch.delenv("SHIZHI_API_URL", raising=False)
    monkeypatch.delenv("SHIZHI_OFFLINE", raising=False)
    client = ShizhiClient()
    origin = "http://127.0.0.1:38485"
    monkeypatch.setattr(client, "_probe_health", lambda url, timeout=None: url == origin)
    monkeypatch.setattr(client, "_spawn_detached", lambda *a, **kw: pytest.fail("duplicate service"))
    assert client.detect_live_backend() == origin
    status = client.open_app(no_browser=True)
    assert status["backend_url"] == status["frontend_url"] == origin
    assert status["frontend_running"] and not status["browser_opened"]
    assert not status["started_frontend"] and not status["started_backend"]

    monkeypatch.setenv("SHIZHI_OFFLINE", "1")
    assert client.detect_live_backend(force_refresh=True) is None
    monkeypatch.delenv("SHIZHI_OFFLINE")
    monkeypatch.setattr(client, "_probe_health", lambda url, timeout=None: True)
    assert client.detect_live_backend(force_refresh=True) == "http://127.0.0.1:8484"


# ---------------------------------------------------------------------------
# 1. Agent Audit Sanitization, Persistence, Trimming & Router Endpoints
# ---------------------------------------------------------------------------


def test_agent_audit_sanitization_redacts_all_secret_patterns():
    dirty = (
        "key1=sk-1234567890abcdef key2=sk-proj-ABCDEF987654 "
        "api_key=my_raw_secret_val "
        'json={"api_key": "super_secret_99"} '
        "Cookie: SESSDATA=abc123xyz; bili_jct=csrf987; DedeUserID=42\n"
        "SESSDATA=standalone_sess_456 "
        "LONGCAT_API_KEY=lc_live_secret_777 "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig "
        "raw_bearer=Bearer tok_abc_123456"
    )
    cleaned = agent_audit.sanitize_text(dirty)
    for leaked in (
        "sk-1234567890abcdef",
        "sk-proj-ABCDEF987654",
        "my_raw_secret_val",
        "super_secret_99",
        "abc123xyz",
        "csrf987",
        "standalone_sess_456",
        "lc_live_secret_777",
        "eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "tok_abc_123456",
    ):
        assert leaked not in cleaned, f"Secret leaked in sanitized text: {leaked}"
    assert "[REDACTED]" in cleaned

    nested = agent_audit.sanitize_payload(
        {
            "provider": "deepseek",
            "api_key": "sk-topsecret99999",
            "longcat_api_key": "lc-secret-123",
            "cookie": "SESSDATA=foo; bili_jct=bar",
            "items": [{"note": "ok", "msg": "Bearer xyz987654"}],
        }
    )
    dumped = json.dumps(nested, ensure_ascii=False)
    for leaked in ("sk-topsecret99999", "lc-secret-123", "SESSDATA=foo", "xyz987654"):
        assert leaked not in dumped


def test_agent_audit_record_list_newest_first_and_trim_500(tmp_path):
    audit_file = tmp_path / "agent_audit.jsonl"
    for i in range(515):
        agent_audit.record_event(
            source="cli" if i % 2 == 0 else "mcp",
            action=f"act_{i}",
            target=f"target_{i} sk-secretvalue{i:06d}",
            status="ok",
            summary=f"summary_{i} SESSDATA=sess_{i:06d}",
            duration_ms=i,
            audit_file=audit_file,
        )

    assert agent_audit.count_events(audit_file=audit_file) == 500
    events = agent_audit.list_events(limit=5, audit_file=audit_file)
    assert len(events) == 5
    assert events[0]["action"] == "act_514"
    assert events[4]["action"] == "act_510"
    assert "sk-secretvalue" not in events[0]["target"]
    assert "sess_514" not in events[0]["summary"]
    assert "[REDACTED]" in events[0]["target"]
    assert "[REDACTED]" in events[0]["summary"]


def test_agent_router_status_audit_and_sync(tmp_path, monkeypatch):
    audit_file = tmp_path / "audit.jsonl"
    monkeypatch.setenv("SHIZHI_AUDIT_FILE", str(audit_file))

    fake_home = tmp_path / "home"
    real_get_status = agent_audit.get_agent_status
    real_install_all = installer.install_all
    monkeypatch.setattr(
        agent_router,
        "get_agent_status",
        lambda: real_get_status(home_dir=fake_home, audit_file=audit_file),
    )
    monkeypatch.setattr(
        agent_router.installer,
        "install_all",
        lambda: real_install_all(home_dir=fake_home, repo_root=REPO_ROOT),
    )

    app = FastAPI()
    app.include_router(agent_router.router, prefix="/api")
    client = TestClient(app)

    # Initially not installed in fake_home
    r_status = client.get("/api/agent/status").json()
    assert r_status["code"] == 0
    data = r_status["data"]
    assert data["cli_command"] == "mozhou"
    assert data["cli_installed"] is False
    assert data["agy_skill_installed"] is False
    assert data["codex_skill_installed"] is False
    assert data["mcp_command"] == "mozhou mcp --stdio"
    assert data["delete_disabled"] is True
    assert data["secrets_protected"] is True
    assert "transcribe" in data["capabilities"]
    assert data["audit_count"] == 0

    # Sync installs shims + both skills and logs a UI audit event
    r_sync = client.post("/api/agent/sync-skills").json()
    assert r_sync["code"] == 0
    assert r_sync["data"]["cli_installed"] is True
    assert r_sync["data"]["agy_skill_installed"] is True
    assert r_sync["data"]["codex_skill_installed"] is True
    assert r_sync["data"]["audit_count"] == 1

    r_audit = client.get("/api/agent/audit?limit=10").json()
    assert r_audit["code"] == 0
    assert len(r_audit["data"]) == 1
    assert r_audit["data"][0]["source"] == "ui"
    assert r_audit["data"][0]["action"] == "sync-skills"


def test_main_py_mounts_agent_routes():
    import main as backend_main

    paths = {getattr(route, "path", "") for route in backend_main.app.routes}
    assert "/api/agent/status" in paths
    assert "/api/agent/audit" in paths
    assert "/api/agent/sync-skills" in paths


# ---------------------------------------------------------------------------
# 2. Global Installer Tests (tmp_path isolated)
# ---------------------------------------------------------------------------


def test_installer_writes_shims_and_skills_without_gemini_duplicate(tmp_path):
    res = installer.install_all(home_dir=tmp_path, repo_root=REPO_ROOT)
    assert res["cli_installed"] is True
    assert res["agy_skill_installed"] is True
    assert res["codex_skill_installed"] is True

    cmd_path = tmp_path / ".local" / "bin" / "shizhi.cmd"
    sh_path = tmp_path / ".local" / "bin" / "shizhi"
    agy_path = tmp_path / ".agents" / "skills" / "mozhou-notes" / "SKILL.md"
    codex_path = tmp_path / ".codex" / "skills" / "mozhou-notes" / "SKILL.md"
    gemini_dup = tmp_path / ".gemini" / "config" / "skills" / "mozhou-notes" / "SKILL.md"

    assert cmd_path.is_file()
    assert sh_path.is_file()
    assert agy_path.is_file()
    assert codex_path.is_file()
    assert not gemini_dup.exists()

    cmd_text = cmd_path.read_text(encoding="utf-8")
    assert "chcp 65001" in cmd_text
    assert "__main__.py" in cmd_text

    sh_text = sh_path.read_text(encoding="utf-8")
    assert sh_text.startswith("#!/usr/bin/env sh")
    assert "__main__.py" in sh_text

    skill_text = agy_path.read_text(encoding="utf-8")
    assert skill_text.startswith("---\n")
    assert "name: mozhou-notes" in skill_text
    assert "拾知小屋" not in skill_text
    assert "mozhou prepare" in skill_text and "mozhou commit" in skill_text
    for path in (agy_path, codex_path):
        assert "墨舟笔记" in (path.parent / "agents" / "openai.yaml").read_text(encoding="utf8")
        assert not (path.parent.parent / "shizhi" / "SKILL.md").exists()
    assert (cmd_path.parent / "mozhou.cmd").read_bytes() == cmd_path.read_bytes()
    assert (sh_path.parent / "mozhou").read_bytes() == sh_path.read_bytes()
    assert codex_path.read_text(encoding="utf-8") == skill_text

    status = installer.check_install_status(home_dir=tmp_path)
    assert status["cli_installed"] is True
    assert status["agy_skill_installed"] is True
    assert status["codex_skill_installed"] is True


# ---------------------------------------------------------------------------
# 3. CLI Argument Parsing, Model Selection & Mocked Online HTTP Flows
# ---------------------------------------------------------------------------


def test_cli_parser_exposes_safe_commands_and_zero_delete_commands():
    parser = build_parser()
    # Extract top-level subcommands
    sub_action = next(a for a in parser._actions if isinstance(a, type(parser._subparsers._group_actions[0])))
    top_cmds = set(sub_action.choices.keys())
    expected = {
        "open",
        "status",
        "skill",
        "prepare",
        "pending",
        "commit",
        "note",
        "download",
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
        "install-skills",
        "mcp",
    }
    assert expected.issubset(top_cmds)
    for forbidden in ("delete", "rm", "remove", "clean", "clear", "purge"):
        assert forbidden not in top_cmds

    # Ensure groups & styles also have NO delete subcommand
    for parent_name in ("groups", "styles"):
        sub_parser = sub_action.choices[parent_name]
        nested = [
            set(a.choices.keys())
            for a in sub_parser._actions
            if hasattr(a, "choices") and isinstance(a.choices, dict)
        ]
        all_nested = set().union(*nested)
        assert "delete" not in all_nested
        assert "remove" not in all_nested

    # Verify parsing `--json` in both positions
    ns1 = parser.parse_args(["list", "--limit", "5", "--json"])
    assert ns1.command == "list" and ns1.limit == 5 and ns1.json_output is True
    ns2 = parser.parse_args(["--json", "note", "https://b23.tv/abc", "--style", "feynman", "--vision", "--wait"])
    assert ns2.command == "note" and ns2.json_output is True and ns2.vision is True and ns2.wait is True


def test_select_provider_and_model_prefers_deepseek_v41_flash():
    providers = [
        {"id": "openai", "name": "OpenAI", "type": "built-in", "enabled": 1, "api_key": "sk-openai123456"},
        {"id": "deepseek", "name": "DeepSeek", "type": "built-in", "enabled": 1, "api_key": "sk-deepseek123456"},
    ]
    models = [
        {"provider_id": "openai", "model_name": "gpt-4o"},
        {"provider_id": "deepseek", "model_name": "deepseek-chat"},
        {"provider_id": "deepseek", "model_name": "deepseek-v4.1-flash"},
    ]
    assert _select_provider_and_model(models, providers) == ("deepseek", "deepseek-v4.1-flash")
    assert _select_provider_and_model(models, providers, "gpt-4o") == ("openai", "gpt-4o")
    assert _select_provider_and_model(models, providers, "deepseek:deepseek-reasoner") == ("deepseek", "deepseek-reasoner")


def test_cli_online_mocked_http_flows(tmp_path, monkeypatch, capsys):
    audit_file = tmp_path / "online_audit.jsonl"
    monkeypatch.setenv("SHIZHI_AUDIT_FILE", str(audit_file))

    recorded_requests: List[tuple[str, str]] = []
    poll_counts = {"note": 0, "download": 0, "vision": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        recorded_requests.append((request.method, path))

        if path == "/api/sys_check":
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": None})
        if path == "/api/sys_health":
            return httpx.Response(200, json={"code": 0, "data": {"backend": "ok", "db": "ok", "ffmpeg": "ok"}})
        if path == "/api/transcriber_config":
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "transcriber_type": "funasr",
                            "hotwords": "微积分",
                            "cuda_available": True,
                            "gpu_name": "RTX 4060",
                            "funasr_ready": True,
                        },
                    },
                )
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"code": 0, "data": body})
        if path == "/api/model_list":
            return httpx.Response(
                200,
                json={"code": 0, "data": [{"id": 1, "provider_id": "deepseek", "model_name": "deepseek-v4.1-flash"}]},
            )
        if path == "/api/get_all_providers":
            # Deliberately return a raw sk-... key to prove CLI NEVER leaks it!
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [
                        {
                            "id": "deepseek",
                            "name": "DeepSeek",
                            "type": "built-in",
                            "enabled": 1,
                            "api_key": "sk-MUST-NEVER-LEAK-999999",
                        }
                    ],
                },
            )
        if path == "/api/note_styles":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "default_style": "detailed",
                        "all": [
                            {"value": "detailed", "label": "详细学习笔记", "builtin": True},
                            {"value": "feynman", "label": "费曼讲解", "builtin": True},
                        ],
                    },
                },
            )
        if path == "/api/groups":
            if request.method == "GET":
                return httpx.Response(200, json={"code": 0, "data": [{"id": "g1", "name": "高数", "count": 2}]})
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"code": 0, "data": {"id": "g2", "name": body["name"], "count": 0}})
        if path == "/api/upload":
            return httpx.Response(200, json={"code": 0, "data": {"url": "/uploads/abc_demo.mp4", "size": 10}})
        if path == "/api/generate_note":
            body = json.loads(request.content.decode("utf-8"))
            assert body["model_name"] == "deepseek-v4.1-flash"
            assert body["provider_id"] == "deepseek"
            return httpx.Response(200, json={"code": 0, "data": {"task_id": "task-123"}})
        if path == "/api/task_status/task-123":
            poll_counts["note"] += 1
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "status": "SUCCESS",
                        "message": "ok",
                        "result": {"markdown": "# 笔记正文", "audio_meta": {"title": "测试课程"}},
                    },
                },
            )
        if path == "/api/media/download":
            return httpx.Response(200, json={"code": 0, "data": {"job_id": "dl-1", "status": "pending"}})
        if path == "/api/media/download/dl-1":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"job_id": "dl-1", "status": "done", "file_path": "/tmp/a.mp4"}},
            )
        if path == "/api/note_visual/task-123":
            if request.method == "POST":
                return httpx.Response(200, json={"code": 0, "data": {"status": "running"}})
            return httpx.Response(
                200,
                json={"code": 0, "data": {"status": "done", "mode": "keyframes", "markdown": "## 画面识别"}},
            )
        if path == "/api/note_visual/task-123/merge":
            return httpx.Response(200, json={"code": 0, "data": {"markdown": "# 融合后主笔记"}})
        if path == "/api/notes/task-123/rewrite":
            return httpx.Response(200, json={"code": 0, "data": {"markdown": "# 费曼重写版"}})
        if path == "/api/chat/ask":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"answer": "核心公式是 $E=mc^2$。", "sources": []}},
            )
        return httpx.Response(404, json={"code": 404, "msg": f"unhandled {path}"})

    transport = httpx.MockTransport(handler)
    client = ShizhiClient(base_url="http://127.0.0.1:8484", caller_cwd=tmp_path)
    monkeypatch.setattr(client, "_http_client", lambda url, timeout: httpx.Client(transport=transport, timeout=timeout))

    # 1. Local file upload -> note --wait
    sample_mp4 = tmp_path / "demo.mp4"
    sample_mp4.write_bytes(b"fake-mp4")
    assert cli_main(["note", "demo.mp4", "--group", "高数", "--wait", "--json"], client=client) == 0
    note_out = json.loads(capsys.readouterr().out)
    assert note_out["task_id"] == "task-123"
    assert note_out["platform"] == "local"
    assert note_out["status"] == "SUCCESS"
    assert "sk-MUST-NEVER-LEAK" not in json.dumps(note_out)

    # 2. Download --wait
    assert cli_main(["download", "https://www.bilibili.com/video/BV1xx", "--audio-only", "--wait", "--json"], client=client) == 0
    dl_out = json.loads(capsys.readouterr().out)
    assert dl_out["status"] == "done"

    # 3. Vision --wait --merge
    assert cli_main(["vision", "task-123", "--mode", "keyframes", "--wait", "--merge", "--json"], client=client) == 0
    vis_out = json.loads(capsys.readouterr().out)
    assert vis_out["vision"]["status"] == "done"
    assert vis_out["merged"]["markdown"] == "# 融合后主笔记"

    # 4. Retired video upload mode must fail before any request
    assert cli_main(["vision", "task-123", "--mode", "agent-clips", "--json"], client=client) == 1
    vis_err = json.loads(capsys.readouterr().out)
    assert vis_err["ok"] is False and "已停用" in vis_err["error"]

    # 5. Rewrite & Ask
    assert cli_main(["rewrite", "task-123", "--style", "费曼讲解", "--no-visual", "--json"], client=client) == 0
    rw_out = json.loads(capsys.readouterr().out)
    assert rw_out["style"] == "feynman"

    assert cli_main(["ask", "task-123", "核心公式是什么", "--json"], client=client) == 0
    ask_out = json.loads(capsys.readouterr().out)
    assert "E=mc^2" in ask_out["answer"]
    assert "sk-MUST-NEVER-LEAK" not in json.dumps(ask_out)

    # 6. Hotwords add merges existing + new
    assert cli_main(["hotwords", "add", "线性代数 微积分", "--json"], client=client) == 0
    hw_out = json.loads(capsys.readouterr().out)
    assert hw_out["hotwords"] == "微积分 线性代数"

    # Audit log recorded actions without leaking secrets
    audit_text = audit_file.read_text(encoding="utf-8")
    assert "sk-MUST-NEVER-LEAK" not in audit_text
    assert len(agent_audit.list_events(limit=50, audit_file=audit_file)) >= 6


# ---------------------------------------------------------------------------
# 4. Offline SQLite & File Operations + Transcribe Stdout Purity
# ---------------------------------------------------------------------------


def test_cli_offline_sqlite_roundtrip_and_export(tmp_path):
    """Run offline CLI commands in an isolated temp SQLite + config + note_results sandbox."""
    script = textwrap.dedent(
        """
        import io, json, os, sys, zipfile
        from pathlib import Path

        sys.path.insert(0, os.environ["BACKEND_ROOT"])
        from app.db.init_db import init_db
        from app.db import library_dao
        from app.cli.client import ShizhiClient
        from app.cli.commands import main as cli_main

        init_db()
        caller_dir = Path(os.environ["CALLER_DIR"])

        # Seed one note with markdown + transcript
        library_dao.upsert_note("n-offline-1", {
            "video_id": "BV1offline",
            "title": "线性代数核心定理",
            "duration": 180,
            "status": "SUCCESS",
        })
        res_dir = Path(os.environ["NOTE_OUTPUT_DIR"])
        res_dir.mkdir(parents=True, exist_ok=True)
        (res_dir / "n-offline-1.json").write_text(json.dumps({
            "markdown": "## 特征值分解\\n\\n这里推导了矩阵对角化的充要条件。",
            "transcript": {
                "language": "zh",
                "full_text": "今天我们来讲特征值与特征向量。",
                "segments": [{"start": 1.2, "end": 4.8, "text": "今天我们来讲特征值与特征向量。"}],
            },
            "audio_meta": {"title": "线性代数核心定理"},
        }, ensure_ascii=False), encoding="utf-8")

        client = ShizhiClient(caller_cwd=caller_dir)

        def run_json(argv):
            buf = io.StringIO()
            old = sys.stdout
            sys.stdout = buf
            try:
                rc = cli_main(argv, client=client)
            finally:
                sys.stdout = old
            assert rc == 0, f"cmd {argv} failed: {buf.getvalue()}"
            return json.loads(buf.getvalue())

        lst = run_json(["list", "--limit", "10", "--json"])
        assert lst["mode"] == "offline"
        assert lst["total"] == 1

        # Search matches markdown body even when query is NOT in title
        srch = run_json(["search", "对角化", "--json"])
        assert srch["total"] == 1
        assert srch["items"][0]["match_in"] == "note"
        assert "对角化" in srch["items"][0]["snippet"]

        # Read note & transcript + write --out relative to caller_dir
        rd = run_json(["read", "n-offline-1", "--tab", "transcript", "--out", "tr.txt", "--json"])
        assert "特征向量" in rd["content"]
        assert (caller_dir / "tr.txt").is_file()

        # Groups create & move
        grp = run_json(["groups", "create", "考研数学", "--json"])
        moved = run_json(["groups", "move", "n-offline-1", "考研数学", "--json"])
        assert moved["group_id"] == grp["id"]

        # Styles add & set default
        added_style = run_json(["styles", "add", "--name", "极简清单", "--prompt", "用要点总结", "--json"])
        sid = added_style["item"]["id"]
        def_style = run_json(["styles", "default", sid, "--json"])
        assert def_style["default_style"] == sid

        # Hotwords set & add
        run_json(["hotwords", "set", "特征值", "--json"])
        hw = run_json(["hotwords", "add", "奇异值 特征值", "--json"])
        assert hw["hotwords"] == "特征值 奇异值"

        # Export single MD and group ZIP (relative to caller_dir)
        exp_md = run_json(["export", "n-offline-1", "--out", "single.md", "--json"])
        assert Path(exp_md["out_path"]).is_file()
        assert "特征值分解" in Path(exp_md["out_path"]).read_text(encoding="utf-8")

        exp_zip = run_json(["export", "--group", "考研数学", "--out", "math.zip", "--json"])
        zpath = Path(exp_zip["out_path"])
        assert zpath.is_file()
        with zipfile.ZipFile(zpath) as zf:
            names = zf.namelist()
            assert len(names) == 1
            assert "特征值分解" in zf.read(names[0]).decode("utf-8")
        """
    )
    caller_dir = tmp_path / "caller_workspace"
    caller_dir.mkdir()
    work_dir = tmp_path / "sandbox_backend"
    work_dir.mkdir()

    env = os.environ.copy()
    env["BACKEND_ROOT"] = str(BACKEND_ROOT)
    env["CALLER_DIR"] = str(caller_dir)
    env["SHIZHI_OFFLINE"] = "1"
    env["SHIZHI_KEEP_CWD"] = "1"
    env["DATABASE_URL"] = f"sqlite:///{work_dir / 'offline.db'}"
    env["NOTE_OUTPUT_DIR"] = str(work_dir / "note_results")
    env["NOTE_STYLES_CONFIG_PATH"] = str(work_dir / "config" / "note_styles.json")
    env["SHIZHI_AUDIT_FILE"] = str(work_dir / "agent_audit.jsonl")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(BACKEND_ROOT), env.get("PYTHONPATH")]))

    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=work_dir,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr


def test_transcribe_merges_hotwords_writes_srt_and_keeps_json_stdout_pure(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SHIZHI_KEEP_CWD", "1")
    monkeypatch.setenv("SHIZHI_AUDIT_FILE", str(tmp_path / "tr_audit.jsonl"))

    audio_file = tmp_path / "clip.m4a"
    audio_file.write_bytes(b"fake-audio")
    captured: Dict[str, Any] = {}

    class DummyTranscriber:
        def __init__(self, device="cuda", hotwords=""):
            self.device = "cuda:0"
            captured["init_hotwords"] = hotwords

        def transcript(self, file_path: str, hotwords=None):
            # Simulate noisy FunASR stdout print; CLI MUST divert it to stderr!
            print("NOISY_FUNASR_PROGRESS_BANNER_SHOULD_NOT_BREAK_JSON")
            captured["file_path"] = file_path
            captured["call_hotwords"] = hotwords
            return TranscriptResult(
                language="zh",
                full_text="你好，欢迎使用拾知小屋。",
                segments=[
                    TranscriptSegment(start=0.5, end=2.25, text="你好，"),
                    TranscriptSegment(start=2.25, end=5.0, text="欢迎使用拾知小屋。"),
                ],
                raw={"device": "cuda:0", "cached": False},
            )

    import app.services.transcriber_config_manager as tcm
    import app.transcriber.funasr_transcriber as ft

    monkeypatch.setattr(tcm.TranscriberConfigManager, "get_hotwords", lambda self: "拾知小屋")
    monkeypatch.setattr(ft, "FunASRTranscriber", DummyTranscriber)

    client = ShizhiClient(caller_cwd=tmp_path)
    rc = cli_main(
        ["transcribe", "clip.m4a", "--hotwords", "FunASR 拾知小屋", "--srt", "out.srt", "--out", "out.txt", "--json"],
        client=client,
    )
    assert rc == 0
    captured_io = capsys.readouterr()
    assert "NOISY_FUNASR_PROGRESS_BANNER" not in captured_io.out
    assert "NOISY_FUNASR_PROGRESS_BANNER" in captured_io.err

    payload = json.loads(captured_io.out)
    assert payload["language"] == "zh"
    assert payload["full_text"] == "你好，欢迎使用拾知小屋。"
    assert len(payload["segments"]) == 2
    assert payload["hotwords"] == "拾知小屋 FunASR"
    assert captured["call_hotwords"] == "拾知小屋 FunASR"
    assert (tmp_path / "out.srt").is_file()
    srt_text = (tmp_path / "out.srt").read_text(encoding="utf-8")
    assert "00:00:00,500 --> 00:00:02,250" in srt_text
    assert (tmp_path / "out.txt").read_text(encoding="utf-8").strip() == "你好，欢迎使用拾知小屋。"


# ---------------------------------------------------------------------------
# 5. Stdio MCP Server Tests (BOTH Newline JSON-RPC & Content-Length LSP)
# ---------------------------------------------------------------------------


def _make_stub_client(tmp_path: Path) -> ShizhiClient:
    client = ShizhiClient(caller_cwd=tmp_path)
    client.get_status = lambda: {  # type: ignore[method-assign]
        "mode": "offline",
        "cli_installed": True,
        "delete_disabled": True,
        "secrets_protected": True,
        "api_key": "sk-must-be-scrubbed-12345",
    }
    client.list_notes = lambda **kw: {  # type: ignore[method-assign]
        "mode": "offline",
        "items": [{"id": "n1", "title": "测试笔记"}],
        "total": 1,
    }
    return client


def test_mcp_server_newline_jsonrpc_and_zero_delete_tools(tmp_path, monkeypatch):
    audit_file = tmp_path / "mcp_audit.jsonl"
    monkeypatch.setenv("SHIZHI_AUDIT_FILE", str(audit_file))
    monkeypatch.setenv("SHIZHI_KEEP_CWD", "1")

    server = ShizhiMCPServer(client=_make_stub_client(tmp_path))
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "shizhi_status", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "shizhi_list", "arguments": {"limit": 5}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "shizhi_delete_note", "arguments": {}}},
    ]
    raw_in = io.BytesIO(("\n".join(json.dumps(r) for r in requests) + "\n").encode("utf-8"))
    raw_out = io.BytesIO()

    server.serve(raw_in, raw_out)
    lines = [json.loads(line) for line in raw_out.getvalue().decode("utf-8").splitlines() if line.strip()]
    # notifications/initialized produces NO response -> 6 responses total
    assert [m["id"] for m in lines] == [1, 2, 3, 4, 5, 6]

    assert lines[0]["result"]["protocolVersion"] == "2024-11-05"
    assert lines[0]["result"]["serverInfo"]["name"] == "mozhou"
    assert lines[1]["result"] == {}

    tools = lines[2]["result"]["tools"]
    tool_names = [t["name"] for t in tools]
    assert len(tool_names) == len(TOOL_DEFINITIONS) == 17
    for name in tool_names:
        low = name.lower()
        assert "delete" not in low and "clean" not in low and "remove" not in low and "purge" not in low

    # shizhi_status call scrubbed secret api_key
    status_call = lines[3]["result"]
    assert status_call["isError"] is False
    status_text = status_call["content"][0]["text"]
    assert "sk-must-be-scrubbed-12345" not in status_text
    assert json.loads(status_text)["delete_disabled"] is True

    # shizhi_list call succeeded
    list_call = lines[4]["result"]
    assert list_call["isError"] is False
    assert json.loads(list_call["content"][0]["text"])["total"] == 1

    # Disallowed delete tool returns isError=True
    del_call = lines[5]["result"]
    assert del_call["isError"] is True

    # Audit log recorded MCP calls
    events = agent_audit.list_events(limit=10, audit_file=audit_file)
    assert len(events) == 3
    assert all(e["source"] == "mcp" for e in events)
    assert events[0]["action"] == "shizhi_delete_note" and events[0]["status"] == "error"
    assert events[1]["action"] == "shizhi_list" and events[1]["status"] == "ok"


def test_mcp_server_content_length_lsp_framing(tmp_path, monkeypatch):
    audit_file = tmp_path / "mcp_lsp_audit.jsonl"
    monkeypatch.setenv("SHIZHI_AUDIT_FILE", str(audit_file))
    monkeypatch.setenv("SHIZHI_KEEP_CWD", "1")

    def frame(obj: Dict[str, Any]) -> bytes:
        body = json.dumps(obj).encode("utf-8")
        return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body

    raw_in = io.BytesIO(
        frame({"jsonrpc": "2.0", "id": "init-1", "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
        + frame({"jsonrpc": "2.0", "id": "call-1", "method": "tools/call", "params": {"name": "shizhi_list", "arguments": {}}})
    )
    raw_out = io.BytesIO()

    server = ShizhiMCPServer(client=_make_stub_client(tmp_path))
    server.serve(raw_in, raw_out)

    # Parse back with LSP framing reader
    out_buf = io.BytesIO(raw_out.getvalue())
    m1 = ShizhiMCPServer.read_message(out_buf)
    m2 = ShizhiMCPServer.read_message(out_buf)
    assert m1 is not None and m1[1] == "lsp"
    assert m1[0]["id"] == "init-1"
    assert m1[0]["result"]["protocolVersion"] == "2025-03-26"
    assert m2 is not None and m2[1] == "lsp"
    assert m2[0]["id"] == "call-1"
    assert m2[0]["result"]["isError"] is False
