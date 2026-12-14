import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
from fastapi import BackgroundTasks

from app.routers import chat
from app.services import chat_service, vector_store


def test_chat_can_read_last_seven_characters_after_5000():
    from app.services import chat_tools

    text = "前" * 5000 + "环后再谈放大。"
    result = json.loads(chat_tools.execute_tool("demo", "get_note_content", {}, data={"markdown": text}))
    assert result["markdown"] == text


def test_long_note_chat_can_read_end_and_page_through_middle(monkeypatch):
    from app.services import chat_tools

    body = "开始\n" + "甲乙丙\n" * 7000 + "### 中间章节\n" + "丁戊己\n" * 7500 + "最后一句完整。"
    data = {"markdown": body}
    monkeypatch.setattr(chat_tools, "_load_note_data", lambda _: data)
    call = chat_tools.note_tool_runner("lesson")
    preview = json.loads(call("get_note_content", {}))
    assert preview["markdown"].startswith("开始") and preview["markdown"].endswith("最后一句完整。")
    assert "截断" not in preview["markdown"] and preview["next_offset"] > 0
    pages, offset = [], 0
    while offset is not None:
        page = json.loads(call("get_note_content", {"offset": offset}))
        pages.append(page["markdown"])
        offset = page.get("next_offset")
        assert len(pages) <= 4
    assert "".join(pages) == body
    assert "中间章节" in json.loads(call("get_note_content", {"keyword": "中间章节"}))["markdown"]
    assert "error" in json.loads(call("get_note_content", {"offset": -1}))
    monkeypatch.setattr(chat_service, "_load_note_data", lambda _: data)
    context = chat_service._supplement_sparse_context("lesson", "", [])
    assert "完整笔记正文" not in context and "最后一句完整。" in context
    assert len(context) < 25000


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(vector_store, "NOTE_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(vector_store, "VECTOR_DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(vector_store, "get_data_dir", lambda: str(tmp_path))
    encode = Mock(side_effect=lambda texts: [[1., .5, .1] for text in texts])
    monkeypatch.setattr(vector_store, "_embed", encode, raising=False)
    return vector_store.VectorStoreManager(), encode


def write_note(tmp_path, markdown):
    (tmp_path / "lesson.json").write_text(json.dumps({
        "markdown": markdown,
        "audio_meta": {"title": "课程"},
        "transcript": {"segments": [
            {"start": i, "end": i + 1, "text": f"课堂讲解 {i}"} for i in range(46)
        ]},
    }), encoding="utf-8")


def test_unchanged_and_concurrent_index_only_embed_changed_chunks(tmp_path, store):
    manager, encode = store
    write_note(tmp_path, "## 代码\n输出第一版")
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(manager.index_task, ["lesson"] * 3))
    assert manager.is_indexed("lesson")
    assert encode.call_count == 1
    encode.reset_mock()
    write_note(tmp_path, "## 代码\n输出修正后的第二版内容")
    assert not manager.is_indexed("lesson")
    manager.index_task("lesson")
    assert manager.is_indexed("lesson")
    encode.assert_called_once_with(["## 代码\n输出修正后的第二版内容"])
    docs = manager._client.get_collection("lesson").get()["documents"]
    assert any("第二版" in doc for doc in docs) and all("第一版" not in doc for doc in docs)
    (tmp_path / "lesson.json").unlink()
    assert not manager.is_indexed("lesson")
    assert manager.query("lesson", "代码") == []


def test_query_embeds_once_and_includes_screen_evidence(tmp_path, store):
    manager, encode = store
    write_note(tmp_path, "## 代码\n第一段代码示例\n## 终端\n第二段输出内容")
    manager.index_task("lesson")
    vision = tmp_path / "vision" / "lesson" / "result.json"
    vision.parent.mkdir(parents=True)
    vision.write_text(json.dumps({"status": "done", "markdown": "### 00:12 到 00:23\n屏幕显示 i <= 5，注意等号。"}))
    assert not manager.is_indexed("lesson")
    manager.index_task("lesson")
    encode.reset_mock()
    chunks = manager.query("lesson", "判断条件", n_results=6)
    encode.assert_called_once_with(["判断条件"])
    assert len(chunks) == 6
    assert {row["metadata"]["source_type"] for row in chunks} == {"meta", "markdown", "transcript", "vision"}
    context = chat_service._build_context(chunks)
    assert "[画面" in context and "[转录" in context and "i <= 5" in context
    assert len(manager.query("lesson", "条件", n_results=1)) == 1
    assert manager.query("lesson", "条件", n_results=0) == []


