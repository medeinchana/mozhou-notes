"""同一任务的风格版本切换与写入冲突。"""
import json
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import library_dao
from app.db.engine import Base
from app.routers import library
from app.services import note, vector_store


TASK = "28c8ebed-ee85-430c-a0c7-b0b3f973fc15"
URL = f"/api/notes/{TASK}"
ORIGINAL = f"## 原课\n\n![板书](/media/vision/{TASK}/frames/a.jpg)"


@pytest.fixture
def versions(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(library_dao, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("NOTE_STYLES_CONFIG_PATH", str(tmp_path / "styles.json"))
    for module in (library_dao, note):
        monkeypatch.setattr(module, "NOTE_OUTPUT_DIR", tmp_path)
    indexed = Mock()
    monkeypatch.setattr(vector_store, "VectorStoreManager", Mock(return_value=indexed))
    monkeypatch.setattr(vector_store, "_index_pool", None)
    model = Mock()
    model.summarize.return_value = "## 速览"
    monkeypatch.setattr(note, "_resolve_rewrite_llm", Mock(return_value=("mock", "offline")))
    monkeypatch.setattr(note.NoteGenerator, "_get_gpt", Mock(return_value=model))
    library_dao.upsert_note(TASK, {"title": "测试课", "status": "SUCCESS"})
    legacy = {"markdown": ORIGINAL, "audio_meta": {"title": "测试课"},
              "transcript": {"segments": [{"start": 0, "end": 5, "text": "例题"}]}}
    (tmp_path / f"{TASK}.json").write_text(json.dumps(legacy), encoding="utf-8")
    (tmp_path / f"{TASK}.request.json").write_text('{"style":"skill"}', encoding="utf-8")
    app = FastAPI()
    app.include_router(library.router, prefix="/api")
    with TestClient(app) as client:
        yield client, model.summarize, indexed.index_task
    engine.dispose()


def ok(response):
    body = response.json()
    assert body["code"] == 0, body
    return body["data"]


def test_legacy_switch_edit_and_delete(versions, tmp_path):
    client, generate, index = versions
    original = ok(client.get(URL))
    first = original["active_version_id"]
    assert first and original["style"] == "skill" and original["version_count"] == 1
    assert ok(client.post(URL + "/rewrite", json={"style": "skill"}))["markdown"] == ORIGINAL
    generate.assert_not_called()

    card = ok(client.post(URL + "/rewrite", json={"style": "minimal"}))
    second = card["active_version_id"]
    assert card["markdown"] == "## 速览" and card["style"] == "minimal"
    assert {v["id"]: v["style"] for v in card["versions"]} == {first: "skill", second: "minimal"}
    listing = ok(client.get("/api/notes"))
    assert listing["total"] == 1 and listing["items"][0]["version_count"] == 2
    assert len(library_dao.read_result(TASK)["versions"]) == 1

    path = f"{URL}/versions/{second}"
    edited = ok(client.patch(path, json={"markdown": "改过的速览", "revision": card["revision"]}))
    assert edited["revision"] != card["revision"]
    original = ok(client.post(f"{URL}/versions/{first}/activate"))
    assert original["markdown"] == ORIGINAL and original["active_version_id"] == first
    card = ok(client.post(URL + "/rewrite", json={"style": "minimal"}))
    assert card["active_version_id"] == second and card["markdown"] == "改过的速览"
    assert (tmp_path / f"{TASK}_markdown.md").read_text(encoding="utf-8") == card["markdown"]
    generate.assert_called_once()
    index.assert_called_with(TASK)

    remaining = ok(client.delete(f"{URL}/versions/{first}", params={"revision": card["revision"]}))
    assert remaining["version_count"] == 1 and remaining["active_version_id"] == second
    assert client.delete(path, params={"revision": remaining["revision"]}).json()["code"] != 0
    assert ok(client.get(URL))["markdown"] == "改过的速览"
    assert ok(client.get("/api/notes"))["items"][0]["version_count"] == 1


def test_replace_requires_current_version_and_revision(versions):
    client, generate, _ = versions
    first = ok(client.get(URL))["active_version_id"]
    card = ok(client.post(URL + "/rewrite", json={"style": "minimal"}))
    second = card["active_version_id"]
    replace = {"style": "minimal", "replace_version_id": second, "revision": card["revision"]}
    for invalid in ({**replace, "replace_version_id": first}, {**replace, "style": "skill"},
                    {"style": "minimal", "replace_version_id": second}):
        assert client.post(URL + "/rewrite", json=invalid).json()["code"] != 0
    generate.assert_called_once()
    generate.return_value = "重新生成"
    fresh = ok(client.post(URL + "/rewrite", json=replace))
    assert fresh["active_version_id"] == second and fresh["version_count"] == 2
    assert fresh["markdown"] == "重新生成" and fresh["revision"] != card["revision"]

    # 另一个标签页仍停留在覆盖前。旧请求不能覆盖或删除刚刚保存的版本。
    stale = {"revision": card["revision"]}
    assert client.post(URL + "/rewrite", json=replace).json()["code"] != 0
    assert client.patch(f"{URL}/versions/{second}", json={**stale, "markdown": "旧稿"}).json()["code"] != 0
    assert client.delete(f"{URL}/versions/{first}", params=stale).json()["code"] != 0
    assert generate.call_count == 2
    assert ok(client.get(URL))["markdown"] == "重新生成"
    assert ok(client.post(f"{URL}/versions/{first}/activate"))["markdown"] == ORIGINAL


def test_failed_generation_preserves_active_and_saved_versions(versions):
    client, generate, _ = versions
    card = ok(client.post(URL + "/rewrite", json={"style": "minimal"}))
    before = library_dao.read_result(TASK)
    generate.side_effect = RuntimeError("模型不可用")
    for request in ({"style": "academic"}, {"style": "minimal", "replace_version_id": card["active_version_id"]}):
        response = client.post(URL + "/rewrite", json={**request, "revision": card["revision"]})
        assert response.json()["code"] != 0
        assert library_dao.read_result(TASK) == before
    assert generate.call_count == 3


def test_switch_preserves_legacy_history_and_delete_active(versions, tmp_path):
    client, _, _ = versions
    data = library_dao.read_result(TASK)
    history = [{"content": "第一稿"}, {"content": ORIGINAL}]
    data["markdown"] = history
    (tmp_path / f"{TASK}.json").write_text(json.dumps(data), encoding="utf-8")
    original = ok(client.get(URL))
    assert original["markdown"] == ORIGINAL
    card = ok(client.post(URL + "/rewrite", json={"style": "minimal"}))
    active = ok(client.delete(f"{URL}/versions/{card['active_version_id']}", params={"revision": card["revision"]}))
    assert active["active_version_id"] == original["active_version_id"]
    assert active["markdown"] == ORIGINAL and library_dao.read_result(TASK)["markdown"] == history


def test_slow_rewrite_cannot_overwrite_intervening_edit(versions, tmp_path):
    client, generate, _ = versions
    path = tmp_path / f"{TASK}.json"

    def finish_late(_):
        edited = dict(library_dao.read_result(TASK), markdown="另一个窗口已保存")
        path.write_text(json.dumps(edited), encoding="utf-8")
        return "迟到的生成结果"

    generate.side_effect = finish_late
    assert client.post(URL + "/rewrite", json={"style": "minimal"}).json()["code"] != 0
    saved = ok(client.get(URL))
    assert saved["markdown"] == "另一个窗口已保存" and saved["version_count"] == 1


def test_failed_count_update_rolls_back_note_and_cache(versions, tmp_path, monkeypatch):
    client, _, _ = versions
    before = library_dao.read_result(TASK)
    monkeypatch.setattr(library_dao, "set_version_count", Mock(side_effect=RuntimeError("数据库忙")))
    assert client.post(URL + "/rewrite", json={"style": "minimal"}).json()["code"] != 0
    assert library_dao.read_result(TASK) == before
    assert (tmp_path / f"{TASK}_markdown.md").read_text(encoding="utf-8") == ORIGINAL
