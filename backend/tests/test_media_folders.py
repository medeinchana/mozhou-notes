import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import library_dao
from app.routers import media
from app.services import media_folders


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    root = tmp_path / "data"
    tasks = [("a", "g1", "数学", "导数", "SUCCESS"),
             ("b", "g2", "物理", "速度", "SUCCESS"),
             ("c", None, None, "单条笔记", "SUCCESS")]
    monkeypatch.setattr(media, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(media, "_roots", lambda: [root, tmp_path / "uploads", tmp_path / "screenshots"])
    monkeypatch.setattr(media_folders, "_tasks", lambda: tasks)
    monkeypatch.setattr(library_dao, "NOTE_OUTPUT_DIR", tmp_path)
    return root, tasks


def put(root, relative):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"test")
    return path


def listing():
    return json.loads(media.list_media().body)["data"]


def delete(tokens):
    return json.loads(media.batch_delete_media(media.MediaDeleteRequest(tokens=tokens)).body)


def test_folders_follow_task_paths_and_separate_shared_media(catalog, tmp_path):
    root, _ = catalog
    shared = put(root, "downloads/common.mp4")
    for task in ("a", "b"):
        audio = put(root, f"{task}/lesson.mp3")
        (tmp_path / f"{task}_audio.json").write_text(
            json.dumps({"file_path": str(audio), "video_path": str(shared)}), encoding="utf-8"
        )
    put(root, "vision/a/frames/01.jpg")
    put(root, "vision/c/frames/01.jpg")
    put(root, "elsewhere/lesson.mp3")
    data = listing()
    folders = {f["id"]: f for f in data["folders"]}
    by_url = {i["url"]: folders[i["folder_id"]] for i in data["items"]}
    first = by_url["/media/a/lesson.mp3"]
    assert first["kind"] == "topic" and first["name"] == "数学"
    assert by_url["/media/vision/a/frames/01.jpg"] == first
    assert by_url["/media/b/lesson.mp3"]["name"] == "物理"
    assert by_url["/media/downloads/common.mp4"]["id"] == "shared"
    assert by_url["/media/vision/c/frames/01.jpg"]["kind"] == "note"
    assert by_url["/media/elsewhere/lesson.mp3"]["kind"] == "other"


def test_batch_delete_across_pages_respects_folder_and_type(catalog):
    root, _ = catalog
    frames = [put(root, f"vision/a/frames/{n}.jpg") for n in range(25)]
    keep = [put(root, "vision/a/clip.mp4"), put(root, "vision/b/frames/0.jpg")]
    data = listing()
    folder_id = next(f["id"] for f in data["folders"] if f["name"] == "数学")
    tokens = [i["token"] for i in data["items"] if i["folder_id"] == folder_id and i["kind"] == "image"]
    result = delete(tokens)["data"]
    assert (result["deleted"], result["freed"], result["skipped"]) == (25, 100, 0)
    assert not any(path.exists() for path in frames)
    assert all(path.exists() for path in keep)


@pytest.mark.parametrize("change", ["content", "group", "forged"])
def test_conflict_rejects_entire_batch(catalog, change):
    root, tasks = catalog
    first = put(root, "vision/a/frames/1.jpg")
    second = put(root, "vision/b/frames/2.jpg")
    tokens = {i["name"]: i["token"] for i in listing()["items"]}
    if change == "content":
        second.write_bytes(b"new contents")
    elif change == "group":
        tasks[1] = ("b", "g1", "数学", "速度", "SUCCESS")
    else:
        tokens["2.jpg"] = "0" * len(tokens["2.jpg"])
    assert delete([tokens["1.jpg"], tokens["2.jpg"]])["code"] == 409
    assert first.exists() and second.exists()


def test_batch_skips_busy_media(catalog):
    root, tasks = catalog
    tasks[0] = ("a", "g1", "数学", "导数", "VISUAL_ANALYZING")
    active = put(root, "vision/a/frames/1.jpg")
    finished = put(root, "vision/b/frames/2.jpg")
    items = listing()["items"]
    assert {i["name"] for i in items if i["busy"]} == {"1.jpg"}
    result = delete([i["token"] for i in items])["data"]
    assert (result["deleted"], result["freed"], result["skipped"]) == (1, 4, 1)
    assert active.exists() and not finished.exists()


def test_local_media_and_visual_batch_through_api(catalog, tmp_path, monkeypatch):
    root, _ = catalog
    video = put(root, "local clip.mp4")
    request = tmp_path / "a.request.json"
    request.write_text(json.dumps({"video_url": "/media/local%20clip.mp4"}), encoding="utf-8")
    app = FastAPI()
    app.include_router(media.router, prefix="/api")
    with TestClient(app) as client:
        data = client.get("/api/media").json()["data"]
        assert data["folders"][0]["name"] == "数学"
        body = {"tokens": [data["items"][0]["token"]]}
        monkeypatch.setattr(media, "active_visual_tasks", lambda: {"a"})
        assert client.post("/api/media/batch-delete", json=body).json()["data"]["skipped"] == 1
        assert video.exists()
        monkeypatch.setattr(media, "active_visual_tasks", lambda: set())
        assert client.post("/api/media/batch-delete", json=body).json()["data"]["deleted"] == 1
        assert not video.exists() and request.exists()