def test_imported_markdown_only_is_searchable_and_keeps_previous_on_failure(tmp_path, store):
    manager, encode = store
    path = tmp_path / "lesson.json"
    path.write_text(json.dumps({"markdown": [{"content": "只有一行公式"}]}))
    manager.index_task("lesson")
    assert manager.is_indexed("lesson")
    before = manager._client.get_collection("lesson").get()["documents"]
    assert before == ["只有一行公式"]
    path.write_text(json.dumps({"markdown": "第一版修改后的公式"}))
    encode.side_effect = RuntimeError("offline")
    with pytest.raises(RuntimeError, match="offline"):
        manager.index_task("lesson")
    assert manager._client.get_collection("lesson").get()["documents"] == before
    assert not manager.is_indexed("lesson")


def test_chat_status_never_reports_empty_or_outdated_index_as_ready(monkeypatch):
    store = Mock()
    store.is_indexed.return_value = False
    monkeypatch.setattr(chat, "VectorStoreManager", lambda: store)
    monkeypatch.setattr(chat, "_index_status", {})
    key = "missing-index"
    chat._do_index(key)
    assert not json.loads(chat.chat_status(key).body)["data"]["indexed"]
    store.is_indexed.return_value = True
    assert json.loads(chat.chat_status(key).body)["data"]["indexed"]
    store.is_indexed.return_value = False
    assert not json.loads(chat.chat_status(key).body)["data"]["indexed"]
    pending = BackgroundTasks()
    for _ in range(4):
        chat.index_task(chat.IndexRequest(task_id=key), pending)
    assert len(pending.tasks) == 1


def test_service_index_queue_releases_note_worker_and_drains_on_shutdown(monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = []

    def index(task_id):
        started.set()
        release.wait(2)
        calls.append(task_id)

    monkeypatch.setattr(vector_store, "VectorStoreManager", lambda: Mock(index_task=index))
    with vector_store.background_indexing():
        vector_store.refresh_index("lesson")
        assert started.wait(1) and not calls
        release.set()
    assert calls == ["lesson"]
    vector_store.refresh_index("offline")
    assert calls == ["lesson", "offline"]


def test_code_comments_are_not_indexed_as_section_titles():
    text = "## 第一讲\n~~~python\n## 这是一条注释\nprint(2)\n~~~\n\n### 第二讲\n算法"
    parts = vector_store._chunk_markdown(text)
    assert [c["metadata"]["section_title"] for c in parts] == ["第一讲", "第二讲"]
    assert "## 这是一条注释\nprint(2)" in parts[0]["text"]


def test_untimed_transcript_remains_searchable_without_inventing_time(tmp_path, store):
    from app.services import chat_tools
    manager, _ = store
    data = {"transcript": {"full_text": "一阶导数和二阶导数之间的关系。"}}
    (tmp_path / "lesson.json").write_text(json.dumps(data))
    manager.index_task("lesson")
    assert manager.is_indexed("lesson")
    results = manager.query("lesson", "二阶导数")
    assert len(results) == 1 and "二阶导数" in results[0]["text"]
    context = chat_service._build_context(results)
    assert "0s" not in context
    result = json.loads(chat_tools._lookup_transcript(data, {"keyword": "一阶"}))
    assert "一阶" in result["text"] and "start" not in result


def test_tools_within_one_question_share_data_but_not_between_questions(monkeypatch):
    from app.services import chat_tools
    loader = Mock(side_effect=[{"markdown": "原文"}, {"markdown": "新版"}])
    monkeypatch.setattr(chat_tools, "_load_note_data", loader)
    call = chat_tools.note_tool_runner("lesson")
    loader.assert_not_called()
    assert json.loads(call("get_note_content", {}))["markdown"] == "原文"
    call("get_video_info", {})
    loader.assert_called_once_with("lesson")
    assert json.loads(chat_tools.note_tool_runner("lesson")("get_note_content", {}))["markdown"] == "新版"
