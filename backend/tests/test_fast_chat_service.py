"""针对高速直连问答引擎（Fast Direct-Grounded QA）、高并发 SQLite 会话与缓存配置管理器的单测。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app import create_app
from app.db.engine import Base, apply_sqlite_pragmas, db_session
from app.db.models.note_groups import NoteGroup
from app.services import chat_service, chat_tools, vector_store
from app.services.cookie_manager import CookieConfigManager
from app.services.proxy_config_manager import ProxyConfigManager


def _fake_openai_provider() -> dict:
    return {
        "id": "deepseek",
        "name": "DeepSeek",
        "type": "built-in",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-test-key",
        "enabled": 1,
    }


def _make_fake_gpt(*, sync_handler=None, stream_handler=None):
    calls: list[dict] = []

    class _Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if kwargs.get("stream"):
                return stream_handler(kwargs)
            return sync_handler(kwargs)

    client = SimpleNamespace(
        _is_cli_agent=False,
        chat=SimpleNamespace(completions=_Completions()),
    )
    return SimpleNamespace(client=client, model="deepseek-chat"), calls


def test_app_title_is_mozhou_notes_api():
    app = create_app(lifespan=None)
    assert app.title == "墨舟笔记 API"


def test_sanitize_note_markdown_strips_base64_and_preserves_captions():
    b64_blob = "A" * 40_000
    raw = (
        "## 矩阵求逆\n\n"
        f"![高斯消元板书推导](data:image/png;base64,{b64_blob})\n\n"
        "![关键帧](/media/vision/t1/frames/kf-01.jpg)\n"
    )
    cleaned = chat_tools.sanitize_note_markdown(raw)
    assert len(cleaned) < 300
    assert "高斯消元板书推导" in cleaned
    assert "/media/vision/t1/frames/kf-01.jpg" in cleaned
    assert b64_blob[:64] not in cleaned


def test_fast_direct_chat_single_pass_without_blocking_on_unindexed_chroma(tmp_path, monkeypatch):
    note_dir = tmp_path / "notes"
    note_dir.mkdir()
    b64_blob = "B" * 32_000
    (note_dir / "lecture-1.json").write_text(
        json.dumps(
            {
                "markdown": (
                    "## 拉普拉斯变换定义\n\n"
                    "单边拉普拉斯变换将时域微分方程转化为复频域代数方程。\n\n"
                    f"![复平面收敛域示意图](data:image/jpeg;base64,{b64_blob})"
                ),
                "audio_meta": {
                    "title": "信号与系统第8讲",
                    "duration": 1800,
                    "platform": "bilibili",
                    "raw_info": {"uploader": "王老师"},
                },
                "transcript": {
                    "segments": [
                        {"start": 120.0, "end": 135.0, "text": "开场复习傅里叶变换。"},
                        {"start": 310.0, "end": 328.0, "text": "收敛域 ROC 决定了拉普拉斯逆变换的唯一性。"},
                    ]
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(chat_tools, "NOTE_OUTPUT_DIR", str(note_dir))
    monkeypatch.setattr(vector_store, "NOTE_OUTPUT_DIR", str(note_dir))
    monkeypatch.setattr(vector_store, "VECTOR_DB_DIR", str(tmp_path / "vec"))
    monkeypatch.setattr(
        vector_store,
        "_embed",
        Mock(side_effect=AssertionError("未建索引时绝不能阻塞加载 ONNX 向量模型")),
    )
    monkeypatch.setattr(
        chat_service.ProviderService,
        "get_provider_by_id",
        staticmethod(lambda _pid: _fake_openai_provider()),
    )

    def _sync_reply(kwargs):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="结论：收敛域（ROC）决定逆变换唯一性。[来源: 转写 05:10]",
                        tool_calls=None,
                    ),
                    finish_reason="stop",
                )
            ]
        )

    def _stream_reply(_kwargs):
        for piece in ("结论：", "ROC 决定唯一性。"):
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=piece, tool_calls=None))]
            )

    fake_gpt, calls = _make_fake_gpt(sync_handler=_sync_reply, stream_handler=_stream_reply)
    monkeypatch.setattr(chat_service.GPTFactory, "from_config", staticmethod(lambda _cfg: fake_gpt))

    # 1) 同步问答：即使原始 JSON 含 32KB Base64 图片，清洗后仍走单通直连，仅 1 次 LLM 请求且不传 tools
    result = chat_service.chat(
        task_id="lecture-1",
        question="收敛域 ROC 有什么作用？",
        history=[],
        provider_id="deepseek",
        model_name="deepseek-chat",
    )
    assert len(calls) == 1
    assert "tools" not in calls[0]
    sys_prompt = calls[0]["messages"][0]["content"]
    assert "信号与系统第8讲" in sys_prompt
    assert "复平面收敛域示意图" in sys_prompt
    assert b64_blob[:64] not in sys_prompt
    assert "收敛域 ROC 决定了拉普拉斯逆变换的唯一性" in sys_prompt
    assert "ROC" in result["answer"]

    sources = result["sources"]
    assert sources
    source_types = {s["source_type"] for s in sources}
    assert "transcript" in source_types and "markdown" in source_types
    tr_source = next(s for s in sources if s["source_type"] == "transcript")
    assert tr_source["start_time"] == 310.0
    assert tr_source["end_time"] == 328.0
    assert "ROC" in tr_source["snippet"]
    assert tr_source["text"]

    # 2) SSE 流式问答：单通直连首字直出，无多轮工具等待
    calls.clear()
    sse_events = "".join(
        chat_service.stream_chat(
            task_id="lecture-1",
            question="收敛域 ROC 有什么作用？",
            history=[],
            provider_id="deepseek",
            model_name="deepseek-chat",
        )
    )
    assert len(calls) == 1
    assert "tools" not in calls[0]
    assert "event: sources" in sse_events
    assert '"delta": "结论："' in sse_events
    assert '"answer": "结论：ROC 决定唯一性。"' in sse_events


def test_over_budget_note_falls_back_to_tool_loop(tmp_path, monkeypatch):
    note_dir = tmp_path / "notes"
    note_dir.mkdir()
    long_markdown = "## 第一章\n\n" + ("推导细节内容。" * 4200) + "\n\n## 终章密码\n\n暗号是 MOZHOU-42。"
    assert len(long_markdown) > chat_service.DIRECT_GROUNDING_BUDGET

    (note_dir / "huge-note.json").write_text(
        json.dumps({"markdown": long_markdown, "audio_meta": {"title": "超长课程"}}, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(chat_tools, "NOTE_OUTPUT_DIR", str(note_dir))
    monkeypatch.setattr(vector_store, "NOTE_OUTPUT_DIR", str(note_dir))
    monkeypatch.setattr(vector_store, "VECTOR_DB_DIR", str(tmp_path / "vec"))
    monkeypatch.setattr(
        chat_service.ProviderService,
        "get_provider_by_id",
        staticmethod(lambda _pid: _fake_openai_provider()),
    )

    step = {"n": 0}

    def _tool_then_answer(kwargs):
        step["n"] += 1
        if step["n"] == 1:
            assert "tools" in kwargs
            tc = SimpleNamespace(
                id="call-1",
                function=SimpleNamespace(
                    name="get_note_content",
                    arguments=json.dumps({"keyword": "终章密码"}, ensure_ascii=False),
                ),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tc]))]
            )
        tool_msgs = [m for m in kwargs["messages"] if isinstance(m, dict) and m.get("role") == "tool"]
        assert tool_msgs and "MOZHOU-42" in tool_msgs[0]["content"]
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="终章暗号是 MOZHOU-42。", tool_calls=None))]
        )

    fake_gpt, calls = _make_fake_gpt(sync_handler=_tool_then_answer)
    monkeypatch.setattr(chat_service.GPTFactory, "from_config", staticmethod(lambda _cfg: fake_gpt))

    res = chat_service.chat("huge-note", "终章密码是什么？", [], "deepseek", "deepseek-chat")
    assert len(calls) == 2
    assert res["answer"] == "终章暗号是 MOZHOU-42。"


def test_sqlite_pragmas_and_db_session_commit_and_rollback(tmp_path):
    db_file = tmp_path / "pragma_test.db"
    file_engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    mem_engine = create_engine("sqlite:///:memory:")
    try:
        apply_sqlite_pragmas(file_engine)
        apply_sqlite_pragmas(mem_engine)
        Base.metadata.create_all(bind=file_engine)

        with file_engine.connect() as conn:
            journal = conn.execute(text("PRAGMA journal_mode;")).scalar()
            busy = conn.execute(text("PRAGMA busy_timeout;")).scalar()
            assert str(journal).lower() == "wal"
            assert int(busy) == 15000

        with mem_engine.connect() as conn:
            mem_journal = conn.execute(text("PRAGMA journal_mode;")).scalar()
            mem_busy = conn.execute(text("PRAGMA busy_timeout;")).scalar()
            assert str(mem_journal).lower() == "memory"
            assert int(mem_busy) == 15000

        factory = sessionmaker(bind=file_engine, autocommit=False, autoflush=False)
        with db_session(commit=True, session_factory=factory) as session:
            session.add(NoteGroup(id="g1", name="高数", sort_order=1))

        with pytest.raises(RuntimeError, match="abort"):
            with db_session(commit=True, session_factory=factory) as session:
                session.add(NoteGroup(id="g2", name="线代", sort_order=2))
                raise RuntimeError("abort")

        with db_session(session_factory=factory) as session:
            names = [g.name for g in session.query(NoteGroup).all()]
            assert names == ["高数"]
    finally:
        file_engine.dispose()
        mem_engine.dispose()


def test_proxy_and_cookie_managers_use_mtime_cache(tmp_path, monkeypatch):
    proxy_file = tmp_path / "proxy.json"
    cookie_file = tmp_path / "cookies.json"

    p_mgr = ProxyConfigManager(proxy_file)
    p_mgr.save_config({"enabled": True, "url": "http://127.0.0.1:7890"})
    assert p_mgr.get_proxies_dict() == {
        "http": "http://127.0.0.1:7890",
        "https": "http://127.0.0.1:7890",
    }

    c_mgr = CookieConfigManager(cookie_file)
    c_mgr.set("bilibili", "SESSDATA=abc")

    # 文件未变时再次实例化并高频读取不应触发磁盘 read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        Mock(side_effect=AssertionError("命中 mtime 缓存时不应重复读取磁盘 JSON")),
    )
    assert ProxyConfigManager(proxy_file).get_proxy_url() == "http://127.0.0.1:7890"
    assert CookieConfigManager(cookie_file).get("bilibili") == "SESSDATA=abc"
    assert CookieConfigManager(cookie_file).exists("bilibili") is True
