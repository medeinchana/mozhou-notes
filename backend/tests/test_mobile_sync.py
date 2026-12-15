"""手机端编辑、断线重试、并发冲突只使用临时笔记库。"""
import asyncio
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.db import engine as db_engine, library_dao
from app.routers import companion
from app.services import vector_store
from app.utils.task_locks import visual_lock
from main import app


@pytest.fixture
def phone(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'mobile.db'}", poolclass=NullPool)
    db_engine.Base.metadata.create_all(engine)
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(companion, "_resolve_default_pc_llm", lambda: ("", ""))
    monkeypatch.setattr(library_dao, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(library_dao, "NOTE_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(vector_store, "refresh_index", lambda _: None)
    client = TestClient(app)
    info = client.get("/api/companion/ping").json()["data"]
    return client, dict(workspace=info["workspace"], local_id=str(uuid.uuid4()),
                        title="函数", topic="高数", markdown="初稿")


def test_remote_reads_and_writes_same_library_after_lan_code_rotation(phone, tmp_path, monkeypatch):
    from app.routers import remote
    from app.services.companion_manager import CompanionManager

    client, payload = phone
    mgr = CompanionManager()
    old_token = mgr.get_config()["token"]
    created = client.post("/api/companion/sync", json=payload).json()["data"]
    assert mgr.update_config(rotate_token=True)["token"] != old_token
    monkeypatch.setattr(remote, "get_data_dir", lambda: str(tmp_path))
    (tmp_path / "photo.jpg").write_bytes(b"fake jpeg")

    async def exercise():
        async def request(path, data=None):
            reply = json.loads(await remote.dispatch({"path": "/api/" + path,
                                                       "method": "POST" if data else "GET", "body": data}))
            assert reply["code"] == 0
            return reply["data"]

        info = await request("companion/ping")
        assert info["workspace"] == payload["workspace"]
        assert await request("companion/ping?known=" + info["catalog_version"]) == {"unchanged": True}
        notes = await request("notes?page=1&page_size=200&mobile=true")
        assert notes["total"] == 1 and notes["items"][0]["id"] == created["id"]
        assert await remote.dispatch({"method": "GET", "path": "/media/photo.jpg"}) == b"fake jpeg"
        path = "companion/notes/" + created["id"]
        detail = await request(path)
        assert detail["markdown"] == "初稿"
        payload.update(task_id=detail["id"], revision=detail["revision"], markdown="平板上的修改")
        assert (await request("companion/sync", payload))["changed"]
        assert (await request(path))["markdown"] == "平板上的修改"
        assert (await request("notes"))["total"] == 1
        if remote._background:
            await asyncio.gather(*remote._background)

    asyncio.run(exercise())


def test_phone_creates_and_updates_once(phone, tmp_path):
    client, payload = phone
    submit = lambda: client.post("/api/companion/sync", json=payload).json()
    first = submit()
    assert first["code"] == 0
    data = first["data"]
    key = data["id"]
    assert submit()["data"]["id"] == key
    assert library_dao.list_notes()[1] == 1
    assert library_dao.list_groups()[0]["name"] == "高数"
    detail = client.get(f"/api/companion/notes/{key}").json()["data"]
    assert detail["markdown"] == "初稿" and detail["revision"] == data["revision"]
    assert "stamp" not in client.get("/api/notes").json()["data"]["items"][0]
    assert client.get("/api/notes?mobile=true").json()["data"]["items"][0]["stamp"] == detail["stamp"]
    payload.update(task_id=key, revision=data["revision"], title="函数极限", topic="数学", markdown="二稿")
    second = submit()["data"]
    assert second["revision"] != data["revision"]
    assert submit()["data"]["revision"] == second["revision"]
    assert library_dao.get_note(key)["markdown"] == "二稿"
    assert library_dao.list_notes()[1] == 1


def test_existing_pc_metadata_concurrency_and_deleted_rows(phone, tmp_path):
    client, payload = phone
    key = str(uuid.uuid4())
    path = tmp_path / f"{key}.json"
    library_dao.upsert_note(key, dict(video_id="bv", platform="bilibili", title="函数", status="SUCCESS"))
    path.write_text(json.dumps({"markdown": [{"content": "v1"}], "transcript": {"text": "原始转写"}, "style": "skill"}))
    detail = client.get(f"/api/companion/notes/{key}").json()["data"]
    assert detail["markdown"] == "v1"
    payload.update(task_id=key, revision=detail["revision"])
    submit = lambda: client.post("/api/companion/sync", json=payload).json()
    with visual_lock(key):
        assert submit()["code"] == 409
    assert submit()["code"] == 0
    result = library_dao.get_note(key)
    assert result["transcript"]["text"] == "原始转写" and result["platform"] == "bilibili"
    assert result["style"] == "skill" and result["video_id"] == "bv"
    payload["markdown"] = "离线改动"
    assert submit()["code"] == 409
    assert library_dao.get_note(key)["markdown"] == [{"content": "v1"}, {"content": "初稿"}]
    library_dao.set_note_status(key, "PENDING")
    assert submit()["code"] == 409
    library_dao.set_note_status(key, "SUCCESS")
    path.unlink()
    library_dao.delete_note(key)
    assert submit()["code"] == 404
    assert not path.exists() and library_dao.list_notes()[1] == 0


@pytest.mark.parametrize("style, label", [("skill", "墨舟课程笔记"), ("detailed", "深度精读"), ("", "原始笔记")])
def test_phone_single_version_is_named_without_copying_body(phone, tmp_path, style, label):
    from app.routers import remote

    client, _ = phone
    key = str(uuid.uuid4())
    path = tmp_path / f"{key}.json"
    library_dao.upsert_note(key, dict(title="函数", status="SUCCESS"))
    data = {"markdown": [{"content": "旧稿"}, {"content": "当前正文"}]}
    if style == "skill":
        path.with_suffix(".request.json").write_text(json.dumps({"style": style}))
    elif style:
        data.update(style=style, active_version_id="saved", versions=[])
    path.write_text(json.dumps(data))
    before = path.read_bytes()
    route = f"/api/companion/notes/{key}"
    detail = client.get(route).json()["data"]
    linked = json.loads(asyncio.run(remote.dispatch({"method": "GET", "path": route})))["data"]
    assert linked == detail
    active = data.get("active_version_id", "original")
    assert detail["active_version_id"] == active and detail["version_count"] == 1
    assert detail["versions"] == [{"id": active, "style": style, "label": label}]
    assert detail["markdown"] == "当前正文" and path.read_bytes() == before


def test_phone_versions_read_only_and_stale_edit_protected(phone, tmp_path):
    from app.routers import remote
    from app.services.note_versions import save_version

    client, payload = phone
    key = str(uuid.uuid4())
    path = tmp_path / f"{key}.json"
    library_dao.upsert_note(key, dict(title="函数", status="SUCCESS"))
    data = {"markdown": [{"content": "旧稿"}, {"content": "同一正文"}], "style": "skill"}
    path.write_text(json.dumps(data), encoding="utf-8")
    card = save_version(path, data, new_style="minimal", markdown="同一正文")
    before = path.read_bytes()
    detail = client.get(f"/api/companion/notes/{key}").json()["data"]
    assert path.read_bytes() == before and detail["active_version_id"] == card["active_version_id"]
    assert [row["label"] for row in detail["versions"]] == ["墨舟课程笔记", "极简速览卡片"]
    assert all(row["markdown"] == "同一正文" for row in detail["versions"])
    assert all(set(row) == {"id", "style", "label", "markdown"} for row in detail["versions"])
    linked = asyncio.run(remote.dispatch({"method": "GET", "path": f"/api/companion/notes/{key}"}))
    assert json.loads(linked)["data"]["versions"] == detail["versions"]
    assert path.read_bytes() == before
    payload.update(task_id=key, revision=detail["revision"], title="函数", topic="", markdown="手机离线修改")
    save_version(path, json.loads(before), select="original")
    assert client.post("/api/companion/sync", json=payload).json()["code"] == 409
    assert library_dao.read_result(key)["markdown"] == data["markdown"]


def test_unchanged_poll_skips_full_catalog_and_notices_queue_and_group(phone, monkeypatch):
    client, payload = phone
    ping = "/api/companion/ping"
    first = client.get(ping).json()["data"]
    check = lambda version: client.get(ping, params={"known": version}).json()["data"]
    with monkeypatch.context() as context:
        context.setattr(library_dao, "list_notes", lambda *_: pytest.fail("unchanged poll read the full list"))
        assert check(first["catalog_version"]) == {"unchanged": True}
    item = client.post("/api/companion/sync", json=payload).json()["data"]
    created = check(first["catalog_version"])
    assert created["note_count"] == 1
    library_dao.set_note_status(item["id"], "PENDING")
    pending = check(created["catalog_version"])
    library_dao.set_note_status(item["id"], "SUCCESS")
    ready = check(pending["catalog_version"])
    library_dao.create_group("微积分")
    assert check(ready["catalog_version"])["group_count"] == 2
    assert "cover_url" not in client.get("/api/notes?mobile=true").json()["data"]["items"][0]


def test_wrong_workspace_and_invalid_content_rejected(phone):
    client, payload = phone
    for change in (dict(workspace="0"*32), dict(markdown="  "), dict(task_id="../outside"),
                   dict(task_id=str(uuid.uuid4())), dict(markdown="x"*1000001)):
        response = client.post("/api/companion/sync", json=payload | change)
        assert response.status_code == 422 or response.json()["code"] in (400, 403, 409)
    assert library_dao.list_notes()[1] == 0


def test_failed_write_rolls_back(phone, monkeypatch):
    from app.services import mobile_sync
    client, payload = phone
    first = client.post("/api/companion/sync", json=payload).json()["data"]
    payload.update(task_id=first["id"], revision=first["revision"], title="变更", markdown="不应存储")
    def fail(*_):
        raise OSError("磁盘写入失败")
    monkeypatch.setattr(mobile_sync, "atomic_json", fail)
    result = client.post("/api/companion/sync", json=payload).json()
    assert result["code"] != 0
    original = library_dao.get_note(first["id"])
    assert original["title"] == "函数" and original["markdown"] == "初稿"
