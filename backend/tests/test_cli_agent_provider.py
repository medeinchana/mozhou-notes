"""Comprehensive backend unit tests for keyless local CLI Agent providers (`agy` / `codex`)."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.cli.client import _select_provider_and_model, _strip_provider_secrets
from app.db import provider_dao
from app.db.engine import Base
from app.db.models.models import Model as DbModel
from app.db.models.providers import Provider as DbProvider
from app.exceptions.provider import ProviderError
from app.gpt import cli_agent_provider as cap
from app.gpt.cli_agent_provider import (
    CliAgentClient,
    CliAgentProvider,
    DEFAULT_AGY_MODELS,
    clear_cli_model_cache,
    get_cli_agent_status,
    is_cli_agent_provider,
    is_keyless_provider,
    list_cli_agent_models,
    read_codex_configured_model,
    resolve_cli_binary,
    resolve_cli_kind,
)
from app.gpt.gpt_factory import GPTFactory
from app.models.gpt_model import GPTSource
from app.models.model_config import ModelConfig
from app.models.transcriber_model import TranscriptSegment
from app.services import chat_service, chat_tools, note as note_service, visual_analysis, visual_scout
from app.services.model import ModelService
from app.services.provider import ProviderService
from app.services.visual_config_manager import VisualConfigManager


def _tiny_jpeg_data_url() -> str:
    im = Image.new("RGB", (32, 24), (20, 90, 160))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


class _FakePipe:
    def __init__(self, initial: bytes = b"") -> None:
        self._buf = io.BytesIO(initial)
        self.written = bytearray()
        self.closed = False

    def write(self, data: bytes) -> int:
        self.written.extend(data)
        return len(data)

    def flush(self) -> None:
        return None

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def readline(self) -> bytes:
        return self._buf.readline()

    def close(self) -> None:
        self.closed = True


class _FakePopen:
    def __init__(
        self,
        *,
        stdout_bytes: bytes = b"",
        stderr_bytes: bytes = b"",
        returncode: int = 0,
        on_start=None,
    ) -> None:
        self.stdin = _FakePipe()
        self.stdout = _FakePipe(stdout_bytes)
        self.stderr = _FakePipe(stderr_bytes)
        self.returncode = returncode
        self._polled = False
        self.killed = False
        if on_start:
            on_start(self)

    def poll(self):
        return self.returncode if self._polled else None

    def wait(self, timeout=None):
        self._polled = True
        return self.returncode

    def kill(self):
        self.killed = True
        self._polled = True


# ---------------------------------------------------------------------------
# 1. Detection, binary discovery & status metadata
# ---------------------------------------------------------------------------

def test_provider_detection_and_keyless_helpers():
    assert resolve_cli_kind("agy") == "agy"
    assert resolve_cli_kind("cli://agy") == "agy"
    assert resolve_cli_kind("Antigravity (AGY)") == "agy"
    assert resolve_cli_kind("codex") == "codex"
    assert resolve_cli_kind("cli://codex") == "codex"
    assert resolve_cli_kind("Codex CLI") == "codex"
    assert resolve_cli_kind("deepseek") is None

    assert is_cli_agent_provider({"id": "agy", "type": "cli-agent", "base_url": "cli://agy"}) is True
    assert is_cli_agent_provider({"id": "custom-1", "type": "cli-agent", "name": "My Codex"}) is True
    assert is_cli_agent_provider(
        ModelConfig(name="AGY", provider="cli-agent", api_key="", base_url="cli://agy", model_name="agy-default", provider_id="agy")
    ) is True
    assert is_cli_agent_provider({"id": "openai", "type": "built-in", "base_url": "https://api.openai.com/v1"}) is False

    assert is_keyless_provider("agy") is True
    assert is_keyless_provider("codex") is True
    assert is_keyless_provider("ollama") is True
    assert is_keyless_provider({"id": "ollama", "name": "ollama"}) is True
    assert is_keyless_provider({"id": "deepseek", "name": "DeepSeek"}) is False


def test_resolve_cli_binary_windows_fallbacks_and_status(tmp_path, monkeypatch):
    monkeypatch.setattr(cap.shutil, "which", lambda name: None)
    local_app = tmp_path / "LocalAppData"
    app_data = tmp_path / "AppData"
    agy_exe = local_app / "agy" / "bin" / "agy.exe"
    codex_cmd = app_data / "npm" / "codex.cmd"
    agy_exe.parent.mkdir(parents=True, exist_ok=True)
    codex_cmd.parent.mkdir(parents=True, exist_ok=True)
    agy_exe.write_bytes(b"exe")
    codex_cmd.write_text("@echo off\n", encoding="utf-8")

    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("APPDATA", str(app_data))
    monkeypatch.setattr(cap.Path, "home", classmethod(lambda cls: tmp_path / "home"))

    assert Path(resolve_cli_binary("agy")) == agy_exe
    assert Path(resolve_cli_binary("codex")) == codex_cmd

    st_agy = get_cli_agent_status("agy")
    assert st_agy["cli_available"] is True
    assert st_agy["cli_path"] == str(agy_exe)
    assert st_agy["cli_command"] == "agy"
    assert "免 API Key" in st_agy["cli_hint"]

    # Missing binary status
    agy_exe.unlink()
    st_missing = get_cli_agent_status("agy")
    assert st_missing["cli_available"] is False
    assert st_missing["cli_path"] == ""
    assert "未检测到" in st_missing["cli_hint"]


# ---------------------------------------------------------------------------
# 2. Antigravity (`agy`) execution: sync, streaming, multimodal, errors, models
# ---------------------------------------------------------------------------

def test_agy_non_streaming_and_model_flag_and_no_bom(monkeypatch):
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: "C:/fake/agy.exe" if k == "agy" else None)
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["cwd"] = kwargs["cwd"]
        captured["input"] = kwargs["input"]
        out_lines = [
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Hel"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "lo"}}),
            json.dumps({"event": "result", "result": {"status": "OK", "response": "Hello from AGY"}}),
        ]
        return SimpleNamespace(
            returncode=0,
            stdout=("\n".join(out_lines) + "\n").encode("utf-8"),
            stderr=b"",
        )

    monkeypatch.setattr(cap.subprocess, "run", fake_run)

    client = CliAgentClient("agy", default_model="agy-default")
    resp = client.chat.completions.create(
        model="agy-default",
        messages=[{"role": "user", "content": "总结这段课程"}],
        temperature=0.7,
    )
    assert resp.choices[0].message.content == "Hello from AGY"
    assert resp.choices[0].message.tool_calls is None
    assert "--model" not in captured["cmd"]
    assert "--disable-slash-commands" in captured["cmd"]
    assert "--sandbox" in captured["cmd"]
    assert "--input-format" in captured["cmd"] and "stream-json" in captured["cmd"]
    assert not captured["input"].startswith(b"\xef\xbb\xbf")  # strictly NO UTF-8 BOM
    payload = json.loads(captured["input"].decode("utf-8"))
    assert payload == {"event": "user", "message": {"role": "user", "content": "总结这段课程"}}
    # Tempdir cleaned up after execution
    assert not Path(captured["cwd"]).exists()

    # Explicit non-default model passes `--model`
    resp2 = client.chat.completions.create(
        model="gemini-4-carbon-medium",
        messages=[{"role": "user", "content": "hi"}],
    )
    assert resp2.choices[0].message.content == "Hello from AGY"
    idx = captured["cmd"].index("--model")
    assert captured["cmd"][idx + 1] == "gemini-4-carbon-medium"


def test_agy_streaming_ndjson_and_beta_context(monkeypatch):
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: "C:/fake/agy.exe" if k == "agy" else None)

    ndjson = "\n".join(
        [
            "not-json-noise",
            json.dumps({"event": "step_update", "step_update": {"step_type": "thinking", "text_delta": "ignore"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "第一段"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "第二段"}}),
            json.dumps({"event": "result", "result": {"status": "OK", "response": "第一段第二段"}}),
        ]
    ).encode("utf-8")

    monkeypatch.setattr(cap.subprocess, "Popen", lambda cmd, **kw: _FakePopen(stdout_bytes=ndjson))

    client = CliAgentClient("agy")
    deltas = []
    with client.chat.completions.create(
        model="agy-default",
        messages=[
            {"role": "system", "content": "你是助教"},
            {"role": "user", "content": "解释梯度"},
        ],
        stream=True,
    ) as stream:
        for chunk in stream:
            assert chunk.choices[0].delta.tool_calls is None
            deltas.append(chunk.choices[0].delta.content)
    assert deltas == ["第一段", "第二段"]

    # Also verify beta.chat.completions.stream().get_final_completion()
    monkeypatch.setattr(cap.subprocess, "Popen", lambda cmd, **kw: _FakePopen(stdout_bytes=ndjson))
    with client.beta.chat.completions.stream(
        model="agy-default",
        messages=[{"role": "user", "content": "解释梯度"}],
    ) as beta_stream:
        final = beta_stream.get_final_completion()
    assert final.choices[0].message.content == "第一段第二段"


def test_agy_multimodal_images_and_error_handling(tmp_path, monkeypatch):
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: "C:/fake/agy.exe" if k == "agy" else None)

    local_img = tmp_path / "slide.png"
    Image.new("RGB", (20, 20), (255, 0, 0)).save(local_img, format="PNG")

    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["cwd"] = Path(kwargs["cwd"])
        seen["payload"] = json.loads(kwargs["input"].decode("utf-8"))
        # Verify decoded + copied images exist in tmpdir during execution!
        seen["files_in_tmpdir"] = sorted(p.name for p in seen["cwd"].iterdir())
        return SimpleNamespace(
            returncode=0,
            stdout=(json.dumps({"event": "result", "result": {"status": "OK", "response": '{"notes":[]}'}}) + "\n").encode("utf-8"),
            stderr=b"",
        )

    monkeypatch.setattr(cap.subprocess, "run", fake_run)

    client = CliAgentClient("agy")
    resp = client.chat.completions.create(
        model="gemini-4-neon-high",
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "分析这两张拼图"},
                    {"type": "image_url", "image_url": {"url": _tiny_jpeg_data_url(), "detail": "high"}},
                    {"type": "image_url", "image_url": {"url": str(local_img)}},
                ],
            }
        ],
    )
    assert resp.choices[0].message.content == '{"notes":[]}'
    add_dir_idx = seen["cmd"].index("--add-dir")
    assert Path(seen["cmd"][add_dir_idx + 1]) == seen["cwd"]
    assert seen["files_in_tmpdir"] == ["image_01.jpg", "image_02.png"]
    prompt_text = seen["payload"]["message"]["content"]
    assert "view_file" in prompt_text
    assert "image_01.jpg" in prompt_text and "image_02.png" in prompt_text

    # Error event in AGY result raises RuntimeError
    def fake_err_run(cmd, **kwargs):
        err_line = json.dumps({"event": "result", "result": {"status": "ERROR", "error": "quota exceeded"}})
        return SimpleNamespace(returncode=0, stdout=(err_line + "\n").encode("utf-8"), stderr=b"")

    monkeypatch.setattr(cap.subprocess, "run", fake_err_run)
    with pytest.raises(RuntimeError, match="quota exceeded"):
        client.chat.completions.create(model="agy-default", messages=[{"role": "user", "content": "hi"}])


def test_agy_models_parsing_cache_and_fallback(monkeypatch):
    clear_cli_model_cache()
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: "C:/fake/agy.exe" if k == "agy" else None)

    calls = {"n": 0}

    def fake_run(cmd, **kwargs):
        calls["n"] += 1
        assert cmd == ["C:/fake/agy.exe", "models"]
        out = (
            "Fetching available models...\n"
            "gemini-4-neon-high\tGemini 4 Neon (High)\n"
            "claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)\n"
            "gemini-4-neon-high\tDuplicate\n"
        )
        return SimpleNamespace(returncode=0, stdout=out.encode("utf-8"), stderr=b"")

    monkeypatch.setattr(cap.subprocess, "run", fake_run)
    models = list_cli_agent_models("agy")
    assert models == ["agy-default", "gemini-4-neon-high", "claude-sonnet-5-5-medium"]
    # Second call hits 60s TTL cache
    assert list_cli_agent_models("agy") == models
    assert calls["n"] == 1

    # Error fallback
    clear_cli_model_cache()
    monkeypatch.setattr(cap.subprocess, "run", Mock(side_effect=OSError("boom")))
    assert list_cli_agent_models("agy") == DEFAULT_AGY_MODELS


# ---------------------------------------------------------------------------
# 3. Codex (`codex`) execution: sync, -i images, JSONL streaming, config.toml
# ---------------------------------------------------------------------------

def test_codex_non_streaming_and_images_and_error(tmp_path, monkeypatch):
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: "C:/fake/codex.cmd" if k == "codex" else None)
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["stdin"] = kwargs["input"].decode("utf-8")
        out_idx = cmd.index("-o")
        out_path = Path(cmd[out_idx + 1])
        out_path.write_text("Codex 最终回复", encoding="utf-8")
        # Check -i image exists in tmpdir
        i_idx = cmd.index("-i")
        seen["img_exists"] = Path(cmd[i_idx + 1]).is_file()
        return SimpleNamespace(returncode=0, stdout=b"noisy stdout", stderr=b"")

    monkeypatch.setattr(cap.subprocess, "run", fake_run)

    client = CliAgentClient("codex", default_model="gpt-5.4")
    resp = client.chat.completions.create(
        model="gpt-5.4",
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "看图回答"},
                    {"type": "image_url", "image_url": {"url": _tiny_jpeg_data_url()}},
                ],
            }
        ],
    )
    assert resp.choices[0].message.content == "Codex 最终回复"
    assert seen["img_exists"] is True
    assert seen["cmd"][:6] == [
        "C:/fake/codex.cmd",
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
    ]
    assert "-m" in seen["cmd"] and seen["cmd"][seen["cmd"].index("-m") + 1] == "gpt-5.4"
    assert seen["cmd"][-1] == "-"
    assert seen["stdin"] == "看图回答"

    # Non-zero exit raises actionable error
    monkeypatch.setattr(
        cap.subprocess,
        "run",
        lambda cmd, **kw: SimpleNamespace(returncode=1, stdout=b"", stderr=b"not logged in"),
    )
    with pytest.raises(RuntimeError, match="not logged in"):
        client.chat.completions.create(model="codex-default", messages=[{"role": "user", "content": "hi"}])


def test_codex_jsonl_streaming_dedupes_incremental_updates(monkeypatch):
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: "C:/fake/codex.cmd" if k == "codex" else None)

    jsonl = "\n".join(
        [
            json.dumps({"type": "thread.started", "thread_id": "t1"}),
            json.dumps({"type": "item.updated", "item": {"id": "m1", "type": "agent_message", "text": "核心结论："}}),
            json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "核心结论：链式法则"}}),
        ]
    ).encode("utf-8")

    captured_cmd = []

    def fake_popen(cmd, **kw):
        captured_cmd.extend(cmd)
        return _FakePopen(stdout_bytes=jsonl)

    monkeypatch.setattr(cap.subprocess, "Popen", fake_popen)

    client = CliAgentClient("codex")
    chunks = list(
        client.chat.completions.create(
            model="codex-default",
            messages=[{"role": "user", "content": "一句话总结"}],
            stream=True,
        )
    )
    assert "--json" in captured_cmd
    assert "-m" not in captured_cmd  # codex-default omits -m
    assert [c.choices[0].delta.content for c in chunks] == ["核心结论：", "链式法则"]


def test_codex_config_toml_reads_only_top_level_model_without_secrets(tmp_path, monkeypatch):
    cfg = tmp_path / ".codex" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        '# comment\n'
        'model = "gpt-5.4-codex"\n'
        'api_key = "sk-SUPER-SECRET-NEVER-READ"\n'
        '\n'
        '[profiles.alt]\n'
        'model = "nested-should-be-ignored"\n',
        encoding="utf-8",
    )
    assert read_codex_configured_model(cfg) == "gpt-5.4-codex"

    monkeypatch.setattr(cap.Path, "home", classmethod(lambda cls: tmp_path))
    models = list_cli_agent_models("codex")
    assert models == ["codex-default", "gpt-5.4-codex", "gpt-5.4", "gpt-5.3-codex", "o3"]
    assert "sk-SUPER-SECRET" not in json.dumps(models)


# ---------------------------------------------------------------------------
# 4. GPTFactory + UniversalGPT + DB Seeding + ProviderService + ModelService
# ---------------------------------------------------------------------------

def test_gpt_factory_routes_cli_agents_and_summarizes(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "notes"))
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: f"C:/fake/{k}.exe")
    monkeypatch.setattr(
        cap,
        "_run_agy_sync",
        lambda *, messages, model, timeout: "# AGY 生成的学习笔记\n\n核心内容。",
    )

    cfg = ModelConfig(
        name="Antigravity (AGY)",
        provider="cli-agent",
        api_key="",
        base_url="cli://agy",
        model_name="agy-default",
        provider_id="agy",
    )
    gpt = GPTFactory.from_config(cfg)
    assert getattr(gpt.client, "_is_cli_agent", False) is True
    assert gpt.client.cli_kind == "agy"

    md = gpt.summarize(
        GPTSource(
            title="微积分基础",
            segment=[TranscriptSegment(start=0.0, end=5.0, text="导数是函数变化率的极限。")],
            tags=["数学"],
            style="detailed",
        )
    )
    assert "AGY 生成的学习笔记" in md


def test_seed_default_providers_upgrades_existing_db_idempotently(tmp_path, monkeypatch):
    db_path = tmp_path / "test_cli_seed.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)

    def fake_get_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    monkeypatch.setattr(provider_dao, "get_db", fake_get_db)
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: "C:/fake/agy.exe" if k == "agy" else None)

    # Pre-populate existing DB with only DeepSeek (simulating upgrade of existing user DB)
    with SessionLocal() as s:
        s.add(
            DbProvider(
                id="deepseek",
                name="DeepSeek",
                logo="DeepSeek",
                type="built-in",
                api_key="sk-existing",
                base_url="https://api.deepseek.com",
                enabled=1,
            )
        )
        s.commit()

    provider_dao.seed_default_providers()

    with SessionLocal() as s:
        ids = {p.id for p in s.query(DbProvider).all()}
        assert {"deepseek", "agy", "codex"}.issubset(ids)
        agy_models = [m.model_name for m in s.query(DbModel).filter_by(provider_id="agy").all()]
        codex_models = [m.model_name for m in s.query(DbModel).filter_by(provider_id="codex").all()]
        # AGY binary detected -> starter models seeded; Codex missing -> 0 models seeded
        assert agy_models == ["agy-default", "gemini-4-carbon-medium", "gemini-4-neon-high", "claude-sonnet-5-5-medium"]
        assert codex_models == []

        # User disables agy; re-running seed preserves enabled=0 and doesn't duplicate models
        agy_row = s.query(DbProvider).filter_by(id="agy").first()
        agy_row.enabled = 0
        s.commit()

    provider_dao.seed_default_providers()

    with SessionLocal() as s:
        agy_row = s.query(DbProvider).filter_by(id="agy").first()
        assert agy_row.enabled == 0
        assert s.query(DbModel).filter_by(provider_id="agy").count() == 4
        serialized = ProviderService.serialize_provider_safe(agy_row)
        assert serialized["cli_available"] is True
        assert serialized["cli_path"] == "C:/fake/agy.exe"
        assert serialized["cli_command"] == "agy"


def test_model_service_list_and_connect_test_keyless(monkeypatch):
    monkeypatch.setattr(
        ProviderService,
        "get_provider_by_id",
        staticmethod(
            lambda pid: {
                "id": pid,
                "name": "Antigravity (AGY)" if pid == "agy" else "Codex CLI",
                "type": "cli-agent",
                "base_url": f"cli://{pid}",
                "api_key": "",
                "enabled": 1,
            }
            if pid in ("agy", "codex")
            else None
        ),
    )
    monkeypatch.setattr(ModelService, "get_enabled_models_by_provider", staticmethod(lambda pid: []))
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: f"C:/fake/{k}.exe")
    monkeypatch.setattr("app.services.model.list_cli_agent_models", lambda k: [f"{k}-default", f"{k}-pro"])

    res = ModelService.get_all_models_by_id("agy")
    assert [m["id"] for m in res["models"]] == ["agy-default", "agy-pro"]

    # connect_test succeeds with empty api_key
    monkeypatch.setattr(cap, "_run_agy_sync", lambda *, messages, model, timeout: "OK")
    monkeypatch.setattr(cap, "_run_codex_sync", lambda *, messages, model, timeout: "OK")
    assert ModelService.connect_test("agy") is True
    assert ModelService.connect_test("codex", model="gpt-5.4") is True

    # Missing binary raises ProviderError
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: None)
    with pytest.raises(ProviderError):
        ModelService.connect_test("agy")


# ---------------------------------------------------------------------------
# 5. Note rewrite, RAG chat (sync + SSE), and Visual Analysis with CLI agents
# ---------------------------------------------------------------------------

def test_rewrite_llm_resolver_accepts_keyless_cli_and_ollama(tmp_path, monkeypatch):
    monkeypatch.setattr(note_service, "NOTE_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(
        note_service.ProviderService,
        "get_all_providers",
        staticmethod(
            lambda: [
                {"id": "codex", "name": "Codex CLI", "type": "cli-agent", "base_url": "cli://codex", "api_key": "", "enabled": 1, "cli_available": False},
                {"id": "agy", "name": "Antigravity (AGY)", "type": "cli-agent", "base_url": "cli://agy", "api_key": "", "enabled": 1, "cli_available": True},
            ]
        ),
    )
    monkeypatch.setattr(
        "app.services.model.ModelService.get_all_models",
        staticmethod(
            lambda: [
                {"id": 1, "provider_id": "codex", "model_name": "codex-default"},
                {"id": 2, "provider_id": "agy", "model_name": "agy-default"},
            ]
        ),
    )
    pid, mname = note_service._resolve_rewrite_llm("t1", None, None)
    assert (pid, mname) == ("agy", "agy-default")

    # Ollama without API key is also usable
    monkeypatch.setattr(
        note_service.ProviderService,
        "get_all_providers",
        staticmethod(lambda: [{"id": "ollama", "name": "ollama", "type": "built-in", "base_url": "http://127.0.0.1:11434/v1", "api_key": "", "enabled": 1}]),
    )
    monkeypatch.setattr(
        "app.services.model.ModelService.get_all_models",
        staticmethod(lambda: [{"id": 1, "provider_id": "ollama", "model_name": "qwen2.5"}]),
    )
    assert note_service._resolve_rewrite_llm("t1", None, None) == ("ollama", "qwen2.5")


def test_chat_service_sync_and_stream_with_cli_agent(tmp_path, monkeypatch):
    note_dir = tmp_path / "notes"
    note_dir.mkdir()
    (note_dir / "task-chat.json").write_text(
        json.dumps(
            {
                "markdown": "## 核心概念\n\n傅里叶变换把时域信号映射到频域。",
                "audio_meta": {"title": "信号与系统"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(chat_tools, "NOTE_OUTPUT_DIR", str(note_dir))
    monkeypatch.setattr(
        chat_service.VectorStoreManager,
        "__init__",
        lambda self: None,
    )
    monkeypatch.setattr(
        chat_service.VectorStoreManager,
        "query",
        lambda self, tid, q, n_results=6: [],
    )
    monkeypatch.setattr(
        chat_service.ProviderService,
        "get_provider_by_id",
        staticmethod(
            lambda pid: {
                "id": "agy",
                "name": "Antigravity (AGY)",
                "type": "cli-agent",
                "base_url": "cli://agy",
                "api_key": "",
                "enabled": 1,
            }
        ),
    )
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: "C:/fake/agy.exe")

    captured_messages = []

    def fake_sync(*, messages, model, timeout):
        captured_messages.append(messages)
        return "结论：傅里叶变换将时域映射到频域。[来源: 笔记 · 核心概念]"

    monkeypatch.setattr(cap, "_run_agy_sync", fake_sync)

    res = chat_service.chat("task-chat", "傅里叶变换有什么用？", [], "agy", "agy-default")
    assert "傅里叶变换" in res["answer"]
    # Sparse RAG supplemented with note excerpt & CLI system prompt does not ask for OpenAI tools
    sys_content = captured_messages[0][0]["content"]
    assert "信号与系统" in sys_content
    assert "lookup_transcript" not in sys_content

    # Stream chat yields sources -> token(s) -> done
    def fake_stream(*, messages, model, timeout):
        yield "结论："
        yield "映射频域。"

    monkeypatch.setattr(cap, "_iter_agy_events", fake_stream)
    events = list(chat_service.stream_chat("task-chat", "讲重点", [], "agy", "agy-default"))
    joined = "".join(events)
    assert "event: sources" in joined
    assert '"delta": "结论："' in joined
    assert '"delta": "映射频域。"' in joined
    assert '"answer": "结论：映射频域。"' in joined


def test_visual_analysis_configuration_and_contact_sheets_with_cli_agent(tmp_path, monkeypatch):
    from app.services import model as model_svc
    from app.services import provider as provider_svc

    monkeypatch.setattr(visual_analysis, "get_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(visual_scout, "find_media_tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.delenv("LONGCAT_API_KEY", raising=False)
    monkeypatch.setattr("app.services.visual_config_manager._read_windows_hkcu_env", lambda _: "")

    cfg_path = tmp_path / "visual.json"
    monkeypatch.setattr(visual_analysis, "VisualConfigManager", lambda: VisualConfigManager(filepath=cfg_path))
    monkeypatch.setattr(
        provider_svc.ProviderService,
        "get_provider_by_id",
        staticmethod(
            lambda pid: {
                "id": "codex",
                "name": "Codex CLI",
                "type": "cli-agent",
                "base_url": "cli://codex",
                "api_key": "",
                "enabled": 1,
                "cli_available": True,
            }
            if pid == "codex"
            else None
        ),
    )
    monkeypatch.setattr(
        provider_svc.ProviderService,
        "get_all_providers",
        staticmethod(
            lambda: [
                {
                    "id": "codex",
                    "name": "Codex CLI",
                    "type": "cli-agent",
                    "base_url": "cli://codex",
                    "api_key": "",
                    "enabled": 1,
                    "cli_available": True,
                }
            ]
        ),
    )
    monkeypatch.setattr(
        model_svc.ModelService,
        "get_all_models",
        staticmethod(lambda: [{"id": 1, "provider_id": "codex", "model_name": "codex-default"}]),
    )
    monkeypatch.setattr(
        model_svc.ModelService,
        "get_enabled_models_by_provider",
        staticmethod(lambda pid: [{"id": 1, "model_name": "codex-default"}]),
    )

    # Save codex explicitly & verify configuration() reports keyframes ready WITHOUT api_key
    mgr = VisualConfigManager(filepath=cfg_path)
    mgr.update_config(provider_id="codex", model_name="gpt-5.4")
    vcfg = visual_analysis.configuration()
    assert vcfg["ready"] is True
    assert vcfg["mode_ready"]["keyframes"] is True
    assert vcfg["provider_id"] == "codex"
    assert vcfg["model_name"] == "gpt-5.4"

    # Run keyframes contact-sheet analysis through CliAgentProvider (never build_openai_client!)
    monkeypatch.setattr(
        visual_analysis,
        "build_openai_client",
        Mock(side_effect=AssertionError("CLI Agent 视觉识别不应调用 build_openai_client")),
    )
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: "C:/fake/codex.cmd")

    video = tmp_path / "lesson.mp4"
    video.write_bytes(b"fake-video")

    def fake_scout(video_path: Path, output_dir: Path, **kwargs):
        frames_dir = output_dir / "frames"
        sheets_dir = output_dir / "sheets"
        frames_dir.mkdir(parents=True, exist_ok=True)
        sheets_dir.mkdir(parents=True, exist_ok=True)
        fp = frames_dir / "kf-0001-000001000.jpg"
        Image.new("RGB", (160, 90), (240, 240, 240)).save(fp, format="JPEG")
        frames = [
            {
                "id": "kf-0001",
                "index": 1,
                "timestamp_ms": 1000,
                "timestamp_seconds": 1.0,
                "timestamp_label": "00:01",
                "path": str(fp),
                "rel_path": "frames/kf-0001-000001000.jpg",
            }
        ]
        sheets = visual_scout.build_contact_sheets(frames, sheets_dir, output_dir)
        return {
            "duration_seconds": 10.0,
            "candidate_count": 2,
            "selected_count": 1,
            "sheet_count": len(sheets),
            "max_frames": 10,
            "stats": {"blank_dropped": 0, "blur_dropped": 0, "static_dropped": 0, "talking_head_downweighted": 0},
            "frames": frames,
            "sheets": sheets,
        }

    monkeypatch.setattr(visual_scout, "scout_video", fake_scout)

    codex_seen = {}

    def fake_codex_run(cmd, **kwargs):
        codex_seen["cmd"] = cmd
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text(
            json.dumps(
                {
                    "notes": [
                        {
                            "index": 1,
                            "timestamp_ms": 1000,
                            "visible_facts": ["白板展示二次函数图像"],
                            "screen_text": ["y = ax^2 + bx + c"],
                            "actions": [],
                            "shot_notes": ["板书特写"],
                            "inferences": [],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(cap.subprocess, "run", fake_codex_run)

    result = visual_analysis.analyze(video, "cli-vision-task")
    assert result["status"] == "done"
    assert result["provider_id"] == "codex"
    assert result["model"] == "gpt-5.4"
    assert "y = ax^2 + bx + c" in result["markdown"]
    assert "-i" in codex_seen["cmd"]


# ---------------------------------------------------------------------------
# 6. `shizhi` CLI model selection for `agy` & `codex`
# ---------------------------------------------------------------------------

def test_shizhi_cli_selects_agy_and_codex_without_api_keys():
    providers = [
        {"id": "deepseek", "name": "DeepSeek", "type": "built-in", "enabled": 1, "api_key": ""},
        {
            "id": "agy",
            "name": "Antigravity (AGY)",
            "type": "cli-agent",
            "base_url": "cli://agy",
            "enabled": 1,
            "api_key": "",
            "cli_available": True,
        },
        {
            "id": "codex",
            "name": "Codex CLI",
            "type": "cli-agent",
            "base_url": "cli://codex",
            "enabled": 1,
            "api_key": "",
            "cli_available": True,
        },
    ]
    models = [
        {"provider_id": "deepseek", "model_name": "deepseek-v4.1-flash"},
        {"provider_id": "agy", "model_name": "agy-default"},
        {"provider_id": "agy", "model_name": "gemini-4-carbon-medium"},
        {"provider_id": "codex", "model_name": "codex-default"},
    ]

    stripped = _strip_provider_secrets(providers[1])
    assert stripped["is_cli_agent"] is True
    assert stripped["cli_available"] is True
    assert "api_key" not in stripped

    # Explicit shorthands & provider:model syntax
    assert _select_provider_and_model(models, providers, "agy") == ("agy", "agy-default")
    assert _select_provider_and_model(models, providers, "codex") == ("codex", "codex-default")
    assert _select_provider_and_model(models, providers, "agy:gemini-4-carbon-medium") == ("agy", "gemini-4-carbon-medium")
    assert _select_provider_and_model(models, providers, "codex:gpt-5.4") == ("codex", "gpt-5.4")

    # When DeepSeek has NO API key, ready_models skips DeepSeek and auto-selects keyless ready AGY!
    assert _select_provider_and_model(models, providers) == ("agy", "agy-default")

    # When DeepSeek DOES have an API key, default preference for deepseek-v4.1-flash stays intact.
    providers_with_ds_key = [
        {**providers[0], "api_key": "sk-deepseek123456"},
        providers[1],
        providers[2],
    ]
    assert _select_provider_and_model(models, providers_with_ds_key) == ("deepseek", "deepseek-v4.1-flash")


def test_edge_cases_stream_fallbacks_visual_missing_cli_and_router_endpoints(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routers import model as model_router
    from app.routers import provider as provider_router
    from app.services import model as model_svc
    from app.services import provider as provider_svc

    # 1. AGY sync fallback to concatenated text_deltas when result.response is omitted
    monkeypatch.setattr(cap, "resolve_cli_binary", lambda k: f"C:/fake/{k}.exe")
    monkeypatch.setattr(
        cap.subprocess,
        "run",
        lambda cmd, **kw: SimpleNamespace(
            returncode=0,
            stdout=(
                json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "A"}})
                + "\n"
                + json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "B"}})
                + "\n"
                + json.dumps({"event": "result", "result": {"status": "OK"}})
                + "\n"
            ).encode("utf-8"),
            stderr=b"",
        ),
    )
    assert CliAgentClient("agy").chat.completions.create(
        model="agy-default",
        messages=[{"role": "user", "content": "ping"}],
    ).choices[0].message.content == "AB"

    # 2. Codex stream fallback to `-o` out_file when JSONL has no agent_message delta
    def fake_popen_with_outfile(cmd, **kw):
        out_path = Path(cmd[cmd.index("-o") + 1])
        out_path.write_text("from-outfile-fallback", encoding="utf-8")
        return _FakePopen(stdout_bytes=(json.dumps({"type": "turn.completed"}) + "\n").encode("utf-8"))

    monkeypatch.setattr(cap.subprocess, "Popen", fake_popen_with_outfile)
    chunks = list(
        CliAgentClient("codex").chat.completions.create(
            model="codex-default",
            messages=[{"role": "user", "content": "ping"}],
            stream=True,
        )
    )
    assert "".join(c.choices[0].delta.content for c in chunks) == "from-outfile-fallback"

    # 3. VisualConfigManager keeps deepseek-v4.1-flash preference when keyed provider coexists with AGY,
    #    and visual_analysis.configuration() marks keyframes NOT ready when selected CLI is unavailable.
    monkeypatch.setattr(visual_scout, "find_media_tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.delenv("LONGCAT_API_KEY", raising=False)
    monkeypatch.setattr("app.services.visual_config_manager._read_windows_hkcu_env", lambda _: "")
    monkeypatch.setattr(
        provider_svc.ProviderService,
        "get_all_providers",
        staticmethod(
            lambda: [
                {"id": "agy", "name": "Antigravity (AGY)", "type": "cli-agent", "base_url": "cli://agy", "api_key": "", "enabled": 1, "cli_available": True},
                {"id": "deepseek", "name": "DeepSeek", "type": "built-in", "base_url": "https://api.deepseek.com", "api_key": "sk-ds", "enabled": 1},
            ]
        ),
    )
    monkeypatch.setattr(
        model_svc.ModelService,
        "get_all_models",
        staticmethod(
            lambda: [
                {"id": 1, "provider_id": "agy", "model_name": "agy-default"},
                {"id": 2, "provider_id": "deepseek", "model_name": "deepseek-v4.1-flash"},
            ]
        ),
    )
    cfg_path = tmp_path / "visual_edge.json"
    mgr = VisualConfigManager(filepath=cfg_path)
    ep = mgr.resolve_vision_endpoint()
    assert (ep["provider_id"], ep["model_name"]) == ("deepseek", "deepseek-v4.1-flash")

    monkeypatch.setattr(
        VisualConfigManager,
        "resolve_vision_endpoint",
        lambda self: {
            "provider_id": "agy",
            "model_name": "agy-default",
            "api_key": "",
            "base_url": "cli://agy",
            "provider_name": "Antigravity (AGY)",
            "provider_type": "cli-agent",
            "is_cli_agent": True,
            "cli_available": False,
            "source": "config",
        },
    )
    not_ready_cfg = visual_analysis.configuration()
    assert not_ready_cfg["ready"] is False
    assert not_ready_cfg["mode_ready"]["keyframes"] is False

    # 4. FastAPI router contract check (/api/get_all_providers, /api/model_list/agy, /api/connect_test)
    monkeypatch.setattr(
        ProviderService,
        "get_all_providers_safe",
        staticmethod(
            lambda: [
                {
                    "id": "agy",
                    "name": "Antigravity (AGY)",
                    "type": "cli-agent",
                    "enabled": 1,
                    "base_url": "cli://agy",
                    "api_key": "",
                    "cli_available": True,
                    "cli_path": "C:/fake/agy.exe",
                    "cli_command": "agy",
                    "cli_hint": "已检测到本机 Antigravity CLI · 免 API Key 直连",
                }
            ]
        ),
    )
    monkeypatch.setattr(
        ProviderService,
        "get_provider_by_id",
        staticmethod(
            lambda pid: {
                "id": "agy",
                "name": "Antigravity (AGY)",
                "type": "cli-agent",
                "enabled": 1,
                "base_url": "cli://agy",
                "api_key": "",
            }
            if pid == "agy"
            else None
        ),
    )
    monkeypatch.setattr("app.services.model.list_cli_agent_models", lambda k: ["agy-default", "gemini-4-neon-high"])
    monkeypatch.setattr(ModelService, "get_enabled_models_by_provider", staticmethod(lambda pid: []))
    monkeypatch.setattr(CliAgentProvider, "test_connection", staticmethod(lambda kind, model=None: True))

    app = FastAPI()
    app.include_router(provider_router.router, prefix="/api")
    app.include_router(model_router.router, prefix="/api")
    client = TestClient(app)

    r_prov = client.get("/api/get_all_providers").json()
    assert r_prov["code"] == 0
    assert r_prov["data"][0]["cli_available"] is True
    assert r_prov["data"][0]["type"] == "cli-agent"

    r_models = client.get("/api/model_list/agy").json()
    assert r_models["code"] == 0
    assert [m["id"] for m in r_models["data"]["models"]] == ["agy-default", "gemini-4-neon-high"]

    r_test = client.post("/api/connect_test", json={"id": "agy"}).json()
    assert r_test["code"] == 0

